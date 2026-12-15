"""Synthetic, offline benchmark evidence. Tests never open management tunnels."""
import csv
from datetime import datetime, timedelta, timezone
import json

import pytest

from cloudops.benchmark_results import validate_report
from scripts import benchmark
from scripts.benchmark import Experiment, pressure_samples, recovery_evidence, scaled_request_uids


def instant(seconds):
    return (datetime(2026, 12, 1, tzinfo=timezone.utc) + timedelta(seconds=seconds)).isoformat()


def trial(mode='unhealthy', native=False):
    fault = {'mode': mode, 'requested_at': instant(30), 'elapsed_seconds': 30, 'deployment_uid': 'dep'}
    if mode == 'bad_rollout':
        fault.update(missing_local_image='cloudops-invalid:benchmark-fixture', applied_at=instant(31),
                     rollback_enabled=not native,patch_receipt={'deployment_uid':'dep','container':'sample','image':'cloudops-invalid:benchmark-fixture','image_pull_policy':'Never'})
    else:
        fault.update(pod='sample', pod_uid='target')
        if mode.endswith('_pressure'):
            fault['pressure_target'] = {'uid': 'target', 'ready': True, 'deployment_uid': 'dep'}
        else:
            fault['jobs'] = [{'id': 'job-1', 'kind': 'fault', 'mode': 'crash' if mode == 'repeated' else mode,
                              'pod': 'sample', 'pod_uid': 'target', 'status': 'applied', 'applied_at': instant(31)}]
    return {
        'scenario': 'healing', 'configuration': ('native_' if native else 'assisted_') + mode,
        'status': 'completed', 'workload_started_at': instant(0), 'ended_at': instant(181), 'fault': fault, 'limitations': [],
        'conditions': {'healing_enabled': not native, 'initial_deployment': {'uid': 'dep'},
                       'initial_pods': [{'uid': 'target'}, {'uid': 'second'}],
                       'load': {'warmup_seconds': 20, 'stages': [{'name': 'warmup', 'seconds': 20},
                                                                {'name': 'failure_under_load', 'seconds': 160}]}},
        'validation': {'raw_request_rows': 24, 'raw_failure_rows': 3, 'measured_request_rows': 20},
        'locust_completion': {'locust_requests': 24, 'locust_failures': 3, 'elapsed_seconds': 180},
        'metrics': {}, 'timeseries': [], 'events': {'incidents': [], 'actions': [], 'decisions': []},
    }


def incident(identifier=1, kind='unready', detected=36, uid='target', actor='workload_fault_expiry_observed'):
    return {'id': identifier, 'status': 'resolved', 'data': {
        'type': kind, 'deployment_uid': 'dep', 'pod_uid': uid,
        'detected_at': instant(detected), 'detection_seconds': 2,
        'recovered_at': instant(detected + 30), 'recovery_seconds': 30, 'recovery_actor': actor,
        'verification': {'healthy_observations': 2}
    }}


def test_dropped_detector_observation_keeps_valid_measurement_and_null_recovery():
    report = trial()
    wrong_deployment = incident(4)
    wrong_deployment['data']['deployment_uid'] = 'other'
    report['events']['incidents'] = [incident(detected=29), incident(2, uid='other'),
                                     incident(3, kind='cpu_pressure'), wrong_deployment, incident(5, detected=182)]
    evidence, metrics = recovery_evidence(report)
    assert evidence['protocol_passed'] and not evidence['passed']
    assert evidence['incident_ids'] == []
    assert metrics['failure_detection_seconds'] is None
    assert metrics['detection_from_injection_request_seconds'] is None
    assert metrics['recovery_seconds'] is None


def test_receiver_clock_proves_acknowledgement_when_host_clock_is_ahead():
    value=trial()
    value['fault'].update(requested_at=instant(32),server_requested_at=instant(30))
    value['events']['incidents']=[incident()]
    evidence,metrics=recovery_evidence(value)
    assert evidence['protocol_passed'] and evidence['passed']
    assert metrics['failure_detection_seconds']==2


@pytest.mark.parametrize('field,bad', [('status', 'requested'), ('kind', 'traffic'), ('mode', 'crash'),
                                       ('pod_uid', 'other'), ('applied_at', instant(20)), ('id', '')])
