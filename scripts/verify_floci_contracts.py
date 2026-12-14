"""Execute required operations against pinned Floci before core integration."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import time
import uuid

import httpx
from botocore.exceptions import ClientError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from cloudops.local_cloud import LocalCloud, HOST_ENDPOINT
from scripts.runtime_support import tunnel
from scripts import manage


def main():
    manage.require_owner()
    report = {"observed_at": datetime.now(timezone.utc).isoformat(), "passed": False, "checks": [], "limitations": []}
    name = "cloudops-contract-"+uuid.uuid4().hex[:10]
    def check(name, valid, evidence=None):
        report["checks"].append({"name": name, "passed": bool(valid), "evidence": evidence})
        print(name+": "+str(bool(valid)), flush=True)
        if not valid:
            raise AssertionError(name)
    cloud = LocalCloud(HOST_ENDPOINT)
    try:
        with tunnel("service/floci", namespace="cloudops-services", port=18666, remote=4566, ready_path="/_floci/health"):
            health = httpx.get(HOST_ENDPOINT+"/_floci/health", trust_env=False).json()
            report["health"] = health
            check("Pinned Floci reports required services", all(health["services"].get(s) == "running" for s in ("s3", "sqs", "sns", "logs")), health)
            s3, logs, sns, sqs = [cloud.client(s) for s in ("s3", "logs", "sns", "sqs")]
            s3.create_bucket(Bucket=name)
            payload = json.dumps({"operation":"actual contract probe", "at":report["observed_at"]}).encode()
            s3.put_object(Bucket=name, Key="roundtrip.json", Body=payload, ContentType="application/json")
            check("S3 create/put/list/head/get byte roundtrip", name in [b["Name"] for b in s3.list_buckets()["Buckets"]] and
                s3.head_object(Bucket=name, Key="roundtrip.json")["ContentLength"] == len(payload) and
                s3.list_objects_v2(Bucket=name)["Contents"][0]["Key"] == "roundtrip.json" and
                s3.get_object(Bucket=name, Key="roundtrip.json")["Body"].read() == payload, hashlib.sha256(payload).hexdigest())
            logs.create_log_group(logGroupName=name)
            logs.create_log_stream(logGroupName=name, logStreamName="contract")
            logs.put_retention_policy(logGroupName=name, retentionInDays=7)
            stamp = int(time.time()*1000)
            logs.put_log_events(logGroupName=name, logStreamName="contract", logEvents=[{"timestamp":stamp,"message":payload.decode()}])
            check("Logs group/stream/publish/read/filter/retention", logs.get_log_events(logGroupName=name,logStreamName="contract")["events"][0]["message"] == payload.decode() and
                len(logs.filter_log_events(logGroupName=name,filterPattern='"actual contract probe"')["events"]) == 1 and
                logs.describe_log_groups(logGroupNamePrefix=name)["logGroups"][0]["retentionInDays"] == 7)
            try:
                logs.put_log_events(logGroupName=name,logStreamName="contract",logEvents=[{"timestamp":stamp+2,"message":"later"},{"timestamp":stamp+1,"message":"earlier"}])
                report["limitations"].append("Floci accepted unordered log input; CloudOps must sort events itself")
            except ClientError as error:
                report["log_order_error"] = error.response["Error"]["Code"]
            queue = cloud.queue_url(sqs.create_queue(QueueName=name, Attributes={"VisibilityTimeout":"1"})["QueueUrl"])
            sqs.send_message(QueueUrl=queue,MessageBody="visibility-contract")
            received = sqs.receive_message(QueueUrl=queue,MaxNumberOfMessages=1)["Messages"][0]
            check("SQS delivery hidden while in flight", not sqs.receive_message(QueueUrl=queue).get("Messages"))
            time.sleep(1.3)
            retry = sqs.receive_message(QueueUrl=queue, MessageSystemAttributeNames=["All"])["Messages"][0]
            check("SQS visibility retry preserves identity", received["MessageId"] == retry["MessageId"] and int(retry["Attributes"]["ApproximateReceiveCount"]) >= 2)
            sqs.delete_message(QueueUrl=queue,ReceiptHandle=retry["ReceiptHandle"])
            check("SQS acknowledged message removed", not sqs.receive_message(QueueUrl=queue).get("Messages"))
            topic = sns.create_topic(Name=name)["TopicArn"]
            arn = sqs.get_queue_attributes(QueueUrl=queue,AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
            subscription = sns.subscribe(TopicArn=topic,Protocol="sqs",Endpoint=arn,Attributes={"RawMessageDelivery":"true"})["SubscriptionArn"]
            sns.publish(TopicArn=topic,Message=payload.decode())
            delivered = sqs.receive_message(QueueUrl=queue,WaitTimeSeconds=1)["Messages"][0]
            check("SNS subscription delivers exact payload to SQS", delivered["Body"] == payload.decode())
            sqs.delete_message(QueueUrl=queue,ReceiptHandle=delivered["ReceiptHandle"])
            dlq = cloud.queue_url(sqs.create_queue(QueueName=name+"-dlq")["QueueUrl"])
            dlq_arn = sqs.get_queue_attributes(QueueUrl=dlq,AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
            sqs.set_queue_attributes(QueueUrl=queue,Attributes={"RedrivePolicy":json.dumps({"deadLetterTargetArn":dlq_arn,"maxReceiveCount":2})})
            sqs.send_message(QueueUrl=queue,MessageBody="poison-contract")
            for _ in range(4):
                sqs.receive_message(QueueUrl=queue,VisibilityTimeout=0)
            dead = sqs.receive_message(QueueUrl=dlq).get("Messages", [])
            check("SQS poison message moves to DLQ", bool(dead) and dead[0]["Body"] == "poison-contract")
            sqs.delete_message(QueueUrl=dlq,ReceiptHandle=dead[0]["ReceiptHandle"])
            # Native redrive support is separately measured, not assumed.
            sqs.send_message(QueueUrl=queue,MessageBody="redrive-contract")
            for _ in range(4):
                sqs.receive_message(QueueUrl=queue,VisibilityTimeout=0)
            task = sqs.start_message_move_task(SourceArn=dlq_arn,DestinationArn=arn)
            deadline = time.monotonic()+8
            moved = []
            while time.monotonic() < deadline and not moved:
                moved = sqs.receive_message(QueueUrl=queue,WaitTimeSeconds=1).get("Messages",[])
            check("SQS DLQ redrive returns real message", bool(moved) and moved[0]["Body"] == "redrive-contract", task)
            sqs.delete_message(QueueUrl=queue,ReceiptHandle=moved[0]["ReceiptHandle"])
            sqs.send_message(QueueUrl=queue,MessageBody="persistent-delivery")
            pending = sqs.receive_message(QueueUrl=queue)["Messages"][0]
            report["pending_message_id"] = pending["MessageId"]
        manage.kube("rollout","restart","deployment/floci","-n","cloudops-services")
        manage.kube("rollout","status","deployment/floci","-n","cloudops-services","--timeout=120s",timeout=150)
        with tunnel("service/floci",namespace="cloudops-services",port=18666,remote=4566,ready_path="/_floci/health"):
            check("S3 bytes persist after pod replacement",s3.get_object(Bucket=name,Key="roundtrip.json")["Body"].read()==payload)
            check("Logs persist after pod replacement", any(e["message"]==payload.decode() for e in logs.get_log_events(logGroupName=name,logStreamName="contract")["events"]))
            retried = sqs.receive_message(QueueUrl=queue,WaitTimeSeconds=1).get("Messages",[])
            check("Queue in-flight delivery persists after restart", bool(retried) and retried[0]["MessageId"]==pending["MessageId"])
            sqs.delete_message(QueueUrl=queue,ReceiptHandle=retried[0]["ReceiptHandle"])
            sns.publish(TopicArn=topic,Message="subscription-survived")
            again=sqs.receive_message(QueueUrl=queue,WaitTimeSeconds=1).get("Messages",[])
            check("SNS topic/subscription persists after restart", bool(again) and again[0]["Body"]=="subscription-survived")
            sqs.delete_message(QueueUrl=queue,ReceiptHandle=again[0]["ReceiptHandle"])
            sns.unsubscribe(SubscriptionArn=subscription)
            sns.delete_topic(TopicArn=topic)
            sqs.delete_queue(QueueUrl=queue);sqs.delete_queue(QueueUrl=dlq)
            logs.delete_log_group(logGroupName=name)
            s3.delete_object(Bucket=name,Key="roundtrip.json");s3.delete_bucket(Bucket=name)
            check("Disposable contract resources cleaned", not any(b["Name"]==name for b in s3.list_buckets()["Buckets"]))
        report["passed"] = True
    except Exception as error:
        report["error"] = str(error)
        raise
    finally:
        cloud.close()
        (ROOT/"evidence/phase9-floci-contracts.json").write_text(json.dumps(report,indent=2,default=str)+"\n",encoding="utf-8")
        print(json.dumps({"passed":report["passed"],"checks":len(report["checks"])}),flush=True)


if __name__ == "__main__":
    main()
