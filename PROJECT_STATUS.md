# CloudOps project status

Updated 2026-12-13 PKT.

## Current checkpoint

**Phases 1–4 are verified. Phase 5 is next; Phase 6 follows only after Phase 5 passes.** The current authorization is sequential Phases 4–6 in this session, with tests, evidence, documentation and a pushed commit after each phase. Stop before Phase 7. Floci, academic deliverables and advanced rollback remain deferred.

## Phase 4 — verified

- Lightweight direct-pod router in cloudops-management, image cloudops-runtime:0.4.2; 48Mi/50m requests and 128Mi/400m limits.
- Namespace-scoped EndpointSlice/pod discovery, UID/IP/readiness/termination validation, active HTTP health checks, discovery TTL and circuit exclusion.
- Round robin, least active in-flight requests, and explainable adaptive scoring using observed response EWMA, active work, and fresh CPU/RPS where available.
- Atomic selection/reservation, four-request backend capacity, bounded queue/timeouts, response/query limits, authenticated internal controls and expiring quiesce.
- Real per-pod/strategy distribution, latency and client/arrival metrics integrated with the existing Prometheus by config reload.
- No core node, sample image, monitoring version or kubelet configuration replacement. Authorized tests temporarily used 2→3→2 replicas and a disposable unready canary, then cleaned up.

Verification: **45 local tests passed**, **17 routing live checks passed**, and **40 monitoring regression checks passed**. Round robin and least-active each distributed their 48 controlled requests 24/24; adaptive distributed 23/25. Live checks proved busy-backend avoidance, selection of the lower real workload score, direct response identity, new-replica traffic, unready/removed endpoint exclusion, authorization and Prometheus ingestion. These are functional observations, not comparative performance results.

A repeat test on an earlier router version exposed adaptive overload (backend 429 responses). Capacity-aware queueing fixed it; the failed record is preserved in evidence/phase4-initial-failure.json. Final live verification passed on 0.4.2. This limitation and scoring priors are documented in docs/routing.md.

Evidence: evidence/phase4-unit-tests.xml, evidence/phase4-verification.json, evidence/phase4-monitoring-regression.json. Existing Phase 3 evidence is retained separately. Routing state is process-local; durable management records/configuration are Phase 5/6 work. The router is intentionally a single replica for authoritative local in-flight counts.

## Earlier milestones retained

Phase 2 verified three Ready nodes, two sample replicas, per-worker placement, Service/host access, RBAC and a native pod replacement. Phase 3 added Prometheus 3.17.0 and Metrics Server 0.9.1 with verified TLS, 40 functional checks, 7 TLS/RBAC checks and 40 local tests. Their original evidence remains under evidence/phase2-* and evidence/phase3-*. Phase 3 commit: 78d89f2.

The current cluster and original two sample pods remain healthy with zero restarts. There are seven healthy Prometheus targets including the router. Monitoring APIs/collectors were reused; no dependencies were reinstalled on the host. TLS checks remain enabled.

## Resource constraints and operation

Windows laptop: 7.68 GiB usable RAM; Docker VM about 3.66 GiB, shared by all three kind nodes. Recent host free memory was approximately 0.67 GiB; inspect again before Phase 5. Control all infrastructure operations through the repository kubeconfig/context and ownership record. Do not sum node capacities as independent physical hardware.

See docs/routing.md for deployment, verification and local proxy tunnel commands; docs/monitoring.md for monitoring and Python collectors. Sample and Prometheus tunnels remain at 127.0.0.1:18080 and :18090 respectively. No general backend/dashboard is implemented yet.

## Remaining phases and limitations

Phase 5 must add real multi-metric auto-scaling, fixed/HPA/custom ownership transitions, cooldown/stabilization/capacity checks and persistent decision records. Phase 6 must add evidence-based incident diagnosis, bounded coordinated remediation and persistent recovery histories, then integrated traffic/scaling/failure verification. Only proceed after each essential gate passes.

Missing/stale metrics remain explicit rather than fabricated as zero. Adaptive routing is a documented heuristic with cold/stale latency priors, not a proven optimization. Polling has bounded detection delay. Detailed planning/original requirements remain in PROJECT_SPEC.md and docs/phase4-6-request.md. Private GitHub repository: https://github.com/FarheenShaikh06/CloudOps.
