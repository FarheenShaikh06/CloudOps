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


def main(output_path=None):
    report = {"observedAt": datetime.now(timezone.utc).isoformat(), "passed": False, "checks": [], "timeline": []}
    headers = {"X-CloudOps-Token": admin_token()}
    traffic = None
    manager_url = None

    def check(name, passed, detail=None):
        report["checks"].append({"name": name, "passed": bool(passed), "detail": detail})
        if not passed:
            raise RuntimeError(name)

    def hpa():
        raw = manage.kube("get", "hpa", "cloudops-sample", "-n", "cloudops", "--ignore-not-found", "-o", "json", quiet=True)
        return json.loads(raw) if raw.strip() else None

    def read(client, path, **kwargs):
        # A transient port-forward/HTTP connection close is not an assertion
        # result. Retry only observations, never ambiguous infrastructure writes.
        for attempt in range(3):
            try:
                response = client.get(path, **kwargs)
                response.raise_for_status()
                return response.json()
            except httpx.TransportError as error:
                report.setdefault("observation_transport_errors", []).append({
                    "at": datetime.now(timezone.utc).isoformat(), "path": path,
                    "error": type(error).__name__, "attempt": attempt+1})
                if attempt == 2:
                    raise
                time.sleep(1)

    try:
        with tunnel("service/cloudops-manager", port=18082, remote=8081) as manager_url, tunnel(port=18085) as router_url:
            with httpx.Client(base_url=manager_url, headers=headers, trust_env=False, timeout=150) as manager, \
                 httpx.Client(base_url=router_url, headers=headers, trust_env=False, timeout=10) as router:
                def state():
                    return read(manager, "/admin/state", params={"limit": 500})

                def mode(name, **kwargs):
                    payload = {"mode": name, "fixed_replicas": 2, "min_replicas": 2, "max_replicas": 4,
                               "scale_up_cooldown": 10, "scale_down_cooldown": 15, "stabilization_seconds": 20, **kwargs}
                    response = manager.put("/admin/scaling", json=payload)
                    response.raise_for_status()
                    return response.json()

                def wait(desired, timeout=240):
                    deadline = time.monotonic() + timeout
                    while time.monotonic() < deadline:
                        s = state()
                        dep = json.loads(manage.kube("get", "deployment", "cloudops-sample", "-n", "cloudops", "-o", "json", quiet=True))
                        backends = read(router, "/admin/state")
                        ready = [b["name"] for b in backends["backends"] if b["eligible"]]
                        entry = {"at": datetime.now(timezone.utc).isoformat(), "mode": s["policy"]["mode"], "replicas": dep["spec"]["replicas"],
                                 "ready": dep.get("status", {}).get("readyReplicas", 0), "router_backends": ready,
                                 "metrics": s["last_metrics"], "error": s["last_error"]}
                        report["timeline"].append(entry)
                        if dep["spec"]["replicas"] == desired and dep.get("status", {}).get("readyReplicas") == desired and len(ready) == desired:
                            return s
                        time.sleep(3)
                    raise RuntimeError(f"Timed out waiting for {desired} ready replicas and router backends")

                check("controller elected with a real Kubernetes Lease", state()["leader"])
                check("unauthenticated controller change denied", httpx.put(manager_url+"/admin/scaling", json={"mode": "custom"}, trust_env=False).status_code == 403)
                check("invalid unbounded replica policy rejected", manager.put("/admin/scaling", json={"mode": "custom", "max_replicas": 99}).status_code == 422)
                mode("fixed")
                wait(2)
                check("fixed mode has no HPA", hpa() is None)
                traffic = Traffic(router_url, concurrency=8, maximum_seconds=180).start()
                time.sleep(12)
                dep = json.loads(manage.kube("get", "deployment", "cloudops-sample", "-n", "cloudops", "-o", "json", quiet=True))
                check("fixed replicas stay fixed under actual load", dep["spec"]["replicas"] == 2)
                mode("custom", rps_per_pod=2)
                up = wait(4, 180)
                report["customLoad"] = traffic.stop()
                traffic = None
                check("custom controller actually scales 2 to 4 and router discovers replicas", up["policy"]["mode"] == "custom")
                check("custom mode never has a competing HPA", hpa() is None)
                down = wait(2, 240)
                changes = [d for d in down["decisions"] if d["actor"] == "cloudops-scaler" and d["desired"] != d["current"]]
                check("custom up and down decisions have verified outcomes", any(d["desired"] > d["current"] and d["outcome"] == "verified_ready" for d in changes)
                      and any(d["desired"] < d["current"] and d["outcome"] == "verified_ready" for d in changes))
                report["customDecisions"] = changes
                mode("hpa")
                check("CPU HPA exists with the intended target", hpa()["spec"]["scaleTargetRef"]["name"] == "cloudops-sample")
                traffic = Traffic(router_url, concurrency=12, path="/work?cpu_ms=150", maximum_seconds=180).start()
                native_up = wait(4, 180)
                report["hpaLoad"] = traffic.stop()
                traffic = None
                native_down = wait(2, 240)
                check("native HPA actually scales up/down using Metrics Server CPU", any(d["actor"] == "kubernetes-hpa" and d["desired"] > d["current"] for d in native_down["decisions"]))
                check("custom scaler never writes in HPA mode", not any(d["mode"] == "hpa" and d["actor"] == "cloudops-scaler" and d["desired"] != d["current"] for d in native_down["decisions"]))
                report["hpaStatus"] = hpa()
                mode("fixed")
                final = wait(2)
                check("HPA removed before fixed ownership resumes", hpa() is None)
                existing_id = final["decisions"][0]["id"]
                report["decisionsBeforeRestart"] = final["decisions"]
                manage.kube("rollout", "restart", "deployment/cloudops-manager", "-n", "cloudops-management")
                manage.kube("rollout", "status", "deployment/cloudops-manager", "-n", "cloudops-management", "--timeout=120s", timeout=150)
            # Old pod tunnel ended; reconnect without altering the persistent volume.
        with tunnel("service/cloudops-manager", port=18082, remote=8081) as manager_url:
            with httpx.Client(base_url=manager_url, headers=headers, trust_env=False, timeout=10) as manager:
                final = manager.get("/admin/state", params={"limit": 500}).json()
                check("SQLite decisions and fixed policy survive manager replacement", existing_id in [d["id"] for d in final["decisions"]] and final["policy"]["mode"] == "fixed")
                report["finalState"] = final
        report["passed"] = True
    except Exception as error:
        report["error"] = str(error)
        raise
    finally:
        if traffic:
            report["stoppedTraffic"] = traffic.stop()
        if not report["passed"]:
            # Attempt a scoped, authenticated return to the safe fixed baseline.
            try:
                with tunnel("service/cloudops-manager", port=18082, remote=8081) as url:
                    with httpx.Client(base_url=url, headers=headers, trust_env=False, timeout=150) as client:
                        response = client.put("/admin/scaling", json={"mode": "fixed", "fixed_replicas": 2})
                        report["cleanupFixedStatus"] = response.status_code
            except Exception:
                report["cleanupFixedStatus"] = "unavailable; inspect controller before further mutations"
        (Path(output_path) if output_path else ROOT / "evidence/phase5-verification.json").write_text(json.dumps(report, indent=2, allow_nan=False)+"\n")
        print(json.dumps({"passed": report["passed"], "checks": report["checks"], "error": report.get("error")}, indent=2))


if __name__ == "__main__":
    main()
