# CloudOps project status

Updated 2026-12-14 PKT.

## Current checkpoint

**Phases 1–8 are verified; Phase 9 is next under the sequential Phase 7–9 authorization.** Latest complete Phase 6 acceptance commit is 41edcd9. The full new request is docs/phase7-9-request.md. Verified React integration/resource checks must precede Floci. Stop before comprehensive Phase 10 benchmarks and academic deliverables.

## Phase 8 — verified

Seven React pages use actual backend observations and persistent records. The existing manager serves production assets (image 0.8.0), without another frontend container or external asset dependency. Browser checks exercised all pages, node/pod inspection/search, fixed/HPA/custom switching, actual fixed 2→3→2, all routing strategies, incident filters/timelines, healing pause/resume, every bounded traffic profile, opt-in crash/unresponsive faults and restoration. Actual traffic reached about 16 req/s; job 79ea8b3645 recorded 1,012 HTTP 200 responses in 61.2 seconds. New fault records INC-0031/0032 resolved with native recovery attribution. Desktop/mobile screenshots and DOM observations are retained. The 390-pixel viewport/document widths matched; tables scroll within panels. Invalid duration produced a visible error; the inspected production console had no errors/warnings.

**72 Python tests, two frontend tests and 15 production/static/API/baseline checks passed.** Production build passed and npm audit reported zero vulnerabilities. Regressions passed: **18 routing, 13 scaling, 40 monitoring and 7 TLS/RBAC checks**. Actual custom and HPA scale-up/down and persistence after manager replacement remained functional. All four loopback access endpoints returned HTTP 200. Final state: fixed two across both workers, HPA absent, adaptive routing, healing enabled, fault controls disabled. The reconnecting access helper owns only its own children and leaves occupied ports untouched. See docs/dashboard.md, docs/operations.md and evidence/phase8-*.

Harness notes preserve the corrected benchmark field assumption and an overlapping baseline assertion during routing regression. The final verifier ran sequentially and checked actual termination evidence. A crash can initially be classified unresponsive before termination is reported; INC-0031 retained that classification while evidence records exit 23 and verified recovery. Preserving subsequent specific diagnosis is a Phase 9 improvement; no historical records were relabeled to pass. Component inspection is an observed snapshot, refreshed by reopening. Polling, shared-host limitations and process-local router counters are explicit. Formal performance results remain empty. No Floci container was introduced during Phase 8; Phase 9 follows this verified commit/push.

## Phase 7 — verified

Docker Desktop was stopped at session start. Starting it recovered the existing three kind nodes with original UIDs and persistent data. Docker changed their internal IP assignments; scoped monitoring hostAliases were reconciled to verified Docker/Kubernetes IP agreement, preserving TLS, certificates, images and PVCs. A baseline verifier wrongly required lifetime-zero restarts after Docker restart; it now checks restart-count changes against the captured baseline. The initial failed record is retained. A new temporary process-scoped sleep inhibitor is active for this session.

The FastAPI backend is integrated into the existing singleton manager, image cloudops-runtime:0.7.2, reusing its Lease/action lock, controllers, collectors and SQLite PVC. It exposes scoped infrastructure/component inspection, resource and per-pod/proxy metrics, actual Prometheus history, sampled replica history, validated fixed/HPA/custom policies, persistent routing selection, incident/action/decision/event pagination and filters, bounded real workload jobs and a reversible opt-in fault window. Swagger/OpenAPI is available at the manager /docs. Bearer authentication and strict HTTP-only browser sessions, CSRF, explicit local CORS, one-use login tickets, input bounds and redacted validation errors protect the surface. Fault credentials are distinct from administrator credentials.

**72 local tests and 47 live API checks passed.** Live checks covered auth/session/CSRF/CORS/tickets, every API group, actual telemetry/history, all three strategies, job start/stop/limits, native HPA creation/removal, custom API-driven 2→3→2, actual exit-23 crash and unresponsive timeout/liveness failure, observed incident recovery, automatic window expiry and history/configuration after manager replacement. The first API fault run exposed a startup-age filter that lost an actual new crash; the detector now records terminations/backoff regardless of initial readiness grace. Failed evidence and the observed persisted restart-without-incident diagnosis are retained separately.

Regressions passed: **18 routing, 13 scaling, 40 monitoring and 7 TLS/RBAC checks**. Existing cluster/PVC/monitoring were retained. Final state is fixed two, HPA absent, fault window disabled and sample token reference removed. Typical observed manager/router memory was 55Mi/46Mi; no backend container was added. Evidence is evidence/phase7-*, documentation is docs/backend.md. No React UI, Floci or Phase 10 experimental results were claimed at this gate.

## Phase 6 — verified, including integrated acceptance

Recovery is implemented inside the existing manager, image 0.6.2. SQLite schema 2 retains Phase 5 records and adds incidents/actions, persisted pod restart baselines, deduplication, cooldowns, retry budgets, recovery verification, native/custom attribution and bounded routine history retention. Direct health probes, owner chains, actual events and distinct fresh resource samples supply diagnosis. CPU/memory incidents coordinate with the selected scaling owner; healthy pressure pods are not deleted. Stable-rollout generation/replica checks and exact ready/routed pod-name matching prevent premature resolution.

**58 local tests, 25 recovery live checks and 5 bad-rollout checks passed.** Actual crash, hang, readiness failure, CPU and memory pressure, repeated failures/backoff, denied-action records, unresolved-while-unhealthy status and history after manager replacement were verified. A bad rollout remained unresolved while two older replicas served; explicit probe restoration and stable updated replicas were required for resolution. No automatic rollback was implemented.

