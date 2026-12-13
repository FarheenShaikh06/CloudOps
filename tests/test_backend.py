from types import SimpleNamespace
import json

from fastapi import FastAPI, Depends
from fastapi.testclient import TestClient
import httpx
import pytest
from pydantic import ValidationError

from cloudops.backend.security import Security, authenticated
from cloudops.backend.service import auth, Backend
from cloudops.backend.testing import FaultConfig, WindowConfig
from cloudops.backend.workloads import TrafficConfig, Workloads
from cloudops.manager.store import Store
from cloudops.monitoring.prometheus import PrometheusClient

FIXTURE_TOKEN = "unit-fixture-local-admin-credential-only"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("CLOUDOPS_ADMIN_TOKEN", FIXTURE_TOKEN)
    app = FastAPI()
    app.state.backend = SimpleNamespace(security=Security())
    app.include_router(auth)
    @app.put("/mutation", dependencies=[Depends(authenticated)])
    async def mutation():
        return {"changed": True}
    return TestClient(app)


def test_bearer_authentication_and_untrusted_origin(client):
    assert client.put("/mutation").status_code == 401
    assert client.put("/mutation", headers={"Authorization": "Bearer "+FIXTURE_TOKEN}).status_code == 200
    assert client.put("/mutation", headers={"Authorization": "Bearer "+FIXTURE_TOKEN, "Origin": "https://outside.invalid"}).status_code == 403


def test_browser_session_requires_csrf_and_logout_invalidates(client):
    response = client.post("/api/v1/auth/login", json={"token": FIXTURE_TOKEN})
    assert response.status_code == 200
    assert "HttpOnly" in response.headers["set-cookie"] and "SameSite=strict" in response.headers["set-cookie"]
    # Cookie path is /api; use an actual API mutation for the CSRF guard.
    assert client.post("/api/v1/auth/logout").status_code == 403
    assert client.post("/api/v1/auth/logout", headers={"X-CloudOps-CSRF": response.json()["csrf"]}).status_code == 200
    assert client.get("/api/v1/auth/session").status_code == 401


def test_one_time_ticket_is_consumed_once(client):
    ticket = client.post("/api/v1/auth/tickets", headers={"Authorization": "Bearer "+FIXTURE_TOKEN}).json()["ticket"]
    assert client.post("/api/v1/auth/redeem", json={"ticket": ticket}).status_code == 200
    assert client.post("/api/v1/auth/redeem", json={"ticket": ticket}).status_code == 401


def test_failed_signin_is_rate_limited(client):
    for _ in range(5):
        assert client.post("/api/v1/auth/login", json={"token": "wrong-unit-fixture-credential"}).status_code == 401
    assert client.post("/api/v1/auth/login", json={"token": FIXTURE_TOKEN}).status_code == 429


@pytest.mark.parametrize("payload", [{"concurrency": 13}, {"duration_seconds": 181}, {"profile": "unbounded"}, {"url": "https://outside.invalid"}])
def test_traffic_bounds_and_no_arbitrary_target(payload):
    with pytest.raises(ValidationError):
        TrafficConfig(**payload)


def test_fault_requires_confirmation_and_bounded_target():
    with pytest.raises(ValidationError):
        FaultConfig(pod_uid="outside/target", mode="crash", confirm=True)
    with pytest.raises(ValidationError):
        WindowConfig(enabled=True, confirm=False)
    with pytest.raises(ValidationError):
        FaultConfig(pod_uid="unit-fixture-pod", mode="crash", confirm=True, duration_seconds=31)


def test_database_migration_and_interrupted_jobs_are_durable(tmp_path):
    path = tmp_path/"state.db"
    store = Store(path)
    identifier = store.decision("fixture", "fixed", 2, 2, "migration fixture", {})
    with store.connection() as db:
        db.execute("PRAGMA user_version=2")
    reopened = Store(path)
    assert reopened.history("decisions")[0]["id"] == identifier
    reopened.save_job({"id": "fixture", "kind": "traffic", "status": "running", "started_at": "2026-12-13T00:00:00Z"})
    Workloads(reopened)
    assert Store(path).jobs()[0]["status"] == "interrupted"
    with reopened.connection() as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3


def test_record_filters_and_pagination_use_actual_rows(tmp_path):
    store = Store(tmp_path/"history.db")
    one, _ = store.incident("one", {"type": "unready", "severity": "error"})
    store.incident("two", {"type": "cpu_pressure", "severity": "warning"})
    result = store.records("incidents", filters={"type": "unready", "severity": "error"})
    assert result["total"] == 1 and result["items"][0]["id"] == one
    assert store.records("incidents", limit=1, offset=1)["total"] == 2
    with pytest.raises(ValueError):
        store.records("settings")


def test_historical_nonfinite_samples_are_gaps_not_zero():
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"status": "success", "data": {
        "resultType": "matrix", "result": [{"metric": {}, "values": [[100,"NaN"],[110,"1.25"]]}]}}))
    client = PrometheusClient(transport=transport, clock=lambda: 120)
    try:
        result = client.range_query("fixture", minutes=1)
        assert result["series"][0]["values"] == [[100,None],[110,1.25]]
        with pytest.raises(ValueError):
            client.range_query("fixture", minutes=121)
    finally:
        client.close()


def test_backend_outage_exposes_unavailable_values(tmp_path):
    from cloudops.monitoring.prometheus import QueryResult
    engine = SimpleNamespace(store=Store(tmp_path/"state.db"), monitor=SimpleNamespace(snapshot=lambda: {
        "complete": True, "errors": [], "nodes": [], "pods": [], "deployment": None}),
        router=SimpleNamespace(get=lambda path: httpx.Response(200, json={"backends": []}, request=httpx.Request("GET", "http://unit-fixture/"))),
        prom=SimpleNamespace(query=lambda expression: QueryResult(False, reason="transport_or_http_error")))
    value = Backend(engine).gather()
    assert "prometheus_router_target_unavailable" in value["errors"]
    assert all(not metric["available"] and metric["value"] is None for metric in value["metrics"].values())
