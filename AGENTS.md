# CloudOps development rules

- Read PROJECT_SPEC.md, PROJECT_STATUS.md and the applicable roadmap phase before each phase. Preserve every requirement; explicitly record scope changes and blockers.
- Work only in this repository and the dedicated `cloudops` kind cluster. Use the repository-local kubeconfig with explicit context `kind-cloudops`; never change unrelated clusters, containers, files or global configuration. No global prune.
- All infrastructure is local and free. Never provision real AWS, Azure or Google Cloud resources. Do not use real cloud credentials, paid APIs or billable services.
- Keep Kubernetes, Prometheus and custom routing/scaling/healing engines central. Floci is optional and disabled until the core is verified stable. Verify each required emulator operation against a pinned release before integration.
- Floci clients must use explicit allowlisted local endpoints, literal dummy credentials, disabled metadata and credential discovery, disabled proxies, path-style S3, timeouts and request/redirect endpoint checks. Missing/invalid configuration must fail closed. Never fall back to AWS.
- Inspect host and Docker resources before adding containers. Preserve the one-control-plane/two-worker requirement; report resource blockers rather than silently reducing functionality.
- Mark a phase verified only after actual execution satisfies its acceptance gate. Code presence, mocked tests, dry runs and documentation are not cluster/runtime evidence.
- After every phase: run relevant tests, save sanitized evidence, update status with implementation, results, limitations and pending work, then commit the verified milestone. Commit incomplete work only with explicit incomplete/blocked wording.
- Use pinned stable dependencies; record observed compatibility. No fabricated metrics, incident history, benchmark outputs or improvement claims. UI unavailable values are null with a reason.
- Exactly one scaling mode owns the deployment at a time: fixed, HPA or CloudOps. Serialize transitions, disable the prior owner and verify before enabling the next.
- Use least-privilege RBAC, bounded workload/failure operations, authenticated management mutations, cooldowns, incident deduplication, retry budgets and verification. Distinguish Kubernetes-native recovery from custom actions.
- Never commit secrets, kubeconfigs, tokens, databases, virtual environments or private logs. Keep test credentials ephemeral. Review staged changes before meaningful commits; maintain private GitHub `CloudOps` when authentication is available.
- Current authorization: implement Phases 4, 5 and 6 sequentially in this session. After each passes local/live/regression checks, save evidence, update status, commit and push, then proceed automatically. Stop before Phase 7. Preserve verified infrastructure; controlled scaling/failure operations are authorized only on CloudOps workloads. Never bypass TLS verification. Keep Floci deferred. No academic report, slides or recording.
