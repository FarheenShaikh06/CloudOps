# CloudOps benchmark methodology

This document describes the benchmark harness and the interpretation rules for
Phase 10. It is an execution guide, not a performance claim. A run is evidence only
when its raw Locust rows, telemetry snapshots, configuration, status and artifact
manifest are retained. Functional scaling/routing/recovery checks are not substituted
for comparative benchmark repetitions.

## Scope and execution contract

The benchmark runner is host-side and targets only the repository-owned loopback
tunnels: the authenticated manager API and the custom router. It uses the existing
bounded sample `/work` endpoint, Kubernetes/Prometheus observations, the existing
protected fault window, and local Floci archival when explicitly enabled. It does
not accept arbitrary URLs, public cloud endpoints, synthetic Prometheus samples, or
unbounded users.

Experiments are sequential on the shared 8 GiB Windows laptop / Docker VM. Before
each run, the runner records the source revision, image identifiers, node/pod UIDs
and placement, resource requests/limits, mode policy, router strategy, host
memory, Kubernetes node resource observations, stage schedule, seed and local-cloud state. It verifies the dedicated
three-node kind cluster, two-worker placement, healthy monitoring, ready backends,
no active incident and one scaling owner. The finalizer returns the workload to
fixed two replicas, restores test controls and rollout templates, removes temporary
connections, and records cleanup errors.

The current host-side benchmark dependency pins are Locust 2.48.0 and matplotlib
3.11.2. These are benchmark-only tools; the runtime dependency lock remains
unchanged. Results live under `results/benchmarks/<run-id>/` and include the run
manifest, request CSV, telemetry JSONL, Locust exports, summary JSON and artifact
hashes.


Use `python -m scripts.benchmark_matrix --one` to run the first incomplete trial
and pause after its success and cleanup. Review, commit and push the trial's
artifact directory before invoking the command again. A failed acceptance check
stops execution for diagnosis and leaves its measurements available.

The resumed healing and integrated measurements follow the Dec 15 host restart.
The persisted Floci workload did not fit the earlier 64 MiB cap, so the resumed
runs use a 128 MiB cap on the same single-replica Floci deployment and persistent volume. The
CloudOps runtime images and the Locust workload protocol remain fixed across
this checkpoint. Treat shared-VM resource comparisons across it accordingly.

## Current load stages

The authoritative stage schedule is the one in `scripts/benchmark.py`, not an older
planning draft. Scaling runs currently use:

| Stage | Duration | Users | Included in measured interval? |
| --- | ---: | ---: | --- |
| `warmup` | 30 s | 1 | No |
| `normal` | 30 s | 1 | Yes |
| `ramp` | 30 s | 4 | Yes |
| `spike` | 30 s | 12 | Yes |
| `heavy` | 60 s | 12 | Yes |
| `decreasing` | 30 s | 3 | Yes |
| `quiet` | 150 s | 0 | Replica/resource observation only |

The current schedule intentionally uses **normal = 1 user** and **decreasing = 3
users**. An older proposal used normal = 2 and decreasing = 4; those values must not
be mixed into current result comparisons. The path is
`/work?delay_ms=200&cpu_ms=5`, with a 50 ms closed-loop wait and a maximum of 12
users. The runner records the limitation that closed-loop users control matched
concurrency, not a fixed offered-arrival rate. For all scaling modes, keep the
same path, limits, initial replicas and router strategy. Fixed, HPA and custom are
three independent owners; an HPA must not coexist with custom/fixed writes.

Routing runs currently use a 30 s, 8-user warm-up followed by 90 s and 8 users in
`unequal_backends`, with `/work?delay_ms=50&cpu_ms=50`. The runner conditions one
validated owned sample pod with a bounded real CPU workload for at most 145 s and
records its name, UID and node. Requests measured for the comparison still traverse
the router. Round robin, least connections and adaptive each require matched
repetitions and a fresh/quiet router state; stale process-local EWMA/circuit/cursor
state must not silently favor one strategy.

Integrated runs use the same bounded work path but a separate recorded schedule:
20 s warm-up/1 user, 20 s normal/1, 20 s ramp/4, 20 s spike/12,
40 s heavy/12, 20 s decreasing/3, then 130 s quiet/0 (270 s total).
An unhealthy readiness fault is requested after 75 s. The controller remains in
custom mode during post-measurement verification; explicit fixed-mode cleanup
is never counted as automatic scale-down.

