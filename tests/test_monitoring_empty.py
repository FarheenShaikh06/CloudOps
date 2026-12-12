from cloudops.monitoring.kubernetes import resource_sample


def test_missing_container_usage_is_unavailable_instead_of_an_invented_zero():
    result = resource_sample({"timestamp": "1970-01-01T00:00:00Z", "containers": []}, now=10)
    assert not result["available"]
    assert result["cpu_cores"] is None and result["memory_bytes"] is None
