# Launching and stopping the local platform

Run commands from the CloudOps repository. The local kubeconfig, kind-cloudops context and work/cluster-owner.json identify the dedicated cluster. Preserve existing nodes, volumes and unrelated containers; do not recreate a functioning cluster. See README for first installation.

## Resume the existing core

Start Docker Desktop with its Linux engine. Verify Docker is responding, then resume the three owned nodes if stopped:

```powershell
.venv/Scripts/python.exe -c "from scripts import manage; manage.require_owner()"
docker info
docker start cloudops-control-plane cloudops-worker cloudops-worker2
kubectl --kubeconfig work/cloudops.kubeconfig --context kind-cloudops wait nodes --all --for=condition=Ready --timeout=180s
.venv/Scripts/python.exe -m scripts.reconcile_node_hosts
.venv/Scripts/python.exe -m scripts.serve_local
```

The access process binds only 127.0.0.1, reconnects after selected pods are replaced, and leaves occupied ports untouched. In another terminal:

```powershell
.venv/Scripts/python.exe -m scripts.open_dashboard
```

Access: dashboard http://127.0.0.1:18083/; sample http://127.0.0.1:18080/identity; custom router http://127.0.0.1:18081/identity; Prometheus http://127.0.0.1:18090/targets. The launcher avoids displaying administrator credentials. Manage independently opened tunnels in their own terminals; do not kill arbitrary listeners.

## Optional services and reproducible development

The existing cluster already contains the resource-capped Floci deployment and persistent volume. Resuming the three nodes resumes it too; no host AWS endpoint or credential is needed. Cloud Services → Pause integration stops optional delivery while SQLite retains the outbox and core recovery continues. To also free the emulator's RAM after pausing:

```powershell
kubectl --kubeconfig work/cloudops.kubeconfig --context kind-cloudops -n cloudops-services scale deployment/floci --replicas=0
# Resume, wait for readiness, then Enable integration in the dashboard:
kubectl --kubeconfig work/cloudops.kubeconfig --context kind-cloudops -n cloudops-services scale deployment/floci --replicas=1
kubectl --kubeconfig work/cloudops.kubeconfig --context kind-cloudops -n cloudops-services rollout status deployment/floci --timeout=120s
```

For first installation on a verified core, or a deliberate rebuild after source changes:

```powershell
.venv/Scripts/python.exe -m pip install -r requirements-dev.lock.txt
Push-Location dashboard
npm.cmd ci
npm.cmd run build
Pop-Location
.venv/Scripts/python.exe -m scripts.deploy_floci
.venv/Scripts/python.exe -m scripts.deploy_manager
.venv/Scripts/python.exe -m scripts.serve_local
# Separate terminal after access is ready:
.venv/Scripts/python.exe -m scripts.open_dashboard
```

Do not rebuild a functioning deployment merely to resume it. deploy_floci checks actual host/VM memory, loads only the pinned source-derived image, preserves core resources and reuses the PVC. The manager includes static React/Swagger assets and the guarded SDK; no new frontend/database/consumer container is required. The optional endpoint is exact in-cluster Floci DNS, credentials are literal dummy values and shared-profile/metadata/proxy/redirect fallback is disabled. For service-contract tests only, scripts own a temporary 127.0.0.1:18666 tunnel; do not use arbitrary AWS CLI/default Boto3 clients.

Verification commands (bounded live tests deliberately mutate only CloudOps resources):

```powershell
.venv/Scripts/python.exe -X utf8 -m pytest -q
.venv/Scripts/python.exe -X utf8 -m scripts.verify_floci_contracts
.venv/Scripts/python.exe -X utf8 -m scripts.verify_cloud_integration
.venv/Scripts/python.exe -X utf8 -m scripts.verify_advanced
.venv/Scripts/python.exe -X utf8 -m scripts.recovery_regression 9
.venv/Scripts/python.exe -X utf8 -m scripts.verify_phase9_final
```

The combined verify_phase9_integrated harness additionally requires two actual rendered-browser observations; its work/phase9-dashboard-*.ok checkpoints must be written only after viewing current scale-up/recovery, never synthesized. Standalone test ports 18082/18084/18085/18091/18666 must be free. Test contracts replace the Floci pod to prove persistence; they do not delete the volume. Do not run independent mutating test suites concurrently.

Watch disk space: local-path PVC requests are not hard quotas and S3 archive growth is not automatically capped. Logs retain seven days (emulator-configured event bound also applies). Outbox retries/dead letters and historic failed receipts remain inspectable. See floci-assessment.md and advanced.md for exact backup, ordering, deduplication and rollback limits. Reopen the dashboard with the launcher after manager replacement invalidates its previous session.

## Stop without deleting data

Stop active demonstration traffic and disarm its fault window through the dashboard; wait for normal readiness. Exit the access process with Ctrl-C, or create its scoped stop flag:

```powershell
New-Item work/local-access.stop -ItemType File -Force
```

Only tunnels created by that process are closed. Independently opened tunnels require Ctrl-C in their own terminals. To stop cluster workloads while retaining node files/PVCs:

```powershell
.venv/Scripts/python.exe -c "from scripts import manage; manage.require_owner()"
docker stop --time 30 cloudops-worker cloudops-worker2 cloudops-control-plane
```

Docker Desktop may remain running; unrelated containers are untouched. Resume using the instructions above. Cleanup.ps1 explicitly deletes the project cluster and is for intentional removal. Back up wanted records first. Development sleep inhibition is temporary and process-scoped; permanent Windows power settings are unchanged.
