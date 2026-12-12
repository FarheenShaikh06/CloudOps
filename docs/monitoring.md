# Phase 3 monitoring

## What runs

Exactly two new long-running pods in `cloudops-monitoring`: Prometheus 3.17.0 and Metrics Server 0.9.1. They run on workers with nonroot users, read-only root filesystems, dropped capabilities, resource requests/limits and probes. The existing three nodes, kubelets, sample image/deployment and two sample pods are preserved. No Grafana, monitoring operator, node-exporter, kube-state-metrics, Alertmanager or Floci is installed.

| Source | Data collected | Collection |
| --- | --- | --- |
| Application /metrics | Completed requests by status, duration histogram, active requests | Direct scrape of each discovered sample pod every 5 seconds |
| Kubelet /metrics/resource | Node/pod CPU counters and memory working sets | Verified HTTPS to each of the three kubelets every 15 seconds |
| Metrics Server | Node and per-container pod CPU/memory usage, timestamp and window | Verified kubelet HTTPS every 15 seconds; metrics.k8s.io aggregated API |
| Kubernetes API | Node conditions/readiness/capacity; pod health/readiness/restarts/placement; desired/current/ready/available replicas | Reusable Python read-only snapshot module |

Prometheus uses Kubernetes pod discovery scoped to namespace `cloudops` and label `app=cloudops-sample`; there is one scrape target per pod, not a single ClusterIP scrape. Samples retain namespace, pod name, pod UID and node labels. The target's instance label identifies its scrape endpoint; the application's colliding instance label is preserved by Prometheus as exported_instance. Queries group by pod, so status/routes do not mix pods. Node discovery supplies the three resource targets. The sixth target is Prometheus itself.

Health and deployment state come directly from the API rather than an extra state exporter. They are current snapshots, not historical Prometheus health/replica time series yet. This keeps the laptop footprint small and gives the future engine both real resource telemetry and authoritative desired/observed state.

## Security and trust

The kind kubelets already had hostname SANs and a certificate chain containing their per-node CA. Deployment reads those public chains from the three owned Docker node containers, verifies chain and hostname with OpenSSL, records node UID/CA fingerprints, and mounts the resulting CA bundle only in the monitoring pods. Explicit host aliases map those exact node names to InternalIPs obtained from the authenticated Kubernetes API. Kubelet files, certificates and services are not changed or restarted. Unknown node names or unexpected certificate-chain layouts fail closed.

Metrics Server uses `--kubelet-certificate-authority` and prefers Hostname addresses. Prometheus uses the same CA bundle with normal HTTPS hostname verification. Their Kubernetes API discovery/authentication uses mounted service accounts and the cluster CA. No insecure kubelet TLS flag is used.

Metrics Server's own HTTPS certificate is signed by a project-local CA, with both Service DNS names as SANs. The APIService has its explicit caBundle and does not set insecureSkipTLSVerify. Actual live TLS tests accept the trusted CA/correct hostname and reject a wrong hostname and an untrusted CA. Standard Kubernetes HTTPS probes check endpoint readiness; the API aggregation client and collectors perform certificate validation.

The reusable collector account `cloudops-monitor-reader` can read nodes and node resource metrics cluster-wide and pods/deployments/pod metrics only in `cloudops`. It cannot read secrets, access deployment /scale, or mutate scaling. A real short-lived token was used to verify its collection and denials; the token was held only in memory. Prometheus and Metrics Server have separate scoped identities; none has a cluster-admin binding.

Private CA/key and generated serving material stay in ignored `work/monitoring-pki/`. Do not copy these keys into Git or public logs. The serving certificate lasts 90 days, its CA 365 days. Deployment refuses a certificate with less than one day remaining. Renew the local serving leaf under the retained CA and redeploy before expiry. If kind nodes/certificates change, refresh trust through this deployment workflow and restart only the monitoring deployments to reload CA/config files; never bypass verification. This trust enrollment is specific to this local kind cluster, not a production PKI system.

## Resource budget and storage

| Component | Requests CPU / RAM | Limits CPU / RAM |
| --- | --- | --- |
| Prometheus | 100m / 96Mi | 500m / 256Mi |
| Metrics Server | 50m / 48Mi | 300m / 128Mi |

Prometheus has a 1Gi PVC, 2-hour retention and a 256MB retained-block size setting; the latter is not a hard bound on WAL/head/PVC space. GOMEMLIMIT is 192MiB, with four concurrent queries, 10-second query timeout and 100,000-sample query limit. Application scrapes are limited to 2,000 samples per target and kubelet resource scrapes to 3,000. No external remote storage is configured. The PVC survives Prometheus pod replacement, but deleting the local kind cluster can destroy its storage; this is not a backup.

Metrics Server has GOMEMLIMIT 96MiB. Its data is recent resource usage for Kubernetes consumers, not a historical monitoring database. Node capacities are the shared kind/Docker VM view, not independent laptop hardware allocations. Pod CPU percentage uses explicit CPU requests; memory percentage uses complete per-container limits. Missing denominators remain null. Recheck host memory and disk before later components; Floci stays deferred.

## Deploy, inspect and use

From the repository with the existing cluster running:

```powershell
./scripts/Deploy-Monitoring.ps1
kubectl --kubeconfig work/cloudops.kubeconfig --context kind-cloudops top nodes
kubectl --kubeconfig work/cloudops.kubeconfig --context kind-cloudops top pods -n cloudops
kubectl --kubeconfig work/cloudops.kubeconfig --context kind-cloudops -n cloudops-monitoring port-forward service/prometheus 18090:9090 --address 127.0.0.1
```

