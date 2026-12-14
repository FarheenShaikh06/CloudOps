"""Controlled actual rollback, policy restoration, diagnosis and critical alerts."""
from copy import deepcopy
from datetime import datetime,timezone
import json
from pathlib import Path
import sys
import time
import uuid

import httpx

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts import manage
from scripts.runtime_support import admin_token,tunnel
from cloudops.manager.advanced import template_digest


def main():
    manage.require_owner()
    report={"started_at":datetime.now(timezone.utc).isoformat(),"passed":False,"checks":[]}
    report['runtime_image']=json.loads(manage.kube('get','deployment','cloudops-manager','-n','cloudops-management','-o','json',quiet=True))['spec']['template']['spec']['containers'][0]['image']
    original_template=None;original_policy=None;deployment_uid=None;original_healing=None
    headers={"Authorization":"Bearer "+admin_token()}
    def kube(kind,name,namespace="cloudops"):
        return json.loads(manage.kube("get",kind,name,"-n",namespace,"-o","json",quiet=True))
    def check(name,valid,detail=None):
        report["checks"].append({"name":name,"passed":bool(valid),"detail":detail})
        print(name+": "+str(bool(valid)),flush=True)
        if not valid:raise AssertionError(name)
    def wait(fn,timeout=180):
        end=time.monotonic()+timeout
        while time.monotonic()<end:
            value=fn()
            if value:return value
            time.sleep(3)
        raise TimeoutError("Advanced live condition timed out")
    try:
        with tunnel("service/cloudops-manager",port=18084,remote=8081) as url,tunnel("service/cloudops-router",port=18085) as router_url, \
             httpx.Client(base_url=url+"/api/v1",headers=headers,trust_env=False,timeout=150) as c, \
             httpx.Client(base_url=router_url,trust_env=False,timeout=6) as router:
            def call(method,path,body=None,**kw):
                r=c.request(method,path,json=body,**kw);r.raise_for_status();return r.json()["data"]
            def get(path,**kw):return call("GET",path,**kw)
            def incidents():return get("/history/incidents?limit=100")["items"]
            def healthy():
                data=get("/overview");dep=data["infrastructure"]["deployment"]
                return data if data["infrastructure"]["complete"] and dep and dep["desired"]==dep["ready"]==dep["available"]==2 and len([b for b in data["routing"]["backends"] if b["eligible"]])==2 else None
            call("PUT","/scaling",{"mode":"fixed","fixed_replicas":2})
            wait(healthy)
            original_policy=get("/advanced")["policy"]
            original_healing=get('/overview')['healing_enabled']
            check("Unsafe advanced policy rejected",c.put("/advanced/policy",json={"heal_attempts_per_incident":99}).status_code==422)
            state=wait(lambda:(a if (a:=get("/advanced"))["verified_revisions"] else None),60)
            original=kube("deployment","cloudops-sample")
            original_template=deepcopy(original["spec"]["template"]);deployment_uid=original["metadata"]["uid"]
            expected=template_digest(original_template)
            check("Rollback catalog contains an actually verified current revision",any(r["digest"]==expected and r["deployment_uid"]==deployment_uid for r in state["verified_revisions"]),state["verified_revisions"])
            backup=call("POST","/integrations/backup",{"confirm":True})
            key="backups/"+backup["event_id"].replace(":","-")+".json"
            def saved():
                try:return get("/integrations/archive",params={"key":key})
                except httpx.HTTPStatusError:return None
            archived=wait(saved)
            saved_strategy=archived["content"]["record"]["routing_strategy"]
            call("PUT","/routing",{"strategy":"round_robin" if saved_strategy!="round_robin" else "adaptive"})
            restoration=call("POST","/integrations/restore",{"key":key,"confirm":True})
            check("S3 management policy backup actually restores changed routing",restoration["restored"] and get("/routing")["strategy"]==saved_strategy,restoration)
            policy={**original_policy,"rollback_enabled":True,"critical_after_seconds":60}
            call("PUT","/advanced/policy",policy)
            before={a["id"] for a in get("/history/actions?limit=100")["items"]}
            call('PUT','/healing',{'enabled':False})
            missing="cloudops-invalid:"+uuid.uuid4().hex[:10]
            # Never pull: the deliberately absent local image cannot reach a
            # registry, and two old replicas remain serving during the rollout.
            manage.kube("patch","deployment","cloudops-sample","-n","cloudops","--type=json","-p",json.dumps([
                {"op":"test","path":"/metadata/uid","value":deployment_uid},
                {"op":"replace","path":"/spec/template/spec/containers/0/image","value":missing}]))
            def configuration_incident():
                return next((i for i in incidents() if i["data"]["type"]=="configuration_failure" and i["data"]["deployment_uid"]==deployment_uid and i["data"]["detected_at"]>=report["started_at"]),None)
            diagnosis=wait(configuration_incident,60)
            check("Unavailable local image diagnosed from actual Kubernetes reason",any("ErrImageNeverPull" in x for x in diagnosis["data"]["last_evidence"]["waiting"] if x),diagnosis)
            paused=[]
            pause_end=time.monotonic()+50
            while time.monotonic()<pause_end:
                current=kube('deployment','cloudops-sample')
                actual_actions=[a for a in get('/history/actions?limit=100')['items'] if a['id'] not in before]
                paused.append({'at':datetime.now(timezone.utc).isoformat(),'image':current['spec']['template']['spec']['containers'][0]['image'],'new_actions':len(actual_actions),'http_status':router.get('/identity').status_code})
                time.sleep(3)
            check('Paused remediation prevents opted-in rollback beyond observation threshold',bool(paused) and all(p['image']==missing and p['new_actions']==0 and p['http_status']==200 for p in paused),paused)
            call('PUT','/healing',{'enabled':True})
            availability=[]
            def rolled_back():
                response=router.get("/identity");availability.append({"at":datetime.now(timezone.utc).isoformat(),"status":response.status_code})
                dep=kube("deployment","cloudops-sample")
                return dep if template_digest(dep["spec"]["template"])==expected and dep.get("status",{}).get("updatedReplicas")==2 and dep.get("status",{}).get("replicas")==2 and dep.get("status",{}).get("availableReplicas")==2 else None
            changed=wait(rolled_back)
            def verified_action():
                return next((a for a in get("/history/actions?limit=100")["items"] if a["id"] not in before and a["action"]=="restore_verified_template" and a["outcome"]=="verified_recovered"),None)
            action=wait(verified_action,60)
            check("Automated rollback verified against exact known-good template",action["payload"]["verified_template_digest"]==expected and changed["metadata"]["uid"]==deployment_uid,action)
            check("Application remained reachable during failed rollout and rollback",bool(availability) and all(r["status"]==200 for r in availability),availability)
            new_actions=[a for a in get("/history/actions?limit=100")["items"] if a["id"] not in before]
            check("Rollback uses one shared-engine action without pod-deletion loop",len([a for a in new_actions if a["action"]=="restore_verified_template"])==1 and not any(a["action"]=="delete_unhealthy_pod" for a in new_actions),new_actions)
            recovered=wait(lambda:next((i for i in incidents() if i["id"]==diagnosis["id"] and i["status"]=="resolved"),None),60)
            check("Incident attribution names custom rollback and Kubernetes rollout",recovered["data"]["recovery_actor"]=="cloudops_rollback_then_kubernetes_rollout",recovered)
            # Sustained, real bounded CPU pressure verifies escalation from fresh
            # resource observations; no backdated records or synthetic metrics.
            baseline={i["id"] for i in incidents()}
            call("POST","/tests/traffic",{"profile":"cpu","concurrency":4,"duration_seconds":150})
            def critical():
                return next((i for i in incidents() if i["id"] not in baseline and i["data"]["type"]=="cpu_pressure" and i["data"].get("critical_alert_emitted")),None)
            pressure=wait(critical,190)
            check("Actual sustained resource pressure raises configured critical alert",pressure["data"]["severity"]=="critical" and pressure["data"]["evidence"]["fraction_of_limit"]>=.8,pressure)
            event=next(e for e in get("/history/events?limit=100")["items"] if e["kind"]=="critical_alert" and e["payload"]["incident_id"]==pressure["id"])
            event_id=f"events:{event['id']}"
            receipt=wait(lambda:next((r for r in get("/integrations")["journal"]["receipts"] if r["event_id"]==event_id and r["state"]=="processed"),None),90)
            check("Critical alert delivered through real SNS/SQS",bool(receipt),receipt)
            matches=[e for e in get("/history/events?limit=100")["items"] if e["kind"]=="critical_alert" and e["payload"]["incident_id"]==pressure["id"]]
            check("Critical alert is emitted once per incident",len(matches)==1)
            call("DELETE","/tests/traffic")
            wait(lambda:all(i["status"]=="resolved" for i in incidents() if i["id"] not in baseline))
            final=wait(healthy)
            analysis=get("/advanced")["efficiency"]
            check("Resource analysis uses real request/limit and fresh usage values",len(analysis["pods"])==2 and all(p["available"] and p["cpu_request_cores"]==.05 and p["memory_limit_bytes"]==128*1024**2 and p["cpu_cores"] is not None for p in analysis["pods"]),analysis)
            call("PUT","/advanced/policy",original_policy)
            report.update(rollback_action=action,critical_incident=pressure,final_snapshot=final,final_advanced=get("/advanced"),passed=True)
    except Exception as error:
        report["error"]=str(error)
        raise
    finally:
        try:
            if original_template:
                current=kube("deployment","cloudops-sample")
                if current["metadata"]["uid"]==deployment_uid and template_digest(current["spec"]["template"])!=template_digest(original_template):
                    manage.kube("patch","deployment","cloudops-sample","-n","cloudops","--type=json","-p",json.dumps([
                        {"op":"test","path":"/metadata/uid","value":deployment_uid},{"op":"replace","path":"/spec/template","value":original_template}]))
            with tunnel("service/cloudops-manager",port=18084,remote=8081) as url,httpx.Client(base_url=url+"/api/v1",headers=headers,trust_env=False,timeout=150) as c:
                c.delete("/tests/traffic")
                if original_policy:c.put("/advanced/policy",json=original_policy)
                if original_healing is not None:c.put('/healing',json={'enabled':original_healing})
        except Exception as error:report["cleanup_error"]=type(error).__name__
        (ROOT/"evidence/phase9-advanced-verification.json").write_text(json.dumps(report,indent=2,default=str)+"\n",encoding="utf-8")
        print(json.dumps({"passed":report["passed"],"checks":len(report["checks"])}),flush=True)


if __name__=="__main__":main()
