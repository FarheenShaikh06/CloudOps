"""Verified-revision rollback and bounded policies within the recovery engine."""
import asyncio
from copy import deepcopy
import hashlib
import json
import time

from pydantic import BaseModel, ConfigDict, Field
from .store import utcnow


class AdvancedPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid",strict=True)
    rollback_enabled: bool = False
    rollback_after_seconds: int = Field(45,ge=45,le=180)
    rollback_cooldown_seconds: int = Field(600,ge=300,le=1800)
    critical_after_seconds: int = Field(180,ge=60,le=600)
    heal_attempts_per_incident: int = Field(2,ge=1,le=2)
    heal_attempts_per_deployment: int = Field(4,ge=1,le=4)
    heal_cooldown_seconds: int = Field(30,ge=30,le=120)


def clean_template(template):
    value=deepcopy(template)
    value.setdefault("metadata",{}).pop("creationTimestamp",None)
    value["metadata"].get("labels",{}).pop("pod-template-hash",None)
    return value


def template_digest(template):
    return hashlib.sha256(json.dumps(clean_template(template),sort_keys=True,separators=(",",":")).encode()).hexdigest()


def retain_specific_diagnosis(data,kind,cause,onset):
    ranks={"unready":1,"unresponsive":2,"configuration_failure":3,"container_crash":4,"repeated_failure":5}
    history=data.setdefault("diagnoses",[])
    if not history or history[-1]["kind"]!=kind:
        history.append({"kind":kind,"probable_cause":cause,"observed_at":utcnow(),"onset_at":onset})
        data["diagnoses"]=history[-12:]
    if ranks.get(kind,0)>=ranks.get(data["type"],0):
        data.update(type=kind,probable_cause=cause)
        if onset:
            from .recovery import seconds
            detected=seconds(data.get("detected_at"));started=seconds(onset)
            if detected and started and started<=detected:
                data.setdefault("initial_onset_at",data.get("onset_at"))
                data.update(onset_at=onset,detection_seconds=detected-started)


