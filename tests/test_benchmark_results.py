from copy import deepcopy
from datetime import datetime, timedelta, timezone
import io
import json

import pytest

from cloudops.benchmark_results import (
    ArtifactConflict,
    ArtifactTooLarge,
    BenchmarkResults,
    MAX_ARTIFACT_BYTES,
    MAX_REPORT_BYTES,
)
from cloudops.manager.store import Store


def report(*, identifier="scaling-custom-1", status="completed"):
    started = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
    return {
        "schema_version": 1,
        "id": identifier,
        "scenario": "scaling",
        "configuration": "custom",
        "repetition": 1,
        "started_at": started.isoformat(),
        "ended_at": (started + timedelta(seconds=3)).isoformat(),
        "status": status,
        "duration_seconds": 3,
        "conditions": {"source_revision": "fixture", "load": {"seed": 1}},
        "metrics": {
            "requests": 4,
            "successful_requests": 3,
            "failed_requests": 1,
            "request_failure_rate": 0.25,
            "p95_latency_ms": None,
        },
        "per_pod_distribution": {"sample-a": 2, "sample-b": 2},
        "successful_per_pod_distribution": {"sample-a": 2, "sample-b": 1},
        "response_statuses": {"200": 3, "503": 1},
        "events": {"incidents": [], "actions": [], "decisions": [], "events": []},
        "validation": {"raw_request_rows": 6, "measured_request_rows": 4, "warmup_rows": 2},
        "limitations": ["fixture data only"],
        "artifact_manifest": [],
    }


def backend(tmp_path):
    return BenchmarkResults(Store(tmp_path / "state.db"), tmp_path / "artifacts")


def test_null_metrics_and_zero_counts_are_retained_without_positive_gate(tmp_path):
    results = backend(tmp_path)
    value = report(identifier="pilot-zero")
    value["scenario"] = "pilot"
    value["metrics"] = {"requests": 0, "successful_requests": 0, "failed_requests": 0, "request_failure_rate": None, "p95_latency_ms": None}
    value["per_pod_distribution"] = {}
    value["successful_per_pod_distribution"] = {}
    value["response_statuses"] = {}
    value["validation"] = {"raw_request_rows": 0, "measured_request_rows": 0, "warmup_rows": 0}
    saved = results.save(value)
    assert saved["metrics"]["p95_latency_ms"] is None
    assert results.list()["state"] == "available"
    assert results.get("pilot-zero")["metrics"]["requests"] == 0


def test_failed_attempt_is_retained_and_groups_keep_incomplete_runs(tmp_path):
    results = backend(tmp_path)
    failed = report(identifier="scaling-custom-failed", status="failed")
    failed["metrics"] = {}
    failed["per_pod_distribution"] = {}
    failed["successful_per_pod_distribution"] = {}
    failed["response_statuses"] = {}
    failed["validation"] = {}
    results.save(failed)
    completed = report(identifier="scaling-custom-complete")
    results.save(completed)
    listing = results.list()
    assert {item["status"] for item in listing["items"]} == {"failed", "completed"}
    group = next(item for item in listing["groups"] if item["scenario"] == "scaling")
    assert group["attempts"] == 2 and group["completed_runs"] == 1 and group["incomplete_runs"] == 1


def test_index_is_lightweight_but_groups_include_reports_past_page(tmp_path):
    results = backend(tmp_path)
    first = report(identifier="scaling-custom-first")
    first["events"]["decisions"] = [{"id": index} for index in range(20)]
    first["timeseries"] = [{"elapsed_seconds": index, "desired_replicas": 2} for index in range(20)]
    results.save(first)
    second = report(identifier="scaling-custom-second")
    second["metrics"]["requests"] = 8
    second["metrics"]["successful_requests"] = 8
    second["metrics"]["failed_requests"] = 0
    second["metrics"]["request_failure_rate"] = 0.0
    second["per_pod_distribution"] = {"sample-a": 4, "sample-b": 4}
    second["successful_per_pod_distribution"] = {"sample-a": 4, "sample-b": 4}
    second["response_statuses"] = {"200": 8}
    results.save(second)
    listing = results.list(limit=1)
    assert len(listing["items"]) == 1
    assert "events" not in listing["items"][0] and "timeseries" not in listing["items"][0]
    group = next(item for item in listing["groups"] if item["scenario"] == "scaling")
    assert group["attempts"] == 2
    assert results.get("scaling-custom-first")["timeseries"]


def test_artifact_bytes_hash_manifest_and_same_bytes_are_idempotent(tmp_path):
    results = backend(tmp_path)
    metadata = results.write_artifact("scaling-custom-1", "requests.csv", io.BytesIO(b"actual,bytes\n"))
    assert metadata["size"] == len(b"actual,bytes\n")
    assert results.write_artifact("scaling-custom-1", "requests.csv", b"actual,bytes\n") == metadata
    value = report(identifier="scaling-custom-1")
    value["artifact_manifest"] = [metadata]
    results.save(value)
    assert results.read_artifact("scaling-custom-1", "requests.csv") == b"actual,bytes\n"
    assert results.artifact_metadata("scaling-custom-1", "requests.csv") == metadata


