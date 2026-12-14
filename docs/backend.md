# Central backend

The FastAPI application now runs inside the original singleton manager at port 8081. It reuses the existing Lease, controller action lock, verified Kubernetes/Prometheus collectors and /data/cloudops.db PVC. No second controller, exporter, database server or backend container was introduced. The router remains a separate direct-pod proxy. Browser access is loopback-only:

```powershell
kubectl --kubeconfig work/cloudops.kubeconfig --context kind-cloudops -n cloudops-management port-forward service/cloudops-manager 18083:8081 --address 127.0.0.1
```

Swagger/OpenAPI: http://127.0.0.1:18083/docs and /openapi.json. All /api/v1 data and management endpoints require an administrator bearer credential or authenticated browser session. Generated credentials stay in project Kubernetes Secrets; do not commit or paste them into chat. Existing /admin endpoints retain their original token protection for regression tooling.

## API contract

Responses use available, observed_at, data and reason. Missing, stale and non-finite measurements remain unavailable/null; they are never replaced with invented values. Overview responses cache observations for five seconds and include their actual observation time. Browser polling can use five seconds for status and fifteen seconds for charts. Each metric also carries its own availability/reason.

| Endpoint under /api/v1 | Function |
| --- | --- |
| GET /overview | Infrastructure, real proxy/application telemetry, routing, scaling, active incidents, recent events, test window/jobs and source errors |
| GET /infrastructure | Nodes/roles/version/health/capacity/CPU/memory, pod placement/readiness/restarts/resources, current/desired/available Deployment replicas |
| GET /infrastructure/{nodes,pods,deployment}/{name} | Inspect a component already present in the project snapshot; outside objects return 404 |
| GET /metrics | Actual RPS, successes/failures, mean/p95 latency, active requests and individual-pod application metric series |
| GET /metrics/history?metric=...&minutes=... | Bounded real Prometheus history for RPS/latency/p95/CPU/memory/active; persisted actual Kubernetes observations for ready replicas |
| GET, PUT /scaling | Current policy/replicas/cooldowns/last inputs; validated exclusive fixed/HPA/custom transitions through the existing engine |
| GET, PUT /routing | Actual backend eligibility/in-flight work/latency/distribution and validated strategy changes |
| GET /history/{incidents,actions,decisions,events} | Actual SQLite records with bounded pagination; incident status/type/severity filters |
| PUT /healing | Enable/disable custom remediation while preserving detection/native observation |
| GET /tests | Actual traffic/fault jobs and current failure-window state |
| POST, DELETE /tests/traffic | Start one bounded real workload or stop it and persist its measured outcomes |
| POST /tests/window | Explicitly opt in to a temporary fault window or restore the original environment |
| POST /tests/fault | Apply an acknowledged crash, unresponsive or readiness fault to an actual owned Ready pod UID |
| GET /benchmarks | Explicit not_run/empty result state and planned result contract; no experimental values are fabricated |
| GET /integrations | Explicit deferred state until Phase 9 |

Traffic and latency metrics refer to actual requests through the custom proxy. Per-pod application metrics are separate and may also include direct verification traffic. Historical traffic gaps remain gaps; NaN becomes null, not zero. Failure/success totals can be zero only when anchored to an observed total counter with no such outcome label. CPU history is cores; memory history is bytes. Node metrics additionally expose measured fractions of configured capacity. All three kind nodes share one VM; their advertised capacities are not independent physical machines.

Replica history begins when the backend sampler starts, records observations every ten seconds and persists at most 720 samples. Prometheus retains its existing two-hour history. No current replica value is backfilled into the past. API pages cap at 100 records, and previous incident/action/scaling/event rows are reused through the schema-3 additive migration. Unknown newer database schemas are rejected.

## Authentication and safeguards

