"""Scoped deployment/test helpers; never print administrator tokens."""
import base64
from contextlib import contextmanager
import json
from pathlib import Path
import secrets
import subprocess
import time

import httpx
import yaml

from scripts import manage
from scripts.deploy_monitoring import apply_object
from scripts.image_downloads import ensure_image, PYTHON_IMAGE


def admin_token():
    raw = manage.kube("get", "secret", "cloudops-admin", "-n", "cloudops-management", "-o", "json", "--ignore-not-found", quiet=True)
    if raw.strip():
        return base64.b64decode(json.loads(raw)["data"]["token"]).decode()
    token = secrets.token_urlsafe(32)
    apply_object({"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "cloudops-admin", "namespace": "cloudops-management"},
                  "stringData": {"token": token}})
    return token


def build_runtime(version):
    manage.require_owner()
    ensure_image(PYTHON_IMAGE)
    image = "cloudops-runtime:" + version
    manage.run(["docker", "build", "--provenance=false", "-f", "Dockerfile.runtime", "-t", image, "."], timeout=600)
    manage.run([manage.KIND, "load", "docker-image", image, "--name", "cloudops"], timeout=240)
    return image


def configure_management_scrape():
    path = manage.ROOT / "infra/monitoring/prometheus.yml"
    config = yaml.safe_load(path.read_text())
    if not any(job["job_name"] == "cloudops-router" for job in config["scrape_configs"]):
        config["scrape_configs"].append({"job_name": "cloudops-router", "scrape_interval": "5s", "sample_limit": 2000,
            "kubernetes_sd_configs": [{"role": "pod", "namespaces": {"names": ["cloudops-management"]},
                "selectors": [{"role": "pod", "label": "app=cloudops-router"}]}],
            "relabel_configs": [{"source_labels": ["__meta_kubernetes_pod_container_port_name"], "regex": "http", "action": "keep"},
                                 {"source_labels": ["__meta_kubernetes_pod_name"], "target_label": "proxy_pod"}]})
        path.write_text(yaml.safe_dump(config, sort_keys=False))
    text = path.read_text()
    apply_object({"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "prometheus-config", "namespace": "cloudops-monitoring"},
                  "data": {"prometheus.yml": text}})
    # Wait for projected ConfigMap update before sending the normal SIGHUP reload.
    deadline = time.monotonic() + 100
    while time.monotonic() < deadline:
        mounted = manage.kube("exec", "-n", "cloudops-monitoring", "deployment/prometheus", "--", "cat", "/etc/prometheus/prometheus.yml", quiet=True)
        if mounted.strip() == text.strip():
            manage.kube("exec", "-n", "cloudops-monitoring", "deployment/prometheus", "--", "kill", "-HUP", "1")
            return
        time.sleep(2)
    raise RuntimeError("Prometheus projected config did not update")


@contextmanager
def tunnel(resource="service/cloudops-router", namespace="cloudops-management", port=18081, remote=8080, ready_path="/health/ready"):
    process = subprocess.Popen([*manage.KUBE, "port-forward", "-n", namespace, resource, f"{port}:{remote}", "--address", "127.0.0.1"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=manage.ROOT)
    try:
        deadline = time.monotonic() + 35
        with httpx.Client(trust_env=False, timeout=2) as client:
            while True:
                if process.poll() is not None:
                    raise RuntimeError(f"Tunnel port {port} conflict or target not ready")
                try:
                    if client.get(f"http://127.0.0.1:{port}{ready_path}").status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                if time.monotonic() > deadline:
                    raise RuntimeError("Tunnel readiness timeout")
                time.sleep(.5)
        yield f"http://127.0.0.1:{port}"
    finally:
        process.terminate()
        process.wait(timeout=10)
