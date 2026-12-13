import json
from pathlib import Path
import sys

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import manage
from scripts.deploy_monitoring import apply_object
from scripts.runtime_support import admin_token, build_runtime, configure_management_scrape


def main():
    manage.require_owner()
    objects = list(yaml.safe_load_all((ROOT / "infra/router/resources.yaml").read_text()))
    apply_object(objects[0])
    admin_token()
    image = next(obj for obj in objects if obj["kind"] == "Deployment")["spec"]["template"]["spec"]["containers"][0]["image"]
    build_runtime(image.split(":")[-1])
    manage.kube("apply", "-f", "infra/router/resources.yaml")
    manage.kube("rollout", "status", "deployment/cloudops-router", "-n", "cloudops-management", "--timeout=120s", timeout=150)
    configure_management_scrape()


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    main()
