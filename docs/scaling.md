# Phase 5 scaling controller

`cloudops-manager` is one lightweight internal controller pod with a 1Gi local PVC, nonroot/read-only container, 64Mi/50m requests and 192Mi/500m limits. It reuses Phase 3's verified-TLS clients, Prometheus, Metrics Server and Phase 4's router. These internal policy/state endpoints are not the Phase 7 user-facing backend.

## Ownership and persistence

The engine renews a named Kubernetes Lease every three seconds, independently of long replica-readiness waits. A process-unique holder ID, 15-second lease, conservative local validity deadline and optimistic resourceVersion updates prevent multiple CloudOps writers. Losing the lease suppresses mutations. Deployment /scale is the only replica write target; the adapter rejects unrelated paths/targets and counts outside 2–4. RBAC scopes scale access to the named sample deployment. No secret-reading or cluster-admin binding is added.

Policy and decisions are stored in `/data/cloudops.db` on the PVC. A single serialized SQLite writer uses DELETE journaling and FULL synchronization with bounded lock waits. Decisions retain actual inputs, owner, current/proposed counts, reason, outcome and verification timestamp; events retain mode changes/errors/engine starts. Data is not fabricated as a historical demo. No database or credential is committed. The engine's configuration/history survives process/pod replacement, but deleting the kind cluster can destroy local storage. Export/backup/retention management is later work; history consumes disk over time.

## Independent modes

- Fixed: the operator selects a bounded count and the engine reconciles drift. It does not run the custom demand algorithm.
- HPA: a real autoscaling/v2 CPU utilization HPA targets the sample deployment through Metrics Server. The CloudOps engine observes and records changes attributed to Kubernetes; it does not write replica counts. Native HPA max is four, with bounded one-pod changes and configurable downscale stabilization.
- Custom: HPA is absent. The engine uses fresh real CPU/memory, router incoming rate, response latency, 429/5xx failure fraction, active requests, current replicas and recent demand change.

Mode transitions are serialized with the action lock. They pause custom reconciliation, delete only the named project-owned HPA, allow native in-flight reconciliation to settle for 15 seconds, verify its absence, then activate the new mode. HPA is created only after custom writes have stopped. Every custom/fixed write checks for a competing HPA again immediately before the version-guarded patch. Unowned HPAs are not replaced. Interrupted transitions recover conservatively after restart. Mode/state/decision APIs require the project admin token and validate configuration; the token is never returned.

## Custom policy

Default min/max are 2/4 for the laptop. Targets: 70% of CPU request, 75% of memory limit, 4 arrivals/s per pod, 300ms mean client latency and 5% infrastructure failures. Client validation 4xx errors do not trigger scaling; 429 backpressure and 5xx do. Router arrivals include queued/rejected requests, rather than only successful completions.

At each five-second cycle, normalize CPU, max memory fraction, per-pod arrival rate, mean latency (when traffic exists) and failure fraction to their targets. Pressure is the largest ratio, boosted by at most 15% for recent rising demand. Trend samples expire after 20 seconds and are reset across mode changes. Scale up by one when pressure reaches 1.15, cooldown expires, and capacity allows it. This explainable heuristic is not a trained model or a proven optimum.

Scale down only one pod after continuous stabilization: CPU below 85% of its target, memory below 65% of limit, per-pod RPS below 30% of its target, infrastructure failures below 1%, no active work, and low latency (or legitimately undefined idle latency with observed zero arrivals). Separate up/down cooldowns default to 15/30 seconds; stabilization defaults to 60 seconds. CI/live functional verification uses explicit 10/15/20-second settings, not secretly bypassed delays. Any missing/stale essential input or unready rollout clears the low-demand window and suppresses actions.

Capacity checks combine actual node working sets/CPU against 80% of a single shared VM capacity, worst-case incremental pod memory/CPU limits, and Ready-worker scheduler allocatable space after existing container/init/overhead requests. Node pressure prevents expansion. Capacities are not summed as independent physical machines. The two-to-four bound is also a conservative host constraint. HPA retains native scheduler/CPU behavior under that same hard maximum; it is not relabeled as custom scaling.

Before a custom/fixed decrease, the router temporarily queues new arrivals, drains active requests, and the engine issues its guarded scale patch. The quiesce is automatically bounded/expiring; discovery removes terminating endpoints before routing resumes. All requested replica changes wait for actual ready/available counts, and failures remain recorded instead of marked successful. This is a bounded local drain mechanism, not a general distributed zero-loss guarantee for traffic bypassing the router.

## Run and verify

```powershell
.venv/Scripts/python.exe scripts/deploy_manager.py
.venv/Scripts/python.exe scripts/verify_scaling.py
.venv/Scripts/python.exe scripts/monitoring_regression.py 5
kubectl --kubeconfig work/cloudops.kubeconfig --context kind-cloudops -n cloudops-management port-forward service/cloudops-manager 18082:8081 --address 127.0.0.1
```

Internal controls: `PUT /admin/scaling` with a validated ScalingPolicy; `GET /admin/state?limit=500` for current inputs and real decisions/events. Both require X-CloudOps-Token. The live verifier tests fixed under load, real custom 2→4→2, native HPA 2→4→2, router discovery, exclusive ownership and SQLite persistence after replacing the manager pod. Traffic has explicit concurrency/duration/timeouts and is stopped/returned to fixed two on failure where the controller remains reachable.

The first live attempt proved scale-up but timed out on scale-down. Evidence showed the original down-CPU threshold was below measured idle overhead, and one-second monitoring probes falsely restarted a healthy Metrics Server under load. CPU hysteresis was adjusted while preserving the other quiet/drain/stabilization conditions. Monitoring readiness/liveness timeouts are now 3/5 seconds with five liveness failures before restart; TLS and actual HTTP health checks remain enabled. Existing monitoring images, PVCs, node configuration and trust were preserved, and regressions must pass after this tuning. The failed run is retained as phase5-initial-failure.json.

Known limits: one engine/database, bounded polling, local storage, a deliberately conservative four-replica cap, histogram/window estimates, and no production HA/fencing against arbitrary external administrators. Lease/mode/API checks prevent cooperating CloudOps/HPA competition; manual external writes are detected/guarded but not made impossible. Incident remediation is Phase 6; rollback, general backend and dashboard remain later phases. Floci stays deferred.
