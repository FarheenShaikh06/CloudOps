# CloudOps

Local cloud-native infrastructure management for CE408. Kubernetes and the custom management engine are the core; Floci is an optional AWS-compatible service layer after the core is stable. No real cloud resources or accounts are used.

**Development status:** Phase 2 verified: three Ready kind nodes and two ready sample replicas spanning both workers, with 21 live checks and 14 local tests passing. See [PROJECT_STATUS.md](PROJECT_STATUS.md). The management engine/dashboard and benchmark evaluation are later phases; no benchmark results exist yet. Floci remains deferred.

- [Unified requirements](PROJECT_SPEC.md)
- [Architecture diagram](docs/architecture.md)
- [Implementation roadmap and acceptance gates](docs/roadmap.md)
- [Floci assessment and verification contracts](docs/floci-assessment.md)
- [Persistent development rules](AGENTS.md)

## Phase 2 setup and verification

Prerequisites: Windows PowerShell 7, Python 3.12, Docker Desktop running Linux containers through WSL2, kubectl 1.34.x, Git. The current laptop has only 8 GB RAM; close unneeded applications before cluster creation. Scripts preserve the required three-node topology and do not alter Docker/WSL global memory settings. A complete later monitoring stack may require more free RAM; see status.

From this repository:

```powershell
./scripts/Setup.ps1
./scripts/Test.ps1
./scripts/Deploy.ps1
python scripts/manage.py access
```

Open <http://127.0.0.1:18080/identity>, `/health/ready`, `/metrics` or `/work?delay_ms=25&cpu_ms=10`. The access command keeps a loopback-only tunnel running until Ctrl+C. Port-forwarding to a Service selects one pod for the tunnel; it does not demonstrate custom load balancing. Phase 4 implements per-pod routing.

kind v0.33.0 is downloaded into `.tools/` and checked against its official SHA256 file. Node image Kubernetes 1.34.11 is pinned by digest in `scripts/manage.py`, from the [official kind release](https://github.com/kubernetes-sigs/kind/releases/tag/v0.33.0). This matches installed kubectl 1.34.1. Application dependencies are pinned; the tested environment lock is saved after installation. The image uses Python 3.12.10. No public image registry push is needed; `kind load docker-image` loads the local build.

`Deploy.ps1` creates the dedicated cluster, builds/loads the image, applies manifests and runs live acceptance checks. Kubeconfig stays in ignored `work/cloudops.kubeconfig`; each Kubernetes command explicitly selects it and `kind-cloudops`. An ownership record prevents scripts from adopting an unknown existing cluster. The sample has two replicas across worker nodes, nonroot/read-only containers, resource limits, probes and no service-account token. Observer RBAC is read-only and namespace scoped; management mutation permissions are deferred until their implementation.

`evidence/phase2-verification.json` is generated only by actual checks and records pass/fail status. Verification tests native Deployment replacement by deleting one project pod; that observation is not a healing performance benchmark. Fault injection defaults to disabled, requires explicit enablement and a token of at least 24 characters, and has 30-second maximum expiry. CPU/delay endpoints have server-enforced bounds and at most four concurrent work requests per pod.

To remove only the project cluster:

```powershell
./scripts/Cleanup.ps1
```

Cleanup retains local images and unrelated containers/volumes. It never prunes Docker or deletes external directories.

## Private GitHub repository

Repository: [FarheenShaikh06/CloudOps](https://github.com/FarheenShaikh06/CloudOps) (private). Initial creation and push are complete.

```powershell
gh auth login --hostname github.com
python scripts/manage.py publish
```

The publication command requires reviewed committed changes and checks that the destination is the authenticated user's private repository named `CloudOps` before pushing. If the name already exists without a configured origin, inspect it before explicitly setting the remote. Never paste or commit a token. GitHub authentication failures are tracked in status and do not block local development.

Docker Hub recovery: the deployment scripts now prefetch only digest-pinned project images, reuse the local cache and retry transient timeouts/EOF errors with bounded backoff. They preserve certificate verification and record actual outcomes. See [download diagnosis](docs/docker-downloads.md) and [current runtime status](PROJECT_STATUS.md). Proxy/firewall/WSL global settings are preserved.

## Later phases

Prometheus/Metrics Server, custom routing/scaling/healing, the management API/SQLite, React dashboard, automated rollback and Locust comparisons retain all requirements in PROJECT_SPEC.md. Floci is disabled and no Boto3 integration is installed in phase 2. Its documented support requires live contract tests before use. Empty benchmark folders or invented result files are not provided.
