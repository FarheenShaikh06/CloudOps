"""Re-run earlier live gates under manager ownership without replacing evidence."""
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.runtime_support import tunnel
from scripts import verify_router, verify_scaling, verify_monitoring_security


def main(phase="6"):
    if str(phase) not in {"6", "7", "8", "9", "10", "11"}:
        raise ValueError("Unsupported regression phase")
    with tunnel("service/cloudops-manager", port=18082, remote=8081) as manager, \
         tunnel("service/prometheus", namespace="cloudops-monitoring", port=18091, remote=9090, ready_path="/-/ready") as prometheus:
        if str(phase) != "6":
            # Let the first persisted routing restoration finish before legacy
            # strategy tests deliberately change the router in short batches.
            time.sleep(12)
        verify_router.main(ROOT/f"evidence/phase{phase}-routing-regression.json", manager_url=manager, prometheus_url=prometheus)
    verify_scaling.main(ROOT/f"evidence/phase{phase}-scaling-regression.json")
    # CLI wrapper owns the phase-number argument and current baseline snapshot.
    from scripts import manage
    manage.run([sys.executable, "-c", f"from scripts.monitoring_regression import main; main('{phase}')"], timeout=300)
    verify_monitoring_security.main(ROOT/f"evidence/phase{phase}-security-regression.json")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "6")
