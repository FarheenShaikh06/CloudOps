# CloudOps project status

Updated 2026-12-13 PKT. Only executed checks are reported as verified.

## Current milestone

**Phase 1 and Phase 2 are verified.** The dedicated kind cluster is running with one control plane, two Ready workers and two ready application replicas spanning both workers. Phase 3 has not begun. Floci remains deferred until the complete core platform is stable.

Private repository: [FarheenShaikh06/CloudOps](https://github.com/FarheenShaikh06/CloudOps). Source, planning files, scripts and real verification evidence are maintained on main. The initial GitHub authentication blocker was resolved by user reauthentication; the previous published milestone was `9349a28`.

## Live Phase 2 verification

Executed on 2026-12-13 at approximately 04:05–04:07 PKT:

| Component | Observed result |
| --- | --- |
| cloudops-control-plane | Ready, Kubernetes v1.34.11, control-plane role |
| cloudops-worker | Ready, workload worker label |
| cloudops-worker2 | Ready, workload worker label |
| Node conditions | MemoryPressure, DiskPressure and PIDPressure False on all three |
| Sample deployment | 2 ready/available replicas, zero reported container restarts |
| Worker placement | One sample on each worker; none on the control plane |
| Pod identity | Actual /identity matched pod name and scheduled node for both initial replicas |
| Service | In-cluster Service DNS resolution and HTTP readiness request passed |
| Host access | Loopback HTTP, /identity, /health/ready and /metrics returned 200 |
| Workloads | Real bounded CPU iterations and configured delay executed; excessive CPU input rejected |
| Test controls | Failure injection disabled in deployed pods; unauthorized crash request rejected |
| Metrics | Real application Prometheus counters/histograms served; no Prometheus server deployed yet |
| Observer RBAC | Pod/EndpointSlice reads allowed; pod deletion, secret read and deployment scale mutation denied |
| Native recovery | Deleted one project pod; Deployment restored two Ready pods and placement across both workers |
| Container security | Both live containers ran as UID 10001 with read-only root filesystems |
| Linux dependencies | Python 3.12.10; pip check passed in both live containers |

`evidence/phase2-verification.json` records **21 passing live checks**. The native replacement observation was 6.656 seconds for this single functional check, including command/wait overhead; it is not a controlled benchmark or a custom-healing result. The final pods were `cloudops-sample-548f5c777-hbzrp` on worker2 and `cloudops-sample-548f5c777-xxxbz` on worker, each with zero container restarts. Pod names will change on future rollouts.

A background kubectl port-forward was left running at **http://127.0.0.1:18080**. Its local PID/logs are in ignored `work/access.*`. This is a local tunnel to one Service-selected pod, not custom load balancing. If it exits after a reboot or pod replacement, restart with `python scripts/manage.py access`. Stop an existing tunnel before starting another on the same port or running the current live verifier, which also uses port 18080. Cleanup of the project cluster causes its tunnel to exit.

Startup events included transient connection refusals before the application began listening. Startup probes subsequently succeeded without a container restart. No persistent application fault was observed in these checks. This milestone proves the Phase 2 foundation; it does not establish long-duration stability of the future complete platform.

## Docker Hub diagnosis and fix

The initial deployment was blocked by intermittent registry/auth/CDN transport errors: TLS handshake timeouts and one truncated node-image download. Host HTTPS reachability was verified, both image manifests/configurations passed digest verification, and normal daemon-side downloads subsequently completed when performed sequentially. No invalid image reference, digest mismatch, certificate trust failure or authentication rejection was found. The specific upstream network component causing the earlier stalls is not proven.

Both pinned images are now locally available:

- kindest/node v1.34.11, index SHA256 `44e222ee2132dab25ff87301682f89eb82c7880ea3a1bf543bfe9708fd08d67d`.
- Python 3.12.10 slim-bookworm, index SHA256 `fd95fa221297a88e1cf49c55ec1828edd7c5a428187e67b5d1805692d11588db`.

The deployment path now prefetches the two project images sequentially, uses their immutable cache entries and retries transient transport failures with bounded backoff. It does not retry authorization failures or substitute another image. TLS verification remains enabled; signed CDN query strings are redacted from saved evidence. The actual application image built successfully from the pinned Python base and Linux dependency lock, loaded onto all kind nodes, and deployed successfully.

No global DNS/proxy/firewall/WSL settings, unrelated containers or images were changed. The pre-existing n8n container remained stopped and untouched. See `docs/docker-downloads.md`, `scripts/diagnose_registry.py` and `scripts/image_downloads.py`.

## Local verification

- `python -m pytest -q --junitxml=evidence/unit-tests.xml`: **14 passed in 4.45 seconds**, one Starlette warning about future httpx TestClient deprecation.
- Tests include real request counters, delays and CPU execution; workload bounds/concurrency; fault authorization/expiry; a real isolated HTTP crash process exiting with code 23; manifest security/topology; ownership and explicit context guards; and transient image retry/cache/error-redaction behavior.
- Python compilation, PowerShell parsing and dependency checks passed. Actual Linux image build, per-pod dependency checks and live acceptance checks passed.
- The original failed live verification is preserved in `evidence/phase2-initial-failure.json`. Previous failures remain in lifecycle history; the current Phase 2 report records success.

## Hardware and remaining limitations

Windows 11 Pro build 26300; i5-1235U, 10 cores/12 logical processors; ~7.68 GiB usable RAM. Docker Desktop 4.55.0 / engine 29.1.3 with WSL2 Linux has ~3.66 GiB VM RAM. Host Python 3.12.10, Node 22.15.0/npm 10.9.2, Git 2.55.0, gh 2.80.0, kubectl 1.34.1; repository-local kind v0.33.0. Client/server minor versions match.

The post-deployment host memory observation was 814840 KiB (~0.78 GiB) free, and C: had about 21.6 GiB free. A real Docker stats snapshot reported roughly 855 MiB for the control plane and 276/284 MiB for the workers. These are point observations, not a capacity benchmark. The VM budget is shared across nodes; their displayed limits must not be summed as independent physical capacity. Reinspect memory/storage before monitoring, heavier load tests or Floci. Three kind nodes share one laptop/VM and do not provide physical-host high availability.

The full management platform is not complete: no deployed Prometheus/Metrics Server, custom router/scaler/healer, management API/SQLite, React dashboard, automatic rollback, Locust comparisons or Floci integration yet. No performance improvement or benchmark result is claimed. Academic report, slides and recording remain out of scope.

## Evidence and next phase

- `evidence/environment.json`, `evidence/kind-tool.json`: original environment and checksum-verified tooling.
- `evidence/registry-diagnosis.json`, `evidence/image-downloads.jsonl`: real transport/digest/cache observations.
- `evidence/lifecycle-attempts.jsonl`: creation/build/deployment/verification history.
- `evidence/phase2-verification.json`, `evidence/phase2-initial-failure.json`: current live success and preserved initial failure.
- `evidence/application-access.json`, `evidence/container-runtime.json`, `evidence/host-memory-after-phase2.json`: actual HTTP access, Linux container security/dependencies and resource snapshots.
- `evidence/unit-tests.xml`: 14 passing local tests.

The requested Phase 2 stopping gate has been reached. Next is Phase 3 (Prometheus and Metrics Server) after this progress report, with a fresh resource check and the acceptance gates in `docs/roadmap.md`. Keep Floci disabled until the complete core stability gate; no Floci container or Boto3 integration was added.
