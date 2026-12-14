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
| 9 | Resource-gated Floci S3/Logs/SNS/SQS integration, then safe advanced features | Official pinned contracts run; local-only SDK deny-external tests; archive/log/event persistence, idempotency and outage isolation; dashboard data; verified-revision rollback and bounded policies |
| 10 | Controlled Locust evaluation and graphs | Normal/ramp/spike/decrease/failure scenarios; three comparisons; repetitions, actual CSV/JSON + graphs, comparable conditions, resource/recovery measurements |
| 10b | Core stability acceptance | All core requirements reviewed; sustained integration run without uncontrolled failures; deterministic setup/cleanup and memory/storage budget checked |
| 10c optional | Further emulator hardening after Phase 9 | Retain resource checks and contract/persistence/idempotency/DLQ tests; unsupported operations stay explicit |
| 11 | Repository finalization | Private GitHub repo kept current; all code/config/docs and real results included; secret review; clean checkout setup verified; no unverified claims |

Phases 5–6 introduced SQLite and narrow engine controls; Phase 7 reused them for the central API, Phase 8 added the rendered dashboard, and Phase 9 added optional guarded Floci and verified-template rollback. Phase 6 evidence remains the historical explicit-restoration baseline. Each milestone preserves earlier components and evidence.

Phases 1–9 are verified (Phase 7 ccbc43d; Phase 8 991f979; Phase 9 8d82c97). Their contracts, combined traffic→scale→dashboard→fault→recovery→local-cloud workflow, regressions and evidence remain retained. Current authorization continues through Phases 10–11 under phase10-11-request.md. Phase 10 requires sequential repeated Locust comparisons, actual CSV/JSON/graphs and benchmark upload/viewing integration; Phase 11 requires final audit, lifecycle/persistence verification and publication. Neither is marked complete before its actual gates pass. No academic report, slides or video work is authorized. Full disk/PVC disaster restore, an enforced egress CNI and automatic resource resizing remain explicit limitations.
