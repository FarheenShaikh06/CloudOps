"""Synthetic safety fixtures; actual runtime evidence is recorded separately."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace

import httpx
import pytest
from pydantic import ValidationError

from cloudops.manager.advanced import Advanced,AdvancedPolicy,retain_specific_diagnosis,template_digest
from cloudops.manager.control import ControlAPI
from cloudops.manager.recovery import diagnose
from cloudops.manager.store import Store
from cloudops.backend.service import efficiency


def fixture(tmp_path):
    engine=SimpleNamespace(store=Store(tmp_path/'test.db'),lock=asyncio.Lock(),owns=lambda:True)
    template={"metadata":{"labels":{"app":"cloudops-sample"}},"spec":{"containers":[{"name":"sample","image":"fixture:stable"}]}}
    dep={"metadata":{"uid":"deployment","generation":1,"resourceVersion":"10","annotations":{"deployment.kubernetes.io/revision":"1"}},"spec":{"replicas":2,"template":template}}
    pods=[{"metadata":{"uid":"pod"}}]
    return engine,dep,pods,{"pod":{"live":200,"ready":200}}


def test_stable_catalog_requires_repeated_real_observation_conditions(tmp_path):
    e,d,p,probes=fixture(tmp_path);a=Advanced(e)
    a.observe(d,p,probes,True)
    assert not e.store.get('verified_revisions',[])
    a.observe(d,p,probes,True)
    assert e.store.get('verified_revisions')[0]['digest']==template_digest(d['spec']['template'])
    assert a.candidate(d) is None


def test_testing_templates_never_become_rollback_targets(tmp_path):
    e,d,p,probes=fixture(tmp_path);a=Advanced(e)
    d['spec']['template']['spec']['containers'][0]['env']=[{'name':'CLOUDOPS_TESTING_ENABLED','value':'true'}]
    for _ in range(3):a.observe(d,p,probes,True)
    assert not e.store.get('verified_revisions',[])
    d['spec']['template']['spec']['containers'][0].pop('env')
    e.store.set('testing_window',{'state':'armed'})
    for _ in range(3):a.observe(d,p,probes,True)
    assert not e.store.get('verified_revisions',[])


def test_catalog_and_failed_revision_must_have_same_owner(tmp_path):
    e,d,p,probes=fixture(tmp_path);a=Advanced(e)
    a.observe(d,p,probes,True);a.observe(d,p,probes,True)
    failed=deepcopy(d);failed['spec']['template']['spec']['containers'][0]['image']='fixture:bad'
    assert a.candidate(failed)
    failed['metadata']['uid']='another-deployment'
    assert a.candidate(failed) is None
    assert not a.rollout_pending(d)


def test_pausing_custom_healing_also_blocks_opted_in_rollback(tmp_path):
    e,d,p,probes=fixture(tmp_path);a=Advanced(e)
    a.observe(d,p,probes,True);a.observe(d,p,probes,True)
    failed=deepcopy(d);failed['spec']['template']['spec']['containers'][0]['image']='fixture:bad'
    e.store.set('advanced_policy',{'rollback_enabled':True})
    assert a.rollout_pending(failed)
    e.store.set('healing_enabled',False)
    assert not a.rollout_pending(failed)
    # No API/executor exists in this fixture: a paused action must return before
    # any Kubernetes access or remediation record, even with a valid catalog.
    asyncio.run(a.rollback(failed))
    assert not e.store.history('actions')


def test_later_termination_improves_diagnosis_without_downgrading_to_probe_failure():
    data={'type':'unresponsive','probable_cause':'probe failure','detected_at':'2026-12-13T10:00:05Z','onset_at':None}
    retain_specific_diagnosis(data,'container_crash','exit observed','2026-12-13T10:00:01Z')
    retain_specific_diagnosis(data,'unresponsive','probe unavailable',None)
    assert data['type']=='container_crash' and data['detection_seconds']==4
    assert [d['kind'] for d in data['diagnoses']]==['container_crash','unresponsive']


def test_kubernetes_configuration_failure_is_not_generic_unresponsiveness():
    pod={'metadata':{},'status':{'phase':'Pending','containerStatuses':[{'state':{'waiting':{'reason':'ErrImageNeverPull'}}}]}}
    kind,cause,_,_=diagnose(pod,{'live':None,'ready':None},{},100)
    assert kind=='configuration_failure' and 'ErrImageNeverPull' in cause


def test_critical_alert_marker_and_event_are_deduplicated(tmp_path):
    e,_,_,_=fixture(tmp_path);a=Advanced(e)
    e.store.set('advanced_policy',{'critical_after_seconds':60})
    data={'type':'unready','severity':'error','probable_cause':'fixture','pod':'fixture'}
    identifier,_=e.store.incident('fixture',data)
    incident={'id':identifier,'data':data}
    a.critical(incident,59)
    assert not e.store.history('events')
    a.critical(incident,61);a.critical(incident,90)
    assert len(e.store.history('events'))==1
    assert e.store.active_incidents()[0]['data']['critical_alert_emitted']


@pytest.mark.parametrize('body',[{'heal_attempts_per_incident':3},{'heal_attempts_per_deployment':5},{'rollback_after_seconds':0},{'critical_after_seconds':1},{'anything':'unbounded'}])
def test_policy_cannot_disable_bounds(body):
    with pytest.raises(ValidationError):AdvancedPolicy(**body)


def test_rollback_patch_checks_owner_digest_and_resource_version(tmp_path):
    _,d,_,_=fixture(tmp_path)
    stable=deepcopy(d['spec']['template'])
    d['spec']['template']['spec']['containers'][0]['image']='fixture:bad'
    requests=[]
    def handle(request):
        import json
        requests.append(json.loads(request.content))
        return httpx.Response(200,json={'metadata':{'generation':3}})
    api=SimpleNamespace(token_file=None,get=lambda path:deepcopy(d),client=httpx.Client(base_url='https://unit-fixture.invalid',transport=httpx.MockTransport(handle)))
    control=ControlAPI(api)
    try:
        with pytest.raises(ValueError):control.rollback_template(stable,'wrong-owner',template_digest(d['spec']['template']))
        with pytest.raises(ValueError):control.rollback_template(stable,'deployment','wrong-digest')
        assert not requests
        assert control.rollback_template(stable,'deployment',template_digest(d['spec']['template']))['metadata']['generation']==3
        assert requests[0][0]=={'op':'test','path':'/metadata/resourceVersion','value':'10'}
        assert requests[0][1]['value']==stable
    finally:api.client.close()


def test_efficiency_is_actual_fraction_and_missing_stays_missing():
    pod={'name':'fixture','usage':{'available':True,'cpu_cores':.025,'memory_bytes':32},'resources':{'cpu_request_cores':.05,'cpu_limit_cores':.5,'memory_request_bytes':64,'memory_limit_bytes':128}}
    row=efficiency([pod])['pods'][0]
    assert row['cpu_request_utilization_percent']==50 and row['memory_request_utilization_percent']==50
    pod['usage']['available']=False
    row=efficiency([pod])['pods'][0]
    assert row['cpu_cores'] is None and row['memory_limit_headroom_bytes'] is None
