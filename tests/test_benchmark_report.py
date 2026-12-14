import csv
import json

from benchmarks.report import _is_recovery_censored, build_report


def report(status="completed", scenario="scaling", configuration="fixed", metrics=None):
    return {
        "schema_version": 1,
        "id": f"{scenario}-{configuration}-{status}",
        "scenario": scenario,
        "configuration": configuration,
        "repetition": 1,
        "started_at": "2026-12-14T12:00:00+00:00",
        "ended_at": "2026-12-14T12:01:00+00:00",
        "status": status,
        "duration_seconds": 60,
        "conditions": {"load": {"warmup_seconds": 30, "stages": [{"name": "normal", "seconds": 60, "users": 1}]}},
        "metrics": metrics if metrics is not None else {
            "requests": 100,
            "successful_requests": 99,
            "failed_requests": 1,
            "request_failure_rate": 0.01,
            "p95_latency_ms": 120,
            "throughput_rps": 2,
            "average_replicas": 2,
            "total_replica_seconds": 120,
        },
        "limitations": [],
        "artifact_manifest": [],
        "per_pod_distribution": {"pod-a": 100},
        "timeseries": [],
    }


def write(root, value):
    directory = root / value["id"]
    directory.mkdir()
    (directory / "result.json").write_text(json.dumps(value), encoding="utf-8")


def test_exports_keep_failed_and_pilot_attempts_but_exclude_pilot_groups(tmp_path):
    write(tmp_path, report())
    write(tmp_path, report(status="failed", configuration="hpa"))
    write(tmp_path, report(scenario="pilot", configuration="fixed"))

    result = build_report(tmp_path, render_graphs=False)
    summary = result["summary"]

    assert summary["state"] == "available"
    assert len(summary["items"]) == 3
    assert {item["scenario"] for item in summary["items"]} == {"scaling", "pilot"}
    item = next(item for item in summary["items"] if item["scenario"] == "scaling")
    assert item["result_path"].endswith("/result.json") or item["result_path"].endswith("\\result.json")
    assert item["result_url"] == item["result_path"]
    assert "events" not in item and "timeseries" not in item and "initial_pods" not in item
    assert {(group["scenario"], group["configuration"]) for group in summary["groups"]} == {("scaling", "fixed"), ("scaling", "hpa")}
    hpa = next(group for group in summary["groups"] if group["configuration"] == "hpa")
    assert hpa["attempts"] == 1 and hpa["completed_runs"] == 0 and hpa["incomplete_runs"] == 1

    with (tmp_path / "runs.csv").open(newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 3
    assert {row["status"] for row in rows} == {"completed", "failed"}
    assert any(row["scenario"] == "pilot" for row in rows)

    with (tmp_path / "comparisons.csv").open(newline="", encoding="utf-8") as stream:
        comparison_text = stream.read()
    assert "pilot" not in comparison_text
    assert "hpa" not in comparison_text


def test_null_metric_is_blank_not_zero_and_summary_preserves_censored_status(tmp_path):
    write(tmp_path, report(status="censored", scenario="healing", configuration="assisted_bad_rollout",
                           metrics={"failure_detection_seconds": None, "recovery_seconds": None}))
    result = build_report(tmp_path, render_graphs=False)
    item = result["summary"]["items"][0]
    assert item["status"] == "censored"
    assert item["metrics"]["recovery_seconds"] is None
    with (tmp_path / "runs.csv").open(newline="", encoding="utf-8") as stream:
        row = next(csv.DictReader(stream))
    assert row["recovery_seconds"] == ""


def test_completed_native_bad_rollout_with_censor_marker_is_still_censored():
    value = report(status="completed", scenario="healing", configuration="native_bad_rollout")
    value["fault"] = {"mode": "bad_rollout", "automatic_recovery_censored_at_seconds": 90}
    assert _is_recovery_censored(value)


def test_empty_root_is_not_run_and_writes_only_inside_root(tmp_path):
    result = build_report(tmp_path, render_graphs=False)
    assert result["summary"]["state"] == "not_run"
    assert (tmp_path / "summary.json").is_file()
    assert (tmp_path / "runs.csv").is_file()
    assert (tmp_path / "comparisons.csv").is_file()
    assert not list(tmp_path.parent.glob("summary.json"))
