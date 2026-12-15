"""Pure lifecycle safety tests; no Docker/Kubernetes/browser calls are made."""

import json
from pathlib import Path

import pytest

from scripts import platform as lifecycle


def test_rbac_expected_denials_use_exit_one_without_becoming_command_errors(monkeypatch):
    from types import SimpleNamespace
    def reply(args,**kwargs):
        deny='secrets' in args or ('delete' in args and ('cloudops-observer' in ' '.join(args) or 'kube-system' in args))
        return SimpleNamespace(stdout='no\n' if deny else 'yes\n',returncode=1 if deny else 0)
    monkeypatch.setattr(lifecycle.subprocess,'run',reply)
    result=lifecycle._rbac_report()
    assert result['passed'] and len(result['checks'])==6


def test_rbac_transport_failure_is_never_mistaken_for_expected_denial(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(lifecycle.subprocess,'run',lambda *a,**kw:SimpleNamespace(stdout='no',returncode=2))
    assert not lifecycle._rbac_report()['passed']


def test_restart_waits_for_api_before_waiting_for_nodes(monkeypatch):
    calls=[]
    def warming(*args,**kwargs):
        calls.append(args)
        if '/readyz' in args:
            if len(calls)<3:raise RuntimeError('API warming')
            return 'ok'
        return ''
    monkeypatch.setattr(lifecycle,'kube',warming)
    monkeypatch.setattr(lifecycle.time,'sleep',lambda seconds:None)
    monkeypatch.setattr(lifecycle,'kubernetes_nodes',lambda **kw:{'node':{'ready':True}})
    assert lifecycle._wait_for_nodes()['node']['ready']
    assert len(calls)==4 and calls[-1][0]=='wait'


def test_lifecycle_redirects_do_not_forward_a_management_request():
    assert lifecycle._NoRedirect().redirect_request(None,None,302,'redirect',{},'https://example.com') is None


def _inspect_item(name, *, cluster="cloudops", role=None, running=False):
    return {
        "Name": "/" + name,
        "Config": {"Labels": {
            "io.x-k8s.kind.cluster": cluster,
            "io.x-k8s.kind.role": role or ("control-plane" if name.endswith("control-plane") else "worker"),
        }},
        "State": {"Running": running, "Status": "running" if running else "exited"},
    }


def test_owned_container_validation_rejects_unknown_cluster_before_action(monkeypatch):
    calls = []

    monkeypatch.setattr(lifecycle, "_require_owner", lambda: None)
    monkeypatch.setattr(
        lifecycle,
        "_json_command",
        lambda args, **kwargs: [
            _inspect_item("cloudops-control-plane", running=True),
            _inspect_item("cloudops-worker", running=True, cluster="n8n"),
            _inspect_item("cloudops-worker2", running=True),
        ],
    )
    monkeypatch.setattr(lifecycle, "run_command", lambda *args, **kwargs: calls.append(args))

    with pytest.raises(lifecycle.OwnershipError):
        lifecycle._stop_owned_nodes()
    assert calls == []


def test_owned_container_validation_rejects_unexpected_name(monkeypatch):
    monkeypatch.setattr(lifecycle, "_require_owner", lambda: None)
    monkeypatch.setattr(
        lifecycle,
        "_json_command",
        lambda args, **kwargs: [
            _inspect_item("cloudops-control-plane"),
            _inspect_item("cloudops-worker"),
            _inspect_item("n8n"),
        ],
    )
    with pytest.raises(lifecycle.OwnershipError):
        lifecycle.owned_node_containers()


def test_stop_targets_only_running_owned_nodes_and_preserves_unrelated(monkeypatch):
    calls = []
    monkeypatch.setattr(lifecycle, "_require_owner", lambda: None)
    monkeypatch.setattr(
        lifecycle,
        "_json_command",
        lambda args, **kwargs: [
            _inspect_item("cloudops-control-plane", running=True),
            _inspect_item("cloudops-worker", running=False),
            _inspect_item("cloudops-worker2", running=True),
        ],
    )
    monkeypatch.setattr(lifecycle, "run_command", lambda args, **kwargs: calls.append(list(args)) or "")

    result = lifecycle._stop_owned_nodes()

    assert result["stopped"] == ["cloudops-control-plane", "cloudops-worker2"]
    assert calls == [["docker", "stop", "--time", "30", "cloudops-control-plane", "cloudops-worker2"]]
    assert all("n8n" not in call for call in calls)
    assert all("rm" not in call and "delete" not in call for call in calls)


def test_kube_command_keeps_repository_config_and_context():
    assert lifecycle.manage.KUBE[0] == "kubectl"
    assert "--kubeconfig" in lifecycle.manage.KUBE
    assert str(lifecycle.manage.KUBECONFIG) in lifecycle.manage.KUBE
    assert lifecycle.manage.KUBE[lifecycle.manage.KUBE.index("--context") + 1] == "kind-cloudops"


def test_start_refuses_existing_operations_when_owner_check_fails(monkeypatch):
    calls = []
    monkeypatch.setattr(lifecycle, "_ensure_linux_docker", lambda **kwargs: {})
    monkeypatch.setattr(lifecycle, "_cluster_present", lambda: True)
    monkeypatch.setattr(lifecycle, "_require_owner", lambda: (_ for _ in ()).throw(lifecycle.OwnershipError("ownership")))
    monkeypatch.setattr(lifecycle, "run_command", lambda *args, **kwargs: calls.append(args))

    with pytest.raises(lifecycle.OwnershipError):
        lifecycle.start()
    assert calls == []


def test_stop_never_terminates_unknown_helper(monkeypatch, tmp_path):
    monkeypatch.setattr(lifecycle, "ACCESS_STATE", tmp_path / "local-access.json")
    monkeypatch.setattr(lifecycle, "ACCESS_STOP", tmp_path / "local-access.stop")
    lifecycle.ACCESS_STATE.write_text(json.dumps({"pid": 424242, "managed_ports": {"18083": True}}))
    monkeypatch.setattr(lifecycle, "_owned_helper_pid", lambda pid: False)
    monkeypatch.setattr(lifecycle, "_pid_alive", lambda pid: True)

    result = lifecycle._stop_access_helper()

    assert result["helper"] == "unknown_process_not_touched"
    assert lifecycle.ACCESS_STOP.exists()


def test_stop_public_flow_disarms_before_helper_and_nodes(monkeypatch):
    calls = []
    monkeypatch.setattr(lifecycle, "_require_owner", lambda: calls.append("owner"))
    monkeypatch.setattr(lifecycle, "_stop_manager_safely", lambda: calls.append("manager") or {"available": True, "actions": []})
    monkeypatch.setattr(lifecycle, "_stop_access_helper", lambda: calls.append("helper") or {"status": "stopped"})
    monkeypatch.setattr(lifecycle, "_stop_owned_nodes", lambda: calls.append("nodes") or {"stopped": lifecycle.OWNED_NODES})

    result = lifecycle.stop()

    assert calls == ["owner", "manager", "helper", "nodes"]
    assert result["pvc_preserved"] is True
    assert result["cluster_deleted"] is False


def test_stop_surfaces_unconfirmed_manager_cleanup_and_writes_record(monkeypatch, tmp_path):
    recovery = tmp_path / "platform-stop-recovery.json"
    calls = []
    monkeypatch.setattr(lifecycle, "STOP_RECOVERY", recovery)
    monkeypatch.setattr(lifecycle, "_require_owner", lambda: None)
    monkeypatch.setattr(lifecycle, "_stop_manager_safely", lambda: {
        "available": False,
        "disarmed": False,
        "warning": "manager unavailable",
        "actions": [],
    })
    monkeypatch.setattr(lifecycle, "_stop_access_helper", lambda: calls.append("helper") or {"status": "stopped"})
    monkeypatch.setattr(lifecycle, "_stop_owned_nodes", lambda: calls.append("nodes") or {"stopped": []})

    result = lifecycle.stop()

    assert result["ok"] is False
    assert result["manager"]["disarmed"] is False
    assert result["warnings"] == ["manager unavailable"]
    assert json.loads(recovery.read_text())["requires_review_before_fault_testing"] is True
    assert calls == ["helper", "nodes"]


def test_helper_ownership_requires_this_checkout_absolute_script(monkeypatch):
    expected = str(lifecycle._helper_script())
    monkeypatch.setattr(lifecycle, "_process_command_line", lambda pid: f"python.exe {expected}")
    assert lifecycle._owned_helper_pid(4242) is True

    other_checkout = expected.replace(str(lifecycle.manage.ROOT), "C:/other-checkout")
    monkeypatch.setattr(lifecycle, "_process_command_line", lambda pid: f"python.exe {other_checkout}")
    assert lifecycle._owned_helper_pid(4242) is False

    monkeypatch.setattr(lifecycle, "_process_command_line", lambda pid: "python.exe -m scripts.serve_local")
    monkeypatch.setattr(lifecycle, "_process_cwd", lambda pid: str(lifecycle.manage.ROOT))
    assert lifecycle._owned_helper_pid(4242) is True
    monkeypatch.setattr(lifecycle, "_process_cwd", lambda pid: "C:/other-checkout")
    assert lifecycle._owned_helper_pid(4242) is False


def test_helper_start_accepts_verified_child_pid_from_launcher(monkeypatch, tmp_path):
    state_path = tmp_path / "local-access.json"
    stop_path = tmp_path / "local-access.stop"
    monkeypatch.setattr(lifecycle, "ACCESS_STATE", state_path)
    monkeypatch.setattr(lifecycle, "ACCESS_STOP", stop_path)
    monkeypatch.setattr(lifecycle, "_owned_helper_pid", lambda pid: pid == 200)
    monkeypatch.setattr(lifecycle, "_pid_alive", lambda pid: pid == 200)
    calls = []

    class Launcher:
        pid = 100

        def poll(self):
            return None

    def fake_popen(args, **kwargs):
        calls.append(list(args))
        state_path.write_text(json.dumps({"pid": 200, "managed_ports": {}}))
        return Launcher()

    monkeypatch.setattr(lifecycle.subprocess, "Popen", fake_popen)
    result = lifecycle._start_access_helper()

    assert result["pid"] == 200
    assert result["launcher_pid"] == 100
    assert calls[0][1] == str(lifecycle._helper_script())


def test_explicit_create_builds_frontend_in_dashboard_directory(monkeypatch, tmp_path):
    dashboard = tmp_path / "dashboard"
    dashboard.mkdir()
    (dashboard / "package.json").write_text("{}")
    (dashboard / "package-lock.json").write_text("{}")
    monkeypatch.setattr(lifecycle.manage, "ROOT", tmp_path)
    monkeypatch.setattr(lifecycle.shutil, "which", lambda name: name)
    calls = []

    def fake_run(args, **kwargs):
        calls.append((list(args), kwargs.get("cwd")))
        if list(args)[1:] == ["run", "build"]:
            (dashboard / "dist").mkdir()
            (dashboard / "dist" / "index.html").write_text("built")
        return ""

    monkeypatch.setattr(lifecycle, "run_command", fake_run)
    lifecycle._build_frontend()

    npm = "npm.cmd" if lifecycle.os.name == "nt" else "npm"
    assert calls == [([npm, "ci"], dashboard), ([npm, "run", "build"], dashboard)]


def test_explicit_create_verifies_core_before_floci(monkeypatch):
    events = []
    monkeypatch.setattr(lifecycle, "_cluster_present", lambda: False)
    monkeypatch.setattr(lifecycle.manage, "KIND", Path("definitely-missing-kind.exe"))
    monkeypatch.setattr(lifecycle.manage, "setup", lambda: events.append("setup"))
    monkeypatch.setattr(lifecycle, "_build_frontend", lambda: events.append("frontend"))
    monkeypatch.setattr(lifecycle.manage, "install_tools", lambda: events.append("tools"))
    monkeypatch.setattr(lifecycle.manage, "create", lambda: events.append("cluster"))
    monkeypatch.setattr(lifecycle.manage, "build", lambda: events.append("sample_build"))
    monkeypatch.setattr(lifecycle.manage, "deploy", lambda: events.append("sample_deploy"))
    monkeypatch.setattr(lifecycle, "health_report", lambda: events.append("core_health") or {"ok": True, "checks": {}})
    monkeypatch.setattr(lifecycle, "run_command", lambda args, **kwargs: events.append(list(args)))

    lifecycle._create_fresh_platform()

    modules = [event[-1] for event in events if isinstance(event, list)]
    assert events[:7] == ["tools", "setup", "frontend", "cluster", "sample_build", "sample_deploy", [lifecycle.manage.PYTHON, "-m", "scripts.deploy_monitoring"]]
    assert modules.index("scripts.deploy_router") < modules.index("scripts.deploy_manager")
    assert events.index("core_health") < next(i for i, event in enumerate(events) if isinstance(event, list) and event[-1] == "scripts.deploy_floci")


def test_module_import_has_no_benchmark_dependency(monkeypatch):
    # The module imports stdlib and repository lifecycle helpers only; this
    # guard documents that startup does not require Locust/benchmark extras.
    assert hasattr(lifecycle, "start")
    assert not hasattr(lifecycle, "locust")
