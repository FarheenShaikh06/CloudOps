"""Offline checks for the restart gate. All reports and databases stay in pytest's temp directory."""

from contextlib import closing, nullcontext
from copy import deepcopy
import json
import sqlite3
import subprocess
import sys
from unittest.mock import Mock

import httpx
import pytest

from scripts import verify_lifecycle as gate


NODES = gate.platform.OWNED_NODES
IDS = {name: str(i) * 64 for i, name in enumerate(NODES, 1)}


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    def forbidden(*args, **kwargs):
        pytest.fail("Unit test tried to call a live platform operation")

    monkeypatch.setattr(gate.manage, "run", forbidden)
    monkeypatch.setattr(gate.manage, "require_owner", forbidden)
    monkeypatch.setattr(gate.platform, "stop", forbidden)
    monkeypatch.setattr(gate.platform, "start", forbidden)
    monkeypatch.setattr(gate, "tunnel", forbidden)
    monkeypatch.setattr(gate, "exclusive", forbidden)
    monkeypatch.setattr(gate, "RESTORE_PLAN", tmp_path / "restore.json")
    monkeypatch.setattr(gate.time, "sleep", lambda seconds: None)


def inventory(status="running", start="before"):
    return {"ids": dict(IDS), "nodes": {name: {"status": status, "started_at": start} for name in NODES},
            "unrelated_running": {"count": 1, "sha256": "opaque fingerprint"}}


