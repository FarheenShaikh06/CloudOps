"""Owned, sequential Locust trials with raw evidence and restartable checkpoints.

No cloud accounts, arbitrary targets, competing controllers or synthetic data.
"""
import argparse
import csv
from contextlib import ExitStack, contextmanager
from datetime import datetime,timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import httpx
from scripts import manage
from scripts.runtime_support import admin_token,tunnel
from benchmarks.analysis import calculate
from benchmarks.environment import matched_worker_placement, observe

RESULTS=ROOT/'results/benchmarks'
RESTORE_PLAN=manage.WORK/'benchmark-template-restore.json'
POLICY={'fixed_replicas':2,'min_replicas':2,'max_replicas':4,'cpu_target_percent':70,'rps_per_pod':4.,'latency_target_seconds':.4,
        'scale_up_cooldown':10,'scale_down_cooldown':15,'stabilization_seconds':30}


def utc():return datetime.now(timezone.utc).isoformat()


def write_json(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix(path.suffix+'.tmp')
    tmp.write_text(json.dumps(value,indent=2,allow_nan=False,default=str)+'\n',encoding='utf-8');os.replace(tmp,path)


@contextmanager
def exclusive():
    handle=(manage.WORK/'benchmark.lock').open('a+b');handle.seek(0);handle.write(b'0');handle.flush();handle.seek(0)
    try:
        if os.name=='nt':
            import msvcrt
            msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield
    finally:handle.close()


FAULT_DIAGNOSES = {
    'crash': {'container_crash', 'repeated_failure'},
    'repeated': {'container_crash', 'repeated_failure'},
    'unhealthy': {'unready'},
    'unresponsive': {'unresponsive'},
    'cpu_pressure': {'cpu_pressure'},
    'memory_pressure': {'memory_pressure'},
    'bad_rollout': {'configuration_failure', 'unhealthy_deployment'},
}


def _timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return parsed.timestamp() if parsed.tzinfo else None
    except (ValueError, OSError, OverflowError):
        return None


def _diagnoses(data):
    # The engine can refine the initial diagnosis after a kubelet restart.
    return {data.get('type'), *(d.get('kind') for d in data.get('diagnoses', []))}


def _pressure_observed(incident, mode):
    data = incident['data']
    evidence = data.get('evidence', {})
    sample = evidence.get('sample', {})
    stamp = _timestamp(sample.get('timestamp'))
    usage = sample.get('cpu_cores' if mode == 'cpu_pressure' else 'memory_bytes')
    limit = evidence.get('limit')
    return (sample.get('available') is True and stamp is not None
            and -5 <= _timestamp(data['detected_at']) - stamp <= 45
            and evidence.get('distinct_samples', 0) >= 2
            and evidence.get('fraction_of_limit', 0) >= .8
            and usage is not None and limit is not None and limit > 0 and usage / limit >= .8)


def pressure_samples(directory, fault):
    """Keep independent Metrics Server observations even if the detector missed them."""
    cpu = fault['mode'] == 'cpu_pressure'
    start = _timestamp(fault.get('server_requested_at') or fault['requested_at'])
    samples = {}
    with (directory / 'telemetry.jsonl').open(encoding='utf-8') as stream:
        for line in stream:
            row = json.loads(line)
            for pod in row.get('pods', []):
                if pod['uid'] != fault['pod_uid'] or not pod['usage']['available']:
                    continue
                usage = pod['usage']
                stamp = _timestamp(usage['timestamp'])
                if stamp is None or stamp < start or not -5 <= _timestamp(row.get('observed_at') or row['utc']) - stamp <= 45:
                    continue
                value = usage['cpu_cores' if cpu else 'memory_bytes']
                limit = pod['resources']['cpu_limit_cores' if cpu else 'memory_limit_bytes']
                if limit and value is not None:
                    samples[usage['timestamp']] = value / limit
    return samples


def _sustained_pressure(samples):
    since = None
    for stamp, fraction in sorted(samples.items(), key=lambda item: _timestamp(item[0])):
        now = _timestamp(stamp)
        if fraction < .8:
            since = None
        elif since is None or now - since > 45:
            since = now
        elif now - since >= 10:
            return True
    return False


def bad_rollout_applied(report,relevant):
    fault=report['fault'];image=fault.get('missing_local_image','')
    if not image.startswith('cloudops-invalid:benchmark-'):return False
    receipt=fault.get('patch_receipt',{})
    load = report['conditions']['load']
    active_end = sum(stage['seconds'] for stage in load['stages'] if stage['name'] != 'quiet')
    applied_elapsed = receipt.get('elapsed_seconds')
    if applied_elapsed is None:
        # Historical reports saved both of these timestamps on the Locust host.
        started = _timestamp(report.get('workload_started_at'))
        applied = _timestamp(fault.get('applied_at'))
        if started is None or applied is None:
            return False
        applied_elapsed = applied - started
    if not load['warmup_seconds'] <= applied_elapsed < active_end:
        return False
    if (receipt.get('deployment_uid')==fault['deployment_uid'] and receipt.get('image')==image
        and receipt.get('container')=='sample' and receipt.get('image_pull_policy')=='Never'):
        return True
    # Older runs retain independent, UID-correlated kubelet evidence. This
    # proves the exact absent image/Never policy without mixing host and VM clocks.
    for incident in relevant:
        if incident['data'].get('type')!='configuration_failure':continue
        for evidence in ('evidence','last_evidence'):
            for event in incident['data'].get(evidence,{}).get('events',[]):
                if (event.get('reason')=='ErrImageNeverPull' and '"'+image+'"' in event.get('message','')
                    and 'pull policy of Never' in event.get('message','')):return True
    return False


def recovery_evidence(report):
    """Match the injected fault to its own observations, independently of success."""
    fault = report.get('fault') or {}
    mode = fault.get('mode')
    conditions = report['conditions']
    deployment = conditions['initial_deployment']['uid']
    start = _timestamp(fault.get('server_requested_at') or fault.get('requested_at'))
    end = _timestamp(report.get('server_ended_at') or report.get('ended_at'))
    manual = bool(fault.get('operator_restore_at'))
    censored = fault.get('automatic_recovery_censored_at_seconds') is not None
    cutoff = _timestamp(fault.get('operator_restore_at')) or end
    native = report['configuration'].startswith('native_')
    expected_cell = ('native_' if native else 'assisted_') + (mode or '')
    relevant = []
    for incident in report['events']['incidents']:
        data = incident['data']
        detected = _timestamp(data.get('detected_at'))
        if start is None or detected is None or cutoff is None or not start <= detected <= cutoff:
            continue
        if data.get('deployment_uid') != deployment or not (_diagnoses(data) & FAULT_DIAGNOSES.get(mode, set())):
            continue
        if mode == 'bad_rollout':
            if fault.get('deployment_uid') != deployment:
                continue
            if data['type'] == 'unhealthy_deployment' and data.get('pod_uid') != deployment:
                continue
        elif not fault.get('pod_uid') or data.get('pod_uid') != fault['pod_uid']:
            continue
        relevant.append(incident)
    relevant.sort(key=lambda i: _timestamp(i['data']['detected_at']))
    ids = [i['id'] for i in relevant]
    actions = [a for a in report['events']['actions'] if a['incident_id'] in ids]
    verified = [a for a in actions if a['outcome'] == 'verified_recovered'
                and (a['actor'], a['action']) in {('cloudops-healer', 'delete_unhealthy_pod'),
                                                 ('cloudops-rollback', 'restore_verified_template')} and any(
        i['id'] == a['incident_id'] and i['data'].get('action_id') == a['id'] and i['status'] == 'resolved'
        for i in relevant)]
    failed = [a for a in actions if a['outcome'] in {'failed', 'failed_scale_request'}]
    load = conditions['load']
    planned = sum(s['seconds'] for s in load['stages'])
    active_end = sum(s['seconds'] for s in load['stages'] if s['name'] != 'quiet')
    finish = report['locust_completion']
    validation = report['validation']
    protocol = {
        'full_profile': finish['elapsed_seconds'] >= planned - .5,
        'raw_counts_match': (validation['raw_request_rows'] == finish['locust_requests']
                             and validation['raw_failure_rows'] == finish['locust_failures']
                             and validation['measured_request_rows'] > 0),
        'fault_during_load': load['warmup_seconds'] <= fault.get('elapsed_seconds', -1) < active_end,
        'expected_fault': (mode == 'unhealthy' if report['scenario'] == 'integrated'
                           else mode in FAULT_DIAGNOSES and report['configuration'] == expected_cell),
        'target_deployment': fault.get('deployment_uid') == deployment,
        'healing_policy_observed': conditions.get('healing_enabled') is (not native),
    }
    checks = {'matched_target_diagnosis_and_time': bool(ids)}
    pressure_achieved=None
    last_injection = start
    if mode in {'crash', 'repeated', 'unhealthy', 'unresponsive'}:
        expected = 'crash' if mode == 'repeated' else mode
        jobs = fault.get('jobs', [])
        applied = {j['id'] for j in jobs if j.get('id') and j.get('status') == 'applied'
                   and j.get('kind') == 'fault' and j.get('mode') == expected
                   and j.get('pod_uid') == fault.get('pod_uid') and j.get('pod') == fault.get('pod')
                   and start is not None and end is not None and _timestamp(j.get('applied_at')) is not None
                   and start <= _timestamp(j['applied_at']) <= end}
        protocol['applied_fault_receipts'] = (bool(fault.get('pod_uid')) and len(applied) == len(jobs)
                                              and len(applied) >= (2 if mode == 'repeated' else 1))
        if applied:
            last_injection = max(_timestamp(j['applied_at']) for j in jobs if j.get('id') in applied)
        if mode == 'repeated':
            checks['repeated_failure_diagnosed'] = any('repeated_failure' in _diagnoses(i['data']) for i in relevant)
    elif mode in {'cpu_pressure', 'memory_pressure'}:
        target = fault.get('pressure_target', {})
        protocol['pressure_target_owned'] = (bool(fault.get('pod_uid')) and target.get('uid') == fault.get('pod_uid')
                                           and target.get('deployment_uid') == deployment and target.get('ready') is True)
        protocol['pressure_exec_completed'] = report['validation'].get('pressure_exec_exit_code') == 0
        checks['pressure_incident_evidence'] = any(_pressure_observed(i, mode) for i in relevant)
        samples=report['validation'].get('pressure_samples',{})
        protocol['pressure_measurements_available']=len(samples)>=2 or checks['pressure_incident_evidence']
        pressure_achieved=_sustained_pressure(samples) or checks['pressure_incident_evidence']
        if not pressure_achieved:
            checks['matched_target_diagnosis_and_time']=None
            checks['pressure_incident_evidence']=None
            checks['no_pressure_diagnosis_without_sustained_threshold']=not bool(ids)
    elif mode == 'bad_rollout':
        protocol['local_bad_image_applied'] = (fault.get('rollback_enabled') is (not native)
                                               and bad_rollout_applied(report,relevant))
        checks['deployment_failure_observed'] = any(i['data']['type'] == 'unhealthy_deployment' for i in relevant)
        if native:
            checks['operator_restore_recorded'] = manual and censored
    if native:
        checks['native_no_custom_remediation'] = not actions

    # A verified recovery is separate from the experimental observation. An
    # unresolved episode, operator intervention or expiry must stay visible.
    protocol_passed = all(protocol.values())
    resolved = protocol_passed and bool(ids) and all(
        i['status'] == 'resolved' and i['data'].get('recovery_seconds') is not None
        and _timestamp(i['data'].get('recovered_at')) is not None and i['data'].get('recovery_actor')
        and i['data'].get('verification', {}).get('healthy_observations', 0) >= 2 for i in relevant)
    if resolved and max(_timestamp(i['data']['recovered_at']) for i in relevant) < last_injection:
        resolved = False
    actors = sorted({i['data']['recovery_actor'] for i in relevant if i['data'].get('recovery_actor')})
    verified_ids = {a['id'] for a in verified}
    if any((i['data'].get('recovery_actor') or '').startswith('cloudops_')
           and (i['data'].get('rollback_action_id') or i['data'].get('action_id')) not in verified_ids for i in relevant):
        resolved = False
    if mode == 'bad_rollout' and not any(a['actor'] == 'cloudops-rollback' and a['action'] == 'restore_verified_template'
                                          and a.get('payload', {}).get('verified_template_digest') for a in verified):
        resolved = False
    if manual or censored:
        resolved = False
        actors = []  # Raw incident attribution after operator cleanup remains in events.
        verified_ids.clear()
    checks['verified_recovery_or_native_censor'] = resolved or (mode == 'bad_rollout' and native and manual and censored)
    if pressure_achieved is False:checks['verified_recovery_or_native_censor']=None
    checks['no_failed_recovery_actions'] = not failed
    first = relevant[0]['data'] if relevant else None
    evidence = {
        'protocol': protocol, 'protocol_passed': protocol_passed,
        'checks': checks, 'passed': protocol_passed and all(v is not False for v in checks.values()), 'incident_ids': ids,
        'condition_achieved':pressure_achieved,
        'not_applicable_reason':('Sustained pressure threshold was not observed; no detection or recovery episode applies.' if pressure_achieved is False else None),
        'action_ids': [a['id'] for a in actions], 'verified_action_ids': sorted(verified_ids),
        'failed_action_ids': [a['id'] for a in failed], 'recovery_actors': actors,
        'verified_recovery': resolved, 'operator_restore': manual, 'censored': censored,
    }
    metrics = {
        'failure_detection_seconds': first.get('detection_seconds') if first else None,
        'detection_from_injection_request_seconds': _timestamp(first['detected_at']) - _timestamp(fault['requested_at']) if first else None,
        'recovery_seconds': max(i['data']['recovery_seconds'] for i in relevant) if resolved else None,
        'successful_recovery_actions': len(verified_ids), 'unsuccessful_recovery_actions': len(failed),
    }
    return evidence, metrics


def scaled_request_uids(directory, report):
    """Require a successful UID that coexisted with both original routed pods."""
    initial = {p['uid'] for p in report['conditions']['initial_pods']}
    expanded = set()
    with (directory / 'telemetry.jsonl').open(encoding='utf-8') as stream:
        for line in stream:
            sample = json.loads(line)
            if (sample.get('desired_replicas') or 0) <= 2 or (sample.get('ready_replicas') or 0) <= 2:
                continue
            eligible = {b['uid'] for b in sample.get('backends', []) if b['eligible']}
            ready = {p['uid'] for p in sample.get('pods', []) if p['ready']}
            if len(initial) == 2 and initial <= eligible & ready:
                expanded.update((eligible & ready) - initial)
    load = report['conditions']['load']
    end = sum(s['seconds'] for s in load['stages'])
    with (directory / 'requests.csv').open(encoding='utf-8', newline='') as stream:
        return sorted({row['backend_uid'] for row in csv.DictReader(stream)
                       if row['backend_uid'] in expanded and row['success'] == '1'
                       and load['warmup_seconds'] <= float(row['request_start_elapsed_seconds']) < end})


class Experiment:
    def __init__(self):
        manage.require_owner();self.stack=ExitStack();self.token=admin_token();self.active_process=None
        self.manager_url=self.stack.enter_context(tunnel('service/cloudops-manager',port=18084,remote=8081))
        self.router_url=self.stack.enter_context(tunnel('service/cloudops-router',port=18085,remote=8080))
        self.client=self.stack.enter_context(httpx.Client(base_url=self.manager_url+'/api/v1',headers={'Authorization':'Bearer '+self.token},trust_env=False,timeout=150))
        self.probe=self.stack.enter_context(httpx.Client(base_url=self.router_url,trust_env=False,timeout=3))
        self.initial_nodes={n['name']:n['uid'] for n in self.get('/overview')['infrastructure']['nodes']}
        self.source_revision=manage.run(['git','rev-parse','HEAD'],quiet=True).strip()

    def call(self,method,path,body=None,**kwargs):
        reply=self.client.request(method,path,json=body,**kwargs);reply.raise_for_status()
        body=reply.json();self.last_server_at=body['observed_at'];return body['data']
    def get(self,path,**kwargs):return self.call('GET',path,**kwargs)
    def wait(self,fn,timeout=150):
        end=time.monotonic()+timeout
        while time.monotonic()<end:
            value=fn()
            if value:return value
            time.sleep(3)
        raise TimeoutError('Benchmark condition did not become valid')
    def baseline(self,count=2):
        data=self.get('/overview');infra=data['infrastructure'];dep=infra['deployment']
        pods=infra['pods']
        routed={b['uid'] for b in (data['routing'] or {}).get('backends',[]) if b['eligible']}
        stable=(infra['complete'] and dep and dep['desired']==dep['ready']==dep['available']==count
                and len(pods)==len(routed)==count and routed=={p['uid'] for p in pods if p['ready']}
                and data['active_incidents']==0)
        return data if stable else None
    def matched_baseline(self, data):
        """Repair one misplaced replica before measurement, using a UID-bound eviction."""
        infrastructure = data['infrastructure']
        pods = infrastructure['pods']
        if matched_worker_placement(pods):
            return data, None
        if len(pods) != 2 or len({p['node'] for p in pods}) != 1:
            raise RuntimeError('Unexpected sample topology; refusing placement repair')
        pod = min(pods, key=lambda entry: entry['name'])
        if pod['node'] not in {'cloudops-worker', 'cloudops-worker2'}:
            raise RuntimeError('Neither sample replica is on an expected worker')
        self.check_pod(pod['name'], pod['uid'], infrastructure['deployment']['uid'])
        eviction = {
            'apiVersion': 'policy/v1', 'kind': 'Eviction',
            'metadata': {'name': pod['name'], 'namespace': 'cloudops'},
            'deleteOptions': {'preconditions': {'uid': pod['uid']}},
        }
        uri = '/api/v1/namespaces/cloudops/pods/' + pod['name'] + '/eviction'
        subprocess.run([*manage.KUBE, 'create', '--raw', uri, '-f', '-'],
                       input=json.dumps(eviction), text=True, capture_output=True,
                       cwd=ROOT, timeout=40, check=True)

        def observe_spread():
            baseline = self.baseline()
            if baseline and matched_worker_placement(baseline['infrastructure']['pods']):
                return baseline
            return None

        self.wait(observe_spread, 120)
        # Expire pretrial traffic and reset router counters after the replacement.
        time.sleep(40)
        self.reset_routing_observations()
        return self.wait(observe_spread, 70), {
            'evicted_uid': pod['uid'], 'previous_node': pod['node'], 'observed_at': utc(),
        }

    def reset_routing_observations(self):
        receipt = httpx.post(self.router_url + '/admin/reset-observations',
                             headers={'X-CloudOps-Token': self.token}, trust_env=False, timeout=10)
        receipt.raise_for_status()
        self.routing_reset = receipt.json()

    def policy(self,mode='fixed',**kwargs):return self.call('PUT','/scaling',{'mode':mode,**POLICY,**kwargs})
    def prepare(self,scenario,configuration):
        if RESTORE_PLAN.exists():
            plan=json.loads(RESTORE_PLAN.read_text(encoding='utf-8'))
            self.restore_template(plan['template'],plan['deployment_uid'])
            manage.kube('rollout','status','deployment/cloudops-sample','-n','cloudops','--timeout=180s',quiet=True)
            RESTORE_PLAN.unlink()
        self.environment=observe(ROOT)
        if self.environment['host_available_bytes']<256*1024**2 or self.environment['disk_free_bytes']<2*1024**3:
            raise RuntimeError('Benchmark resource preflight needs 256MiB host headroom and 2GiB disk; core topology is preserved')
        self.call('DELETE','/tests/traffic');self.policy()
        self.call('POST','/tests/window',{'enabled':False,'confirm':True})
        self.call('PUT','/healing',{'enabled':scenario=='integrated' or configuration=='assisted'})
        self.call('PUT','/advanced/policy',{'rollback_enabled':False})
        self.call('PUT','/integrations/config',{'enabled':scenario in {'healing','integrated'},'confirm':True})
        self.call('PUT','/routing',{'strategy':configuration if scenario=='routing' else 'adaptive'})
        self.wait(self.baseline,180)
        # Old 30s Prometheus rates/EWMA expire; no historical records are erased.
        quiet_until=time.monotonic()+(8 if scenario=='pilot' else 40)
        while time.monotonic()<quiet_until:time.sleep(2)
        self.reset_routing_observations()
        return self.wait(self.baseline,90)

    def snapshot(self,elapsed):
        data=self.get('/overview');infra=data['infrastructure'];dep=infra['deployment'] or {}
        pods=infra['pods'];valid=bool(pods) and all(p['usage']['available'] for p in pods)
        try:availability=self.probe.get('/identity').status_code
        except httpx.HTTPError:availability=0
        raw={k:float(v['value']) if v.get('value') is not None else None for k,v in data['metrics'].items() if isinstance(v,dict)}
        return {'utc':utc(),'elapsed_seconds':elapsed,'observed_at':data['observed_at'],'resource_complete':valid,
            'desired_replicas':dep.get('desired'),'ready_replicas':dep.get('ready'),'available_replicas':dep.get('available'),
            'application_cpu_cores':sum(p['usage']['cpu_cores'] for p in pods) if valid else None,
            'application_memory_bytes':sum(p['usage']['memory_bytes'] for p in pods) if valid else None,
            'rps':raw.get('rps'),'latency_seconds':raw.get('latency'),'p95_seconds':raw.get('p95'),
            'availability_status':availability,'scaling_mode':data['scaling']['policy']['mode'],'leader':data['scaling']['leader'],
            'routing_strategy':(data['routing'] or {}).get('strategy'),'backends':(data['routing'] or {}).get('backends',[]),
            'pods':pods,'nodes':infra['nodes'],'active_incidents':data['active_incidents'],'errors':data['errors'],'management_errors':data['management_errors']}

    def histories(self,baseline):
        result={}
        for name,last in baseline.items():
            rows=[];offset=0
            for _ in range(100):
                page=self.get('/history/'+name,params={'limit':100,'offset':offset})
                current=page['items'];rows.extend(r for r in current if r['id']>last)
                if not current or min(r['id'] for r in current)<=last or offset+len(current)>=page['total']:break
                offset+=len(current)
            else:raise RuntimeError('Run event history exceeds explicit pagination budget')
            result[name]=list({r['id']:r for r in rows}.values())
        return result

    def config(self,scenario,configuration,repetition):
        if scenario=='integrated':
            stages=[{'name':n,'seconds':s,'users':u} for n,s,u in [('warmup',20,1),('normal',20,1),('ramp',20,4),('spike',20,12),('heavy',40,12),('decreasing',20,3),('quiet',130,0)]]
            path='/work?delay_ms=200&cpu_ms=5'
        elif scenario=='scaling':
            stages=[{'name':n,'seconds':s,'users':u} for n,s,u in [('warmup',30,1),('normal',30,1),('ramp',30,4),('spike',30,12),('heavy',60,12),('decreasing',30,3),('quiet',150,0)]]
            path='/work?delay_ms=200&cpu_ms=5'
        elif scenario=='routing':
            stages=[{'name':'warmup','seconds':30,'users':8},{'name':'unequal_backends','seconds':90,'users':8}]
            path='/work?delay_ms=50&cpu_ms=50'
        elif scenario=='healing':
            stages=[{'name':'warmup','seconds':20,'users':4},{'name':'failure_under_load','seconds':160,'users':4}]
            path='/work?delay_ms=100&cpu_ms=5'
        else:
            stages=[{'name':'warmup','seconds':5,'users':1},{'name':'pilot','seconds':15,'users':2}];path='/work?delay_ms=100&cpu_ms=5'
        return {'host':self.router_url,'path':path,'stages':stages,'warmup_seconds':stages[0]['seconds'],'wait_seconds':.05,'seed':20261214+repetition}

    def run(self,scenario,configuration,repetition,fault=None):
        allowed={'pilot':{'fixed'},'scaling':{'fixed','hpa','custom'},'routing':{'round_robin','least_connections','adaptive'},'healing':{'native','assisted'},'integrated':{'adaptive'}}
        if configuration not in allowed.get(scenario,set()) or not 1<=repetition<=1000:raise ValueError('Invalid matched experiment configuration')
        if fault and scenario!='healing':raise ValueError('Explicit fault selection is reserved for healing comparisons; integrated uses unhealthy')
        identifier=f'{scenario}-{configuration}-{repetition}-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')+'-'+uuid.uuid4().hex[:4]
        directory=RESULTS/identifier;directory.mkdir(parents=True)
        config=self.config(scenario,configuration,repetition)
        try:
            if (manage.WORK/'benchmarks.stop').exists():raise InterruptedError('Explicit benchmark stop flag')
            before=self.prepare(scenario,configuration)
        except BaseException as error:
            write_json(directory/'result.json',{'schema_version':1,'id':identifier,'scenario':scenario,'configuration':configuration,'repetition':repetition,
                'started_at':utc(),'ended_at':utc(),'status':'interrupted' if isinstance(error,(KeyboardInterrupt,InterruptedError)) else 'failed','duration_seconds':0,'conditions':{'stage':'preflight','requested_fault':fault},'metrics':{},
                'per_pod_distribution':{},'events':{'incidents':[],'actions':[],'decisions':[],'events':[]},'validation':{'experiment_started':False},
                'limitations':['No measurement took place because preflight failed'],'artifact_manifest':[],'error':type(error).__name__+': '+str(error)})
            if scenario=='healing':
                failed=json.loads((directory/'result.json').read_text(encoding='utf-8'));failed['configuration']=configuration+'_'+(fault or 'unhealthy');write_json(directory/'result.json',failed)
            raise
        for field,name in [('requests_csv','requests.csv'),('started_json','started.json'),('finished_json','finished.json')]:config[field]=str(directory/name)
        report={'schema_version':1,'id':identifier,'scenario':scenario,'configuration':configuration+'_'+(fault or 'unhealthy') if scenario=='healing' else configuration,'repetition':repetition,'started_at':utc(),'ended_at':None,'status':'running',
            'duration_seconds':sum(s['seconds'] for s in config['stages'])-config['warmup_seconds'],
            'conditions':{'protocol_version':('cloudops-laptop-v2-recovery-evidence' if scenario in {'healing','integrated'} else 'cloudops-laptop-v1'),'source_revision':self.source_revision,'harness_hashes':{p:hashlib.sha256((ROOT/p).read_bytes()).hexdigest() for p in ('scripts/benchmark.py','benchmarks/locustfile.py','benchmarks/analysis.py')},'routing_reset':self.routing_reset,'load':{k:v for k,v in config.items() if not k.endswith('_json') and k!='requests_csv'},'policy':POLICY,
                'environment':self.environment,
                'initial_nodes':self.initial_nodes,'initial_deployment':before['infrastructure']['deployment'],'initial_pods':before['infrastructure']['pods'],
                'healing_enabled':scenario=='integrated' or configuration=='assisted','local_cloud_enabled':scenario in {'healing','integrated'},
                'images':{}},
            'limitations':['Single laptop/shared Docker VM; closed-loop users provide matched concurrency, not a fixed offered request arrival rate.','Availability is sampled /identity success, distinct from workload request success and Kubernetes readiness.','CPU/memory integrals use fresh application-pod observations only; gaps retain explicit coverage.'],
            'metrics':{},'artifact_manifest':[],'per_pod_distribution':{},
            'events':{name:[] for name in ('incidents','actions','decisions','events')},
            'validation':{'experiment_started':False}}
        process=None;conditioning=None;original_template=None;pressure_process=None
        try:
            write_json(directory/'config.json',config);write_json(directory/'result.json',report)
            # Keep only project image identifiers, never arbitrary manifests or env.
            deployments=json.loads(manage.kube('get','deployments','-A','-o','json',quiet=True))['items']
            report['conditions']['images']={d['metadata']['namespace']+'/'+d['metadata']['name']:[c['image'] for c in d['spec']['template']['spec']['containers']] for d in deployments if d['metadata']['namespace'].startswith('cloudops')}
            baseline={name:max((r['id'] for r in self.get('/history/'+name+'?limit=1')['items']),default=0) for name in report['events']}
            if scenario in {'healing','integrated'} and fault!='bad_rollout':
                self.call('POST','/tests/window',{'enabled':True,'confirm':True,'duration_seconds':300})
                self.wait(self.baseline,90)
            if scenario in {'scaling','integrated'}:self.policy(configuration if scenario=='scaling' else 'custom')
            actual_baseline, placement_repair = self.matched_baseline(self.wait(self.baseline,90))
            report['conditions']['routing_reset'] = self.routing_reset
            if placement_repair:
                report['conditions']['placement_repair'] = placement_repair
            report['conditions']['initial_pods']=actual_baseline['infrastructure']['pods']
            report['conditions']['initial_deployment']=actual_baseline['infrastructure']['deployment']
            if actual_baseline['healing_enabled']!=report['conditions']['healing_enabled']:
                raise RuntimeError('The observed healing policy differs from the selected trial')
            report['conditions']['healing_enabled']=actual_baseline['healing_enabled']
            expected_mode=configuration if scenario=='scaling' else 'custom' if scenario=='integrated' else 'fixed'
            self.owner_check(expected_mode)
            report['conditions']['active_policy']=self.get('/scaling')['policy']
            report['conditions']['hpa_at_start']=json.loads(manage.kube('get','hpa','-n','cloudops','-o','json',quiet=True))['items']
            report['conditions']['runtime_image_ids']={p['metadata']['namespace']+'/'+p['metadata']['name']:[c.get('imageID') for c in p.get('status',{}).get('containerStatuses',[])] for p in json.loads(manage.kube('get','pods','-A','-o','json',quiet=True))['items'] if p['metadata']['namespace'].startswith('cloudops')}
            if scenario=='integrated':
                cloud=self.get('/integrations')
                if not cloud['connected'] or not all((cloud.get('services') or {}).get(s) for s in ('s3','sqs','sns','logs')):raise RuntimeError('Integrated experiment requires all four actual local cloud services before measurement')
                report['conditions']['local_cloud_start']={'connected':cloud['connected'],'observed_at':cloud['observed_at'],'services':sorted(cloud['services'])}
            if scenario=='routing':
                # Real bounded CPU contention on one known owned pod creates
                # heterogeneous service times without invented per-pod metrics.
                pod=next(p for p in actual_baseline['infrastructure']['pods'] if p['node']=='cloudops-worker')
                self.check_pod(pod['name'],pod['uid'])
                code='import hashlib,time,json; started=time.monotonic(); end=started+145; value=b"cloudops-conditioning"\nprint(json.dumps({"stage":"started","at":time.time()}),flush=True)\nwhile time.monotonic()<end: value=hashlib.sha256(value).digest()\nprint(json.dumps({"stage":"finished","at":time.time(),"elapsed_seconds":time.monotonic()-started}),flush=True)'
                conditioning_started=time.monotonic()
                with (directory/'conditioning.jsonl').open('w',encoding='utf-8') as output:
                    conditioning=subprocess.Popen([*manage.KUBE,'exec','-n','cloudops',pod['name'],'--','python','-c',code],stdout=output,stderr=subprocess.DEVNULL)
                self.check_pod(pod['name'],pod['uid'])
                report['conditions']['conditioned_backend']={'name':pod['name'],'uid':pod['uid'],'node':pod['node'],'method':'bounded real SHA256 CPU contention; 145-second maximum; existing 500m CPU limit'}
            environment=os.environ.copy();environment['CLOUDOPS_BENCH_CONFIG']=str(directory/'config.json');environment['PYTHONHASHSEED']='0'
            log=(manage.WORK/(identifier+'-locust.log')).open('w',encoding='utf-8')
            process=subprocess.Popen([str(manage.PYTHON),'-X','utf8','-m','locust','-f',str(ROOT/'benchmarks/locustfile.py'),'--headless','--only-summary','--stop-timeout','7','--csv',str(directory/'locust'),'--csv-full-history','--host',self.router_url,'--loglevel','WARNING'],cwd=ROOT,env=environment,stdout=log,stderr=subprocess.STDOUT)
            self.active_process=process
            self.wait(lambda:(directory/'started.json').exists() or (process.poll() is not None and (_ for _ in ()).throw(RuntimeError('Locust did not start; inspect ignored log'))),40)
            start_epoch=json.loads((directory/'started.json').read_text(encoding='utf-8'))['epoch']
            report['workload_started_at']=json.loads((directory/'started.json').read_text(encoding='utf-8'))['utc']
            report['validation']['experiment_started']=True
            write_json(directory/'result.json',report)
            fault_applied=False;deadline=time.monotonic()+sum(s['seconds'] for s in config['stages'])+45
            next_repeat=0;repeat_count=0;native_restored=False
            next_owner_check=0
            with (directory/'telemetry.jsonl').open('a',encoding='utf-8') as stream:
                while process.poll() is None:
                    elapsed=time.time()-start_epoch
                    if (manage.WORK/'benchmarks.stop').exists():raise InterruptedError('Explicit benchmark stop flag')
                    if time.monotonic()>deadline:raise TimeoutError('Locust bounded duration exceeded')
                    try:
                        row=self.snapshot(elapsed)
                        if not all(n['ready'] for n in row['nodes']):raise RuntimeError('Node readiness lost during experiment')
                        if {n['name']:n['uid'] for n in row['nodes']}!=self.initial_nodes:raise RuntimeError('Node identity changed')
                        if any(n['conditions'].get('MemoryPressure')=='True' for n in row['nodes']):raise RuntimeError('Actual node memory pressure')
                        if row['scaling_mode']!=expected_mode:raise RuntimeError('Scaling mode changed during a matched trial')
                        if elapsed>=next_owner_check:
                            row['owner_check']=self.owner_check(expected_mode);next_owner_check=elapsed+30
                    except httpx.TransportError as error:
                        row={'utc':utc(),'elapsed_seconds':elapsed,'error':type(error).__name__}
                    stream.write(json.dumps(row,allow_nan=False)+'\n');stream.flush()
                    write_json(manage.WORK/'benchmark-progress.json',{'run_id':identifier,'scenario':scenario,'configuration':configuration,'repetition':repetition,'elapsed_seconds':round(elapsed,1),'planned_seconds':sum(s['seconds'] for s in config['stages']),'ready':row.get('ready_replicas'),'desired':row.get('desired_replicas'),'at':utc()})
                    inject_at=75 if scenario=='integrated' else config['warmup_seconds']+10
                    if scenario in {'healing','integrated'} and elapsed>inject_at and not fault_applied:
                        selected=fault or 'unhealthy'
                        target=report['conditions']['initial_deployment']['uid']
                        report['fault']={'mode':selected,'requested_at':utc(),'elapsed_seconds':elapsed,'deployment_uid':target}
                        if selected!='bad_rollout':
                            pod=next(p for p in self.get('/overview')['infrastructure']['pods'] if p['ready'])
                            report['fault'].update(pod=pod['name'],pod_uid=pod['uid'],requested_at=utc(),server_requested_at=self.last_server_at)
                        if selected in {'crash','unresponsive','unhealthy','repeated'}:
                            applied=self.call('POST','/tests/fault',{'pod_uid':pod['uid'],'mode':'crash' if selected=='repeated' else selected,'duration_seconds':30,'confirm':True})
                            report['fault'].update(job=applied,jobs=[applied],observed_injections=1)
                            next_repeat=elapsed+16;repeat_count=1
                        elif selected in {'cpu_pressure','memory_pressure'}:
                            if selected=='cpu_pressure':code='import time,hashlib; end=time.monotonic()+75; v=b"actual-pressure"\nwhile time.monotonic()<end: v=hashlib.sha256(v).digest()'
                            else:
                                usage=pod['usage']
                                if not usage['available'] or usage['memory_bytes']>56*1024**2:raise RuntimeError('Memory-pressure preflight requires actual baseline at most 56MiB to retain headroom')
                                allocation=min(80*1024**2,max(1,110*1024**2-int(usage['memory_bytes'])))
                                code=f'import time; b=bytearray({allocation}); b[::4096]=b"x"*len(b[::4096]); time.sleep(65)'
                                report['fault'].update(allocated_memory_bytes=allocation,baseline_memory_bytes=usage['memory_bytes'],target_total_memory_bytes=110*1024**2)
                            checked=self.check_pod(pod['name'],pod['uid'],target)
                            report['fault'].update(pressure_target=checked,requested_at=utc())
                            pressure_process=subprocess.Popen([*manage.KUBE,'exec','-n','cloudops',pod['name'],'--','python','-c',code],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                            report['fault']['pressure_bound_seconds']=75 if selected=='cpu_pressure' else 65
                        elif selected=='bad_rollout':
                            dep=json.loads(manage.kube('get','deployment','cloudops-sample','-n','cloudops','-o','json',quiet=True))
                            container=dep['spec']['template']['spec']['containers'][0]
                            if dep['metadata']['uid']!=target or container['name']!='sample' or container['imagePullPolicy']!='Never':
                                raise RuntimeError('Rollout target or local-only image policy changed')
                            original_template=dep['spec']['template']
                            write_json(RESTORE_PLAN,{'deployment_uid':dep['metadata']['uid'],'template':original_template,'run_id':identifier,'saved_at':utc()})
                            policy=self.call('PUT','/advanced/policy',{'rollback_enabled':configuration=='assisted','critical_after_seconds':180})
                            report['fault'].update(rollback_enabled=policy['rollback_enabled'],requested_at=utc(),server_requested_at=self.last_server_at)
                            missing='cloudops-invalid:benchmark-'+uuid.uuid4().hex[:10]
                            changed=json.loads(manage.kube('patch','deployment','cloudops-sample','-n','cloudops','--type=json','-o','json','-p',json.dumps([
                                {'op':'test','path':'/metadata/uid','value':dep['metadata']['uid']},
                                {'op':'test','path':'/spec/template/spec/containers/0/imagePullPolicy','value':'Never'},
                                {'op':'test','path':'/spec/template/spec/containers/0/name','value':'sample'},
                                {'op':'test','path':'/spec/template/spec/containers/0/image','value':container['image']},
                                {'op':'replace','path':'/spec/template/spec/containers/0/image','value':missing}]),quiet=True))
                            observed=changed['spec']['template']['spec']['containers'][0]
                            report['fault']['patch_receipt']={'deployment_uid':changed['metadata']['uid'],'generation':changed['metadata']['generation'],'container':observed['name'],'image':observed['image'],'image_pull_policy':observed['imagePullPolicy'],'elapsed_seconds':time.time()-start_epoch}
                            report['fault'].update(missing_local_image=missing,applied_at=utc())
                            native_cutoff=time.monotonic()+90
                        fault_applied=True
                        write_json(directory/'result.json',report)
                    if fault=='repeated' and fault_applied and repeat_count<4 and elapsed>=next_repeat:
                        same=next((p for p in self.get('/overview')['infrastructure']['pods'] if p['uid']==report['fault']['pod_uid'] and p['ready']),None)
                        if same:
                            applied=self.call('POST','/tests/fault',{'pod_uid':same['uid'],'mode':'crash','duration_seconds':30,'confirm':True})
                            repeat_count+=1;next_repeat=elapsed+16
                            report['fault']['jobs'].append(applied)
                            report['fault']['observed_injections']=repeat_count
                            write_json(directory/'result.json',report)
                    if fault=='bad_rollout' and configuration=='native' and fault_applied and not native_restored and time.monotonic()>=native_cutoff:
                        restored=self.restore_template(original_template,report['fault']['deployment_uid'])
                        if restored:
                            report['fault'].update(automatic_recovery_censored_at_seconds=90,operator_restore_at=restored)
                        native_restored=True
                        write_json(directory/'result.json',report)
                    time.sleep(5)
            log.close();self.active_process=None
            if not (directory/'finished.json').exists():raise RuntimeError('No actual Locust completion marker')
            finish=json.loads((directory/'finished.json').read_text(encoding='utf-8'))
            report.update(calculate(directory,config));report['locust_exit_code']=process.returncode;report['locust_completion']=finish
            report['validation']['experiment_started']=True
            with (directory/'requests.csv').open(encoding='utf-8',newline='') as raw:
                report['validation']['raw_failure_rows']=sum(r['success']!='1' for r in csv.DictReader(raw))
            if scenario not in {'healing','integrated'} and report['validation']['raw_request_rows']!=finish['locust_requests']:
                raise AssertionError('Raw CSV/Locust request count mismatch')
            report['events']=self.histories(baseline)
            report['status']='completed';report['ended_at']=utc();report['server_ended_at']=self.last_server_at
            if pressure_process is not None:
                self.finish_pressure(pressure_process,report)
                pressure_process=None
                report['validation']['pressure_samples']=pressure_samples(directory,report['fault'])
            self.enrich(report)
            if scenario=='integrated':
                try:self.verify_integrated(report,baseline,directory)
                except (httpx.HTTPError,TimeoutError) as error:
                    report['validation']['integrated'].update(passed=False,verification_error=type(error).__name__)
            if scenario in {'healing','integrated'}:
                evidence=report['validation']['healing']
                if not evidence['protocol_passed']:
                    missing=[k for k,valid in evidence['protocol'].items() if not valid]
                    report.update(status='failed',error='Fault protocol checks failed: '+', '.join(missing))
                elif not report['validation'][scenario]['passed']:
                    report['limitations'].append('Valid fault trial with failed functional checks. Measurements and individual outcomes are retained.')
        except BaseException as error:
            report.update(status='interrupted' if isinstance(error,(KeyboardInterrupt,InterruptedError)) else 'failed',ended_at=utc(),error=type(error).__name__+': '+str(error))
            write_json(directory/'result.json',report)
            raise
        finally:
            if process is not None and process.poll() is None:process.terminate();process.wait(timeout=15)
            self.active_process=None
            if conditioning is not None:
                # Exec command's remote CPU work has its own 145s wall bound;
                # terminating kubectl alone does not promise remote termination.
                # Remote command duration and local kubectl completion differ:
                # allow bounded setup/stream-close grace without extending CPU work.
                remaining=max(0,180-(time.monotonic()-conditioning_started))
                if remaining>0:
                    try:conditioning.wait(timeout=remaining)
                    except subprocess.TimeoutExpired:report['conditioning_cleanup']='Remote self-expiry bound reached; inspect pod before another trial'
                report.setdefault('validation',{})['conditioning_exit_code']=conditioning.poll()
                observations=[json.loads(line) for line in (directory/'conditioning.jsonl').read_text(encoding='utf-8').splitlines() if line]
                finished=next((r for r in observations if r.get('stage')=='finished'),None)
                report['validation']['conditioning_observations']=observations
                if conditioning.poll()!=0 or not finished or finished['elapsed_seconds']<145:
                    report['status']='failed';report['error']='Controlled unequal-backend load did not complete successfully'
            if pressure_process is not None:self.finish_pressure(pressure_process,report)
            try:
                if original_template:
                    restored=self.restore_template(original_template,report['fault']['deployment_uid'])
                    if restored:
                        report['fault'].setdefault('operator_restore_at',restored)
                        if report['status']=='completed':self.enrich(report)
                self.policy();self.call('POST','/tests/window',{'enabled':False,'confirm':True});self.wait(self.baseline,180)
                if original_template:RESTORE_PLAN.unlink(missing_ok=True)
            except Exception as error:
                report['cleanup_error']=type(error).__name__+': '+str(error)
                if report['status']=='completed':
                    report.update(status='failed',error='Benchmark cleanup failed; measurements retained')
            write_json(directory/'result.json',report)
        print(json.dumps({'run':identifier,'status':report['status'],'requests':report['metrics'].get('requests'),'failures':report['metrics'].get('failed_requests'),'p95_ms':report['metrics'].get('p95_latency_ms')}),flush=True)
        return report

    @staticmethod
    def finish_pressure(process,report):
        try:process.wait(timeout=85)
        except subprocess.TimeoutExpired:report['pressure_cleanup']='Remote work has a hard-coded 75s maximum; inspect before continuing'
        report['validation']['pressure_exec_exit_code']=process.poll()

    def check_pod(self,name,uid,deployment_uid=None):
        from cloudops.manager.recovery import owned_pods,ready
        pod=json.loads(manage.kube('get','pod',name,'-n','cloudops','-o','json',quiet=True))
        dep=json.loads(manage.kube('get','deployment','cloudops-sample','-n','cloudops','-o','json',quiet=True))
        rs=json.loads(manage.kube('get','rs','-n','cloudops','-o','json',quiet=True))['items']
        if pod['metadata']['uid']!=uid or not owned_pods(dep,rs,[pod]) or not ready(pod):
            raise RuntimeError('Selected pod UID, readiness or owner changed')
        if deployment_uid and dep['metadata']['uid']!=deployment_uid:
            raise RuntimeError('Selected pod deployment UID changed')
        return {'uid':uid,'deployment_uid':dep['metadata']['uid'],'ready':True,'checked_at':utc()}

    def owner_check(self,expected_mode):
        hpas=json.loads(manage.kube('get','hpa','-n','cloudops','-o','json',quiet=True))['items']
        if expected_mode=='hpa':
            if len(hpas)!=1 or hpas[0]['metadata']['name']!='cloudops-sample' or hpas[0]['spec']['scaleTargetRef']['name']!='cloudops-sample':raise RuntimeError('Expected exclusive named native HPA owner was not observed')
        elif hpas:raise RuntimeError('Competing HPA invalidates a fixed/custom comparison')
        return {'at':utc(),'mode':expected_mode,'hpa_count':len(hpas),'exclusive':True}

    def restore_template(self,template,uid):
        current=json.loads(manage.kube('get','deployment','cloudops-sample','-n','cloudops','-o','json',quiet=True))
        if current['metadata']['uid']!=uid:raise RuntimeError('Deployment owner changed; refuse benchmark cleanup')
        if current['spec']['template']!=template:
            manage.kube('patch','deployment','cloudops-sample','-n','cloudops','--type=json','-p',json.dumps([
                {'op':'test','path':'/metadata/uid','value':uid},{'op':'test','path':'/metadata/resourceVersion','value':current['metadata']['resourceVersion']},
                {'op':'replace','path':'/spec/template','value':template}]),quiet=True)
            return utc()
        return None

    def enrich(self,report):
        samples=report['timeseries']
        stages=report['conditions']['load']['stages']
        automatic=report['scenario']=='integrated' or (report['scenario']=='scaling' and report['configuration'] in {'custom','hpa'})
        rises=[s for s in samples if automatic and (s.get('desired_replicas') or 0)>2]
        report['metrics']['first_scale_up_from_workload_start_seconds']=rises[0]['elapsed_seconds'] if rises else None
        quiet_at=sum(s['seconds'] for s in stages if s['name']!='quiet')
        downs=[s for s in samples if rises and s['elapsed_seconds']>rises[0]['elapsed_seconds']
               and s['elapsed_seconds']>=quiet_at and s.get('desired_replicas')==2]
        report['metrics']['scale_down_to_two_after_quiet_seconds']=downs[0]['elapsed_seconds']-quiet_at if downs else None
        if report['scenario'] not in {'healing','integrated'}:
            report['validation']['incident_ids']=[]
            report['metrics'].update(failure_detection_seconds=None,recovery_seconds=None,
                                     detection_from_injection_request_seconds=None)
            return
        healing,metrics=recovery_evidence(report)
        report['validation'].update(healing=healing,incident_ids=healing['incident_ids'])
        report['metrics'].update(metrics)
        if healing['operator_restore'] or healing['censored']:
            note='Operator template restoration is cleanup. Automatic recovery duration is unavailable.'
            if note not in report['limitations']:report['limitations'].append(note)

    def verify_integrated(self,report,baseline,directory):
        """Post-measurement evidence, with custom ownership retained for downscale."""
        from cloudops.local_cloud import LocalCloud,HOST_ENDPOINT
        from cloudops.integrations import encoded
        from botocore.exceptions import BotoCoreError,ClientError
        validations={'protocol_passed':report['validation']['healing']['protocol_passed'],'passed':False}
        report['validation']['integrated']=validations
        times=report['timeseries']
        validations['automatic_scale_up_observed']=any((s.get('desired_replicas') or 0)>2 for s in times)
        report['validation']['scaled_successful_pod_uids']=scaled_request_uids(directory,report)
        validations['new_pod_received_successful_requests']=bool(report['validation']['scaled_successful_pod_uids'])
        try:
            stable=self.wait(self.baseline,150)
            validations['custom_automatic_scale_down']=stable['scaling']['policy']['mode']=='custom'
            report['post_measurement_stable_at']=utc()
        except TimeoutError:validations['custom_automatic_scale_down']=False
        report['events']=self.histories(baseline);self.enrich(report)
        decisions=[d for d in report['events']['decisions'] if d['actor']=='cloudops-scaler' and d['mode']=='custom' and d['outcome']=='verified_ready']
        validations['persisted_verified_custom_scale_up']=any(d['desired']>d['current'] for d in decisions)
        validations['persisted_verified_custom_scale_down']=any(d['desired']<d['current'] for d in decisions)
        report['validation']['integrated_scale_decision_ids']=[d['id'] for d in decisions if d['desired']!=d['current']]
        healing=report['validation']['healing']
        incidents=[i for i in report['events']['incidents'] if i['id'] in healing['incident_ids']]
        recovered=next((i for i in incidents if i['data'].get('type')=='unready'),None)
        validations['matching_incident_resolved']=bool(recovered and healing['verified_recovery'])
        validations['healing_checks_passed']=healing['passed']
        validations['recovery_actors']=healing['recovery_actors']
        validations['verified_recovery_action_ids']=healing['verified_action_ids']
        if recovered:
            event_id=f"incidents:{recovered['id']}:open"
            try:
                receipt=self.wait(lambda:next((r for r in self.get('/integrations')['journal']['receipts'] if r['event_id']==event_id and r['state']=='processed'),None),120)
                validations['sns_sqs_processed']=receipt['event_id']==event_id and receipt['attempts']>=1 and receipt['error'] is None;report['cloud_receipt']=receipt
                published=next((r for r in self.get('/integrations')['journal']['notifications'] if r['event_id']==event_id),None)
                report['cloud_publication']=published
                validations['published_delivery_stages']=bool(published) and all(published['stages'].get(s) for s in ('s3','logs','sns'))
                key='incidents/'+event_id.replace(':','-')+'.json'
                archived=self.get('/integrations/archive',params={'key':key})
                content=archived['content']
                validations['s3_matching_pod_uid']=archived['key']==key and content['event_id']==event_id and content['kind']=='incidents' and content['record']['id']==recovered['id'] and content['record']['data']['pod_uid']==report['fault']['pod_uid'] and hashlib.sha256(encoded(content)).hexdigest()==archived['sha256']
                report['cloud_incident_object']=archived
                with tunnel('service/floci',namespace='cloudops-services',port=18666,remote=4566,ready_path='/_floci/health'):
                    sdk=LocalCloud(HOST_ENDPOINT)
                    try:
                        events=sdk.client('logs').filter_log_events(logGroupName='cloudops-management',filterPattern='"'+event_id+'"')['events']
                        matching=[]
                        for event in events:
                            payload=json.loads(event['message'])
                            record=payload.get('record',{})
                            if (payload.get('event_id')==event_id and payload.get('kind')=='incidents'
                                and record.get('id')==recovered['id']
                                and record.get('data',{}).get('pod_uid')==report['fault']['pod_uid']):
                                matching.append(event)
                        validations['cloudwatch_matching_event']=bool(matching)
                        report['cloud_log_events']=matching
                    finally:sdk.close()
            except (httpx.HTTPError,TimeoutError,OSError,RuntimeError,ValueError,KeyError,TypeError,BotoCoreError,ClientError) as error:
                validations['cloud_delivery_error']=type(error).__name__
        validations['passed']=all(validations.get(k) is True for k in ('healing_checks_passed','automatic_scale_up_observed','new_pod_received_successful_requests','custom_automatic_scale_down','persisted_verified_custom_scale_up','persisted_verified_custom_scale_down','matching_incident_resolved','sns_sqs_processed','published_delivery_stages','s3_matching_pod_uid','cloudwatch_matching_event'))

    def close(self):
        try:
            self.policy();self.call('POST','/tests/window',{'enabled':False,'confirm':True})
            self.call('PUT','/healing',{'enabled':True});self.call('PUT','/routing',{'strategy':'adaptive'})
            self.call('PUT','/advanced/policy',{'rollback_enabled':False,'critical_after_seconds':180})
            self.call('PUT','/integrations/config',{'enabled':True,'confirm':True})
        finally:self.stack.close()


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--scenario',choices=['pilot','scaling','routing','healing','integrated'],default='pilot');parser.add_argument('--configuration',default='fixed');parser.add_argument('--repetition',type=int,default=1);parser.add_argument('--fault',choices=['crash','unresponsive','unhealthy','repeated','cpu_pressure','memory_pressure','bad_rollout']);args=parser.parse_args()
    if args.configuration not in {'fixed','hpa','custom','round_robin','least_connections','adaptive','native','assisted'}:raise ValueError('Unsupported configuration')
    with exclusive():
        experiment=Experiment()
        try:experiment.run(args.scenario,args.configuration,args.repetition,args.fault)
        finally:experiment.close()


if __name__=='__main__':main()
