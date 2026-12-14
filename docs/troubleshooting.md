# Troubleshooting and observed failures

This runbook is for the repository-owned local platform only. Phase 10/11 is
still in progress: the lifecycle scripts have source/unit coverage, but a full
live stop/start persistence cycle and clean-checkout acceptance remain pending.
Historical failures stay in `evidence/`; they are not relabeled as successes.

## Start with the safe checks

Run from the repository root and preserve the JSON output:

```powershell
.\.venv\Scripts\python.exe -X utf8 -m scripts.platform check
.\.venv\Scripts\python.exe -X utf8 -m scripts.platform health
```

`check` does not start Docker, nodes or workloads. `health` is read-only with
respect to Kubernetes objects, but may open short-lived loopback port-forwards
to test actual HTTP readiness and Prometheus targets. Neither command deploys,
scales, injects faults or deletes data. Do not use `Cleanup.ps1` as a recovery
step for a health failure.

## Clean checkout and explicit creation

`Setup.ps1` is the bootstrap path: it uses the selected `python` on `PATH` to
create/update `.venv`, install the pinned development lock and install the
repository-local kind binary. The PowerShell lifecycle wrappers then require
that `.venv\Scripts\python.exe` exists. Confirm that the bootstrap Python is
the supported Python 3.12 before running setup.

Only an actually absent `cloudops` cluster may use:

```powershell
.\scripts\Start-CloudOps.ps1 --create
```

The explicit path builds the ignored dashboard assets from the committed npm
lockfile before runtime images, then creates core, monitoring, router and
manager components and performs a read-only core health gate before attempting
optional Floci. It refuses to recreate a working cluster. If an image fetch,
frontend build or optional Floci resource gate fails after the cluster exists,
the core may be left in a partial-but-owned installation; inspect `check` and
`health`, then resume with normal `start`. Never repeat `--create` against an
existing cluster and never delete the cluster merely to simulate a clean
checkout.

Network/image failures are possible during this explicit path. For example,
the retained lifecycle log contains a Docker Hub TLS handshake timeout during
an image build (`evidence/lifecycle-attempts.jsonl`). A normal resume does not
rebuild images, so wait for the local Docker/network condition and retry only
the deliberate installation/build operation.

## Ownership, context and node state

The lifecycle calls `manage.require_owner()` before existing start/stop node
operations and uses only `work/cloudops.kubeconfig` with context
`kind-cloudops`. A missing or path-mismatched `work/cluster-owner.json` is a
safe refusal, not permission to adopt a cluster. A checkout moved to another
absolute path will therefore fail ownership checks; do not hand-edit the
record or switch the default kubeconfig to bypass it.

Docker operations inspect exactly these names and their kind/cloudops labels:

```text
cloudops-control-plane
cloudops-worker
cloudops-worker2
```

Any missing, duplicate, renamed or mislabeled node aborts the whole start/stop
operation before a node is started or stopped. PVCs and unrelated containers
are outside the lifecycle scope.

After a Docker Desktop restart, kind can assign different internal node IPs.
`start` verifies the current Kubernetes/Docker addresses and may patch and roll
only the owned Prometheus and Metrics Server deployments to reconcile their
scoped host aliases. This bounded monitoring rollout is expected recovery
work; it is not an application rebuild. Run `health` afterward and preserve
the resulting evidence.

## Docker, memory and optional Floci

The lifecycle requires Docker's Linux engine. `check` only reports Docker
state; `start` may launch Docker Desktop from an official installed path when
the engine is unavailable. It never changes Docker/WSL global memory or
Windows power settings. Switch Windows-container mode to Linux manually if
needed.

The laptop and Docker VM share constrained memory. The optional Floci path has
an explicit host/shared-VM resource gate and a capped 64 MiB container. An
initial deployment was refused for insufficient headroom; the recorded gate is
in `evidence/phase9-deployment-resource-gate.json`. Do not lower the gate or
remove core resources to force an optional emulator onto a pressured host.

