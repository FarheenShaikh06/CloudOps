import asyncio
from types import SimpleNamespace
from cloudops.backend.service import history
from cloudops.manager.store import Store


def test_rows_with_only_unknown_replica_values_remain_unavailable(tmp_path):
    store=Store(tmp_path/'state.db');store.sample({'replicas':None,'desired':None})
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(engine=SimpleNamespace(store=store))))
    result=asyncio.run(history(request,metric='replicas',minutes=15))
    assert result['available'] is False and result['reason']=='no_recorded_observations'
    assert result['data']['series'][0]['values'][0][1] is None
    store.sample({'replicas':2,'desired':2})
    assert asyncio.run(history(request,metric='replicas',minutes=15))['available'] is True
