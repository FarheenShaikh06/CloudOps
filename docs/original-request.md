# CloudOps – Intelligent Cloud Infrastructure Management Platform

I am a final-year Computer Engineering student at GIKI, developing a semester project for my Cloud Computing course (CE408).

My instructor requires a technically substantial project. A simple Docker deployment or a basic cloud-hosted application is not sufficient.

## Project Objective

Develop a fully functional cloud-native infrastructure management platform named **CloudOps**, integrating adaptive load balancing, intelligent auto-scaling, automated self-healing, real-time monitoring and centralized infrastructure management.

The project should demonstrate practical applications of containerization, Kubernetes orchestration, elasticity, load balancing, high availability, fault tolerance, cloud networking, resource optimization and infrastructure automation.

## Technical Stack and Constraints

Prefer Docker, kind, Kubernetes, Python, FastAPI, React.js, Prometheus, Metrics Server, SQLite and Locust. Use NGINX if appropriate.

The entire infrastructure must run locally on my Windows laptop using free technologies.

- Do not use AWS, Google Cloud, Azure or paid APIs.
- Do not provision any billable resources.
- Inspect my hardware specifications and installed software before implementation.
- Use stable, compatible dependency versions.
- Do not modify unrelated projects or infrastructure.
- Do not fabricate metrics, test results or successful executions.

## Required Project Deliverables

### 1. Multi-Node Kubernetes Infrastructure

Create a dedicated local Kubernetes cluster, preferably with one control plane and two worker nodes. Configure deployments, services, namespaces, resource limits, health probes, scheduling and appropriate RBAC permissions.

### 2. Containerized Application

Develop a lightweight sample application with normal request endpoints, health checks, Prometheus metrics, instance identification, bounded CPU-intensive workloads, configurable response delays and controlled failure simulation.

This application will serve as the workload managed by CloudOps.

### 3. Adaptive Load Balancing

Implement and compare:

- Round Robin.
- Least Connections.
- Custom adaptive workload-aware routing.

The custom strategy should consider backend health, active requests and response latency, with CPU utilization where useful.

Dynamically discover available pods, exclude unhealthy instances and accommodate newly scaled replicas.

Ensure actual per-pod routing rather than relying entirely on Kubernetes ClusterIP service distribution.

### 4. Intelligent Auto-Scaling

Develop a custom Python scaling controller using Kubernetes API and real monitoring metrics.

Consider CPU utilization, request rate, response latency and recent workload trends when making scaling decisions.

Implement minimum and maximum replica limits, cooldown periods, stabilization windows, safe scale-down and configurable thresholds.

Support three independent configurations:

- Fixed replica count.
- Standard Kubernetes CPU-based HPA.
- Custom CloudOps multi-metric scaling.

Ensure HPA and the custom controller never compete for control of the same deployment.

Record every scaling decision and its justification.

### 5. Automated Self-Healing

Extend Kubernetes' native self-healing capabilities with custom failure monitoring, diagnosis, remediation policies and recovery verification.

Handle:

- Container crashes.
- Unresponsive application instances.
- Repeated container failures.
- Resource pressure.
- Unhealthy deployments.

Record failure causes, recovery actions, timestamps, outcomes and recovery duration.

Avoid uncontrolled restart loops. Clearly distinguish native Kubernetes recovery from custom CloudOps actions.

Implement automated deployment rollback after the core recovery system is stable.

### 6. Monitoring and Management Engine

Use Prometheus, Metrics Server and Kubernetes API to collect real infrastructure and application metrics.

Monitor CPU, memory, node health, pod health, replica count, request rate, latency, throughput and failure rate.

Create a modular Python management engine following:

Monitor → Analyze → Decide → Execute → Verify → Record.

This custom engine is the main technical contribution of the project.

### 7. Backend and Database

Develop a FastAPI backend that integrates Kubernetes, Prometheus, the management engine and the frontend.

Use SQLite to persist incidents, scaling decisions, recovery actions and experiment metadata.

Expose APIs for infrastructure status, metrics, configuration, incidents, scaling policies, load-balancing strategies and controlled testing operations.

Apply appropriate validation, access restrictions and error handling.

### 8. Centralized React Dashboard

Develop a clean, professional cloud management dashboard containing:

- Overview: cluster health, active pods, resource utilization, incoming traffic and response latency.
- Infrastructure: nodes, pods, deployments and pod placement.
- Auto-Scaling: replica counts, policies, scaling mode and decision history.
- Load Balancing: routing strategies, backend health and request distribution.
- Incident Management: failures, diagnosis, recovery actions and incident history.
- Testing: controlled traffic generation and failure simulation.
- Performance Evaluation: actual benchmark results and comparison graphs.

All dashboard data must come from actual infrastructure, APIs or recorded experimental results.

Do not create fake metrics, hardcoded incident histories or non-functional management controls.

### 9. Testing and Performance Benchmarking

Use Locust to generate normal traffic, increasing demand, sudden traffic spikes, decreasing demand and failure-under-load scenarios.

Conduct controlled comparisons between:

- Fixed replicas, standard HPA and custom auto-scaling.
- Round Robin, Least Connections and adaptive load balancing.
- Native Kubernetes recovery and CloudOps-assisted recovery.

Keep comparable experimental conditions consistent.

Measure average and p95 latency, throughput, request failure rate, CPU and memory utilization, replica count, resource consumption and recovery time.

Export actual results in CSV or JSON and generate meaningful comparison graphs.

Do not claim performance improvements unless supported by real experimental results.

### 10. GitHub Repository

Create a professional GitHub repository named CloudOps using my authenticated account, initially private.

Include:

- Complete source code.
- Dockerfiles and Kubernetes manifests.
- Monitoring configurations.
- Setup, deployment, testing and cleanup scripts.
- Benchmarking scripts and actual results.
- Architecture diagram.
- README.md.
- Dependency files.
- .gitignore and .env.example.

Make meaningful commits after verified milestones and push the completed project.

Never commit secrets or credentials. If authentication is unavailable, explain the required action and continue local development.

## Implementation Workflow

Develop the project in the following phases:

1. Environment inspection and architecture planning.
2. Kubernetes infrastructure and application deployment.
3. Monitoring and metrics integration.
4. Load-balancing implementation.
5. Custom auto-scaling controller.
6. Self-healing and incident management.
7. Backend integration.
8. React dashboard.
9. Advanced features.
10. Integration testing and performance benchmarking.
11. GitHub repository finalization.

Create the following project files:

- PROJECT_SPEC.md — complete requirements and architecture.
- AGENTS.md — concise development rules and verification requirements.
- PROJECT_STATUS.md — implementation progress, test results, blockers and pending tasks.

Before beginning each phase, review the relevant requirements and current project status.

After each phase:

- Execute relevant tests.
- Verify actual functionality.
- Explain what was implemented.
- Report unresolved issues and limitations.
- Update PROJECT_STATUS.md.
- Commit the verified changes.

Do not mark a feature as complete simply because its code exists.

Prioritize a stable end-to-end implementation before adding advanced features.

## Instructions for Your First Task

Inspect my current environment, finalize the architecture, create the project planning files and initialize the Git repository.

Then implement **Phase 1 and Phase 2: Environment Setup and Core Kubernetes Infrastructure**.

Verify that the cluster is running, worker nodes are ready, application pods are deployed and the application is accessible.

Stop at this verified milestone and provide a concise progress summary before moving to the next development phase.

Do not create the academic report, presentation or video recording yet. Our current focus is entirely on developing and testing the actual project.