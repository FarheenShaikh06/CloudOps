# CloudOps management dashboard

Seven core React pages and the Phase 9 Cloud Services page use the authenticated API and actual Kubernetes, Prometheus, SQLite and local emulator observations. Production assets are served by the existing manager container at http://127.0.0.1:18083/. No frontend pod, external font, CDN or hosted service is needed. Vite is development tooling only. Pinned React 19.3.1, Vite 8.4.2 and uPlot 1.6.32 were built on Node 22.15.0. uPlot draws real time series; missing/nonfinite samples remain gaps. Replica comparisons use actual sampled readiness, never values before observation or held beyond twenty seconds.

Cloud Services labels Floci as locally emulated AWS-compatible services. It displays actual connectivity, archive pages/categories/content hashes, recent Logs records, SNS acknowledgements, SQS counts/receipts and explicit exhausted deliveries. Confirmed controls pause/resume, archive configuration, restore validated management settings and retry existing failures. Retry is disabled when no exhausted delivery exists. The same page edits bounded critical/recovery/opt-in rollback policies and shows verified revisions and actual resource efficiency. Incident timelines show diagnosis chronology, critical alerts and verified rollback attribution. Benchmark archives and evaluation remain empty until actual Phase 10 results exist. Service/API outages show unavailable states; old observations are not relabeled current.

## Access and development

Open a repository-scoped manager tunnel, then run the local launcher. It obtains a sixty-second single-use ticket without printing administrator credentials. The browser immediately consumes and removes the ticket fragment. The HTTP-only SameSite Strict session and CSRF protection are retained; sessions expire on manager replacement. The ignored work/dashboard-login.url contains a temporary ticket, never an administrator token. Do not share it.

```powershell
kubectl --kubeconfig work/cloudops.kubeconfig --context kind-cloudops port-forward -n cloudops-management service/cloudops-manager 18083:8081 --address 127.0.0.1
# In another project terminal:
.venv/Scripts/python.exe -m scripts.open_dashboard
```

For development, `npm ci` then `npm run dev -- --host 127.0.0.1` in dashboard; use the launcher with --dev. Only explicit loopback API origins are allowed. For production run `npm run build` before scripts.deploy_manager; the runtime build copies dashboard/dist, without shipping node_modules or adding a Node runtime.

## Functionality and safeguards

Overview shows actual arrivals, latency, resource utilization, successful responses, active requests, sampled replicas and events. Infrastructure maps the control plane and both workers to actual pods, with search and component inspection. Scaling configures fixed/HPA/custom ownership with bounded policies and decisions. Routing switches all three strategies and shows measured per-backend attempts, current in-flight work, latency and adaptive inputs. Incident filters, pagination and timelines expose observed onset, diagnosis, actions, native/custom attribution and verified recovery. Testing runs bounded real workloads and explicitly confirmed opt-in crash/unresponsive tests. Arming/disarming necessarily rolls application pods; select a current Ready UID. Evaluation remains empty until actual Phase 10 experiments.

Top-level observations poll every five seconds, histories at three to fifteen seconds, and charts request the last fifteen minutes. Prometheus, routing and metrics-source failures remain explicit. Last-known data is dimmed and timestamped after disconnect/staleness; management controls are disabled while disconnected. Idle latency is unavailable, not zero. Routing counters cover current backends and reset on router restart; historical removed-pod series remain in Prometheus. Component inspection displays an observed snapshot; reopening refreshes it. All three nodes share one physical laptop/VM.

## Verification evidence

Rendered desktop and 390-pixel mobile views were inspected through browser automation. All seven pages were visited. Controls exercised actual fixed 2-to-3-to-2 changes, HPA/custom/fixed switching, all routing strategies, incident filters/timelines, healing pause/resume, every traffic profile and stop/reduce, opt-in/crash/unresponsive/disarm, plus invalid-duration rejection. Actual fault incidents INC-0031/0032 and job results remain in SQLite and evidence. No console errors/warnings were observed in the inspected production session. The mobile document had matching 390-pixel viewport/body widths; tables scroll within their panels. Screenshots and DOM observations are evidence/phase8-dashboard-*.jpg and phase8-browser-verification.json.

`npm run test` verifies missing-value and replica-alignment semantics (two tests); `npm run build` compiles production assets. Python unit tests and scripts.verify_dashboard check runtime APIs/assets, real persisted operations and the restored baseline. scripts.recovery_regression 8 exercises prior routing/scaling/monitoring/TLS gates. These are functional checks, not comparative benchmarks. Full-host failure/high availability and keyboard/screen-reader accessibility certification are not claimed.
