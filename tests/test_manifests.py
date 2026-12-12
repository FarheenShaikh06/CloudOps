"""Check security and isolation invariants before applying deployment YAML."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_three_node_topology_and_worker_scheduling():
    cluster = yaml.safe_load((ROOT / "infra/kind/cluster.yaml").read_text())
    assert [node["role"] for node in cluster["nodes"]] == ["control-plane", "worker", "worker"]
    assert cluster["networking"]["apiServerAddress"] == "127.0.0.1"
    objects = list(yaml.safe_load_all((ROOT / "infra/kubernetes/core.yaml").read_text()))
    deployment = next(obj for obj in objects if obj["kind"] == "Deployment")
    pod = deployment["spec"]["template"]["spec"]
    assert deployment["spec"]["replicas"] == 2
    assert pod["nodeSelector"] == {"cloudops.io/role": "workload"}
    assert pod["topologySpreadConstraints"][0]["whenUnsatisfiable"] == "DoNotSchedule"
    assert pod["automountServiceAccountToken"] is False
    container = pod["containers"][0]
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    assert container["securityContext"]["allowPrivilegeEscalation"] is False
    for resource in ["cpu", "memory"]:
        assert resource in container["resources"]["requests"]
        assert resource in container["resources"]["limits"]
    for probe in ["startupProbe", "livenessProbe", "readinessProbe"]:
        assert "httpGet" in container[probe]
    roles = [obj for obj in objects if obj["kind"] == "Role"]
    assert all(set(rule["verbs"]) <= {"get", "list", "watch"} for obj in roles for rule in obj["rules"])
    assert all("secrets" not in rule["resources"] for obj in roles for rule in obj["rules"])
