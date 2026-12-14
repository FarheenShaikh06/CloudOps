# Windows platform lifecycle

Run these commands from the repository root. They use the repository `.venv`,
`work/cloudops.kubeconfig` and the explicit `kind-cloudops` context.

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts\platform.py check
.\scripts\Start-CloudOps.ps1
.\.venv\Scripts\python.exe -X utf8 scripts\platform.py health
.\scripts\Stop-CloudOps.ps1
```

`check` is read-only. It reports whether the Linux Docker engine, local tools,
owner record, exact kind cluster, context and three node containers are
available. It does not start Docker Desktop or any container.

`start` resumes an existing installation. On Windows it starts Docker Desktop
only when Docker is not responding, and only from the official installed path
under `Program Files\Docker\Docker\Docker Desktop.exe`. It verifies the Linux
engine, the owner record, the three exact `cloudops` kind node labels and
topology, waits for the nodes, reconciles verified node IPs using
`scripts.reconcile_node_hosts`, then launches the existing loopback-only
`scripts.serve_local` helper. It never rebuilds or redeploys healthy services.
Use `--dashboard` to invoke the existing one-use authenticated launcher after
access is ready.

The helper is launched with the absolute repository `scripts/serve_local.py`
path. On Windows a `.venv` launcher PID can differ from the actual Python
child PID; startup accepts only a newly written state file whose PID is alive
and proves this checkout's absolute script (or an older module-form helper
whose verified process cwd is this checkout). An unknown PID is never adopted
or killed.

```powershell
.\scripts\Start-CloudOps.ps1 --dashboard
```

The first-install path is deliberately explicit:

```powershell
.\scripts\Start-CloudOps.ps1 --create
```

`--create` is accepted only when the exact `cloudops` kind cluster is absent.
It first installs the pinned Python development/runtime dependencies, runs
`npm.cmd ci` and `npm.cmd run build` inside `dashboard`, and only then creates
the cluster and builds the runtime assets. It deploys the core, monitoring,
router and manager in that order, performs a read-only actual core health
check, and only then invokes the resource-gated optional Floci deployment. If
a `cloudops` cluster already exists, the command refuses to recreate or
rebuild it. There is no automatic cleanup, cluster deletion, scale-down, fault
injection or workload generation in the normal lifecycle. The PowerShell
wrapper requires `.venv` first; run `scripts/Setup.ps1` once if it is absent.

`health` is read-only and bounded. It checks the owned Docker nodes, explicit
Kubernetes topology and readiness, selected namespaces' pods/deployments,
probes/resources, metrics.k8s.io, scoped RBAC positive/negative checks
(including `pods --subresource=log`), Prometheus targets and actual HTTP
readiness. Temporary health port-forwards are child processes owned by the
command and are terminated directly; occupied or independently opened ports
are never killed.

`stop` first attempts authenticated manager operations using an existing
`cloudops-admin` Secret held only in memory: stop controlled traffic, disable
the fault window and restore fixed two replicas. Missing credentials or an
unavailable manager are reported without creating a Secret. It then writes
`work/local-access.stop` so only the verified `serve_local` helper can exit,
and finally stops only running, label-verified containers among:

```text
cloudops-control-plane
cloudops-worker
cloudops-worker2
```

The operation uses `docker stop --time 30`; it does not delete the kind
cluster, containers or PVCs and never kills a PID selected from a port. An
unknown process recorded in `work/local-access.json` is left untouched and is
reported for manual review. Independently opened tunnels remain the operator's
responsibility. If the manager API or token is unavailable, the command still
performs the safe helper/node stop but returns `ok: false`, emits a warning,
and writes the sanitized `work/platform-stop-recovery.json` record. That
record explicitly says that fault expiry/restoration was not confirmed; the
automation never claims that traffic or a fault window was disarmed after an
HTTP failure.

## Boundaries and limitations

The three kind nodes share the Docker Desktop VM and are not cloud-level
high-availability. Docker Desktop must be switched to its Linux engine by the
operator if it is running in Windows-container mode. The lifecycle scripts do
not modify global kubeconfig, unrelated Docker containers (for example n8n),
power settings, manifests, or source services. The optional `--create` path is
intentionally more invasive and can be resource-gated by Floci; use it only
for a genuinely absent fresh installation.
