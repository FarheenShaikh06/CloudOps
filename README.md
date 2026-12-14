# CloudOps

Local cloud-native infrastructure management for CE408. Kubernetes and the custom management engine are the core; Floci is an optional AWS-compatible service layer after the core is stable. No real cloud resources or accounts are used.

**Development status:** Phases 1–9 are verified: central API, React dashboard, optional locally tested Floci S3/Logs/SNS/SQS, advanced diagnosis/critical policies, guarded verified-template rollback and actual resource efficiency. Phase 9 passed 107 Python tests, two frontend tests, live contracts/integration/advanced/combined gates, earlier core regressions and 21 final audits. See [PROJECT_STATUS.md](PROJECT_STATUS.md) for evidence and limits. Comprehensive Phase 10 benchmarks and academic deliverables remain deferred.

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
- [Launching and stopping the local platform](docs/operations.md)
- [Advanced rollback, policies and resource analysis](docs/advanced.md)

For the existing complete platform, start with [resume/stop instructions](docs/operations.md), then open the authenticated dashboard through `.venv/Scripts/python.exe -m scripts.open_dashboard` at <http://127.0.0.1:18083/>. React and Swagger assets run in the existing manager container; no CDN or frontend container is required. The historical phase-specific setup below is for first installation, not a reason to recreate the working cluster.

## Phase 2 setup and verification

Prerequisites: Windows PowerShell 7, Python 3.12, Docker Desktop running Linux containers through WSL2, kubectl 1.34.x, Git. The current laptop has only 8 GB RAM; close unneeded applications before cluster creation. Scripts preserve the required three-node topology and do not alter Docker/WSL global memory settings. A complete later monitoring stack may require more free RAM; see status.

From this repository:

```powershell
./scripts/Setup.ps1
./scripts/Test.ps1
./scripts/Deploy.ps1
python scripts/manage.py access
```

Open <http://127.0.0.1:18080/identity>, `/health/ready`, `/metrics` or `/work?delay_ms=25&cpu_ms=10`. The access command keeps a loopback-only tunnel running until Ctrl+C. Port-forwarding to the sample Service selects one pod for the tunnel. The custom routing entry point below selects individual pod IPs.

kind v0.33.0 is downloaded into `.tools/` and checked against its official SHA256 file. Node image Kubernetes 1.34.11 is pinned by digest in `scripts/manage.py`, from the [official kind release](https://github.com/kubernetes-sigs/kind/releases/tag/v0.33.0). This matches installed kubectl 1.34.1. Application dependencies are pinned; the tested environment lock is saved after installation. The image uses Python 3.12.10. No public image registry push is needed; `kind load docker-image` loads the local build.

`Deploy.ps1` creates the dedicated cluster, builds/loads the image, applies manifests and runs live acceptance checks. Kubeconfig stays in ignored `work/cloudops.kubeconfig`; each Kubernetes command explicitly selects it and `kind-cloudops`. An ownership record prevents scripts from adopting an unknown existing cluster. The sample has two baseline replicas across worker nodes, nonroot/read-only containers, resource limits, probes and no service-account token. Observer RBAC is read-only and namespace scoped. Manager writes are scoped to the named Deployment scale, its HPA/Lease and guarded application-pod recovery in cloudops.

`evidence/phase2-verification.json` is generated only by actual checks and records pass/fail status. Verification tests native Deployment replacement by deleting one project pod; that observation is not a healing performance benchmark. Fault injection defaults to disabled, requires explicit enablement and a token of at least 24 characters, and has 30-second maximum expiry. CPU/delay endpoints have server-enforced bounds and at most four concurrent work requests per pod.

To remove only the project cluster:

```powershell
./scripts/Cleanup.ps1
```

Cleanup retains local images and unrelated containers/volumes. It never prunes Docker or deletes external directories.

## Phase 3 monitoring

The current cluster already has monitoring installed. To reproduce/verify monitoring without recreating the cluster or sample deployment:

```powershell
./scripts/Deploy-Monitoring.ps1
.venv/Scripts/python.exe scripts/monitoring_snapshot.py
```

Prometheus is available through the running local tunnel at <http://127.0.0.1:18090/targets>. It scrapes each sample pod separately and collects node/pod resource data over verified kubelet HTTPS. Metrics Server supplies the Kubernetes resource API. Read-only Python modules combine these with authoritative Kubernetes health, restart and replica state. Missing/stale/undefined values are reported explicitly. See [monitoring documentation](docs/monitoring.md) for tunnel restart instructions, query definitions and security details.

## Private GitHub repository

Repository: [FarheenShaikh06/CloudOps](https://github.com/FarheenShaikh06/CloudOps) (private). Initial creation and push are complete.

```powershell
gh auth login --hostname github.com
python scripts/manage.py publish
```

The publication command requires reviewed committed changes and checks that the destination is the authenticated user's private repository named `CloudOps` before pushing. If the name already exists without a configured origin, inspect it before explicitly setting the remote. Never paste or commit a token. GitHub authentication failures are tracked in status and do not block local development.

Docker Hub recovery: the deployment scripts now prefetch only digest-pinned project images, reuse the local cache and retry transient timeouts/EOF errors with bounded backoff. They preserve certificate verification and record actual outcomes. See [download diagnosis](docs/docker-downloads.md) and [current runtime status](PROJECT_STATUS.md). Proxy/firewall/WSL global settings are preserved.

## Routing, scaling and recovery

Deploy these modules only after the existing cluster and monitoring gates pass; these commands preserve that cluster:

```powershell
.venv/Scripts/python.exe scripts/deploy_router.py
.venv/Scripts/python.exe scripts/deploy_manager.py
kubectl --kubeconfig work/cloudops.kubeconfig --context kind-cloudops -n cloudops-management port-forward service/cloudops-router 18081:8080 --address 127.0.0.1
```

Open <http://127.0.0.1:18081/identity> or `/work?delay_ms=100&cpu_ms=10` for actual selected-pod responses. The router discovers ready EndpointSlices and selects individual pod IPs using round robin, least active requests or measured adaptive scores. Prometheus collects its real arrival, completion, latency and per-pod distribution metrics.

The manager queries those metrics plus Kubernetes CPU/memory/health and runs one selected scaling mode: fixed, native CPU HPA or custom multi-metric. A Lease and action lock coordinate bounded scaling, healing and opt-in verified-template rollback. SQLite retains policies, decisions, events, incidents and action outcomes. The central authenticated FastAPI API and eight-page React dashboard reuse this manager and database. Browser sessions/CSRF and distinct bounded fault credentials protect controls.

Verification scripts: `verify_router.py`, `verify_scaling.py`, `verify_recovery.py`, `verify_integrated.py`, and `monitoring_regression.py 6`. They perform actual project-scoped operations, not dry runs. Fault verification temporarily enables authenticated 30-second test controls, restores disabled controls afterward, and returns fixed two replicas. Consult each module's documentation before running fault/load tests.

## Later phases

The original requirements remain in PROJECT_SPEC.md. Optional Floci passed actual pinned service contracts, persistence, idempotency, poison-message and outage-isolation checks. Core recovery commits to SQLite before asynchronous archival/notifications; the queue consumer never remediates. It can be paused without disabling the core. Exact local endpoints and dummy credentials prevent SDK fallback; default kindnet has no verified egress firewall. Configuration restore covers management policies, not Secrets or disk/PVC data. Log tails are bounded and full AWS compatibility is not claimed. Locust comparisons, real benchmark CSV/JSON/graphs and their archive/viewer wiring remain Phase 10. No benchmark improvements are claimed from functional traffic.
