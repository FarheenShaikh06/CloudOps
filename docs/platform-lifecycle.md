# Windows platform lifecycle

Run these commands in PowerShell from the checkout that owns the installation.
The wrappers use the repository `.venv`, `work/cloudops.kubeconfig` and the
explicit `kind-cloudops` context. Keep the ownership file in that checkout.

## Resume and check the existing installation

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts\platform.py check
.\scripts\Start-CloudOps.ps1
.\.venv\Scripts\python.exe -X utf8 scripts\platform.py health
```

`check` is read-only. It reports whether the Linux Docker engine, local tools,
owner record, exact kind cluster, context and three node containers are
available. A stopped installation can fail the live API check. Use normal
start to resume it. A missing or mismatched owner record requires inspection
before any node operation.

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
child PID. Startup accepts only a newly written state file whose PID is alive
and proves this checkout's absolute script (or an older module-form helper
whose verified process cwd is this checkout). An unknown PID is never adopted
or killed.

```powershell
.\scripts\Start-CloudOps.ps1 --dashboard
```

The dashboard and Swagger UI share the manager at
<http://127.0.0.1:18083/> and <http://127.0.0.1:18083/docs>.
The host can reach the [sample](http://127.0.0.1:18080/identity),
[router](http://127.0.0.1:18081/identity) and
[Prometheus targets](http://127.0.0.1:18090/targets) over loopback.

`health` checks the owned Docker nodes, Kubernetes topology and readiness,
project pods and deployments, probes, resources, metrics.k8s.io, scoped RBAC
allow and deny cases (including `pods --subresource=log`), Prometheus targets
and HTTP readiness. It can use temporary forwards if the normal helper is
absent. It terminates only the forwards it created. The restart verifier
below additionally checks the four normal ports under the owned helper.

## First installation

Use the following sequence only for a machine without the `cloudops` cluster.

```powershell
.\scripts\Setup.ps1
.\scripts\Start-CloudOps.ps1 --create
```

`Setup.ps1` prepares the repository Python environment and kind tool.
For an absent cluster, `--create` installs the pinned Python dependencies, runs
`npm.cmd ci` and `npm.cmd run build` inside `dashboard`, and only then creates
the cluster and builds the runtime assets. It deploys the core, monitoring,
router and manager in that order, performs a read-only actual core health
check, and only then invokes the resource-gated optional Floci deployment.
Existing node containers and volumes must be preserved. For a separate clean
checkout on this laptop, verify dependency installation, frontend build,
tests and artifact consistency in isolation. Do not copy the owner file or
kubeconfig, create a second cluster or delete the installed cluster to run
that check. A checkout validation alone cannot establish that fresh cluster
provisioning works.

## Stop while retaining the installation

Wait for any benchmark or live verifier to finish before stopping.

```powershell
.\scripts\Stop-CloudOps.ps1
```

`stop` first attempts authenticated manager operations using an existing
`cloudops-admin` Secret held only in memory. It stops controlled traffic,
disables the fault window and restores the default fixed two-replica policy.
Missing credentials or an unavailable manager are reported without creating a
Secret. It then writes `work/local-access.stop` to ask the repository helper
to exit. The only Docker stop targets are the running, label-verified nodes
in this list.

```text
cloudops-control-plane
cloudops-worker
cloudops-worker2
```

The operation uses `docker stop --time 30`. It preserves the kind cluster,
containers and PVCs and never kills a PID selected from a port. An
unknown process recorded in `work/local-access.json` is left untouched and is
reported for manual review. Independently opened tunnels remain the operator's
responsibility. If the manager API or token is unavailable, the command still
performs the safe helper/node stop but returns `ok: false`, emits a warning,
and writes the sanitized `work/platform-stop-recovery.json` record. That
record explicitly identifies unconfirmed disarm operations. Inspect it and
verify the manager state after resuming before starting another workload.

## Verify persistence through a real restart

**This check interrupts all CloudOps services.** Run it after completing and
publishing the local measurements. Keep other benchmark, deployment and fault
commands idle. Start from the healthy original installation with fixed two
replicas across the workers, adaptive routing, healing enabled, an inactive
fault window, no running test jobs or unresolved incidents and a connected,
drained Floci integration. Leave loopback port 18666 free for a temporary
Floci forward. The existing measured pilot must already be in the manager
and local S3. A fresh installation has no such history.

```powershell
.\.venv\Scripts\python.exe -X utf8 -m scripts.verify_lifecycle --restart
```

The explicit flag is required. The command shares the exclusive lock used by
the benchmark runner and matrix. It checks ownership and context, rejects a
pending benchmark template restoration, and saves a baseline before calling
the normal `platform.stop()` and `platform.start()` functions. It never invokes
`--create`, `Cleanup.ps1`, a benchmark import or a replacement deployment.
Normal startup can reconcile monitoring host aliases if Docker reassigns IPs.

| Observation | Required evidence |
| --- | --- |
| Docker | The same three labeled container IDs are running, then exited, then running with new start times. A count and SHA-256 digest over unrelated running IDs, states, start times and restart counts must stay equal at all three observations. Unrelated names and settings are excluded. |
| Kubernetes | The three node UIDs match the original Phase 6 record. The manager, Prometheus and Floci claims remain Bound with identical claim UIDs and volume names. |
| SQLite | A read-only transaction hashes every retained incident and action, the latest 100 decisions and events, and the full index of validated report hashes. The second read caps history at the original maximum IDs so newly appended rows do not replace the comparison set. |
| Measured pilot | The stored report matches the original import and its SQLite SHA-256. The original `requests.csv`, authenticated API download and the object fetched through the guarded local S3 client match the recorded byte count and SHA-256. |
| Restored service | The helper owns all four ports. The checks require real sample and router pod identities, the dashboard, Swagger, Prometheus, seven healthy targets, resource metrics, the manager Lease, idle fixed-two policy, enabled healing, scoped RBAC and a connected Floci integration. |

The CSV check uses `pilot-fixed-1-20261214T130434-f466` and
`evidence/phase10-pilot-import.json`. The object is
`s3://cloudops-archives/benchmarks/pilot-fixed-1-20261214T130434-f466/requests.csv`
inside the local emulator. Use the retained raw bytes. Line-ending conversion
changes a file's digest. This pilot checks storage integrity only. For complete
artifact verification see the [benchmark workflow](benchmark-results-guide.md).

