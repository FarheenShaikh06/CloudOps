"""Actual bounded CloudOps fault tests. Restores disabled fault controls in finally."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import secrets
import subprocess
import sys
import time

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import manage
from scripts.runtime_support import admin_token, tunnel, apply_object
from scripts.controlled_traffic import Traffic


def kube_json(*args):
    return json.loads(manage.kube(*args, "-o", "json", quiet=True))


def patch_env(env):
    manage.kube("patch", "deployment", "cloudops-sample", "-n", "cloudops", "--type=json", "-p",
        json.dumps([{"op": "replace", "path": "/spec/template/spec/containers/0/env", "value": env}]), quiet=True)
    manage.kube("rollout", "status", "deployment/cloudops-sample", "-n", "cloudops", "--timeout=150s", timeout=180)


@contextmanager
def fault_controls():
    manage.require_owner()
    dep = kube_json("get", "deployment", "cloudops-sample", "-n", "cloudops")
    original = dep["spec"]["template"]["spec"]["containers"][0]["env"]
    (ROOT/"work/phase6-original-env.json").write_text(json.dumps(original))
    token = secrets.token_urlsafe(32)
    apply_object({"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "cloudops-test-controls", "namespace": "cloudops"}, "stringData": {"token": token}})
    env = [v for v in original if v["name"] not in {"CLOUDOPS_TESTING_ENABLED", "CLOUDOPS_TEST_TOKEN"}]
    env += [{"name": "CLOUDOPS_TESTING_ENABLED", "value": "true"}, {"name": "CLOUDOPS_TEST_TOKEN", "valueFrom": {"secretKeyRef": {"name": "cloudops-test-controls", "key": "token"}}}]
    try:
        patch_env(env)
        yield token
    finally:
        patch_env(original)
        manage.kube("delete", "secret", "cloudops-test-controls", "-n", "cloudops", "--ignore-not-found", quiet=True)


def main(resume=False):
    report = {"observedAt": datetime.now(timezone.utc).isoformat(), "passed": False, "checks": [], "cases": {}}
    output = ROOT/"evidence/phase6-verification.json"
    if resume:
        prior = json.loads(output.read_text())
        required = {"single_crash", "unresponsive", "unhealthy_readiness", "cpu_pressure", "memory_pressure", "denied_then_expired"}
        if not required.issubset(prior["cases"]) or not all(c["passed"] for c in prior["checks"]):
            raise RuntimeError("Resume requires the earlier real scenario gates to have passed")
        report = prior
        report["segments"] = [{"started_at": prior["observedAt"], "passed_checks": len(prior["checks"]), "harness_error": prior.pop("error", None)},
            {"started_at": datetime.now(timezone.utc).isoformat(), "scope": "Repeated failure and persistent history after harness correction"}]
    traffic = None
    process = None
    headers = {"X-CloudOps-Token": admin_token()}
    original_role = kube_json("get", "role", "cloudops-manager-recovery", "-n", "cloudops")

    def save():
        output.write_text(json.dumps(report, indent=2, allow_nan=False)+"\n")

    def check(name, value, detail=None):
        if not resume or not any(c["name"] == name for c in report["checks"]):
            report["checks"].append({"name": name, "passed": bool(value), "detail": detail})
        save()
        print(f"{'PASS' if value else 'FAIL'}: {name}", flush=True)
        if not value:
            raise RuntimeError(name)

    def wait(fn, timeout=120, description="condition"):
        deadline = time.monotonic()+timeout
        while time.monotonic() < deadline:
            result = fn()
            if result:
                return result
            time.sleep(2)
        raise RuntimeError("Timed out: "+description)

    def pods():
        return kube_json("get", "pods", "-n", "cloudops", "-l", "app=cloudops-sample")["items"]

    def healthy_pod():
        from cloudops.manager.recovery import ready, seconds
        return next((p for p in pods() if ready(p) and time.time()-seconds(p["metadata"]["creationTimestamp"]) > 17), None)

    def inject(pod, token, mode):
        with tunnel("pod/"+pod["metadata"]["name"], namespace="cloudops", port=18110, remote=8000) as url:
            response = httpx.post(url+"/testing/failure", json={"mode": mode, "duration_seconds": 30},
                headers={"X-CloudOps-Test-Token": token}, trust_env=False, timeout=5)
            response.raise_for_status()
            return url, response.json()

    try:
        with tunnel("service/cloudops-manager", port=18082, remote=8081) as manager_url, tunnel() as router_url:
            with httpx.Client(base_url=manager_url, headers=headers, trust_env=False, timeout=150) as client, \
                 httpx.Client(base_url=router_url, headers=headers, trust_env=False, timeout=10) as router:
                def state():
                    reply = client.get("/admin/state", params={"limit": 500})
                    reply.raise_for_status()
                    return reply.json()

                def mode(name="fixed", **kw):
                    reply = client.put("/admin/scaling", json={"mode": name, "fixed_replicas": 2, "scale_up_cooldown": 10,
                        "scale_down_cooldown": 15, "stabilization_seconds": 20, **kw})
                    reply.raise_for_status()

                def baseline():
                    dep = kube_json("get", "deployment", "cloudops-sample", "-n", "cloudops")
                    return dep.get("status", {}).get("readyReplicas") == dep["spec"]["replicas"] and len([b for b in router.get("/admin/state").json()["backends"] if b["eligible"]]) == dep["spec"]["replicas"]

                def incident(uid, kinds=None, status=None, after=0):
                    return next((i for i in state()["incidents"] if i["id"] > after and i["data"]["pod_uid"] == uid
                        and (not kinds or i["data"]["type"] in kinds) and (not status or i["status"] == status)), None)

                def resolved(pod, kinds, after, label, timeout=120):
                    record = wait(lambda: incident(pod["metadata"]["uid"], kinds, "resolved", after), timeout, label+" verified recovery")
                    report["cases"][label] = record
                    check(label+" detected, diagnosed, verified and persisted", record["data"]["recovery_seconds"] is not None)
                    return record

                mode()
                client.put("/admin/healing", json={"enabled": True}).raise_for_status()
                check("unauthenticated healing control denied", httpx.put(manager_url+"/admin/healing", json={"enabled": False}, trust_env=False).status_code == 403)
                for namespace in ("cloudops-management", "default"):
                    result = subprocess.run([*manage.KUBE, "auth", "can-i", "delete", "pods", "-n", namespace,
                        "--as", "system:serviceaccount:cloudops-management:cloudops-manager"], capture_output=True, text=True, timeout=30)
                    check("recovery cannot delete pods in "+namespace, result.stdout.strip() == "no")
                with fault_controls() as token:
                    wait(baseline, description="fault overlay healthy")
                    time.sleep(18)
                    if not resume:
                        pod = wait(healthy_pod)
                        before = max([i["id"] for i in state()["incidents"]], default=0)
                        inject(pod, token, "crash")
                        crash = resolved(pod, {"container_crash", "unresponsive"}, before, "single_crash")
                        check("single crash observed as native recovery without custom deletion", not crash["data"].get("action_id") and crash["data"]["recovery_actor"] == "kubernetes_native_restart_or_replacement")

                        pod = wait(healthy_pod)
                        before = max([i["id"] for i in state()["incidents"]], default=0)
                        with tunnel("pod/"+pod["metadata"]["name"], namespace="cloudops", port=18110, remote=8000) as url:
                            httpx.post(url+"/testing/failure", json={"mode": "unresponsive", "duration_seconds": 30}, headers={"X-CloudOps-Test-Token": token}, trust_env=False).raise_for_status()
                            timed_out = False
                            try:
                                httpx.get(url+"/work", trust_env=False, timeout=2)
                            except httpx.TimeoutException:
                                timed_out = True
                            check("unresponsive workload actually times out", timed_out)
                            check("unresponsive liveness returns failure", httpx.get(url+"/health/live", trust_env=False).status_code == 503)
                        wait(lambda: not any(b["name"] == pod["metadata"]["name"] and b["eligible"] for b in router.get("/admin/state").json()["backends"]), 20, "failed backend exclusion")
                        check("router excludes failed pod and healthy backend still serves", router.get("/identity").status_code == 200)
                        hung = resolved(pod, {"unresponsive", "repeated_failure"}, before, "unresponsive")
                        check("kubelet liveness recovery is attributed to Kubernetes", not hung["data"].get("action_id"))

                        pod = wait(healthy_pod)
                        before = max([i["id"] for i in state()["incidents"]], default=0)
                        inject(pod, token, "unhealthy")
                        unhealthy = resolved(pod, {"unready"}, before, "unhealthy_readiness")
                        check("persistent readiness failure receives verified custom remediation", unhealthy["data"].get("action_id") and unhealthy["data"]["recovery_actor"] == "cloudops_requested_deletion_then_kubernetes_replacement")

                        # Two fresh 15-second resource observations are required; no generated metric samples.
                        mode("custom", rps_per_pod=100)
                        pod = wait(healthy_pod)
                        before = max([i["id"] for i in state()["incidents"]], default=0)
                        with tunnel("pod/"+pod["metadata"]["name"], namespace="cloudops", port=18110, remote=8000) as url:
                            traffic = Traffic(url, concurrency=4, path="/work?cpu_ms=250", maximum_seconds=100).start()
                            pressure = wait(lambda: incident(pod["metadata"]["uid"], {"cpu_pressure"}, after=before), 90, "actual sustained CPU pressure")
                            report["cpuTraffic"] = traffic.stop()
                            traffic = None
                        cpu = resolved(pod, {"cpu_pressure"}, before, "cpu_pressure", 120)
                        check("CPU pressure coordinates with custom scaler", bool(cpu["data"].get("coordination")) and cpu["data"]["evidence"]["fraction_of_limit"] >= .8)
                        mode()
                        wait(baseline)

                        pod = wait(healthy_pod)
                        before = max([i["id"] for i in state()["incidents"]], default=0)
                        allocation = "import time; b=bytearray(64*1024*1024); b[::4096]=b'x'*len(b[::4096]); time.sleep(65)"
                        process = subprocess.Popen([*manage.KUBE, "exec", "-n", "cloudops", pod["metadata"]["name"], "--", "python", "-c", allocation], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        memory = wait(lambda: incident(pod["metadata"]["uid"], {"memory_pressure"}, after=before), 60, "actual sustained memory pressure")
                        process.wait(timeout=80)
                        process = None
                        mem = resolved(pod, {"memory_pressure"}, before, "memory_pressure", 120)
                        check("memory pressure preserves fixed scaling ownership", mem["data"].get("coordination", {}).get("outcome") == "fixed_policy_preserved_no_forced_scale")

                        # Exercise a real failed API action, then restore the least-privilege role.
                        rules = [r for r in original_role["rules"] if r.get("resources") != ["pods"]]
                        manage.kube("patch", "role", "cloudops-manager-recovery", "-n", "cloudops", "--type=merge", "-p", json.dumps({"rules": rules}), quiet=True)
                        pod = wait(healthy_pod)
                        before = max([i["id"] for i in state()["incidents"]], default=0)
                        inject(pod, token, "unhealthy")
                        failed = wait(lambda: next((a for a in state()["actions"] if a["incident_id"] > before and a["outcome"] == "failed" and a["payload"].get("error", "").endswith("HTTP 403")), None), 45, "real denied remediation")
                        report["deniedAction"] = failed
                        check("failed remediation is recorded without claiming success", failed["outcome"] == "failed")
                        unresolved = incident(pod["metadata"]["uid"], {"unready"}, after=before)
                        report["unresolvedAfterDeniedAction"] = unresolved
                        check("failed attempt leaves an unresolved incident until health is verified", unresolved and unresolved["status"] != "resolved")
                        manage.kube("patch", "role", "cloudops-manager-recovery", "-n", "cloudops", "--type=merge", "-p", json.dumps({"rules": original_role["rules"]}), quiet=True)
                        denied = resolved(pod, {"unready"}, before, "denied_then_expired")
                        check("native expiry recovery does not relabel denied action as successful", not denied["data"].get("action_id"))

                    pod = wait(healthy_pod)
                    before = max([i["id"] for i in state()["incidents"]], default=0)
                    uid = pod["metadata"]["uid"]
                    repeated_states = []
                    for _ in range(4):
                        same = next((p for p in pods() if p["metadata"]["uid"] == uid), None)
                        if not same:
                            break
                        if incident(uid, {"repeated_failure"}, after=before):
                            break
                        from cloudops.manager.recovery import ready
                        def next_attempt():
                            if incident(uid, {"repeated_failure"}, after=before):
                                return "recovery_observed"
                            return next((p for p in pods() if p["metadata"]["uid"] == uid and ready(p)), None)
                        same = wait(next_attempt, 45, "same container ready or native backoff observed")
                        if same == "recovery_observed":
                            break
                        inject(same, token, "crash")
                        time.sleep(3)
                        same = next((p for p in pods() if p["metadata"]["uid"] == uid), None)
                        if same:
                            repeated_states.append(same["status"].get("containerStatuses", []))
                        if incident(uid, {"repeated_failure"}, after=before):
                            break
                    repeated = resolved(pod, {"repeated_failure"}, before, "repeated_failure", 150)
                    report["repeatedContainerStates"] = repeated_states
                    check("repeated failure includes actual CrashLoopBackOff or repeated exit evidence", "CrashLoopBackOff" in json.dumps(repeated["data"]) or repeated["data"]["last_evidence"]["restarts"] >= 3)
                    check("repeated failure recovery remains within action budget", len([a for a in state()["actions"] if a["incident_id"] == repeated["id"] and a["actor"] == "cloudops-healer"]) <= 2)
                    wait(baseline)
                    report["beforeRestart"] = state()
                mode()
                wait(baseline)
                report["finalBeforeRestart"] = state()
                check("no recovery collector errors at end of live tests", state()["recovery_error"] is None)
                manage.kube("rollout", "restart", "deployment/cloudops-manager", "-n", "cloudops-management", quiet=True)
                manage.kube("rollout", "status", "deployment/cloudops-manager", "-n", "cloudops-management", "--timeout=120s", timeout=150)
        with tunnel("service/cloudops-manager", port=18082, remote=8081) as url:
            after = httpx.get(url+"/admin/state", headers=headers, params={"limit": 500}, trust_env=False, timeout=15).json()
            ids = {i["id"] for i in after["incidents"]}
            check("incident and action histories survive manager replacement", all(i["id"] in ids for i in report["cases"].values()) and any(a["outcome"] == "failed" for a in after["actions"]))
            report["afterRestart"] = after
        report["passed"] = True
    except Exception as error:
        report["error"] = str(error)
        raise
    finally:
        if traffic:
            report["stoppedTraffic"] = traffic.stop()
        if process:
            process.wait(timeout=80)  # Bounded child exits itself; no unrelated process kill.
        manage.kube("patch", "role", "cloudops-manager-recovery", "-n", "cloudops", "--type=merge", "-p", json.dumps({"rules": original_role["rules"]}), quiet=True)
        try:
            with tunnel("service/cloudops-manager", port=18082, remote=8081) as url:
                response = httpx.put(url+"/admin/scaling", headers=headers, json={"mode": "fixed", "fixed_replicas": 2}, trust_env=False, timeout=150)
                report["cleanupFixedStatus"] = response.status_code
        except Exception as error:
            report["cleanupError"] = str(error)
        save()
        print(json.dumps({"passed": report["passed"], "checks": len(report["checks"]), "error": report.get("error")}), flush=True)


if __name__ == "__main__":
    main(resume="--resume" in sys.argv)
