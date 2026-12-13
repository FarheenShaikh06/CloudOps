Phase 3 has been completed. Now proceed with the next three implementation phases of CloudOps in a single development session:

- Phase 4: Adaptive Load Balancing
- Phase 5: Intelligent Auto-Scaling Controller
- Phase 6: Self-Healing and Incident Management

Implement these phases sequentially, not simultaneously. Automatically proceed to the next phase once the current phase has been successfully implemented, tested and verified. You do not need to wait for my approval between successful phases.

Before starting, review PROJECT_SPEC.md, AGENTS.md and PROJECT_STATUS.md to ensure that all original requirements are preserved.

Verify the existing Phase 3 monitoring infrastructure and reuse its components. Do not unnecessarily recreate the Kubernetes cluster, reinstall dependencies or modify previously verified functionality.

## Phase 4 – Adaptive Load Balancing

Develop a functional load-balancing service that distributes incoming requests across healthy Kubernetes application pods.

Implement three routing strategies:

1. Round Robin.
2. Least Connections, using active in-flight requests where appropriate.
3. Custom adaptive workload-aware load balancing.

The custom strategy should consider actual backend metrics, including:

- Pod health and readiness.
- Active requests.
- Recent response latency.
- CPU utilization, where reliable and available.
- Current workload conditions.

Implement a clearly defined and explainable scoring mechanism for backend selection.

Requirements:

- Dynamically discover application pods through Kubernetes endpoints or EndpointSlices.
- Route requests directly to selected application instances.
- Automatically discover newly created replicas.
- Exclude unhealthy, unready or terminating pods from traffic.
- Handle concurrent requests correctly.
- Support configurable routing strategies.
- Collect per-pod request distribution and latency statistics.
- Integrate with existing Prometheus monitoring.
- Implement reasonable timeouts and error handling.

Do not simply forward requests through a Kubernetes ClusterIP service and claim that custom per-pod routing is implemented.

Verify all three routing strategies using actual controlled application traffic. Test dynamic backend discovery and unhealthy pod exclusion.

## Phase 5 – Intelligent Auto-Scaling Controller

Develop a custom Python-based auto-scaling controller that uses real metrics collected during Phase 3 and Phase 4.

The controller should consider:

- CPU utilization.
- Memory utilization where appropriate.
- Incoming requests per second.
- Application response latency.
- Request failure rate.
- Current replica count.
- Recent workload trends.

Implement a meaningful multi-metric scaling algorithm that automatically determines whether to scale up, scale down or maintain the current replica count.

Requirements:

- Integrate with Prometheus and Kubernetes API.
- Automatically update deployment replica counts.
- Implement configurable minimum and maximum replica limits.
- Implement scaling cooldown periods and stabilization windows.
- Use separate scale-up and scale-down conditions.
- Prevent rapid scaling oscillations.
- Handle missing or stale metrics safely.
- Respect available cluster resource capacity.
- Verify that newly requested replicas become ready.
- Record each scaling decision, its justification and outcome.

Support three independent scaling modes:

1. Fixed replica count.
2. Standard Kubernetes CPU-based HPA.
3. Custom CloudOps multi-metric auto-scaling.

Implement safe switching between these modes. Ensure that HPA and the custom controller never simultaneously modify the same deployment's replica count.

Verify actual scale-up and scale-down behavior using controlled workloads.

The load balancer developed in Phase 4 must automatically recognize the changes in available application replicas.

## Phase 6 – Self-Healing and Incident Management

Develop a custom failure monitoring, diagnosis and recovery engine that extends Kubernetes' native self-healing capabilities.

Support the following core scenarios:

1. Container crashes.
2. Unresponsive application instances.
3. Unhealthy or unready pods.
4. Repeated container failures and CrashLoopBackOff.
5. Sustained CPU or memory pressure.

For each incident, implement the following workflow:

Detect → Diagnose → Select Action → Execute or Observe Recovery → Verify → Record.

Requirements:

- Detect failures using actual Kubernetes events, health probes and monitoring metrics.
- Classify incidents based on observable evidence.
- Exclude unhealthy application instances from load balancing.
- Observe Kubernetes-native recovery where appropriate.
- Perform custom remediation only when justified.
- Coordinate resource-pressure incidents with the scaling controller.
- Prevent repeated or conflicting recovery actions.
- Verify successful recovery before marking an incident resolved.
- Record unsuccessful recovery attempts and unresolved incidents.
- Calculate actual failure detection and recovery times.

Develop a persistent SQLite-based incident and event management system.

Store:

- Incident ID and type.
- Severity.
- Affected pod or deployment.
- Detection timestamp.
- Failure evidence and probable cause.
- Remediation action.
- Recovery status.
- Recovery duration.
- Scaling decisions and their explanations.
- Management engine events.

Ensure incident history remains available after management services restart.

Clearly distinguish actions performed by native Kubernetes controllers from actions performed by our custom CloudOps engine.

Keep advanced deployment rollback for the later advanced-features phase unless it can be implemented safely without affecting core functionality.

## Cross-Phase Integration

Ensure the three modules work together as a unified infrastructure management system.

For example:

- Incoming traffic increases.
- Monitoring detects increased workload.
- The scaling controller creates additional replicas.
- The load balancer automatically discovers those replicas.
- An application pod fails.
- The load balancer excludes the unhealthy pod.
- The recovery system detects and records the incident.
- Kubernetes or the custom recovery engine restores the workload.
- The load balancer incorporates the healthy replacement.
- All management decisions and outcomes are recorded.

Use actual infrastructure operations, not simulated values.

## Testing and Verification

After each phase:

1. Execute relevant unit tests and live integration tests.
2. Verify actual functionality using the running Kubernetes cluster.
3. Run regression checks on previously completed phases.
4. Save verification evidence and actual test results.
5. Update PROJECT_STATUS.md.
6. Document important technical decisions and limitations.
7. Commit and push verified changes to GitHub.

Only proceed to the next phase if the current phase passes its essential acceptance checks.

If a blocking error occurs, investigate and resolve its root cause. If it requires my intervention, stop at that checkpoint and clearly explain the issue.

After completing all three phases, perform an integrated test involving traffic generation, automatic scaling, dynamic load balancing and controlled application failure recovery.

## Development Constraints

- Keep the entire system locally hosted and free.
- Do not use real AWS, Azure or Google Cloud resources.
- Keep Floci integration deferred.
- Preserve existing verified functionality.
- Use lightweight configurations suitable for my laptop.
- Restrict infrastructure operations to CloudOps resources.
- Do not fabricate metrics, test results or successful execution.
- Do not silently remove essential requirements.
- Keep the implementation modular and ready for the upcoming FastAPI backend and React dashboard.
- Do not begin Phase 7, academic report writing or video preparation.

Proceed with actual development and testing now. Do not stop after providing a theoretical implementation plan.

At the end, provide a consolidated progress summary covering all three phases, implemented features, executed tests, actual results, GitHub commits, known limitations and remaining tasks.