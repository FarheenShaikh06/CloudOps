"""Build benchmark exports and plots from retained result.json files.

This module is deliberately offline.  It never contacts the cluster, imports
metrics, or invents a missing observation.  The only writable location is the
validated results root supplied to :func:`build_report`.
"""

from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import statistics
import tempfile
from typing import Any, Iterable

from .analysis import aggregate, percentile


SCHEMA_VERSION = 1
ARTIFACTS_BASE = "/api/v1/benchmarks"
MAX_GAP_SECONDS = 16

METRIC_DEFINITIONS = {
    "average_latency_ms": {"label": "Mean latency", "unit": "ms", "kind": "latency"},
    "median_latency_ms": {"label": "Median latency", "unit": "ms", "kind": "latency"},
    "p95_latency_ms": {"label": "p95 latency", "unit": "ms", "kind": "latency"},
    "p99_latency_ms": {"label": "p99 latency", "unit": "ms", "kind": "latency"},
    "throughput_rps": {"label": "Attempted throughput", "unit": "requests/s", "kind": "rate"},
    "successful_throughput_rps": {"label": "Successful throughput", "unit": "requests/s", "kind": "rate"},
    "successful_requests": {"label": "Successful requests", "unit": "requests", "kind": "count"},
    "failed_requests": {"label": "Failed requests", "unit": "requests", "kind": "count"},
    "request_failure_rate": {"label": "Request failure rate", "unit": "fraction", "kind": "fraction"},
    "average_cpu_cores": {"label": "Average application CPU", "unit": "cores", "kind": "cpu"},
    "average_memory_bytes": {"label": "Average application memory", "unit": "bytes", "kind": "memory"},
    "maximum_memory_bytes": {"label": "Maximum application memory", "unit": "bytes", "kind": "memory"},
    "memory_byte_seconds": {"label": "Application memory integral", "unit": "byte-seconds", "kind": "seconds"},
    "maximum_cpu_cores": {"label": "Maximum application CPU", "unit": "cores", "kind": "cpu"},
    "cpu_core_seconds": {"label": "Application CPU integral", "unit": "core-seconds", "kind": "seconds"},
    "average_replicas": {"label": "Average desired replicas", "unit": "pods", "kind": "replicas"},
    "maximum_replicas": {"label": "Maximum desired replicas", "unit": "pods", "kind": "replicas"},
    "total_replica_seconds": {"label": "Desired replica-seconds", "unit": "pod-seconds", "kind": "seconds"},
    "ready_replica_seconds": {"label": "Ready replica-seconds", "unit": "pod-seconds", "kind": "seconds"},
    "failure_detection_seconds": {"label": "Failure detection", "unit": "seconds", "kind": "seconds"},
    "recovery_seconds": {"label": "Recovery duration", "unit": "seconds", "kind": "seconds"},
    "availability_probe_success_fraction": {"label": "Availability probe success", "unit": "fraction", "kind": "fraction"},
    "readiness_sample_fraction": {"label": "Readiness sample fraction", "unit": "fraction", "kind": "fraction"},
}

RUN_COLUMNS = [
    "id",
    "scenario",
    "configuration",
    "repetition",
    "status",
    "started_at",
    "ended_at",
    "duration_seconds",
    "requests",
    "successful_requests",
    "failed_requests",
    "request_failure_rate",
    "average_latency_ms",
    "median_latency_ms",
    "p95_latency_ms",
    "p99_latency_ms",
    "throughput_rps",
    "successful_throughput_rps",
    "average_cpu_cores",
    "average_memory_bytes",
    "average_replicas",
    "total_replica_seconds",
    "ready_replica_seconds",
    "maximum_replicas",
    "maximum_cpu_cores",
    "cpu_core_seconds",
    "maximum_memory_bytes",
    "memory_byte_seconds",
    "availability_probe_success_fraction",
    "readiness_sample_fraction",
    "failure_detection_seconds",
    "recovery_seconds",
    "per_pod_distribution",
    "artifact_count",
    "result_path",
    "load_error",
]


@dataclass(frozen=True)
class LoadedReport:
    report: dict[str, Any]
    directory: Path
    result_path: Path
    load_error: str | None = None


def _finite(value: Any) -> bool:
    try:
        return value is not None and math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def _root_path(root: str | Path) -> Path:
    candidate = Path(root).expanduser()
    if candidate.is_symlink():
        raise ValueError(f"Benchmark root cannot be a symlink: {candidate}")
    path = candidate.resolve()
    if not path.exists() or not path.is_dir():
        raise ValueError(f"Benchmark root is not an existing directory: {path}")
    return path


