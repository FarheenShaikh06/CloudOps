"""Synthetic failed-operation/restart fixtures; not live Kubernetes evidence."""
import asyncio
from types import SimpleNamespace
import pytest
from cloudops.manager.service import Engine
from cloudops.manager.policy import ScalingPolicy
from cloudops.manager.store import Store
from cloudops.manager.control import SCALE


class Control:
    def __init__(self):self.items=[];self.fail_create=False;self.keep_deleted=False
    def hpas(self):return self.items
    def owned_hpa(self,item):return item['metadata']['name']=='cloudops-sample'
    def create_hpa(self,policy):
        if self.fail_create:raise RuntimeError('Injected HPA POST failure')
        self.items=[{'metadata':{'name':'cloudops-sample'},'spec':{'scaleTargetRef':{'name':'cloudops-sample'}}}]
    def request(self,method,path,*args):
        if method=='DELETE' and not self.keep_deleted:self.items=[]
        if path==SCALE:return {'spec':{'replicas':2}}


def engine(tmp_path):
    e=Engine.__new__(Engine);e.store=Store(tmp_path/'state.db');e.policy=ScalingPolicy();e.lock=asyncio.Lock()
    e.owns=lambda:True;e.control=Control();e.transition_recovery=False;e.low_since=None
    return e


def test_failed_hpa_activation_does_not_commit_a_false_owner_and_can_resume_after_restart(tmp_path):
    e=engine(tmp_path);e.control.fail_create=True
    with pytest.raises(RuntimeError):asyncio.run(e.change_policy(ScalingPolicy(mode='hpa')))
    assert e.policy.mode=='fixed' and e.store.get('policy',{'mode':'fixed'})['mode']=='fixed'
    assert e.store.get('transitioning') and e.store.get('policy_transition')['target']['mode']=='hpa'
    reopened=Store(tmp_path/'state.db');e.store=reopened;e.control.fail_create=False
    asyncio.run(e.change_policy(ScalingPolicy(**reopened.get('policy_transition')['target']),resume=True))
    assert e.policy.mode=='hpa' and not reopened.get('transitioning')
    assert reopened.get('policy_transition')['attempts']==2 and len(e.control.hpas())==1


def test_unobserved_hpa_delete_keeps_custom_writes_paused(tmp_path,monkeypatch):
    e=engine(tmp_path);e.control.create_hpa(None);e.control.keep_deleted=True
    async def instant(_):pass
    monkeypatch.setattr('cloudops.manager.service.asyncio.sleep',instant)
    with pytest.raises(RuntimeError,match='deletion'):asyncio.run(e.change_policy(ScalingPolicy(mode='custom')))
    assert e.store.get('transitioning') and e.policy.mode=='fixed'
    assert e.control.hpas()


def test_failed_fixed_scale_does_not_activate_unreconciled_policy(tmp_path):
    e=engine(tmp_path)
    async def rejected(*args,**kwargs):raise RuntimeError('Injected /scale conflict')
    e.scale=rejected
    with pytest.raises(RuntimeError):asyncio.run(e.change_policy(ScalingPolicy(fixed_replicas=3)))
    assert e.policy.fixed_replicas==2 and e.store.get('transitioning')