Inspect `evidence/phase11-lifecycle.json` for the observed states, hashes,
retry history, failure stages and final `passed` value. A previous attempt is
copied to `phase11-lifecycle-prior-<UTC>.json` before a new attempt writes to
the canonical path. Ownership or lock refusal exits before writing a new
record. A zero exit status and a matching completed record are required.
Unit tests in `tests/test_lifecycle_verifier.py` use isolated fixtures.

After a stop attempt, the verifier tries to resume the same nodes even on a
partial stop, inspection failure or keyboard interrupt. It refuses to adopt
changed container identities. Up to two additional resume attempts allow for
transient startup failures. A failed stop or initial resume still fails the
gate if a retry recovers service. Readiness polling allows time for metric
collection to recover. If the process is forcibly terminated, resume with
`.\scripts\Start-CloudOps.ps1` from the owning checkout, inspect the stop
record and run `platform.py health` before further testing. Open a fresh
dashboard session with `--dashboard` after a manager restart.

## Boundaries and limitations

The three nodes share one Docker Desktop VM. Persistence through a normal
restart provides no protection against VM, disk or cluster deletion. Keep
Docker Desktop on its Linux engine. These commands leave global kubeconfig,
unrelated containers and power settings unchanged. Docker inventory checks
compare three snapshots and cannot establish continuous service availability.
The separately documented [cleanup procedure](operations.md) deletes the
project cluster and can destroy local-path data.
