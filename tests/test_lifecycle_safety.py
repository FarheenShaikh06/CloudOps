"""Validate isolation guards without mutating Docker, Kubernetes or GitHub."""

import importlib.util
import json
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("cloudops_manage", Path(__file__).resolve().parents[1] / "scripts/manage.py")
manage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(manage)


def test_cleanup_refuses_unknown_cluster_without_executing(monkeypatch, tmp_path):
    monkeypatch.setattr(manage, "OWNER", tmp_path / "owner.json")
    calls = []
    monkeypatch.setattr(manage, "run", lambda *args, **kwargs: calls.append(args))
    with pytest.raises(RuntimeError, match="ownership"):
        manage.cleanup()
    assert calls == []


def test_cleanup_refuses_other_repository_ownership(monkeypatch, tmp_path):
    owner = tmp_path / "owner.json"
    owner.write_text(json.dumps({"repository": "different-repository"}))
    monkeypatch.setattr(manage, "OWNER", owner)
    with pytest.raises(RuntimeError, match="ownership"):
        manage.require_owner()


def test_kubernetes_commands_always_select_project_config_and_context(monkeypatch):
    calls = []
    monkeypatch.setattr(manage, "run", lambda args, **kwargs: calls.append(args))
    manage.kube("get", "nodes")
    assert calls[0][1:5] == ["--kubeconfig", str(manage.KUBECONFIG), "--context", "kind-cloudops"]


def test_invalid_github_auth_prevents_remote_mutation(monkeypatch):
    calls = []

    def reject(args, **kwargs):
        calls.append(args)
        raise RuntimeError("Authentication invalid")

    monkeypatch.setattr(manage, "run", reject)
    with pytest.raises(RuntimeError, match="Authentication"):
        manage.publish()
    assert calls == [["gh", "auth", "status"]]
