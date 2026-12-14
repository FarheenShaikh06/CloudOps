# CloudOps

Local cloud-native infrastructure management for CE408. Kubernetes and the custom management engine are the core; Floci is an optional AWS-compatible service layer after the core is stable. No real cloud resources or accounts are used.

**Development status:** Phases 1–9 are verified and Phase 10–11 work is in progress: central API, React dashboard, optional locally tested Floci S3/Logs/SNS/SQS, advanced diagnosis/critical policies, guarded verified-template rollback, resource analysis, lifecycle automation and the sequential Locust matrix are retained. The current tested core runs `cloudops-runtime:0.10.0`; historical Phase 9 evidence records `0.9.4`. Normal start preserves the installed image. No final Phase 10/11 gate or completion claim is made here. Academic deliverables remain outside this technical repository scope. See [PROJECT_STATUS.md](PROJECT_STATUS.md) for evidence and limits.

- [Unified requirements](PROJECT_SPEC.md)
- [Architecture diagram](docs/architecture.md)
- [Implementation roadmap and acceptance gates](docs/roadmap.md)
- [Floci assessment and verification contracts](docs/floci-assessment.md)
- [Persistent development rules](AGENTS.md)
- [Monitoring setup, Python collectors and limitations](docs/monitoring.md)
- [Routing strategies and observed telemetry](docs/routing.md)
- [Scaling algorithm and exclusive ownership](docs/scaling.md)
- [Incident diagnosis, recovery and persistent audit](docs/recovery.md)
- [Central backend API, authentication and bounded testing](docs/backend.md)
- [React dashboard and browser verification](docs/dashboard.md)
- [Setup, benchmark extras and sequential Phase 10 matrix](docs/setup.md)
- [Launching and stopping the local platform](docs/operations.md)
- [Safe Windows lifecycle command details](docs/platform-lifecycle.md)
- [Acknowledgements and project tools](docs/acknowledgements.md)
- [Troubleshooting and observed failures](docs/troubleshooting.md)
- [Advanced rollback, policies and resource analysis](docs/advanced.md)

For the existing platform, start with [setup and lifecycle instructions](docs/setup.md), run the read-only health check, then use `.\scripts\Start-CloudOps.ps1 --dashboard`. React and Swagger assets run in the existing manager container; no CDN or frontend container is required. A normal start preserves the working cluster, node identities and PVCs.

## Setup and verification overview

Prerequisites: Windows PowerShell 7, Python 3.12, Docker Desktop running Linux containers through WSL2, kubectl 1.34.x, Git. The current laptop has only 8 GB RAM; close unneeded applications before cluster creation. Scripts preserve the required three-node topology and do not alter Docker/WSL global memory settings. A complete later monitoring stack may require more free RAM; see status.

From this repository, bootstrap the pinned environment once:

```powershell
.\scripts\Setup.ps1
.\.venv\Scripts\python.exe -X utf8 scripts\platform.py check
.\scripts\Start-CloudOps.ps1
.\.venv\Scripts\python.exe -X utf8 scripts\platform.py health
```

For a genuinely absent cluster, use the explicit `.\scripts\Start-CloudOps.ps1 --create` path after setup. It builds `dashboard/dist` from the committed lockfile before runtime images, deploys core/monitoring/router/manager, verifies core health and only then attempts optional Floci. It refuses to recreate an existing `cloudops` cluster. Open the authenticated dashboard with `--dashboard`; the access helper binds only loopback and leaves independently occupied ports untouched.

