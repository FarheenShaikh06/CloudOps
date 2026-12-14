# Benchmark result and artifact format

CloudOps benchmark results are measured evidence, not model output. The
runner writes raw Locust requests and time-aligned telemetry first, then
imports one immutable result record into `BenchmarkResults`. SQLite remains
the authoritative index; raw evidence is stored below `/data/benchmarks` in
the manager container (a temporary directory is used by tests).

## Result record

Schema version `1` requires these top-level fields:

```json
{
  "schema_version": 1,
  "id": "scaling-custom-1-20261214T120000Z",
  "scenario": "scaling",
  "configuration": "custom",
  "repetition": 1,
  "started_at": "2026-12-14T12:00:00+00:00",
  "ended_at": "2026-12-14T12:06:00+00:00",
  "status": "completed",
  "duration_seconds": 330,
  "conditions": {},
  "metrics": {},
  "per_pod_distribution": {},
  "events": {"incidents": [], "actions": [], "decisions": []},
  "validation": {},
  "limitations": [],
  "artifact_manifest": []
}
```

`scenario` is one of `pilot`, `scaling`, `routing`, `healing` or
`integrated`. `status` is `completed`, `failed` or `interrupted`; an aborted
run is retained rather than omitted. Timestamps must include a timezone and
`ended_at` cannot precede `started_at`. IDs and configurations are bounded
slugs; path separators and traversal are not accepted.

`metrics` values are finite numbers or `null`. Null means that the source did
not provide a valid observation; it is not replaced with zero. When request
counts are present, `successful_requests + failed_requests` must equal
`requests`. A supplied `request_failure_rate`, per-pod distribution or status
distribution must agree with those counts. No field requires a positive
throughput, improvement or recovery action: a measured zero, unavailable
value or failed attempt is valid evidence when represented honestly.

`conditions` should record the source revision and dirty-tree state, image
references/digests, node UIDs, resource requests/limits, initial replica
state, routing/scaling/healing ownership, Floci state, load stages, seed,
warmup/stabilization and timing. Do not include credentials, Secret values or
references, tokens, cookies, kubeconfigs, authorization headers or private
keys. Obvious secret-bearing field names are rejected by the importer.

`events` contains the SQLite incident/action/decision rows associated with the
run. `validation` records raw and measured request counts, telemetry sample
counts, coverage and any explicit collection limitation. `limitations` is a
human-readable list; it must preserve shared-host, sampling, censoring and
missing-data qualifications.

## Raw artifact contract

Artifact names are simple basenames with one of these extensions only:
`.csv`, `.json`, `.jsonl`, `.png`, `.svg`. HTML, JavaScript, archives,
traversal, path separators and symlink targets are rejected. Each artifact is
limited to 8 MiB; the result summary is limited to 512 KiB. The writer uses a
same-directory temporary file, flushes/fsyncs it and atomically replaces a
new target. A second write with the same run/name is idempotent only when its
size and SHA-256 are identical; different bytes are rejected.

Each manifest item is verified against the stored bytes before the result is
inserted:

```json
{"name": "requests.csv", "size": 12345,
 "sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"}
```

The primary API adapter should upload/write artifacts before submitting the
result metadata. `BenchmarkResults.write_artifact()` is the bounded streaming
writer; `artifact_path()` is only a validated path helper and does not itself
write bytes. `artifact_metadata()` and `read_artifact()` re-check regular-file
containment and the actual digest.

## Persistence and API shape

`BenchmarkResults` adds a `benchmark_results` table through the existing
`Store.connection()` writer and does not change SQLite `user_version`. A
report ID is immutable: the same ID and identical canonical report are
idempotent; a different report or artifact hash is rejected. Reopening the
manager/Store retains completed, failed and interrupted records.

The list adapter returns:

```json
{
  "schema_version": 1,
  "state": "available",
  "items": [],
  "groups": [],
  "definitions": {},
  "artifacts_base": "/api/v1/benchmarks"
}
```

An empty store has `state: "not_run"`. `items` are bounded index summaries:
they retain run identity, timing/status, metrics and artifact metadata, while
large `conditions`, `events`, `coverage` and `timeseries` values are available
from `GET /api/v1/benchmarks/{id}`. `groups` are calculated from every retained
report (not only the displayed index page) using the standard-library
`benchmarks.analysis.aggregate` function; incomplete attempts remain counted
in each group's `attempts` and `incomplete_runs`. The API must expose explicit
unavailable/null values and must not synthesize placeholder benchmark results.
