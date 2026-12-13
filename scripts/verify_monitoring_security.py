"""Real TLS rejection and least-privilege API reads; no credentials in evidence."""
import base64
from datetime import datetime, timezone
import json
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import time

import httpx
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import manage
from cloudops.monitoring import KubernetesAPI, InfrastructureMonitor


def main(output_path=None):
    manage.require_owner()
    report = {"observedAt": datetime.now(timezone.utc).isoformat(), "checks": [], "passed": False}

    def check(name, passed):
        report["checks"].append({"name": name, "passed": bool(passed)})
        if not passed:
            raise RuntimeError(name)

    tunnel = None
    try:
        # The scoped token is only held in memory, not logged, stored or passed as
        # a command-line argument. No admin client certificate is used below.
        token = manage.kube("create", "token", "cloudops-monitor-reader", "-n", "cloudops-monitoring", "--duration=10m", quiet=True).strip()
        config = yaml.safe_load(manage.KUBECONFIG.read_text())
        selected = next(c["context"] for c in config["contexts"] if c["name"] == "kind-cloudops")
        cluster = next(c["cluster"] for c in config["clusters"] if c["name"] == selected["cluster"])
        trust = ssl.create_default_context(cadata=base64.b64decode(cluster["certificate-authority-data"]).decode())
        client = httpx.Client(base_url=cluster["server"], verify=trust, trust_env=False, timeout=5,
                              headers={"Authorization": "Bearer " + token})
        api = KubernetesAPI(client)
        snapshot = InfrastructureMonitor(api).snapshot()
        check("scoped reader collects all required infrastructure data", snapshot["complete"])
        check("scoped reader cannot read secrets", client.get("/api/v1/namespaces/cloudops/secrets").status_code == 403)
        # A GET to scale is not allowed either; never issue a mutation as a test.
        check("scoped reader cannot access deployment scale", client.get("/apis/apps/v1/namespaces/cloudops/deployments/cloudops-sample/scale").status_code == 403)
        api.close()
        sa = "system:serviceaccount:cloudops-monitoring:cloudops-monitor-reader"
        reply = subprocess.run([*manage.KUBE, "auth", "can-i", "patch", "deployments", "--subresource=scale", "-n", "cloudops", "--as", sa],
                               capture_output=True, text=True, timeout=30)
        check("scoped reader cannot mutate scale", reply.stdout.strip() == "no")
        tunnel = subprocess.Popen([*manage.KUBE, "port-forward", "-n", "cloudops-monitoring", "service/metrics-server", "18250:443", "--address", "127.0.0.1"],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 20
        while True:
            try:
                with socket.create_connection(("127.0.0.1", 18250), timeout=2):
                    break
            except OSError:
                if time.monotonic() > deadline:
                    raise RuntimeError("TLS verification tunnel did not start")
                time.sleep(.2)
        trusted = ssl.create_default_context(cafile=str(ROOT / "work/monitoring-pki/monitoring-ca.crt"))
        hostname = "metrics-server.cloudops-monitoring.svc"

        def connect(context, name):
            with socket.create_connection(("127.0.0.1", 18250), timeout=3) as raw:
                with context.wrap_socket(raw, server_hostname=name) as secured:
                    return bool(secured.getpeercert())

        check("Metrics Server TLS accepts trusted CA and correct hostname", connect(trusted, hostname))
        for label, context, name in [("wrong hostname", trusted, "not-a-cloudops-node.invalid"),
                                      ("untrusted CA", ssl.create_default_context(), hostname)]:
            rejected = False
            try:
                connect(context, name)
            except ssl.SSLCertVerificationError:
                rejected = True
            check("Metrics Server TLS rejects " + label, rejected)
        report["passed"] = True
    except Exception as error:
        report["error"] = str(error)
        raise
    finally:
        if tunnel:
            tunnel.terminate()
            tunnel.wait(timeout=10)
        (Path(output_path) if output_path else ROOT / "evidence/phase3-security-verification.json").write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
