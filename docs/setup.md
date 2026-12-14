# Setup and Phase 10 runs

CloudOps is local-only: Docker Desktop Linux, kind, Kubernetes, Prometheus,
Metrics Server, the Python manager, React assets and the optional Floci
emulator run on this Windows laptop. No AWS, Azure or Google Cloud account,
credential, endpoint or billable service is required or permitted.

The current tested core runs `cloudops-runtime:0.10.0`. A normal resume
preserves the installed image; it does not rebuild or replace a working
deployment. Earlier Phase 9 evidence records manager `0.9.4` historically.

## One-time Windows prerequisites

Use Windows PowerShell 7, Python 3.12, Node.js/npm compatible with the pinned
dashboard (`Node >=22.12`), Git, kubectl 1.34.x and Docker Desktop with its
Linux/WSL2 engine. The laptop has limited shared memory; close unrelated
containers/applications and leave headroom before creating or benchmarking the
three-node cluster. Do not change Docker/WSL global memory settings as a
benchmark workaround.

From the repository root, bootstrap the repository environment:

```powershell
.\scripts\Setup.ps1
```

The setup script creates/updates `.venv` from the pinned development lock and
installs the repository-local kind tool. If the wrapper reports that `.venv` is
missing, complete this step before using `Start-CloudOps.ps1` or
`Stop-CloudOps.ps1`.

Benchmark-only host dependencies are pinned separately and do not change the
runtime lock:

```powershell
.\.venv\Scripts\python.exe -X utf8 -m pip install --requirement requirements-benchmark.lock.txt
```

The tested benchmark pins include Locust `2.48.0`, matplotlib `3.11.2` and
their locked transitive dependencies. Do not install benchmark extras during a
normal platform resume.

For an empty checkout with no `cloudops` kind cluster, the explicit create
path builds the ignored production dashboard assets with the committed
`dashboard/package-lock.json`, then creates and deploys the platform:

```powershell
.\scripts\Start-CloudOps.ps1 --create
```

This path is refused when `cloudops` already exists. It runs `npm.cmd ci` and
`npm.cmd run build` inside `dashboard` before building runtime images, deploys
monitoring → router → manager, verifies actual core health, and only then
attempts the resource-gated optional Floci deployment. It does not simulate
reproducibility by deleting a working cluster.

## Normal lifecycle

Use the lifecycle command for a read-only check, safe resume, health report and
non-destructive stop:

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts\platform.py check
.\scripts\Start-CloudOps.ps1 --dashboard
.\.venv\Scripts\python.exe -X utf8 scripts\platform.py health
.\scripts\Stop-CloudOps.ps1
```

`start` verifies the Linux Docker engine, repository ownership, the explicit
`work/cloudops.kubeconfig`/`kind-cloudops` context and exactly these kind node
containers:

```text
cloudops-control-plane
cloudops-worker
cloudops-worker2
```

It starts only stopped, label-verified owned nodes, waits for all nodes,
reconciles verified node IPs and launches the loopback-only access helper. It
does not redeploy healthy services, alter unrelated containers (including
n8n), delete PVCs or change global configuration. `health` checks actual node
and pod readiness/placement, probes/resources, metrics.k8s.io, Prometheus
targets, scoped RBAC and loopback HTTP readiness. `stop` preserves node files
and PVCs; it attempts authenticated traffic/fault-window/fixed-two cleanup,
then stops only the owned helper/nodes. A failed manager cleanup is reported
as unconfirmed and retained in `work/platform-stop-recovery.json`.

See [platform lifecycle details](platform-lifecycle.md) and
[operations](operations.md) for the ownership and safety boundaries.

## Sequential benchmark matrix

Run benchmarks only after `platform.py health` passes and the primary agent has
confirmed the current live state. The matrix owns a repository lock and runs
cells sequentially on the shared laptop; do not start another cell, Locust
process or mutating verifier concurrently.

The authoritative three-repetition plan is:

| Family | Configurations | Cells |
| --- | --- | ---: |
| Scaling | `fixed`, `hpa`, `custom` | 9 |
| Routing | `round_robin`, `least_connections`, `adaptive` | 9 |
| Healing | `native`, `assisted` × `crash`, `unresponsive`, `unhealthy`, `repeated`, `cpu_pressure`, `memory_pressure`, `bad_rollout` | 42 |
| Integrated | `adaptive` | 3 |

Run one family at a time; each command resumes from retained valid results and
does not erase failed/incomplete attempts:

```powershell
.\.venv\Scripts\python.exe -X utf8 -m scripts.benchmark_matrix --only scaling --repetitions 3
.\.venv\Scripts\python.exe -X utf8 -m scripts.benchmark_matrix --only routing --repetitions 3
.\.venv\Scripts\python.exe -X utf8 -m scripts.benchmark_matrix --only healing --repetitions 3
.\.venv\Scripts\python.exe -X utf8 -m scripts.benchmark_matrix --only integrated --repetitions 3
```

The short harness check is separate and must not be presented as a comparison:

```powershell
.\.venv\Scripts\python.exe -X utf8 -m scripts.benchmark --scenario pilot --configuration fixed --repetition 1
```

Scaling and integrated cells use the runner's recorded warmup/ramp/spike/heavy/
decreasing/quiet stages; routing and healing have their own bounded schedules.
Read [benchmark methodology](benchmark-methodology.md) for exact timings,
metric definitions, coverage rules and validity requirements. A pilot or one
successful cell is not a Phase 10 gate. Do not claim superiority, recovery
speed or efficiency without three matched valid repetitions and retained raw
CSV/JSON evidence.

If a run is intentionally interrupted, retain its result and progress files,
then remove only the exact stop flag after the Locust/runner process has
exited before resuming the same matrix command:

```powershell
New-Item work\benchmarks.stop -ItemType File -Force
# after the runner exits:
Remove-Item -LiteralPath work\benchmarks.stop -Force
```

The matrix skips only completed, cleanup-clean cells; failed, incomplete and
censored attempts remain inspectable. Export existing evidence without
contacting the cluster:

```powershell
.\.venv\Scripts\python.exe -X utf8 -m benchmarks.report --root results\benchmarks
```

The exporter writes derived summaries/graphs only from retained run artifacts;
it does not invent missing values or overwrite individual attempts.

## Sleep, lid and power boundary

Long experiments require the laptop to remain on AC power with the lid open, or
an explicitly provided process-scoped keep-awake helper whose heartbeat is
recorded under `work/phase10-keepawake.status`. Use that guard only while the
run is active and release it afterward. If no verified helper/heartbeat exists,
do not claim sleep prevention; pause/retain the interrupted attempt and resume
later. Do not change Windows lid-close behavior or permanent `powercfg`
settings, and do not treat a run interrupted by suspend as a valid comparison.
