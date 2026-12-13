# CloudOps — unified project specification

## Purpose and boundaries

CE408 Cloud Computing semester project for a final-year Computer Engineering student at GIKI. Build a technically substantial, functioning cloud-native infrastructure management platform demonstrating containerization, Kubernetes orchestration, elasticity, adaptive load balancing, high availability, fault tolerance, cloud networking, resource optimization and automation. The custom management engine is the primary technical contribution. A basic Docker deployment or hosted application is insufficient.

The complete platform runs locally on this Windows laptop using free software. No AWS, Azure or GCP accounts, resources, paid APIs or charges. Do not modify unrelated infrastructure. Inspect hardware/software first. Never fabricate metrics, successful executions, histories or performance claims. Do not prepare an academic report, presentation or video yet.

This document consolidates the original request, optional Floci enhancement and subsequent workflow. The verbatim initial request is in docs/original-request.md. Floci adds services and never replaces the core. Phases 1–3 were verified and reported. The user now authorizes Phases 4–6 sequentially in one session, with local/live/regression tests, evidence, status, commit and push after each successful phase, then automatic progression. Stop before Phase 7. The complete latest request is preserved in docs/phase4-6-request.md.

## Core architecture

Windows → Docker Desktop Linux/WSL2 → dedicated kind `cloudops` cluster (one control plane, two workers). Workloads use namespace `cloudops`; monitoring will use `cloudops-monitoring`. Repository-local kubeconfig and explicit context isolate all operations. Kubernetes native recovery is the baseline.

Traffic path: local user/Locust → custom Python reverse proxy → individual ready pod IPs discovered through Kubernetes EndpointSlices. ClusterIP is bootstrap access in phase 2 only; the later comparative routing path must actually choose each pod. Kubernetes API watches and bounded active health checks remove unhealthy/stale endpoints and discover new replicas. React dashboard → authenticated FastAPI management API → modular engine and SQLite. Prometheus, Metrics Server and Kubernetes API supply actual telemetry. Engine cycle: Monitor → Analyze → Decide → Execute → Verify → Record.

Local host port-forwarding binds 127.0.0.1 only. Later proxy and management services live inside the cluster so they can reach pod IPs. The dashboard may run locally through Vite during development and as static assets in a container later. NGINX is optional for frontend serving, not a substitute for custom routing. See docs/architecture.md for the full diagram, trust boundaries and phase labels.

## Requirements and acceptance criteria

| ID | Requirement | Acceptance evidence |
| --- | --- | --- |
| INF-1 | Dedicated one-control-plane/two-worker cluster; namespaces, deployments, Services, limits/requests, startup/readiness/liveness probes, scheduling and least-privilege RBAC | Three Ready nodes; worker labels; ready replicas on both workers; context-bound rollout, DNS/service and HTTP checks; RBAC positive/negative tests |
| APP-1 | Lightweight containerized FastAPI workload: normal endpoints, health, Prometheus metrics, instance identity, bounded CPU work, configurable delay, controlled failure | Real HTTP tests, validation/rejection tests, per-instance responses, nonroot container and probe checks |
| LB-1 | Round robin, least connections, custom adaptive workload-aware routing | Controlled strategy comparisons on identical traffic; actual pod destinations and request counts; dynamic scale/discovery and unhealthy exclusion tests |
| LB-2 | Adaptive score uses backend health, active requests and observed response latency; CPU where useful | Explain score, EWMA/windowing, telemetry freshness, missing-data behavior and circuit breaking; no invented CPU |
| SCALE-1 | Custom Python controller uses Kubernetes API and real CPU, request rate, latency and recent trends | Recorded inputs, freshness, proposed/executed decision and explanation; observed scale-up/down under load |
| SCALE-2 | Bounds, thresholds, cooldown, stabilization and safe downscale; fixed/HPA/custom independent modes | One owner enforced by serialized mode transition; delete/disable HPA before custom, stop custom before HPA/fixed; replica limit and cooldown tests |
| HEAL-1 | Custom failure monitoring, diagnosis, policies, remediation and verification for crashes, unresponsive instances, repeated failures, resource pressure and unhealthy deployments | Real fault scenarios; causes, timestamps, native/custom attribution, action, outcome and recovery duration saved |
| HEAL-2 | Prevent restart loops; advanced automatic deployment rollback only after recovery is stable | Incident correlation, retry budgets, backoff, quarantine/manual escalation; bad rollout detection and verified rollback to recorded healthy revision |
| MON-1 | Prometheus + Metrics Server + Kubernetes API collect CPU, memory, node/pod health, replicas, request rate, latency, throughput and errors | Actual scrape targets, /metrics and metrics.k8s.io data; missing/stale metrics exposed as unavailable |
| ENG-1 | Modular Monitor → Analyze → Decide → Execute → Verify → Record engine | Separate collectors, analysis, policies, executors, verification, persistence; dry-run and live action audit |
| API-1 | FastAPI integrates Kubernetes, Prometheus, engine, React; SQLite persistence | Status, metrics, config, incidents, policies, strategies, bounded testing and experiment APIs; validation, auth, safe errors and real persisted records |
| UI-1 | Professional React dashboard | Overview (cluster/pods/resources/traffic/latency); Infrastructure (nodes/pods/deployments/placement); Auto-Scaling (mode/policy/replicas/history); Load Balancing (strategy/health/distribution); Incidents (diagnosis/actions/history); Testing (traffic/faults); Evaluation (actual results/graphs) |
| UI-2 | Functional controls and actual data only | End-to-end tests of controls against infrastructure; explicit empty/unavailable states; no hardcoded metrics/incidents |
| BENCH-1 | Locust normal/ramp/spike/decrease/failure-under-load workloads | Repeatable seeded scenarios, warmup, run duration, concurrency, initial replica state and resource caps recorded |
| BENCH-2 | Compare fixed vs HPA vs custom, RR vs least connections vs adaptive, native vs custom healing | Consistent conditions and isolated variable; repeated trials; real average/p95 latency, throughput, failure rate, CPU/memory, replicas, resource consumption, recovery time |
| BENCH-3 | CSV/JSON exports and meaningful comparison graphs | Raw results and metadata retained; time-aligned telemetry and units; no improvement claim without measurements; no fake placeholder results |
| REPO-1 | Private authenticated-account GitHub repository `CloudOps` maintained throughout | Complete code, Dockerfiles, manifests, monitoring config, setup/deploy/test/cleanup, actual benchmarks, architecture, README, dependency files, .gitignore, .env.example; verified milestone commits and pushes; no secrets |

