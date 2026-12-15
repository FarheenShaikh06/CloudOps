# Benchmark result exports

`benchmarks.report` is an offline exporter for retained benchmark evidence. It
does not start Locust, contact Kubernetes, query Prometheus, or manufacture a
missing observation. The primary runner writes each attempt below
`results/benchmarks/<run-id>/`; this exporter reads only those existing
`result.json` files and optional sibling raw CSV files.

Run it from the CloudOps output directory:

```text
python -m benchmarks.report --root results/benchmarks
```

The root must already exist and must not itself be a symlink. The command
writes only direct children of that root:

* `summary.json` — schema-versioned index, aggregate groups, definitions and
  `artifacts_base`. Index items retain identity, timing/status, metrics,
  coverage, validation, limitations, artifact metadata and a raw
  `<run-id>/result.json` reference (plus the same-origin `result_url` form).
  Large `conditions`, `events`,
  `initial_pods` and `timeseries` payloads stay in each run's full report.
* `runs.csv` — every readable attempt, including failed, interrupted,
  censored, invalid and `pilot` attempts. A missing metric is an empty cell;
  it is never converted to zero.
* `comparisons.csv` — completed-run group means, sample standard deviations and
  valid `n`, using the shared `benchmarks.analysis.aggregate` calculation.
  Failed-only groups remain in `summary.json` for attempt accounting but do
  not appear as a completed comparison row. Pilot attempts are listed in the
  index and CSV but excluded from comparative groups.
* `comparison-scaling.{png,svg}`, `comparison-routing.{png,svg}` and
  `comparison-healing.{png,svg}` when the corresponding actual completed
  observations exist, plus `integrated-timelines.{png,svg}` for retained
  integrated timelines. Figures are standalone Agg-rendered files; no preview
  series are added when a scenario has no data.
* `report-manifest.json` — generated export names and parse/plot warnings.

The current runner schedules are the source of truth for the measured window.
Scaling uses `warmup 30s/1 user`, `normal 30s/1`, `ramp 30s/4`, `spike
30s/12`, `heavy 60s/12`, `decreasing 30s/3` and `quiet 150s/0` (330 seconds
measured after warm-up). Integrated uses `20/1`, `20/1`, `20/4`, `20/12`,
`40/12`, `20/3`, `130/0` for those same stage names (250 seconds measured).
Routing uses `warmup 30s/8` followed by `unequal_backends 90s/8`; healing uses
`warmup 20s/4` followed by `failure_under_load 160s/4`. The pilot is
`warmup 5s/1` plus `pilot 15s/2` and is a harness smoke check, not a
comparative observation. In particular, the normal stage is one user and the
decreasing stage is three users; older proposal timings must not be inferred
from these exports.

## Measurement contract

The report uses the runner's persisted schedule and the standard-library
analysis module:

* The measured interval begins after the declared warm-up and ends at the end
  of the saved stage schedule. Consequently, request throughput is attempted
  requests divided by that full interval, including a configured quiet stage;
  quiet contributes no request rows. Successful throughput is reported
  separately.
* Percentiles use exact R-7 linear interpolation over measured raw request
  latencies. p95 is unavailable below the runner's declared sample threshold
  (20 requests) and p99 below 100; unavailable values remain `null`/blank.
* Resource and replica integrals are left-held from actual telemetry samples.
  Each held interval is capped at 16 seconds, and `coverage` records observed
  duration/fraction. An unobserved interval is not filled with zero.
* Availability probe success, workload request success and Kubernetes
  readiness are separate observations. Their fields must not be substituted
  for one another.
* Healing detection and verified recovery are persisted incident durations.
  `failure_detection_seconds` is the own detection duration of the first
  chronologically detected related incident; `recovery_seconds` is the maximum
  finite recovery duration among matched incidents, with all individual
  incidents retained in the raw report. The injection-request delay is a
  separate metric. An unknown onset, failed attempt or right-censored recovery
  remains null. A bad-rollout run can be `completed` while its
  `fault.automatic_recovery_censored_at_seconds` marker makes automatic recovery
  unavailable; it is not plotted as native/custom automatic success.
* Per-pod distributions count the measured request rows by their recorded
  `backend_pod` (with a separate successful-request distribution when saved),
  while `backend_uid` remains the identity evidence for replacements. They are
  observed routing outcomes, not a balanced or synthesized estimate.
