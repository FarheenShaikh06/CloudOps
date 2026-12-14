# Advanced recovery and resource analysis

These modules extend the existing singleton recovery engine, sharing its Lease/action lock and SQLite. Native Kubernetes recovery remains enabled. Pausing custom remediation also pauses opted-in rollback; the engine rechecks that setting under the action lock. Defaults: rollback disabled, critical escalation after 180 seconds, two attempts per incident, four per deployment in ten minutes and thirty-second remediation cooldown.

## Verified-template rollback

The engine records at most five stable templates after two observations of a complete current-generation rollout, exact ready/routed capacity and actual successful health probes. Test-window templates are excluded. Private SQLite stores the exact template, deployment UID, digest, revision, time and proven pod UIDs. Public APIs expose sanitized metadata only.

Opt-in rollback requires a failed unknown template, a prior verified template for the same deployment UID, a surviving owned ReplicaSet, at least 45 seconds of actual observation, current Lease and shared lock. A narrowly constructed JSON patch checks resourceVersion, UID and failed-template digest. No arbitrary manifest is accepted. One attempt per failed digest and a default 600-second cooldown prevent loops. Native rollout continues; futile custom pod deletions are suppressed during eligible pending rollback.

Patch submission is not recovery. The action becomes verified_recovered only after the target digest is actually current and ready/available/updated replicas and routing match on two observations. Linked incidents attribute CloudOps rollback followed by Kubernetes rollout. Unknown onsets remain unknown.

The live test used a unique absent local image with imagePullPolicy Never. Old replicas kept serving. ErrImageNeverPull was diagnosed as configuration failure; action 21 restored the exact verified template once. Incidents 37/38 retain the evidence. Sampled identity responses remained HTTP 200 in this functional test; no general performance/availability claim follows.

## Diagnosis and critical policies

Up to twelve observed diagnosis changes are retained. Specific crash/repeated-failure evidence is preserved when later readiness/probe observations are less specific. Kubernetes timestamps refine onset only when known. Policy bounds allow fewer attempts or longer cooldowns, never unbounded remediation.

An incident still unhealthy past the configurable 60–600-second threshold records critical escalation and its event in one SQLite transaction. The optional outbox notifies once per incident identity. Actual bounded CPU work produced pressure incidents 39/40; their warnings escalated after the test's sixty-second threshold and events 312/314 reached SNS/SQS. Stopping work resolved pressure. Final threshold is 180 seconds and rollback disabled.

## Resource efficiency

Fresh Kubernetes CPU/memory use is compared with each pod's actual requests/limits. Missing/stale values remain unavailable. Request utilization and limit headroom do not establish safe resizing or savings. All nodes share one physical laptop/VM. No resize executor or monetary savings model is implemented.

GET /api/v1/advanced exposes policy, verified revisions, last rollback and actual efficiency. PUT /api/v1/advanced/policy validates bounded settings. Cloud Services contains the functional editor and table. Evidence: phase9-advanced-verification.json plus unit/browser/integrated checks. Full host/disaster recovery and comprehensive Phase 10 comparisons remain pending.