def _output_path(root: Path, filename: str) -> Path:
    """Return a file directly below root, rejecting traversal and symlink root."""
    if Path(filename).name != filename or filename in {".", ".."}:
        raise ValueError(f"Output filename is not a root child: {filename}")
    target = (root / filename).resolve()
    if target.parent != root:
        raise ValueError(f"Refusing output outside benchmark root: {target}")
    return target


def _atomic_json(path: Path, value: Any) -> None:
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        if temporary.resolve().parent != path.parent:
            raise ValueError(f"Refusing temporary output outside benchmark root: {temporary}")
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            fd = -1
            stream.write(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n")
        temporary.replace(path)
    except BaseException:
        if fd >= 0:
            os.close(fd)
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _write_csv(path: Path, rows: Iterable[dict[str, Any]], columns: list[str]) -> None:
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        if temporary.resolve().parent != path.parent:
            raise ValueError(f"Refusing temporary output outside benchmark root: {temporary}")
        with os.fdopen(fd, "w", newline="", encoding="utf-8") as stream:
            fd = -1
            writer = csv.DictWriter(stream, fieldnames=columns, extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                writer.writerow({column: "" if row.get(column) is None else row.get(column) for column in columns})
        temporary.replace(path)
    except BaseException:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _safe_report(report: Any, *, directory: Path, result_path: Path) -> dict[str, Any]:
    """Normalize absent metadata without manufacturing measurement values."""
    if not isinstance(report, dict):
        raise ValueError("result.json must contain an object")
    value = dict(report)
    value.setdefault("schema_version", SCHEMA_VERSION)
    value.setdefault("id", directory.name)
    value.setdefault("scenario", "unknown")
    value.setdefault("configuration", "unknown")
    value.setdefault("repetition", None)
    value.setdefault("status", "unknown")
    value.setdefault("metrics", {})
    value.setdefault("conditions", {})
    value.setdefault("limitations", [])
    value.setdefault("artifact_manifest", [])
    value["_result_path"] = str(result_path.relative_to(result_path.parents[1])) if len(result_path.parents) > 1 else result_path.name
    return value


def _reject_nonfinite_json(value: str) -> Any:
    raise ValueError(f"non-finite JSON constant is not valid evidence: {value}")


def discover(root: str | Path) -> tuple[list[LoadedReport], list[dict[str, str]]]:
    """Read only immediate, regular run directories below root."""
    benchmark_root = _root_path(root)
    loaded: list[LoadedReport] = []
    warnings: list[dict[str, str]] = []
    for directory in sorted(benchmark_root.iterdir(), key=lambda item: item.name):
        if not directory.is_dir() or directory.is_symlink():
            continue
        result_path = directory / "result.json"
        if not result_path.is_file() or result_path.is_symlink():
            continue
        try:
            raw = json.loads(result_path.read_text(encoding="utf-8"), parse_constant=_reject_nonfinite_json)
            report = _safe_report(raw, directory=directory, result_path=result_path)
            loaded.append(LoadedReport(report, directory, result_path))
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as error:
            message = f"{type(error).__name__}: {error}"
            warnings.append({"path": str(result_path.relative_to(benchmark_root)), "error": message})
            loaded.append(LoadedReport(
                report={
                    "schema_version": SCHEMA_VERSION,
                    "id": directory.name,
                    "scenario": "unknown",
                    "configuration": "unknown",
                    "repetition": None,
                    "status": "invalid",
                    "metrics": {},
                    "conditions": {},
                    "limitations": [message],
                    "artifact_manifest": [],
                    "_result_path": str(result_path.relative_to(benchmark_root)),
                },
                directory=directory,
                result_path=result_path,
                load_error=message,
            ))
    return loaded, warnings


def _report_path(report: dict[str, Any]) -> str:
    return str(report.get("_result_path") or "").replace("\\", "/")


def _items(loaded: Iterable[LoadedReport]) -> list[dict[str, Any]]:
    """Project bounded index items without copying event/timeline payloads."""
    reports = []
    for item in loaded:
        report = item.report
        value = {
            field: report.get(field)
            for field in (
                "schema_version", "id", "scenario", "configuration", "repetition",
                "started_at", "ended_at", "status", "duration_seconds", "metrics",
                "coverage", "validation", "limitations", "artifact_manifest",
            )
            if field in report
        }
        # Keep a stable local reference for offline review and a relative URL
        # form for consumers that publish the raw result.
        identifier = report.get("id") or item.directory.name
        value["result_path"] = _report_path(report) or f"{identifier}/result.json"
        value["result_url"] = value["result_path"]
        if item.load_error:
            value["load_error"] = item.load_error
        reports.append(value)
    return sorted(reports, key=lambda report: (str(report.get("started_at") or ""), str(report.get("id") or "")))


def _metrics(report: dict[str, Any]) -> dict[str, Any]:
    value = report.get("metrics")
    return value if isinstance(value, dict) else {}


def _run_row(item: LoadedReport) -> dict[str, Any]:
    report = item.report
    metrics = _metrics(report)
    row = {
        "id": report.get("id"),
        "scenario": report.get("scenario"),
        "configuration": report.get("configuration"),
        "repetition": report.get("repetition"),
        "status": report.get("status"),
        "started_at": report.get("started_at"),
        "ended_at": report.get("ended_at"),
        "duration_seconds": report.get("duration_seconds"),
        "requests": metrics.get("requests"),
        "successful_requests": metrics.get("successful_requests"),
        "failed_requests": metrics.get("failed_requests"),
        "request_failure_rate": metrics.get("request_failure_rate"),
        "average_latency_ms": metrics.get("average_latency_ms"),
        "median_latency_ms": metrics.get("median_latency_ms"),
        "p95_latency_ms": metrics.get("p95_latency_ms"),
        "p99_latency_ms": metrics.get("p99_latency_ms"),
        "throughput_rps": metrics.get("throughput_rps"),
        "successful_throughput_rps": metrics.get("successful_throughput_rps"),
        "average_cpu_cores": metrics.get("average_cpu_cores"),
        "average_memory_bytes": metrics.get("average_memory_bytes"),
        "average_replicas": metrics.get("average_replicas"),
        "total_replica_seconds": metrics.get("total_replica_seconds"),
        "ready_replica_seconds": metrics.get("ready_replica_seconds"),
        "maximum_replicas": metrics.get("maximum_replicas"),
        "maximum_cpu_cores": metrics.get("maximum_cpu_cores"),
        "cpu_core_seconds": metrics.get("cpu_core_seconds"),
        "maximum_memory_bytes": metrics.get("maximum_memory_bytes"),
        "memory_byte_seconds": metrics.get("memory_byte_seconds"),
        "availability_probe_success_fraction": metrics.get("availability_probe_success_fraction"),
        "readiness_sample_fraction": metrics.get("readiness_sample_fraction"),
        "failure_detection_seconds": metrics.get("failure_detection_seconds"),
        "recovery_seconds": metrics.get("recovery_seconds"),
        "per_pod_distribution": json.dumps(report.get("per_pod_distribution", {}), sort_keys=True, ensure_ascii=False),
        "artifact_count": len(report.get("artifact_manifest") or []) if isinstance(report.get("artifact_manifest"), list) else 0,
        "result_path": _report_path(report),
        "load_error": item.load_error,
    }
    return row


def _comparison_rows(groups: Iterable[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    # A failed-only group belongs in summary.groups for honest attempt
    # accounting, but has no completed observation from which a comparison
    # mean/SD can be calculated.
    groups = [group for group in groups if int(group.get("completed_runs", 0) or 0) > 0]
    metrics = sorted({metric for group in groups for metric in (group.get("metrics") or {})})
    columns = ["scenario", "configuration", "attempts", "completed_runs", "incomplete_runs", "run_ids"]
    for metric in metrics:
        columns.extend([f"{metric}_mean", f"{metric}_sd", f"{metric}_n"])
    rows = []
    for group in groups:
        row = {
            "scenario": group.get("scenario"),
            "configuration": group.get("configuration"),
            "attempts": group.get("attempts"),
            "completed_runs": group.get("completed_runs"),
            "incomplete_runs": group.get("incomplete_runs"),
            "run_ids": json.dumps(group.get("run_ids", []), ensure_ascii=False),
        }
        for metric in metrics:
            value = (group.get("metrics") or {}).get(metric) or {}
            row[f"{metric}_mean"] = value.get("mean")
            row[f"{metric}_sd"] = value.get("sd")
            row[f"{metric}_n"] = value.get("n")
        rows.append(row)
    return rows, columns


def _load_raw_rows(item: LoadedReport) -> list[dict[str, str]]:
    """Load optional raw request rows only from this validated run directory."""
    path = item.directory / "requests.csv"
    if not path.is_file() or path.is_symlink() or path.resolve().parent != item.directory.resolve():
        return []
    try:
        with path.open(encoding="utf-8", newline="") as stream:
            return list(csv.DictReader(stream))
    except (OSError, UnicodeError, csv.Error):
        return []


def _measured_rows(item: LoadedReport) -> list[dict[str, str]]:
    rows = _load_raw_rows(item)
    load = (item.report.get("conditions") or {}).get("load") or {}
    warmup = load.get("warmup_seconds", 0)
    stages = load.get("stages") or []
    try:
        start = float(warmup)
        end = sum(float(stage.get("seconds", 0)) for stage in stages)
    except (AttributeError, TypeError, ValueError):
        return []
    measured = []
    for row in rows:
        try:
            elapsed = float(row.get("request_start_elapsed_seconds", "nan"))
        except (TypeError, ValueError):
            continue
        if start <= elapsed < end:
            measured.append(row)
    return measured


def _latency_values(rows: Iterable[dict[str, str]], pod: str | None = None) -> list[float]:
    values = []
    for row in rows:
        if pod is not None and row.get("backend_pod") != pod:
            continue
        try:
            value = float(row.get("response_time_ms", "nan"))
        except (TypeError, ValueError):
            continue
        if math.isfinite(value) and value >= 0:
            values.append(value)
    return values


def _stats(values: Iterable[float]) -> dict[str, float | int | None]:
    values = [float(value) for value in values if _finite(value)]
    if not values:
        return {"mean": None, "sd": None, "n": 0, "p50": None, "p95": None, "p99": None}
    return {
        "mean": statistics.mean(values),
        "sd": statistics.stdev(values) if len(values) > 1 else None,
        "n": len(values),
        "p50": percentile(values, 0.50),
        "p95": percentile(values, 0.95) if len(values) >= 20 else None,
        "p99": percentile(values, 0.99) if len(values) >= 100 else None,
    }


def _conditioned_stats(item: LoadedReport) -> dict[str, Any] | None:
    report = item.report
    target = (report.get("conditions") or {}).get("conditioned_backend") or {}
    target_name = target.get("name")
    distribution = report.get("per_pod_distribution") or {}
    measured = _measured_rows(item)
    if not target_name and not distribution:
        return None
    target_values = _latency_values(measured, target_name) if target_name else []
    all_values = _latency_values(measured)
    target_count: int | None = None
    if target_name:
        target_count = sum(1 for row in measured if row.get("backend_pod") == target_name)
    if target_name and not measured:
        try:
            target_count = int(distribution.get(target_name, 0))
        except (TypeError, ValueError):
            target_count = None
    total = len(measured) or sum(
        int(value) for value in distribution.values()
        if isinstance(value, (int, float)) and math.isfinite(float(value)) and float(value) >= 0
    )
    other_values = [value for row in measured if row.get("backend_pod") != target_name for value in _latency_values([row])]
    return {
        "share": target_count / total if target_count is not None and total else None,
        "target_latency": _stats(target_values),
        "other_latency": _stats(other_values),
        "overall_latency": _stats(all_values),
        "target_name": target_name,
    }


def _grouped_stats(rows: Iterable[dict[str, Any]], key: str, value_key: str = "value") -> dict[str, dict[str, Any]]:
    grouped: dict[str, list[float]] = {}
    for row in rows:
        value = row.get(value_key)
        if _finite(value):
            grouped.setdefault(str(row.get(key) or "unknown"), []).append(float(value))
    return {name: _stats(values) for name, values in grouped.items()}


def _matplotlib():
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.ticker import PercentFormatter

        return plt, PercentFormatter
    except ImportError:
        return None, None


def _save_figure(fig: Any, root: Path, stem: str) -> list[str]:
    outputs = []
    for suffix in ("png", "svg"):
        path = _output_path(root, f"{stem}.{suffix}")
        fig.savefig(path, dpi=170 if suffix == "png" else None, bbox_inches="tight")
        outputs.append(path.name)
    fig.clf()
    try:
        import matplotlib.pyplot as plt

        plt.close(fig)
    except ImportError:
        pass
    return outputs


def _figure_note(fig: Any, text: str) -> None:
    fig.text(0.01, 0.01, text, ha="left", va="bottom", fontsize=7, color="#68778b")


def _label(group: dict[str, Any]) -> str:
    return f"{group.get('configuration', 'unknown')}\n(n={group.get('completed_runs', 0)}, attempts={group.get('attempts', 0)})"


def _plot_group_metric(ax: Any, groups: list[dict[str, Any]], metric: str, *, title: str, unit: str, transform=lambda value: value, percent=False, plt_percent=None) -> None:
    labels = [_label(group) for group in groups]
    values = []
    errors = []
    positions = list(range(len(groups)))
    finite_positions = []
    for position, group in zip(positions, groups):
        item = (group.get("metrics") or {}).get(metric) or {}
        mean = item.get("mean")
        if _finite(mean):
            values.append(transform(float(mean)))
            finite_positions.append(position)
            errors.append(transform(float(item["sd"])) if item.get("n", 0) >= 3 and _finite(item.get("sd")) else 0)
    if finite_positions:
        ax.bar(finite_positions, values, yerr=errors, capsize=3, color="#527cc0", alpha=0.86, edgecolor="#3c6090", linewidth=0.7)
        for position, value, group in zip(finite_positions, values, [groups[i] for i in finite_positions]):
            item = (group.get("metrics") or {}).get(metric) or {}
            n = item.get("n", 0)
            annotation = f"n={n}" + (" · inconclusive" if n < 3 else "")
            ax.text(position, value, annotation, ha="center", va="bottom", fontsize=7, color="#52657e", rotation=90 if len(groups) > 4 else 0)
    ax.set_title(title, fontsize=10, color="#344b6a", loc="left", pad=9)
    ax.set_xticks(positions, labels, fontsize=7)
    ax.set_ylabel(unit, fontsize=8, color="#718198")
    ax.grid(axis="y", color="#e7ecf3", linewidth=0.8)
    ax.set_axisbelow(True)
    if percent and plt_percent is not None:
        ax.yaxis.set_major_formatter(plt_percent(1.0))
    missing = [labels[i] for i in positions if i not in finite_positions]
    if missing:
        ax.text(0.99, 0.94, "Unavailable values are omitted, not zero", transform=ax.transAxes, ha="right", va="top", fontsize=7, color="#9a6670")


def _plot_scaling(root: Path, reports: list[LoadedReport]) -> list[str]:
    groups = [group for group in aggregate([item.report for item in reports]) if group.get("scenario") == "scaling"]
    if not groups or not any(int(group.get("completed_runs", 0) or 0) > 0 for group in groups):
        return []
    plt, percent = _matplotlib()
    if plt is None:
        return []
    figure, axes = plt.subplots(2, 3, figsize=(14, 8), constrained_layout=True)
    plot_specs = [
        ("p95_latency_ms", "p95 latency", "ms", lambda value: value, False),
        ("throughput_rps", "Attempted throughput", "requests / s", lambda value: value, False),
        ("request_failure_rate", "Request failure rate", "fraction", lambda value: value * 100, True),
        ("average_cpu_cores", "Average application CPU", "cores", lambda value: value, False),
        ("average_memory_bytes", "Average application memory", "MiB", lambda value: value / (1024 * 1024), False),
        ("total_replica_seconds", "Desired replica-seconds", "pod-seconds", lambda value: value, False),
    ]
    for axis, spec in zip(axes.flat, plot_specs):
        _plot_group_metric(axis, groups, spec[0], title=spec[1], unit="%" if spec[4] else spec[2], transform=spec[3], percent=False, plt_percent=percent)
    figure.suptitle("Scaling comparison · measured completed runs", fontsize=15, color="#263b59", fontweight="600")
    _figure_note(figure, "Error bars are sample SD only when n≥3; n<3 is marked inconclusive. Failed/incomplete attempts remain in attempts counts. No superiority claim is implied.")
    return _save_figure(figure, root, "comparison-scaling")


def _plot_routing(root: Path, reports: list[LoadedReport]) -> list[str]:
    completed = [item for item in reports if item.report.get("scenario") == "routing" and item.report.get("status") == "completed"]
    if not completed:
        return []
    rows = []
    for item in completed:
        conditioned = _conditioned_stats(item)
        if conditioned:
            rows.append({"configuration": item.report.get("configuration"), **conditioned})
    if not rows:
        return []
    plt, percent = _matplotlib()
    if plt is None:
        return []
    configurations = sorted({str(row.get("configuration") or "unknown") for row in rows})
    share_rows = [{"configuration": config, "value": row["share"]} for config in configurations for row in rows if row["configuration"] == config and _finite(row.get("share"))]
    target_rows = [{"configuration": config, "value": row["target_latency"].get("p95")} for config in configurations for row in rows if row["configuration"] == config and _finite(row["target_latency"].get("p95"))]
    other_rows = [{"configuration": config, "value": row["other_latency"].get("p95")} for config in configurations for row in rows if row["configuration"] == config and _finite(row["other_latency"].get("p95"))]
    overall_rows = [{"configuration": config, "value": row["overall_latency"].get("p95")} for config in configurations for row in rows if row["configuration"] == config and _finite(row["overall_latency"].get("p95"))]
    figure, axes = plt.subplots(2, 2, figsize=(13, 8), constrained_layout=True)
    share_stats = _grouped_stats(share_rows, "configuration")
    target_stats = _grouped_stats(target_rows, "configuration")
    other_stats = _grouped_stats(other_rows, "configuration")
    overall_stats = _grouped_stats(overall_rows, "configuration")
    x = list(range(len(configurations)))
    def bars(axis, stats, title, unit, color):
        values = [stats.get(config, {}).get("mean") for config in configurations]
        finite_x = [index for index, value in enumerate(values) if _finite(value)]
        finite_y = [values[index] for index in finite_x]
        errors = [stats[config].get("sd") if stats.get(config, {}).get("n", 0) >= 3 and _finite(stats[config].get("sd")) else 0 for config in configurations if _finite(stats.get(config, {}).get("mean"))]
        if finite_x:
            axis.bar(finite_x, finite_y, yerr=errors, capsize=3, color=color, alpha=0.86)
            for index in finite_x:
                n = stats[configurations[index]].get("n", 0)
                axis.text(index, values[index], f"n={n}" + (" · inconclusive" if n < 3 else ""), ha="center", va="bottom", fontsize=7, rotation=90 if len(configurations) > 3 else 0)
        axis.set_title(title, fontsize=10, color="#344b6a", loc="left", pad=9)
        axis.set_xticks(x, configurations, fontsize=8)
        axis.set_ylabel(unit, fontsize=8, color="#718198")
        axis.grid(axis="y", color="#e7ecf3", linewidth=0.8)
        axis.set_axisbelow(True)
    bars(axes[0, 0], share_stats, "Conditioned backend request share", "fraction", "#a27d39")
    bars(axes[0, 1], target_stats, "Conditioned backend p95", "ms", "#a85664")
    bars(axes[1, 0], other_stats, "Other backend p95", "ms", "#4b8a73")
    bars(axes[1, 1], overall_stats, "Overall request p95", "ms", "#527cc0")
    figure.suptitle("Routing comparison · actual conditioned-backend observations", fontsize=15, color="#263b59", fontweight="600")
    _figure_note(figure, "Conditioned shares/latencies are derived from retained request rows and the validated conditioned pod. Missing per-pod rows remain unavailable; failed/incomplete attempts remain in runs.csv; error bars require n≥3. No superiority claim is implied.")
    return _save_figure(figure, root, "comparison-routing")


def _fault_case(report: dict[str, Any]) -> str:
    fault = report.get("fault") or {}
    mode = fault.get("mode")
    if mode:
        return str(mode)
    configuration = str(report.get("configuration") or "unknown")
    for case in ("bad_rollout", "resource_pressure", "repeated", "unresponsive", "unhealthy", "crash"):
        if case in configuration:
            return case
    return "unknown"


def _is_recovery_censored(report: dict[str, Any]) -> bool:
    """Identify right-censoring even when the run completed its load schedule."""
    fault = report.get("fault") or {}
    return (
        report.get("status") == "censored"
        or fault.get("automatic_recovery_censored_at_seconds") is not None
    )


def _plot_healing(root: Path, reports: list[LoadedReport]) -> list[str]:
    healing = [item for item in reports if item.report.get("scenario") == "healing"]
    if not healing:
        return []
    plt, _ = _matplotlib()
    if plt is None:
        return []
    cases = sorted({_fault_case(item.report) for item in healing})
    modes = ["native", "assisted"]
    figure, axes = plt.subplots(1, 2, figsize=(13, 6), constrained_layout=True)
    for axis, metric, title in zip(axes, ("failure_detection_seconds", "recovery_seconds"), ("Failure detection", "Verified recovery")):
        width = 0.34
        x = list(range(len(cases)))
        for mode_index, mode in enumerate(modes):
            values = []
            errors = []
            positions = []
            for index, case in enumerate(cases):
                selected = [
                    item.report for item in healing
                    if _fault_case(item.report) == case
                    and item.report.get("status") in {"completed", "censored"}
                    and mode in str(item.report.get("configuration") or "").lower()
                ]
                finite_values = [
                    _metrics(report).get(metric)
                    for report in selected
                    if not (metric == "recovery_seconds" and _is_recovery_censored(report))
                    and _finite(_metrics(report).get(metric))
                ]
                if finite_values:
                    values.append(statistics.mean(finite_values))
                    errors.append(statistics.stdev(finite_values) if len(finite_values) >= 3 else 0)
                    positions.append(index + (mode_index - 0.5) * width)
                    n = len(finite_values)
                    axis.text(positions[-1], values[-1], f"n={n}" + (" · inconclusive" if n < 3 else ""), ha="center", va="bottom", fontsize=7, rotation=90 if len(cases) > 3 else 0)
            if positions:
                axis.bar(positions, values, width=width, yerr=errors, capsize=3, color="#527cc0" if mode == "native" else "#a27d39", label=mode.title())
        axis.set_title(title, fontsize=10, color="#344b6a", loc="left", pad=9)
        axis.set_ylabel("seconds", fontsize=8, color="#718198")
        axis.set_xticks(x, cases, fontsize=8)
        axis.grid(axis="y", color="#e7ecf3", linewidth=0.8)
        axis.set_axisbelow(True)
    axes[0].legend(frameon=False, fontsize=8, loc="best")
    censored = []
    for mode in modes:
        count = sum(
            1 for item in healing
            if _fault_case(item.report) == "bad_rollout"
            and mode in str(item.report.get("configuration") or "").lower()
            and _is_recovery_censored(item.report)
        )
        if count:
            censored.append(f"{mode}: {count} bad-rollout attempt(s) censored/unavailable")
    figure.suptitle("Recovery comparison · native and CloudOps-assisted", fontsize=15, color="#263b59", fontweight="600")
    note = "Finite detection/recovery values only; null/censored recovery is never plotted as zero. Failed/incomplete attempts remain in runs.csv. Error bars require n≥3. No superiority claim is implied."
    if censored:
        note += "  " + " · ".join(censored) + "."
    _figure_note(figure, note)
    return _save_figure(figure, root, "comparison-healing")


def _line_segments(rows: list[dict[str, Any]], key: str) -> list[list[tuple[float, float]]]:
    segments_out: list[list[tuple[float, float]]] = []
    current: list[tuple[float, float]] = []
    for row in rows:
        x = row.get("elapsed_seconds")
        y = row.get(key)
        if _finite(x) and _finite(y):
            current.append((float(x), float(y)))
        elif current:
            segments_out.append(current)
            current = []
    if current:
        segments_out.append(current)
    return segments_out


def _measured_timeseries(report: dict[str, Any]) -> list[dict[str, Any]]:
    """Return actual telemetry in the measured window, shifted to zero."""
    rows = report.get("timeseries") or []
    load = (report.get("conditions") or {}).get("load") or {}
    try:
        start = float(load.get("warmup_seconds", 0))
        end = sum(float(stage.get("seconds", 0)) for stage in (load.get("stages") or []))
    except (AttributeError, TypeError, ValueError):
        return rows if isinstance(rows, list) else []
    measured = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not _finite(row.get("elapsed_seconds")):
            continue
        elapsed = float(row["elapsed_seconds"])
        if start <= elapsed < end:
            value = dict(row)
            value["elapsed_seconds"] = elapsed - start
            measured.append(value)
    return measured


def _plot_integrated(root: Path, reports: list[LoadedReport]) -> list[str]:
    integrated = [item.report for item in reports if item.report.get("scenario") == "integrated" and item.report.get("status") == "completed" and item.report.get("timeseries")]
    if not integrated:
        return []
    plt, _ = _matplotlib()
    if plt is None:
        return []
    figure, (rps_axis, replica_axis) = plt.subplots(2, 1, figsize=(13, 8), sharex=True, constrained_layout=True)
    colors = ["#527cc0", "#a27d39", "#4b8a73", "#a85664", "#8068a2", "#577f83"]
    for index, report in enumerate(integrated):
        color = colors[index % len(colors)]
        rows = _measured_timeseries(report)
        label = str(report.get("id") or f"run-{index + 1}")[:28]
        for segment in _line_segments(rows, "rps"):
            rps_axis.plot([point[0] for point in segment], [point[1] for point in segment], color=color, linewidth=1.7, label=label)
        ready_segments = _line_segments(rows, "ready_replicas")
        desired_segments = _line_segments(rows, "desired_replicas")
        for segment in ready_segments:
            replica_axis.step([point[0] for point in segment], [point[1] for point in segment], where="post", color=color, linewidth=1.7, label=f"{label} · ready")
        for segment in desired_segments:
            replica_axis.step([point[0] for point in segment], [point[1] for point in segment], where="post", color=color, linewidth=1, linestyle="--", alpha=0.7, label=f"{label} · desired")
    for axis, title, ylabel in ((rps_axis, "Actual incoming rate", "requests / s"), (replica_axis, "Actual replica timeline", "pods")):
        axis.set_title(title, fontsize=10, color="#344b6a", loc="left", pad=9)
        axis.set_ylabel(ylabel, fontsize=8, color="#718198")
        axis.grid(color="#e7ecf3", linewidth=0.8)
        axis.set_axisbelow(True)
    replica_axis.set_xlabel("Elapsed measured-run seconds (quiet stage retained)", fontsize=8, color="#718198")
    handles, labels = rps_axis.get_legend_handles_labels()
    if handles:
        rps_axis.legend(handles, labels, frameon=False, fontsize=7, ncol=2, loc="upper left")
    handles, labels = replica_axis.get_legend_handles_labels()
    if handles:
        replica_axis.legend(handles, labels, frameon=False, fontsize=7, ncol=2, loc="upper left")
    figure.suptitle("Integrated evaluation · individual actual timelines", fontsize=15, color="#263b59", fontweight="600")
    _figure_note(figure, "Each line is one retained completed run after warm-up; quiet stage remains in the time base. Gaps remain unconnected; no missing RPS or replica value is drawn as zero.")
    return _save_figure(figure, root, "integrated-timelines")


def _generate_graphs(root: Path, reports: list[LoadedReport]) -> tuple[list[str], list[str]]:
    plt, _ = _matplotlib()
    if plt is None:
        return [], ["matplotlib is unavailable; CSV/JSON exports were still generated"]
    files: list[str] = []
    warnings: list[str] = []
    for renderer in (_plot_scaling, _plot_routing, _plot_healing, _plot_integrated):
        try:
            files.extend(renderer(root, reports))
        except (OSError, ValueError, TypeError, KeyError) as error:
            warnings.append(f"{renderer.__name__} skipped: {type(error).__name__}: {error}")
    return files, warnings


def build_report(root: str | Path, *, render_graphs: bool = True) -> dict[str, Any]:
    """Generate root-level summary/CSV exports and optional actual-data graphs."""
    benchmark_root = _root_path(root)
    loaded, warnings = discover(benchmark_root)
    aggregate_reports = []
    for item in loaded:
        if item.load_error is not None:
            continue
        try:
            # Validate grouping-relevant shapes one report at a time so one
            # malformed retained record cannot hide other attempts.
            aggregate([item.report])
        except (KeyError, TypeError, ValueError) as error:
            warnings.append({
                "path": str(item.result_path.relative_to(benchmark_root)),
                "error": f"aggregate skipped: {type(error).__name__}: {error}",
            })
            continue
        aggregate_reports.append(item.report)
    groups = aggregate(aggregate_reports)
    summary = {
        "schema_version": SCHEMA_VERSION,
        "state": "available" if loaded else "not_run",
        "items": _items(loaded),
        "groups": groups,
        "definitions": {
            "metrics": METRIC_DEFINITIONS,
            "measured_window": "Warm-up is excluded; named measurement stages and the quiet window use the runner's saved timing contract.",
            "throughput": "Attempted requests divided by the measured interval; successful throughput is reported separately.",
            "percentiles": "R-7 linear interpolation over raw request elapsed times; unavailable when the declared sample threshold is not met.",
            "resource_integrals": f"Left-held actual samples, with gaps capped at {MAX_GAP_SECONDS}s and coverage reported; missing values are not zero.",
            "availability": "Router probe success and an eligible backend are separate from request success and Kubernetes readiness.",
            "recovery": "Detection and verified recovery durations use persisted incident timestamps; unknown onset or censored recovery remains null.",
            "aggregation": "Groups include all attempts in attempts/incomplete counts; numeric group means/SD/n use completed runs with finite values. Pilot runs remain listed but are excluded from comparative groups.",
            "interpretation": "A group with n<3 is marked inconclusive in figures; no improvement or superiority is inferred.",
        },
        "artifacts_base": ARTIFACTS_BASE,
    }
    _atomic_json(_output_path(benchmark_root, "summary.json"), summary)
    _write_csv(_output_path(benchmark_root, "runs.csv"), [_run_row(item) for item in loaded], RUN_COLUMNS)
    comparison_rows, comparison_columns = _comparison_rows(groups)
    _write_csv(_output_path(benchmark_root, "comparisons.csv"), comparison_rows, comparison_columns)
    graph_files: list[str] = []
    graph_warnings: list[str] = []
    if render_graphs:
        graph_files, graph_warnings = _generate_graphs(benchmark_root, [item for item in loaded if item.load_error is None])
    warnings.extend({"path": "graphs", "error": message} for message in graph_warnings)
    _atomic_json(_output_path(benchmark_root, "report-manifest.json"), {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "root": str(benchmark_root),
        "exports": ["summary.json", "runs.csv", "comparisons.csv", *graph_files],
        "warnings": warnings,
    })
    return {"summary": summary, "graphs": graph_files, "warnings": warnings}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export CloudOps benchmark summaries and actual-data plots")
    parser.add_argument("--root", default="results/benchmarks", help="Existing benchmark result root; all outputs stay directly below it")
    arguments = parser.parse_args(argv)
    try:
        result = build_report(arguments.root)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        parser.error(str(error))
        return 2
    print(json.dumps({
        "state": result["summary"]["state"],
        "attempts": len(result["summary"]["items"]),
        "comparative_groups": len(result["summary"]["groups"]),
        "graphs": result["graphs"],
        "warnings": result["warnings"],
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
