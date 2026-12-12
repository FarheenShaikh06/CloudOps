# Consolidated architecture

This is the target architecture. Phases 2–3 are running and verified: one control plane, two Ready workers, one ready sample replica per worker, Prometheus, Metrics Server and reusable Python monitoring modules. Actual checks are in ../evidence/phase2-verification.json and ../evidence/phase3-verification.json. Components labeled phases 4–11 and the optional Floci layer remain planned; the diagram does not imply they are deployed.

```mermaid
flowchart TD
  User[Local browser] --> UI[React dashboard - phase 8]
  UI --> API[FastAPI management API - phase 7]
  Locust[Local bounded Locust - phase 10] --> Proxy[Custom pod router - phase 4]
  subgraph Laptop[Windows laptop - Docker Desktop Linux WSL2]
    subgraph Kind[Dedicated kind cloudops cluster - phase 2]
      CP[Control plane - Kubernetes API and kubelet]
      subgraph W1[Worker 1]
        P1[Sample pod A]
      end
      subgraph W2[Worker 2]
        P2[Sample pod B]
      end
      EP[EndpointSlice watch - phase 4] --> Proxy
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
      API --> Engine[Monitor Analyze Decide Execute Verify Record - phases 5 to 7]
      Engine -->|Scoped scale and remediation| CP
      HPA[CPU HPA mode - phase 5] -->|Exclusive scaling ownership| CP
      MS --> HPA
      Engine --> DB[(SQLite incidents decisions actions experiments)]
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

The Python modules currently execute through a host CLI and support future in-cluster use with a read-only service account; they are not another deployed exporter. Prometheus has six healthy targets: two application pods, three verified kubelet resource endpoints and itself. Kubernetes API snapshots provide health, restarts and replica state without kube-state-metrics. See monitoring.md for trust enrollment, resource caps, definitions and limitations.

Floci placement will be a single dedicated in-cluster namespace/Service with persistent storage and resource caps after core stability, subject to actual free memory. A host-side loopback container may be used only for isolated compatibility tests, explicitly documented. No public cloud endpoint or account exists in the architecture.