@pytest.fixture
def cycle(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(gate, "EVIDENCE", tmp_path)
    monkeypatch.setattr(gate.manage, "require_owner", lambda: calls.append("owner"))
    monkeypatch.setattr(gate, "exclusive", lambda: calls.append("lock") or nullcontext())
    monkeypatch.setattr(gate.platform, "_context_check", lambda: calls.append("context"))
    monkeypatch.setattr(gate, "container_ids", lambda: IDS)

    def snapshot(out, previous=None):
        label = "after" if previous else "before"
        calls.append(label)
        out["docker"] = inventory(start=label)

    def stop():
        calls.append("stop")
        return {"ok": True, "manager": {"disarmed": True, "private": "sensitive-marker",
                "actions": [{"name": name, "status": 200} for name in gate.DISARM_ACTIONS]},
                "access": {"status": "stopped"}, "nodes": {"stopped": list(NODES)}}

    def start(*, create, dashboard):
        assert not create and not dashboard
        calls.append("start")
        return {"nodes": {"started": list(NODES)}, "access": {"status": "started"}}

    monkeypatch.setattr(gate, "snapshot", snapshot)
    monkeypatch.setattr(gate, "docker_snapshot", lambda: calls.append("inspect") or inventory("exited"))
    monkeypatch.setattr(gate.platform, "stop", stop)
    monkeypatch.setattr(gate.platform, "start", start)
    return calls


def test_explicit_restart_required(cycle):
    with pytest.raises(SystemExit) as exc:
        gate.main([])
    assert exc.value.code == 2
    assert not cycle


@pytest.mark.parametrize("blocked", ["owner", "lock", "context", "pending_restore"])
def test_preconditions_block_all_stop_start_calls(cycle, monkeypatch, blocked):
    reject = Mock(side_effect=RuntimeError("private failure detail"))
    if blocked == "owner":
        monkeypatch.setattr(gate.manage, "require_owner", reject)
    elif blocked == "lock":
        monkeypatch.setattr(gate, "exclusive", reject)
    elif blocked == "context":
        monkeypatch.setattr(gate.platform, "_context_check", reject)
    else:
        gate.RESTORE_PLAN.touch()
    assert gate.main(["--restart"]) == 1
    assert "stop" not in cycle and "start" not in cycle


def test_successful_exercise_preserves_prior_record(cycle, tmp_path):
    path = tmp_path / "phase11-lifecycle.json"
    path.write_bytes(b'{"passed": false}')
    assert gate.main(["--restart"]) == 0
    assert cycle == ["owner", "lock", "context", "before", "stop", "inspect", "start", "after"]
    report = json.loads(path.read_bytes())
    assert report["passed"] and not report["failures"]
    assert "sensitive-marker" not in path.read_text()
    assert next(tmp_path.glob("phase11-lifecycle-prior-*.json")).read_bytes() == b'{"passed": false}'


@pytest.mark.parametrize("problem", ["interrupt", "exception", "disarm", "inspection", "unrelated"])
def test_stop_failures_cannot_be_hidden_by_successful_recovery(cycle, monkeypatch, problem):
    if problem in ("interrupt", "exception"):
        error = KeyboardInterrupt() if problem == "interrupt" else RuntimeError("sensitive-marker")
        monkeypatch.setattr(gate.platform, "stop", Mock(side_effect=error))
    elif problem == "disarm":
        result = gate.platform.stop()
        result["manager"]["actions"][0]["status"] = 503
        monkeypatch.setattr(gate.platform, "stop", lambda: result)
    elif problem == "inspection":
        monkeypatch.setattr(gate, "docker_snapshot", Mock(side_effect=OSError("sensitive-marker")))
    else:
        changed = inventory("exited")
        changed["unrelated_running"]["sha256"] = "different start time"
        monkeypatch.setattr(gate, "docker_snapshot", lambda: changed)
    report = gate.verify()
    assert not report["passed"] and report["failures"]
    assert cycle[-2:] == ["start", "after"]
    assert "sensitive-marker" not in json.dumps(report)


@pytest.mark.parametrize("recovers", [True, False])
def test_resume_failures_are_bounded_and_retained(cycle, monkeypatch, recovers):
    error = RuntimeError("sensitive-marker")
    success = {"nodes": {"started": []}, "access": {"status": "started"}}
    start = Mock(side_effect=[error, success] if recovers else [error] * 3)
    monkeypatch.setattr(gate.platform, "start", start)
    report = gate.verify()
    assert not report["passed"] and report["failures"]["start"]["error"] == "RuntimeError"
    assert len(report["start_attempts"]) == start.call_count == (2 if recovers else 3)
    assert ("after" in cycle) == recovers
    assert "sensitive-marker" not in json.dumps(report)


def test_replaced_node_is_never_adopted(cycle, monkeypatch):
    monkeypatch.setattr(gate, "container_ids", lambda: {**IDS, NODES[1]: "a" * 64})
    report = gate.verify()
    assert not report["passed"] and "start" not in cycle
    assert report["failures"]["start"]["check"] == "original node IDs before resume"


def test_docker_comparison_detects_unrelated_restart_without_identifying_it(monkeypatch):
    other = "f" * 64
    started = "first"

    def docker(*args):
        if args[0] == "ps":
            assert "--no-trunc" in args and "--quiet" in args
            return [*IDS.values(), other]
        assert args[0] == "inspect" and "--format" in args
        assert ".Config" not in args[4] and ".Name" not in args[4]
        return [f"{i} running {started if i == other else 'node-start'} 0" for i in [*IDS.values(), other]]

    monkeypatch.setattr(gate, "docker_lines", docker)
    monkeypatch.setattr(gate, "container_ids", lambda: IDS)
    before = gate.docker_snapshot()
    started = "second"
    after = gate.docker_snapshot()
    assert other not in json.dumps(before)
    with pytest.raises(gate.CheckFailed, match="unrelated"):
        gate.check_docker(after, before)
    with pytest.raises(gate.CheckFailed, match="actually restarted"):
        gate.check_docker(before, before)


@pytest.mark.parametrize("lost", ["pvcs", "sqlite", "benchmark"])
def test_post_restart_snapshot_rejects_changed_data(monkeypatch, lost):
    monkeypatch.setattr(gate, "ready", lambda: {})
    monkeypatch.setattr(gate, "manager", nullcontext)
    monkeypatch.setattr(gate, "pvcs", lambda: {"pvc": "bound"})
    monkeypatch.setattr(gate, "database", lambda previous: {"history": "digest"})
    monkeypatch.setattr(gate, "benchmark", lambda client, db: {"csv": "digest"})
    monkeypatch.setattr(gate, "docker_snapshot", lambda: inventory(start="after"))
    before = {}
    gate.snapshot(before)
    before["docker"] = inventory()
    before[lost] = {"different": True}
    with pytest.raises(gate.CheckFailed, match="preserved " + lost):
        gate.snapshot({}, before)


def test_sqlite_probe_hashes_existing_rows_and_excludes_new_records(monkeypatch, tmp_path):
    path = tmp_path / "fixture.db"
    with closing(sqlite3.connect(path)) as db:
        for table in ("incidents", "actions", "events", "decisions"):
            db.execute(f"CREATE TABLE {table}(id INTEGER PRIMARY KEY, value TEXT)")
            db.execute(f"INSERT INTO {table} VALUES(1, 'original')")
        db.execute("CREATE TABLE benchmark_results(id TEXT, report_sha256 TEXT, report TEXT)")
        db.execute("INSERT INTO benchmark_results VALUES(?,?,?)", (gate.PILOT, gate.digest(b"{}"), "{}"))
        db.commit()

    def local_probe(*args, **kwargs):
        assert args[:6] == ("exec", "-n", "cloudops-management", "deployment/cloudops-manager", "-c", "manager")
        assert kwargs["quiet"] and "file:/data/cloudops.db?mode=ro" in args[-3]
        code = args[-3].replace("file:/data/cloudops.db", path.as_uri())
        return subprocess.check_output([sys.executable, "-I", "-c", code, *args[-2:]], timeout=10)

    monkeypatch.setattr(gate.manage, "kube", local_probe)
    before = gate.database(None)
    with closing(sqlite3.connect(path)) as db:
        db.execute("INSERT INTO events VALUES(2, 'new')")
        db.commit()
        assert gate.database(before) == before
        db.execute("UPDATE incidents SET value='changed'")
        db.commit()
        assert gate.database(before)["history"]["incidents"] != before["history"]["incidents"]


@pytest.mark.parametrize("corrupt", [None, "api", "archive", "report"])
def test_retained_pilot_checks_each_copy(monkeypatch, corrupt):
    root = gate.manage.ROOT / "results" / "benchmarks" / gate.PILOT
    report = json.loads((root / "import.json").read_bytes())
    raw = (root / "requests.csv").read_bytes()
    serialized = json.dumps(report, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    sqlite = {"pilot_sha256": gate.digest(serialized.encode())}
    modified = bytes([raw[0] ^ 1]) + raw[1:]
    monkeypatch.setattr(gate, "archive_bytes", lambda size: modified if corrupt == "archive" else raw)

    def handler(request):
        assert request.method == "GET"
        if request.url.path.endswith("/artifacts/requests.csv"):
            return httpx.Response(200, content=modified if corrupt == "api" else raw,
                                  headers={"X-Artifact-SHA256": gate.digest(raw)})
        data = deepcopy(report)
        if corrupt == "report":
            data["metrics"]["requests"] += 1
        return httpx.Response(200, json={"data": data})

    with httpx.Client(base_url="http://127.0.0.1:18083", transport=httpx.MockTransport(handler)) as client:
        if corrupt:
            with pytest.raises(gate.CheckFailed):
                gate.benchmark(client, sqlite)
        else:
            assert set(gate.benchmark(client, sqlite)["sha256"].values()) == {gate.digest(raw)}


def test_unowned_manager_port_blocks_credential_read(monkeypatch):
    monkeypatch.setattr(gate.platform, "_owned_access_port", lambda port: False)
    monkeypatch.setattr(gate.platform, "_read_admin_token", lambda: pytest.fail("Unexpected credential read"))
    with pytest.raises(gate.CheckFailed, match="owned manager"):
        with gate.manager():
            pytest.fail("Unexpected HTTP client")
