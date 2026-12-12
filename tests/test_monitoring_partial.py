import httpx

from cloudops.monitoring.prometheus import PrometheusClient


def test_known_pod_disappearing_cannot_be_hidden_by_another_healthy_pod():
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json={"status": "success", "data": {
        "resultType": "vector", "result": [{"metric": {"pod": "present"}, "value": [100, "1"]}]}}))
    client = PrometheusClient(transport=transport, clock=lambda: 100)
    results = client.application(expected_pods=["present", "missing"])
    metric = results["requests_per_second"]
    assert not metric["available"]
    assert metric["missing_pods"] == ["missing"]
    assert len(metric["samples"]) == 1  # no invented zero for the absent pod
    client.close()