def test_incomplete_or_unrelated_injection_is_invalid_protocol(field, bad):
    report = trial()
    report['fault']['jobs'][0][field] = bad
    report['events']['incidents'] = [incident()]
    evidence, metrics = recovery_evidence(report)
    assert not evidence['protocol_passed'] and not evidence['passed']
    assert metrics['recovery_seconds'] is None


@pytest.mark.parametrize('field,bad', [('locust_requests', 25), ('locust_failures', 4), ('elapsed_seconds', 176)])
def test_locust_completion_and_counters_are_protocol_evidence(field, bad):
    report = trial()
    report['events']['incidents'] = [incident()]
    report['locust_completion'][field] = bad
    assert not recovery_evidence(report)[0]['protocol_passed']


def test_expiry_and_failed_action_are_separate_from_verified_custom_recovery():
    report = trial()
    report['events']['incidents'] = [incident()]
    report['events']['actions'] = [{'incident_id': 2, 'id': 7, 'outcome': 'verified_recovered'}]
    evidence, metrics = recovery_evidence(report)
    assert evidence['passed'] and evidence['recovery_actors'] == ['workload_fault_expiry_observed']
    assert metrics['recovery_seconds'] == 30
    assert metrics['successful_recovery_actions'] == 0
    report['events']['actions'].append({'incident_id': 1, 'id': 8, 'outcome': 'failed'})
    evidence, metrics = recovery_evidence(report)
    assert evidence['protocol_passed'] and not evidence['passed'] and evidence['verified_recovery']
    assert metrics['unsuccessful_recovery_actions'] == 1 and metrics['successful_recovery_actions'] == 0
    assert evidence['action_ids'] == [8]


def test_custom_recovery_requires_verified_action_on_this_incident():
    report = trial()
    item = incident(actor='cloudops_requested_deletion_then_kubernetes_replacement')
    item['data']['action_id'] = 19
    action = {'id': 19, 'actor': 'cloudops-healer', 'action': 'delete_unhealthy_pod',
              'incident_id': 1, 'outcome': 'submitted_waiting_verification'}
    report['events'].update(incidents=[item], actions=[action])
    assert recovery_evidence(report)[1]['recovery_seconds'] is None
    action['outcome'] = 'verified_recovered'
    evidence, metrics = recovery_evidence(report)
    assert evidence['passed'] and evidence['verified_action_ids'] == [19]
    assert metrics['successful_recovery_actions'] == 1


def test_refined_diagnosis_can_keep_an_observed_native_restart():
    report = trial('unresponsive', native=True)
    item = incident(kind='container_crash', actor='kubernetes_native_restart_or_replacement')
    item['data']['diagnoses'] = [{'kind': 'unresponsive'}, {'kind': 'container_crash'}]
    report['events']['incidents'] = [item]
    evidence, metrics = recovery_evidence(report)
    assert evidence['passed'] and evidence['verified_action_ids'] == []
    assert evidence['recovery_actors'] == ['kubernetes_native_restart_or_replacement']
    assert metrics['detection_from_injection_request_seconds'] == 6
    assert metrics['failure_detection_seconds'] == 2


def test_repeated_requires_distinct_receipts_and_all_episodes_resolved():
    report = trial('repeated')
    first = incident(kind='container_crash', actor='kubernetes_native_restart_or_replacement')
    second = incident(2, kind='repeated_failure', detected=58, actor='kubernetes_native_restart_or_replacement')
    report['events']['incidents'] = [second, first]
    assert not recovery_evidence(report)[0]['protocol_passed']
    jobs = report['fault']['jobs']
    jobs.append({**jobs[0], 'applied_at': instant(51)})
    assert not recovery_evidence(report)[0]['protocol_passed']
    jobs[-1]['id'] = 'job-2'
    second['status'] = 'open'
    evidence, metrics = recovery_evidence(report)
    assert evidence['protocol_passed'] and not evidence['passed']
    assert metrics['recovery_seconds'] is None and metrics['detection_from_injection_request_seconds'] == 6
    second['status'] = 'resolved'
    assert recovery_evidence(report)[0]['passed']


