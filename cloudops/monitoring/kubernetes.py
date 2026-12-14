"""Verified-TLS Kubernetes reads, resource quantity parsing, and current-state snapshots."""
import base64
from datetime import datetime, timezone
from decimal import Decimal
import ipaddress
import math
import os
from pathlib import Path
import re
import ssl
import tempfile
import time
from urllib.parse import urlsplit

import httpx
import yaml


class MetricsUnavailable(RuntimeError):
    pass


def quantity(value, *, cpu=False):
    text = str(value)
    match = re.fullmatch(r"([+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)([a-zA-Z]*)", text)
    if not match:
        raise ValueError("Invalid non-negative Kubernetes resource quantity")
    number, suffix = match.groups()
    factors = {"": 1, "n": 1e-9, "u": 1e-6, "m": 1e-3} if cpu else {
        "": 1, "Ki": 1024, "Mi": 1024**2, "Gi": 1024**3, "Ti": 1024**4,
        "k": 1000, "K": 1000, "M": 1000**2, "G": 1000**3, "T": 1000**4}
    if suffix not in factors:
        raise ValueError("Unsupported resource unit")
    value = float(Decimal(number) * Decimal(str(factors[suffix])))
    if not math.isfinite(value):
        raise ValueError("Non-finite resource quantity")
    return value


