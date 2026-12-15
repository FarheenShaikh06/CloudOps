"""Exercise a real, non-destructive stop and resume of the existing CloudOps installation."""

import argparse
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys
import time

if __package__ in {None, ""}:
    # Keep scripts/platform.py from shadowing the Python standard library.
    sys.path[0] = str(Path(__file__).resolve().parents[1])

import httpx

from cloudops.benchmark_results import validate_report
from cloudops.local_cloud import HOST_ENDPOINT, LocalCloud
from scripts import manage, platform
from scripts.benchmark import RESTORE_PLAN, exclusive, write_json
from scripts.runtime_support import tunnel


EVIDENCE = manage.ROOT / "evidence"
PILOT = "pilot-fixed-1-20261214T130434-f466"
CLAIMS = {
    "cloudops-management": "cloudops-manager-data",
    "cloudops-monitoring": "prometheus-data",
    "cloudops-services": "floci-data",
}
DISARM_ACTIONS = ("stop_traffic", "disable_fault_window", "fixed_two_replicas")


class CheckFailed(Exception):
    """Only static check labels may be copied to the evidence file."""


def require(condition, label):
    if not condition:
        raise CheckFailed(label)


def now():
    return datetime.now(timezone.utc).isoformat()


def failure(error):
    # kubectl, Docker and HTTP exceptions can include private response bodies.
    return {"at": now(), "error": type(error).__name__,
            "check": str(error) if isinstance(error, CheckFailed) else None}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def docker_lines(*args):
    return manage.run(["docker", *args], timeout=30, quiet=True).splitlines()


def container_ids():
    platform.owned_node_containers()  # Require exact kind cluster and role labels.
    ids = {}
    for row in docker_lines("inspect", "--type", "container", "--format", "{{.Name}} {{.Id}}",
                            *platform.OWNED_NODES):
        name, identifier = row.split()
        require(re.fullmatch("[a-f0-9]{64}", identifier), "full Docker container ID")
        ids[name.lstrip("/")] = identifier
    require(set(ids) == set(platform.OWNED_NODES) and len(set(ids.values())) == 3, "three owned node IDs")
    return ids


def docker_snapshot():
    ids = container_ids()
    running = set(docker_lines("ps", "--no-trunc", "--quiet", "--filter", "status=running"))
    require(all(re.fullmatch("[a-f0-9]{64}", i) for i in running), "valid running container IDs")
    # Ask for only the four fields needed to detect a restart. Never read
    # unrelated containers' names, environment, mounts or logs.
    rows = docker_lines("inspect", "--type", "container", "--format",
                        "{{.Id}} {{.State.Status}} {{.State.StartedAt}} {{.RestartCount}}",
                        *sorted(running | set(ids.values())))
    states = {}
    for row in rows:
        identifier, status, started, restarts = row.split()
        states[identifier] = {"status": status, "started_at": started, "restarts": int(restarts)}
    require(set(states) == running | set(ids.values()) and
            {i for i, row in states.items() if row["status"] == "running"} == running,
            "consistent Docker inventory")
    others = {i: states[i] for i in running - set(ids.values())}
    return {"at": now(), "ids": ids, "nodes": {name: states[i] for name, i in ids.items()},
            "unrelated_running": {"count": len(others), "sha256": digest(json.dumps(others, sort_keys=True).encode())}}


def check_docker(snapshot, before=None, *, stopped=False):
    expected = "exited" if stopped else "running"
    require(all(row["status"] == expected for row in snapshot["nodes"].values()), "owned node container states")
    if before:
        require(snapshot["ids"] == before["ids"], "original Docker container identities")
        require(snapshot["unrelated_running"] == before["unrelated_running"], "unrelated running containers unchanged")
        if not stopped:
            require(all(row["started_at"] != before["nodes"][name]["started_at"]
                        for name, row in snapshot["nodes"].items()), "all three node containers actually restarted")


def pvcs():
    result = {}
    for namespace, name in CLAIMS.items():
        claim = json.loads(manage.kube("get", "pvc", name, "-n", namespace, "-o", "json", quiet=True, timeout=45))
        meta = claim["metadata"]
        require(meta["namespace"] == namespace and meta["name"] == name and meta["uid"]
                and not meta.get("deletionTimestamp") and claim["status"]["phase"] == "Bound"
                and claim["spec"]["volumeName"], "original project PVC is bound")
        result[namespace + "/" + name] = {"uid": meta["uid"], "volume": claim["spec"]["volumeName"]}
    return result