def test_manifest_hash_or_size_mismatch_is_rejected(tmp_path):
    results = backend(tmp_path)
    metadata = results.write_artifact("scaling-custom-1", "result.json", b"{}")
    value = report(identifier="scaling-custom-1")
    value["artifact_manifest"] = [{**metadata, "sha256": "0" * 64}]
    with pytest.raises(ValueError, match="manifest"):
        results.save(value)
    value["artifact_manifest"] = [{**metadata, "size": metadata["size"] + 1}]
    with pytest.raises(ValueError, match="manifest"):
        results.save(value)


def test_same_id_same_report_is_idempotent_but_different_report_conflicts(tmp_path):
    results = backend(tmp_path)
    value = report(identifier="immutable-run")
    results.save(value)
    assert results.save(deepcopy(value))["id"] == "immutable-run"
    changed = deepcopy(value)
    changed["metrics"]["p95_latency_ms"] = 12.0
    with pytest.raises(ArtifactConflict, match="different report"):
        results.save(changed)


@pytest.mark.parametrize("name", ["../escape.json", r"..\escape.json", "/absolute.json", "report.html", "report.js", "..json"])
def test_artifact_path_and_extension_are_rejected(tmp_path, name):
    results = backend(tmp_path)
    with pytest.raises(ValueError):
        results.write_artifact("safe-run", name, b"x")
    assert not (tmp_path / "escape.json").exists()


def test_artifact_size_is_bounded_for_streams(tmp_path):
    results = backend(tmp_path)

    def chunks():
        yield b"x" * MAX_ARTIFACT_BYTES
        yield b"x"

    with pytest.raises(ArtifactTooLarge):
        results.write_artifact("large-run", "requests.jsonl", chunks())
    assert not list((tmp_path / "artifacts" / "large-run").glob("*.tmp"))


def test_symlink_run_and_target_are_rejected(tmp_path):
    results = backend(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    linked_run = results.root / "linked-run"
    try:
        linked_run.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is unavailable on this Windows account")
    with pytest.raises(ValueError):
        results.write_artifact("linked-run", "x.json", b"x")
    linked_run.unlink()
    linked_run.mkdir()
    outside_file = outside / "outside.json"
    outside_file.write_bytes(b"outside")
    try:
        (linked_run / "x.json").symlink_to(outside_file)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is unavailable on this Windows account")
    with pytest.raises(ValueError):
        results.write_artifact("linked-run", "x.json", b"x")


def test_file_in_run_slot_is_rejected(tmp_path):
    results = backend(tmp_path)
    (results.root / "not-a-directory").write_bytes(b"occupied")
    with pytest.raises(ValueError, match="run path"):
        results.write_artifact("not-a-directory", "x.json", b"x")


def test_report_summary_and_obvious_secret_fields_are_rejected(tmp_path):
    results = backend(tmp_path)
    oversized = report(identifier="too-large")
    oversized["conditions"] = {"note": "x" * (MAX_REPORT_BYTES + 1)}
    with pytest.raises(ValueError, match="512KiB"):
        results.save(oversized)
    secret = report(identifier="secret-field")
    secret["conditions"] = {"admin_token": "must-not-be-stored"}
    with pytest.raises(ValueError, match="credential or secret"):
        results.save(secret)


def test_reopening_store_retains_reports_and_artifact_manifest(tmp_path):
    path = tmp_path / "state.db"
    root = tmp_path / "artifacts"
    first = BenchmarkResults(Store(path), root)
    metadata = first.write_artifact("restart-run", "result.json", b"{\"actual\":true}")
    value = report(identifier="restart-run")
    value["artifact_manifest"] = [metadata]
    first.save(value)
    reopened = BenchmarkResults(Store(path), root)
    assert reopened.get("restart-run")["artifact_manifest"] == [metadata]
    assert reopened.read_artifact("restart-run", "result.json") == b"{\"actual\":true}"


def test_running_status_is_not_imported_as_final_evidence(tmp_path):
    results = backend(tmp_path)
    value = report(identifier="still-running", status="running")
    with pytest.raises(ValueError, match="completed, failed or interrupted"):
        results.save(value)


def test_excessive_nesting_and_unrepresentable_numeric_metrics_are_rejected(tmp_path):
    results=backend(tmp_path)
    value=report();nested={};value['conditions']['nested']=nested
    for _ in range(70):nested['child']={};nested=nested['child']
    with pytest.raises(ValueError,match='nesting'):
        results.save(value)
    value=report();value['metrics']['average_latency_ms']=10**400
    with pytest.raises(ValueError,match='finite'):
        results.save(value)
