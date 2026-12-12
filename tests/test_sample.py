import asyncio
import time

from fastapi.testclient import TestClient

from sample_app.main import app, fault, MAX_CPU, MAX_DELAY


def test_identity_work_and_real_metrics():
    with TestClient(app) as client:
        identity = client.get("/identity").json()
        assert identity["instance"]
        started = time.perf_counter()
        response = client.get("/work?delay_ms=25&cpu_ms=10")
        assert response.status_code == 200
        assert time.perf_counter() - started >= .025
        assert response.json()["iterations"] > 0
        assert response.headers["x-cloudops-instance"] == identity["instance"]
        metrics = client.get("/metrics")
        assert "cloudops_requests_total" in metrics.text
        assert "cloudops_request_duration_seconds_bucket" in metrics.text


def test_limits_and_disabled_faults(monkeypatch):
    monkeypatch.delenv("CLOUDOPS_TESTING_ENABLED", raising=False)
    with TestClient(app) as client:
        for query in ["delay_ms=-1", f"delay_ms={MAX_DELAY+1}", f"cpu_ms={MAX_CPU+1}"]:
            assert client.get(f"/work?{query}").status_code == 422
        assert client.post("/testing/failure", json={"mode": "crash"}).status_code == 403


def test_authorized_bounded_fault_and_recovery(monkeypatch):
    token = "test-only-ephemeral-token-123456789"
    monkeypatch.setenv("CLOUDOPS_TESTING_ENABLED", "true")
    monkeypatch.setenv("CLOUDOPS_TEST_TOKEN", token)
    headers = {"X-CloudOps-Test-Token": token}
    try:
        with TestClient(app) as client:
            assert client.post("/testing/failure", json={"mode": "unhealthy"}).status_code == 403
            assert client.post("/testing/failure", headers=headers,
                               json={"mode": "unhealthy", "duration_seconds": 31}).status_code == 422
            assert client.post("/testing/failure", headers=headers,
                               json={"mode": "unhealthy", "duration_seconds": 1}).status_code == 200
            assert client.get("/health/ready").status_code == 503
            assert client.get("/health/live").status_code == 200
            assert client.get("/work").status_code == 503
            time.sleep(1.05)
            assert client.get("/health/ready").status_code == 200
            assert client.post("/testing/failure", headers=headers, json={"mode": "unresponsive"}).status_code == 200
            assert client.get("/health/live").status_code == 503
            assert client.post("/testing/failure", headers=headers, json={"mode": "reset"}).status_code == 200
            assert client.get("/health/live").status_code == 200
    finally:
        fault.update(mode="none", until=0.0)


def test_work_concurrency_is_bounded():
    import httpx

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local") as client:
            replies = await asyncio.gather(*(client.get("/work?delay_ms=100") for _ in range(8)))
            assert sum(r.status_code == 200 for r in replies) == 4
            assert sum(r.status_code == 429 for r in replies) == 4

    asyncio.run(exercise())