Healing runs currently use a 20 s, 4-user warm-up followed by 160 s and 4 users in
`failure_under_load`, with `/work?delay_ms=100&cpu_ms=5`. The existing runner supports
bounded `crash`, `unresponsive`, `unhealthy`, `repeated`, `cpu_pressure`,
`memory_pressure` and `bad_rollout` cells through the armed window. Native and
assisted cells keep the same load and fault, differing only in custom healing
ownership. The planned matrix is 63 primary attempts: 9 scaling (three owners ×
three repetitions), 9 routing (three strategies × three), 42 healing (seven
faults × native/assisted × three) and 3 integrated runs. The pilot remains a
separate smoke check. Preserve every completed result, including an unfavorable
one; do not rerun a completed attempt merely to seek a favorable outcome.

Resource pressure must use actual pod work/usage and fresh Metrics Server samples;
a missing or stale sample is unavailable, never zero. The detector requires a
pod-limit fraction of at least 0.8 for two distinct fresh samples and at least
10 seconds; recovery requires two healthy observations below 0.7. CPU pressure
uses a bounded 75-second workload. Memory pressure first requires an observed
baseline at or below 56 MiB, then records the actual baseline, allocation and
110 MiB target with an allocation capped at 80 MiB for 65 seconds. The saved
`validation.pressure_exec_exit_code`, selected pod UID and incident evidence are
part of the pressure attribution; a failed exec or missing expected incident is
not a valid completed healing observation. Bad-rollout recovery must preserve the
native no-rollback baseline and use guarded verified-template rollback only in the
assisted cell.

The short `pilot` shape (5 s warm-up, 1 user; 15 s pilot, 2 users; 100 ms delay and
5 ms CPU) is a harness smoke check only. It does not satisfy a three-repetition
scenario and must not be presented as a strategy comparison.

## Repetitions and reset rules

Run at least three valid repetitions for every primary configuration wherever the
laptop remains within its resource budget. Use a balanced/cyclic configuration order
to reduce thermal, cache and time-of-day bias. A preflight failure is retained as a
`failed_preflight` attempt but does not count as a valid repetition. A runtime
failure, cleanup failure, missing telemetry interval or unfinished scale/recovery is
retained with status and reason; it is never deleted or rerun under the same ID.

Before a measured interval:

1. Stop old Locust and conditioner processes and verify their targets are gone.
2. Restore fixed two, the original sample template/probes and disabled test window;
   wait for Deployment readiness and router discovery to converge.
3. Verify the mode transition and HPA ownership, then apply exactly one selected
   mode. Set the requested router strategy only after the router is ready.
4. For routing, reset/restart the single router process or use a guarded reset while
   no work is active. Prometheus counters are not reset; run timestamps and query
   windows establish the baseline.
5. Capture a fresh environment/pod snapshot, then warm up. Warm-up rows remain in
   raw artifacts but are excluded from measured latency and throughput.

Observation GETs may use short, logged retries. Mutations (mode changes, HPA,
faults, probe patches, rollback and archive writes) must not be retried after an
ambiguous response. The runner saves a partial manifest after each stage so an
interrupted session remains inspectable.

## Saved run schema

Every `result.json` contains a stable run ID, scenario, configuration, repetition,
status, timestamps, duration, conditions, limitations, metrics, per-pod distributions,
resource coverage, time series, event/incident/action rows and an artifact manifest.
Each raw request row records stage, elapsed time, status, success, exception,
response time and the router-selected backend identity. Backend pod names are
display labels; UIDs are required for identity across replacements.

Telemetry JSONL records, at minimum, elapsed time, desired/ready/available replicas,
application CPU and memory, incoming rate, availability probe result, backend
eligibility, node/pod readiness and resource completeness. Incident and action rows
retain native/custom actor attribution, actual onset/detection/action/recovery times,
failed action outcomes and unresolved/censored states.

The API exposes an index at `GET /api/v1/benchmarks` and a full saved summary at
`GET /api/v1/benchmarks/{id}`. Artifact links use the protected same-origin route
`/api/v1/benchmarks/{id}/artifacts/{name}`. A missing result index is shown in the
dashboard as “Not run”; it is not filled with preview numbers.

## Metric definitions

For each measured stage and run, `n_attempts` is every request that began. An HTTP
response or bounded transport exception is completed; only expected HTTP 200 is a
success for the current `/work` workload. `failure_rate = failed_attempts /
n_attempts`. Report status classes and transport errors separately.

