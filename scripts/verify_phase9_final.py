"""Read-only final access, SDK log delivery, least privilege and policy audit."""
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import time
import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import manage
from scripts.runtime_support import admin_token, tunnel
from cloudops.local_cloud import LocalCloud, HOST_ENDPOINT


def main(phase='9'):
    if str(phase) not in {'9','10','11'}:raise ValueError('Unsupported final verification phase')
    manage.require_owner()
    report = {'observed_at': datetime.now(timezone.utc).isoformat(), 'passed': False, 'checks': []}
    report['runtime_image']=json.loads(manage.kube('get','deployment','cloudops-manager','-n','cloudops-management','-o','json',quiet=True))['spec']['template']['spec']['containers'][0]['image']
    def check(name, valid, detail=None):
        report['checks'].append({'name': name, 'passed': bool(valid), 'detail': detail})
        print(name + ': ' + str(bool(valid)), flush=True)
        if not valid: raise AssertionError(name)
    try:
        with tunnel('service/cloudops-manager', port=18084, remote=8081) as url, httpx.Client(base_url=url, trust_env=False, headers={'Authorization': 'Bearer '+admin_token()}, timeout=30) as client:
            def get(path):
                reply = client.get('/api/v1'+path); reply.raise_for_status(); return reply.json()['data']
            end = time.monotonic()+100
            while True:
                overview, cloud, advanced = get('/overview'), get('/integrations'), get('/advanced')
                dep = overview['infrastructure']['deployment']
                if overview['infrastructure']['complete'] and dep['ready']==dep['desired']==dep['available']==2 and overview['active_incidents']==0 and cloud['connected'] and cloud['journal']['outbox'].get('pending',0)==0: break
                if time.monotonic()>end: raise TimeoutError('Final baseline did not become fresh/connected/drained')
                time.sleep(3)
            check('Fresh two-replica baseline across both workers', len({p['node'] for p in overview['infrastructure']['pods'] if p['ready']})==2, overview['infrastructure'])
            historical=ROOT/'work/phase3-nodes-before.json'
            if historical.exists():
                originals=json.loads(historical.read_text(encoding='utf-8'))['items']
                check('Original three kind node UIDs preserved', {n['name']:n['uid'] for n in overview['infrastructure']['nodes']}=={n['metadata']['name']:n['metadata']['uid'] for n in originals})
            check('Default policies and disabled fault window', overview['scaling']['policy']['mode']=='fixed' and overview['routing']['strategy']=='adaptive' and overview['testing']['state']=='disabled' and not advanced['policy']['rollback_enabled'] and advanced['policy']['critical_after_seconds']==180, advanced)
            check('No active incidents or collector errors', overview['active_incidents']==0 and not overview['errors'], overview)
            check('Optional cloud connected and delivery queue drained', cloud['connected'] and not cloud['journal']['failed'], cloud)
            queue=cloud['services']['sqs']
            check('Current SQS and dead-letter queues empty', all(int(queue['attributes'].get(k,0))==0 for k in ('ApproximateNumberOfMessages','ApproximateNumberOfMessagesNotVisible')) and int(queue['dead_letter'].get('ApproximateNumberOfMessages',0))==0)
            for path in ('/', '/docs', '/openapi.json', '/docs-assets/swagger-ui.css', '/docs-assets/swagger-ui-bundle.js'):
                reply=client.get(path); check('Local asset '+path, reply.status_code==200 and len(reply.content)>50)
            docs=client.get('/docs').text
            check('Swagger references only local assets', 'cdn.jsdelivr' not in docs and 'unpkg.com' not in docs and '/docs-assets/swagger-ui-bundle.js' in docs)
        with tunnel('service/floci', namespace='cloudops-services', port=18666, remote=4566, ready_path='/_floci/health'):
            sdk=LocalCloud(HOST_ENDPOINT)
            try:
                events=sdk.client('logs').filter_log_events(logGroupName='cloudops-management', filterPattern='"kubernetes_pod_log"').get('events', [])
                records=[json.loads(e['message']) for e in events]
                check('Actual application pod logs delivered to local CloudWatch', bool(records) and all(r['record'].get('source')=='kubernetes_pod_log' and r['record'].get('namespace')=='cloudops' and r['record'].get('pod_uid') and r['record'].get('container')=='sample' and r['record'].get('timestamp') and r['record'].get('message') for r in records), records[-10:])
            finally: sdk.close()
        for namespace,resource,expected in [('cloudops','pods/log',True),('kube-system','pods/log',False),('cloudops','secrets',False)]:
            # kubectl treats pods/log as resource/name, not a subresource.
            target=['pods','--subresource=log'] if resource=='pods/log' else [resource]
            reply=subprocess.run([*manage.KUBE,'auth','can-i','get',*target,'-n',namespace,'--as=system:serviceaccount:cloudops-management:cloudops-manager'],capture_output=True,text=True)
            check('Manager RBAC '+namespace+'/'+resource, (reply.stdout.strip()=='yes')==expected and reply.returncode==(0 if expected else 1), reply.stdout.strip())
        hpas=json.loads(manage.kube('get','hpa','-n','cloudops','-o','json',quiet=True))['items']
        check('No competing HPA', not hpas)
        with httpx.Client(trust_env=False,timeout=15) as client:
            for port,path in [(18080,'/identity'),(18081,'/identity'),(18083,'/health/ready'),(18090,'/-/ready')]:
                reply=client.get(f'http://127.0.0.1:{port}{path}')
                check('Loopback access '+str(port),reply.status_code==200)
        report['passed']=True
    finally:
        (ROOT/f'evidence/phase{phase}-final-state.json').write_text(json.dumps(report,indent=2,default=str)+'\n',encoding='utf-8')


if __name__=='__main__': main(sys.argv[1] if len(sys.argv)>1 else '9')