kind v0.33.0 is downloaded into `.tools/` and checked against its official SHA256 file. Node image Kubernetes 1.34.11 is pinned by digest in `scripts/manage.py`, from the [official kind release](https://github.com/kubernetes-sigs/kind/releases/tag/v0.33.0). This matches installed kubectl 1.34.1. Application dependencies are pinned; the tested environment lock is saved after installation. The image uses Python 3.12.10. No public image registry push is needed; `kind load docker-image` loads the local build.

The repository-scoped lifecycle keeps kubeconfig in ignored `work/cloudops.kubeconfig`; each Kubernetes command explicitly selects it and `kind-cloudops`. An ownership record prevents scripts from adopting an unknown existing cluster. The sample has two baseline replicas across worker nodes, nonroot/read-only containers, resource limits, probes and no service-account token. Observer RBAC is read-only and namespace scoped. Manager writes are scoped to the named Deployment scale, its HPA/Lease and guarded application-pod recovery in cloudops. The older `manage.py create/build/deploy` and phase-specific verifiers remain explicit tools; they are not a normal resume path.

`evidence/phase2-verification.json` is generated only by actual checks and records pass/fail status. Verification tests native Deployment replacement by deleting one project pod; that observation is not a healing performance benchmark. Fault injection defaults to disabled, requires explicit enablement and a token of at least 24 characters, and has 30-second maximum expiry. CPU/delay endpoints have server-enforced bounds and at most four concurrent work requests per pod.

To remove only the project cluster:

```powershell
.\scripts\Cleanup.ps1
```

Cleanup retains local images and unrelated containers/volumes. It never prunes Docker or deletes external directories.

## Phase 3 monitoring

The current cluster already has monitoring installed. Read-only monitoring
inspection does not recreate the cluster or sample deployment:

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts\platform.py health
.\.venv\Scripts\python.exe -X utf8 scripts\monitoring_snapshot.py --prometheus-url http://127.0.0.1:18090
```

Prometheus is available through the running local tunnel at <http://127.0.0.1:18090/targets>. It scrapes each sample pod separately and collects node/pod resource data over verified kubelet HTTPS. Metrics Server supplies the Kubernetes resource API. Read-only Python modules combine these with authoritative Kubernetes health, restart and replica state. Missing/stale/undefined values are reported explicitly. See [monitoring documentation](docs/monitoring.md) for tunnel restart instructions, query definitions and security details.

## Phase 10 sequential evaluation

Phase 10 is in progress. After the normal setup and a passing read-only
`platform.py health`, install only the pinned host benchmark extras:

```powershell
.\.venv\Scripts\python.exe -X utf8 -m pip install --requirement requirements-benchmark.lock.txt
```

Run one family at a time; the matrix lock resumes completed cells and retains
failed/incomplete attempts:

```powershell
.\.venv\Scripts\python.exe -X utf8 -m scripts.benchmark_matrix --only scaling --repetitions 3
.\.venv\Scripts\python.exe -X utf8 -m scripts.benchmark_matrix --only routing --repetitions 3
.\.venv\Scripts\python.exe -X utf8 -m scripts.benchmark_matrix --only healing --repetitions 3
.\.venv\Scripts\python.exe -X utf8 -m scripts.benchmark_matrix --only integrated --repetitions 3
```

The short pilot is a harness smoke check only. Use [benchmark methodology](docs/benchmark-methodology.md) for authoritative schedules and validity rules; no final Phase 10 result or improvement claim is made until matched repetitions and raw artifacts satisfy those rules. Long runs require AC power with the lid open or a verified temporary process-scoped keep-awake heartbeat; no permanent lid or `powercfg` setting is changed.

## Private GitHub repository

Repository: [FarheenShaikh06/CloudOps](https://github.com/FarheenShaikh06/CloudOps) (private). Initial creation and push are complete.

```powershell
gh auth login --hostname github.com
.\.venv\Scripts\python.exe -X utf8 scripts\manage.py publish
```

The publication command requires reviewed committed changes and checks that the destination is the authenticated user's private repository named `CloudOps` before pushing. If the name already exists without a configured origin, inspect it before explicitly setting the remote. Never paste or commit a token. GitHub authentication failures are tracked in status and do not block local development.

Docker Hub recovery: the deployment scripts now prefetch only digest-pinned project images, reuse the local cache and retry transient timeouts/EOF errors with bounded backoff. They preserve certificate verification and record actual outcomes. See [download diagnosis](docs/docker-downloads.md) and [current runtime status](PROJECT_STATUS.md). Proxy/firewall/WSL global settings are preserved.

## Routing, scaling and recovery

The normal platform lifecycle resumes the existing router/manager without
rebuilding it. For a deliberate source deployment, first confirm ownership and
health; do not use these commands to demonstrate reproducibility by deleting
the current cluster:

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts\deploy_router.py
.\.venv\Scripts\python.exe -X utf8 scripts\deploy_manager.py
kubectl --kubeconfig work/cloudops.kubeconfig --context kind-cloudops -n cloudops-management port-forward service/cloudops-router 18081:8080 --address 127.0.0.1
```

Open <http://127.0.0.1:18081/identity> or `/work?delay_ms=100&cpu_ms=10` for actual selected-pod responses. The router discovers ready EndpointSlices and selects individual pod IPs using round robin, least active requests or measured adaptive scores. Prometheus collects its real arrival, completion, latency and per-pod distribution metrics.

The manager queries those metrics plus Kubernetes CPU/memory/health and runs one selected scaling mode: fixed, native CPU HPA or custom multi-metric. A Lease and action lock coordinate bounded scaling, healing and opt-in verified-template rollback. SQLite retains policies, decisions, events, incidents and action outcomes. The central authenticated FastAPI API and eight-page React dashboard reuse this manager and database. Browser sessions/CSRF and distinct bounded fault credentials protect controls.

Verification scripts: `verify_router.py`, `verify_scaling.py`, `verify_recovery.py`, `verify_integrated.py`, and `monitoring_regression.py 6`. They perform actual project-scoped operations, not dry runs, and must be run sequentially. Fault verification temporarily enables authenticated test controls, restores disabled controls afterward, and returns fixed two replicas. Consult each module's documentation before running fault/load tests. The Phase 10 benchmark matrix has its own lock and resume semantics; see [setup and Phase 10 runs](docs/setup.md).

## Later phases

The original requirements remain in PROJECT_SPEC.md. Optional Floci passed actual pinned service contracts, persistence, idempotency, poison-message and outage-isolation checks. Core recovery commits to SQLite before asynchronous archival/notifications; the queue consumer never remediates. It can be paused without disabling the core. Exact local endpoints and dummy credentials prevent SDK fallback; default kindnet has no verified egress firewall. Configuration restore covers management policies, not Secrets or disk/PVC data. Log tails are bounded and full AWS compatibility is not claimed. Phase 10 is currently in progress: retained Locust CSV/JSON/graph artifacts and failed attempts are evidence, not a final comparison claim. Three matched valid repetitions and the documented matrix gates are required before reporting superiority, efficiency or recovery improvements.
