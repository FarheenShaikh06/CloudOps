"""Refresh verified kubelet hostname mappings after Docker reassigns kind node IPs."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import manage


def main(output_path=None):
    manage.require_owner()
    nodes = json.loads(manage.kube("get", "nodes", "-o", "json", quiet=True))["items"]
    if {n["metadata"]["name"] for n in nodes} != {"cloudops-control-plane", "cloudops-worker", "cloudops-worker2"}:
        raise RuntimeError("Unexpected node topology; refusing to adopt it")
    aliases = []
    for node in nodes:
        name = node["metadata"]["name"]
        ip = next(a["address"] for a in node["status"]["addresses"] if a["type"] == "InternalIP")
        actual = json.loads(manage.run(["docker", "inspect", name], quiet=True))[0]["NetworkSettings"]["Networks"]["kind"]["IPAddress"]
        if ip != actual:
            raise RuntimeError("Node/Docker address reconciliation is still pending")
        aliases.append({"ip": ip, "hostnames": [name]})
    report = {"observedAt": datetime.now(timezone.utc).isoformat(), "aliases": aliases, "changed": []}
    for name in ("metrics-server", "prometheus"):
        deployment = json.loads(manage.kube("get", "deployment", name, "-n", "cloudops-monitoring", "-o", "json", quiet=True))
        if deployment["spec"]["template"]["spec"].get("hostAliases") != aliases:
            manage.kube("patch", "deployment", name, "-n", "cloudops-monitoring", "--type=merge", "-p", json.dumps({"spec": {"template": {"spec": {"hostAliases": aliases}}}}))
            manage.kube("rollout", "status", "deployment/"+name, "-n", "cloudops-monitoring", "--timeout=150s", timeout=180)
            report["changed"].append(name)
    previous = json.loads((ROOT/"evidence/phase6-final-state.json").read_text())["nodes"]
    after = json.loads(manage.kube("get", "nodes", "-o", "json", quiet=True))["items"]
    report["nodeIdentitiesPreserved"] = {n["metadata"]["uid"] for n in nodes} == {n["metadata"]["uid"] for n in after}
    report["matchesHistoricalPhase6Nodes"] = {n["metadata"]["uid"] for n in nodes} == {n["uid"] for n in previous}
    if not report["nodeIdentitiesPreserved"]:
        raise RuntimeError("Original node identities changed; inspect ownership")
    (Path(output_path) if output_path else ROOT/"work/node-host-reconciliation.json").write_text(json.dumps(report, indent=2)+"\n")


if __name__ == "__main__":
    main()
