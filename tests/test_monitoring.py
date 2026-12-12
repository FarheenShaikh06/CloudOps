"""Unit fixtures below test error semantics; live evidence is generated separately."""
import json

import httpx
import pytest
import yaml

from cloudops.monitoring.kubernetes import KubernetesAPI, InfrastructureMonitor, MetricsUnavailable, quantity, resource_sample
from cloudops.monitoring.prometheus import PrometheusClient
from scripts import deploy_monitoring


@pytest.mark.parametrize("value,cpu,expected", [("120000000n", True, .12), ("500m", True, .5), ("2", True, 2),
    ("250u", True, .00025), ("128Mi", False, 134217728), ("4Gi", False, 4294967296), ("1500K", False, 1500000)])
def test_resource_units(value, cpu, expected):
    assert quantity(value, cpu=cpu) == pytest.approx(expected)


@pytest.mark.parametrize("value", ["-1", "NaN", "1e9999", "unknown", "1bogus"])
def test_invalid_resource_values_are_rejected(value):
    with pytest.raises(ValueError):
        quantity(value)


def test_missing_and_stale_resource_usage_is_not_zero():
    assert resource_sample(None)["cpu_cores"] is None
    sample = {"timestamp": "1970-01-01T00:00:00Z", "window": "15s", "usage": {"cpu": "0", "memory": "0"}}
    result = resource_sample(sample, now=100)
    assert not result["available"] and result["memory_bytes"] is None
    assert result["reason"] == "stale_or_future"
    assert resource_sample(sample, now=10)["cpu_cores"] == 0  # observed real zero is valid


def prom_fixture(rows, *, clock=100):
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json={"status": "success", "data": {"resultType": "vector", "result": rows}}))
    return PrometheusClient(transport=transport, clock=lambda: clock)


@pytest.mark.parametrize("raw,timestamp,reason", [("NaN", 100, "non_finite_no_observations"), ("+Inf", 100, "non_finite_no_observations"),
    ("12", 20, "stale_or_future"), ("12", 200, "stale_or_future")])
def test_unusable_prometheus_values_are_explicitly_unavailable(raw, timestamp, reason):
    client = prom_fixture([{"metric": {"pod": "fixture"}, "value": [timestamp, raw]}])
    result = client.query("fixture")
    assert not result.available and result.reason == reason and result.samples == []
    client.close()


def test_fresh_zero_is_available_but_no_series_is_not():
    client = prom_fixture([{"metric": {"pod": "fixture"}, "value": [100, "0"]}])
    assert client.query("fixture").samples[0]["value"] == 0
    assert client.query("fixture").available
    client.close()
    client = prom_fixture([])
    assert client.query("absent").reason == "no_fresh_samples"
    client.close()


def test_prometheus_timeout_is_unavailable():
    def fail(request):
        raise httpx.ReadTimeout("fixture timeout", request=request)
    client = PrometheusClient(transport=httpx.MockTransport(fail))
    assert client.query("up").reason == "transport_or_http_error"
    client.close()


def test_external_prometheus_endpoint_is_rejected():
    with pytest.raises(ValueError):
        PrometheusClient("https://example.com")


def test_kubernetes_transport_failure_is_not_a_healthy_empty_cluster():
    api = KubernetesAPI(httpx.Client(base_url="https://fixture", transport=httpx.MockTransport(lambda _: httpx.Response(503))))
    result = InfrastructureMonitor(api).snapshot()
    assert not result["complete"] and result["nodes"] == [] and result["deployment"] is None
    assert set(result["errors"]) == {"nodes_unavailable", "pods_unavailable", "deployment_unavailable", "node_usage_unavailable", "pod_usage_unavailable"}
    api.close()


def test_kubeconfig_cannot_disable_tls(tmp_path):
    path = tmp_path / "config"
    path.write_text(yaml.safe_dump({"contexts": [{"name": "kind-cloudops", "context": {"cluster": "fixture", "user": "fixture"}}],
        "clusters": [{"name": "fixture", "cluster": {"server": "https://127.0.0.1:6443", "insecure-skip-tls-verify": True}}],
        "users": [{"name": "fixture", "user": {}}]}))
    with pytest.raises(ValueError, match="TLS bypass"):
        KubernetesAPI.from_kubeconfig(path)


def test_monitoring_deployments_drop_privileges_and_bound_resources():
    obj = deploy_monitoring.deployment("prometheus", "fixture@sha256:test", [], [], 9090,
        {"cpu": "100m", "memory": "96Mi"}, {"cpu": "500m", "memory": "256Mi"}, [], [])
    pod = obj["spec"]["template"]["spec"]
    assert pod["securityContext"]["runAsNonRoot"]
    assert pod["containers"][0]["securityContext"]["readOnlyRootFilesystem"]
    assert pod["containers"][0]["resources"]["limits"]["memory"] == "256Mi"


def test_local_ca_is_required_for_metrics_server_no_tls_bypass():
    from pathlib import Path
    source = (Path(__file__).resolve().parents[1] / "scripts/deploy_monitoring.py").read_text()
    assert "--kubelet-insecure-tls" not in source
    assert '"insecureSkipTLSVerify": True' not in source
