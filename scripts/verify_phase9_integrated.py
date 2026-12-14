"""Traffic→adaptive→scale→rendered UI→failure→recovery→local cloud workflow.

The browser checkpoints are written only after actual rendered observations.
No screenshots, metric values or successful outcomes are synthesized here.
"""
from datetime import datetime,timezone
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


def main():
    manage.require_owner()
    report={"started_at":datetime.now(timezone.utc).isoformat(),"passed":False,"checks":[]}
    flags={s:ROOT/f"work/phase9-dashboard-{s}.ok" for s in ('scaled','recovered')}
    for path in flags.values():path.unlink(missing_ok=True)
    def check(name,valid,detail=None):
        report['checks'].append({'name':name,'passed':bool(valid),'detail':detail})
        print(name+': '+str(bool(valid)),flush=True)
        if not valid:raise AssertionError(name)
    def stage(name,detail=None):
        (ROOT/'work/phase9-integrated-stage.json').write_text(json.dumps({'stage':name,'at':datetime.now(timezone.utc).isoformat(),'detail':detail},indent=2),encoding='utf-8')
    def wait(fn,timeout=180):
        end=time.monotonic()+timeout
        while time.monotonic()<end:
            value=fn()
            if value:return value
            time.sleep(2)
        raise TimeoutError('Integrated condition timed out')
    headers={'Authorization':'Bearer '+admin_token()}
    try:
        with tunnel('service/cloudops-manager',port=18084,remote=8081) as url,httpx.Client(base_url=url+'/api/v1',headers=headers,trust_env=False,timeout=150) as c:
            def call(method,path,body=None,**kw):
                r=c.request(method,path,json=body,**kw);r.raise_for_status();return r.json()['data']
            def get(path,**kw):return call('GET',path,**kw)
            def healthy(count):
                data=get('/overview');dep=data['infrastructure']['deployment']
                return data if data['infrastructure']['complete'] and dep and dep['desired']==dep['ready']==dep['available']==count and len([b for b in data['routing']['backends'] if b['eligible']])==count else None
            def incidents():return get('/history/incidents?limit=100')['items']
            call('PUT','/scaling',{'mode':'fixed','fixed_replicas':2})
            call('POST','/tests/window',{'enabled':True,'confirm':True,'duration_seconds':300})
            wait(lambda:healthy(2))
            call('PUT','/routing',{'strategy':'adaptive'})
            job=call('POST','/tests/traffic',{'profile':'increased','concurrency':6,'duration_seconds':180})
            call('PUT','/scaling',{'mode':'custom','min_replicas':2,'max_replicas':3,'rps_per_pod':2.,'scale_up_cooldown':10,'scale_down_cooldown':15,'stabilization_seconds':20})
            scaled=wait(lambda:healthy(3),100)
            check('Real adaptive traffic triggers custom two-to-three scaling',scaled['metrics']['rps']['value']>0 and scaled['routing']['strategy']=='adaptive',scaled)
            stage('waiting_for_scaled_dashboard',{'traffic_job':job['id'],'replicas':3})
            wait(lambda:flags['scaled'].exists(),120)
            check('Rendered dashboard observed actual scaled workload',True,json.loads(flags['scaled'].read_text(encoding='utf-8')))
            pod=next(p for p in scaled['infrastructure']['pods'] if p['ready'])
            baseline={i['id'] for i in incidents()}
            call('POST','/tests/fault',{'pod_uid':pod['uid'],'mode':'unhealthy','duration_seconds':30,'confirm':True})
            stage('fault_applied',{'pod':pod['name'],'uid':pod['uid']})
            def recovered():return next((i for i in incidents() if i['id'] not in baseline and i['data'].get('pod_uid')==pod['uid'] and i['status']=='resolved'),None)
            incident=wait(recovered,110)
            stable=wait(lambda:healthy(3),60)
            check('Failure detected and verified recovery restores routed capacity',incident['data']['recovery_seconds'] is not None and stable['infrastructure']['deployment']['ready']==3,incident)
            stage('waiting_for_recovered_dashboard',{'incident_id':incident['id']})
            wait(lambda:flags['recovered'].exists(),120)
            check('Rendered incident timeline observed verified recovery',True,json.loads(flags['recovered'].read_text(encoding='utf-8')))
            event_id=f"incidents:{incident['id']}:open"
            receipt=wait(lambda:next((r for r in get('/integrations')['journal']['receipts'] if r['event_id']==event_id and r['state']=='processed'),None),60)
            check('Integrated incident delivered through SNS and SQS',bool(receipt),receipt)
            archived=get('/integrations/archive',params={'key':'incidents/'+event_id.replace(':','-')+'.json'})
            check('Integrated incident S3 object matches actual pod identity',archived['content']['record']['data']['pod_uid']==pod['uid'],archived)
            with tunnel('service/floci',namespace='cloudops-services',port=18666,remote=4566,ready_path='/_floci/health'):
                sdk=LocalCloud(HOST_ENDPOINT)
                try:
                    logs=sdk.client('logs').filter_log_events(logGroupName='cloudops-management',filterPattern='"'+event_id+'"')['events']
                    check('Integrated incident retrievable from CloudWatch Logs',bool(logs),logs)
                finally:sdk.close()
            call('DELETE','/tests/traffic')
            actual_job=next(j for j in get('/tests')['jobs'] if j['id']==job['id'])
            check('Actual successful traffic reaches multiple pods',actual_job['responses'].get('200',0)>0 and len(actual_job['successful_pod_distribution'])>=3,actual_job)
            stage('waiting_for_downscale')
            down=wait(lambda:healthy(2),150)
            check('Custom controller scales down after actual demand stops',down['scaling']['policy']['mode']=='custom')
            call('PUT','/scaling',{'mode':'fixed','fixed_replicas':2})
            call('POST','/tests/window',{'enabled':False,'confirm':True})
            final=wait(lambda:healthy(2),90)
            check('Final application, monitoring and optional cloud remain functional',get('/integrations')['connected'] and final['testing']['state']=='disabled')
            report.update(incident=incident,actual_job=actual_job,final_snapshot=final,passed=True)
            stage('complete')
    except Exception as error:
        report['error']=str(error);stage('failed',type(error).__name__)
        raise
    finally:
        try:
            with tunnel('service/cloudops-manager',port=18084,remote=8081) as url,httpx.Client(base_url=url+'/api/v1',headers=headers,trust_env=False,timeout=150) as c:
                c.delete('/tests/traffic')
                c.put('/scaling',json={'mode':'fixed','fixed_replicas':2})
                c.post('/tests/window',json={'enabled':False,'confirm':True})
        except Exception as error:report['cleanup_error']=type(error).__name__
        (ROOT/'evidence/phase9-integrated-verification.json').write_text(json.dumps(report,indent=2,default=str)+'\n',encoding='utf-8')
        print(json.dumps({'passed':report['passed'],'checks':len(report['checks'])}),flush=True)


if __name__=='__main__':main()