def test_native_censor_preserves_raw_child_incident_without_claiming_automatic_recovery():
    report = trial('bad_rollout', native=True)
    report['fault'].update(operator_restore_at=instant(123), automatic_recovery_censored_at_seconds=90)
    deployment = incident(kind='unhealthy_deployment', uid='dep', detected=80, actor='workload_cleared_observed')
    child = incident(2, kind='configuration_failure', uid='new-pod', detected=55,
                     actor='kubernetes_native_restart_or_replacement')
    for item in [deployment, child]:
        item['data']['recovered_at'] = instant(135)
    report['events']['incidents'] = [deployment, child]
    evidence, metrics = recovery_evidence(report)
    assert evidence['passed'] and not evidence['verified_recovery']
    assert evidence['censored'] and evidence['operator_restore'] and evidence['recovery_actors'] == []
    assert metrics['recovery_seconds'] is None and metrics['successful_recovery_actions'] == 0
    assert child['data']['recovery_actor'] == 'kubernetes_native_restart_or_replacement'


def test_assisted_rollout_needs_the_verified_template_digest():
    report = trial('bad_rollout')
    item = incident(kind='unhealthy_deployment', uid='dep', detected=78,
                    actor='cloudops_rollback_then_kubernetes_rollout')
    item['data'].update(action_id=8, rollback_action_id=8)
    action = {'id': 8, 'actor': 'cloudops-rollback', 'action': 'restore_verified_template',
              'incident_id': 1, 'outcome': 'verified_recovered', 'payload': {}}
    report['events'].update(incidents=[item], actions=[action])
    assert recovery_evidence(report)[1]['recovery_seconds'] is None
    action['payload']['verified_template_digest'] = 'fixture'
    assert recovery_evidence(report)[0]['passed']
    report['fault']['operator_restore_at'] = instant(181)
    assert recovery_evidence(report)[1]['recovery_seconds'] is None


def test_kubelet_event_proves_exact_bad_image_even_when_host_clock_differs():
    value=trial('bad_rollout',native=True);value['fault'].pop('patch_receipt')
    value['fault'].update(applied_at=instant(29),operator_restore_at=instant(123),automatic_recovery_censored_at_seconds=90)
    child=incident(2,kind='configuration_failure',uid='child',detected=55)
    child['data']['evidence']={'events':[{'reason':'ErrImageNeverPull','message':'Container image "cloudops-invalid:benchmark-fixture" is not present with pull policy of Never'}]}
    value['events']['incidents']=[child,incident(kind='unhealthy_deployment',uid='dep',detected=80)]
    assert recovery_evidence(value)[0]['protocol_passed']
    child['data']['evidence']['events'][0]['message']='Another image failed'
    assert not recovery_evidence(value)[0]['protocol_passed']


@pytest.mark.parametrize('mode', ['cpu_pressure', 'memory_pressure'])
def test_pressure_requires_checked_ownership_exit_and_fresh_threshold_incident(mode):
    report = trial(mode)
    item = incident(kind=mode, detected=55, actor='workload_cleared_observed')
    sample_key = 'cpu_cores' if mode == 'cpu_pressure' else 'memory_bytes'
    item['data'].update(detection_seconds=None, evidence={
        'limit': 100, 'fraction_of_limit': .85, 'distinct_samples': 2,
        'sample': {'available': True, 'timestamp': instant(54), sample_key: 85}})
    report['events']['incidents'] = [item]
    report['validation']['pressure_exec_exit_code'] = 1
    assert not recovery_evidence(report)[0]['protocol_passed']
    report['validation']['pressure_exec_exit_code'] = 0
    evidence, metrics = recovery_evidence(report)
    assert evidence['passed'] and metrics['failure_detection_seconds'] is None
    assert metrics['detection_from_injection_request_seconds'] == 25
    report['fault']['pressure_target']['uid'] = 'other'
    assert not recovery_evidence(report)[0]['protocol_passed']
    report['fault']['pressure_target']['uid'] = 'target'
    item['data']['evidence']['sample']['timestamp'] = instant(1)
    assert not recovery_evidence(report)[0]['protocol_passed']


