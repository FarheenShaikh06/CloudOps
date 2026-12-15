"""Synthetic authenticated transport fixtures, separate from live evidence."""
import asyncio
from types import SimpleNamespace
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from cloudops.backend.service import api
from cloudops.backend.service import import_benchmark,upload_benchmark_artifact
from fastapi import HTTPException
from cloudops.backend.security import Security
from cloudops.benchmark_results import BenchmarkResults
from cloudops.cloud_journal import CloudJournal
from cloudops.manager.store import Store
from test_benchmark_results import report

TOKEN='unit-fixture-benchmark-administrator-only'


@pytest.fixture
def setup(tmp_path,monkeypatch):
    monkeypatch.setenv('CLOUDOPS_ADMIN_TOKEN',TOKEN)
    store=Store(tmp_path/'state.db');journal=CloudJournal(store)
    results=BenchmarkResults(store,tmp_path/'artifacts')
    engine=SimpleNamespace(store=store,lock=asyncio.Lock(),owns=lambda:True)
    app=FastAPI();app.state.engine=engine
    app.state.backend=SimpleNamespace(security=Security(),benchmarks=results,integrations=SimpleNamespace(journal=journal,enabled=True))
    app.include_router(api)
    return TestClient(app),engine,results,journal


def test_protected_upload_and_actual_manifest_readback(setup):
    client,engine,results,journal=setup
    path='/api/v1/benchmarks/scaling-custom-1/artifacts/requests.csv'
    assert client.put(path,content=b'fixture').status_code==401
    headers={'Authorization':'Bearer '+TOKEN}
    uploaded=client.put(path,content=b'fixture,raw,bytes\n',headers=headers)
    assert uploaded.status_code==200
    metadata=uploaded.json()['data'];value=report();value['artifact_manifest']=[metadata]
    assert client.post('/api/v1/benchmarks',json=value,headers=headers).status_code==200
    assert client.post('/api/v1/benchmarks',json=value,headers=headers).status_code==200
    downloaded=client.get(path,headers=headers)
    assert downloaded.content==b'fixture,raw,bytes\n'
    assert downloaded.headers['x-artifact-sha256']==metadata['sha256']
    assert 'attachment' in downloaded.headers['content-disposition']
    assert client.get('/api/v1/benchmarks',headers=headers).json()['data']['state']=='available'
    assert client.get('/api/v1/benchmarks/scaling-custom-1',headers=headers).json()['data']['metrics']['p95_latency_ms'] is None
    archived=[r for r in journal.pending() if r['kind']=='benchmarks']
    assert len(archived)==1 and archived[0]['record']['artifact_manifest'][0]['sha256']==metadata['sha256']


def test_follower_and_invalid_paths_cannot_mutate_evidence(setup):
    client,engine,results,journal=setup;headers={'Authorization':'Bearer '+TOKEN}
    assert client.put('/api/v1/benchmarks/_invalid/artifacts/x.csv',content=b'x',headers=headers).status_code==422
    engine.owns=lambda:False
    assert client.post('/api/v1/benchmarks',json=report(),headers=headers).status_code==409
    assert client.post('/api/v1/integrations/retry',json={'confirm':True},headers=headers).status_code==409
    assert results.list()['items']==[]


def test_download_rejects_bytes_that_differ_from_persisted_manifest(setup):
    client,engine,results,journal=setup
    metadata=results.write_artifact('scaling-custom-1','requests.csv',b'original\n')
    value=report();value['artifact_manifest']=[metadata];results.save(value)
    results.artifact_path('scaling-custom-1','requests.csv').write_bytes(b'corrupted\n')
    reply=client.get('/api/v1/benchmarks/scaling-custom-1/artifacts/requests.csv',headers={'Authorization':'Bearer '+TOKEN})
    assert reply.status_code==409
    assert 'corrupted' not in reply.text


def test_deep_json_is_sanitized_as_invalid_input(setup):
    client,*_=setup
    payload=b'{"nested":'+b'['*1100+b'0'+b']'*1100+b'}'
    reply=client.post('/api/v1/benchmarks',content=payload,headers={'Authorization':'Bearer '+TOKEN})
    assert reply.status_code in {400,422}
    assert '[[[' not in reply.json()['detail']


def test_upload_timeout_is_explicit_and_does_not_commit_an_artifact(setup):
    client,engine,results,journal=setup
    async def expired_stream():
        raise TimeoutError('private transport context')
        yield b''
    request=SimpleNamespace(stream=expired_stream,app=client.app)
    with pytest.raises(HTTPException) as metadata_error:asyncio.run(import_benchmark(request))
    assert metadata_error.value.status_code==408
    with pytest.raises(HTTPException) as artifact_error:asyncio.run(upload_benchmark_artifact('timeout-fixture','requests.csv',request))
    assert artifact_error.value.status_code==408
    assert 'private' not in artifact_error.value.detail
    assert not (results.root/'timeout-fixture').exists()
