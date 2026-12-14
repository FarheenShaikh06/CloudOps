"""Read-only baseline plus Phase 3 tests, saving a separate later-phase record."""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import manage
from scripts.verify_monitoring import main as verify


def main(phase):
    baseline = {"nodes": json.loads(manage.kube("get", "nodes", "-o", "json", quiet=True))["items"],
        "pods": json.loads(manage.kube("get", "pods", "-n", "cloudops", "-l", "app=cloudops-sample", "-o", "json", quiet=True))["items"],
        "deployment": json.loads(manage.kube("get", "deployment", "cloudops-sample", "-n", "cloudops", "-o", "json", quiet=True))}
    (ROOT / "work/phase3-baseline.json").write_text(json.dumps(baseline))
    verify(ROOT / f"evidence/phase{phase}-monitoring-regression.json")


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in {"4", "5", "6", "7", "8", "9", "10", "11"}:
        raise SystemExit("Usage: monitoring_regression.py 4|5|6|7|8|9|10|11")
    main(sys.argv[1])