def test_independent_pressure_samples_can_reveal_a_detector_miss(tmp_path):
    report = trial('cpu_pressure')
    rows = []
    for target, stamp in [('other', 34), ('target', 40), ('target', 40), ('target', 55)]:
        pod = {'uid': target, 'usage': {'timestamp': instant(stamp), 'available': True, 'cpu_cores': .45},
               'resources': {'cpu_limit_cores': .5}}
        rows.append(json.dumps({'utc': instant(stamp + 1), 'pods': [pod]}))
    (tmp_path / 'telemetry.jsonl').write_text('\n'.join(rows), encoding='utf-8')
    samples = pressure_samples(tmp_path, report['fault'])
    assert len(samples) == 2
    report['validation'].update(pressure_samples=samples, pressure_exec_exit_code=0)
    evidence, metrics = recovery_evidence(report)
    assert evidence['protocol_passed'] and not evidence['passed']
    assert metrics['failure_detection_seconds'] is None and metrics['recovery_seconds'] is None


def test_completed_pressure_workload_below_sustained_threshold_is_retained():
    value=trial('cpu_pressure',native=True)
    value['validation'].update(pressure_exec_exit_code=0,pressure_samples={instant(40):.67,instant(55):1.0,instant(70):.78,instant(85):.89,instant(100):.54})
    evidence,metrics=recovery_evidence(value)
    assert evidence['protocol_passed'] and evidence['passed']
    assert evidence['condition_achieved'] is False and evidence['not_applicable_reason']
    assert metrics['failure_detection_seconds'] is None and metrics['recovery_seconds'] is None


def test_integrated_scale_traffic_requires_expanded_uids_not_replacements(tmp_path):
    report = trial()
    report.update(scenario='integrated', configuration='adaptive')
    rows = []
    for names in [('target', 'second', 'scaled'), ('replacement', 'second', 'scaled')]:
        rows.append(json.dumps({'desired_replicas': 3, 'ready_replicas': 3,
                                'pods': [{'uid': uid, 'ready': True} for uid in names],
                                'backends': [{'uid': uid, 'eligible': True} for uid in names]}))
    (tmp_path / 'telemetry.jsonl').write_text('\n'.join(rows), encoding='utf-8')
    path = tmp_path / 'requests.csv'
    with path.open('w', newline='', encoding='utf-8') as stream:
        writer = csv.writer(stream)
        writer.writerow(['backend_uid', 'request_start_elapsed_seconds', 'success'])
        writer.writerows([['scaled', 15, 1], ['replacement', 60, 1], ['scaled', 60, 0]])
    assert scaled_request_uids(tmp_path, report) == []
    with path.open('a', newline='', encoding='utf-8') as stream:
        csv.writer(stream).writerow(['scaled', 65, 1])
    assert scaled_request_uids(tmp_path, report) == ['scaled']


def test_fixed_quiet_state_and_transport_gaps_are_not_scale_down_or_recovery():
    report = trial()
    report.pop('fault')
    report.update(scenario='scaling', configuration='fixed',
                  timeseries=[{'elapsed_seconds': 20, 'desired_replicas': None},
                              {'elapsed_seconds': 60, 'desired_replicas': 2}])
    report['conditions']['load']['stages'] = [{'name': 'warmup', 'seconds': 20}, {'name': 'quiet', 'seconds': 80}]
    Experiment.__new__(Experiment).enrich(report)
    assert report['metrics']['scale_down_to_two_after_quiet_seconds'] is None
    assert report['metrics']['detection_from_injection_request_seconds'] is None
    assert report['metrics']['recovery_seconds'] is None


def test_interrupted_preflight_is_importable_without_a_measurement(tmp_path, monkeypatch):
    monkeypatch.setattr(benchmark, 'RESULTS', tmp_path)
    monkeypatch.setattr(benchmark.manage, 'WORK', tmp_path)
    (tmp_path / 'benchmarks.stop').touch()
    runner = Experiment.__new__(Experiment)
    runner.router_url = 'http://127.0.0.1:18085'
    with pytest.raises(InterruptedError):
        runner.run('healing', 'native', 1, 'crash')
    saved = validate_report(json.loads(next(tmp_path.glob('*/result.json')).read_text(encoding='utf-8')))
    assert saved['status'] == 'interrupted' and saved['configuration'] == 'native_crash'
    assert not saved['validation']['experiment_started'] and not saved['metrics']



def test_rollout_patch_receipt_must_be_inside_active_workload():
    report = trial('bad_rollout')
    report['fault']['patch_receipt']['elapsed_seconds'] = 181
    evidence, _ = recovery_evidence(report)
    assert not evidence['protocol']['local_bad_image_applied']
