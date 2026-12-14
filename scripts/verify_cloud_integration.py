"""Real optional-cloud workflow, idempotency and core outage isolation gate."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time

import httpx

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts import manage
from scripts.runtime_support import admin_token,tunnel
from cloudops.local_cloud import LocalCloud,HOST_ENDPOINT
from cloudops.integrations import encoded


def main():
    report={"at":datetime.now(timezone.utc).isoformat(),"passed":False,"checks":[]}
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
        raise TimeoutError("Live cloud integration condition timed out")
    headers={"Authorization":"Bearer "+admin_token()}
    try:
        with tunnel("service/cloudops-manager",port=18084,remote=8081) as url, httpx.Client(base_url=url+"/api/v1",headers=headers,trust_env=False,timeout=150) as c:
            def call(method,path,body=None,**kw):
                r=c.request(method,path,json=body,**kw);r.raise_for_status();return r.json()["data"]
            def get(path,**kw):return call("GET",path,**kw)
            def incidents():return get("/history/incidents?limit=100")["items"]
            def healthy():
                d=get("/overview");dep=d["infrastructure"]["deployment"]
                return d if d["infrastructure"]["complete"] and dep and dep["desired"]==dep["ready"]==dep["available"]==2 and d["routing"] and len([b for b in d["routing"]["backends"] if b["eligible"]])==2 else None
            cloud=wait(lambda:(s if (s:=get("/integrations"))["connected"] else None))
            check("Actual Floci service APIs connected",cloud["connected"],cloud)
            check("History archival uses real records",bool(cloud["services"]["s3"]["objects"]))
            obj=cloud["services"]["s3"]["objects"][0]
            record=get("/integrations/archive",params={"key":obj["key"]})
            check("Archived object listed and retrieved",bool(record["sha256"]) and bool(record["content"]["record"]),record)
            check("Actual engine events retrieved from Logs",bool(cloud["services"]["logs"]["events"]))
            backup=call("POST","/integrations/backup",{"confirm":True})
            key="backups/"+backup["event_id"].replace(":","-")+".json"
            def archived_backup():
                try:return get("/integrations/archive",params={"key":key})
                except httpx.HTTPStatusError:return None
            saved=wait(archived_backup)
            content=saved["content"]["record"]
            check("Actual configuration backup excludes credentials and env",content["kind"]=="cloudops_configuration" and "env" not in content["sample"] and "secret" not in json.dumps(content).lower(),saved)
            # Deliberately remove only the optional emulator. Existing core
            # controllers and authoritative incident storage continue running.
            call("PUT","/scaling",{"mode":"fixed","fixed_replicas":2})
            call("PUT","/routing",{"strategy":"adaptive"})
            call("POST","/tests/window",{"enabled":True,"confirm":True,"duration_seconds":300})
            initial=wait(healthy)
            pod=next(p for p in initial["infrastructure"]["pods"] if p["ready"])
            baseline={i["id"] for i in incidents()}
            call("POST","/tests/traffic",{"profile":"increased","concurrency":4,"duration_seconds":120})
            manage.kube("scale","deployment/floci","-n","cloudops-services","--replicas=0")
            wait(lambda: not get("/integrations")["connected"],30)
            check("Outage is explicit; core still owns Lease",get("/overview")["scaling"]["leader"] and not get("/integrations")["connected"])
            fault=call("POST","/tests/fault",{"pod_uid":pod["uid"],"mode":"unhealthy","duration_seconds":30,"confirm":True})
            def recovered():
                return next((i for i in incidents() if i["id"] not in baseline and i["data"].get("pod_uid")==pod["uid"] and i["status"]=="resolved"),None)
            incident=wait(recovered)
            restored=wait(healthy)
            check("Authoritative recovery succeeds during emulator outage",incident["status"]=="resolved",incident)
            check("Actual traffic continues while cloud layer is down",any(j["kind"]=="traffic" and j.get("completed",0)>0 for j in get("/tests")["jobs"]))
            check("Core incidents remain persistent while outbox waits",get("/integrations")["journal"]["outbox"].get("pending",0)>0)
            manage.kube("scale","deployment/floci","-n","cloudops-services","--replicas=1")
            manage.kube("rollout","status","deployment/floci","-n","cloudops-services","--timeout=120s",timeout=150)
            wait(lambda:get("/integrations")["connected"])
            event_id=f"incidents:{incident['id']}:open"
            def processed():
                return next((r for r in get("/integrations")["journal"]["receipts"] if r["event_id"]==event_id and r["state"]=="processed"),None)
            receipt=wait(processed)
            check("Real incident SNS to SQS delivery processed after outage",bool(receipt),receipt)
            opened=get("/integrations/archive",params={"key":"incidents/"+event_id.replace(":","-")+".json"})
            check("Actual incident archived to S3",opened["content"]["record"]["data"]["pod_uid"]==pod["uid"],opened)
            with tunnel("service/floci",namespace="cloudops-services",port=18666,remote=4566,ready_path="/_floci/health"):
                sdk=LocalCloud(HOST_ENDPOINT)
                try:
                    logs=sdk.client("logs").filter_log_events(logGroupName="cloudops-management",filterPattern='"'+event_id+'"')["events"]
                    check("Actual incident retrieved from CloudWatch Logs",bool(logs),logs)
                    before=get("/integrations")["journal"]["processed"]
                    actions_before=get("/history/actions?limit=100")["total"]
                    for _ in range(2):sdk.client("sns").publish(TopicArn="arn:aws:sns:us-east-1:000000000000:cloudops-incidents",Message=encoded(opened["content"]).decode())
                    wait(lambda:any(r["event_id"]==event_id and r["state"]=="duplicate_ignored" for r in get("/integrations")["journal"]["receipts"]))
                    check("Duplicate notification has no second processing or remediation",get("/integrations")["journal"]["processed"]==before and get("/history/actions?limit=100")["total"]==actions_before)
                    queue=HOST_ENDPOINT+"/000000000000/cloudops-incidents"
                    poison=sdk.client("sqs").send_message(QueueUrl=queue,MessageBody='{"contract":"invalid-notification"}')["MessageId"]
                    wait(lambda:any(r["message_id"]==poison and r["state"]=="failed_awaiting_dlq" for r in get("/integrations")["journal"]["receipts"]),90)
                    dlq=HOST_ENDPOINT+"/000000000000/cloudops-incidents-dlq"
                    dead=wait(lambda:sdk.client("sqs").receive_message(QueueUrl=dlq,WaitTimeSeconds=1).get("Messages",[]),30)
                    check("Malformed event retries then reaches DLQ without remediation",dead[0]["Body"]=='{"contract":"invalid-notification"}' and get("/history/actions?limit=100")["total"]==actions_before)
                    sdk.client("sqs").delete_message(QueueUrl=dlq,ReceiptHandle=dead[0]["ReceiptHandle"])
                finally:sdk.close()
            call("DELETE","/tests/traffic")
            call("POST","/tests/window",{"enabled":False,"confirm":True})
            final=wait(lambda:(d if (d:=healthy()) and d["testing"]["state"]=="disabled" else None))
            check("Application and core monitoring remain functional",final["infrastructure"]["complete"] and final["testing"]["state"]=="disabled")
            report.update(incident=incident,final_integration=get("/integrations"),actual_jobs=get("/tests")["jobs"][:5],passed=True)
    except Exception as error:
        report["error"]=str(error)
        raise
    finally:
        manage.kube("scale","deployment/floci","-n","cloudops-services","--replicas=1")
        try:
            with tunnel("service/cloudops-manager",port=18084,remote=8081) as url,httpx.Client(base_url=url+"/api/v1",headers=headers,trust_env=False,timeout=150) as c:
                c.delete("/tests/traffic")
                c.post("/tests/window",json={"enabled":False,"confirm":True})
        except Exception as error:report["cleanup_error"]=type(error).__name__
        (ROOT/"evidence/phase9-cloud-integration.json").write_text(json.dumps(report,indent=2,default=str)+"\n",encoding="utf-8")
        print(json.dumps({"passed":report["passed"],"checks":len(report["checks"])}),flush=True)


if __name__=="__main__":main()
