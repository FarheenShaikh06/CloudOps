"""A real unready rollout must not be hidden by healthy older replicas."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import manage
from scripts.runtime_support import admin_token, tunnel
from scripts.verify_recovery import kube_json


def main():
    report = {"observedAt": datetime.now(timezone.utc).isoformat(), "passed": False, "checks": []}
    dep = kube_json("get", "deployment", "cloudops-sample", "-n", "cloudops")
    original = dep["spec"]["template"]["spec"]["containers"][0]["readinessProbe"]
    original_uids = {p["metadata"]["uid"] for p in kube_json("get", "pods", "-n", "cloudops", "-l", "app=cloudops-sample")["items"]}
    headers = {"X-CloudOps-Token": admin_token()}
    changed = False

    def check(name, value):
        report["checks"].append({"name": name, "passed": bool(value)})
        print(f"{'PASS' if value else 'FAIL'}: {name}", flush=True)
        if not value:
            raise RuntimeError(name)

    def patch(probe):
        manage.kube("patch", "deployment", "cloudops-sample", "-n", "cloudops", "--type=json", "-p", json.dumps([
            {"op": "replace", "path": "/spec/template/spec/containers/0/readinessProbe", "value": probe}]), quiet=True)

    def wait(fn, timeout=110):
        deadline = time.monotonic()+timeout
        while time.monotonic() < deadline:
            result = fn()
            if result:
                return result
            time.sleep(2)
        raise RuntimeError("Bad-rollout verification timed out")

    try:
        if dep["spec"]["strategy"].get("rollingUpdate", {}).get("maxUnavailable") != 0:
            raise RuntimeError("Safe zero-unavailable rollout precondition is absent")
        with tunnel("service/cloudops-manager", port=18082, remote=8081) as manager_url, tunnel() as router_url:
            with httpx.Client(base_url=manager_url, headers=headers, trust_env=False, timeout=150) as client:
                def state():
                    reply = client.get("/admin/state", params={"limit": 500})
                    reply.raise_for_status()
                    return reply.json()
                client.put("/admin/scaling", json={"mode": "fixed", "fixed_replicas": 2}).raise_for_status()
                before = max([i["id"] for i in state()["incidents"]], default=0)
                bad = json.loads(json.dumps(original))
                bad["httpGet"]["path"] = "/health/not-ready"
                patch(bad)
                changed = True
                new = wait(lambda: next((p for p in kube_json("get", "pods", "-n", "cloudops", "-l", "app=cloudops-sample")["items"]
                    if p["metadata"]["uid"] not in original_uids and p["status"].get("phase") == "Running"
                    and p["status"].get("containerStatuses") and all(c.get("started") for c in p["status"]["containerStatuses"])), None))
                name, uid = new["metadata"]["name"], new["metadata"]["uid"]
                with tunnel("pod/"+name, namespace="cloudops", port=18110, remote=8000) as url:
                    check("actual bad readiness path fails while application health remains valid",
                        httpx.get(url+"/health/not-ready", trust_env=False).status_code == 404 and httpx.get(url+"/health/ready", trust_env=False).status_code == 200)
                def recorded():
                    return next((i for i in state()["incidents"] if i["id"] > before and i["data"]["type"] == "unhealthy_deployment"), None)
                incident = wait(recorded)
                report["duringFailure"] = incident
                report["deploymentDuringFailure"] = kube_json("get", "deployment", "cloudops-sample", "-n", "cloudops")["status"]
                check("incomplete rollout is recorded and remains unresolved despite available older replicas", incident["status"] != "resolved" and report["deploymentDuringFailure"].get("availableReplicas") == 2)
                replies = [httpx.get(router_url+"/identity", trust_env=False, timeout=5) for _ in range(12)]
                check("older healthy replicas continue serving through the custom router", all(r.status_code == 200 and r.headers.get("x-cloudops-backend-pod") != name for r in replies))
                report["servingPods"] = sorted({r.headers.get("x-cloudops-backend-pod") for r in replies})
                s = state()
                pod_incidents = {i["id"] for i in s["incidents"] if i["data"]["pod_uid"] == uid}
                still_exists = any(p["metadata"]["uid"] == uid for p in kube_json("get", "pods", "-n", "cloudops")["items"])
                check("passing direct probes prevent futile pod deletion for a bad probe configuration", still_exists and not any(a["incident_id"] in pod_incidents and a["action"] == "delete_unhealthy_pod" for a in s["actions"]))
                patch(original)
                changed = False
                manage.kube("rollout", "status", "deployment/cloudops-sample", "-n", "cloudops", "--timeout=150s", timeout=180)
                recovered = wait(lambda: next((i for i in state()["incidents"] if i["id"] == incident["id"] and i["status"] == "resolved"), None))
                report["afterOperatorRestoration"] = recovered
                check("incident resolves only after explicit probe restoration and verified stable rollout", recovered["data"]["verification"]["ready_replicas"] == 2)
                report["restorationActor"] = "verification operator restored the exact original readiness probe; no automatic rollback"
        report["passed"] = True
    except Exception as error:
        report["error"] = str(error)
        raise
    finally:
        if changed:
            patch(original)
            manage.kube("rollout", "status", "deployment/cloudops-sample", "-n", "cloudops", "--timeout=150s", timeout=180)
        (ROOT/"evidence/phase6-rollout-verification.json").write_text(json.dumps(report, indent=2, allow_nan=False)+"\n")
        print(json.dumps({"passed": report["passed"], "checks": len(report["checks"]), "error": report.get("error")}), flush=True)


if __name__ == "__main__":
    main()
