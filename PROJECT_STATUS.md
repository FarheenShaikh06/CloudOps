# CloudOps project status

Updated 2026-12-13 PKT. Runtime observations and unit fixtures are distinguished below.

## Current milestone

**Phase 3 — Monitoring and Metrics Integration is implemented and verified.** Phases 1–2 remain verified. The original three nodes and both application pods were preserved, with unchanged node/pod UIDs, application deployment generation 1, worker placement and zero application restarts. Phase 4 has not begun. Floci remains deferred until the complete core is stable.

Private repository: [FarheenShaikh06/CloudOps](https://github.com/FarheenShaikh06/CloudOps). Previous verified Phase 2 milestone: `10b75ba`. Phase 3 source, documentation and sanitized real evidence are maintained on main.

## What Phase 3 adds

- Prometheus 3.17.0 and Metrics Server 0.9.1 as two resource-capped pods in `cloudops-monitoring`; no operator, Grafana, node-exporter, kube-state-metrics, Alertmanager or Floci.
- Six healthy Prometheus targets: each of the two sample pods separately, all three kubelet /metrics/resource endpoints, and Prometheus itself.
- Application scrapes every 5 seconds; kubelet scrapes and Metrics Server collection every 15 seconds. Prometheus has a 1Gi PVC, 2-hour retention and 256MB retained-block setting.
- Read-only Python modules in `cloudops/monitoring/` for verified Kubernetes API/Metrics API reads, resource normalization, Prometheus queries, per-pod distribution and explicit missing/stale/error states. Host CLI: `scripts/monitoring_snapshot.py`.
- Dedicated collector RBAC; actual collection succeeds with its short-lived token while secrets, /scale and scale mutation are denied.
- Certificate validation remains enabled for kubelets and the aggregated Metrics API. Existing hostname certificates/CAs are trusted inside only the monitoring pods. A local serving CA/certificate protects Metrics Server. No kubelet, node, application or global networking/security configuration was changed.

See `docs/monitoring.md` for setup, query definitions, trust enrollment, resource budgets, sources and limitations. Architecture and unified requirements were updated.

## Verification results

| Verification | Actual outcome |
| --- | --- |
| Local tests | **40 passed**, 1 existing Starlette/httpx TestClient deprecation warning; latest run 4.06 seconds |
| Live functional integration | **40 checks passed**, final run started approximately 04:37 PKT |
| Live TLS/RBAC integration | **7 checks passed** |
| Prometheus / Metrics Server | Both Ready, zero container restarts; metrics.k8s.io available |
| Resource metrics | Valid CPU/memory for all three nodes and both sample pods through Metrics Server and Prometheus |
| Kubernetes state | All nodes Ready without Memory/Disk/PID pressure; both sample pods Ready; desired/current/ready/available replicas all 2 |
| Controlled traffic | Final run: 181 successful HTTP 200 requests, 18 deliberately rejected HTTP 422 requests, zero unexpected transport errors; additional seed/validation requests were also observed |
| Per-pod application metrics | Incoming/completion RPS, success/failure counts, mean/p95 latency, sampled active requests and distribution retrieved separately |
| Missing/stale data | Live absent-series and historical-stale rejection; local tests also cover NaN/Infinity, timeouts, malformed/empty resources, partial pods, invalid units and forbidden TLS bypass |
| Phase 2 preservation | Original node/pod identities and deployment generation unchanged; Service DNS, bounded work, access, disabled fault controls and placement still pass |
| Repeat deployment | End-to-end wrapper rerun succeeded with monitoring Deployments/ConfigMaps/Secret unchanged; no application redeployment |
| Other checks | Python compilation, PowerShell wrapper parsing and pip dependency check passed |

The resource collectors were also exercised after the latest source-timestamp freshness guards were added. TLS tests accepted the correct CA/hostname and rejected both a wrong hostname and an untrusted CA. No TLS verification was disabled to resolve setup errors.

### Actual application observations from the final traffic run

These are functional observations from `evidence/phase3-verification.json`, not benchmark comparisons or improvement claims. Rates are one-minute estimates and p95 is histogram-based.

| Pod suffix / worker | Controlled success / rejected | Incoming RPS | Completion RPS | Mean latency | p95 latency | Active peak |
| --- | --- | --- | --- | --- | --- | --- |
| hbzrp / worker2 | 120 / 12 | 2.40 | 2.480 | 368.13 ms | 485.83 ms | 2 |
| xxxbz / worker | 61 / 6 | 1.291 | 1.295 | 354.82 ms | 485.45 ms | 1 |

Incoming observations use completed + currently active requests over the middleware's identical scope; their rate is calculated from that monotonic sum. Completion throughput is exposed separately. No application rollout was needed. Success includes 2xx/3xx and failure includes 4xx/5xx; this phase intentionally exercised client rejection responses, not crashes/5xx injection. Metric counters include all observed seed/access traffic too, so cumulative totals are not limited to the table's workload requests.

### Resource observations

A later actual snapshot (approximately 04:39 PKT) showed node CPU usage about 0.260/0.050/0.048 cores and working-set memory about 786.68/292.71/401.69 MiB for control-plane/worker/worker2. Sample pods used about 0.00424/0.00423 cores and 40.51/38.12 MiB. These are timestamped point observations, not capacity/performance benchmarks.

A separate monitoring-pod snapshot recorded Metrics Server at about 5m CPU / 22.52 MiB and Prometheus at about 6m CPU / 117.36 MiB. Configured requests/limits: Prometheus 100m/96Mi requested, 500m/256Mi limited; Metrics Server 50m/48Mi requested, 300m/128Mi limited. The host had about 0.80 GiB free RAM and C: about 18.4 GiB free during the post-deployment checks. Reinspect resources before additional components.

## Access and reproduction

- Prometheus local UI/targets: **http://127.0.0.1:18090/targets**.
- Sample application remains **http://127.0.0.1:18080/identity**.
- Existing loopback-only background tunnels were left running; their PIDs/logs are in ignored `work/`. Reboot/pod replacement can end a tunnel; see README/docs for restart commands.
- Reproduce deployment and all live checks with `./scripts/Deploy-Monitoring.ps1`. This reuses the owned cluster and does not apply the Phase 2 core manifest.
- Print actual data with `.venv/Scripts/python.exe scripts/monitoring_snapshot.py`.
- Future in-cluster consumers use the read-only collector service account and verified service-account CA/token, not admin credentials.

## Architectural decisions and limitations

1. Health, restarts and desired/current replica state are authoritative Kubernetes API snapshots rather than historical Prometheus state time series; no extra state exporter was added.
2. Scrape health is not application readiness. Later routing/healing must combine Prometheus availability with Kubernetes readiness. Partial expected-pod results and stale inputs must suppress affected decisions; missing/undefined values are not fabricated as zero.
3. Mean/p95 latency is unavailable during idle windows with no observations. This is expected. CPU is cores and memory is working-set bytes; percentages identify their denominator. Node capacity is the shared kind/VM view, not three independent physical laptops.
4. The 256MB setting limits retained Prometheus blocks, not all WAL/head space. PVC data can survive Prometheus pod replacement but not cluster deletion; it is not an infrastructure backup.
5. The local serving certificate expires after 90 days (CA after 365). Renew locally before expiry. Deployment fails closed near expiry; changed CA/config files require restart/reload of monitoring components. Trust enrollment is specific to these owned kind nodes.
6. Initial monitoring setup hit multiarchitecture image export and unqualified containerd import-name mismatches. Resolved with published linux/amd64 manifest digests and exact-digest canonical/CRI aliases. Only the new monitoring resources/image metadata were changed; existing nodes/runtime/application were not replaced.
7. Full controlled benchmarks, long-duration stability, custom routing/scaling/healing, backend/database/dashboard and automated rollback remain later phases. No performance improvement is claimed. No academic report, presentation or recording was created.

## Evidence and history

- `evidence/phase3-verification.json`: 40 actual live functional checks, real traffic, infrastructure and per-pod Prometheus values.
- `evidence/phase3-security-verification.json`: 7 actual positive/negative TLS and least-privilege checks; no tokens or private keys.
- `evidence/phase3-unit-tests.xml`: 40 local tests, including explicitly identified unit fixtures.
- `evidence/phase3-current-snapshot.json`: actual CLI collector output including explicit unavailable idle metrics.
- `evidence/phase3-monitoring-resources.json`: actual monitoring-pod CPU/memory timestamps/windows.
- `evidence/monitoring-trust.json`: node UIDs and public CA fingerprints.
- `evidence/image-downloads.jsonl`: real pinned-image download/cache records.
- Phase 2 evidence is retained, including `phase2-verification.json`, `phase2-initial-failure.json`, original hardware/tooling and application/container runtime checks.

Phase 2 had 21 passing live checks and originally 14 local tests. Its single native pod replacement observation was 6.656 seconds, explicitly not a custom recovery benchmark. Phase 3 preserved the resulting application pods and did not repeat destructive pod-replacement tests.

The requested Phase 3 stopping gate has been reached. **Stop before Phase 4 and keep Floci deferred.**