Earlier Floci startup findings are retained in
`evidence/phase9-setup-findings.json`: an AMD64 image alias is needed for the
kind/CRI import, Kubernetes service-link injection must not replace the
numeric `FLOCI_PORT`, and the pinned resource gate must run before adding the
container. These are addressed by the current source path; they are not a
reason to use a public cloud endpoint.

## Access helper and port conflicts

The access helper uses the absolute `scripts/serve_local.py` path and records
the actual child PID in `work/local-access.json`, including the Windows venv
launcher/child-PID case. It stops through `work/local-access.stop`. A process
is touched only when its command line (and, where needed, repository cwd)
proves that it belongs to this checkout. Unknown PIDs are left alone.

The helper leaves independently occupied ports untouched. A historical routing
attempt failed because `127.0.0.1:18081` was already occupied
(`evidence/phase9-routing-port-conflict.json`). Stop only the known owner of a
port or use the lifecycle's scoped forwarding; never kill an arbitrary PID or
listener to make a port free. If a verified helper is still exiting, wait and
retry the scoped stop. If the state names an unknown live process, leave it
untouched and investigate it outside this lifecycle.

## Stop and incomplete cleanup

`Stop-CloudOps.ps1` first attempts authenticated manager cleanup (controlled
traffic, fault-window disablement and fixed-two restoration), then requests the
owned helper to exit and stops only the three verified node containers. A
manager/API/Secret failure returns `ok: false`, writes a warning and must not be
interpreted as disarmed controls. Review `work/platform-stop-recovery.json`
before new fault or benchmark work.

Source review limitation: the stop record is written after the bulk Docker stop
call. If Docker disappears or a node-stop race causes that call to fail, some
nodes may already have stopped while the recovery JSON is not written. Treat a
nonzero stop as an unknown/partial result: inspect only the exact owned node
names, then run the read-only health check after Docker is available. Do not
rerun broad Docker commands or kill processes by port/PID. The analogous bulk
start call can report failure after a partial start; use the same exact-name
inspection and health sequence.

`Cleanup.ps1` is intentionally destructive: it deletes the owned kind cluster
and may destroy local-path storage. It is not a normal stop, restart or
benchmark-reset command.

## Historical failures and correct responses

The following retained failures are useful diagnostics, not final-gate results:

| Observation | Retained evidence | Safe response |
| --- | --- | --- |
| Missing repository kubeconfig during an early verifier | `evidence/phase2-initial-failure.json` | Create/resume through the repository lifecycle first; do not use a default kubeconfig. |
| Docker image export lacked an AMD64/CRI tag; service links supplied a `tcp://` port; memory was too low | `evidence/phase9-setup-findings.json` | Keep the pinned image alias, explicit port and resource gate. Do not bypass them. |
| Floci health contract initially assumed the wrong response key/path | `evidence/phase9-contract-initial-health-key.json` | Use the current `/_floci/health` contract in the scripts and manifests. |
| A negative log-permission check used ambiguous `pods/log` syntax | `evidence/phase9-final-rbac-syntax-failure.json` | Use `kubectl auth can-i get pods --subresource=log ...`; do not broaden RBAC. |
| Scaling transport disconnected or an integrated checkpoint timed out | `evidence/phase9-scaling-initial-transport-failure.json`, `evidence/phase9-integrated-checkpoint-timeout.json` | Retain the failed attempt, restore a healthy baseline and rerun sequentially only after health/ownership checks. |
| A routing tunnel port was occupied | `evidence/phase9-routing-port-conflict.json` | Identify the known owner and release it safely; never reclaim an arbitrary listener. |

The current status and pending gates are authoritative in
[`PROJECT_STATUS.md`](../PROJECT_STATUS.md). In particular, an actual pilot,
unit test, source inspection or successful matrix cell does not certify the
remaining repeated comparisons, lifecycle restart persistence or final audit.