Mean, median, p95 and p99 latency use the raw elapsed request times. Percentiles use
R-7 interpolation over sorted values (`h = (n - 1)q`, linearly interpolate adjacent
values). p95/p99 are unavailable with insufficient samples rather than estimated.
Attempted throughput is attempts divided by the actual measured interval;
successful throughput is successful requests divided by that interval. Aggregated
comparisons retain each run and report valid `n`, mean, standard deviation and range;
they do not pool all requests from all repetitions into one favorable percentile.

Raw request rows retain both the router-selected backend name and UID. The current
CSV distribution keys are the observed backend labels (a missing header is kept as
`none` and is not assigned to a pod); use the retained UID when comparing across
replacement events. Resource values are integrated only
across contiguous, fresh observations: ready-replica-seconds, CPU core-seconds and
memory byte-seconds use a left-held sample over the next sample interval. Gaps are
reported in coverage and are never filled with zero. Average resources are the
integral divided by covered time.

Scaling response is retained as telemetry and decision/event history, with derived
first scale-up and post-quiet scale-down values where observed. Recovery reports
fault-applied time, real Kubernetes onset when supplied, incident detection, action
submission and verified recovery. `failure_detection_seconds` is the own
`detection_seconds` value of the first chronologically detected related incident;
`recovery_seconds` is the maximum finite recovery duration among the matched
incidents, while every individual incident remains in `events` and its IDs in
`validation.incident_ids`. `detection_from_injection_request_seconds` is a separate
fault-request delay. A timeout, missing onset or right-censored native bad-rollout
recovery remains null; the explicit
`fault.automatic_recovery_censored_at_seconds` marker can occur on an otherwise
completed load run. Service availability (router probe and at least one eligible
backend), request success, and Kubernetes readiness are distinct series.

For Experiment D, `validation.integrated` must retain these actual checks:
`automatic_scale_up_observed`, `new_pod_received_successful_requests`,
`custom_automatic_scale_down`, `matching_incident_resolved`,
`sns_sqs_processed`, `s3_matching_pod_uid`, `cloudwatch_matching_event` and the
combined `passed` flag. The matching Floci receipt comes from
`GET /integrations` → `journal.receipts[]` and has
`message_id`, `event_id`, `received_at`, `state`, `attempts` and `error`; the
incident-open event ID is `incidents:<id>:open` and must be `processed` with no
error. Its archive key is
`incidents/<event_id with ':' replaced by '-'>.json`; the returned object has
`key`, `sha256` and `content`, whose `event_id`, `kind`, record ID and pod UID
must match the run. The matching CloudWatch event is checked by the same event ID.
The integrated runner does not itself render the dashboard; retain the separate
rendered-browser checkpoint/evidence before claiming the dashboard component of D.

## Interpretation and dashboard rules

A completed bounded CPU/memory workload is retained even if the actual resource
samples never sustain the unchanged detector threshold. Such runs record
`validation.healing.condition_achieved=false`; absence of a pressure incident is
then expected, and detection/recovery durations remain null with a reason.
Injection validity and fresh measurement availability remain required. A run
that truly sustains the threshold but is missed by the detector remains a
functional failure. Do not rerun a valid non-trigger outcome to obtain a
preferred result or hide its latency/resource measurements.

The Evaluation page shows all saved attempts, including failed, running, incomplete
and censored runs. Group summaries display attempts, completed runs, incomplete runs,
valid `n` and standard deviation. A null metric renders as unavailable with its
reason; it is never rendered as `0`, and no line segment bridges a missing timeline
sample. Artifact CSV/JSON/graph links point to the persisted run, and detail views
show conditions, limitations, per-pod distribution, coverage, event rows and actual
replica/resource timelines.

No claim that CloudOps is faster, more efficient, or more resilient is permitted
without the corresponding three matched repetitions and retained raw artifacts. A
native restart that recovers before custom action remains native recovery. If an
existing strategy outperforms CloudOps, preserve that result and explain only what
the recorded conditions support.

Recovery comparisons use the detector's Kubernetes-onset-to-detection and
detection-to-verified-recovery intervals, measured within the Linux cluster.
The separate host-request-to-detection wall-clock estimate is affected by host/VM
clock alignment. A pre-recovery probe recorded host-minus-server bounds of
[-2.3353, -1.1673] seconds; retain evidence/phase10-clock-alignment.json and the
original timestamps. Do not interpret the cross-clock estimate as a precise
recovery speedup. Locust request latencies and its load stages use a monotonic
clock. Raw benchmark artifacts have Git text conversion disabled to preserve
their measured bytes and archival SHA-256 values across checkouts.
