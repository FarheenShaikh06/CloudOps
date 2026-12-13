from datetime import datetime, timezone
import re

from cloudops.monitoring.kubernetes import MetricsUnavailable

SCALE = "/apis/apps/v1/namespaces/cloudops/deployments/cloudops-sample/scale"
HPAS = "/apis/autoscaling/v2/namespaces/cloudops/horizontalpodautoscalers"
HPA = HPAS + "/cloudops-sample"
LEASES = "/apis/coordination.k8s.io/v1/namespaces/cloudops-management/leases"
LEASE = LEASES + "/cloudops-manager"


class ControlAPI:
    def __init__(self, api):
        self.api = api

    def request(self, method, path, body=None, *, optional=False):
        allowed = {SCALE: {"GET", "PATCH"}, HPAS: {"GET", "POST"}, HPA: {"GET", "DELETE"},
                   LEASES: {"POST"}, LEASE: {"GET", "PATCH"}}
        if method not in allowed.get(path, set()):
            raise ValueError("Infrastructure mutation is outside the explicit controller scope")
        if path == SCALE and method == "PATCH" and not 2 <= body.get("spec", {}).get("replicas", 0) <= 4:
            raise ValueError("Replica count exceeds the laptop safety bounds")
        if path == HPAS and method == "POST":
            target = body.get("spec", {}).get("scaleTargetRef", {})
            if body.get("metadata", {}).get("name") != "cloudops-sample" or target != {"apiVersion": "apps/v1", "kind": "Deployment", "name": "cloudops-sample"}:
                raise ValueError("HPA target/name is outside scope")
        headers = {"Authorization": "Bearer " + self.api.token_file.read_text().strip()} if self.api.token_file else {}
        if method == "PATCH":
            headers["Content-Type"] = "application/merge-patch+json"
        response = self.api.client.request(method, path, headers=headers, json=body)
        if optional and response.status_code == 404:
            return None
        if response.status_code in {409, 410}:
            raise MetricsUnavailable("Concurrent Kubernetes object update; no overwrite attempted")
        if response.status_code >= 400:
            raise MetricsUnavailable(f"Scoped API operation failed: HTTP {response.status_code}")
        return response.json()

    def hpas(self):
        return self.request("GET", HPAS)["items"]

    def owned_hpa(self, item):
        return item["metadata"].get("labels", {}).get("app.kubernetes.io/part-of") == "cloudops" and item["metadata"]["name"] == "cloudops-sample"

    def create_hpa(self, policy):
        return self.request("POST", HPAS, {"apiVersion": "autoscaling/v2", "kind": "HorizontalPodAutoscaler",
            "metadata": {"name": "cloudops-sample", "namespace": "cloudops", "labels": {"app.kubernetes.io/part-of": "cloudops"}},
            "spec": {"scaleTargetRef": {"apiVersion": "apps/v1", "kind": "Deployment", "name": "cloudops-sample"},
                "minReplicas": policy.min_replicas, "maxReplicas": policy.max_replicas,
                "metrics": [{"type": "Resource", "resource": {"name": "cpu", "target": {"type": "Utilization", "averageUtilization": int(policy.cpu_target_percent)}}}],
                "behavior": {"scaleUp": {"stabilizationWindowSeconds": 0, "policies": [{"type": "Pods", "value": 1, "periodSeconds": 15}]},
                    "scaleDown": {"stabilizationWindowSeconds": policy.stabilization_seconds, "policies": [{"type": "Pods", "value": 1, "periodSeconds": 15}]}}}})
