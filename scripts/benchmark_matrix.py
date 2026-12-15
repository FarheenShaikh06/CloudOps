"""Resume the matched sequential CloudOps experiment matrix without dropping attempts."""
import argparse
import json
from pathlib import Path
from benchmarks.environment import matched_worker_placement
from scripts.benchmark import Experiment,RESULTS,ROOT,exclusive,utc,write_json

FAULTS=('crash','unresponsive','unhealthy','repeated','cpu_pressure','memory_pressure','bad_rollout')


def plan(repetitions=3):
    rows=[]
    for scenario,configs in [('scaling',('fixed','hpa','custom')),('routing',('round_robin','least_connections','adaptive'))]:
        for repetition in range(1,repetitions+1):
            offset=(repetition-1)%len(configs)
            for configuration in configs[offset:]+configs[:offset]:
                rows.append((scenario,configuration,repetition,None))
    for repetition in range(1,repetitions+1):
        for fault in FAULTS:
            configs=('native','assisted') if repetition%2 else ('assisted','native')
            rows.extend(('healing',configuration,repetition,fault) for configuration in configs)
    rows.extend(('integrated','adaptive',r,None) for r in range(1,repetitions+1))
    return rows


def reports():
    return [json.loads(p.read_text(encoding='utf-8')) for p in sorted(RESULTS.glob('*/result.json'))]


def completed(rows,item):
    scenario,configuration,repetition,fault=item
    expected=configuration+'_'+fault if scenario=='healing' else configuration
    return any(r['scenario']==scenario and r['configuration']==expected and r['repetition']==repetition
               and r['status']=='completed' and not r.get('cleanup_error')
               and matched_worker_placement(r.get('conditions', {}).get('initial_pods', []))
               and (scenario!='healing' or r.get('validation',{}).get('healing',{}).get('protocol_passed') is True)
               and (scenario!='integrated' or r.get('validation',{}).get('integrated',{}).get('protocol_passed') is True) for r in rows)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--only',choices=['scaling','routing','healing','integrated'])
    parser.add_argument('--repetitions',type=int,default=3,choices=[3])
    parser.add_argument('--one',action='store_true',
                        help='Run one incomplete trial successfully, then pause.')
    args=parser.parse_args()
    for gate in ('routing','scaling','monitoring','security'):
        path=ROOT/f'evidence/phase10-{gate}-regression.json'
        if not path.exists() or json.loads(path.read_text(encoding='utf-8')).get('passed') is not True:
            raise RuntimeError('Actual Phase 10 core regression gate required: '+gate)
    selected=[item for item in plan(args.repetitions) if args.only is None or item[0]==args.only]
    with exclusive():
        experiment=Experiment()
        try:
            for item in selected:
                if completed(reports(),item):continue
                write_json(ROOT/'work/benchmark-matrix.json',{'state':'running','next':item,'at':utc(),'complete':sum(completed(reports(),i) for i in selected),'planned':len(selected)})
                report=experiment.run(*item)
                if report['status']!='completed' or report.get('cleanup_error'):
                    raise RuntimeError('Retained unsuccessful attempt requires diagnosis: '+report['id'])
                if item[0]=='integrated' and not report['validation']['integrated']['passed']:
                    raise RuntimeError('Retained integrated run has failed acceptance checks: '+report['id'])
                if item[0]=='healing' and report.get('validation',{}).get('healing',{}).get('passed') is not True:
                    raise RuntimeError('Retained healing run has failed actual fault/incident checks: '+report['id'])
                if args.one or (ROOT/'work/benchmarks.pause-after-trial').exists():
                    write_json(ROOT/'work/benchmark-matrix.json',{'state':'paused','at':utc(),'complete':sum(completed(reports(),i) for i in selected),'planned':len(selected)})
                    return
            write_json(ROOT/'work/benchmark-matrix.json',{'state':'completed','at':utc(),'complete':sum(completed(reports(),i) for i in selected),'planned':len(selected)})
        except BaseException as error:
            write_json(ROOT/'work/benchmark-matrix.json',{'state':'interrupted' if isinstance(error,(KeyboardInterrupt,InterruptedError)) else 'failed','at':utc(),'error':type(error).__name__+': '+str(error),'complete':sum(completed(reports(),i) for i in selected),'planned':len(selected)})
            raise
        finally:experiment.close()


if __name__=='__main__':main()
