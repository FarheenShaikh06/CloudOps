# Incident detection and recovery

The Phase 6 recovery module runs inside the existing singleton manager. It adds no container. It reuses verified Kubernetes TLS, Metrics Server, the router and the Phase 5 SQLite PVC. General management APIs/dashboard and advanced rollback remain later phases.

Every three seconds it reads the named Deployment, its actual ReplicaSets and pods, events, fresh resource metrics and router eligibility. Ownership is checked through Deployment UID → controller ReplicaSet UID → controller pod UID, not labels alone. Bounded direct HTTP liveness/readiness requests supplement Kubernetes conditions. Detection does not wait on a scaling action lock. Mutations acquire that same lock and require a current Lease, so CloudOps scaling and recovery writes are serialized.

## Workflow and evidence

- A new observed termination or restart creates a crash incident. Kubelet recovery is observed first. Historical restart counts are persisted, so a stable old crash is not reported every poll.
- Failed liveness and readiness create an unresponsive incident; native liveness recovery receives a 50-second grace period, covering probe failures, termination grace and startup. Fresh passing HTTP probes suppress deletion while the Kubernetes Ready condition catches up.
- Persistent readiness failure with live application health receives a 12-second observation window before replacement is considered.
- Actual CrashLoopBackOff or recent repeated terminations are classified separately; persistent failure can receive one guarded replacement after eight seconds. Replacement is not a fix for a broken Deployment template. Repeated failures are bounded and escalated.
- CPU and memory pressure require at least two distinct fresh Metrics Server timestamps, ten seconds of observed pressure and at least 80% of configured limits. Missing metrics cannot resolve a pressure incident. Recovery requires two distinct samples below 70%, or verified workload replacement. Healthy pressure pods are never deleted merely for utilization.
- Sustained Deployment availability loss or an incomplete rollout is recorded after 45 seconds. Resolution checks observed generation, updated/current/available replicas and the exact set of ready pod names against router eligibility. Healthy older replicas cannot conceal an unready new revision. Conditions and associated pod incidents support diagnosis; no automatic rollback is attempted.

Incidents contain type, severity, affected object/UID, detection time, evidence, probable cause, observed onset where available, action, status and verification. Causes describe observations rather than asserting an unproven root cause. Detection delay is calculated only when Kubernetes supplies an actual onset timestamp. Resource pressure onset is unknown; its detection delay is null. Recovery seconds measure first detection to verified health, including polling delay. This is not an exact fault-injection-to-repair benchmark.

Resolution requires two healthy observations, full desired pod readiness and matching fresh router eligibility. A submitted API action is not a successful recovery. Native kubelet restarts, workload expiry, Deployment replacement following a CloudOps delete request, and pressure/scaling coordination have distinct attribution. Failed API calls remain failed even when a bounded test fault later expires naturally.

## Bounded actions and persistence

Pod deletion rechecks actual ownership, UID and unhealthy state immediately before the API call and supplies a UID precondition. Scope is cloudops pods; other namespaces and node/deployment deletion are denied. Kubernetes RBAC cannot restrict dynamic pod names by label, so the namespace role is combined with these code checks. The sample workload has no service-account token. Failed deletion is audited without retrying an arbitrary target.

The budget is two deletion attempts per incident, at most four per Deployment in ten minutes, a 30-second Deployment cooldown and 60-second failed-action backoff. Active incidents deduplicate by pod UID, with separate resource-pressure correlations. Incidents not recovered after 180 seconds remain unresolved with an escalation reason. This preserves evidence instead of claiming success or continuously restarting the workload.

Pressure incidents coordinate through the existing scaling policy. Custom mode can request one capacity-checked increase under the scaling cooldown; HPA mode observes native ownership; fixed mode records pressure without overriding the selected replica count. A capacity/cooldown suppression is recorded as observation, not as an executed scale. Normal scaling continues to analyze fresh telemetry independently. Clearing pressure is always verified from actual subsequent metrics.

SQLite schema version 2 retains settings, scaling decisions and engine events, and adds incidents/actions. Pod observation/restart baselines and policy survive manager replacement. One serialized writer uses DELETE journaling and FULL synchronization. Routine events/decisions retain 10,000 records each; the latest 2,000 incidents plus all unresolved incidents and their actions are retained. Pod baselines older than a day are pruned. Local PVC data is not a backup or highly available database; cluster deletion removes it.

Authenticated internal endpoints: GET /admin/state returns incident/action/scaling/event histories and collector errors; PUT /admin/healing accepts a strict enabled boolean. Disabling custom remediation preserves detection and native recovery observation. Both use X-CloudOps-Token. These are narrow engine controls, not the Phase 7 backend.

