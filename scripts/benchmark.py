"""Owned, sequential Locust trials with raw evidence and restartable checkpoints.

No cloud accounts, arbitrary targets, competing controllers or synthetic data.
"""
import argparse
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
from benchmarks.environment import observe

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
        reply=self.client.request(method,path,json=body,**kwargs);reply.raise_for_status();return reply.json()['data']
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
        return data if infra['complete'] and dep and dep['desired']==dep['ready']==dep['available']==count and len([b for b in (data['routing'] or {}).get('backends',[]) if b['eligible']])==count and data['active_incidents']==0 else None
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
        receipt=httpx.post(self.router_url+'/admin/reset-observations',headers={'X-CloudOps-Token':self.token},trust_env=False,timeout=10)
        receipt.raise_for_status();self.routing_reset=receipt.json()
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
        try:before=self.prepare(scenario,configuration)
        except BaseException as error:
            write_json(directory/'result.json',{'schema_version':1,'id':identifier,'scenario':scenario,'configuration':configuration,'repetition':repetition,
                'started_at':utc(),'ended_at':utc(),'status':'failed','duration_seconds':0,'conditions':{'stage':'preflight','requested_fault':fault},'metrics':{},
                'per_pod_distribution':{},'events':{'incidents':[],'actions':[],'decisions':[],'events':[]},'validation':{'experiment_started':False},
                'limitations':['No measurement took place because preflight failed'],'artifact_manifest':[],'error':type(error).__name__+': '+str(error)})
            if scenario=='healing':
                failed=json.loads((directory/'result.json').read_text(encoding='utf-8'));failed['configuration']=configuration+'_'+(fault or 'unhealthy');write_json(directory/'result.json',failed)
            raise
        for field,name in [('requests_csv','requests.csv'),('started_json','started.json'),('finished_json','finished.json')]:config[field]=str(directory/name)
        report={'schema_version':1,'id':identifier,'scenario':scenario,'configuration':configuration+'_'+(fault or 'unhealthy') if scenario=='healing' else configuration,'repetition':repetition,'started_at':utc(),'ended_at':None,'status':'running',
            'duration_seconds':sum(s['seconds'] for s in config['stages'])-config['warmup_seconds'],
            'conditions':{'protocol_version':'cloudops-laptop-v1','source_revision':self.source_revision,'harness_hashes':{p:hashlib.sha256((ROOT/p).read_bytes()).hexdigest() for p in ('scripts/benchmark.py','benchmarks/locustfile.py','benchmarks/analysis.py')},'routing_reset':self.routing_reset,'load':{k:v for k,v in config.items() if not k.endswith('_json') and k!='requests_csv'},'policy':POLICY,
                'environment':self.environment,
                'initial_nodes':self.initial_nodes,'initial_deployment':before['infrastructure']['deployment'],'initial_pods':before['infrastructure']['pods'],
                'healing_enabled':scenario=='integrated' or configuration=='assisted','local_cloud_enabled':scenario in {'healing','integrated'},
                'images':json.loads(manage.kube('get','deployments','-A','-o','json',quiet=True))['items']},
            'limitations':['Single laptop/shared Docker VM; closed-loop users provide matched concurrency, not a fixed offered request arrival rate.','Availability is sampled /identity success, distinct from workload request success and Kubernetes readiness.','CPU/memory integrals use fresh application-pod observations only; gaps retain explicit coverage.'],
            'metrics':{},'artifact_manifest':[]}
        # Keep only named project image identifiers, not arbitrary manifests/env.
        report['conditions']['images']={d['metadata']['namespace']+'/'+d['metadata']['name']:[c['image'] for c in d['spec']['template']['spec']['containers']] for d in report['conditions']['images'] if d['metadata']['namespace'].startswith('cloudops')}
        baseline={name:max((r['id'] for r in self.get('/history/'+name+'?limit=1')['items']),default=0) for name in ('incidents','actions','decisions','events')}
        write_json(directory/'config.json',config);write_json(directory/'result.json',report)
        process=None;conditioning=None;original_template=None;pressure_process=None
        try:
            if scenario in {'healing','integrated'} and fault!='bad_rollout':
                self.call('POST','/tests/window',{'enabled':True,'confirm':True,'duration_seconds':300})
                self.wait(self.baseline,90)
            if scenario in {'scaling','integrated'}:self.policy(configuration if scenario=='scaling' else 'custom')
            actual_baseline=self.wait(self.baseline,90)
            report['conditions']['initial_pods']=actual_baseline['infrastructure']['pods']
            report['conditions']['initial_deployment']=actual_baseline['infrastructure']['deployment']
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
                pod=next(p for p in before['infrastructure']['pods'] if p['node']=='cloudops-worker')
                self.check_pod(pod['name'],pod['uid'])
                code='import hashlib,time; end=time.monotonic()+145; value=b"cloudops-conditioning"\nwhile time.monotonic()<end: value=hashlib.sha256(value).digest()'
                conditioning=subprocess.Popen([*manage.KUBE,'exec','-n','cloudops',pod['name'],'--','python','-c',code],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                self.check_pod(pod['name'],pod['uid'])
                report['conditions']['conditioned_backend']={'name':pod['name'],'uid':pod['uid'],'node':pod['node'],'method':'bounded real SHA256 CPU contention; 145-second maximum; existing 500m CPU limit'}
            environment=os.environ.copy();environment['CLOUDOPS_BENCH_CONFIG']=str(directory/'config.json');environment['PYTHONHASHSEED']='0'
            log=(manage.WORK/(identifier+'-locust.log')).open('w',encoding='utf-8')
            process=subprocess.Popen([str(manage.PYTHON),'-X','utf8','-m','locust','-f',str(ROOT/'benchmarks/locustfile.py'),'--headless','--only-summary','--stop-timeout','7','--csv',str(directory/'locust'),'--csv-full-history','--host',self.router_url,'--loglevel','WARNING'],cwd=ROOT,env=environment,stdout=log,stderr=subprocess.STDOUT)
            self.active_process=process
            self.wait(lambda:(directory/'started.json').exists() or (process.poll() is not None and (_ for _ in ()).throw(RuntimeError('Locust did not start; inspect ignored log'))),40)
            start_epoch=json.loads((directory/'started.json').read_text(encoding='utf-8'))['epoch']
            report['workload_started_at']=json.loads((directory/'started.json').read_text(encoding='utf-8'))['utc']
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
                        pod=next(p for p in self.get('/overview')['infrastructure']['pods'] if p['ready'])
                        report['fault']={'pod':pod['name'],'pod_uid':pod['uid'],'mode':fault or 'unhealthy','requested_at':utc(),'elapsed_seconds':elapsed}
                        selected=fault or 'unhealthy'
                        if selected in {'crash','unresponsive','unhealthy','repeated'}:
                            applied=self.call('POST','/tests/fault',{'pod_uid':pod['uid'],'mode':'crash' if selected=='repeated' else selected,'duration_seconds':30,'confirm':True})
                            report['fault']['job']=applied
                            next_repeat=elapsed+16;repeat_count=1
                        elif selected in {'cpu_pressure','memory_pressure'}:
                            if selected=='cpu_pressure':code='import time,hashlib; end=time.monotonic()+75; v=b"actual-pressure"\nwhile time.monotonic()<end: v=hashlib.sha256(v).digest()'
                            else:
                                usage=pod['usage']
                                if not usage['available'] or usage['memory_bytes']>56*1024**2:raise RuntimeError('Memory-pressure preflight requires actual baseline at most 56MiB to retain headroom')
                                allocation=min(80*1024**2,max(1,110*1024**2-int(usage['memory_bytes'])))
                                code=f'import time; b=bytearray({allocation}); b[::4096]=b"x"*len(b[::4096]); time.sleep(65)'
                                report['fault'].update(allocated_memory_bytes=allocation,baseline_memory_bytes=usage['memory_bytes'],target_total_memory_bytes=110*1024**2)
                            pressure_process=subprocess.Popen([*manage.KUBE,'exec','-n','cloudops',pod['name'],'--','python','-c',code],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                            report['fault']['pressure_bound_seconds']=75 if selected=='cpu_pressure' else 65
                        elif selected=='bad_rollout':
                            dep=json.loads(manage.kube('get','deployment','cloudops-sample','-n','cloudops','-o','json',quiet=True))
                            original_template=dep['spec']['template'];report['fault']['deployment_uid']=dep['metadata']['uid']
                            write_json(RESTORE_PLAN,{'deployment_uid':dep['metadata']['uid'],'template':original_template,'run_id':identifier,'saved_at':utc()})
                            self.call('PUT','/advanced/policy',{'rollback_enabled':configuration=='assisted','critical_after_seconds':180})
                            missing='cloudops-invalid:benchmark-'+uuid.uuid4().hex[:10]
                            manage.kube('patch','deployment','cloudops-sample','-n','cloudops','--type=json','-p',json.dumps([
                                {'op':'test','path':'/metadata/uid','value':dep['metadata']['uid']},
                                {'op':'replace','path':'/spec/template/spec/containers/0/image','value':missing}]),quiet=True)
                            report['fault']['missing_local_image']=missing
                        fault_applied=True
                        write_json(directory/'result.json',report)
                    if fault=='repeated' and fault_applied and repeat_count<4 and elapsed>=next_repeat:
                        same=next((p for p in self.get('/overview')['infrastructure']['pods'] if p['uid']==report['fault']['pod_uid'] and p['ready']),None)
                        if same:
                            self.call('POST','/tests/fault',{'pod_uid':same['uid'],'mode':'crash','duration_seconds':30,'confirm':True})
                            repeat_count+=1;next_repeat=elapsed+16
                            report['fault']['observed_injections']=repeat_count
                    if fault=='bad_rollout' and configuration=='native' and fault_applied and not native_restored and elapsed>=report['fault']['elapsed_seconds']+90:
                        report['fault']['automatic_recovery_censored_at_seconds']=90
                        report['fault']['operator_restore_at']=utc()
                        self.restore_template(original_template,report['fault']['deployment_uid'])
                        native_restored=True
                    time.sleep(5)
            log.close();self.active_process=None
            if not (directory/'finished.json').exists():raise RuntimeError('No actual Locust completion marker')
            finish=json.loads((directory/'finished.json').read_text(encoding='utf-8'))
            report.update(calculate(directory,config));report['locust_exit_code']=process.returncode;report['locust_completion']=finish
            if report['validation']['raw_request_rows']!=finish['locust_requests']:raise AssertionError('Raw CSV/Locust request count mismatch')
            report['events']=self.histories(baseline)
            report['status']='completed';report['ended_at']=utc()
            self.enrich(report)
            if scenario=='integrated':
                self.verify_integrated(report,baseline)
                if not report['validation']['integrated']['passed']:
                    report['status']='failed';report['error']='Integrated acceptance checks failed; actual request measurements retained'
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
                remaining=150-(time.time()-start_epoch) if 'start_epoch' in locals() else 150
                if remaining>0:
                    try:conditioning.wait(timeout=remaining)
                    except subprocess.TimeoutExpired:report['conditioning_cleanup']='Remote self-expiry bound reached; inspect pod before another trial'
                report.setdefault('validation',{})['conditioning_exit_code']=conditioning.poll()
                if conditioning.poll()!=0:
                    report['status']='failed';report['error']='Controlled unequal-backend load did not complete successfully'
            if pressure_process is not None:
                try:pressure_process.wait(timeout=85)
                except subprocess.TimeoutExpired:report['pressure_cleanup']='Remote work has a hard-coded 75s maximum; inspect before continuing'
                report.setdefault('validation',{})['pressure_exec_exit_code']=pressure_process.poll()
            try:
                if original_template:self.restore_template(original_template,report['fault']['deployment_uid'])
                self.policy();self.call('POST','/tests/window',{'enabled':False,'confirm':True});self.wait(self.baseline,180)
                if original_template:RESTORE_PLAN.unlink(missing_ok=True)
            except Exception as error:report['cleanup_error']=type(error).__name__+': '+str(error)
            write_json(directory/'result.json',report)
        print(json.dumps({'run':identifier,'status':report['status'],'requests':report['metrics'].get('requests'),'failures':report['metrics'].get('failed_requests'),'p95_ms':report['metrics'].get('p95_latency_ms')}),flush=True)
        return report

    def check_pod(self,name,uid):
        from cloudops.manager.recovery import owned_pods
        pod=json.loads(manage.kube('get','pod',name,'-n','cloudops','-o','json',quiet=True))
        dep=json.loads(manage.kube('get','deployment','cloudops-sample','-n','cloudops','-o','json',quiet=True))
        rs=json.loads(manage.kube('get','rs','-n','cloudops','-o','json',quiet=True))['items']
        if pod['metadata']['uid']!=uid or not owned_pods(dep,rs,[pod]):raise RuntimeError('Conditioning pod UID/owner changed')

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

    def enrich(self,report):
        samples=report['timeseries'];warmup=report['conditions']['load']['warmup_seconds']
        rises=[s for s in samples if s.get('desired_replicas',0)>2]
        report['metrics']['first_scale_up_from_workload_start_seconds']=rises[0]['elapsed_seconds'] if rises else None
        quiet_at=sum(s['seconds'] for s in report['conditions']['load']['stages'] if s['name']!='quiet')
        downs=[s for s in samples if s['elapsed_seconds']>=quiet_at and s.get('desired_replicas')==2]
        report['metrics']['scale_down_to_two_after_quiet_seconds']=downs[0]['elapsed_seconds']-quiet_at if downs else None
        incident_ids=[]
        for incident in report['events']['incidents']:
            if report.get('fault') and (incident['data'].get('pod_uid')==report['fault']['pod_uid'] or (report['fault'].get('mode')=='bad_rollout' and incident['data'].get('deployment_uid')==report['fault'].get('deployment_uid'))):
                incident_ids.append(incident['id'])
        relevant=[i for i in report['events']['incidents'] if i['id'] in incident_ids]
        detections=[i['data']['detection_seconds'] for i in relevant if i['data'].get('detection_seconds') is not None]
        recoveries=[i['data']['recovery_seconds'] for i in relevant if i['data'].get('recovery_seconds') is not None]
        first=min(relevant,key=lambda i:i['data'].get('detected_at','')) if relevant else None
        report['metrics']['failure_detection_seconds']=first['data'].get('detection_seconds') if first else None
        report['metrics']['recovery_seconds']=max(recoveries) if recoveries else None
        if report.get('fault'):
            requested=datetime.fromisoformat(report['fault']['requested_at']).timestamp()
            delays=[datetime.fromisoformat(i['data']['detected_at'].replace('Z','+00:00')).timestamp()-requested for i in relevant]
            report['metrics']['detection_from_injection_request_seconds']=min(delays) if delays else None
            if report['fault'].get('automatic_recovery_censored_at_seconds'):
                report['metrics']['recovery_seconds']=None
                report['limitations'].append('Native Kubernetes does not automatically roll back a failed image deployment. Automatic recovery is right-censored at 90s; explicit operator template restoration is cleanup, not native/custom recovery success.')
        report['metrics']['successful_recovery_actions']=sum(a['outcome']=='verified_recovered' for a in report['events']['actions'])
        report['metrics']['unsuccessful_recovery_actions']=sum(a['outcome']=='failed' for a in report['events']['actions'])
        report['validation']['incident_ids']=incident_ids

    def verify_integrated(self,report,baseline):
        """Post-measurement evidence, with custom ownership retained for downscale."""
        from cloudops.local_cloud import LocalCloud,HOST_ENDPOINT
        from cloudops.integrations import encoded
        validations={}
        report['validation']['integrated']=validations
        times=report['timeseries'];initial={p['name'] for p in report['conditions']['initial_pods']}
        validations['automatic_scale_up_observed']=any((s.get('desired_replicas') or 0)>2 for s in times)
        validations['new_pod_received_successful_requests']=any(n not in initial and n!='none' and count>0 for n,count in report['successful_per_pod_distribution'].items())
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
        incidents=[i for i in report['events']['incidents'] if i['data'].get('pod_uid')==report['fault']['pod_uid']]
        recovered=next((i for i in incidents if i['status']=='resolved' and i['data'].get('recovery_seconds') is not None and i['data'].get('type')=='unready'),None)
        validations['matching_incident_resolved']=recovered is not None
        if recovered:
            event_id=f"incidents:{recovered['id']}:open"
            try:
                receipt=self.wait(lambda:next((r for r in self.get('/integrations')['journal']['receipts'] if r['event_id']==event_id and r['state']=='processed'),None),120)
                validations['sns_sqs_processed']=receipt['event_id']==event_id and receipt['attempts']>=1 and receipt['error'] is None;report['cloud_receipt']=receipt
                published=next((r for r in self.get('/integrations')['journal']['notifications'] if r['event_id']==event_id),None)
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
                        payloads=[json.loads(e['message']) for e in events]
                        validations['cloudwatch_matching_event']=any(p.get('event_id')==event_id and p.get('kind')=='incidents' and p.get('record',{}).get('data',{}).get('pod_uid')==report['fault']['pod_uid'] for p in payloads);report['cloud_log_events']=events
                    finally:sdk.close()
            except (httpx.HTTPError,TimeoutError) as error:
                validations['cloud_delivery_error']=type(error).__name__+': '+str(error)
        validations['passed']=all(validations.get(k) is True for k in ('automatic_scale_up_observed','new_pod_received_successful_requests','custom_automatic_scale_down','persisted_verified_custom_scale_up','persisted_verified_custom_scale_down','matching_incident_resolved','sns_sqs_processed','published_delivery_stages','s3_matching_pod_uid','cloudwatch_matching_event'))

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
