# Phase 4 direct pod routing

The router is a single lightweight Python/FastAPI process in `cloudops-management`. This is an internal routing/control component, not the Phase 7 management backend. It uses the existing tested Python versions and monitoring collectors. The application and Kubernetes cluster are reused.

Every two seconds it reads EndpointSlices and pods using verified Kubernetes API TLS and a namespace-scoped read-only service account. Only the sample Service's ready, serving, nonterminating endpoints are accepted, with matching pod UID, actual pod IP, Running/Ready status and application label. Requests go directly to that IP on port 8000. Discovery older than six seconds fails closed. Independent one-second readiness checks and a five-second circuit exclusion cover transport failures. Removed in-flight backends remain as non-routable tombstones until their requests finish.

## Strategies

- Round robin rotates among eligible backends, with selection and in-flight reservation under one asyncio lock.
- Least connections means least active in-flight HTTP requests for this connection-pooled workload; it does not claim to count backend TCP sockets. Ties rotate.
- Adaptive minimizes `(1 + effective_active) * (1 + latency / 0.1) * (1 + 0.5 * min(cpu_fraction, 2)) * (1 + 0.1 * min(rps / 10, 2))`. Effective active is the maximum of authoritative local in-flight and fresh observed application active requests. Latency is response EWMA (alpha .2), expiring from selection after 30 seconds. CPU uses actual Metrics API usage divided by the pod CPU limit, only when fresh; RPS uses actual Prometheus counters. Missing optional metrics are explicitly omitted. A cold/stale latency uses a documented 50ms selection prior, never reported as a measured latency. State exposes each component and whether a prior was used. This heuristic has not been proven optimal or faster by a benchmark.

The sample allows four concurrent work requests per instance. Selection respects this capacity; excess requests wait in a bounded queue for at most eight seconds, then receive 429. HTTP connect/read/pool timeouts are bounded, response bodies are capped at 64KiB, query strings at 2KiB, and only the sample's GET `/`, `/identity`, `/work` paths are forwarded. Failure simulation and arbitrary URLs cannot be proxied. No automatic request retries conceal failed attempts. Uvicorn caps concurrent requests at 64.

All strategies expose backend identity in response headers and actual per-pod/strategy/status counters, latency histograms, in-flight/eligibility/EWMA metrics. A separate arrival/client-completion/latency metric includes queueing and rejected requests. Prometheus discovers the router independently under job `cloudops-router`; existing application/resource targets remain separate. Prometheus config is updated and SIGHUP-reloaded, not reinstalled.

## Controls and operation

`GET /admin/state`, `PUT /admin/strategy`, and `POST /admin/quiesce` require the randomly generated `X-CloudOps-Token` from the project Secret. No token is committed or printed. Quiesce expires automatically within ten seconds; incoming requests are boundedly queued, supporting later safe scaling coordination. Configuration is process-local in this phase. Durable controller configuration is Phase 5 work.

```powershell
.venv/Scripts/python.exe scripts/deploy_router.py
.venv/Scripts/python.exe scripts/verify_router.py
.venv/Scripts/python.exe scripts/monitoring_regression.py 4
kubectl --kubeconfig work/cloudops.kubeconfig --context kind-cloudops -n cloudops-management port-forward service/cloudops-router 18081:8080 --address 127.0.0.1
```

The standalone routing verifier requires a fixed deployment with no active autoscaler. Once the manager is installed, use recovery_regression.py: it passes the manager URL so all temporary 2→3→2 changes use the authenticated fixed policy rather than competing writes. It exercises real requests under each strategy, busy-backend avoidance, measured adaptive scores, a genuinely unready canary, cleanup and Prometheus ingestion. Original milestone evidence is preserved in separate regression files.

Limits: one router replica owns the local in-flight counts; do not horizontally replicate it without shared coordination. Discovery is bounded polling, not an instantaneous watch. The scoring heuristic mixes recent real workload observations and is not a performance improvement claim. Direct traffic bypassing the proxy can only be accounted for at monitoring scrape resolution. IPv4 kind pod networking is the current supported environment. Adaptive queueing was added after an actual repeat test exposed backend 429 overload; [`phase4-initial-failure.json`](../evidence/phase4-initial-failure.json) preserves that failure. Round robin rotates across currently healthy backends with free work slots; capacity exclusions under concurrent load can change the eligible set and its distribution. The verifier checks exact rotation sequentially and concurrent success/capacity separately. A later regression's 25/23 concurrent distribution was valid successful routing but exposed the original assertion's incorrect equal-capacity assumption; that failed test is retained. Core algorithm tuning remains future evaluation work.