# A single read transaction on the manager PVC. Upper bounds exclude new
# records appended during normal shutdown and startup. The routinely pruned
# tables are sampled at their most recent 100 pre-stop rows.
SQLITE_PROBE = """
import hashlib, json, sqlite3, sys
db = sqlite3.connect('file:/data/cloudops.db?mode=ro', uri=True, timeout=5)
db.execute('PRAGMA query_only=ON')
db.execute('BEGIN')
limits = json.loads(sys.argv[1])
history = {}
for table in ('incidents', 'actions', 'events', 'decisions'):
    cap = 100 if table in ('events', 'decisions') else -1
    upper = limits.get(table, 2**63 - 1)
    rows = db.execute('SELECT * FROM '+table+' WHERE id <= ? ORDER BY id DESC LIMIT ?', (upper, cap))
    h = hashlib.sha256()
    count, latest = 0, None
    for row in rows:
        if count == 0:
            latest = row[0]
        count += 1
        h.update(json.dumps(row, allow_nan=False).encode() + b'\\n')
    history[table] = dict(count=count, latest_id=latest, sha256=h.hexdigest())
reports = {}
for identifier, expected, body in db.execute('SELECT id, report_sha256, report FROM benchmark_results'):
    if hashlib.sha256(body.encode()).hexdigest() != expected:
        raise ValueError('Stored report digest mismatch')
    reports[identifier] = expected
db.close()
print(json.dumps(dict(history=history, benchmarks=len(reports), pilot_sha256=reports[sys.argv[2]],
                      reports_sha256=hashlib.sha256(json.dumps(reports, sort_keys=True).encode()).hexdigest())))
"""


def database(previous):
    bounds = {k: v["latest_id"] for k, v in previous["history"].items()} if previous else {}
    raw = manage.kube("exec", "-n", "cloudops-management", "deployment/cloudops-manager", "-c", "manager",
                      "--", "python", "-c", SQLITE_PROBE, json.dumps(bounds), PILOT, quiet=True, timeout=45)
    data = json.loads(raw)
    require(all(data["history"][name]["count"] > 0 for name in ("incidents", "actions", "events", "decisions"))
            and data["benchmarks"] > 0, "nonempty SQLite history and benchmarks")
    return data


def archive_bytes(size):
    require(platform._port_free(18666), "free temporary Floci port")
    with tunnel("service/floci", namespace="cloudops-services", port=18666, remote=4566,
                ready_path="/_floci/health") as base:
        require(base == HOST_ENDPOINT, "exact local Floci endpoint")
        with closing(LocalCloud(HOST_ENDPOINT)) as sdk:
            reply = sdk.client("s3").get_object(Bucket="cloudops-archives", Key=f"benchmarks/{PILOT}/requests.csv")
            with closing(reply["Body"]) as body:
                return body.read(size + 1)


def get(client, path):
    reply = client.get(path)
    reply.raise_for_status()
    return reply


@contextmanager
def manager():
    # Never send the credential to a borrowed port or an inherited proxy.
    port = platform.LOCAL_SERVICES["manager"][3]
    require(platform._owned_access_port(port), "owned manager loopback port")
    token = platform._read_admin_token()
    require(token, "existing administrator credentials")
    with httpx.Client(base_url=f"http://127.0.0.1:{port}", headers={"Authorization": "Bearer " + token},
                      trust_env=False, follow_redirects=False, timeout=20) as client:
        yield client


