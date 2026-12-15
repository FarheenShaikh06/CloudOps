# Launching, benchmarking and stopping the local platform

Run commands from the CloudOps repository. The repository owner record,
`work/cloudops.kubeconfig` and explicit `kind-cloudops` context identify the
dedicated cluster. The normal lifecycle preserves its node containers,
volumes/PVCs and unrelated Docker workloads. It never recreates a functioning
cluster.

The source/runtime target is `cloudops-runtime:0.10.2`. The measured Phase 10 matrix used `0.10.0`. A retained live
installation can still report manager `0.9.4` until a deliberate fresh
installation/deployment; normal `start` does not rebuild or silently replace
healthy components.

## Prerequisites and first installation

Use the repository setup once on a clean checkout:

```powershell
.\scripts\Setup.ps1
```

The PowerShell lifecycle wrappers require `.venv\Scripts\python.exe` and give
that setup path when it is absent. For an actually absent `cloudops` cluster,
the explicit first-install path is:

```powershell
.\scripts\Start-CloudOps.ps1 --create
```

`--create` installs the pinned Python dependencies, runs `npm.cmd ci` and
`npm.cmd run build` under `dashboard`, creates the three-node kind cluster,
deploys core/monitoring/router/manager, verifies actual core health, and then
attempts the resource-gated optional Floci deployment. It refuses to operate
as a rebuild path when `cloudops` already exists. See [setup and Phase 10
runs](setup.md) for benchmark-only dependencies and the full matrix.

## Resume the existing installation

The safe, repository-scoped sequence is:

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts\platform.py check
.\scripts\Start-CloudOps.ps1
.\.venv\Scripts\python.exe -X utf8 scripts\platform.py health
```

`check` is read-only. `start` verifies Docker's Linux engine, calls the owner
guard before existing node operations, validates the exact kind/cloudops labels
on `cloudops-control-plane`, `cloudops-worker` and `cloudops-worker2`, starts
only stopped owned nodes, waits for all nodes Ready, reconciles verified node
IPs and launches the existing loopback-only access helper. It does not install
benchmark extras, rebuild images, apply healthy manifests, scale workloads or
touch unrelated containers such as n8n.

Docker Desktop may remain running. If it is not responding on Windows, the
platform command starts it hidden only from the official installed Docker
Desktop path and waits for the Linux engine; it does not change Docker/WSL
global settings. If Docker is in Windows-container mode, switch to Linux
containers manually.

The helper binds only `127.0.0.1` and owns only its child port-forwards. Its
state records the actual helper PID even when a Windows `.venv` launcher PID
differs. Unknown PIDs and occupied independently opened ports are left alone.

Optional dashboard launch:

```powershell
.\scripts\Start-CloudOps.ps1 --dashboard
```

The one-use authenticated launcher avoids displaying administrator credentials.
Expected local URLs are dashboard/manager `http://127.0.0.1:18083/`, router
`http://127.0.0.1:18081/`, sample `http://127.0.0.1:18080/` and Prometheus
`http://127.0.0.1:18090/`. Metrics Server and Floci are checked in-cluster by
`health`; they are not implied to have host tunnels.

## Optional Floci pause/resume

Floci is optional and local-only. If its delivery layer is enabled and host
memory needs to be reclaimed, pause delivery through the dashboard first, then
scale only the owned optional deployment:

```powershell
kubectl --kubeconfig work/cloudops.kubeconfig --context kind-cloudops `
  -n cloudops-services scale deployment/floci --replicas=0

# After resuming, re-enable integration in the dashboard, then:
kubectl --kubeconfig work/cloudops.kubeconfig --context kind-cloudops `
  -n cloudops-services scale deployment/floci --replicas=1
kubectl --kubeconfig work/cloudops.kubeconfig --context kind-cloudops `
  -n cloudops-services rollout status deployment/floci --timeout=120s
```

The Floci PVC is retained. No host AWS endpoint, cloud credential, default
AWS CLI or unallowlisted Boto3 client is used. Default kindnet egress is not
claimed to be a firewall; the source-level endpoint guards remain fail-closed.

## Sequential Phase 10 experiments

Install benchmark-only pins once, after the normal `.venv` setup:

```powershell
.\.venv\Scripts\python.exe -X utf8 -m pip install --requirement requirements-benchmark.lock.txt
```

Confirm a read-only platform health report before starting. Run one matrix
family at a time; never run Locust, a second matrix process or another
mutating verifier concurrently:

```powershell
.\.venv\Scripts\python.exe -X utf8 -m scripts.benchmark_matrix --only scaling --repetitions 3
.\.venv\Scripts\python.exe -X utf8 -m scripts.benchmark_matrix --only routing --repetitions 3
.\.venv\Scripts\python.exe -X utf8 -m scripts.benchmark_matrix --only healing --repetitions 3
.\.venv\Scripts\python.exe -X utf8 -m scripts.benchmark_matrix --only integrated --repetitions 3
```

The matrix lock, `work/benchmark-matrix.json`, per-run directory and raw
Locust/telemetry artifacts support interruption and resume. Completed,
cleanup-clean cells are skipped; failed, incomplete and censored attempts are
retained. Do not remove `results/benchmarks` to make a matrix appear complete.
The short pilot is only a harness smoke check:

```powershell
.\.venv\Scripts\python.exe -X utf8 -m scripts.benchmark --scenario pilot --configuration fixed --repetition 1
```

It is not a comparison or Phase 10 acceptance gate. Exact schedules, valid
metric definitions, three-repetition requirements and no-fabrication rules are
in [benchmark methodology](benchmark-methodology.md). Export already-saved
results without contacting Kubernetes:

```powershell
.\.venv\Scripts\python.exe -X utf8 -m benchmarks.report --root results\benchmarks
```

If a run needs to stop, create the exact scoped flag and wait for the runner to
exit before clearing it:

```powershell
New-Item work\benchmarks.stop -ItemType File -Force
# after the runner has exited:
Remove-Item -LiteralPath work\benchmarks.stop -Force
```

## Stop without deleting data

Use the wrapper after stopping active demonstration traffic where possible:

```powershell
.\scripts\Stop-CloudOps.ps1
```

`stop` first attempts authenticated manager operations quietly: stop controlled
traffic, disable the fault window and restore fixed two replicas. It then asks
the verified access helper to exit through `work/local-access.stop`, and stops
only running, label-verified owned node containers with `docker stop --time 30`.
It never kills an arbitrary listener/PID, deletes a PVC, deletes the kind
cluster or touches unrelated containers. The sanitized
`work/platform-stop-recovery.json` record is retained.

If the manager Secret/API is unavailable or any cleanup request fails, the
command returns `ok: false` with a warning and does not claim that traffic or a
fault window was disarmed. Resume the platform, inspect the record, and verify
the manager state before new fault/benchmark work. A helper PID that cannot be
proven owned is left untouched.

For an emergency helper-only exit, the same scoped flag can be created
manually; independently opened tunnels still require their own Ctrl+C:

```powershell
New-Item work\local-access.stop -ItemType File -Force
```

`Cleanup.ps1` is intentionally destructive: it deletes the owned kind cluster
and can remove local-path state. It is not part of normal stop, restart or
benchmark reset. Back up wanted records first.

## Sleep and lid boundary

Long runs should use AC power with the laptop lid open, or a verified
process-scoped keep-awake helper whose heartbeat is recorded in
`work/phase10-keepawake.status`. This guard is conditional, temporary and must
be released after the run. Do not change permanent Windows lid-close or
`powercfg` settings. If sleep/suspend interrupts a run, retain it as
interrupted and resume the matrix rather than treating it as valid evidence.
