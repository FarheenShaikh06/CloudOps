"""Optional local archival/notification worker. Never executes remediation."""
import asyncio
import hashlib
import json
import os
import time

from botocore.exceptions import ClientError

from cloudops.cloud_journal import CloudJournal
from cloudops.local_cloud import LocalCloud
from cloudops.manager.store import utcnow

BUCKET = "cloudops-archives"
GROUP = "cloudops-management"
STREAM = "engine-events"


def encoded(value):
    return json.dumps(value,sort_keys=True,separators=(",",":"),allow_nan=False).encode()


class Integrations:
    def __init__(self,engine,endpoint=None):
        self.e=engine
        self.endpoint=endpoint if endpoint is not None else os.environ.get("CLOUDOPS_FLOCI_ENDPOINT","")
        self.cloud=LocalCloud(self.endpoint) if self.endpoint else None
        self.journal=CloudJournal(engine.store)
        self.initialized=False
        self.last_error=None
        self.last_success=None
        self.last_backup=0
        self.last_prune=0
        self.last_pod_logs=0
        self.pod_log_error=None
        self.cached=None
        self.cached_at=0
        self.benchmark_source=None

    @property
    def enabled(self):
        return bool(self.cloud) and self.e.store.get("local_cloud_enabled",True)

    def setup(self):
        s3,logs,sns,sqs=[self.cloud.client(s) for s in ("s3","logs","sns","sqs")]
        for call,params,allowed in [
            (s3.create_bucket,{"Bucket":BUCKET},{"BucketAlreadyOwnedByYou","BucketAlreadyExists"}),
            (logs.create_log_group,{"logGroupName":GROUP},{"ResourceAlreadyExistsException"}),
            (logs.create_log_stream,{"logGroupName":GROUP,"logStreamName":STREAM},{"ResourceAlreadyExistsException"})]:
            try:call(**params)
            except ClientError as error:
                if error.response["Error"]["Code"] not in allowed:raise
        logs.put_retention_policy(logGroupName=GROUP,retentionInDays=7)
        self.queue=self.cloud.queue_url(sqs.create_queue(QueueName="cloudops-incidents",Attributes={"VisibilityTimeout":"10","MessageRetentionPeriod":"604800"})["QueueUrl"])
        self.dlq=self.cloud.queue_url(sqs.create_queue(QueueName="cloudops-incidents-dlq",Attributes={"MessageRetentionPeriod":"604800"})["QueueUrl"])
        self.queue_arn=sqs.get_queue_attributes(QueueUrl=self.queue,AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
        dlq_arn=sqs.get_queue_attributes(QueueUrl=self.dlq,AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
        sqs.set_queue_attributes(QueueUrl=self.queue,Attributes={"RedrivePolicy":json.dumps({"deadLetterTargetArn":dlq_arn,"maxReceiveCount":3})})
        self.topic=sns.create_topic(Name="cloudops-incidents")["TopicArn"]
        subscriptions=sns.list_subscriptions_by_topic(TopicArn=self.topic)["Subscriptions"]
        if not any(s["Protocol"]=="sqs" and s["Endpoint"]==self.queue_arn for s in subscriptions):
            sns.subscribe(TopicArn=self.topic,Protocol="sqs",Endpoint=self.queue_arn,Attributes={"RawMessageDelivery":"true"})
        self.journal.backfill()
        self.initialized=True

    def backup(self):
        from cloudops.manager.recovery import DEP
        dep=self.e.api.get(DEP)
        # Construct an allowlist, never export Secret data, env values/references,
        # service-account credentials, volumes or arbitrary Kubernetes manifests.
        container=next(c for c in dep["spec"]["template"]["spec"]["containers"] if c["name"]=="sample")
        with self.e.store.lock:
            if not self.e.owns() or self.e.store.get('transitioning',False):
                self.last_backup=time.monotonic()-58
                return {'deferred':True,'reason':'stable_management_ownership_required'}
            record={"schema_version":1,"kind":"cloudops_configuration","scaling_policy":self.e.policy.model_dump(),
                "routing_strategy":self.e.store.get("routing_strategy"),"healing_enabled":self.e.store.get("healing_enabled",True),
                "advanced_policy":self.e.store.get("advanced_policy",{}),
                "sample":{"deployment_uid":dep["metadata"]["uid"],"replicas":dep["spec"]["replicas"],"image":container["image"],
                    "resources":container.get("resources",{}),"readinessProbe":container.get("readinessProbe"),"livenessProbe":container.get("livenessProbe")}}
            digest=hashlib.sha256(encoded(record)).hexdigest()
            self.journal.enqueue("config:"+digest,"backups",{"observed_at":utcnow(),**record})
            self.last_backup=time.monotonic()
            return {"event_id":"config:"+digest,"sha256":digest}

    @staticmethod
    def key(row):
        return row["kind"]+"/"+row["event_id"].replace(":","-")+".json"

    def dispatch(self,row):
        payload={"schema_version":1,"event_id":row["event_id"],"kind":row["kind"],"record":row["record"]}
        body=encoded(payload)
        stages=row["stages"].copy()
        if row['kind']=='benchmarks':
            from cloudops.benchmark_results import BenchmarkResults
            if self.benchmark_source is None:self.benchmark_source=BenchmarkResults(self.e.store,self.e.store.path.parent/'benchmarks')
            source=self.benchmark_source
            uploaded=stages.setdefault('artifacts',{})
            for artifact in row['record'].get('artifact_manifest',[]):
                name=artifact['name']
                if name in uploaded:continue
                content=source.read_artifact(row['record']['id'],name)
                digest=hashlib.sha256(content).hexdigest()
                if digest!=artifact['sha256'] or len(content)!=artifact['size']:raise ValueError('Archived benchmark bytes differ from recorded manifest')
                key='benchmarks/'+row['record']['id']+'/'+name
                self.cloud.client('s3').put_object(Bucket=BUCKET,Key=key,Body=content,ContentType='image/png' if name.endswith('.png') else 'application/octet-stream')
                uploaded[name]={'key':key,'sha256':digest}
                self.journal.checkpoint(row['event_id'],stages)
        if not stages.get("s3"):
            reply=self.cloud.client("s3").put_object(Bucket=BUCKET,Key=self.key(row),Body=body,ContentType="application/json")
            stages["s3"]={"etag":reply.get("ETag"),"key":self.key(row),"sha256":hashlib.sha256(body).hexdigest()}
            self.journal.checkpoint(row["event_id"],stages)
        if not stages.get("logs"):
            reply=self.cloud.client("logs").put_log_events(logGroupName=GROUP,logStreamName=STREAM,
                logEvents=[{"timestamp":int(time.time()*1000),"message":body.decode()}])
            stages["logs"]={"published_at":utcnow(),"request_id":reply.get("ResponseMetadata",{}).get("RequestId")}
            self.journal.checkpoint(row["event_id"],stages)
        if row["notify"] and not stages.get("sns"):
            reply=self.cloud.client("sns").publish(TopicArn=self.topic,Message=body.decode())
            stages["sns"]={"message_id":reply["MessageId"],"published_at":utcnow()}
            self.journal.checkpoint(row["event_id"],stages)
        self.journal.checkpoint(row["event_id"],stages,done=True)

    def consume(self):
        sqs=self.cloud.client("sqs")
        reply=sqs.receive_message(QueueUrl=self.queue,MaxNumberOfMessages=10,WaitTimeSeconds=0,
            MessageSystemAttributeNames=["ApproximateReceiveCount"])
        for message in reply.get("Messages",[]):
            event_id=None
            attempts=int(message.get("Attributes",{}).get("ApproximateReceiveCount",1))
            try:
                if len(message["Body"])>131072:raise ValueError("Notification exceeds consumer bound")
                payload=json.loads(message["Body"])
                if payload.get("schema_version")!=1:raise ValueError("Unsupported notification schema")
                event_id=payload["event_id"]
                inserted=self.journal.processed(event_id,payload)
                self.journal.receipt(message["MessageId"],event_id,"processed" if inserted else "duplicate_ignored",attempts)
                sqs.delete_message(QueueUrl=self.queue,ReceiptHandle=message["ReceiptHandle"])
            except (ValueError,KeyError,TypeError) as error:
                # Leave unacknowledged. SQS visibility/retry policy owns DLQ
                # transfer; it never calls a scaling or recovery executor.
                self.journal.receipt(message["MessageId"],event_id,"failed_awaiting_dlq" if attempts>=3 else "retrying",attempts,str(error)[:300])

    def tick(self):
        if not self.initialized:self.setup()
        self.journal.backfill()
        if time.monotonic()-self.last_backup>60:self.backup()
        for row in self.journal.pending(20):
            try:self.dispatch(row)
            except Exception as error:
                self.journal.failure(row["event_id"],type(error).__name__)
                raise
        self.consume()
        if time.monotonic()-self.last_pod_logs>30:
            try:
                self.pod_logs()
                self.pod_log_error=None
            except Exception as error:
                self.pod_log_error=type(error).__name__
            self.last_pod_logs=time.monotonic()
        if time.monotonic()-self.last_prune>60:
            self.journal.prune()
            self.last_prune=time.monotonic()
        self.last_success=utcnow()
        self.last_error=None

    def pod_logs(self):
        """Bounded actual application-log tails, separate from complete engine events."""
        from cloudops.manager.recovery import DEP,RS,BASE,owned_pods
        dep=self.e.api.get(DEP)
        pods=owned_pods(dep,self.e.api.get(RS)["items"],self.e.api.get(BASE+"/pods")["items"])
        cursors=self.e.store.get("pod_log_cursors",{})
        for pod in pods:
            uid,name=pod["metadata"]["uid"],pod["metadata"]["name"]
            if not any(c.get("state",{}).get("running") is not None for c in pod.get("status",{}).get("containerStatuses",[])):
                continue
            params={"container":"sample","timestamps":"true","tailLines":30,"limitBytes":16384}
            if uid in cursors:params["sinceTime"]=cursors[uid]["timestamp"]
            else:params["sinceSeconds"]=30
            headers={"Authorization":"Bearer "+self.e.api.token_file.read_text().strip()} if self.e.api.token_file else {}
            reply=self.e.api.client.get(BASE+"/pods/"+name+"/log",params=params,headers=headers)
            reply.raise_for_status()
            lines=[line.split(" ",1) for line in reply.text.splitlines() if " " in line]
            meaningful=[(stamp,message) for stamp,message in lines if not any(p in message for p in ("/health/","/metrics")) and stamp>cursors.get(uid,{}).get("timestamp","")]
            for stamp,message in meaningful[-5:]:
                identity=hashlib.sha256((stamp+" "+message).encode()).hexdigest()
                self.journal.enqueue("podlog:"+uid+":"+identity,"events",{"source":"kubernetes_pod_log","namespace":"cloudops", "pod":name,"pod_uid":uid,"container":"sample","correlation":"pod:"+uid,
                    "timestamp":stamp,"message":message[:1000],"truncated":len(message)>1000})
            if lines:cursors[uid]={"timestamp":lines[-1][0],"last_seen":time.time()}
        cursors=dict(sorted(cursors.items(),key=lambda item:item[1]["last_seen"],reverse=True)[:20])
        self.e.store.set("pod_log_cursors",cursors)

    async def loop(self):
        while True:
            if self.e.owns() and self.enabled:
                try:await asyncio.to_thread(self.tick)
                except asyncio.CancelledError:raise
                except Exception as error:
                    self.last_error=type(error).__name__
                    self.initialized=False
            await asyncio.sleep(3 if not self.last_error else 8)

    def status(self,category="all",page_token=None):
        if category not in {"all","incidents","actions","events","decisions","backups","benchmarks"}:
            raise ValueError("Unsupported archive category")
        base={"enabled":self.enabled,"configured":bool(self.cloud),"label":"Locally emulated AWS-compatible services",
            "endpoint":self.endpoint or None,"last_success_at":self.last_success,"error":self.last_error,
            "journal":self.journal.status(),"consumer_role":"notifications only; core recovery remains authoritative"}
        base["pod_logs"]={"mode":"bounded application log tails; management events are captured transactionally","error":self.pod_log_error}
        if not self.enabled:return {**base,"connected":False,"state":"disabled","services":None}
        try:
            if not self.initialized:raise RuntimeError("Integration initialization pending")
            s3,logs,sns,sqs=[self.cloud.client(s) for s in ("s3","logs","sns","sqs")]
            listed=s3.list_objects_v2(Bucket=BUCKET,MaxKeys=40,Prefix="" if category=="all" else category+"/",**({"ContinuationToken":page_token} if page_token else {}))
            objects=listed.get("Contents",[])
            events=logs.get_log_events(logGroupName=GROUP,logStreamName=STREAM,limit=20,startFromHead=False).get("events",[])
            queue=sqs.get_queue_attributes(QueueUrl=self.queue,AttributeNames=["ApproximateNumberOfMessages","ApproximateNumberOfMessagesNotVisible","RedrivePolicy"])["Attributes"]
            dead=sqs.get_queue_attributes(QueueUrl=self.dlq,AttributeNames=["ApproximateNumberOfMessages"])["Attributes"]
            topic=sns.get_topic_attributes(TopicArn=self.topic)["Attributes"]
            return {**base,"connected":True,"state":"connected","observed_at":utcnow(),"services":{
                "s3":{"bucket":BUCKET,"objects":[{"key":o["Key"],"size":o["Size"],"modified_at":o["LastModified"].isoformat(),'download_path':self.artifact_download_path(o['Key'])} for o in objects],"truncated":listed.get("IsTruncated",False),"next_token":listed.get("NextContinuationToken")},
                "logs":{"group":GROUP,"stream":STREAM,"events":events},"sns":{"topic":self.topic,"attributes":topic},
                "sqs":{"queue":self.queue,"attributes":queue,"dead_letter":dead}}}
        except Exception as error:
            return {**base,"connected":False,"state":"unavailable","services":None,"error":type(error).__name__}

    def archive(self,key):
        if not self.enabled:raise RuntimeError("Local cloud integration is disabled")
        if not isinstance(key,str) or len(key)>220 or not key.endswith(".json") or key.split("/",1)[0] not in {"incidents","events","actions","decisions","backups","benchmarks"} or ".." in key:
            raise ValueError("Archive key is outside the CloudOps categories")
        reply=self.cloud.client("s3").get_object(Bucket=BUCKET,Key=key)
        if reply["ContentLength"]>131072:raise ValueError("Archive exceeds inspection bound")
        body=reply["Body"].read()
        return {"key":key,"sha256":hashlib.sha256(body).hexdigest(),"content":json.loads(body)}

    def artifact_download_path(self,key):
        from urllib.parse import quote
        pieces=key.split('/')
        if len(pieces)!=3 or pieces[0]!='benchmarks' or self.benchmark_source is None:return None
        record=self.benchmark_source.get(pieces[1])
        if record and any(a['name']==pieces[2] for a in record['artifact_manifest']):
            return '/api/v1/benchmarks/'+quote(pieces[1],safe='')+'/artifacts/'+quote(pieces[2],safe='')
        return None

    def close(self):
        if self.cloud:self.cloud.close()