The last command is a foreground tunnel. A background tunnel was left running at <http://127.0.0.1:18090>; stop an existing tunnel before starting another on that port. Its local PID/logs are in ignored `work/prometheus-access.*`. Prometheus targets are at <http://127.0.0.1:18090/targets>. Application access remains <http://127.0.0.1:18080/identity>.

The deployment script checks repository ownership, captures baseline node/pod identities, prefetches the two approved digest-pinned Linux amd64 images, restores their canonical containerd names, applies monitoring resources/PKI, and verifies rollouts. Kubernetes 1.34 is supported by Metrics Server 0.9.x. Initial attempts exposed a Docker containerd/kind multiarchitecture export mismatch: imports omitted unpulled architectures and digest-only names. This was resolved by pinning the published linux/amd64 manifest digests and restoring only aliases for those exact digests, including CRI's normalized import names. No core image or container runtime was replaced.

`Deploy-Monitoring.ps1` then runs bounded real traffic and TLS/RBAC acceptance tests. Verification uses ports 18091, 18100/18101 and temporarily 18250, leaving the normal application/Prometheus tunnels alone. No sample pod is deleted, scaled or reconfigured. The verification-only before/after identity comparison demonstrates preservation. `evidence/phase3-verification.json` contains real traffic results, resource values and all checks. These are functional observations, not controlled benchmark results.

## Reusable Python interface

Install the normal development environment or `pip install -r requirements-monitoring.txt`. Existing tested dependency pins constrain httpx/PyYAML and their dependencies. No Kubernetes Python SDK or new exporter is required.

```powershell
.venv/Scripts/python.exe scripts/monitoring_snapshot.py
# Once a future engine runs inside Kubernetes with the reader service account:
python -m scripts.monitoring_snapshot --in-cluster
```

The CLI prints actual JSON, including per-pod request shares derived from observed counters. It does not use cached/fallback demo values. Modules live in `cloudops/monitoring/`:

```python
from cloudops.monitoring import KubernetesAPI, InfrastructureMonitor, PrometheusClient

api = KubernetesAPI.from_kubeconfig("work/cloudops.kubeconfig")
prom = PrometheusClient("http://127.0.0.1:18090")
try:
    infrastructure = InfrastructureMonitor(api).snapshot()
    application = prom.application(expected_pods=[p["name"] for p in infrastructure["pods"]])
    resources = prom.resources()
finally:
    api.close()
    prom.close()
```

Inside the future engine, use `KubernetesAPI.in_cluster()` with service-account CA/token and the in-cluster Prometheus URL. Projected tokens are reread for rotation. Local mTLS client material is loaded into an SSLContext from temporary files that are immediately removed. TLS verification, timeouts and disabled environment proxies remain enabled; no credential plugins/cloud account fallback is invoked.

## Metric definitions and missing data

- CPU is cores (nanocores/millicores normalized), memory is working-set bytes. Node percentages use reported capacity; pod CPU percentage uses requests and memory percentage uses complete limits. Usage carries its source timestamp/window and is unavailable beyond 45 seconds or if malformed/future-dated.
- Completed requests are grouped by namespace/pod/node; requests_per_second is completion throughput over one minute. Incoming request observations are separately derived as completed + active requests, using conservation of requests over the middleware's identical scope. incoming_requests_per_second applies a 1-minute rate to that monotonic per-pod sum sampled every 5 seconds, with counter-reset handling. These are windowed estimates, not wire-level arrival timestamps. No application rollout was needed to add this derivation. Active requests are sampled in-flight requests, not TCP connection counts.
- Successes are HTTP 2xx/3xx and failures 4xx/5xx. Verification deliberately generates rejected 422/403 requests while keeping failure simulation disabled; it does not claim to have injected a server crash or observed 5xx failures in this phase.
- Mean latency is rate(duration_sum) / rate(duration_count). p95 uses histogram_quantile over each pod's duration buckets; it is a bucket-based estimate, not an exact percentile or an average of pod percentiles. With no recent requests, undefined latency stays unavailable instead of becoming zero.
- Application queries require a recently scraped, healthy target; scrape health is distinct from application readiness, which the Kubernetes client supplies. Kubelet queries additionally check the original resource sample timestamp, so a fresh HTTP scrape cannot conceal stale resource data. Rate counters need at least two scrapes. A partial known-pod result is marked unavailable and identifies missing pods; later controllers must pass the current managed workload's expected pod list and check availability before acting.
- Transport/API errors, no series, stale/future timestamps and NaN/Infinity are explicitly reported with reasons. Fresh observed zeros remain valid. Infrastructure snapshots have a complete flag and per-source errors. No last-known value is silently reused and no missing value is fabricated as zero.

The live integration test verifies missing-series and historical-stale rejection; unit fixtures cover absent/empty resources, units, non-finite data, timeouts, partial pods and TLS bypass refusal. Controllers must suppress decisions using incomplete telemetry. Request distribution currently describes direct validation traffic/observed counters, not the unimplemented adaptive router.

## Sources and limitations

Sources: [Metrics Server compatibility/security requirements](https://github.com/kubernetes-sigs/metrics-server), [v0.9.1 release](https://github.com/kubernetes-sigs/metrics-server/releases/tag/v0.9.1), [Prometheus 3.17.0 release](https://github.com/prometheus/prometheus/releases/tag/v3.17.0), [Prometheus configuration](https://prometheus.io/docs/prometheus/latest/configuration/configuration/), [Kubernetes kubelet TLS](https://kubernetes.io/docs/reference/access-authn-authz/kubelet-tls-bootstrapping/).

Local HTTP Services/tunnels are intended for this laptop/private cluster, not public exposure. The complete platform and long-duration/load benchmarks remain future work. Custom routing, scaling, recovery, backend/dashboard and Floci are not implemented by this phase. Do not begin Phase 4 or academic reporting from this milestone automatically.
