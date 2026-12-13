"""Add two monitoring components to the owned cluster without changing its nodes/workload."""
import base64
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import yaml

if __package__:
    from . import manage
    from .image_downloads import ensure_image, PROMETHEUS_IMAGE, METRICS_IMAGE
else:
    import manage
    from image_downloads import ensure_image, PROMETHEUS_IMAGE, METRICS_IMAGE

ROOT = manage.ROOT
TLS = ROOT / "work/monitoring-pki"
NAMESPACE = "cloudops-monitoring"


def apply_object(obj):
    # Never print Secret data or pass private keys in command-line arguments.
    reply = subprocess.run([*manage.KUBE, "apply", "-f", "-"], input=json.dumps(obj), text=True,
                           encoding="utf-8", capture_output=True, timeout=60, cwd=ROOT)
    if reply.returncode:
        raise RuntimeError(f"Applying {obj['kind']} {obj['metadata']['name']} failed; inspect project resources")
    print(reply.stdout.strip(), flush=True)


def openssl(*args):
    executable = Path("C:/Program Files/Git/usr/bin/openssl.exe") if os.name == "nt" else Path("/usr/bin/openssl")
    return manage.run([executable, *args], quiet=True)


def load_pinned_image(image):
    manage.run([manage.KIND, "load", "docker-image", image, "--name", "cloudops"], timeout=240)
    repository, digest = image.split("@")
    repository = repository.rsplit(":", 1)[0]
    registry = repository.split("/")[0]
    if "." not in registry and ":" not in registry and registry != "localhost":
        repository = "docker.io/" + repository
    canonical = repository + "@" + digest
    # Docker's containerd store exports digest-only images without a repository
    # name. ctr imports them as import-DATE@digest. Restore only the exact pinned
    # public repository alias; never retag a different digest or touch core images.
    for node in ["cloudops-control-plane", "cloudops-worker", "cloudops-worker2"]:
        names = manage.run(["docker", "exec", node, "ctr", "-n", "k8s.io", "images", "list", "-q"], quiet=True).splitlines()
        for source in names:
            if source.startswith("import-") and source.endswith("@" + digest):
                normalized = "docker.io/library/" + source
                if normalized not in names:
                    manage.run(["docker", "exec", node, "ctr", "-n", "k8s.io", "images", "tag", source, normalized])
        if canonical not in names:
            source = next((name for name in names if name.endswith("@" + digest)), None)
            if source is None:
                raise RuntimeError("Imported pinned digest not present on " + node)
            manage.run(["docker", "exec", node, "ctr", "-n", "k8s.io", "images", "tag", source, canonical])
        # Verify CRI can resolve the immutable reference used in pod specifications.
        manage.run(["docker", "exec", node, "crictl", "inspecti", canonical], quiet=True)
    return canonical


