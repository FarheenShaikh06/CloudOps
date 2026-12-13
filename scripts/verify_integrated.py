"""Real traffic → scale → discover → fail → recover → downscale scenario."""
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
from scripts.controlled_traffic import Traffic
from scripts.verify_recovery import fault_controls, kube_json


def audit_decisions(report):
    """Read actual completed audit rows after readiness and the final mode switch."""
    identifiers = {d["id"] for d in report["decisions"]}
    with tunnel("service/cloudops-manager", port=18082, remote=8081) as url:
        deadline = time.monotonic()+45
        while True:
            response = httpx.get(url+"/admin/state", headers={"X-CloudOps-Token": admin_token()}, params={"limit": 500}, trust_env=False, timeout=10)
            response.raise_for_status()
            rows = [d for d in response.json()["decisions"] if d["id"] in identifiers]
            verified = len(rows) == len(identifiers) and len(rows) >= 4 and all(d["outcome"] == "verified_ready" for d in rows)
            if verified or time.monotonic() > deadline:
                break
            time.sleep(2)
    report["postRunAudit"] = {"observedAt": datetime.now(timezone.utc).isoformat(), "decisions": rows}
    report["checks"].append({"name": "every integrated scale mutation has a persisted verified outcome", "passed": verified})
    if not verified:
        raise RuntimeError("Integrated scale audit still contains an unverified mutation")


def main():
    report = {"observedAt": datetime.now(timezone.utc).isoformat(), "passed": False, "checks": [], "timeline": []}
    headers = {"X-CloudOps-Token": admin_token()}
    traffic = None

    def check(name, value):
        report["checks"].append({"name": name, "passed": bool(value)})
        print(f"{'PASS' if value else 'FAIL'}: {name}", flush=True)
        if not value:
            raise RuntimeError(name)

    try:
        with tunnel("service/cloudops-manager", port=18082, remote=8081) as manager_url, tunnel() as router_url:
            with httpx.Client(base_url=manager_url, headers=headers, trust_env=False, timeout=150) as manager, \
                 httpx.Client(base_url=router_url, headers=headers, trust_env=False, timeout=10) as router:
                def state():
                    reply = manager.get("/admin/state", params={"limit": 500})
                    reply.raise_for_status()
                    return reply.json()

                def policy(mode):
                    manager.put("/admin/scaling", json={"mode": mode, "fixed_replicas": 2, "rps_per_pod": 2,
                        "scale_up_cooldown": 10, "scale_down_cooldown": 15, "stabilization_seconds": 20}).raise_for_status()

                def wait(fn, timeout=180):
                    deadline = time.monotonic()+timeout
                    while time.monotonic() < deadline:
                        s = state()
                        dep = kube_json("get", "deployment", "cloudops-sample", "-n", "cloudops")
                        backends = router.get("/admin/state").json()
                        ready = [b["name"] for b in backends["backends"] if b["eligible"]]
                        report["timeline"].append({"at": datetime.now(timezone.utc).isoformat(), "desired": dep["spec"]["replicas"],
                            "ready": dep.get("status", {}).get("readyReplicas", 0), "router": ready,
                            "metrics": s["last_metrics"], "recovery_error": s["recovery_error"]})
                        result = fn(s, dep, ready)
                        if result:
                            return result
                        time.sleep(2)
                    raise RuntimeError("Integrated scenario condition timed out")

                policy("fixed")
                with fault_controls() as token:
                    time.sleep(18)
                    wait(lambda s, d, r: d["spec"]["replicas"] == 2 and len(r) == 2)
                    before = max([i["id"] for i in state()["incidents"]], default=0)
                    decision_start = max([d["id"] for d in state()["decisions"]], default=0)
                    router.put("/admin/strategy", json={"strategy": "adaptive"}).raise_for_status()
                    policy("custom")
                    traffic = Traffic(router_url, concurrency=8, maximum_seconds=300).start()
                    wait(lambda s, d, r: d["spec"]["replicas"] == 4 and d.get("status", {}).get("readyReplicas") == 4 and len(r) == 4)
                    check("real traffic triggers custom scale-up and four discovered backends", True)
                    time.sleep(18)
                    pod = kube_json("get", "pods", "-n", "cloudops", "-l", "app=cloudops-sample")["items"][0]
                    name, uid = pod["metadata"]["name"], pod["metadata"]["uid"]
                    with tunnel("pod/"+name, namespace="cloudops", port=18110, remote=8000) as url:
                        response = httpx.post(url+"/testing/failure", json={"mode": "unhealthy", "duration_seconds": 30},
                            headers={"X-CloudOps-Test-Token": token}, trust_env=False, timeout=5)
                        response.raise_for_status()
                    wait(lambda s, d, r: name not in r, 25)
                    check("adaptive router removes failing backend during load", True)
                    record = wait(lambda s, d, r: next((i for i in s["incidents"] if i["id"] > before and i["data"]["pod_uid"] == uid and i["status"] == "resolved"), None), 120)
                    report["incident"] = record
                    check("recovery verifies replacement and returns four routing backends", len(router.get("/admin/state").json()["backends"]) >= 4 and record["data"].get("action_id") is not None)
                    report["traffic"] = traffic.stop()
                    traffic = None
                    wait(lambda s, d, r: d["spec"]["replicas"] == 2 and d.get("status", {}).get("readyReplicas") == 2 and len(r) == 2, 240)
                    final = state()
                    changes = [d for d in final["decisions"] if d["id"] > decision_start and d["current"] != d["desired"]]
                    report["decisions"] = changes
                    check("custom scale-up and down have persisted verified outcomes", any(d["desired"] > d["current"] and d["outcome"] == "verified_ready" for d in changes)
                        and any(d["desired"] < d["current"] and d["outcome"] == "verified_ready" for d in changes))
                    check("actual successful traffic reached each scaled replica", int(report["traffic"]["responses"].get("200", 0)) > 0 and len(report["traffic"]["pod_distribution"]) >= 4)
                    policy("fixed")
                policy("fixed")
                wait(lambda s, d, r: d["spec"]["replicas"] == 2 and len(r) == 2)
                report["finalState"] = state()
        audit_decisions(report)
        report["passed"] = True
    except Exception as error:
        report["error"] = str(error)
        raise
    finally:
        if traffic:
            report["stoppedTraffic"] = traffic.stop()
        try:
            with tunnel("service/cloudops-manager", port=18082, remote=8081) as url:
                reply = httpx.put(url+"/admin/scaling", headers=headers, json={"mode": "fixed", "fixed_replicas": 2}, trust_env=False, timeout=150)
                report["cleanupFixedStatus"] = reply.status_code
        except Exception as error:
            report["cleanupError"] = str(error)
        (ROOT/"evidence/phase6-integrated-verification.json").write_text(json.dumps(report, indent=2, allow_nan=False)+"\n")
        print(json.dumps({"passed": report["passed"], "checks": len(report["checks"]), "error": report.get("error")}), flush=True)


if __name__ == "__main__":
    main()