class Advanced:
    def __init__(self,engine):
        self.e=engine
        self.stable_digest=None
        self.stable_count=0

    @property
    def policy(self):
        return AdvancedPolicy(**self.e.store.get("advanced_policy",{}))

    def candidate(self,dep):
        template=dep.get("spec",{}).get("template")
        if not template:return None
        digest=template_digest(template)
        catalog=[r for r in self.e.store.get("verified_revisions",[]) if r["deployment_uid"]==dep["metadata"]["uid"]]
        if any(r["digest"]==digest for r in catalog):return None
        return catalog[0] if catalog else None

    def rollout_pending(self,dep):
        return bool(self.e.store.get("healing_enabled",True) and self.policy.rollback_enabled and self.candidate(dep) and self.e.store.get("testing_window",{}).get("state","disabled")=="disabled")

    def observe(self,dep,pods,probes,full):
        template=dep.get("spec",{}).get("template")
        if not template:return
        digest=template_digest(template)
        # Testing configuration is never admitted to the stable catalog, even
        # if its opt-in rollout becomes Ready before an actual fault is applied.
        containers=template.get("spec",{}).get("containers",[])
        testing=any(v.get("name")=="CLOUDOPS_TESTING_ENABLED" and v.get("value","").lower()=="true" for c in containers for v in c.get("env",[]))
        safe=(len(containers)==1 and containers[0].get("name")=="sample" and not testing and
              self.e.store.get("testing_window",{}).get("state","disabled")=="disabled")
        all_probes=bool(pods) and all(probes.get(p["metadata"]["uid"])=={"live":200,"ready":200} for p in pods)
        if not full or not safe or not all_probes:
            self.stable_count=0
            state=self.e.store.get("rollout_observation",{})
            if state.get("digest")!=digest:self.e.store.set("rollout_observation",{"digest":digest,"first_seen":time.time()})
            return
        self.stable_count=self.stable_count+1 if self.stable_digest==digest else 1
        self.stable_digest=digest
        if self.stable_count<2:return
        catalog=self.e.store.get("verified_revisions",[])
        known=next((r for r in catalog if r["deployment_uid"]==dep["metadata"]["uid"] and r["digest"]==digest),None)
        if known:return
        record={"deployment_uid":dep["metadata"]["uid"],"generation":dep["metadata"].get("generation"),
            "revision":dep["metadata"].get("annotations",{}).get("deployment.kubernetes.io/revision"),
            "digest":digest,"template":clean_template(template),"verified_at":utcnow(),
            "verified_pods":[p["metadata"]["uid"] for p in pods],"replicas":dep["spec"]["replicas"]}
        self.e.store.set("verified_revisions",[record,*catalog][:5])
        self.e.store.event("deployment_revision_verified",{k:v for k,v in record.items() if k!="template"})

    async def rollback(self,dep):
        from .recovery import DEP,RS,controlled_by,workload_recovered
        if not self.rollout_pending(dep) or self.e.lock.locked():return
        observation=self.e.store.get("rollout_observation",{})
        if time.time()-observation.get("first_seen",time.time())<self.policy.rollback_after_seconds:return
        failed=template_digest(dep["spec"]["template"])
        attempts=self.e.store.get("rollback_attempted_digests",[])
        if failed in attempts or time.time()-self.e.store.get("last_rollback_at",0)<self.policy.rollback_cooldown_seconds:return
        incident=next((i for i in self.e.store.active_incidents() if i["data"]["type"]=="unhealthy_deployment" and i["data"]["deployment_uid"]==dep["metadata"]["uid"]),None)
        if not incident:return
        async with self.e.lock:
            if not self.e.owns() or self.e.store.get("transitioning",False) or not self.e.store.get("healing_enabled",True) or not self.policy.rollback_enabled:return
            current=await asyncio.to_thread(self.e.api.get,DEP)
            candidate=self.candidate(current)
            if not candidate or template_digest(current["spec"]["template"])!=failed:return
            replicasets=await asyncio.to_thread(self.e.api.get,RS)
            if not any(controlled_by(r,"Deployment",current["metadata"]["uid"]) and template_digest(r["spec"]["template"])==candidate["digest"] for r in replicasets["items"]):
                self.e.store.event("rollback_refused",{"reason":"Verified ReplicaSet no longer exists","failed_digest":failed})
                return
            self.e.store.set("rollback_attempted_digests",[failed,*attempts][:20])
            self.e.store.set("last_rollback_at",time.time())
            action=self.e.store.action(incident["id"],"cloudops-rollback","restore_verified_template","attempting",
                {"failed_digest":failed,"verified_digest":candidate["digest"],"verified_revision":candidate["revision"],"verified_at":candidate["verified_at"]})
            try:
                if not self.e.owns():raise RuntimeError("Lease expired before rollback")
                changed=await asyncio.to_thread(self.e.control.rollback_template,candidate["template"],current["metadata"]["uid"],failed)
                self.e.store.finish_action(action,"submitted_waiting_verification",{"generation":changed["metadata"]["generation"],"verified_digest":candidate["digest"]})
                for related in self.e.store.active_incidents():
                    data=related["data"]
                    if data["deployment_uid"]!=current["metadata"]["uid"]:continue
                    data["rollback_action_id"]=action
                    data.update(rollback_from_digest=failed,rollback_to_digest=candidate["digest"])
                    if related["id"]==incident["id"]:data.update(action_id=action,actor="cloudops-rollback",action="restore_verified_template")
                    self.e.store.update_incident(related["id"],data,related["status"])
                self.e.store.set("last_rollback",{"action_id":action,"at":utcnow(),"from_digest":failed,"to_digest":candidate["digest"],"generation":changed["metadata"]["generation"]})
                self.e.store.event("deployment_rollback_submitted",self.e.store.get("last_rollback"))
            except Exception as error:
                self.e.store.finish_action(action,"failed",{"error":type(error).__name__})
                self.e.store.event("deployment_rollback_failed",{"action_id":action,"error":type(error).__name__})

    def critical(self,incident,elapsed):
        data=incident["data"]
        if elapsed<self.policy.critical_after_seconds or data.get("critical_alert_emitted"):return
        data.update(severity="critical",critical_alert_emitted=True)
        self.e.store.critical_alert(incident["id"],data,{"incident_id":incident["id"],"pod":data.get("pod"),
            "type":data["type"],"elapsed_seconds":elapsed,"threshold_seconds":self.policy.critical_after_seconds,"probable_cause":data["probable_cause"]})

    def status(self):
        return {"policy":self.policy.model_dump(),"verified_revisions":[{k:v for k,v in r.items() if k!="template"} for r in self.e.store.get("verified_revisions",[])],
            "last_rollback":self.e.store.get("last_rollback"),"rollback_safety":"Stored verified template, owned surviving ReplicaSet, Lease, shared lock, UID/digest/resourceVersion checks; one attempt per failed template and cooldown. Testing rollouts excluded."}
