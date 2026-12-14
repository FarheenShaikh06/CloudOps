"""Synthetic log-input safety fixtures, separate from live logging evidence."""
from types import SimpleNamespace
import httpx

from cloudops.integrations import Integrations
from cloudops.local_cloud import HOST_ENDPOINT
from cloudops.manager.store import Store
from cloudops.manager.recovery import DEP,RS,BASE


def test_log_tails_are_owned_scoped_attributed_and_deduplicated(tmp_path):
    dep={'metadata':{'uid':'deployment'}}
    rs={'metadata':{'uid':'rs','ownerReferences':[{'kind':'Deployment','uid':'deployment','controller':True}]}}
    pod={'metadata':{'uid':'pod','name':'cloudops-sample-fixture','labels':{'app':'cloudops-sample'},'ownerReferences':[{'kind':'ReplicaSet','uid':'rs','controller':True}]},'status':{'containerStatuses':[{'state':{'running':{}}}]}}
    foreign={'metadata':{'uid':'foreign','name':'foreign','labels':{'app':'cloudops-sample'}}}
    requests=[]
    def handler(request):
        requests.append(str(request.url))
        return httpx.Response(200,text='2026-12-14T00:00:01Z INFO: GET /work 200\n2026-12-14T00:00:02Z INFO: GET /health/ready 200\n')
    data={DEP:dep,RS:{'items':[rs]},BASE+'/pods':{'items':[pod,foreign]}}
    client=httpx.Client(base_url='https://unit-fixture.invalid',transport=httpx.MockTransport(handler))
    engine=SimpleNamespace(store=Store(tmp_path/'state.db'),api=SimpleNamespace(get=lambda path:data[path],client=client,token_file=None))
    worker=Integrations(engine,HOST_ENDPOINT)
    try:
        worker.pod_logs();worker.pod_logs()
        pending=worker.journal.pending()
        assert len(pending)==1
        record=pending[0]['record']
        assert record['namespace']=='cloudops' and record['pod_uid']=='pod' and record['correlation']=='pod:pod'
        assert record['message']=='INFO: GET /work 200'
        assert all('/pods/cloudops-sample-fixture/log?' in url for url in requests)
        assert 'sinceTime=' in requests[1]
    finally:
        client.close();worker.close()
