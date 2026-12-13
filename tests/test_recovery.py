from datetime import datetime, timezone
from datetime import timedelta
import asyncio
from types import SimpleNamespace

from cloudops.manager.recovery import budget_allowed, diagnose, owned_pods
from cloudops.manager.store import Store
from cloudops.manager.recovery import Recovery, workload_recovered


def test_owner_chain_is_required_even_when_labels_match():
    deployment = {"metadata": {"uid": "deployment"}}
    rs = {"metadata": {"uid": "rs", "ownerReferences": [{"kind": "Deployment", "uid": "deployment", "controller": True}]}}
    pod = {"metadata": {"labels": {"app": "cloudops-sample"}, "ownerReferences": []}}
    assert not owned_pods(deployment, [rs], [pod])
    pod["metadata"]["ownerReferences"] = [{"kind": "ReplicaSet", "uid": "rs", "controller": True}]
    assert owned_pods(deployment, [rs], [pod]) == [pod]
    rs["metadata"]["ownerReferences"][0]["uid"] = "someone-else"
    assert not owned_pods(deployment, [rs], [pod])


def test_diagnosis_separates_readiness_liveness_and_backoff():
    pod = {"metadata": {}, "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "False"}]}}
    assert diagnose(pod, {"live": 200, "ready": 503}, {}, 100)[0] == "unready"
    assert diagnose(pod, {"live": None, "ready": None}, {}, 100)[0] == "unresponsive"
    pod["status"]["containerStatuses"] = [{"state": {"waiting": {"reason": "CrashLoopBackOff"}}, "restartCount": 2}]
    assert diagnose(pod, {}, {}, 100)[0] == "repeated_failure"


def test_historical_crash_is_not_reported_repeatedly():
    stamp = datetime.now(timezone.utc)
    pod = {"metadata": {}, "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}],
        "containerStatuses": [{"restartCount": 1, "lastState": {"terminated": {"finishedAt": stamp.isoformat(), "exitCode": 23}}}]}}
    assert diagnose(pod, {}, {}, stamp.timestamp())[0] == "container_crash"
    assert diagnose(pod, {}, {"restarts": 1}, stamp.timestamp())[0] is None


def test_incident_dedup_migration_restart_and_failed_attempt(tmp_path):
    path = tmp_path / "history.db"
    store = Store(path)
    store.decision("test", "fixed", 2, 2, "fixture", {})
    identifier, created = store.incident("pod:x", {"type": "unready", "detected_at": "fixture"})
    assert created
    assert store.incident("pod:x", {}) == (identifier, False)
    action = store.action(identifier, "cloudops-healer", "delete_unhealthy_pod", "attempting", {})
    store.finish_action(action, "failed", {"error": "fixture denied"})
    reopened = Store(path)
    assert reopened.history("actions")[0]["outcome"] == "failed"
    assert reopened.active_incidents()[0]["id"] == identifier
    assert reopened.history("decisions")[0]["reason"] == "fixture"
    reopened.update_incident(identifier, {"recovery_seconds": 2.5}, "resolved")
    assert reopened.incident("pod:x", {})[1]


def test_recovery_budgets_backoff_and_cooldown():
    def action(at, incident=1):
        return {"actor": "cloudops-healer", "action": "delete_unhealthy_pod", "incident_id": incident,
                "created_at": datetime.fromtimestamp(at, timezone.utc).isoformat()}
    assert budget_allowed([], 1000, 1)[0]
    assert not budget_allowed([action(990, 2)], 1000, 1)[0]
    assert not budget_allowed([action(960)], 1000, 1)[0]
    assert not budget_allowed([action(800), action(900)], 1000, 1)[0]
    assert not budget_allowed([action(800, i) for i in range(4)], 1000, 10)[0]
    assert budget_allowed([action(100)], 1000, 1)[0]


def test_prune_preserves_open_incidents_and_actions(tmp_path):
    store = Store(tmp_path / "history.db")
    identifier, _ = store.incident("open", {})
    store.action(identifier, "observer", "wait", "unresolved", {})
    store.prune()
    assert store.active_incidents()[0]["id"] == identifier
    assert store.history("actions")


def test_native_process_recovered_before_ready_condition_blocks_delete(tmp_path):
    store = Store(tmp_path / "race.db")
    pod = {"metadata": {"name": "cloudops-sample-test", "uid": "pod"}, "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "False"}]}}
    identifier, _ = store.incident("pod", {"deployment_uid": "deployment", "pod_uid": "pod"})
    engine = SimpleNamespace(store=store, lock=asyncio.Lock(), owns=lambda: True)
    recovery = Recovery(engine)
    recovery.collect = lambda: ({"metadata": {"uid": "deployment"}}, [pod], [], {}, {"pod": {"live": 200, "ready": 200}}, {})
    try:
        asyncio.run(recovery.delete(store.active_incidents()[0], pod))
        assert store.history("actions") == []
    finally:
        recovery.http.close()


def test_rollout_and_exact_routed_pods_are_required_for_recovery():
    dep = {"metadata": {"generation": 2}, "spec": {"replicas": 2}, "status": {
        "observedGeneration": 2, "replicas": 2, "updatedReplicas": 2, "availableReplicas": 2}}
    pods = [{"metadata": {"name": name}, "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}]}} for name in ("a", "b")]
    router = {"discovery_age_seconds": 1, "backends": [{"name": name, "eligible": True} for name in ("a", "b")]}
    assert workload_recovered(dep, pods, router)
    dep["status"]["updatedReplicas"] = 1
    assert not workload_recovered(dep, pods, router)  # Old replicas can mask a failed rollout.
    dep["status"]["updatedReplicas"] = 2
    router["backends"][1]["name"] = "unrelated"
    assert not workload_recovered(dep, pods, router)


def test_real_termination_is_not_lost_during_startup_grace(tmp_path):
    stamp = datetime.now(timezone.utc)
    dep = {"metadata": {"uid": "deployment", "generation": 1}, "spec": {"replicas": 1}, "status": {
        "observedGeneration": 1, "replicas": 1, "updatedReplicas": 1, "availableReplicas": 1}}
    pod = {"metadata": {"name": "cloudops-sample-fixture", "uid": "young-pod", "creationTimestamp": (stamp-timedelta(seconds=5)).isoformat()},
        "spec": {"containers": [{"resources": {"limits": {"cpu": "500m", "memory": "128Mi"}}}]},
        "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}], "containerStatuses": [{"restartCount": 1,
            "lastState": {"terminated": {"exitCode": 23, "finishedAt": stamp.isoformat()}}}]}}
    store = Store(tmp_path/"young-crash.db")
    engine = SimpleNamespace(store=store, lock=asyncio.Lock())
    recovery = Recovery(engine)
    recovery.collect = lambda: (dep, [pod], [], {}, {"young-pod": {"live": 200, "ready": 200}}, {
        "backends": [{"name": "cloudops-sample-fixture", "eligible": True}], "discovery_age_seconds": 1})
    try:
        asyncio.run(recovery.cycle())
        assert store.active_incidents()[0]["data"]["type"] == "container_crash"
        asyncio.run(recovery.cycle())
        assert store.history("incidents")[0]["status"] == "resolved"
        assert not store.history("actions")
    finally:
        recovery.http.close()