def benchmark(client, sqlite):
    root = manage.ROOT / "results" / "benchmarks" / PILOT
    proof = json.loads((EVIDENCE / "phase10-pilot-import.json").read_text(encoding="utf-8"))
    imported = next(r for r in proof["runs"] if r["id"] == PILOT)
    require(proof["passed"] and imported["imported"] and imported["s3_byte_equal"], "retained pilot archive evidence")
    source = validate_report(json.loads((root / "import.json").read_text(encoding="utf-8")))
    path = "/api/v1/benchmarks/" + PILOT
    report = get(client, path).json()["data"]
    require(report == source and report["id"] == PILOT and report["scenario"] == "pilot"
            and report["status"] == "completed" and report["metrics"]["requests"] > 0, "measured pilot API report")
    serialized = json.dumps(report, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    require(digest(serialized.encode()) == sqlite["pilot_sha256"], "SQLite report matches pilot API readback")
    csv = next(a for a in report["artifact_manifest"] if a["name"] == "requests.csv")
    require(csv in imported["artifacts"] and csv["size"] > 0, "pilot CSV manifest matches retained import")
    reply = get(client, path + "/artifacts/requests.csv")
    bodies = {"local": (root / "requests.csv").read_bytes(), "api": reply.content, "s3": archive_bytes(csv["size"])}
    hashes = {name: digest(body) for name, body in bodies.items()}
    require(all(len(b) == csv["size"] for b in bodies.values()) and set(hashes.values()) == {csv["sha256"]}
            and reply.headers.get("x-artifact-sha256") == csv["sha256"], "pilot CSV size and SHA-256 across all stores")
    return {"id": PILOT, "requests": report["metrics"]["requests"], "artifact": csv, "sha256": hashes}


def ready():
    state = platform._access_state()
    require(platform._owned_helper_pid(platform._access_state_pid(state)) and
            all(state["managed_ports"].get(str(port)) is True for _, _, _, port, _ in platform.LOCAL_SERVICES.values()),
            "owned local access on all four ports")
    health = platform.health_report()
    checks = health["checks"]
    require(health["ok"], "platform health including scoped RBAC and HTTP readiness")
    targets = checks["http"]["targets"]
    resources = checks["metrics_api"]
    require(targets["up"] == targets["active"] == 7 and resources["nodes"] == 3 and resources["owned_pods"] >= 7
            and set(targets["jobs"]) == {"cloudops-app", "cloudops-router", "kubelet-resource", "prometheus"},
            "seven Prometheus targets and fresh resource coverage")
    nodes = {row["name"]: row["uid"] for row in checks["nodes"]["nodes"]}
    original = json.loads((EVIDENCE / "phase6-final-state.json").read_text(encoding="utf-8"))
    require(original["passed"] and nodes == {row["name"]: row["uid"] for row in original["nodes"]}
            and set(nodes) == set(platform.OWNED_NODES), "original three Kubernetes node UIDs")
    sample_pods = {p["name"] for p in checks["pods"]["placements"] if p["ready"]}
    require(len(sample_pods) == 2, "two ready sample pods")
    with httpx.Client(trust_env=False, follow_redirects=False, timeout=12) as local:
        statuses, identities = {}, {}
        for port, path in ((18080, "/identity"), (18081, "/identity"), (18083, "/"), (18083, "/docs"),
                           (18090, "/-/ready")):
            url = f"http://127.0.0.1:{port}{path}"
            reply = get(local, url)
            statuses[url] = reply.status_code
            if path == "/identity":
                pod = reply.json()["instance"]
                require(pod in sample_pods, "actual ready sample identity")
                identities[url] = pod
                if port == 18081:
                    require(reply.headers.get("x-cloudops-backend-pod") == pod, "router selected the responding pod")
            elif path == "/":
                require("CloudOps" in reply.text and 'id="root"' in reply.text, "CloudOps dashboard HTML")
            elif path == "/docs":
                require("/docs-assets/swagger-ui-bundle.js" in reply.text, "locally served Swagger UI")
        require(set(statuses.values()) == {200}, "public loopback endpoints")
    with manager() as client:
        overview = get(client, "/api/v1/overview").json()["data"]
        infra, scaling = overview["infrastructure"], overview["scaling"]
        dep = infra["deployment"] or {}
        require(infra["complete"] and not overview["errors"] and not any(overview["management_errors"].values())
                and dep["desired"] == dep["available"] == dep["ready"] == 2
                and {p["node"] for p in infra["pods"] if p["ready"]} == set(platform.OWNED_NODES[1:]),
                "healthy fixed baseline across both workers")
        require(scaling["leader"] and not scaling["transitioning"] and scaling["policy"]["mode"] == "fixed"
                and scaling["policy"]["fixed_replicas"] == 2 and overview["healing_enabled"]
                and overview["routing"]["strategy"] == "adaptive" and overview["active_incidents"] == 0
                and overview["testing"]["state"] == "disabled"
                and not any(job["status"] == "running" for job in overview["workloads"]),
                "idle platform with controls disarmed")
        cloud = get(client, "/api/v1/integrations").json()["data"]
        require(cloud["connected"] and not cloud["journal"]["failed"]
                and not cloud["journal"]["outbox"].get("pending", 0), "Floci connected and delivery drained")
    require(not json.loads(manage.kube("get", "hpa", "-n", "cloudops", "-o", "json", quiet=True))["items"],
            "no competing HPA")
    return {"at": now(), "node_uids": nodes, "platform": {k: v["ok"] for k, v in checks.items()},
            "metrics": resources, "targets": targets, "loopback": statuses, "identities": identities,
            "floci_connected": cloud["connected"], "manager_leader": scaling["leader"],
            "healing_enabled": overview["healing_enabled"], "available_replicas": dep["available"],
            "policy": scaling["policy"], "routing": overview["routing"]["strategy"],
            "fault_window": overview["testing"]["state"], "active_incidents": overview["active_incidents"]}


def snapshot(out, previous=None):
    out["readiness_retries"] = []
    if previous:
        out["docker"] = docker_snapshot()  # Retain the observed restart even if health fails later.
    deadline = time.monotonic() + (300 if previous else 60)
    while True:
        try:
            out["health"] = ready()
            break
        except Exception as error:
            out["readiness_retries"].append(failure(error))
            if isinstance(error, platform.OwnershipError) or time.monotonic() >= deadline:
                raise
            time.sleep(5)
    out["pvcs"] = pvcs()
    out["sqlite"] = database(previous["sqlite"] if previous else None)
    with manager() as client:
        out["benchmark"] = benchmark(client, out["sqlite"])
    if not previous:
        out["docker"] = docker_snapshot()  # Take the baseline immediately before the stop.
    check_docker(out["docker"], previous["docker"] if previous else None)
    if previous:
        for key in ("pvcs", "sqlite", "benchmark"):
            require(out[key] == previous[key], "preserved " + key)


def restart(report):
    attempts = report["start_attempts"] = []
    for attempt in range(3):
        try:
            require(container_ids() == report["before"]["docker"]["ids"], "original node IDs before resume")
            started = platform.start(create=False, dashboard=False)
            if not started.get("ok", True):
                raise platform.LifecycleError("Start returned an unsuccessful status")
            attempts.append({"at": now(), "started": started["nodes"]["started"], "access": started["access"]["status"]})
            return
        except Exception as error:
            attempts.append(failure(error))
            report["failures"].setdefault("start", attempts[-1])
            if isinstance(error, (CheckFailed, platform.OwnershipError)) or attempt == 2:
                raise
            time.sleep(10)


def exercise(report):
    """After any stop attempt, always try to recover even if evidence collection fails."""
    try:
        try:
            result = platform.stop()
            actions = {a["name"]: a["status"] for a in result["manager"]["actions"] if a["name"] in DISARM_ACTIONS}
            report["stop"] = {"at": now(), "ok": result["ok"], "disarmed": result["manager"]["disarmed"],
                              "action_status": actions,
                              "helper": result["access"]["status"], "nodes": result["nodes"]}
            require(result["ok"] and result["manager"]["disarmed"] and result["access"]["status"] == "stopped"
                    and all(200 <= (actions.get(name) or 0) < 300 for name in DISARM_ACTIONS)
                    and set(result["nodes"]["stopped"]) == set(platform.OWNED_NODES), "confirmed manager/helper/node stop")
        except (Exception, KeyboardInterrupt) as error:
            report["failures"]["stop"] = failure(error)
        try:
            report["stopped"] = docker_snapshot()
            check_docker(report["stopped"], report["before"]["docker"], stopped=True)
        except (Exception, KeyboardInterrupt) as error:
            report["failures"]["stopped"] = failure(error)
    finally:
        restart(report)
    snapshot(report.setdefault("after", {}), report["before"])


def verify():
    manage.require_owner()
    with exclusive():
        path = EVIDENCE / "phase11-lifecycle.json"
        if path.exists():
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            with path.with_name(f"phase11-lifecycle-prior-{stamp}.json").open("xb") as old:
                old.write(path.read_bytes())
        report = {"observed_at": now(), "passed": False, "failures": {}, "before": {}}
        try:
            platform._context_check()
            require(not RESTORE_PLAN.exists(), "no pending benchmark template restoration")
            snapshot(report["before"])
            write_json(path, report)  # Save a recoverable baseline before any interruption.
            exercise(report)
            report["passed"] = not report["failures"]
        except (Exception, KeyboardInterrupt) as error:
            stage = "after" if "after" in report else "start" if "start_attempts" in report else "before"
            report["failures"][stage] = failure(error)
        finally:
            report["finished_at"] = now()
            write_json(path, report)
        return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--restart", action="store_true", required=True,
                        help="actually stop and restart the existing three CloudOps nodes")
    parser.parse_args(argv)
    try:
        report = verify()
        print(json.dumps({"passed": report["passed"], "failures": report["failures"],
                          "evidence": "evidence/phase11-lifecycle.json"}))
        return 0 if report["passed"] else 1
    except (Exception, KeyboardInterrupt) as error:
        print(json.dumps({"passed": False, "failure": failure(error)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
