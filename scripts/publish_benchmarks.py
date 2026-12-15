"""Import actual local artifacts and verify byte-equal local S3 archival."""
import argparse
from contextlib import ExitStack
from datetime import datetime,timezone
import hashlib
import json
from pathlib import Path
import shutil
import sys
import time

ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
import httpx
from scripts import manage
from scripts.runtime_support import admin_token,tunnel
from cloudops.local_cloud import LocalCloud,HOST_ENDPOINT
from cloudops.benchmark_results import validate_report,MAX_ARTIFACT_BYTES


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--run');parser.add_argument('--verify-archive',action='store_true');args=parser.parse_args()
    manage.require_owner();root=(ROOT/'results/benchmarks').resolve()
    reports=[]
    for path in sorted(root.glob('*/result.json')):
        if path.is_symlink() or path.parent.is_symlink():raise ValueError('Result source symlink rejected')
        data=json.loads(path.read_text(encoding='utf-8'))
        if args.run and data['id']!=args.run:continue
        if data['status']=='running':continue
        reports.append((path,data))
    if not reports:raise ValueError('No finished actual reports match the requested import')
    # Collection exports are attached to one real run, with their own filenames.
    if not args.run:
        collection=next((p.parent for p,r in reports if r['scenario']!='pilot' and r['status']=='completed'),reports[0][0].parent)
        for name in ('summary.json','runs.csv','comparisons.csv','report-manifest.json'):
            source=root/name
            if source.is_file():shutil.copyfile(source,collection/('collection-'+name))
        for source in [*root.glob('comparison-*.png'),*root.glob('comparison-*.svg'),*root.glob('integrated-timelines*.png'),*root.glob('integrated-timelines*.svg')]:
            shutil.copyfile(source,collection/source.name)
    verification={'observed_at':datetime.now(timezone.utc).isoformat(),'passed':False,'runs':[]}
    with ExitStack() as stack:
        url=stack.enter_context(tunnel('service/cloudops-manager',port=18084,remote=8081))
        client=stack.enter_context(httpx.Client(base_url=url+'/api/v1',headers={'Authorization':'Bearer '+admin_token()},trust_env=False,timeout=120))
        for path,original in reports:
            manifest=[]
            for source in sorted(path.parent.iterdir()):
                if not source.is_file() or source.name=='import.json' or source.suffix not in {'.json','.csv','.jsonl','.png','.svg'}:continue
                if source.is_symlink():raise ValueError('Artifact symlink rejected')
                if source.stat().st_size>MAX_ARTIFACT_BYTES:raise ValueError('Artifact exceeds the explicit 8MiB limit: '+source.name)
                body=source.read_bytes();expected={'name':source.name,'size':len(body),'sha256':hashlib.sha256(body).hexdigest()}
                reply=client.put('/benchmarks/'+original['id']+'/artifacts/'+source.name,content=body,headers={'Content-Type':'application/octet-stream'})
                reply.raise_for_status();actual=reply.json()['data']
                if any(actual[k]!=expected[k] for k in expected):raise AssertionError('Actual uploaded bytes/hash mismatch')
                manifest.append(expected)
            report={**original,'artifact_manifest':manifest}
            missing=[]
            for name,value in {'per_pod_distribution':{},'events':{k:[] for k in ('incidents','actions','decisions','events')},'validation':{}}.items():
                if name not in report:report[name]=value;missing.append(name)
            if missing:
                report={**report,'limitations':[*report.get('limitations',[]),'Legacy interrupted attempt has no completed measurements for: '+', '.join(missing)+'. Empty containers denote unavailable data; original result.json bytes are retained as an artifact.']}
            validate_report(report)
            reply=client.post('/benchmarks',json=report);reply.raise_for_status()
            (path.parent/'import.json').write_text(json.dumps(report,indent=2,allow_nan=False)+'\n',encoding='utf-8')
            read=client.get('/benchmarks/'+original['id']);read.raise_for_status()
            if read.json()['data']!=report:raise AssertionError('Persistent report API readback differs')
            verification['runs'].append({'id':report['id'],'imported':True,'artifacts':manifest})
            print('Imported '+report['id']+' with '+str(len(manifest))+' actual artifacts',flush=True)
        reply=client.put('/integrations/config',json={'enabled':True,'confirm':True});reply.raise_for_status()
        if args.verify_archive:
            stack.enter_context(tunnel('service/floci',namespace='cloudops-services',port=18666,remote=4566,ready_path='/_floci/health'))
            sdk=LocalCloud(HOST_ENDPOINT)
            try:
                s3=sdk.client('s3')
                for run in verification['runs']:
                    deadline=time.monotonic()+900
                    for artifact in run['artifacts']:
                        key='benchmarks/'+run['id']+'/'+artifact['name']
                        while True:
                            try:
                                reply=s3.get_object(Bucket='cloudops-archives',Key=key);content=reply['Body'].read();break
                            except Exception:
                                if time.monotonic()>deadline:raise TimeoutError('Actual benchmark archival did not complete: '+key)
                                time.sleep(3)
                        if len(content)!=artifact['size'] or hashlib.sha256(content).hexdigest()!=artifact['sha256']:raise AssertionError('S3 raw artifact differs from local bytes')
                    listed=s3.list_objects_v2(Bucket='cloudops-archives',Prefix='benchmarks/'+run['id']+'/',MaxKeys=1000)
                    if not set(a['name'] for a in run['artifacts']).issubset({o['Key'].rsplit('/',1)[-1] for o in listed.get('Contents',[])}):raise AssertionError('S3 listing misses actual artifacts')
                    run['s3_byte_equal']=True
                    print('Verified local S3 bytes: '+run['id'],flush=True)
            finally:sdk.close()
    verification['passed']=True
    filename='phase10-pilot-import.json' if args.run else 'phase10-benchmark-archive.json'
    (ROOT/'evidence'/filename).write_text(json.dumps(verification,indent=2)+'\n',encoding='utf-8')


if __name__=='__main__':main()
