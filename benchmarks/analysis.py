"""Calculations from raw observations, with explicit missingness and coverage."""
from collections import Counter
import csv
import json
import math
from pathlib import Path
import statistics


def percentile(values,fraction):
    if not values:return None
    values=sorted(values);position=(len(values)-1)*fraction
    lower=int(position);upper=math.ceil(position)
    return values[lower]+(values[upper]-values[lower])*(position-lower)


def integrate(samples,key,start,end,max_gap=16):
    """Left-held actual sample, capped at 16s; never fill unknown gaps with zero."""
    previous=None
    for row in samples:
        stamp=row.get('elapsed_seconds')
        if not isinstance(stamp,(int,float)) or not math.isfinite(stamp) or (previous is not None and stamp<previous):
            raise ValueError('Resource telemetry must have finite ordered elapsed timestamps')
        previous=stamp
    area=coverage=0.;observed=[]
    for index,row in enumerate(samples):
        value=row.get(key)
        if value is None or not isinstance(value,(float,int)) or not math.isfinite(value):continue
        left=max(start,row['elapsed_seconds'])
        next_at=samples[index+1]['elapsed_seconds'] if index+1<len(samples) else end
        right=min(end,next_at,row['elapsed_seconds']+max_gap)
        if right>left:
            area+=value*(right-left);coverage+=right-left;observed.append(value)
    return {'integral':area if coverage else None,'average':area/coverage if coverage else None,
        'maximum':max(observed) if observed else None,'coverage_seconds':coverage,'coverage_fraction':coverage/(end-start) if end>start else 0}


def calculate(directory,config):
    directory=Path(directory)
    raw=list(csv.DictReader((directory/'requests.csv').open(encoding='utf-8',newline='')))
    start,end=config['warmup_seconds'],sum(s['seconds'] for s in config['stages'])
    measured=[r for r in raw if start<=float(r['request_start_elapsed_seconds'])<end]
    latencies=[float(r['response_time_ms']) for r in measured]
    if any(not math.isfinite(v) or v<0 for v in latencies):raise ValueError('Invalid observed latency')
    success=sum(r['success']=='1' for r in measured);count=len(measured)
    telemetry=[json.loads(line) for line in (directory/'telemetry.jsonl').read_text(encoding='utf-8').splitlines() if line]
    measures={key:integrate(telemetry,key,start,end) for key in ('desired_replicas','ready_replicas','application_cpu_cores','application_memory_bytes')}
    probes=[s for s in telemetry if start<=s['elapsed_seconds']<end and s.get('availability_status') is not None]
    ready=[s for s in telemetry if start<=s['elapsed_seconds']<end and s.get('ready_replicas') is not None and s.get('desired_replicas') is not None]
    metrics={'requests':count,'successful_requests':success,'failed_requests':count-success,'request_failure_rate':(count-success)/count if count else None,
        'throughput_rps':count/(end-start),'successful_throughput_rps':success/(end-start),'average_latency_ms':statistics.mean(latencies) if latencies else None,
        'median_latency_ms':percentile(latencies,.5),'p95_latency_ms':percentile(latencies,.95) if count>=20 else None,'p99_latency_ms':percentile(latencies,.99) if count>=100 else None,
        'average_replicas':measures['desired_replicas']['average'],'maximum_replicas':measures['desired_replicas']['maximum'],
        'total_replica_seconds':measures['desired_replicas']['integral'],'ready_replica_seconds':measures['ready_replicas']['integral'],
        'average_cpu_cores':measures['application_cpu_cores']['average'],'maximum_cpu_cores':measures['application_cpu_cores']['maximum'],
        'average_memory_bytes':measures['application_memory_bytes']['average'],'maximum_memory_bytes':measures['application_memory_bytes']['maximum'],
        'cpu_core_seconds':measures['application_cpu_cores']['integral'],'memory_byte_seconds':measures['application_memory_bytes']['integral'],
        'availability_probe_success_fraction':sum(s['availability_status']==200 for s in probes)/len(probes) if probes else None,
        'readiness_sample_fraction':sum(s['ready_replicas']>=s['desired_replicas'] for s in ready)/len(ready) if ready else None}
    pod_metrics={}
    for name in sorted({r['backend_pod'] for r in measured}):
        rows=[r for r in measured if r['backend_pod']==name];times=[float(r['response_time_ms']) for r in rows]
        pod_metrics[name]={'requests':len(rows),'successful_requests':sum(r['success']=='1' for r in rows),'average_client_latency_ms':statistics.mean(times),'p95_client_latency_ms':percentile(times,.95) if len(rows)>=20 else None,'p99_client_latency_ms':percentile(times,.99) if len(rows)>=100 else None,'observed_pod_uids':sorted({r['backend_uid'] for r in rows if r.get('backend_uid') and r['backend_uid']!='none'})}
    return {'metrics':metrics,'per_pod_metrics':pod_metrics,'per_pod_distribution':dict(Counter(r['backend_pod'] for r in measured)),
        'successful_per_pod_distribution':dict(Counter(r['backend_pod'] for r in measured if r['success']=='1')),
        'response_statuses':dict(Counter(r['status'] for r in measured)),
        'coverage':measures,'validation':{'raw_request_rows':len(raw),'measured_request_rows':count,'warmup_rows':len(raw)-count,'telemetry_samples':len(telemetry),'counts_consistent':success+(count-success)==count},
        'timeseries':[{k:r.get(k) for k in ('elapsed_seconds','desired_replicas','ready_replicas','application_cpu_cores','application_memory_bytes','rps','availability_status','resource_complete')} for r in telemetry]}


def aggregate(reports):
    groups={}
    for r in reports:
        if r['scenario']=='pilot':continue
        key=(r['scenario'],r['configuration'])
        groups.setdefault(key,[]).append(r)
    output=[]
    for (scenario,configuration),rows in sorted(groups.items()):
        complete=[r for r in rows if r['status']=='completed']
        metrics={}
        keys=set().union(*(r.get('metrics',{}) for r in complete)) if complete else set()
        for key in sorted(keys):
            values=[r['metrics'].get(key) for r in complete if isinstance(r['metrics'].get(key),(int,float)) and math.isfinite(r['metrics'][key])]
            metrics[key]={'mean':statistics.mean(values) if values else None,'sd':statistics.stdev(values) if len(values)>1 else None,'n':len(values),'minimum':min(values) if values else None,'maximum':max(values) if values else None}
        output.append({'scenario':scenario,'configuration':configuration,'attempts':len(rows),'completed_runs':len(complete),'incomplete_runs':len(rows)-len(complete),'run_ids':[r['id'] for r in rows],'metrics':metrics})
    return output
