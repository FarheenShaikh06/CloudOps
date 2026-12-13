import json

import pytest
from pydantic import ValidationError

from cloudops.manager.policy import ScalingPolicy, analyze
from cloudops.manager.store import Store
from cloudops.manager.control import ControlAPI, SCALE, HPAS


def metrics(**kwargs):
    return {"current": 2, "complete": True, "errors": [], "cpu_percent": 10, "memory_fraction": .3, "rps": 0,
            "latency_seconds": None, "failure_fraction": 0, "active": 0, "capacity_replicas": 4, **kwargs}


def test_multimetric_up_and_capacity_cooldown():
    policy = ScalingPolicy(mode="custom")
    for pressure in [{"cpu_percent": 100}, {"rps": 20, "latency_seconds": .2}, {"rps": 5, "latency_seconds": .8}, {"memory_fraction": .95}, {"failure_fraction": .2}]:
        assert analyze(policy, metrics(**pressure), now=100)["desired"] == 3
        assert analyze(policy, metrics(**pressure, capacity_replicas=2), now=100)["desired"] == 2
        assert analyze(policy, metrics(**pressure), now=100, last_scale=95)["desired"] == 2


def test_downscale_requires_continuous_quiet_and_no_active_work():
    policy = ScalingPolicy(mode="custom")
    low = metrics(current=4)
    assert analyze(policy, low, now=100)["low_since"] == 100
    assert analyze(policy, low, now=150, low_since=100)["desired"] == 4
    assert analyze(policy, low, now=161, low_since=100)["desired"] == 3
    assert analyze(policy, metrics(current=4, active=1), now=161, low_since=100)["desired"] == 4
    assert analyze(policy, metrics(current=4, complete=False), now=161, low_since=100)["low_since"] is None
    assert analyze(policy, metrics(current=4, cpu_percent=50), now=161, low_since=100)["desired"] == 3
    assert analyze(policy, metrics(current=4, cpu_percent=65), now=161, low_since=100)["desired"] == 4


def test_fixed_and_hpa_never_propose_custom_writes_and_invalid_bounds_fail():
    for mode in ["fixed", "hpa"]:
        assert analyze(ScalingPolicy(mode=mode), metrics(cpu_percent=200), now=100)["action"] == "hold"
    with pytest.raises(ValidationError):
        ScalingPolicy(max_replicas=100)
    with pytest.raises(ValidationError):
        ScalingPolicy(min_replicas=4, max_replicas=2)


def test_controller_api_rejects_unrelated_objects_before_network():
    api = ControlAPI(None)
    with pytest.raises(ValueError):
        api.request("PATCH", SCALE, {"spec": {"replicas": 9}})
    with pytest.raises(ValueError):
        api.request("DELETE", "/api/v1/namespaces/default/pods/unrelated")
    with pytest.raises(ValueError):
        api.request("POST", HPAS, {"metadata": {"name": "unrelated"}, "spec": {"scaleTargetRef": {}}})


def test_decisions_settings_and_events_survive_store_restart(tmp_path):
    path = tmp_path / "state.db"
    store = Store(path)
    store.set("policy", {"mode": "custom"})
    identity = store.decision("cloudops-scaler", "custom", 2, 3, "actual input fixture", {"cpu_percent": 90})
    store.finish(identity, "verified_ready")
    store.event("test_fixture", {"phase": 5})
    reopened = Store(path)
    assert reopened.get("policy")["mode"] == "custom"
    assert reopened.history("decisions")[0]["outcome"] == "verified_ready"
    assert reopened.history("events")[0]["payload"] == {"phase": 5}
