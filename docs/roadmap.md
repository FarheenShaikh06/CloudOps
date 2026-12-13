# Implementation roadmap and verification gates

| Phase | Deliverable | Required execution gate |
| --- | --- | --- |
| 1 | Environment audit, unified spec, persistent rules, architecture, status, initialized Git | Actual hardware/software/runtime inventory; conflicts documented; requirement coverage checked; local milestone commit; GitHub auth checked |
| 2 | kind control plane + two workers; sample container; namespace, Service, resource/security policy, health probes, worker scheduling, read-only RBAC; deploy/test/cleanup scripts | Three Ready nodes, two ready replicas spanning workers, actual HTTP/identity/delay/CPU/metrics checks, RBAC allow/deny; native pod replacement tested and labeled; live evidence and commit |
| 3 | Prometheus + Metrics Server | Real scrape and resource metrics, bounded retention; unavailable/freshness handling; memory overhead recorded |
| 4 | Per-pod proxy with RR/least connections/adaptive | Actual destination distributions, readiness removal, new-pod discovery, latency/active count scoring under concurrent requests |
| 5 | Multi-metric scaler, fixed/HPA/custom modes | Live CPU/rate/latency/trend-driven up/down tests; mode exclusivity; bounds/cooldown/stabilization and complete decision records |
| 6 | Incident diagnosis, custom remediation and recovery verification | Crash/hang/repeated failures/resource pressure/unhealthy rollout tests; native/custom attribution; duration/outcome; restart budget/backoff/escalation |
| 7 | Management API, SQLite migrations and unified engine | Authenticated validated controls, real collectors/executors, persisted records, outage/error tests, end-to-end operations |
| 8 | Seven-section React dashboard | Real APIs and empty states; exercised controls; data matches Kubernetes/Prometheus/SQLite |
| 9 | Advanced features including automated rollback | Known-good revision retained; failed deployment detected and rollback verified; no uncontrolled action loops |
| 10 | Controlled Locust evaluation and graphs | Normal/ramp/spike/decrease/failure scenarios; three comparisons; repetitions, actual CSV/JSON + graphs, comparable conditions, resource/recovery measurements |
| 10b | Core stability acceptance | All core requirements reviewed; sustained integration run without uncontrolled failures; deterministic setup/cleanup and memory/storage budget checked |
| 10c optional | Floci contracts, then S3, Logs, SNS/SQS and async worker | Reinspect resources first; pin release/image; execute every contract in floci-assessment; deny-external tests; outage/persistence/idempotency/DLQ tests; each integration separately verified/committed |
| 11 | Repository finalization | Private GitHub repo kept current; all code/config/docs and real results included; secret review; clean checkout setup verified; no unverified claims |

Phases 5–6 introduce the persistent SQLite foundations and narrow authenticated engine controls required by their own acceptance gates. Phase 7 remains the future general management backend and API integration; it should reuse these foundations rather than replace them. Phase 6 rollout diagnosis observes incomplete revisions and verifies explicit operator restoration; automatic rollback stays Phase 9.

Repository creation/pushing is attempted from phase 1 when authentication permits and repeated at milestones. Phase 11 does not defer ongoing maintenance. Phases 1–3 were verified and reported. The current authorization is sequential Phases 4, 5 and 6 in one session. Verify, save evidence, update status, commit and push each phase before implementing the next; no further approval is needed between successful phases. After Phase 6 run the integrated scenario and stop before Phase 7. If blocked, diagnose within the current phase and report any required user intervention. Floci remains deferred.
