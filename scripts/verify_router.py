"""Phase 4 actual traffic and endpoint changes, restoring the original replica count."""
import asyncio
from collections import Counter
from contextlib import ExitStack
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import manage
from scripts.deploy_monitoring import apply_object
from scripts.runtime_support import admin_token, tunnel


def main(output_path=None, manager_url=None, prometheus_url="http://127.0.0.1:18090"):
    manage.require_owner()
    report = {"observedAt": datetime.now(timezone.utc).isoformat(), "checks": [], "passed": False, "strategies": {}}
    original = json.loads(manage.kube("get", "deployment", "cloudops-sample", "-n", "cloudops", "-o", "json", quiet=True))
    token = admin_token()
    headers = {"X-CloudOps-Token": token}
    canary = "cloudops-verification-unready"
    original_count = original["spec"]["replicas"]

    def replicas(count):
        if manager_url:
            response = httpx.put(manager_url+"/admin/scaling", headers=headers, json={"mode": "fixed", "fixed_replicas": count}, trust_env=False, timeout=150)
            response.raise_for_status()
        else:
            manage.kube("scale", "deployment/cloudops-sample", "-n", "cloudops", f"--replicas={count}")

    def check(name, passed, detail=None):
        report["checks"].append({"name": name, "passed": bool(passed), "detail": detail})
        if not passed:
            raise RuntimeError(name)

    try:
        with tunnel(port=18085) as url, httpx.Client(base_url=url, trust_env=False, timeout=10, headers=headers) as client:
            def state():
                response = client.get("/admin/state")
                response.raise_for_status()
                return response.json()

            def wait_count(count):
                deadline = time.monotonic() + 90
                while time.monotonic() < deadline:
                    s = state()
                    if len([b for b in s["backends"] if b["eligible"]]) == count:
                        return s
                    time.sleep(1)
                raise RuntimeError("Dynamic backend count did not become " + str(count))

            s = wait_count(original_count)
            check("initial ready backends match application replicas", len(s["backends"]) == original_count)
            check("unauthenticated strategy mutation rejected", httpx.put(url + "/admin/strategy", json={"strategy": "adaptive"}, trust_env=False).status_code == 403)
            check("failure injection cannot be forwarded", client.get("/testing/failure").status_code == 404)

            async def batch(path, count, concurrency=6):
                semaphore = asyncio.Semaphore(concurrency)
                async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=12) as async_client:
                    async def one():
                        async with semaphore:
                            started = time.perf_counter()
                            response = await async_client.get(path)
                            return {"status": response.status_code, "pod": response.headers.get("x-cloudops-backend-pod"),
                                    "strategy": response.headers.get("x-cloudops-strategy"),
                                    "identity": response.json().get("instance"), "seconds": time.perf_counter()-started}
                    return await asyncio.gather(*(one() for _ in range(count)))

            for strategy in ["round_robin", "least_connections", "adaptive"]:
                client.put("/admin/strategy", json={"strategy": strategy}).raise_for_status()
                replies = asyncio.run(batch("/work?delay_ms=40&cpu_ms=3", 48, concurrency=1 if strategy == "round_robin" else 6))
                counts = dict(Counter(r["pod"] for r in replies))
                report["strategies"][strategy] = {"distribution": counts, "responses": replies}
                check(strategy + " actual direct pod responses", all(r["status"] == 200 and r["pod"] == r["identity"] and r["strategy"] == strategy for r in replies))
                check(strategy + " distributes requests across ready pods", len(counts) == original_count, counts)
                if strategy == "round_robin":
                    check("round robin distribution differs by at most one", max(counts.values()) - min(counts.values()) <= 1)
                    concurrent = asyncio.run(batch("/work?delay_ms=40&cpu_ms=3", 48, concurrency=8))
                    report["concurrentRoundRobin"] = {"distribution": dict(Counter(r["pod"] for r in concurrent)), "responses": concurrent}
                    check("round robin handles concurrent work with capacity guards", all(r["status"] == 200 and r["pod"] == r["identity"] for r in concurrent))

            # Hold one real backend request while proving least-active selection.
            client.put("/admin/strategy", json={"strategy": "least_connections"}).raise_for_status()
            async def least_active():
                async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=8, headers=headers) as a:
                    pending = asyncio.create_task(a.get("/work?delay_ms=1500"))
                    await asyncio.sleep(.2)
                    data = (await a.get("/admin/state")).json()
                    busy = next(b["name"] for b in data["backends"] if b["active"] > 0)
                    fast = await a.get("/identity")
                    held = await pending
                    return busy, fast.headers.get("x-cloudops-backend-pod"), held.status_code
            busy, selected, status = asyncio.run(least_active())
            check("least connections avoids a genuinely busy backend", selected != busy and status == 200, {"busy": busy, "selected": selected})

            client.put("/admin/strategy", json={"strategy": "round_robin"}).raise_for_status()
            slow = client.get("/work?delay_ms=1000").headers["x-cloudops-backend-pod"]
            fast = client.get("/identity").headers["x-cloudops-backend-pod"]
            client.put("/admin/strategy", json={"strategy": "adaptive"}).raise_for_status()
            state_before = state()
            reply = client.get("/identity")
            last = state()["recent_selections"][-1]
            check("adaptive selection exposes measured explainable components", reply.status_code == 200 and "effective_active" in last["score"] and "latency_prior_used" in last["score"])
            expected = min((b for b in state_before["backends"] if b["eligible"]), key=lambda b: b["score_components"]["score"])["name"]
            check("adaptive follows lower actual measured workload score", reply.headers["x-cloudops-backend-pod"] == expected and slow != fast,
                  {"slow_observation": slow, "fast_observation": fast, "lowest_score": expected, "selected": reply.headers["x-cloudops-backend-pod"]})
            report["adaptiveState"] = state_before

            # Existing deployment scales without rebuilding it; new replicas must route.
            replicas(3)
            manage.kube("rollout", "status", "deployment/cloudops-sample", "-n", "cloudops", "--timeout=90s", timeout=120)
            expanded = wait_count(3)
            client.put("/admin/strategy", json={"strategy": "round_robin"}).raise_for_status()
            replies = asyncio.run(batch("/identity", 18, 3))
            check("new replica discovered and actually receives traffic", len({r["pod"] for r in replies}) == 3)
            report["expandedBackends"] = [{"name": b["name"], "uid": b["uid"], "ip": b["ip"]} for b in expanded["backends"]]

            pod_spec = json.loads(json.dumps(original["spec"]["template"]["spec"]))
            pod_spec["containers"][0]["readinessProbe"]["httpGet"]["path"] = "/health/not-ready"
            apply_object({"apiVersion": "v1", "kind": "Pod", "metadata": {"name": canary, "namespace": "cloudops", "labels": {"app": "cloudops-sample", "cloudops.io/test": "phase4"}}, "spec": pod_spec})
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                pod = json.loads(manage.kube("get", "pod", canary, "-n", "cloudops", "-o", "json", quiet=True))
                if pod["status"].get("phase") == "Running":
                    break
                time.sleep(1)
            time.sleep(4)
            data = state()
            replies = asyncio.run(batch("/identity", 24, 4))
            check("real unready canary excluded from discovery and traffic", canary not in [b["name"] for b in data["backends"]]
                  and all(r["pod"] != canary and r["status"] == 200 for r in replies))
            manage.kube("delete", "pod", canary, "-n", "cloudops", "--wait=true", "--timeout=30s")
            replicas(original_count)
            manage.kube("rollout", "status", "deployment/cloudops-sample", "-n", "cloudops", "--timeout=90s", timeout=120)
            wait_count(original_count)
            check("removed/terminating replica no longer routed", len({r["pod"] for r in asyncio.run(batch("/identity", 18, 3))}) == original_count)
            client.put("/admin/strategy", json={"strategy": "adaptive"}).raise_for_status()
            # Poll real Prometheus ingestion; this is not a generated fixture.
            deadline = time.monotonic() + 80
            with httpx.Client(base_url=prometheus_url, trust_env=False, timeout=5) as prometheus:
                while time.monotonic() < deadline:
                    targets = prometheus.get("/api/v1/targets").json()["data"]["activeTargets"]
                    router_targets = [t for t in targets if t["labels"].get("job") == "cloudops-router"]
                    query = prometheus.get("/api/v1/query", params={"query": 'sum(cloudops_proxy_requests_total)'}).json()
                    if router_targets and all(t["health"] == "up" for t in router_targets) and query.get("data", {}).get("result"):
                        break
                    time.sleep(2)
                check("router real metrics scraped by Prometheus", bool(router_targets) and router_targets[0]["health"] == "up" and float(query["data"]["result"][0]["value"][1]) > 100)
            report["finalState"] = state()
            report["passed"] = True
    except Exception as error:
        report["error"] = str(error)
        raise
    finally:
        manage.kube("delete", "pod", canary, "-n", "cloudops", "--ignore-not-found", "--wait=false")
        replicas(original_count)
        (Path(output_path) if output_path else ROOT / "evidence/phase4-verification.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
        print(json.dumps({"passed": report["passed"], "checks": report["checks"], "error": report.get("error")}, indent=2))


if __name__ == "__main__":
    main()
