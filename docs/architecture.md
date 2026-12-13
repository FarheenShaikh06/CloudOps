# Consolidated architecture

Phases 2–8 are verified. The central FastAPI API, collectors, bounded testing and recovery run in the same singleton manager, sharing its action lock, Lease and persistent SQLite. Actual API traffic triggered scaling, dynamic discovery, fault detection, recovery and return to two replicas. React static assets run in the existing manager container, with no extra frontend service; Phase 9 Floci follows verified core UI integration/resource/contract gates. Formal benchmarks remain Phase 10. Evidence is recorded in PROJECT_STATUS.md.

```mermaid
flowchart TD
  User[Local browser] --> UI[React dashboard - phase 8 verified]
  UI --> API[FastAPI API and static UI - shared manager]
  Traffic[Bounded HTTP traffic - running verification scripts] --> Proxy[Direct pod router - RR least-active adaptive]
  Locust[Locust comparisons - future phase 10] --> Proxy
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
    DB --> Outbox[Transactional outbox and idempotent worker - optional later]
    subgraph Optional[Optional local Floci - only after core verification]
      S3[S3 exports and backups]
      Logs[CloudWatch Logs]
      SNS[SNS local notifications]
      SQS[SQS asynchronous incidents and DLQ]
      SNS --> SQS
    end
    Outbox -. Validated local Boto3 dummy credentials .-> S3
    Outbox -.-> Logs
    Outbox -.-> SNS
    SQS -.-> Outbox
  end
```

The diagram represents two initial application replicas; scaling adds/removes replicas dynamically. Control-plane scheduling is excluded for sample pods. All three nodes share one host and VM. Only loopback port forwards expose services. Future engine/router service accounts use scoped RBAC; the sample has none. Fixed, HPA and custom modes are mutually exclusive. Native kubelet/Deployment recovery remains active in every mode and is recorded separately from custom actions. Prometheus is the core telemetry source; Floci Logs adds logging and does not replace it.

The monitoring modules run in the router/manager and through host verification tools; no additional exporter is installed. At the two-replica baseline Prometheus has seven targets: two application pods, router, three verified kubelet resource endpoints and itself. Kubernetes API snapshots provide health, restarts and replica state without kube-state-metrics. See monitoring.md, routing.md, scaling.md and recovery.md for trust, limits and source freshness.

Router resources are 48Mi/50m requested and 128Mi/400m limited. The manager requests 64Mi/50m and is limited to 192Mi/500m, with one 1Gi PVC. Scaling is conservatively bounded to 2–4 sample replicas because all three nodes share the same laptop/VM. Recovery adds a module, not another service. Core sample, monitor and node images are preserved.

Floci placement will be a single dedicated in-cluster namespace/Service with persistent storage and resource caps after core stability, subject to actual free memory. A host-side loopback container may be used only for isolated compatibility tests, explicitly documented. No public cloud endpoint or account exists in the architecture.
