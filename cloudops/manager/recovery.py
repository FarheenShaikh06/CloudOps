"""Observable diagnosis, native recovery observation and UID-guarded remediation."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import ipaddress
import time

import httpx

from cloudops.monitoring.kubernetes import resource_sample, quantity
from .store import utcnow
from .advanced import Advanced,retain_specific_diagnosis,template_digest

BASE = "/api/v1/namespaces/cloudops"
DEP = "/apis/apps/v1/namespaces/cloudops/deployments/cloudops-sample"
RS = "/apis/apps/v1/namespaces/cloudops/replicasets"


def seconds(value):
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError, AttributeError):
        return None


def controlled_by(obj, kind, uid):
    return any(o.get("controller") is True and o.get("kind") == kind and o.get("uid") == uid
               for o in obj.get("metadata", {}).get("ownerReferences", []))


def verified_recovery_actor(data,pod,jobs=()):
    """Attribute only observed actions, replacement, restart or bounded expiry."""
    if data.get('rollback_action_id'):return 'cloudops_rollback_then_kubernetes_rollout'
    if data.get('action_id'):return 'cloudops_requested_deletion_then_kubernetes_replacement'
    if pod is None and data.get('affected_kind')!='Deployment':return 'kubernetes_native_restart_or_replacement'
    if pod:
        statuses=pod.get('status',{}).get('containerStatuses',[])
        restarts=sum(c.get('restartCount',0) for c in statuses)
        before=data.get('evidence',{}).get('restarts',restarts)
        onset=seconds(data.get('onset_at')) or seconds(data.get('detected_at')) or time.time()
        recent=any((seconds(c.get('lastState',{}).get('terminated',{}).get('finishedAt')) or 0)>=onset for c in statuses)
        if restarts>before or recent:return 'kubernetes_native_restart_or_replacement'
        for job in jobs:
            if job.get('kind')=='fault' and job.get('pod_uid')==data.get('pod_uid') and job.get('status')=='applied' and job.get('mode') in {'unhealthy','unresponsive'}:
                applied=seconds(job.get('applied_at'))
                if applied and applied<=onset+5 and time.time()>=applied+job.get('duration_seconds',30):return 'workload_fault_expiry_observed'
    return 'workload_cleared_observed'


def owned_pods(deployment, replicasets, pods):
    owners = {r["metadata"]["uid"] for r in replicasets if controlled_by(r, "Deployment", deployment["metadata"]["uid"])}
    return [p for p in pods if p["metadata"].get("labels", {}).get("app") == "cloudops-sample"
            and any(controlled_by(p, "ReplicaSet", uid) for uid in owners)]


def ready(pod):
    return pod.get("status", {}).get("phase") == "Running" and not pod["metadata"].get("deletionTimestamp") and any(
        c["type"] == "Ready" and c["status"] == "True" for c in pod.get("status", {}).get("conditions", []))


def workload_recovered(deployment, pods, router):
    desired = deployment["spec"]["replicas"]
    status = deployment.get("status", {})
    names = {p["metadata"]["name"] for p in pods if ready(p)}
    routed = {b["name"] for b in router["backends"] if b["eligible"]}
    return (len(names) == desired and names == routed and router["discovery_age_seconds"] <= 6
        and status.get("observedGeneration", 0) >= deployment["metadata"].get("generation", 1)
        and status.get("updatedReplicas", 0) == desired and status.get("replicas", 0) == desired
        and status.get("availableReplicas", 0) == desired)


def diagnose(pod, probe, previous, now):
    containers = pod.get("status", {}).get("containerStatuses", [])
    restarts = sum(c.get("restartCount", 0) for c in containers)
    waiting = [c.get("state", {}).get("waiting", {}).get("reason") for c in containers]
    terms = [c.get("lastState", {}).get("terminated", {}) for c in containers]
    recent = [t for t in terms if seconds(t.get("finishedAt")) and now-seconds(t["finishedAt"]) < 120]
    transitions = [c.get("lastTransitionTime") for c in pod.get("status", {}).get("conditions", []) if c["type"] == "Ready" and c["status"] != "True"]
    evidence = {"ready": ready(pod), "restarts": restarts, "waiting": waiting, "last_termination": recent,
                "probe": probe, "phase": pod.get("status", {}).get("phase"), "ready_transition": transitions}
    configuration_errors={"ErrImageNeverPull","ImagePullBackOff","ErrImagePull","CreateContainerConfigError","InvalidImageName","RunContainerError"}
    if configuration_errors.intersection(waiting):
        return "configuration_failure", "Kubernetes container configuration failure: "+", ".join(sorted(configuration_errors.intersection(waiting))), evidence, transitions[-1] if transitions else None
    if "CrashLoopBackOff" in waiting or (recent and restarts >= 3 and restarts > previous.get("restarts", 0)):
        return "repeated_failure", "Kubelet reports repeated container failures/backoff", evidence, recent[-1].get("finishedAt") if recent else None
    if recent and restarts > previous.get("restarts", 0):
        return "container_crash", "Container termination observed; native restart policy is active", evidence, recent[-1]["finishedAt"]
    if not ready(pod) and not pod["metadata"].get("deletionTimestamp"):
        onset = transitions[-1] if transitions else None
        if probe.get("live") != 200 and probe.get("ready") != 200:
            return "unresponsive", "Readiness and liveness requests failed; observe kubelet first", evidence, onset
        return "unready", "Readiness failed while application liveness may remain healthy", evidence, onset
    return None, None, evidence, None


def budget_allowed(actions, now, incident_id, policy=None):
    recent = [a for a in actions if a["actor"] == "cloudops-healer" and a["action"] == "delete_unhealthy_pod"]
    own = [a for a in recent if a["incident_id"] == incident_id]
    if len(own) >= getattr(policy,"heal_attempts_per_incident",2):
        return False, f"Per-incident {getattr(policy,'heal_attempts_per_incident',2)}-attempt budget exhausted"
    if len([a for a in recent if now-(seconds(a["created_at"]) or 0) < 600]) >= getattr(policy,"heal_attempts_per_deployment",4):
        return False, f"Deployment {getattr(policy,'heal_attempts_per_deployment',4)}-attempt/ten-minute budget exhausted"
    if recent and now-max(seconds(a["created_at"]) or 0 for a in recent) < getattr(policy,"heal_cooldown_seconds",30):
        return False, "Deployment recovery cooldown"
    if own and now-max(seconds(a["created_at"]) or 0 for a in own) < 60:
        return False, "Failed-action retry backoff"
    return True, None


class Recovery:
    def __init__(self, engine):
        self.e = engine
        self.http = httpx.Client(trust_env=False, timeout=1.5, limits=httpx.Limits(max_connections=8))
        self.error = None
        self.last_prune = 0
        self.advanced = Advanced(engine)

    def probe(self, pod):
        ip = pod.get("status", {}).get("podIP")
        if not ip or not ipaddress.ip_address(ip).is_private:
            return {"live": None, "ready": None}
        result = {}
        for key in ("live", "ready"):
            try:
                result[key] = self.http.get(f"http://{ip}:8000/health/{key}").status_code
            except httpx.HTTPError:
                result[key] = None
        return result

    def collect(self):
        api = self.e.api
        dep = api.get(DEP)
        pods = owned_pods(dep, api.get(RS)["items"], api.get(BASE+"/pods")["items"])
        events = api.get(BASE+"/events")["items"]
        try:
            metrics = api.get("/apis/metrics.k8s.io/v1beta1/namespaces/cloudops/pods")["items"]
        except Exception:
            metrics = []  # Missing resource samples never count as recovery.
        with ThreadPoolExecutor(max_workers=4) as pool:
            probes = dict(zip((p["metadata"]["uid"] for p in pods), pool.map(self.probe, pods)))
        router = self.e.router.get("/admin/state")
        router.raise_for_status()
        return dep, pods, events, {p["metadata"]["name"]: resource_sample(p) for p in metrics}, probes, router.json()

    def open(self, correlation, kind, cause, pod, evidence, onset=None):
        instant = seconds(onset)
        data = {"type": kind, "severity": "warning" if "pressure" in kind else "error", "pod": pod["metadata"]["name"],
            "pod_uid": pod["metadata"]["uid"], "deployment": "cloudops-sample", "deployment_uid": self.deployment_uid,
            "detected_at": utcnow(), "onset_at": onset, "detection_seconds": max(0, time.time()-instant) if instant else None,
            "probable_cause": cause, "evidence": evidence, "last_evidence": evidence, "action": "observe_native_or_workload_recovery",
            "actor": "observer", "healthy_observations": 0, "recovered_at": None, "recovery_seconds": None}
        data["affected_kind"] = pod.get("kind", "Pod")
        if data["affected_kind"] == "Deployment":
            data["pod"] = None
        identifier, created = self.e.store.incident(correlation, data)
        if created:
            self.e.store.event("incident_detected", {"id": identifier, "type": kind, "pod": data["pod"]})
        return identifier

    async def delete(self, incident, pod):
        e, data = self.e, incident["data"]
        if e.lock.locked():
            return
        async with e.lock:
            if not e.owns() or e.store.get("transitioning", False) or not e.store.get("healing_enabled", True):
                return
            allowed, why = budget_allowed(e.store.history("actions", 500), time.time(), incident["id"],self.advanced.policy)
            if not allowed:
                data["suppressed_reason"] = why
                e.store.update_incident(incident["id"], data, incident["status"])
                return
            # Re-read owner chain, readiness and UID under the action lock.
            dep, pods, _, _, probes, _ = await asyncio.to_thread(self.collect)
            candidate = next((p for p in pods if p["metadata"]["uid"] == pod["metadata"]["uid"]), None)
            if not candidate or dep["metadata"]["uid"] != data["deployment_uid"] or ready(candidate) or candidate["metadata"].get("deletionTimestamp"):
                return
            if probes[data["pod_uid"]] == {"live": 200, "ready": 200}:
                # The kubelet Ready condition may lag a newly healthy process.
                return
            identifier = e.store.action(incident["id"], "cloudops-healer", "delete_unhealthy_pod", "attempting",
                                        {"uid": data["pod_uid"], "reason": data["probable_cause"], "probe": probes[data["pod_uid"]]})
            try:
                if not e.owns():
                    raise RuntimeError("Lease expired before recovery write")
                await asyncio.to_thread(e.control.delete_pod, candidate)
                e.store.finish_action(identifier, "submitted_waiting_verification", {"uid": data["pod_uid"]})
                data.update(action="delete_unhealthy_pod", actor="cloudops-healer", action_id=identifier)
            except Exception as error:
                e.store.finish_action(identifier, "failed", {"error": str(error)})
                data["last_action_error"] = str(error)
            e.store.update_incident(incident["id"], data, incident["status"])

    async def pressure_action(self, incident):
        e, data = self.e, incident["data"]
        if data.get("coordination") or e.lock.locked():
            return
        async with e.lock:
            if not e.owns() or e.store.get("transitioning", False):
                return
            result = {"mode": e.policy.mode, "at": utcnow()}
            if e.policy.mode == "custom":
                inputs = await asyncio.to_thread(e.collect)
                current = inputs["current"]
                desired = min(current+1, e.policy.max_replicas, inputs["capacity_replicas"])
                if inputs["complete"] and desired > current and time.time()-e.store.get("last_scale_at", 0) >= e.policy.scale_up_cooldown:
                    try:
                        await e.scale(desired, "custom", "Recovery engine coordinated sustained resource pressure", inputs, "cloudops-pressure-coordinator")
                        result["outcome"] = "verified_scale_request"
                    except Exception as error:
                        result.update(outcome="failed_scale_request", error=str(error))
                else:
                    result["outcome"] = "observe_existing_scaler_capacity_or_cooldown"
            else:
                result["outcome"] = "observe_native_hpa" if e.policy.mode == "hpa" else "fixed_policy_preserved_no_forced_scale"
            data["coordination"] = result
            e.store.action(incident["id"], "cloudops-pressure-coordinator", "coordinate_scaling", result["outcome"], result)
            e.store.update_incident(incident["id"], data, incident["status"])

    async def cycle(self):
        dep, pods, events, metrics, probes, router = await asyncio.to_thread(self.collect)
        self.deployment_uid = dep["metadata"]["uid"]
        now = time.time()
        by_uid = {p["metadata"]["uid"]: p for p in pods}
        fresh_pressure = {}
        for pod in pods:
            meta = pod["metadata"]
            uid, name = meta["uid"], meta["name"]
            previous = self.e.store.get("pod:"+uid, {})
            kind, cause, evidence, onset = diagnose(pod, probes[uid], previous, now)
            evidence["events"] = [{"reason": v.get("reason"), "message": v.get("message", "")[:700],
                "lastTimestamp": v.get("lastTimestamp"), "count": v.get("count")} for v in events
                if v.get("involvedObject", {}).get("uid") == uid][-8:]
            age = now-(seconds(meta.get("creationTimestamp")) or now)
            if kind and (age >= 15 or kind in {"container_crash", "repeated_failure"}) and not meta.get("deletionTimestamp"):
                identifier = self.open("health:"+uid, kind, cause, pod, evidence, onset)
                item = next(i for i in self.e.store.active_incidents() if i["id"] == identifier)
                data = item["data"]
                data["last_evidence"] = evidence
                retain_specific_diagnosis(data,kind,cause,onset)
                self.e.store.update_incident(identifier, data, item["status"])
            sample = metrics.get(name, {})
            for resource in ("cpu", "memory"):
                limits = [c.get("resources", {}).get("limits", {}).get(resource) for c in pod["spec"]["containers"]]
                limit = sum(quantity(v, cpu=resource == "cpu") for v in limits) if all(limits) else None
                value = sample.get("cpu_cores" if resource == "cpu" else "memory_bytes")
                fraction = value/limit if sample.get("available") and limit else None
                field = "pressure_"+resource
                prior = previous.get(field, {})
                if not sample.get("available") or (seconds(sample.get("timestamp")) or 0)-(seconds(prior.get("timestamp")) or now) > 45:
                    prior = {}
                    previous.pop(field, None)
                if fraction is not None:
                    stamp = sample["timestamp"]
                    fresh_pressure[(uid, resource)] = (fraction, stamp)
                    if fraction >= .8:
                        since = prior.get("since", now)
                        count = prior.get("count", 0) + int(stamp != prior.get("timestamp"))
                        previous[field] = {"since": since, "count": count, "timestamp": stamp}
                        if count >= 2 and now-since >= 10:
                            self.open(field+":"+uid, resource+"_pressure", "Sustained actual usage at least 80% of pod limit", pod,
                                {"sample": sample, "fraction_of_limit": fraction, "limit": limit, "distinct_samples": count})
                    else:
                        previous.pop(field, None)
            previous.update(restarts=evidence["restarts"], last_seen=now)
            self.e.store.set("pod:"+uid, previous)
        eligible = [b for b in router["backends"] if b["eligible"]]
        full = workload_recovered(dep, pods, router)
        self.advanced.observe(dep,pods,probes,full)
        degraded = self.e.store.get("deployment_degraded_since")
        if full:
            self.e.store.set("deployment_degraded_since", None)
        elif not degraded:
            self.e.store.set("deployment_degraded_since", now)
        elif now-degraded >= 45:
            evidence = {"status": dep.get("status"), "router_eligible": len(eligible), "generation": dep["metadata"].get("generation")}
            identifier = self.open("deployment:"+self.deployment_uid, "unhealthy_deployment", "Desired rollout remains incomplete or workload unavailable; inspect pod incidents and Deployment conditions",
                dep, evidence, None)
            item = next(i for i in self.e.store.active_incidents() if i["id"] == identifier)
            item["data"]["last_evidence"] = evidence
            self.e.store.update_incident(identifier, item["data"], item["status"])
        for incident in self.e.store.active_incidents():
            data = incident["data"]
            pod = by_uid.get(data["pod_uid"])
            if data["deployment_uid"] != self.deployment_uid:
                data["escalation"] = "Target deployment UID changed; operator review required"
                self.e.store.update_incident(incident["id"], data, "unresolved")
                continue
            pressure = data["type"].endswith("_pressure")
            if pressure:
                resource = data["type"].split("_")[0]
                sample = fresh_pressure.get((data["pod_uid"], resource))
                healthy = full and (pod is None or (sample is not None and sample[0] < .7))
                if pod and sample and sample[1] == data.get("last_clear_sample"):
                    healthy = False
                    # Repeated polls of one sample neither advance nor reset verification.
                    continue
                if sample:
                    data["last_clear_sample"] = sample[1]
                    data["latest_fraction_of_limit"] = sample[0]
            else:
                healthy = full and (pod is None or (ready(pod) and probes[data["pod_uid"]] == {"live": 200, "ready": 200}))
            if data.get("rollback_action_id"):
                healthy = healthy and template_digest(dep["spec"]["template"])==data.get("rollback_to_digest")
            data["healthy_observations"] = data.get("healthy_observations", 0)+1 if healthy else 0
            elapsed = now-(seconds(data["detected_at"]) or now)
            if data["healthy_observations"] >= 2:
                actor = 'workload_cleared_observed' if pressure else verified_recovery_actor(data,pod,self.e.store.jobs(50))
                data.update(recovered_at=utcnow(), recovery_seconds=elapsed, recovery_actor=actor,
                    verification={"ready_replicas": len([p for p in pods if ready(p)]), "router_eligible": len(eligible), "healthy_observations": data["healthy_observations"]})
                if data.get("rollback_action_id"):
                    data["verification"].update(verified_template_digest=template_digest(dep["spec"]["template"]),deployment_generation=dep["metadata"]["generation"])
                if data.get("action_id"):
                    self.e.store.finish_action(data["action_id"], "verified_recovered", data["verification"])
                self.e.store.update_incident(incident["id"], data, "resolved")
                self.e.store.event("incident_recovery_verified", {"id": incident["id"], "actor": actor, "recovery_seconds": elapsed})
                continue
            self.advanced.critical({**incident,"data":data},elapsed)
            status = "unresolved" if elapsed >= self.advanced.policy.critical_after_seconds else incident["status"]
            if status == "unresolved":
                data["escalation"] = f"Recovery not verified within {self.advanced.policy.critical_after_seconds} seconds; bounded attempts only, operator review required"
            self.e.store.update_incident(incident["id"], data, status)
            if not self.e.store.get("healing_enabled", True):
                continue
            if pressure:
                await self.pressure_action({**incident, "data": data})
            elif pod and not ready(pod) and not data.get("action_id") and not self.advanced.rollout_pending(dep):
                grace = 8 if data["type"] == "repeated_failure" else 12 if data["type"] == "unready" else 50 if data["type"] == "unresponsive" else 25
                if elapsed >= grace:
                    await self.delete({**incident, "data": data}, pod)
        await self.advanced.rollback(dep)
        if now-self.last_prune > 60:
            self.e.store.prune()
            self.last_prune = now

    async def loop(self):
        while True:
            try:
                if self.e.owns():
                    await self.cycle()
                self.error = None
            except asyncio.CancelledError:
                raise
            except Exception as error:
                self.error = str(error)
                self.e.store.event("recovery_cycle_error", {"error": self.error})
            await asyncio.sleep(3)