* Pressure observations require actual fresh Metrics Server samples at or above
  0.8 of the pod limit for two distinct samples and at least 10 seconds;
  recovery uses two observations below 0.7. Missing/stale samples remain
  unavailable. The runner records bounded CPU-pressure execution, memory-pressure
  baseline/allocation/110 MiB target evidence, and the pressure exec exit code.
* Group means and sample SD are calculated across completed attempts with a
  finite value for that metric. A group with fewer than three valid runs is
  labelled inconclusive in figures and receives no fabricated variability;
  one-run SD is blank.

Routing figures use the real `conditions.conditioned_backend` identity and
the measured `backend_pod` values in retained request rows. They show the
conditioned share and p95 latency for that backend, the other backends and the
overall request stream. If identity or rows are unavailable, the value is
omitted rather than treated as zero.

Integrated reports also expose `validation.integrated`: scale-up, new-pod
successful traffic, custom downscale, matching incident resolution, SNS/SQS
receipt processing, matching S3 pod identity and matching CloudWatch event. A
completed load schedule with `validation.integrated.passed == false` is not an
all-components pass. The receipt shape is the persisted journal object
(`message_id`, `event_id`, `received_at`, `state`, `attempts`, `error`); the
incident-open ID is `incidents:<id>:open`, and the archive response must retain
matching `event_id`, kind, record ID and pod UID. Dashboard rendering remains a
separate browser-evidence checkpoint.

The scaling figure covers p95 latency, attempted throughput, failure rate,
application CPU, application memory and desired replica-seconds. The healing
figure separates native and assisted observations by fault case and draws
only finite detection/recovery values. The integrated figure preserves each
completed run's actual RPS and ready/desired-replica timeline; gaps remain
unconnected.

## Reviewing exports safely

Use `summary.json` for the bounded index and groups, `runs.csv` to audit every
attempt, and a run's full `result.json`/artifact manifest for conditions,
events, telemetry and raw evidence. A `not_run` state means no readable run
report was found; parser warnings identify malformed reports without hiding
the attempt from `runs.csv`. Rerunning the command refreshes only derived
root exports. It never mutates a cluster or the retained per-run evidence.

## Measured matrix results

Offline validation reproduced the request and resource calculations for all
63 primary cells. The collection includes 64 completed attempts (including
the pilot), four failed attempts and two interrupted attempts. It includes
original reports and hashes for the three post-restart trials excluded for
same-worker placement. The pilot and six failed or interrupted attempts are
excluded from comparative statistics.

| Experiment | Configuration | Repetitions | Mean run p95 (ms) | Sample SD (ms) |
| --- | --- | ---: | ---: | ---: |
| Scaling | fixed | 3 | 417.46 | 3.88 |
| Scaling | hpa | 3 | 429.56 | 45.23 |
| Scaling | custom | 3 | 412.35 | 109.08 |
| Routing | round robin | 3 | 374.65 | 5.67 |
| Routing | least connections | 3 | 370.39 | 7.18 |
| Routing | adaptive | 3 | 371.30 | 30.79 |
| Integrated | adaptive | 3 | 289.95 | 63.20 |

All scaling and routing trials returned zero measured request failures.
HPA and custom scaling reached four replicas and returned to two. The
custom scaling dispersion and the small routing differences limit any ranking
on this laptop. The routing figure retains the conditioned backend's traffic
share separately from overall latency.

All three assisted bad rollouts produced a verified CloudOps rollback. Mean
recovery after detection was 39.53 seconds (n=3). All three native bad rollouts
were censored at their 90-second observation cutoff before operator cleanup.
Crash and repeated-failure reports distinguish Kubernetes recovery from
CloudOps actions. Pressure reports retain trials below the detection threshold
and omit inapplicable recovery measurements.

The integrated runs measured 8,770 requests and four failures in total. Each
reached four replicas, served successful requests from newly created pods,
returned to two under the custom controller, resolved the injected incident
and verified its matching SNS/SQS, Logs and S3 records.

See [the summary](../results/benchmarks/summary.json),
[all attempts](../results/benchmarks/runs.csv),
[comparison statistics](../results/benchmarks/comparisons.csv) and
[offline validation](../evidence/phase10-benchmark-validation.json). Changes
in node placement at the checkpoint and the measured Floci memory-cap
adjustment are documented with the [benchmark methodology](benchmark-methodology.md).
