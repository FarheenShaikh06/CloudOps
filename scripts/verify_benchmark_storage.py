"""Live Linux artifact containment and actual pilot persistence/security checks."""
from datetime import datetime,timezone
import hashlib
import json
import sys
import httpx
from scripts import manage
from scripts.runtime_support import admin_token,tunnel


def main():
    manage.require_owner()
    report={'observed_at':datetime.now(timezone.utc).isoformat(),'passed':False,'checks':[]}
    def check(name,value):
        report['checks'].append({'name':name,'passed':bool(value)})
        if not value:raise AssertionError(name)
    try:
        for name in ('cloudops-manager','cloudops-router'):
            deployment=json.loads(manage.kube('get','deployment',name,'-n','cloudops-management','-o','json',quiet=True))
            container=deployment['spec']['template']['spec']['containers'][0]
            check(name+' actual readiness and liveness probes configured',container['readinessProbe']['httpGet']['path']=='/health/ready' and container['livenessProbe']['httpGet']['path']=='/health/live' and deployment['status'].get('availableReplicas')==1)
        namespace=json.loads(manage.kube('get','namespace','cloudops-services','-o','json',quiet=True))
        check('Floci namespace enforces restricted Pod Security',namespace['metadata']['labels'].get('pod-security.kubernetes.io/enforce')=='restricted')
        code='''from pathlib import Path
from tempfile import TemporaryDirectory
import json
from cloudops.manager.store import Store
from cloudops.benchmark_results import BenchmarkResults,BenchmarkResultError
with TemporaryDirectory(prefix='containment-verification-',dir='/data/benchmarks') as directory:
    temporary=Path(directory)
    outside=temporary/'outside';outside.mkdir()
    source=BenchmarkResults(Store(temporary/'state.db'),temporary/'artifacts')
    (source.root/'linked-run').symlink_to(outside,target_is_directory=True)
    refused=False
    try:source.write_artifact('linked-run','requests.csv',b'containment probe only')
    except BenchmarkResultError:refused=True
    print(json.dumps({'linux_symlink_refused':refused,'outside_unchanged':not list(outside.iterdir())}))
'''
        result=json.loads(manage.kube('exec','-n','cloudops-management','deployment/cloudops-manager','--','python','-c',code,quiet=True))
        check('Actual Linux symlink cannot escape artifact root',result['linux_symlink_refused'] and result['outside_unchanged'])
        with tunnel('service/cloudops-manager',port=18084,remote=8081) as url:
            with httpx.Client(base_url=url+'/api/v1',trust_env=False,timeout=30) as client:
                check('Benchmark reads require administrator authentication',client.get('/benchmarks').status_code==401)
                client.headers['Authorization']='Bearer '+admin_token()
                index=client.get('/benchmarks');index.raise_for_status();data=index.json()['data']
                actual=next(r for r in data['items'] if r['scenario']=='pilot')
                original=json.loads((manage.ROOT/'results/benchmarks'/actual['id']/'import.json').read_text(encoding='utf-8'))
                # Stored imported DTO was generated from the actual raw files.
                saved=client.get('/benchmarks/'+actual['id']);saved.raise_for_status()
                check('Actual pilot report survives manager replacement',saved.json()['data']['metrics']==original['metrics'])
                artifact=next(a for a in actual['artifact_manifest'] if a['name']=='requests.csv')
                response=client.get('/benchmarks/'+actual['id']+'/artifacts/requests.csv');response.raise_for_status()
                check('Stored request CSV retains exact recorded SHA256',hashlib.sha256(response.content).hexdigest()==artifact['sha256'] and len(response.content)==artifact['size'])
                check('Artifact response is safe attachment',response.headers.get('x-content-type-options')=='nosniff' and 'attachment' in response.headers.get('content-disposition',''))
                check('Invalid artifact extension rejected',client.put('/benchmarks/'+actual['id']+'/artifacts/probe.exe',content=b'refusal probe').status_code in {400,422})
        report['passed']=True
    finally:
        (manage.ROOT/'evidence/phase10-benchmark-storage.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
        print(json.dumps(report),flush=True)


if __name__=='__main__':main()
