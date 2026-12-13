"""Re-run earlier live gates under manager ownership without replacing evidence."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.runtime_support import tunnel
from scripts import verify_router, verify_scaling, verify_monitoring_security


def main():
    with tunnel("service/cloudops-manager", port=18082, remote=8081) as manager, \
         tunnel("service/prometheus", namespace="cloudops-monitoring", port=18091, remote=9090, ready_path="/-/ready") as prometheus:
        verify_router.main(ROOT/"evidence/phase6-routing-regression.json", manager_url=manager, prometheus_url=prometheus)
    verify_scaling.main(ROOT/"evidence/phase6-scaling-regression.json")
    # CLI wrapper owns the phase-number argument and current baseline snapshot.
    from scripts import manage
    manage.run([sys.executable, "scripts/monitoring_regression.py", "6"], timeout=300)
    verify_monitoring_security.main(ROOT/"evidence/phase6-security-regression.json")


if __name__ == "__main__":
    main()