Regressions passed on manager 0.6.2: **18 routing, 13 scaling, 40 monitoring and 7 TLS/RBAC checks**. Custom and HPA again performed real 2→4→2 changes while recovery ran. Router strategy batches each reached both pods with 24/24 observed responses; a separate concurrent RR batch also returned 24/24. These are functional runs, not comparative performance claims. Original Phase 3/4/5 evidence was preserved.

Evidence explicitly records resumed recovery verification segments after two harness races; failed records remain separate. The first engine run exposed unnecessary deletion during native startup; a longer grace and fresh HTTP recheck fixed it. A routing regression exposed an incorrect exact-balance assertion under changing concurrent capacity; the verifier now checks sequential rotation and concurrent capacity independently. See docs/recovery.md and evidence/phase6-*.

The final integrated scenario passed **6 checks**, including a separate actual post-run audit of all four scaling mutations: 2→3→4→3→2, each persisted as verified_ready. Under adaptive routing, the bounded 93.11-second traffic run returned **2,053 HTTP 200 and 54 HTTP 503 responses**. The 503 responses occurred during the deliberately injected readiness failure; this is not a zero-loss claim. The failing backend was excluded, CloudOps requested its guarded replacement, Kubernetes created the replacement, and routing resumed to the replacement. Kubernetes-transition-to-detection was 3.67 seconds; detection-to-verified-recovery was 27.64 seconds for this single run, not a comparative benchmark. Prometheus confirmed positive success counters for all five involved pod names, including the replacement.

Post-integration monitoring again passed **40 checks**; final baseline/access passed **16 checks**. Three original kind nodes are Ready without resource pressure. Two restored sample pods, one per worker, have zero restarts. All seven baseline scrape targets are healthy. The final policy is fixed two, HPA absent, custom healing enabled and the Lease held. All 24 recorded test incidents are resolved; unsuccessful action rows remain failed. Fault controls are disabled and the ephemeral test Secret is removed. Sample, custom router and Prometheus access were restored and verified at 127.0.0.1:18080, :18081 and :18090. No current scaling/recovery collector errors remain.

Latest host snapshot showed about 0.77GiB free physical RAM and 17.1GiB free disk. Typical observed manager/router memory was 50Mi/48Mi. The user-requested process-scoped Windows sleep inhibition protected the development session; closing cleanup uses a five-minute grace period before releasing it so the final response can arrive. No permanent power settings were changed. Evidence: phase6-integrated-verification.json, phase6-final-monitoring-regression.json and phase6-final-state.json.

## Phase 5 — verified

The Python manager uses existing verified collectors and real router traffic, CPU, memory, latency, failure rate and recent rate trends. Separate up/down conditions, cooldowns, continuous quiet stabilization, readiness verification and conservative shared-VM/scheduler capacity checks bound replicas to 2–4. Fixed, native CPU HPA and custom modes switch under one action lock and Kubernetes Lease; custom writes are refused while an HPA owns the target. SQLite policy, scaling decisions and engine events persist on a 1Gi PVC. No additional database or monitoring service was installed.

Verification: **50 local tests**, **13 scaling live checks**, **40 monitoring regression checks**, **7 TLS/RBAC regression checks** passed. Custom and native HPA each performed actual 2→4→2 changes; router discovery matched each ready count. Controlled custom traffic returned 1,238 HTTP 200 responses across four pods; HPA traffic returned 1,735 HTTP 200 responses. These functional loads are not comparative benchmarks. Manager replacement retained the policy and prior decision IDs.

The first live run exposed false monitoring liveness restarts and an idle CPU threshold that blocked downscale. Narrow probe timeout changes preserved images, trust and storage; CPU hysteresis now accommodates observed idle overhead while retaining all other quiet conditions. Final monitoring pods have zero restarts. Failed evidence is retained separately. See docs/scaling.md and evidence/phase5-*. Phase 4 was pushed as 07c14dd.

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

The kind node topology is preserved. Application pod identities and restart counters changed only through authorized scaling, bounded faults and test-control rollouts; earlier zero-restart/UID observations are historical milestone evidence. Monitoring APIs/collectors were reused; no dependencies were reinstalled on the host. TLS checks remain enabled. The normal two-replica baseline has seven Prometheus targets including the router.

## Resource constraints and operation

Windows laptop: 7.68 GiB usable RAM; Docker VM about 3.66 GiB, shared by all three kind nodes. Recent host free memory was approximately 0.67 GiB; inspect again before Phase 5. Control all infrastructure operations through the repository kubeconfig/context and ownership record. Do not sum node capacities as independent physical hardware.

See docs/routing.md for deployment, verification and local proxy tunnel commands; docs/monitoring.md for monitoring and Python collectors. Loopback tunnels were restored and verified at 127.0.0.1:18080, :18081 and :18090. Selected-pod replacement can end a port-forward; use the documented commands to reopen it. The general backend/dashboard runs in the existing manager; see docs/dashboard.md and docs/operations.md.

## Remaining phases and limitations

Phases 1–8 are verified. Phase 9 optional Floci contracts/integration and advanced rollback/diagnosis/policies are next. Formal Locust evaluation remains Phase 10; academic deliverables remain deferred.

Missing/stale metrics remain explicit rather than fabricated as zero. Adaptive routing is a documented heuristic with cold/stale latency priors, not a proven optimization. Polling permits transient errors before exclusion. The system shares one laptop/VM, is capped at four sample replicas, and uses singleton router/manager plus local SQLite storage. Router strategy/EWMA/in-flight state is process-local; Phase 7 persists the selected strategy and restores it after router replacement. Detailed planning/original requirements remain in PROJECT_SPEC.md and docs/phase4-6-request.md. Private GitHub repository: https://github.com/FarheenShaikh06/CloudOps.
