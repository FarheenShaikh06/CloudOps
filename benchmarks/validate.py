"""Offline evidence validation. Never rewrites or selectively drops run data."""
import argparse
import csv
from datetime import datetime,timezone
import json
import math
from pathlib import Path

from benchmarks.analysis import calculate
from benchmarks.environment import matched_worker_placement


def validate_run(directory):
    directory=Path(directory)
    report=json.loads((directory/'result.json').read_text(encoding='utf-8'))
    result={'id':report['id'],'status':report['status'],'checks':[],'eligible_for_comparison':False}
    def check(name,valid,detail=None):
        result['checks'].append({'name':name,'passed':bool(valid),'detail':detail})
    if report['status']!='completed':
        result['retained_failure_or_interruption']=True
        result['passed']=report['status'] in {'failed','interrupted'}
        return result
    try:
        config=json.loads((directory/'config.json').read_text(encoding='utf-8'))
        finish=json.loads((directory/'finished.json').read_text(encoding='utf-8'))
        planned=sum(s['seconds'] for s in config['stages'])
        check('Actual Locust duration covers the full configured profile',finish['elapsed_seconds']>=planned-.5,{'actual':finish['elapsed_seconds'],'planned':planned})
        check('Target is the exact loopback router',config['host']=='http://127.0.0.1:18085')
        check('Actual completion has no cleanup error',not report.get('cleanup_error'))
        with (directory/'requests.csv').open(encoding='utf-8',newline='') as stream:rows=list(csv.DictReader(stream))
        check('Raw request count matches actual Locust completion',len(rows)==finish['locust_requests'])
        check('Raw failure count matches actual Locust completion',sum(r['success']!='1' for r in rows)==finish['locust_failures'])
        recalculated=calculate(directory,config)
        mismatch=[]
        for name,value in recalculated['metrics'].items():
            saved=report['metrics'].get(name)
            if value is None:
                if saved is not None:mismatch.append(name)
            elif not isinstance(saved,(int,float)) or not math.isclose(value,saved,rel_tol=1e-9,abs_tol=1e-6):mismatch.append(name)
        check('Saved request/resource metrics reproduce from actual raw observations',not mismatch,mismatch)
        check('Saved pod distribution reproduces from raw observations',report['per_pod_distribution']==recalculated['per_pod_distribution'])
        check('Coverage is explicit and bounded',all(0<=v['coverage_fraction']<=1.000001 for v in report['coverage'].values()))
        if report['scenario']!='pilot':
            strategy=report['configuration'] if report['scenario']=='routing' else 'adaptive'
            successes=[r for r in rows if r['success']=='1']
            check('Every successful request has actual pod UID and expected strategy',bool(successes) and all(r.get('backend_uid') not in {None,'','none'} and r.get('routing_strategy')==strategy for r in successes))
            pods=report['conditions']['initial_pods']
            check('Matched two-pod start spans both workers',matched_worker_placement(pods))
            check('Immutable runtime image identities were captured',bool(report['conditions'].get('runtime_image_ids')))
        if report['scenario'] in {'healing','integrated'}:
            block=report['validation'].get(report['scenario'],{})
            check('Actual experiment execution protocol passed',block.get('protocol_passed') is True)
            result['functional_passed']=block.get('passed') is True
            result['functional_checks']=block.get('checks',block)
        if report['scenario']=='healing' and report.get('fault',{}).get('automatic_recovery_censored_at_seconds'):
            check('Censored native rollback is never reported as automatic recovery',report['metrics'].get('recovery_seconds') is None)
    except Exception as error:
        check('Evidence can be validated',False,type(error).__name__+': '+str(error))
    result['passed']=all(c['passed'] for c in result['checks'])
    result['eligible_for_comparison']=result['passed'] and report['scenario']!='pilot'
    return result


def validate_collection(root,require_complete=True):
    root=Path(root)
    paths=sorted(root.glob('*/result.json'))
    rows=[json.loads(p.read_text(encoding='utf-8')) for p in paths]
    checked=[validate_run(p.parent) for p in paths]
    eligible={r['id'] for r in checked if r['eligible_for_comparison']}
    from scripts.benchmark_matrix import plan
    cells=[]
    for scenario,configuration,repetition,fault in plan():
        name=configuration+'_'+fault if scenario=='healing' else configuration
        matching=[r['id'] for r in rows if r['scenario']==scenario and r['configuration']==name and r['repetition']==repetition and r['id'] in eligible]
        cells.append({'scenario':scenario,'configuration':name,'repetition':repetition,'verified_run_ids':matching,'passed':bool(matching)})
    functional=all(r.get('functional_passed',True) for r in checked)
    return {'observed_at':datetime.now(timezone.utc).isoformat(),'passed':bool(rows) and all(r['passed'] for r in checked) and functional and (not require_complete or all(c['passed'] for c in cells)),
            'scope':'offline raw-evidence validation; no workload or dashboard execution','runs':checked,'matrix':cells,
            'functional_acceptance_passed':functional,
            'matrix_verified_cells':sum(c['passed'] for c in cells),'matrix_required_cells':len(cells),'all_attempts_retained':len(rows)}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=Path('results/benchmarks'))
    parser.add_argument('--evidence',type=Path,default=Path('evidence/phase10-benchmark-validation.json'))
    parser.add_argument('--allow-incomplete',action='store_true',help='Validate saved raw runs while reporting missing matrix cells')
    args=parser.parse_args()
    report=validate_collection(args.root,not args.allow_incomplete)
    args.evidence.parent.mkdir(parents=True,exist_ok=True)
    args.evidence.write_text(json.dumps(report,indent=2,allow_nan=False)+'\n',encoding='utf-8')
    print(json.dumps({k:report[k] for k in ('passed','matrix_verified_cells','matrix_required_cells','all_attempts_retained')}))
    raise SystemExit(0 if report['passed'] else 1)


if __name__=='__main__':main()
