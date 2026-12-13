"""Read-only final baseline, actual access and original local-only boundaries."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from cloudops.monitoring import KubernetesAPI, InfrastructureMonitor
from scripts import manage
from scripts.runtime_support import admin_token, tunnel
from scripts.verify_recovery import kube_json


def main():
    report = {"observedAt": datetime.now(timezone.utc).isoformat(), "passed": False, "checks": []}
    manage.require_owner()

    def check(name, value):
        report["checks"].append({"name": name, "passed": bool(value)})
        if not value:
            raise RuntimeError(name)

    api = KubernetesAPI.from_kubeconfig(manage.KUBECONFIG)
    try:
        snapshot = InfrastructureMonitor(api).snapshot()
        report["infrastructure"] = snapshot
        check("real infrastructure and resource telemetry is complete", snapshot["complete"])
        nodes = kube_json("get", "nodes")["items"]
        check("original three-node topology is Ready without resource pressure", {n["metadata"]["name"] for n in nodes} == {
            "cloudops-control-plane", "cloudops-worker", "cloudops-worker2"} and all(any(c["type"] == "Ready" and c["status"] == "True" for c in n["status"]["conditions"])
            and all(c["status"] == "False" for c in n["status"]["conditions"] if c["type"] in {"MemoryPressure", "DiskPressure", "PIDPressure"}) for n in nodes))
        report["nodes"] = [{"name": n["metadata"]["name"], "uid": n["metadata"]["uid"], "createdAt": n["metadata"]["creationTimestamp"]} for n in nodes]
        dep = kube_json("get", "deployment", "cloudops-sample", "-n", "cloudops")
        check("sample deployment is stable at exactly two replicas", dep["spec"]["replicas"] == 2 and all(dep["status"].get(k) == 2 for k in ("replicas", "updatedReplicas", "readyReplicas", "availableReplicas")))
        pods = kube_json("get", "pods", "-n", "cloudops", "-l", "app=cloudops-sample")["items"]
        names = {p["metadata"]["name"] for p in pods}
        check("one application pod is placed on each worker", len(pods) == 2 and {p["spec"]["nodeName"] for p in pods} == {"cloudops-worker", "cloudops-worker2"})
        env = {v["name"]: v for v in dep["spec"]["template"]["spec"]["containers"][0]["env"]}
        check("fault injection and test token are disabled in the restored deployment", env["CLOUDOPS_TESTING_ENABLED"].get("value") == "false" and "CLOUDOPS_TEST_TOKEN" not in env)
        check("temporary test Secret was removed", not manage.kube("get", "secret", "cloudops-test-controls", "-n", "cloudops", "--ignore-not-found", quiet=True).strip())
        check("no HPA competes with final fixed ownership", not manage.kube("get", "hpa", "cloudops-sample", "-n", "cloudops", "--ignore-not-found", quiet=True).strip())
        with tunnel("service/cloudops-manager", port=18082, remote=8081) as url:
            headers = {"X-CloudOps-Token": admin_token()}
            deadline = time.monotonic()+70
            while True:
                response = httpx.get(url+"/admin/state", headers=headers, params={"limit": 500}, trust_env=False, timeout=10)
                response.raise_for_status()
                state = response.json()
                if not any(i["status"] != "resolved" for i in state["incidents"]) or time.monotonic() > deadline:
                    break
                time.sleep(3)
            check("manager holds the Lease with fixed two and custom healing enabled", state["leader"] and state["policy"]["mode"] == "fixed" and state["policy"]["fixed_replicas"] == 2 and state["healing_enabled"])
            check("management collectors report no current errors", state["last_error"] is None and state["recovery_error"] is None)
            check("all recorded test incidents have verified resolved outcomes", bool(state["incidents"]) and all(i["status"] == "resolved" for i in state["incidents"]))
            check("failed and successful remediation audits remain distinguishable", any(a["outcome"] == "failed" for a in state["actions"]) and any(a["outcome"] == "verified_recovered" for a in state["actions"]))
            report["manager"] = {k: state[k] for k in ("identity", "policy", "leader", "last_error", "recovery_error", "healing_enabled")}
            report["incidents"] = [{"id": i["id"], "type": i["data"]["type"], "status": i["status"], "recovery_actor": i["data"].get("recovery_actor"), "recovery_seconds": i["data"]["recovery_seconds"]} for i in state["incidents"]]
        with httpx.Client(trust_env=False, timeout=10) as client:
            direct = client.get("http://127.0.0.1:18080/identity")
            routed = client.get("http://127.0.0.1:18081/identity")
            check("restored local sample tunnel serves an actual pod", direct.status_code == 200 and direct.json()["instance"] in names)
            check("local custom-router access selects an actual ready pod", routed.status_code == 200 and routed.headers.get("x-cloudops-backend-pod") in names and routed.json()["instance"] == routed.headers["x-cloudops-backend-pod"])
            report["access"] = {"sample": direct.json(), "router": routed.json(), "selectedPod": routed.headers.get("x-cloudops-backend-pod")}
            check("restored Prometheus tunnel is ready", client.get("http://127.0.0.1:18090/-/ready").status_code == 200)
            targets = client.get("http://127.0.0.1:18090/api/v1/targets").json()["data"]["activeTargets"]
            report["targets"] = [{"job": t["labels"].get("job"), "pod": t["labels"].get("pod"), "health": t["health"]} for t in targets]
            check("all seven required baseline scrape targets are healthy", len(targets) == 7 and all(t["health"] == "up" for t in targets))
            integrated = json.loads((ROOT/"evidence/phase6-integrated-verification.json").read_text())
            scaled_names = {name for entry in integrated["timeline"] if entry["desired"] == 4 and entry["ready"] == 4 for name in entry["router"]}
            values = client.get("http://127.0.0.1:18090/api/v1/query", params={"query": 'sum by(pod)(cloudops_proxy_requests_total{status="200"})'}).json()["data"]["result"]
            successful = {v["metric"]["pod"]: float(v["value"][1]) for v in values if v["metric"].get("pod") in scaled_names}
            report["integratedPodSuccessCounters"] = successful
            check("Prometheus confirms successful requests to each scaled and replacement pod", len(scaled_names) >= 4 and scaled_names == successful.keys() and all(v > 0 for v in successful.values()))
            for pod in pods:
                report.setdefault("podRestarts", {})[pod["metadata"]["name"]] = sum(c["restartCount"] for c in pod["status"]["containerStatuses"])
        report["host"] = json.loads((ROOT/"work/phase6-host.json").read_text(encoding="utf-8-sig"))
        report["passed"] = True
    except Exception as error:
        report["error"] = str(error)
        raise
    finally:
        api.close()
        (ROOT/"evidence/phase6-final-state.json").write_text(json.dumps(report, indent=2, allow_nan=False)+"\n")
        print(json.dumps({"passed": report["passed"], "checks": report["checks"], "error": report.get("error")}, indent=2))


if __name__ == "__main__":
    main()