def resource_sample(item, *, max_age=45, now=None):
    if not item:
        return {"available": False, "cpu_cores": None, "memory_bytes": None, "reason": "missing_metrics"}
    try:
        parsed = datetime.fromisoformat(item["timestamp"].replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("Missing timestamp timezone")
        instant = parsed.timestamp()
        age = (time.time() if now is None else now) - instant
        if age > max_age or age < -5:
            return {"available": False, "cpu_cores": None, "memory_bytes": None, "reason": "stale_or_future", "timestamp": item["timestamp"]}
        usages = [c["usage"] for c in item["containers"]] if "containers" in item else [item["usage"]]
        if not usages:
            raise ValueError("No container resource observations")
        return {"available": True, "cpu_cores": sum(quantity(u["cpu"], cpu=True) for u in usages),
                "memory_bytes": sum(quantity(u["memory"]) for u in usages), "timestamp": item["timestamp"],
                "window": item.get("window"), "reason": None}
    except (KeyError, ValueError, TypeError):
        return {"available": False, "cpu_cores": None, "memory_bytes": None, "reason": "invalid_metrics"}


class KubernetesAPI:
    def __init__(self, client, *, token_file=None):
        self.client, self.token_file = client, token_file

    @classmethod
    def from_kubeconfig(cls, path, *, context="kind-cloudops"):
        config = yaml.safe_load(Path(path).read_text())
        selected = next(c["context"] for c in config["contexts"] if c["name"] == context)
        cluster = next(c["cluster"] for c in config["clusters"] if c["name"] == selected["cluster"])
        user = next(u["user"] for u in config["users"] if u["name"] == selected["user"])
        server = urlsplit(cluster["server"])
        if server.scheme != "https" or not (server.hostname == "localhost" or ipaddress.ip_address(server.hostname).is_loopback):
            raise ValueError("Local kubeconfig must select a verified HTTPS loopback server")
        if cluster.get("insecure-skip-tls-verify") or "exec" in user or "auth-provider" in user:
            raise ValueError("TLS bypass and external credential plugins are not permitted")
        trust = ssl.create_default_context(cadata=base64.b64decode(cluster["certificate-authority-data"]).decode())
        # SSLContext loads client material into memory; temporary files are removed
        # before requests and never committed or printed.
        with tempfile.TemporaryDirectory(prefix="cloudops-client-") as directory:
            cert, key = Path(directory) / "client.crt", Path(directory) / "client.key"
            cert.write_bytes(base64.b64decode(user["client-certificate-data"]))
            key.write_bytes(base64.b64decode(user["client-key-data"]))
            trust.load_cert_chain(cert, key)
        return cls(httpx.Client(base_url=cluster["server"], verify=trust, trust_env=False, timeout=5))

    @classmethod
    def in_cluster(cls, directory="/var/run/secrets/kubernetes.io/serviceaccount"):
        directory = Path(directory)
        host, port = os.environ["KUBERNETES_SERVICE_HOST"], os.getenv("KUBERNETES_SERVICE_PORT_HTTPS", "443")
        trust = ssl.create_default_context(cafile=str(directory / "ca.crt"))
        return cls(httpx.Client(base_url=f"https://{host}:{port}", verify=trust, trust_env=False, timeout=5), token_file=directory / "token")

    def get(self, path):
        if not path.startswith(("/api/v1/", "/apis/apps/v1/", "/apis/metrics.k8s.io/v1beta1/", "/apis/discovery.k8s.io/v1/")) or ".." in path or "?" in path:
            raise ValueError("Unsupported read-only API path")
        headers = {"Authorization": "Bearer " + self.token_file.read_text().strip()} if self.token_file else {}
        try:
            reply = self.client.get(path, headers=headers)
            reply.raise_for_status()
            return reply.json()
        except (httpx.HTTPError, ValueError) as error:
            raise MetricsUnavailable("Kubernetes endpoint unavailable or invalid response") from error

    def close(self):
        self.client.close()


class InfrastructureMonitor:
    def __init__(self, api, namespace="cloudops", deployment="cloudops-sample", max_age=45):
        if not all(re.fullmatch(r"[a-z0-9][a-z0-9-]*", value) for value in [namespace, deployment]):
            raise ValueError("Invalid resource name")
        self.api, self.namespace, self.deployment, self.max_age = api, namespace, deployment, max_age

    def snapshot(self):
        ns = self.namespace
        result = {"observed_at": datetime.now(timezone.utc).isoformat(), "nodes": [], "pods": [], "deployment": None, "errors": []}
        paths = {"nodes": "/api/v1/nodes", "pods": f"/api/v1/namespaces/{ns}/pods",
                 "deployment": f"/apis/apps/v1/namespaces/{ns}/deployments/{self.deployment}",
                 "node_usage": "/apis/metrics.k8s.io/v1beta1/nodes", "pod_usage": f"/apis/metrics.k8s.io/v1beta1/namespaces/{ns}/pods"}
        data = {}
        for name, path in paths.items():
            try:
                data[name] = self.api.get(path)
            except MetricsUnavailable:
                data[name] = {}
                result["errors"].append(name + "_unavailable")
        node_usage = {i["metadata"]["name"]: i for i in data["node_usage"].get("items", [])}
        pod_usage = {i["metadata"]["name"]: i for i in data["pod_usage"].get("items", [])}
        for node in data["nodes"].get("items", []):
            name = node["metadata"]["name"]
            usage = resource_sample(node_usage.get(name), max_age=self.max_age)
            capacity = node["status"]["capacity"]
            cpu, memory = quantity(capacity["cpu"], cpu=True), quantity(capacity["memory"])
            usage.update(cpu_percent_of_capacity=100 * usage["cpu_cores"] / cpu if usage["available"] and cpu else None,
                         memory_percent_of_capacity=100 * usage["memory_bytes"] / memory if usage["available"] and memory else None)
            conditions = {c["type"]: c["status"] for c in node["status"]["conditions"]}
            result["nodes"].append({"name": name, "uid": node["metadata"]["uid"], "ready": conditions.get("Ready") == "True",
                                    "roles": [k.split("/", 1)[1] for k in node["metadata"].get("labels", {}) if k.startswith("node-role.kubernetes.io/")] or (["worker"] if node["metadata"].get("labels", {}).get("cloudops.io/role") == "workload" else []),
                                    "kubelet_version": node["status"]["nodeInfo"]["kubeletVersion"],
                                    "operating_system": node["status"]["nodeInfo"]["osImage"],
                                    "conditions": conditions, "capacity_cpu_cores": cpu, "capacity_memory_bytes": memory, "usage": usage})
        for pod in data["pods"].get("items", []):
            name = pod["metadata"]["name"]
            limits = [c.get("resources", {}).get("limits", {}) for c in pod["spec"]["containers"]]
            requests = [c.get("resources", {}).get("requests", {}) for c in pod["spec"]["containers"]]
            cpu_req = sum(quantity(r["cpu"], cpu=True) for r in requests) if all("cpu" in r for r in requests) else None
            mem_limit = sum(quantity(r["memory"]) for r in limits) if all("memory" in r for r in limits) else None
            usage = resource_sample(pod_usage.get(name), max_age=self.max_age)
            usage.update(cpu_percent_of_request=100 * usage["cpu_cores"] / cpu_req if usage["available"] and cpu_req else None,
                         memory_percent_of_limit=100 * usage["memory_bytes"] / mem_limit if usage["available"] and mem_limit else None)
            result["pods"].append({"name": name, "uid": pod["metadata"]["uid"], "node": pod["spec"].get("nodeName"),
                "phase": pod["status"]["phase"], "ready": any(c["type"] == "Ready" and c["status"] == "True" for c in pod["status"].get("conditions", [])),
                "restart_count": sum(c["restartCount"] for c in pod["status"].get("containerStatuses", [])), "usage": usage,
                "resources":{"cpu_request_cores":cpu_req,"memory_request_bytes":sum(quantity(r["memory"]) for r in requests) if all("memory" in r for r in requests) else None,
                    "cpu_limit_cores":sum(quantity(r["cpu"],cpu=True) for r in limits) if all("cpu" in r for r in limits) else None,"memory_limit_bytes":mem_limit}})
        dep = data["deployment"]
        if dep:
            result["deployment"] = {"name": dep["metadata"]["name"], "uid": dep["metadata"]["uid"], "generation": dep["metadata"]["generation"],
                "desired": dep["spec"].get("replicas", 1), "current": dep.get("status", {}).get("replicas", 0),
                "ready": dep.get("status", {}).get("readyReplicas", 0), "available": dep.get("status", {}).get("availableReplicas", 0)}
        result["complete"] = not result["errors"] and bool(result["nodes"]) and bool(result["pods"]) and bool(result["deployment"]) and all(
            row["usage"]["available"] for row in result["nodes"] + result["pods"])
        return result
