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
