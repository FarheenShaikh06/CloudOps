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

    def testing_environment(self, env):
        """Only the bounded testing subsystem supplies this saved/restored env list."""
        from .recovery import DEP
        current = self.api.get(DEP)
        if current["metadata"]["name"] != "cloudops-sample" or not isinstance(env, list):
            raise ValueError("Invalid testing target")
        headers = {"Content-Type": "application/strategic-merge-patch+json"}
        if self.api.token_file:
            headers["Authorization"] = "Bearer "+self.api.token_file.read_text().strip()
        # Replace the entire array so an expired window cannot leave a token ref.
        body = {"metadata": {"resourceVersion": current["metadata"]["resourceVersion"]}, "spec": {"template": {"spec": {
            "containers": [{"name": "sample", "env": [{"$patch": "replace"}, *env]}]}}}}
        response = self.api.client.patch(DEP, headers=headers, json=body)
        if response.status_code >= 400:
            raise MetricsUnavailable(f"Testing environment change failed: HTTP {response.status_code}")
        return response.json()

    def rollback_template(self,template,deployment_uid,failed_digest):
        from .recovery import DEP
        from .advanced import template_digest
        current=self.api.get(DEP)
        if current["metadata"]["uid"]!=deployment_uid or template_digest(current["spec"]["template"])!=failed_digest:
            raise ValueError("Rollback target UID/template changed")
        containers=template.get("spec",{}).get("containers",[])
        if template.get("metadata",{}).get("labels",{}).get("app")!="cloudops-sample" or len(containers)!=1 or containers[0].get("name")!="sample":
            raise ValueError("Stored template is outside the sample workload")
        headers={"Content-Type":"application/json-patch+json"}
        if self.api.token_file:headers["Authorization"]="Bearer "+self.api.token_file.read_text().strip()
        body=[{"op":"test","path":"/metadata/resourceVersion","value":current["metadata"]["resourceVersion"]},
              {"op":"replace","path":"/spec/template","value":template}]
        reply=self.api.client.patch(DEP,headers=headers,json=body)
        if reply.status_code>=400:raise MetricsUnavailable(f"Guarded rollback failed: HTTP {reply.status_code}")
        return reply.json()

    def delete_pod(self, candidate):
        from .recovery import owned_pods, ready, DEP, RS, BASE
        name = candidate["metadata"]["name"]
        if not re.fullmatch(r"cloudops-sample-[a-z0-9-]+", name):
            raise ValueError("Recovery target is outside the sample workload")
        deployment = self.api.get(DEP)
        current = self.api.get(BASE+"/pods/"+name)
        owned = owned_pods(deployment, self.api.get(RS)["items"], [current])
        if not owned or current["metadata"]["uid"] != candidate["metadata"]["uid"] or ready(current) or current["metadata"].get("deletionTimestamp"):
            raise ValueError("Recovery target ownership, UID or unhealthy precondition changed")
        headers = {"Authorization": "Bearer " + self.api.token_file.read_text().strip()} if self.api.token_file else {}
        response = self.api.client.request(
            "DELETE", BASE+"/pods/"+name, headers=headers, json={"apiVersion": "v1", "kind": "DeleteOptions",
                "preconditions": {"uid": current["metadata"]["uid"]}, "gracePeriodSeconds": 5})
        if response.status_code >= 400:
            raise MetricsUnavailable(f"Guarded pod deletion failed: HTTP {response.status_code}")
        return response.json()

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
