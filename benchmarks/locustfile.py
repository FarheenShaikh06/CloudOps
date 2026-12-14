"""Bounded actual HTTP workload; each completed request is durably exported."""
import csv
from datetime import datetime, timezone
import json
import os
import random
from pathlib import Path
import time
from urllib.parse import urlsplit

from locust import HttpUser, LoadTestShape, constant, events, task

config = json.loads(Path(os.environ['CLOUDOPS_BENCH_CONFIG']).read_text(encoding='utf-8'))
random.seed(config['seed'])
if config['host'] not in {'http://127.0.0.1:18085','http://127.0.0.1:18081'}:
    raise ValueError('Benchmark target must be the explicit local CloudOps router tunnel')
if any(not 0<=s['users']<=12 or not 1<=s['seconds']<=240 for s in config['stages']) or sum(s['seconds'] for s in config['stages'])>720:
    raise ValueError('Benchmark load shape exceeds safety bounds')
if not config['path'].startswith('/work?'):
    raise ValueError('Only the bounded project work endpoint is benchmarked')
started = None
output = None
writer = None
FIELDS = ['utc','elapsed_seconds','request_start_elapsed_seconds','phase','name','response_time_ms','status','success','backend_pod','backend_uid','routing_strategy','error']


def phase_at(elapsed):
    end=0
    for stage in config['stages']:
        end+=stage['seconds']
        if elapsed<end:return stage['name']
    return 'drain'


@events.test_start.add_listener
def begin(environment, **kwargs):
    global started,output,writer
    started=time.perf_counter()
    output=Path(config['requests_csv']).open('w',newline='',encoding='utf-8')
    writer=csv.DictWriter(output,fieldnames=FIELDS)
    writer.writeheader();output.flush()
    Path(config['started_json']).write_text(json.dumps({'utc':datetime.now(timezone.utc).isoformat(),'epoch':time.time(),'pid':os.getpid(),'host':config['host']}),encoding='utf-8')


@events.request.add_listener
def observed(request_type,name,response_time,response_length,response=None,context=None,exception=None,**kwargs):
    if writer is None:return
    elapsed=time.perf_counter()-started
    status=getattr(response,'status_code',0) or 0
    writer.writerow({'utc':datetime.now(timezone.utc).isoformat(),'elapsed_seconds':round(elapsed,6),
        'request_start_elapsed_seconds':round(elapsed-response_time/1000,6),'phase':phase_at(elapsed-response_time/1000),
        'name':name,'response_time_ms':round(response_time,6),'status':status,'success':int(exception is None and status==200),
        'backend_pod':getattr(response,'headers',{}).get('x-cloudops-backend-pod','none'),
        'backend_uid':getattr(response,'headers',{}).get('x-cloudops-backend-uid','none'),
        'routing_strategy':getattr(response,'headers',{}).get('x-cloudops-strategy','none'),
        'error':type(exception).__name__ if exception is not None else ''})
    output.flush()


@events.quitting.add_listener
def finish(environment,**kwargs):
    if output:output.flush();output.close()
    Path(config['finished_json']).write_text(json.dumps({'utc':datetime.now(timezone.utc).isoformat(),'elapsed_seconds':time.perf_counter()-started if started else None,
        'locust_requests':environment.stats.total.num_requests,'locust_failures':environment.stats.total.num_failures}),encoding='utf-8')


class ManagedUser(HttpUser):
    wait_time=constant(config.get('wait_seconds',.05))
    host=config['host']
    def on_start(self):
        self.client.trust_env=False
    @task
    def bounded_work(self):
        with self.client.get(config['path'],name='/work',timeout=6,catch_response=True,allow_redirects=False) as reply:
            if reply.status_code!=200:reply.failure('HTTP '+str(reply.status_code))
            elif not reply.headers.get('x-cloudops-backend-pod'):reply.failure('Missing actual backend identity')


class MatchedStages(LoadTestShape):
    def tick(self):
        elapsed=self.get_run_time();end=0
        for stage in config['stages']:
            end+=stage['seconds']
            if elapsed<end:return stage['users'],4
        return None
