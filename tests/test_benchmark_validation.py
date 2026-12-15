"""Synthetic validator fixtures stay in pytest temporary directories only."""
import csv
import json
from benchmarks.analysis import calculate
from benchmarks.validate import validate_run


def fixture(tmp_path):
    config={'host':'http://127.0.0.1:18085','warmup_seconds':1,'stages':[{'seconds':1},{'seconds':2}]}
    (tmp_path/'config.json').write_text(json.dumps(config))
    (tmp_path/'finished.json').write_text(json.dumps({'elapsed_seconds':3.1,'locust_requests':3,'locust_failures':1}))
    fields=['request_start_elapsed_seconds','response_time_ms','success','backend_pod','status']
    with (tmp_path/'requests.csv').open('w',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=fields);writer.writeheader()
        for at,status in [(.5,200),(1.5,200),(2.5,503)]:
            writer.writerow({'request_start_elapsed_seconds':at,'response_time_ms':20,'success':int(status==200),'backend_pod':'fixture-pod','status':status})
    (tmp_path/'telemetry.jsonl').write_text('\n'.join(json.dumps({'elapsed_seconds':n,'desired_replicas':2,'ready_replicas':2,'application_cpu_cores':.1,'application_memory_bytes':100}) for n in range(4)))
    result={'id':'synthetic-validator-fixture','scenario':'pilot','configuration':'fixed','status':'completed',**calculate(tmp_path,config)}
    (tmp_path/'result.json').write_text(json.dumps(result))
    return result


def test_complete_raw_fixture_validates_then_counter_corruption_is_detected(tmp_path):
    fixture(tmp_path)
    assert validate_run(tmp_path)['passed']
    (tmp_path/'finished.json').write_text(json.dumps({'elapsed_seconds':3.1,'locust_requests':4,'locust_failures':1}))
    result=validate_run(tmp_path)
    assert not result['passed'] and not result['eligible_for_comparison']


def test_early_locust_exit_cannot_be_a_completed_profile(tmp_path):
    fixture(tmp_path)
    (tmp_path/'finished.json').write_text(json.dumps({'elapsed_seconds':1.2,'locust_requests':3,'locust_failures':1}))
    assert not validate_run(tmp_path)['passed']


def test_failed_attempt_is_retained_and_running_attempt_is_not_validated(tmp_path):
    (tmp_path/'result.json').write_text(json.dumps({'id':'fixture-failure','status':'failed'}))
    result=validate_run(tmp_path)
    assert result['passed'] and not result['eligible_for_comparison']
    (tmp_path/'result.json').write_text(json.dumps({'id':'fixture-running','status':'running'}))
    assert not validate_run(tmp_path)['passed']