## Live verification

```powershell
.venv/Scripts/python.exe scripts/deploy_manager.py
.venv/Scripts/python.exe scripts/verify_recovery.py
.venv/Scripts/python.exe scripts/verify_bad_rollout.py
.venv/Scripts/python.exe scripts/recovery_regression.py
.venv/Scripts/python.exe scripts/verify_integrated.py
.venv/Scripts/python.exe scripts/monitoring_regression.py 6
```

The live verifier temporarily enables the sample's existing bounded fault endpoint with an ephemeral Secret. It uses real PID 1 exit, a real workload timeout/liveness failure, readiness failure, repeated crashes, direct bounded CPU work and a 64Mi allocation held by a bounded child process. It also temporarily removes the project's recovery delete permission to verify a real denied action. Finally it restores the original environment, deletes the test Secret, restores RBAC and returns fixed two replicas. Node infrastructure, sample image, TLS settings and monitoring components are preserved. Fault controls remain disabled outside the test overlay.

`verify_bad_rollout.py` temporarily changes only the sample readiness-probe path under its existing zero-unavailable rollout policy. The old two replicas continue serving; the new revision cannot become ready. The engine must record an unresolved Deployment incident, avoid deleting a process whose direct health endpoints pass, and resolve only after the verifier explicitly restores the exact original probe and the rollout stabilizes. This is operator restoration, not a claimed automatic rollback.

The first live run revealed that a 25-second hang grace could expire while kubelet termination/startup was completing. It performed an unnecessary, correctly audited replacement. The failed record is retained in evidence/phase6-initial-failure.json. The grace is now 50 seconds and a fresh passing HTTP liveness/readiness pair suppresses deletion even before the Kubernetes Ready condition catches up. A regression test covers that race.

Two verifier races were also corrected: port-forward readiness during container restarts, and waiting for a pod already replaced by the engine. Failed records remain phase6-harness-failure*.json. The final phase6-verification.json explicitly records its verification segments: six scenarios passed in the initial segment, then the corrected repeated-failure and persistence gates were resumed against actual infrastructure. Earlier evidence is retained, not regenerated or relabeled as an uninterrupted successful run. A fresh invocation without --resume runs every scenario; --resume requires all earlier scenario gates to have passed.

Final gates: 58 local tests, 25 recovery checks, 5 rollout checks, 18 routing and 13 scaling regression checks, 40 monitoring and 7 TLS/RBAC checks passed. The initial rollout verifier also attempted access before process startup; it now waits for the actual startup-probe started flag. That failed attempt remains separately recorded.

The integrated run passed six checks, including a post-run read of actual decision rows after asynchronous readiness verification finished. The initial timeline retains its then-proposed downscale snapshot; postRunAudit confirms every issued 2→3→4→3→2 mutation as verified_ready. Traffic returned 2,053 HTTP 200 and 54 HTTP 503 responses during the controlled fault; 54 failed requests are retained, not hidden. The pod was excluded and replaced; five involved pod names, including its replacement, have positive real success counters in Prometheus. Detection from the recorded Kubernetes transition took 3.67 seconds and recovery from detection took 27.64 seconds in this run. Polling can permit transient failures before exclusion. These observations are not comparative healing or routing performance claims.

After fault controls were restored to disabled, another 40 monitoring checks and 16 read-only final-baseline checks passed. Final verification confirms exact worker placement, fixed two replicas, no HPA, enabled healing, 24 resolved incident records, retained failed action records, seven healthy targets and working sample/router/Prometheus loopback access. See evidence/phase6-integrated-verification.json, phase6-final-monitoring-regression.json and phase6-final-state.json.

The diagnosis follows the documented distinction between [pod restart/backoff](https://kubernetes.io/docs/concepts/workloads/pods/pod-lifecycle/) and [liveness/readiness probes](https://kubernetes.io/docs/concepts/workloads/pods/probes/). Stable rollout checks use the [Deployment status fields](https://kubernetes.io/docs/reference/kubernetes-api/apps/deployment-v1/). Kubernetes remains the first recovery owner for process/liveness failures.

Limitations: polling can miss a very brief failure; probes under host contention may be delayed; probable causes do not replace log analysis. One physical host/VM is not cloud failure isolation. Controller serialization/Lease checks coordinate project actors, not arbitrary external cluster administrators. Advanced rollback, fleet recovery and production HA are deferred. Formal comparative recovery benchmarks remain Phase 10. Floci remains disabled.
