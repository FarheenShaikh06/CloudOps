# Consolidated architecture

The architecture is verified through Phase 11. The retained gates and results are tracked in PROJECT_STATUS.md and FINAL_PROJECT_AUDIT.md. The central API, collectors, testing, advanced recovery and optional outbox worker share the existing singleton manager, Lease and SQLite. React and Swagger assets are served locally by that container. The original three-node core remains in place. Floci was added only after verified backend/UI, resource and service-contract gates.

```mermaid
flowchart TD
  User[Local browser] --> UI[React dashboard - seven core pages plus Cloud Services]
  UI --> API[FastAPI API and static UI - shared manager]
  Traffic[Bounded HTTP traffic - running verification scripts] --> Proxy[Direct pod router - RR least-active adaptive]
  Locust[Sequential host Locust trials - real request CSV and telemetry JSONL] --> Proxy
  Locust --> Results[Immutable measured reports and comparison exports]
  Results -->|Authenticated bounded imports and SHA256 artifacts| API
  Results --> Figures[Host matplotlib comparison graphs]
  Figures -->|Actual PNG and SVG artifacts| API
  API --> Benchmarks[Benchmark index and artifact storage on manager PVC]
  Benchmarks --> DB
  Benchmarks --> Outbox
  subgraph Laptop[Windows laptop - Docker Desktop Linux WSL2]
    subgraph Kind[Dedicated kind cloudops cluster - phase 2]
      CP[Control plane - Kubernetes API and kubelet]
      subgraph W1[Worker 1]
        P1[Sample pod A]
      end
      subgraph W2[Worker 2]
        P2[Sample pod B]
      end
      EP[EndpointSlice polling with freshness TTL] --> Proxy
      Proxy -->|Direct pod IP| P1
      Proxy -->|Direct pod IP| P2
      Prom[Prometheus - phase 3 verified] -->|Per-pod scrape| P1
      Prom -->|Scrape| P2
      Prom -->|Verified HTTPS resource metrics| W1
      Prom -->|Verified HTTPS resource metrics| W2
      Prom -->|Verified HTTPS resource metrics| CP
      MS[Metrics Server - phase 3 verified] -->|Verified kubelet HTTPS| W1
      MS -->|Kubelet metrics| W2
      MS -->|Kubelet metrics| CP
      Prom -->|Router arrivals latency errors distribution| Proxy
      API --> Engine[Singleton Python manager - Lease and shared action lock]
      Engine --> Scaling[Multi-metric scaler - fixed or HPA or custom]
      Engine --> Healing[Recovery - detect diagnose observe or act verify record]
      Healing --> Advanced[Verified-revision rollback and bounded critical policies]
      Advanced -->|UID digest resourceVersion checked template restore| CP
      Engine -->|Scoped scale and remediation| CP
      HPA[Native CPU HPA - only when selected] -->|Exclusive scaling ownership| CP
      MS --> HPA
      Scaling --> DB[(Persistent SQLite - decisions events incidents actions)]
      Healing --> DB
      Healing -->|Pressure coordination under same policy| Scaling
      API --> Proxy
      CP --> EP
    end
    Collectors[Python monitoring modules - phase 3 verified] -->|Queries and freshness checks| Prom
    Collectors -->|Verified API and Metrics API reads| CP
    Engine --> Collectors
    DB --> Outbox[Transactional outbox and staged delivery - optional thread]
    CP -->|Scoped bounded actual pod log tails| Outbox
    subgraph Optional[Optional Floci 2.6.0 - dedicated namespace and PVC]
      S3[S3 exports and backups]
      Logs[CloudWatch Logs]
      SNS[SNS local notifications]
      SQS[SQS asynchronous incidents and DLQ]
      SNS --> SQS
      SQS --> Consumer[Idempotent notification consumer - no remediation executor]
      Consumer -->|Processed receipts| DB
    end
    Outbox -. Validated local Boto3 dummy credentials .-> S3
    Outbox -.-> Logs
    Outbox -.-> SNS
    API -->|Actual archives logs queues and acknowledgements| Optional
  end
```

The diagram represents two baseline application replicas; scaling adds/removes replicas dynamically. Sample scheduling excludes the control plane. All nodes share one host/VM. Only loopback forwards expose services. Engine/router service accounts use scoped RBAC; the sample has none. Fixed/HPA/custom modes are exclusive. Native recovery remains active and is attributed separately. Prometheus remains the core telemetry source.

The monitoring modules run in the router/manager and through host verification tools; no additional exporter is installed. At the two-replica baseline Prometheus has seven targets: two application pods, router, three verified kubelet resource endpoints and itself. Kubernetes API snapshots provide health, restarts and replica state without kube-state-metrics. See monitoring.md, routing.md, scaling.md and recovery.md for trust, limits and source freshness.

Router resources are 48Mi/50m requested and 128Mi/400m limited. The manager requests 64Mi/50m and is limited to 192Mi/500m, with one 1Gi PVC. Scaling is conservatively bounded to 2–4 sample replicas because all three nodes share the same laptop/VM. Recovery adds a module, not another service. Core sample, monitor and node images are preserved.

Floci uses one nonroot/read-only container in cloudops-services, no API token or Docker socket, requests 16Mi/20m and limits 128Mi/300m. Its recovered deployment used about 93Mi at the restart checkpoint. Its local-path PVC requests 256Mi, without a disk quota guarantee. Only four services are enabled. Boto3 uses an exact local endpoint, dummy credentials, no credential/profile/proxy/metadata fallback and final request/redirect guards. Default kindnet has no verified egress firewall; no such isolation is claimed. SQLite records core outcomes before optional delivery. Emulator failure cannot disable core recovery. Backups restore validated management settings, not Secrets or disk/PVC contents. See floci-assessment.md for measured contracts and limitations.