def prepare_trust(nodes):
    TLS.mkdir(parents=True, exist_ok=True)
    roots, aliases, fingerprints = [], [], []
    expected = {"cloudops-control-plane", "cloudops-worker", "cloudops-worker2"}
    if {node["metadata"]["name"] for node in nodes} != expected:
        raise RuntimeError("Only the three known CloudOps nodes may supply kubelet trust")
    for node in nodes:
        name = node["metadata"]["name"]
        addresses = node["status"]["addresses"]
        ip = next(value["address"] for value in addresses if value["type"] == "InternalIP")
        ipaddress.ip_address(ip)
        if not any(value["type"] == "Hostname" and value["address"] == name for value in addresses):
            raise RuntimeError("Node hostname does not match the owned kind node")
        chain = manage.run(["docker", "exec", name, "cat", "/var/lib/kubelet/pki/kubelet.crt"], quiet=True)
        certificates = re.findall(r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", chain, re.S)
        if len(certificates) != 2:
            raise RuntimeError("Expected the kind leaf and its private per-node CA; review changed node PKI")
        leaf, ca = TLS / f"{name}-leaf.crt", TLS / f"{name}-ca.crt"
        leaf.write_text(certificates[0] + "\n")
        ca.write_text(certificates[1] + "\n")
        openssl("verify", "-CAfile", ca, "-verify_hostname", name, leaf)
        roots.append(certificates[1])
        aliases.append({"ip": ip, "hostnames": [name]})
        fingerprints.append({"node": name, "nodeUid": node["metadata"]["uid"], "hostname": name,
                             "caSha256": hashlib.sha256(ca.read_bytes()).hexdigest()})
    bundle = "\n".join(roots) + "\n"
    apply_object({"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "kubelet-trust", "namespace": NAMESPACE},
                  "data": {"kubelet-ca.crt": bundle}})
    (ROOT / "evidence/monitoring-trust.json").write_text(json.dumps({"kubeletTrust": fingerprints,
        "verification": "CA chain plus exact DNS hostname; no kubelet changes or TLS bypass"}, indent=2) + "\n")
    return aliases


def serving_certificate():
    ca, ca_key, cert, key = [TLS / name for name in ["monitoring-ca.crt", "monitoring-ca.key", "tls.crt", "tls.key"]]
    if not cert.exists():
        if not ca.exists():
            openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "365", "-subj", "/CN=CloudOps Local Monitoring CA",
                    "-keyout", ca_key, "-out", ca, "-addext", "basicConstraints=critical,CA:TRUE")
        openssl("x509", "-in", ca, "-checkend", "86400", "-noout")
        csr = TLS / "metrics-server.csr"
        openssl("req", "-new", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=metrics-server.cloudops-monitoring.svc",
                "-keyout", key, "-out", csr)
        extensions = TLS / "serving.ext"
        extensions.write_text("basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\nsubjectAltName=DNS:metrics-server.cloudops-monitoring.svc,DNS:metrics-server.cloudops-monitoring.svc.cluster.local\n")
        openssl("x509", "-req", "-in", csr, "-CA", ca, "-CAkey", ca_key, "-CAcreateserial", "-days", "90", "-out", cert, "-extfile", extensions)
    openssl("verify", "-CAfile", ca, "-verify_hostname", "metrics-server.cloudops-monitoring.svc", cert)
    openssl("x509", "-in", cert, "-checkend", "86400", "-noout")
    apply_object({"apiVersion": "v1", "kind": "Secret", "type": "kubernetes.io/tls",
                  "metadata": {"name": "metrics-server-tls", "namespace": NAMESPACE},
                  "data": {"tls.crt": base64.b64encode(cert.read_bytes()).decode(), "tls.key": base64.b64encode(key.read_bytes()).decode()}})
    return base64.b64encode(ca.read_bytes()).decode()


def deployment(name, image, aliases, args, port, requests, limits, mounts, volumes):
    return {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": name, "namespace": NAMESPACE},
        "spec": {"replicas": 1, "strategy": {"type": "Recreate"}, "selector": {"matchLabels": {"app": "cloudops-" + name}},
            "template": {"metadata": {"labels": {"app": "cloudops-" + name}}, "spec": {
                "serviceAccountName": "cloudops-" + name, "nodeSelector": {"cloudops.io/role": "workload"},
                "hostAliases": aliases, "securityContext": {"runAsNonRoot": True, "runAsUser": 65534, "runAsGroup": 65534,
                    "fsGroup": 65534, "seccompProfile": {"type": "RuntimeDefault"}}, "volumes": volumes,
                "containers": [{"name": name, "image": image, "imagePullPolicy": "Never", "args": args,
                    "ports": [{"name": "http" if port == 9090 else "https", "containerPort": port}],
                    "resources": {"requests": requests, "limits": limits}, "volumeMounts": mounts,
                    "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}},
                    "env": [{"name": "GOMEMLIMIT", "value": "192MiB" if port == 9090 else "96MiB"}],
                    "readinessProbe": {"httpGet": {"path": "/-/ready" if port == 9090 else "/readyz", "port": port,
                        "scheme": "HTTP" if port == 9090 else "HTTPS"}, "initialDelaySeconds": 10, "periodSeconds": 5, "timeoutSeconds": 3},
                    "livenessProbe": {"httpGet": {"path": "/-/healthy" if port == 9090 else "/livez", "port": port,
                        "scheme": "HTTP" if port == 9090 else "HTTPS"}, "initialDelaySeconds": 30, "periodSeconds": 10, "timeoutSeconds": 5, "failureThreshold": 5}}]}}}}


