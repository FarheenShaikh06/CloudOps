"""Print real collector data; unavailable metrics retain explicit reasons."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import manage
from cloudops.monitoring import KubernetesAPI, InfrastructureMonitor, PrometheusClient


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--in-cluster", action="store_true")
    parser.add_argument("--prometheus-url")
    args = parser.parse_args()
    api = KubernetesAPI.in_cluster() if args.in_cluster else KubernetesAPI.from_kubeconfig(manage.KUBECONFIG)
    url = args.prometheus_url or ("http://prometheus.cloudops-monitoring.svc:9090" if args.in_cluster else "http://127.0.0.1:18090")
    prometheus = PrometheusClient(url)
    try:
        infrastructure = InfrastructureMonitor(api).snapshot()
        application = prometheus.application(expected_pods=[pod["name"] for pod in infrastructure["pods"]])
        counter = application["requests_total"]
        total = sum(s["value"] for s in counter["samples"]) if counter["available"] else None
        distribution = [{"pod": s["labels"]["pod"], "observed_requests": s["value"],
                         "share": s["value"] / total if total else None} for s in counter["samples"]]
        print(json.dumps({"observedAt": datetime.now(timezone.utc).isoformat(), "infrastructure": infrastructure,
            "application": application, "per_pod_request_distribution": distribution,
            "prometheus_resources": prometheus.resources()}, indent=2, allow_nan=False))
    finally:
        api.close()
        prometheus.close()


if __name__ == "__main__":
    main()