## Optional Floci integration — after core stability

Floci is a local AWS-compatible service emulator. kind/Kubernetes, Prometheus, custom routing, custom scaling and custom self-healing remain the infrastructure and evaluation baseline. Do not run Floci containers until core integration and resource checks pass. No claim of full AWS compatibility. Documented support is distinct from local runtime verification; see docs/floci-assessment.md.

| Service | Purpose | Mandatory local contract tests before enabling |
| --- | --- | --- |
| S3 | Benchmark CSV/JSON/graphs, sanitized infrastructure backups and incident exports | Create/list bucket, put/get/head/list/delete object, byte/hash equality; persist/restart/read; restore a backup into a disposable local target |
| CloudWatch Logs (`logs` in Boto3) | Centralized structured application/engine/infrastructure logs | Create group/stream, put/get/filter events, retention and ordering/error behavior; restart persistence; actual pod logs with pod/namespace/correlation identity |
| SNS | Local automatic failure notifications | Create topic, subscribe a local SQS queue, publish, verify exact delivered message, unsubscribe/delete; no real SMS/email or external subscription |
| SQS | Asynchronous incident processing and event architecture | Create queue, send/receive/delete, visibility retry, deduplication/idempotent handling, poison-message DLQ and redrive; restart persistence |

Implementation order after core gate: one pinned resource-capped Floci instance → local-only Boto3 client and deny-external tests → S3 → Logs → SNS-to-SQS → asynchronous incident worker/outbox. SQLite remains authoritative; transactional outbox ensures incidents survive Floci downtime, with bounded retries/dead letters and idempotent consumers. Emulator failure must not interrupt core recovery. Compare overhead and optionally disable the layer for baseline experiments.

Boto3 must receive endpoint_url, region and literal dummy credentials explicitly. Allow only 127.0.0.1 on host or the exact dedicated Floci Service DNS in-cluster; reject missing endpoint, external hosts, arbitrary private addresses, userinfo and redirects. Block public/metadata egress with a tested policy where supported; kind's default network implementation must not be assumed to enforce NetworkPolicy. Disable metadata/shared-profile credential discovery and proxies. S3 uses path-style addressing and no external redirect/region fallback; request hooks must validate every resolved URL. Queue URLs and subscriptions must also be local. Test against poisoned AWS environment/profile settings, redirects, endpoint absence and emulator outage. Never instantiate a default AWS client or use AWS CLI commands without a validated endpoint. No Docker socket mount is required for these four services. Persistent volume data and backup recovery need explicit testing.

