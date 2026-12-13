import asyncio
import time

import pytest

from cloudops.router.policy import Backend, Scheduler
from cloudops.router.service import discovered_backends


def backend(name, **kwargs):
    return Backend(name, name, "10.244.1.2", ready=True, health_at=100, latency_at=100, **kwargs)


def test_round_robin_and_least_active_ties():
    a, b = backend("a"), backend("b")
    scheduler = Scheduler()
    assert [scheduler.choose([a, b], "round_robin", 101)[0].name for _ in range(6)] == ["a", "b", "a", "b", "a", "b"]
    a.active = 3
    assert scheduler.choose([a, b], "least_connections", 101)[0] is b


def test_adaptive_reacts_to_actual_latency_load_and_fresh_cpu():
    a, b = backend("a", ewma_latency=.5), backend("b", ewma_latency=.02)
    scheduler = Scheduler()
    assert scheduler.choose([a, b], "adaptive", 101)[0] is b
    b.active = 100
    assert scheduler.choose([a, b], "adaptive", 101)[0] is a
    a.cpu_limit, a.cpu_cores, a.metric_at = .5, .4, 100
    a.cpu_at = 100
    assert a.score(101)[1]["cpu_fraction_of_limit"] == .8
    assert a.score(130)[1]["cpu_fraction_of_limit"] is None


def test_unready_stale_circuit_and_removed_tombstones_never_route():
    scheduler = Scheduler()
    for changes in [{"ready": False}, {"health_at": 80}, {"circuit_until": 110}, {"in_service": False}]:
        b = backend("a")
        for key, value in changes.items():
            setattr(b, key, value)
        assert scheduler.choose([b], "adaptive", 101)[0] is None


def test_capacity_limit_requires_queueing_instead_of_overloading_fast_pod():
    a, b = backend("a", active=4, ewma_latency=.001), backend("b", active=2, ewma_latency=.2)
    scheduler = Scheduler()
    assert scheduler.choose([a,b], "adaptive", 101)[0] is b
    b.active = 4
    assert scheduler.choose([a,b], "adaptive", 101)[0] is None


def test_discovery_requires_pod_uid_readiness_and_address_match():
    pod = {"metadata": {"uid": "test-uid", "name": "test-pod", "labels": {"app": "cloudops-sample"}},
           "spec": {"containers": [{"resources": {"limits": {"cpu": "500m"}}}]},
           "status": {"podIP": "10.244.1.2", "phase": "Running", "conditions": [{"type": "Ready", "status": "True"}]}}
    endpoint = {"conditions": {"ready": True}, "targetRef": {"uid": "test-uid"}, "addresses": ["10.244.1.2"]}
    slices = [{"metadata": {"labels": {"kubernetes.io/service-name": "cloudops-sample"}}, "ports": [{"name": "http", "port": 8000}], "endpoints": [endpoint]}]
    assert len(discovered_backends(slices, [pod])) == 1
    endpoint["conditions"]["terminating"] = True
    assert discovered_backends(slices, [pod]) == {}
    endpoint["conditions"].pop("terminating")
    endpoint["addresses"] = ["127.0.0.1"]
    assert discovered_backends(slices, [pod]) == {}
