"""Essential central API gates against actual CloudOps infrastructure."""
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


def main(phase='7'):
    if str(phase) not in {'7','10','11'}:raise ValueError('Unsupported API verification phase')
    report = {"observedAt": datetime.now(timezone.utc).isoformat(), "passed": False, "checks": [], "observations": {}}
    headers = {"Authorization": "Bearer "+admin_token()}

    def check(name, value, detail=None):
        report["checks"].append({"name": name, "passed": bool(value), "detail": detail})
        print(f"{'PASS' if value else 'FAIL'}: {name}", flush=True)
        if not value:
            raise RuntimeError(name)

    def wait(fn, timeout=150):
        deadline = time.monotonic()+timeout
        while time.monotonic() < deadline:
            value = fn()
            if value:
                return value
            time.sleep(2)
        raise RuntimeError("Backend live condition timed out")

    try:
        with tunnel("service/cloudops-manager", port=18086, remote=8081) as url:
            with httpx.Client(base_url=url+"/api/v1", headers=headers, trust_env=False, timeout=150) as client:
                def get(path, **kw):
                    response = client.get(path, **kw)
                    response.raise_for_status()
                    return response.json()["data"]
                def put(path, data):
                    response = client.put(path, json=data)
                    response.raise_for_status()
                    return response.json()["data"]
                def post(path, data):
                    response = client.post(path, json=data)
                    response.raise_for_status()
                    return response.json()["data"]
                def mode(name, **kw):
                    return put("/scaling", {"mode": name, "fixed_replicas": 2, "min_replicas": 2, "max_replicas": 3,
                        "scale_up_cooldown": 10, "scale_down_cooldown": 15, "stabilization_seconds": 20, **kw})
                def replicas(count):
                    data = get("/overview")
                    dep = data["infrastructure"]["deployment"]
                    return data if dep and dep["desired"] == count and dep["ready"] == count and data["routing"] and len([b for b in data["routing"]["backends"] if b["eligible"]]) == count else None

                check("central infrastructure API rejects unauthenticated requests", httpx.get(url+"/api/v1/infrastructure", trust_env=False).status_code == 401)
                check("management API rejects untrusted browser origins", client.get("/overview", headers={"Origin": "https://outside.invalid"}).status_code == 403)
                options = client.options("/scaling", headers={"Origin": "http://127.0.0.1:18083", "Access-Control-Request-Method": "PUT"})
                check("CORS allows only explicit local dashboard origin", options.headers.get("access-control-allow-origin") == "http://127.0.0.1:18083")
                schema = httpx.get(url+"/openapi.json", trust_env=False).json()
                check("Swagger OpenAPI describes required API groups and bearer security", "/api/v1/tests/fault" in schema["paths"] and "/api/v1/metrics/history" in schema["paths"] and "HTTPBearer" in schema["components"]["securitySchemes"])
                with httpx.Client(base_url=url+"/api/v1", trust_env=False, timeout=20) as browser:
                    signed = browser.post("/auth/login", json={"token": admin_token()})
                    check("browser sign-in creates a private strict session cookie", signed.status_code == 200 and "HttpOnly" in signed.headers["set-cookie"] and "SameSite=strict" in signed.headers["set-cookie"])
                    check("cookie mutation without CSRF is denied", browser.put("/routing", json={"strategy": "adaptive"}).status_code == 403)
                    csrf = signed.json()["csrf"]
                    check("authenticated browser mutation with CSRF is functional", browser.put("/routing", headers={"X-CloudOps-CSRF": csrf}, json={"strategy": "adaptive"}).status_code == 200)
                    check("logout invalidates the actual session", browser.post("/auth/logout", headers={"X-CloudOps-CSRF": csrf}).status_code == 200 and browser.get("/auth/session").status_code == 401)
                ticket = client.post("/auth/tickets").json()["ticket"]
                with httpx.Client(base_url=url+"/api/v1", trust_env=False, timeout=10) as browser:
                    check("one-time local sign-in ticket works once", browser.post("/auth/redeem", json={"ticket": ticket}).status_code == 200 and browser.post("/auth/redeem", json={"ticket": ticket}).status_code == 401)

                mode("fixed")
                infra = get("/infrastructure")
                check("infrastructure API returns three real Ready nodes and worker pod placement", len(infra["nodes"]) == 3 and all(n["ready"] for n in infra["nodes"]) and {p["node"] for p in infra["pods"]} == {"cloudops-worker", "cloudops-worker2"})
                check("node and pod resource values are real available samples", all(r["usage"]["available"] and r["usage"]["cpu_cores"] is not None and r["usage"]["memory_bytes"] > 0 for r in infra["nodes"]+infra["pods"]))
                check("component inspection is scoped to actual infrastructure", get("/infrastructure/nodes/cloudops-control-plane")["roles"] == ["control-plane"] and client.get("/infrastructure/pods/outside").status_code == 404)
                initial_incidents = get("/history/incidents", params={"limit": 100})
                check("existing SQLite incident history is reused", initial_incidents["total"] >= 24)
                check("incident filters and pagination work", all(i["status"] == "resolved" for i in get("/history/incidents", params={"status": "resolved", "limit": 5})["items"]))
                for table in ("decisions", "actions", "events"):
                    check("actual "+table+" history is exposed", get("/history/"+table)["total"] > 0)
                saved=get('/benchmarks')
                check("benchmark API reports actual persisted state", saved['state']==('available' if saved['items'] else 'not_run') and isinstance(saved['groups'],list))
                check("unbounded traffic and unconfirmed fault input are rejected", client.post("/tests/traffic", json={"concurrency": 13}).status_code == 422 and client.post("/tests/fault", json={"pod_uid": infra["pods"][0]["uid"], "mode": "crash", "confirm": False}).status_code == 422)
                check("fault action is denied before opt-in window", client.post("/tests/fault", json={"pod_uid": infra["pods"][0]["uid"], "mode": "crash", "confirm": True}).status_code == 409)
                for strategy in ("round_robin", "least_connections", "adaptive"):
                    put("/routing", {"strategy": strategy})
                    check(strategy+" strategy API changes the real router", get("/routing")["strategy"] == strategy)
                normal = post("/tests/traffic", {"profile": "normal", "concurrency": 2, "duration_seconds": 60})
                check("overlapping traffic jobs are refused", client.post("/tests/traffic", json={"profile": "spike", "concurrency": 8}).status_code == 409)
                metric_data = wait(lambda: get("/metrics") if get("/metrics")["summary"]["rps"]["value"] and get("/metrics")["summary"]["rps"]["value"] > 0 else None, 50)
                check("traffic and latency metrics respond to actual API-started traffic", metric_data["summary"]["successes"]["value"] > 0 and metric_data["summary"]["latency"]["value"] > 0 and metric_data["summary"]["p95"]["value"] > 0)
                check("per-pod request distribution and active samples are retrievable", len(metric_data["per_pod"]["requests_total"]["samples"]) == 2 and metric_data["summary"]["active"]["value"] is not None)
                for metric in ("rps", "latency", "p95", "cpu", "memory", "active", "replicas"):
                    history = client.get("/metrics/history", params={"metric": metric, "minutes": 5}).json()
                    check("actual "+metric+" history is available", history["available"] and history["data"]["series"])
                client.delete("/tests/traffic").raise_for_status()
                report["normalJob"] = next(j for j in get("/tests")["jobs"] if j["id"] == normal["id"])
                check("stop API persists real traffic outcomes", report["normalJob"]["status"] == "stopped" and report["normalJob"]["completed"] > 0)

                mode("hpa")
                native = kube_json("get", "hpa", "cloudops-sample", "-n", "cloudops")
                check("HPA API creates the actual CPU autoscaler", native["spec"]["scaleTargetRef"]["name"] == "cloudops-sample")
                mode("custom", rps_per_pod=2)
                check("custom API transition removes HPA before custom ownership", not manage.kube("get", "hpa", "cloudops-sample", "-n", "cloudops", "--ignore-not-found", quiet=True).strip())
                post("/tests/traffic", {"profile": "increased", "concurrency": 6, "duration_seconds": 120})
                wait(lambda: replicas(3), 120)
                check("central traffic and policy APIs trigger actual automatic scale-up and discovery", True)
                client.delete("/tests/traffic").raise_for_status()
                wait(lambda: replicas(2), 200)
                mode("fixed")
                check("custom scaling returns to two after traffic stops", True)

                old_uids = {p["uid"] for p in get("/infrastructure")["pods"]}
                window = post("/tests/window", {"enabled": True, "confirm": True, "duration_seconds": 90})
                check("authenticated fault window arms the actual workload with expiry", window["state"] == "armed")
                fresh = wait(lambda: get("/infrastructure") if all(p["uid"] not in old_uids for p in get("/infrastructure")["pods"]) else None, 30)
                check("fault target outside Deployment is rejected", client.post("/tests/fault", json={"pod_uid": "outside-verified-pod", "mode": "crash", "confirm": True}).status_code == 404)
                before_id = max((i["id"] for i in get("/history/incidents", params={"limit": 100})["items"]), default=0)
                crash_pod = fresh["pods"][0]
                job = post("/tests/fault", {"pod_uid": crash_pod["uid"], "mode": "crash", "duration_seconds": 1, "confirm": True})
                check("crash API applies an actual application fault", job["status"] == "applied")
                def recovered(uid):
                    return next((i for i in get("/history/incidents", params={"limit": 100})["items"] if i["id"] > before_id and i["data"]["pod_uid"] == uid and i["status"] == "resolved"), None)
                crash = wait(lambda: recovered(crash_pod["uid"]), 100)
                report["crashIncident"] = crash
                check("crash produces actual exit evidence and verified incident recovery", any(t.get("exitCode") == 23 for t in crash["data"]["last_evidence"].get("last_termination", [])))
                time.sleep(16)
                unresponsive = next(p for p in get("/infrastructure")["pods"] if p["uid"] != crash_pod["uid"] and p["ready"])
                with tunnel("pod/"+unresponsive["name"], namespace="cloudops", port=18112, remote=8000) as pod_url:
                    post("/tests/fault", {"pod_uid": unresponsive["uid"], "mode": "unresponsive", "duration_seconds": 20, "confirm": True})
                    timeout = False
                    try:
                        httpx.get(pod_url+"/work", trust_env=False, timeout=1)
                    except httpx.TimeoutException:
                        timeout = True
                    check("unresponsive API causes a real workload timeout and failed liveness", timeout and httpx.get(pod_url+"/health/live", trust_env=False).status_code == 503)
                report["unresponsiveIncident"] = wait(lambda: recovered(unresponsive["uid"]), 100)
                check("unresponsive fault recovery is recorded through central incident API", report["unresponsiveIncident"]["data"]["recovery_seconds"] > 0)
                wait(lambda: get("/tests")["window"]["state"] == "disabled", 150)
                restored = kube_json("get", "deployment", "cloudops-sample", "-n", "cloudops")["spec"]["template"]["spec"]["containers"][0]["env"]
                check("expiry automatically restores disabled controls and removes token reference", next(v for v in restored if v["name"] == "CLOUDOPS_TESTING_ENABLED")["value"] == "false" and all(v["name"] != "CLOUDOPS_TEST_TOKEN" for v in restored))
                post("/tests/traffic", {"profile": "cpu", "concurrency": 2, "duration_seconds": 5})
                wait(lambda: get("/tests")["jobs"][0]["status"] in {"completed", "stopped"}, 30)
                check("bounded CPU traffic API completes with actual responses", get("/tests")["jobs"][0]["completed"] > 0)
                report["beforeRestart"] = {"policy": get("/scaling")["policy"], "strategy": get("/routing")["strategy"], "history_total": get("/history/incidents")["total"], "jobs": get("/tests")["jobs"]}
                manage.kube("rollout", "restart", "deployment/cloudops-manager", "-n", "cloudops-management", quiet=True)
                manage.kube("rollout", "status", "deployment/cloudops-manager", "-n", "cloudops-management", "--timeout=150s", timeout=180)
        with tunnel("service/cloudops-manager", port=18086, remote=8081) as url:
            with httpx.Client(base_url=url+"/api/v1", headers=headers, trust_env=False, timeout=30) as client:
                wait(lambda: client.get("/overview").json()["data"]["routing"]["strategy"] == report["beforeRestart"]["strategy"], 30)
                current = client.get("/overview").json()["data"]
                check("policy, routing strategy, incident and workload histories survive manager replacement", current["scaling"]["policy"] == report["beforeRestart"]["policy"] and client.get("/history/incidents").json()["data"]["total"] >= report["beforeRestart"]["history_total"] and current["workloads"])
                report["finalOverview"] = current
        report["passed"] = True
    except Exception as error:
        report["error"] = str(error)
        raise
    finally:
        try:
            with tunnel("service/cloudops-manager", port=18086, remote=8081) as url:
                with httpx.Client(base_url=url+"/api/v1", headers=headers, trust_env=False, timeout=150) as client:
                    client.delete("/tests/traffic")
                    client.post("/tests/window", json={"enabled": False, "confirm": True})
                    client.put("/scaling", json={"mode": "fixed", "fixed_replicas": 2})
        except Exception as error:
            report["cleanupError"] = str(error)
        (ROOT/f"evidence/phase{phase}-backend-verification.json").write_text(json.dumps(report, indent=2, allow_nan=False)+"\n")
        print(json.dumps({"passed": report["passed"], "checks": len(report["checks"]), "error": report.get("error")}), flush=True)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv)>1 else '7')
