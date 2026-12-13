from pathlib import Path
import base64
import json
import secrets
import sys
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import manage
from scripts.runtime_support import admin_token, build_runtime, apply_object


def main():
    manage.require_owner()
    admin_token()
    existing = manage.kube("get", "secret", "cloudops-fault-controls", "-n", "cloudops-management", "--ignore-not-found", "-o", "json", quiet=True)
    token = base64.b64decode(json.loads(existing)["data"]["token"]).decode() if existing.strip() else secrets.token_urlsafe(32)
    apply_object({"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "cloudops-fault-controls", "namespace": "cloudops-management"},
                  "stringData": {"token": token}})
    apply_object({"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "cloudops-demo-controls", "namespace": "cloudops"},
                  "stringData": {"token": token}})
    objects = list(yaml.safe_load_all((ROOT / "infra/manager/resources.yaml").read_text()))
    image = next(o for o in objects if o["kind"] == "Deployment")["spec"]["template"]["spec"]["containers"][0]["image"]
    build_runtime(image.split(":")[-1])
    manage.kube("apply", "-f", "infra/manager/resources.yaml")
    manage.kube("rollout", "status", "deployment/cloudops-manager", "-n", "cloudops-management", "--timeout=150s", timeout=180)


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    main()