def main():
    manage.require_owner()
    nodes = json.loads(manage.kube("get", "nodes", "-o", "json", quiet=True))["items"]
    baseline = {"nodes": nodes,
                "pods": json.loads(manage.kube("get", "pods", "-n", "cloudops", "-l", "app=cloudops-sample", "-o", "json", quiet=True))["items"],
                "deployment": json.loads(manage.kube("get", "deployment", "cloudops-sample", "-n", "cloudops", "-o", "json", quiet=True))}
    (ROOT / "work/phase3-baseline.json").write_text(json.dumps(baseline))
    existing = json.loads(manage.kube("get", "apiservice", "v1beta1.metrics.k8s.io", "--ignore-not-found", "-o", "json", quiet=True) or "null")
    if existing and existing["spec"]["service"].get("namespace") != NAMESPACE:
        raise RuntimeError("An unrelated Metrics Server APIService already exists; refusing replacement")
    canonical_images = []
    for image in [PROMETHEUS_IMAGE, METRICS_IMAGE]:
        ensure_image(image)
        canonical_images.append(load_pinned_image(image))
    manage.kube("apply", "-f", "infra/monitoring/resources.yaml")
    aliases = prepare_trust(nodes)
    ca = serving_certificate()
    configuration = (ROOT / "infra/monitoring/prometheus.yml").read_text()
    apply_object({"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "prometheus-config", "namespace": NAMESPACE},
                  "data": {"prometheus.yml": configuration}})
    trust_mount = {"name": "trust", "mountPath": "/trust", "readOnly": True}
    trust_volume = {"name": "trust", "configMap": {"name": "kubelet-trust"}}
    prom = deployment("prometheus", canonical_images[0], aliases,
        ["--config.file=/etc/prometheus/prometheus.yml", "--storage.tsdb.path=/prometheus", "--storage.tsdb.retention.time=2h",
         "--storage.tsdb.retention.size=256MB", "--query.timeout=10s", "--query.max-samples=100000", "--query.max-concurrency=4"],
        9090, {"cpu": "100m", "memory": "96Mi"}, {"cpu": "500m", "memory": "256Mi"},
        [trust_mount, {"name": "config", "mountPath": "/etc/prometheus", "readOnly": True}, {"name": "data", "mountPath": "/prometheus"}],
        [trust_volume, {"name": "config", "configMap": {"name": "prometheus-config"}}, {"name": "data", "persistentVolumeClaim": {"claimName": "prometheus-data"}}])
    metrics = deployment("metrics-server", canonical_images[1], aliases,
        ["--secure-port=10250", "--kubelet-preferred-address-types=Hostname", "--kubelet-use-node-status-port",
         "--kubelet-certificate-authority=/trust/kubelet-ca.crt", "--metric-resolution=15s",
         "--tls-cert-file=/tls/tls.crt", "--tls-private-key-file=/tls/tls.key"],
        10250, {"cpu": "50m", "memory": "48Mi"}, {"cpu": "300m", "memory": "128Mi"},
        [trust_mount, {"name": "tls", "mountPath": "/tls", "readOnly": True}],
        [trust_volume, {"name": "tls", "secret": {"secretName": "metrics-server-tls", "defaultMode": 288}}])
    for obj in [prom, metrics]:
        apply_object(obj)
    apply_object({"apiVersion": "apiregistration.k8s.io/v1", "kind": "APIService", "metadata": {"name": "v1beta1.metrics.k8s.io"},
        "spec": {"group": "metrics.k8s.io", "version": "v1beta1", "groupPriorityMinimum": 100, "versionPriority": 100,
                 "service": {"name": "metrics-server", "namespace": NAMESPACE, "port": 443}, "caBundle": ca}})
    # Safe public manifests only: secret object is deliberately never written here.
    (ROOT / "work/monitoring-deployments.json").write_text(json.dumps({"apiVersion": "v1", "kind": "List", "items": [prom, metrics]}, indent=2))
    for name in ["prometheus", "metrics-server"]:
        manage.kube("rollout", "status", "deployment/" + name, "-n", NAMESPACE, "--timeout=180s", timeout=210)


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    main()