## Operational design decisions

- Start phase 2 at two replicas, one per worker through topology spreading and worker selectors. Default requests 50m CPU/64Mi and limits 500m/128Mi per sample. Adapt only with measured evidence, never silently remove a node or required capability.
- Management RBAC will scope mutations to named sample deployment, /scale and selected namespace pods; a read-only cluster role supplies node telemetry. No wildcard admin bindings. Sample has no Kubernetes token.
- Failure controls disabled by default; require explicit enablement plus ephemeral token, bounded duration, concurrency caps and per-pod targeting. Crash test must be explicit, attributable and reversible by Kubernetes.
- Use a leader/lease or single replica controller plus an ownership lock for scaling/healing; no competing autoscalers. Suppress scaling based on stale telemetry; downscale only after a stabilization window and in-flight-aware drain where applicable.
- SQLite is single-writer, local persistent storage with migrations and bounded retention; not a highly available database. Three kind nodes share one physical host and Docker VM; demonstrate pod/node tolerance, not laptop-level HA or cloud isolation.
- Monitor relative performance on this constrained laptop; document contention, thermal effects and common-host limitations. Keep Locust bounded. Prometheus retention/resource caps configured in phase 3.

## Environment and compatibility baseline (inspected 2026-12-13 PKT)

Windows 11 Pro build 26300; Intel i5-1235U, 10 cores/12 threads; 7.68 GiB usable RAM (about 0.69 GiB free initially); C: about 28.9 GiB free. Docker Desktop installed with Linux engine 29.1.3, WSL2 Ubuntu/docker-desktop installed. Docker was initially stopped and was started for this project. Docker reports 12 CPUs and 3.66 GiB VM RAM. Firmware virtualization field reported false, but HypervisorPresent=true and Docker Linux API became available; do not infer a BIOS blocker from the first field alone. Python 3.12.10, Node 22.15.0/npm 10.9.2, Git 2.55.0, gh 2.80.0, kubectl 1.34.1. kind absent from PATH initially, then v0.33.0 installed repository-locally. GitHub CLI token was initially invalid; user reauthentication subsequently enabled private repository creation and pushing (see status).

Main risks: low available host/VM RAM; image download/storage pressure; existing unrelated Docker workload must be preserved; kubectl/server version skew must remain within one minor; Docker CPU enumeration does not imply dedicated CPU resources. Pin a kind node/client combination and verify it. Later React tooling must support installed Node or use a repository-scoped supported runtime. Floci is optional due resource and compatibility gates. No live cluster, Floci contract or benchmark success can be inferred from this inventory.

## Delivery workflow

Phases 4–6 refinement: build real per-pod RR/least-active/adaptive routing with EndpointSlice discovery and measured telemetry. Then build a resource-aware multi-metric scaling controller with fixed/HPA/custom exclusive modes, bounds, cooldowns, stabilization and verified up/down behavior. Then extend native recovery with evidence-based detection/diagnosis, justified remediation, pressure coordination, deduplication/action budgets and verified outcomes. Persist incidents, recovery timings, decisions and engine events in SQLite across restarts. Test crashes, unresponsiveness, unready pods, repeated failures/CrashLoopBackOff and sustained resource pressure. Perform an integrated traffic → scale → discover → fail → recover test after all three gates. Preserve earlier verified functionality, use only local/free project infrastructure, keep Floci and advanced rollback deferred, and do not begin Phase 7 or academic deliverables.

Historical Phase 3 acceptance instructions: preserve the existing cluster and application. Deploy only Prometheus and Metrics Server using lightweight caps, dynamic per-pod scraping, real kubelet resource metrics and Kubernetes API state. Supply reusable Python collectors for later controllers/backends. Verify node/pod health, CPU/memory, restarts, desired/current replicas, RPS, successful/failed requests, mean/p95 latency, active requests and per-pod distribution. Exercise bounded traffic and explicit missing/stale states, save evidence, update status and push verified changes. Do not bypass TLS verification. The then-current stop before Phase 4 was superseded by the subsequent explicit Phase 4–6 authorization above; Floci remains deferred. Implementation and limitations are documented in docs/monitoring.md.

See docs/roadmap.md for ordered implementation and concrete gates. Review requirements/status before every phase; execute relevant tests, verify actual runtime behavior, save sanitized evidence, report limitations, update status and make a meaningful commit after each phase. Authentication failure does not stop local development. Create and push the private repository when authentication is restored; never expose tokens in logs. Finalization is a completeness/security review, not the first repository maintenance step.