POST /auth/login exchanges a local administrator credential for an opaque eight-hour HTTP-only SameSite=Strict cookie scoped to /api. Cookie mutations require X-CloudOps-CSRF. Explicit local origins are allowlisted; wildcard credentialed CORS is forbidden. CLI callers can use the OpenAPI HTTPBearer scheme. POST /auth/tickets creates a one-time, sixty-second sign-in ticket for the later dashboard launcher; /auth/redeem consumes it once. Credentials/tickets are not logged or persisted in the project history. Sessions expire on manager replacement. Sign-in attempts are bounded; /auth/logout invalidates the session.

Traffic is limited to one job, 1–12 concurrent workers and 5–180 seconds. Profiles select bounded requests to the existing router only; arbitrary target URLs and commands are not accepted. Status counters, successful per-pod distributions and client timings come from actual HTTP responses. Outcomes are saved every second and after stopping. Interrupted running jobs are recorded as interrupted on restart and are never silently resumed. This lightweight interface can be reused by later evaluation; it is not a claim that comprehensive Locust benchmarking has happened.

Fault controls remain disabled by default. Arming requires fixed scaling mode, no HPA, a confirmed request and a 60–300-second expiry. The necessary opt-in environment rollout is explicit; it creates new application pod UIDs. Select a current pod after arming. Actual fault requests require another confirmation, a current owned Ready pod UID, at least enough remaining window time and fifteen seconds between requests. Each application fault is bounded to thirty seconds. Fault credentials are separate from administrator credentials and are mounted only during the opt-in window. The manager cannot read Kubernetes Secrets.

The exact original environment is saved durably before arming and restored after expiry or explicit disarm. Expired/restoring windows resume restoration after manager restart. A failed rollout is not mislabeled armed; the retained expiry/restoration record enables cleanup. The manager has patch permission only for the named sample Deployment. Its executors construct only the testing env-list replacement or the Phase 9 verified-template rollback; APIs accept no arbitrary manifest patch. Scaling/testing/recovery mutations share the same lock and Lease.

The first live API run exposed a real recovery gap: the startup readiness grace discarded a new container termination and persisted its restart baseline without an incident. The failed run is retained in phase7-initial-failure.json. Actual terminations/backoff are now detected even during startup; the grace still suppresses ordinary initial readiness noise. A unit regression and a real young-pod exit-23 test cover it.

## Reproduce verification

```powershell
.venv/Scripts/python.exe -m pytest -q
.venv/Scripts/python.exe scripts/deploy_manager.py
.venv/Scripts/python.exe scripts/verify_backend.py
.venv/Scripts/python.exe scripts/recovery_regression.py 7
```

The live verifier exercises authorization/session/CORS/CSRF/tickets, actual component/resource data, histories/filtering, every strategy, workload start/stop/limits, real metrics and historical series, native HPA creation/removal, custom 2→3→2, actual crash and unresponsive faults, automatic window expiry, CPU traffic and persistence after manager replacement. All tests are project-scoped. Evidence is saved separately from earlier milestones. Formal performance comparisons, React UI and Floci are later gates.

Docker restart recovery: scripts/reconcile_node_hosts.py compares current Docker/Kubernetes node IPs and updates only monitoring hostAliases when addresses changed, retaining hostname/CA verification. It preserves owned node UIDs and never recreates the cluster. Restart regressions compare counters with their captured baseline, not a lifetime-zero assumption.

## Phase 9 additions

Protected integrations APIs expose actual connectivity, paginated S3 archives, log events, SNS acknowledgements and SQS processing/queue state. Confirmed operations pause/resume optional delivery, enqueue a sanitized configuration backup, requeue at most 100 explicit failures or restore validated management policies from the same deployment's S3 archive. GET /advanced and PUT /advanced/policy expose real resource/request/limit analysis and bounded recovery/critical/opt-in rollback policies. All reuse existing authentication, CSRF, validation, ownership and persistence. No queue consumer executes recovery. See floci-assessment.md and advanced.md for limits and actual tests.

Swagger UI 5.36.0 JavaScript/CSS/favicon are served locally at /docs-assets; /docs and /openapi.json work without a CDN. /redoc redirects to that local documentation. Formal comparisons remain Phase 10; the historical Phase 7 verification section above records its earlier gate.
