"""Phase 3 live acceptance and bounded real per-pod traffic; no core mutations."""
import concurrent.futures
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import threading
import time

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import manage
from cloudops.monitoring import KubernetesAPI, InfrastructureMonitor, PrometheusClient


@contextmanager
def forward(resource, namespace, port, remote):
    process = subprocess.Popen([*manage.KUBE, "port-forward", "-n", namespace, resource, f"{port}:{remote}", "--address", "127.0.0.1"],
                               cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        with httpx.Client(trust_env=False, timeout=2) as client:
            deadline = time.monotonic() + 30
            while True:
                if process.poll() is not None:
                    raise RuntimeError(f"Project tunnel failed on port {port}; check for a conflict")
                try:
                    if client.get(f"http://127.0.0.1:{port}/-/ready" if remote == 9090 else f"http://127.0.0.1:{port}/health/ready").status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                if time.monotonic() > deadline:
                    raise RuntimeError("Tunnel readiness timeout")
                time.sleep(.5)
        yield f"http://127.0.0.1:{port}"
    finally:
        process.terminate()
        process.wait(timeout=10)


def values(result):
    return {item["labels"].get("pod", item["labels"].get("node")): item["value"] for item in result["samples"]}


def main(output_path=None):
    manage.require_owner()
    report = {"observedAt": datetime.now(timezone.utc).isoformat(), "checks": [], "passed": False,
              "scope": "Functional integration, not a performance benchmark; no cluster/app replacement"}

    def check(name, passed, detail=None):
        report["checks"].append({"name": name, "passed": bool(passed), "detail": detail})
        if not passed:
            raise RuntimeError("Phase 3 verification failed: " + name)

    try:
        baseline = json.loads((ROOT / "work/phase3-baseline.json").read_text())
        api = KubernetesAPI.from_kubeconfig(manage.KUBECONFIG)
        monitor = InfrastructureMonitor(api)
        with ExitStack() as stack:
            stack.callback(api.close)
            prometheus_url = stack.enter_context(forward("service/prometheus", "cloudops-monitoring", 18091, 9090))
            prom = PrometheusClient(prometheus_url)
            stack.callback(prom.close)
            pod_names = [p["metadata"]["name"] for p in baseline["pods"]]
            clients = {}
            for index, name in enumerate(pod_names):
                endpoint = stack.enter_context(forward("pod/" + name, "cloudops", 18100 + index, 8000))
                client = stack.enter_context(httpx.Client(base_url=endpoint, trust_env=False, timeout=5))
                clients[name] = client
                check("per-pod identity " + name, client.get("/identity").json()["instance"] == name)
                check("bounded application work " + name, client.get("/work?delay_ms=20&cpu_ms=5").json()["iterations"] > 0)
                check("real rejected request " + name, client.get("/work?cpu_ms=9999").status_code == 422)
                check("failure simulation stays disabled " + name, client.post("/testing/failure", json={"mode": "crash"}).status_code == 403)
            # Poll real metrics until both scrape and Metrics API have sufficient samples.
            deadline = time.monotonic() + 180
            while True:
                infrastructure = monitor.snapshot()
                targets = prom.targets()
                app_targets = [t for t in targets if t["labels"].get("job") == "cloudops-app"]
                node_targets = [t for t in targets if t["labels"].get("job") == "kubelet-resource"]
                resources = prom.resources()
                if infrastructure["complete"] and len(app_targets) == 2 and len(node_targets) == 3 and all(
                    t["health"] == "up" for t in targets) and all(r["available"] for r in resources.values()):
                    break
                if time.monotonic() > deadline:
                    report.update(targets=targets, infrastructure=infrastructure, resources=resources)
                    raise RuntimeError("Metrics targets/API did not become fully healthy")
                time.sleep(3)
            base_targets = [t for t in targets if t["labels"].get("job") in {"cloudops-app", "kubelet-resource", "prometheus"}]
            check("all required Prometheus targets healthy", len(base_targets) == 6 and all(t["health"] == "up" for t in targets),
                  [{"job": t["labels"]["job"], "pod": t["labels"].get("pod"), "node": t["labels"].get("node"), "health": t["health"]} for t in targets])
            check("Metrics Server supplies all node and pod resource values", len(infrastructure["nodes"]) == 3 and len(infrastructure["pods"]) == 2 and infrastructure["complete"])
            check("Prometheus node and per-pod CPU/memory available", all(r["available"] for r in resources.values()))
            check("three Ready nodes without resource pressure", all(n["ready"] and all(n["conditions"].get(c) == "False" for c in ["MemoryPressure", "DiskPressure", "PIDPressure"]) for n in infrastructure["nodes"]))
            check("deployment still desired/current/ready two", all(infrastructure["deployment"][field] == 2 for field in ["desired", "current", "ready", "available"]))
            before = prom.application()
            # Seed counters must be actually scraped, not invented as zero.
            time.sleep(6)
            before = prom.application()
            check("individual pods discoverable in Prometheus", set(values(before["requests_total"])) == set(pod_names))
            traffic = {name: {"success": 0, "rejected_422": 0, "transport_error": 0} for name in pod_names}
            lock = threading.Lock()
            stop = time.monotonic() + 25

            def worker(name):
                count = 0
                while time.monotonic() < stop:
                    count += 1
                    path = "/work?cpu_ms=9999" if count % 10 == 0 else "/work?delay_ms=400&cpu_ms=10"
                    try:
                        response = clients[name].get(path)
                        key = "success" if response.status_code == 200 else "rejected_422" if response.status_code == 422 else "transport_error"
                    except httpx.HTTPError:
                        key = "transport_error"
                    with lock:
                        traffic[name][key] += 1

            with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
                jobs = [pool.submit(worker, pod_names[0]), pool.submit(worker, pod_names[0]), pool.submit(worker, pod_names[1])]
                time.sleep(12)
                during = prom.application()
                report["duringTraffic"] = during
                for job in jobs:
                    job.result()
            time.sleep(7)
            after, infrastructure = prom.application(), monitor.snapshot()
            for name in pod_names:
                check("controlled traffic completed " + name, traffic[name]["success"] > 0 and traffic[name]["rejected_422"] > 0 and traffic[name]["transport_error"] == 0, traffic[name])
                check("request counter rose " + name, values(after["requests_total"])[name] > values(before["requests_total"])[name])
                check("success/failure counters respond " + name, values(after["successful_requests_total"])[name] > values(before["successful_requests_total"])[name]
                      and values(after["failed_requests_total"])[name] > values(before["failed_requests_total"])[name])
                check("nonzero measured request rate " + name, values(after["requests_per_second"])[name] > 0)
                check("derived incoming request rate responds " + name, values(after["incoming_requests_per_second"])[name] > 0)
                check("arrival observations include in-flight requests " + name,
                      values(during["incoming_requests_total_observed"])[name] > values(during["requests_total"])[name])
                check("real mean and p95 latency " + name, values(after["average_latency_seconds"])[name] > .05
                      and values(after["p95_latency_seconds"])[name] > .1)
                check("active requests observed " + name, values(after["active_requests_peak_1m"])[name] >= 1)
            check("per-pod request distribution retrieved", set(values(after["requests_total"])) == set(pod_names))
            check("missing Prometheus series is unavailable", not prom.query("cloudops_nonexistent_metric").available)
            old = prom.query("up", at=time.time() - 60, max_age=30)
            check("old Prometheus samples are unavailable", not old.available and old.reason == "stale_or_future")
            # Same node UID, application pod UID/restarts, deployment generation: no recreation.
            check("original node identities preserved", {n["name"]: n["uid"] for n in infrastructure["nodes"]} == {n["metadata"]["name"]: n["metadata"]["uid"] for n in baseline["nodes"]})
            check("original sample pod identities preserved", {p["name"]: p["uid"] for p in infrastructure["pods"]} == {p["metadata"]["name"]: p["metadata"]["uid"] for p in baseline["pods"]})
            baseline_restarts = {p["metadata"]["name"]: sum(c.get("restartCount", 0) for c in p.get("status", {}).get("containerStatuses", [])) for p in baseline["pods"]}
            check("sample pods did not restart during verification", all(p["restart_count"] == baseline_restarts[p["name"]] and p["ready"] for p in infrastructure["pods"]))
            check("worker placement unchanged", {p["node"] for p in infrastructure["pods"]} == {"cloudops-worker", "cloudops-worker2"})
            check("sample deployment generation unchanged", infrastructure["deployment"]["generation"] == baseline["deployment"]["metadata"]["generation"])
            service = manage.kube("exec", "-n", "cloudops", pod_names[0], "--", "python", "-c",
                "import urllib.request; print(urllib.request.urlopen('http://cloudops-sample.cloudops.svc:8000/health/ready',timeout=5).status)", quiet=True)
            check("Phase 2 Service DNS/access preserved", service.strip() == "200")
            api_service = json.loads(manage.kube("get", "apiservice", "v1beta1.metrics.k8s.io", "-o", "json", quiet=True))
            check("aggregated Metrics API verifies its serving CA", bool(api_service["spec"].get("caBundle")) and not api_service["spec"].get("insecureSkipTLSVerify", False))
            report.update(beforeTraffic=before, afterTraffic=after, controlledTraffic=traffic, infrastructure=infrastructure,
                          prometheusResources=prom.resources(), targets=[{"labels": t["labels"], "health": t["health"], "lastError": t["lastError"]} for t in prom.targets()])
            report["passed"] = True
    except Exception as error:
        report["error"] = str(error)
        raise
    finally:
        (output_path or ROOT / "evidence/phase3-verification.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
        print(json.dumps({"passed": report["passed"], "checks": report["checks"], "error": report.get("error")}, indent=2), flush=True)


if __name__ == "__main__":
    main()
