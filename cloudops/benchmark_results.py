"""Durable, bounded storage for measured benchmark reports and artifacts.

The benchmark runner owns measurement.  This module only validates and stores
the resulting evidence; it never creates metric values or declares an
improvement.  SQLite remains the authoritative index while raw artifacts are
kept below a caller-selected project directory (``/data/benchmarks`` in the
manager container).
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import tempfile
from typing import Iterator, Mapping

from .manager.store import utcnow


SCHEMA_VERSION = 1
MAX_REPORT_BYTES = 512 * 1024
MAX_ARTIFACT_BYTES = 8 * 1024 * 1024
MAX_ARTIFACTS = 64
MAX_ARTIFACT_NAME = 160
MAX_REPORT_ID = 100

REPORT_SCENARIOS = {"pilot", "scaling", "routing", "healing", "integrated"}
REPORT_STATUSES = {"completed", "failed", "interrupted"}
ARTIFACT_EXTENSIONS = {".csv", ".json", ".jsonl", ".png", ".svg"}
_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}\Z")
_CONFIG_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}\Z")
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_SECRET_KEY_RE = re.compile(
    r"(?:^|[_-])(secret|secrets|token|password|passwd|credential|credentials|"
    r"access[_-]?key|private[_-]?key|kubeconfig|authorization|cookie)(?:$|[_-])",
    re.IGNORECASE,
)
_COUNT_KEYS = ("requests", "successful_requests", "failed_requests")


METRIC_DEFINITIONS = {
    "requests": {"unit": "requests", "description": "Measured non-warmup Locust requests"},
    "successful_requests": {"unit": "requests", "description": "Measured requests classified successful by the workload"},
    "failed_requests": {"unit": "requests", "description": "Measured requests not classified successful"},
    "request_failure_rate": {"unit": "fraction", "description": "failed_requests / requests when requests are observed"},
    "throughput_rps": {"unit": "requests/s", "description": "Measured requests divided by the configured measured interval"},
    "successful_throughput_rps": {"unit": "requests/s", "description": "Measured successful requests divided by the configured measured interval"},
    "average_latency_ms": {"unit": "ms", "description": "Arithmetic mean of measured request latency"},
    "median_latency_ms": {"unit": "ms", "description": "50th percentile of measured request latency"},
    "p95_latency_ms": {"unit": "ms", "description": "95th percentile when enough raw requests are present"},
    "p99_latency_ms": {"unit": "ms", "description": "99th percentile when enough raw requests are present"},
    "average_replicas": {"unit": "replicas", "description": "Time-aligned average desired replica observation"},
    "maximum_replicas": {"unit": "replicas", "description": "Maximum observed desired replicas"},
    "total_replica_seconds": {"unit": "replica-seconds", "description": "Integral of desired replicas over observed coverage"},
    "ready_replica_seconds": {"unit": "replica-seconds", "description": "Integral of ready replicas over observed coverage"},
    "average_cpu_cores": {"unit": "cores", "description": "Average fresh application CPU observation"},
    "maximum_cpu_cores": {"unit": "cores", "description": "Maximum fresh application CPU observation"},
    "average_memory_bytes": {"unit": "bytes", "description": "Average fresh application memory observation"},
    "maximum_memory_bytes": {"unit": "bytes", "description": "Maximum fresh application memory observation"},
    "cpu_core_seconds": {"unit": "core-seconds", "description": "Integral of fresh application CPU observations"},
    "memory_byte_seconds": {"unit": "byte-seconds", "description": "Integral of fresh application memory observations"},
    "availability_probe_success_fraction": {"unit": "fraction", "description": "Successful active availability probes / observed probes"},
    "readiness_sample_fraction": {"unit": "fraction", "description": "Ready replica samples / observed replica samples"},
    "failure_detection_seconds": {"unit": "seconds", "description": "Recorded detection duration, or null when no measured onset exists"},
    "recovery_seconds": {"unit": "seconds", "description": "Recorded detection-to-verified-recovery duration, or null"},
}


class BenchmarkResultError(ValueError):
    """Base class for invalid or unsafe benchmark evidence."""


class ArtifactConflict(BenchmarkResultError):
    """An immutable artifact name already contains different bytes."""


class ArtifactTooLarge(BenchmarkResultError):
    """An artifact exceeded the bounded raw-evidence size."""


def _canonical(value: object) -> bytes:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, OverflowError, RecursionError) as error:
        raise BenchmarkResultError("Benchmark report is not finite JSON") from error


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _is_number(value: object) -> bool:
    try:
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))
    except (ValueError,OverflowError):
        return False


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _require_mapping(value: object, name: str) -> dict:
    if not isinstance(value, Mapping):
        raise BenchmarkResultError(f"{name} must be an object")
    return dict(value)


def _walk_for_secret_keys(value: object, path: str = "report", depth: int = 0) -> None:
    if depth > 64:raise BenchmarkResultError('Benchmark report nesting exceeds 64 levels')
    if isinstance(value, Mapping):
        for key, child in value.items():
            if not isinstance(key, str):
                raise BenchmarkResultError(f"{path} contains a non-string key")
            if _SECRET_KEY_RE.search(key):
                raise BenchmarkResultError(f"{path}.{key} appears to contain a credential or secret")
            _walk_for_secret_keys(child, f"{path}.{key}",depth+1)
    elif isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            _walk_for_secret_keys(child, f"{path}[{index}]",depth+1)


def _parse_time(value: object, name: str) -> datetime:
    if not isinstance(value, str) or not value or len(value) > 80:
        raise BenchmarkResultError(f"{name} must be a bounded timestamp string")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise BenchmarkResultError(f"{name} is not an ISO-8601 timestamp") from error
    if result.tzinfo is None:
        raise BenchmarkResultError(f"{name} must include a timezone")
    return result


def _validate_distribution(value: object, name: str) -> dict[str, int]:
    mapping = _require_mapping(value, name)
    if len(mapping) > 256:
        raise BenchmarkResultError(f"{name} contains too many backend keys")
    result: dict[str, int] = {}
    for key, count in mapping.items():
        if not isinstance(key, str) or not key or len(key) > 128 or "\x00" in key:
            raise BenchmarkResultError(f"{name} contains an invalid backend key")
        if not _is_int(count) or count < 0:
            raise BenchmarkResultError(f"{name}.{key} must be a non-negative integer")
        result[key] = count
    return result


def _validate_metric_map(metrics: object) -> dict:
    mapping = _require_mapping(metrics, "metrics")
    if len(mapping) > 256:
        raise BenchmarkResultError("metrics contains too many fields")
    for key, value in mapping.items():
        if not isinstance(key, str) or not key or len(key) > 128:
            raise BenchmarkResultError("metric names must be bounded strings")
        if value is not None and not _is_number(value):
            raise BenchmarkResultError(f"metrics.{key} must be finite numeric or null")
    return mapping


def _validate_count_coherence(report: Mapping[str, object], metrics: Mapping[str, object]) -> None:
    counts = {key: metrics.get(key) for key in _COUNT_KEYS if key in metrics}
    for key, value in counts.items():
        if value is not None and (not _is_int(value) or value < 0):
            raise BenchmarkResultError(f"metrics.{key} must be a non-negative integer or null")
    finite = [value for value in counts.values() if value is not None]
    if len(counts) == len(_COUNT_KEYS) and len(finite) == len(_COUNT_KEYS):
        if counts["successful_requests"] + counts["failed_requests"] != counts["requests"]:
            raise BenchmarkResultError("request counts do not add up")
        failure_rate = metrics.get("request_failure_rate")
        if failure_rate is not None:
            expected = counts["failed_requests"] / counts["requests"] if counts["requests"] else 0.0
            if not _is_number(failure_rate) or abs(float(failure_rate) - expected) > 1e-9:
                raise BenchmarkResultError("request_failure_rate does not match request counts")
    for name in ("per_pod_distribution", "successful_per_pod_distribution"):
        if name not in report:
            continue
        distribution = _validate_distribution(report[name], name)
        target_name = "successful_requests" if name.startswith("successful_") else "requests"
        target = metrics.get(target_name)
        if target is not None and sum(distribution.values()) != target:
            raise BenchmarkResultError(f"{name} does not match metrics.{target_name}")
    statuses = report.get("response_statuses")
    if statuses is not None:
        status_map = _validate_distribution(statuses, "response_statuses")
        target = metrics.get("requests")
        if target is not None and sum(status_map.values()) != target:
            raise BenchmarkResultError("response_statuses does not match metrics.requests")
    validation = report.get("validation")
    if isinstance(validation, Mapping):
        raw = validation.get("raw_request_rows")
        measured = validation.get("measured_request_rows")
        warmup = validation.get("warmup_rows")
        if all(_is_int(item) and item >= 0 for item in (raw, measured, warmup)) and raw != measured + warmup:
            raise BenchmarkResultError("raw_request_rows does not equal measured_request_rows + warmup_rows")


def validate_report(report: object) -> dict:
    """Validate and return a detached report copy without inventing values."""

    if not isinstance(report, Mapping):
        raise BenchmarkResultError("Benchmark report must be an object")
    try:value = deepcopy(dict(report))
    except RecursionError:raise BenchmarkResultError('Benchmark report nesting is too deep') from None
    _walk_for_secret_keys(value)
    required = {
        "schema_version", "id", "scenario", "configuration", "repetition", "started_at", "ended_at",
        "status", "duration_seconds", "conditions", "metrics", "per_pod_distribution", "events",
        "validation", "limitations", "artifact_manifest",
    }
    missing = sorted(required - set(value))
    if missing:
        raise BenchmarkResultError("Benchmark report missing required fields: " + ", ".join(missing))
    if value["schema_version"] != SCHEMA_VERSION:
        raise BenchmarkResultError("Unsupported benchmark report schema")
    identifier = value["id"]
    if not isinstance(identifier, str) or not _ID_RE.fullmatch(identifier):
        raise BenchmarkResultError("id must be a safe bounded slug")
    scenario = value["scenario"]
    if not isinstance(scenario, str) or scenario not in REPORT_SCENARIOS:
        raise BenchmarkResultError("Unsupported benchmark scenario")
    configuration = value["configuration"]
    if not isinstance(configuration, str) or not _CONFIG_RE.fullmatch(configuration):
        raise BenchmarkResultError("configuration must be a safe bounded name")
    repetition = value["repetition"]
    if not _is_int(repetition) or not 1 <= repetition <= 1000:
        raise BenchmarkResultError("repetition must be between 1 and 1000")
    started = _parse_time(value["started_at"], "started_at")
    ended = _parse_time(value["ended_at"], "ended_at")
    if ended < started:
        raise BenchmarkResultError("ended_at cannot precede started_at")
    if not isinstance(value["status"], str) or value["status"] not in REPORT_STATUSES:
        raise BenchmarkResultError("Benchmark report status must be completed, failed or interrupted")
    if not _is_number(value["duration_seconds"]) or value["duration_seconds"] < 0 or value["duration_seconds"] > 7 * 24 * 3600:
        raise BenchmarkResultError("duration_seconds is outside the bounded range")
    conditions = _require_mapping(value["conditions"], "conditions")
    metrics = _validate_metric_map(value["metrics"])
    _validate_distribution(value["per_pod_distribution"], "per_pod_distribution")
    events = _require_mapping(value["events"], "events")
    for key in ("incidents", "actions", "decisions"):
        if not isinstance(events.get(key), list):
            raise BenchmarkResultError(f"events.{key} must be a list")
        if len(events[key]) > 10000:
            raise BenchmarkResultError(f"events.{key} is too large")
    validation = _require_mapping(value["validation"], "validation")
    if len(validation) > 128:
        raise BenchmarkResultError("validation contains too many fields")
    limitations = value["limitations"]
    if not isinstance(limitations, list) or len(limitations) > 128 or any(not isinstance(item, str) or len(item) > 2000 for item in limitations):
        raise BenchmarkResultError("limitations must be a bounded list of strings")
    manifest = value["artifact_manifest"]
    if not isinstance(manifest, list) or len(manifest) > MAX_ARTIFACTS:
        raise BenchmarkResultError("artifact_manifest is outside the bounded range")
    names: set[str] = set()
    total_size = 0
    for item in manifest:
        entry = _require_mapping(item, "artifact_manifest entry")
        if set(entry) - {"name", "size", "sha256"}:
            raise BenchmarkResultError("artifact manifest contains unsupported fields")
        name = entry.get("name")
        if not isinstance(name, str) or name in names:
            raise BenchmarkResultError("artifact names must be unique and bounded")
        names.add(name)
        _validate_artifact_name(name)
        size = entry.get("size")
        if not _is_int(size) or not 0 <= size <= MAX_ARTIFACT_BYTES:
            raise BenchmarkResultError("artifact size is outside the bounded range")
        digest = entry.get("sha256")
        if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
            raise BenchmarkResultError("artifact sha256 must be lowercase hexadecimal")
        total_size += size
    if total_size > MAX_ARTIFACTS * MAX_ARTIFACT_BYTES:
        raise BenchmarkResultError("total artifact size exceeds the bounded range")
    _validate_count_coherence(value, metrics)
    serialized = _canonical(value)
    if len(serialized) > MAX_REPORT_BYTES:
        raise BenchmarkResultError("Benchmark report exceeds the 512KiB summary bound")
    return value


def _validate_artifact_name(name: object) -> str:
    if not isinstance(name, str) or not 1 <= len(name) <= MAX_ARTIFACT_NAME:
        raise BenchmarkResultError("Artifact name is outside the bounded range")
    if "\x00" in name or ".." in name or "/" in name or "\\" in name:
        raise BenchmarkResultError("Artifact name cannot contain traversal or path separators")
    path = Path(name)
    if path.name != name or path.is_absolute() or path.suffix.lower() not in ARTIFACT_EXTENSIONS:
        raise BenchmarkResultError("Artifact extension/path is not allowed")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", path.stem):
        raise BenchmarkResultError("Artifact name contains unsupported characters")
    return name


class BenchmarkResults:
    """SQLite index plus immutable, bounded raw artifact storage.

    ``store`` is the existing CloudOps :class:`Store`; this class adds one
    table through ``Store.connection`` and never changes its user_version.
    ``root_path`` is intentionally injectable for isolated tests.
    """

    def __init__(self, store, root_path="/data/benchmarks"):
        self.store = store
        self.root = Path(root_path)
        if self.root.is_symlink():
            raise BenchmarkResultError("Benchmark artifact root cannot be a symlink")
        if self.root.exists() and not self.root.is_dir():
            raise BenchmarkResultError("Benchmark artifact root must be a directory")
        try:
            self.root.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise BenchmarkResultError("Benchmark artifact root cannot be created") from error
        self.root = self.root.resolve()
        with self.store.connection() as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS benchmark_results(
                    id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    report_sha256 TEXT NOT NULL,
                    report TEXT NOT NULL
                )"""
            )
            db.execute("CREATE INDEX IF NOT EXISTS benchmark_results_created ON benchmark_results(created_at DESC)")

    def _run_dir(self, identifier: str, *, create: bool = False) -> Path:
        if not isinstance(identifier, str) or not _ID_RE.fullmatch(identifier):
            raise BenchmarkResultError("Benchmark id must be a safe bounded slug")
        candidate = self.root / identifier
        if candidate.is_symlink():
            raise BenchmarkResultError("Benchmark run directory cannot be a symlink")
        if candidate.exists() and not candidate.is_dir():
            raise BenchmarkResultError("Benchmark run path must be a directory")
        resolved = candidate.resolve(strict=False)
        if not resolved.is_relative_to(self.root):
            raise BenchmarkResultError("Benchmark path escapes the artifact root")
        if create:
            try:
                candidate.mkdir(parents=True, exist_ok=True)
            except OSError as error:
                raise BenchmarkResultError("Benchmark run directory cannot be created") from error
        return candidate

    def artifact_path(self, identifier: str, name: str) -> Path:
        """Return a validated artifact path; this method never writes bytes."""

        _validate_artifact_name(name)
        run_dir = self._run_dir(identifier, create=False)
        if run_dir.is_symlink():
            raise BenchmarkResultError("Benchmark run directory cannot be a symlink")
        target = run_dir / name
        for parent in (run_dir, self.root):
            if parent.is_symlink():
                raise BenchmarkResultError("Benchmark artifact path cannot traverse a symlink")
        if target.is_symlink():
            raise BenchmarkResultError("Benchmark artifact cannot be a symlink")
        if not target.resolve(strict=False).is_relative_to(self.root):
            raise BenchmarkResultError("Benchmark path escapes the artifact root")
        return target

    @staticmethod
    def _chunks(source: object) -> Iterator[bytes]:
        if isinstance(source, bytes):
            yield source
            return
        if isinstance(source, bytearray):
            yield bytes(source)
            return
        if isinstance(source, memoryview):
            yield source.tobytes()
            return
        reader = getattr(source, "read", None)
        if callable(reader):
            while True:
                chunk = reader(1024 * 1024)
                if chunk in (b"", ""):
                    return
                if not isinstance(chunk, bytes):
                    raise BenchmarkResultError("Artifact source must provide bytes")
                yield chunk
            return
        try:
            iterator = iter(source)  # type: ignore[arg-type]
        except TypeError as error:
            raise BenchmarkResultError("Artifact source must be bytes or a binary stream") from error
        for chunk in iterator:
            if not isinstance(chunk, bytes):
                raise BenchmarkResultError("Artifact source must provide bytes")
            yield chunk

    def _existing_artifact(self, identifier: str, name: str) -> dict | None:
        target = self.artifact_path(identifier, name)
        if not target.exists():
            return None
        if not target.is_file() or target.is_symlink():
            raise BenchmarkResultError("Artifact target is not a regular file")
        size = target.stat().st_size
        if size > MAX_ARTIFACT_BYTES:
            raise ArtifactTooLarge("Existing artifact exceeds the 8MiB bound")
        digest = hashlib.sha256()
        with target.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return {"name": name, "size": size, "sha256": digest.hexdigest()}

    def write_artifact(self, identifier: str, name: str, source: object) -> dict:
        """Atomically write one bounded artifact and return its actual metadata.

        Existing same-byte content is idempotent.  Different bytes under the
        same run/name are rejected so an evidence import cannot be overwritten.
        """

        _validate_artifact_name(name)
        run_dir = self._run_dir(identifier, create=True)
        target = self.artifact_path(identifier, name)
        existing = self._existing_artifact(identifier, name)
        temporary: Path | None = None
        digest = hashlib.sha256()
        size = 0
        try:
            with tempfile.NamedTemporaryFile(prefix=".artifact-", suffix=".tmp", dir=run_dir, delete=False) as stream:
                temporary = Path(stream.name)
                for chunk in self._chunks(source):
                    size += len(chunk)
                    if size > MAX_ARTIFACT_BYTES:
                        raise ArtifactTooLarge("Artifact exceeds the 8MiB bound")
                    digest.update(chunk)
                    stream.write(chunk)
                stream.flush()
                os.fsync(stream.fileno())
            metadata = {"name": name, "size": size, "sha256": digest.hexdigest()}
            if existing is not None:
                if existing == metadata:
                    return metadata
                raise ArtifactConflict("Artifact already exists with different bytes")
            if target.is_symlink():
                raise BenchmarkResultError("Artifact target cannot be a symlink")
            os.replace(temporary, target)
            temporary = None
            return metadata
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

    def artifact_metadata(self, identifier: str, name: str) -> dict:
        metadata = self._existing_artifact(identifier, name)
        if metadata is None:
            raise BenchmarkResultError("Artifact does not exist")
        return metadata

    def read_artifact(self, identifier: str, name: str) -> bytes:
        """Read one bounded regular artifact after revalidating its path."""

        target = self.artifact_path(identifier, name)
        metadata = self.artifact_metadata(identifier, name)
        with target.open("rb") as stream:
            data = stream.read(MAX_ARTIFACT_BYTES + 1)
        if len(data) != metadata["size"] or _sha256_bytes(data) != metadata["sha256"]:
            raise BenchmarkResultError("Artifact changed while being read")
        return data

    def _verify_manifest(self, report: Mapping[str, object]) -> None:
        identifier = report["id"]
        for item in report["artifact_manifest"]:
            entry = dict(item)
            actual = self.artifact_metadata(identifier, entry["name"])
            if actual["size"] != entry["size"] or actual["sha256"] != entry["sha256"]:
                raise BenchmarkResultError(f"Artifact manifest does not match bytes: {entry['name']}")

    def save(self, report: Mapping[str, object]) -> dict:
        """Validate and immutably save a completed/failed/interrupted report."""

        value = validate_report(report)
        self._verify_manifest(value)
        serialized = _canonical(value)
        report_hash = _sha256_bytes(serialized)
        identifier = value["id"]
        with self.store.connection() as db:
            row = db.execute("SELECT report_sha256,report FROM benchmark_results WHERE id=?", (identifier,)).fetchone()
            if row is not None:
                if row[0] != report_hash or json.loads(row[1]) != value:
                    raise ArtifactConflict("Benchmark id already exists with different report")
                self._enqueue_archive(db,value)
                return deepcopy(value)
            try:
                db.execute(
                    "INSERT INTO benchmark_results(id,created_at,report_sha256,report) VALUES(?,?,?,?)",
                    (identifier, utcnow(), report_hash, serialized.decode("utf-8")),
                )
                self._enqueue_archive(db,value)
            except sqlite3.IntegrityError as error:
                raise ArtifactConflict("Benchmark id was concurrently imported") from error
        return deepcopy(value)

    @staticmethod
    def _enqueue_archive(db,value):
        # Core persistence and optional archival intent commit together. A
        # standalone store without the optional journal still works normally.
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cloud_outbox'").fetchone():
            from cloudops.cloud_journal import CloudJournal
            archive={key:value[key] for key in ('id','scenario','configuration','status','repetition','started_at','ended_at','duration_seconds','metrics','artifact_manifest')}
            CloudJournal._enqueue(db,'benchmark:'+value['id'],'benchmarks',archive,False)

    def get(self, identifier: str) -> dict | None:
        """Return a detached stored report, or ``None`` for an unknown id."""

        if not isinstance(identifier, str) or not _ID_RE.fullmatch(identifier):
            return None
        with self.store.connection() as db:
            row = db.execute("SELECT report FROM benchmark_results WHERE id=?", (identifier,)).fetchone()
        return deepcopy(json.loads(row[0])) if row is not None else None

    def list(self, limit: int = 100) -> dict:
        """Return bounded index summaries plus aggregate groups and definitions.

        Full reports can contain a large telemetry timeline and event history.
        The index therefore exposes only the fields needed to filter and render
        a run row; :meth:`get` remains the detail endpoint.  Aggregation still
        considers every retained report, rather than only the displayed page.
        """

        if not _is_int(limit) or not 1 <= limit <= 1000:
            raise BenchmarkResultError("Benchmark result limit is outside the bounded range")
        items = []
        aggregate_items = []
        with self.store.connection() as db:
            cursor = db.execute("SELECT report FROM benchmark_results ORDER BY created_at DESC,id DESC")
            for row in cursor:
                report = json.loads(row[0])
                if len(items) < limit:
                    items.append(self._index_item(report))
                aggregate_items.append({
                    "id": report["id"],
                    "scenario": report["scenario"],
                    "configuration": report["configuration"],
                    "status": report["status"],
                    "metrics": report.get("metrics", {}),
                })
        try:
            from benchmarks.analysis import aggregate

            groups = aggregate(aggregate_items)
        except (ImportError, KeyError, TypeError, ValueError):
            # Runtime images include the stdlib analysis module.  If an older
            # image does not, an explicit empty grouping is safer than making
            # up a comparison summary.
            groups = []
        return {
            "schema_version": SCHEMA_VERSION,
            "state": "available" if items else "not_run",
            "items": deepcopy(items),
            "groups": groups,
            "definitions": deepcopy(METRIC_DEFINITIONS),
            "artifacts_base": "/api/v1/benchmarks",
            "figures":[{'name':a['name'],'url':'/api/v1/benchmarks/'+r['id']+'/artifacts/'+a['name']} for r in items for a in r.get('artifact_manifest',[]) if a['name'].endswith('.png') and (a['name'].startswith('comparison-') or a['name'].startswith('integrated-timelines'))],
        }

    @staticmethod
    def _index_item(report: Mapping[str, object]) -> dict:
        """Project one stored report to the small list/index representation."""

        fields = (
            "schema_version", "id", "scenario", "configuration", "repetition",
            "started_at", "ended_at", "status", "duration_seconds", "metrics",
            "artifact_manifest",
        )
        return {field: deepcopy(report[field]) for field in fields if field in report}
