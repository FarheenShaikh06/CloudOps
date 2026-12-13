"""Production asset/API and persisted browser-operation evidence; no invented data."""
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.runtime_support import admin_token, tunnel
from scripts import manage


def main():
    manage.require_owner()
    report = {"observed_at": datetime.now(timezone.utc).isoformat(), "checks": []}
    def check(name, condition, evidence=None):
        report["checks"].append({"name": name, "passed": bool(condition), "evidence": evidence})
        if not condition:
            raise AssertionError(name)
    try:
        with tunnel("service/cloudops-manager", port=18084, remote=8081) as url, httpx.Client(base_url=url, trust_env=False, timeout=30) as c:
            page = c.get("/")
            check("Production React HTML", page.status_code == 200 and '<div id="root">' in page.text)
            assets = re.findall(r'(?:src|href)="(/assets/[^"]+)"', page.text)
            check("Local JavaScript and CSS assets", len(assets) >= 2 and all(c.get(a).status_code == 200 for a in assets), assets)
            check("No external dashboard asset dependency", "https://" not in page.text and "http://" not in page.text)
            check("Security headers", page.headers.get("x-frame-options") == "DENY" and page.headers.get("x-content-type-options") == "nosniff")
            check("Unauthenticated metrics protected", c.get("/api/v1/metrics").status_code == 401)
            check("Unknown API is not SPA HTML", c.get("/api/v1/not-an-api").status_code == 404)
            check("OpenAPI retained", c.get("/openapi.json").status_code == 200)
            c.headers["Authorization"] = "Bearer " + admin_token()
            data = c.get("/api/v1/overview").json()["data"]
            check("Three healthy nodes retained", len(data["infrastructure"]["nodes"]) == 3 and all(n["ready"] for n in data["infrastructure"]["nodes"]))
            check("Baseline two across both workers", data["infrastructure"]["deployment"]["ready"] == 2 and len({p["node"] for p in data["infrastructure"]["pods"] if p["ready"]}) == 2)
            check("Fixed mode and fault controls restored", data["scaling"]["policy"]["mode"] == "fixed" and data["testing"]["state"] == "disabled")
            check("Adaptive and healing enabled", data["routing"]["strategy"] == "adaptive" and data["healing_enabled"])
            jobs = c.get("/api/v1/tests").json()["data"]["jobs"]
            report["actual_jobs"] = jobs
            check("UI workload profiles persisted", {j["config"]["profile"] for j in jobs if j["kind"] == "traffic"} >= {"normal", "increased", "spike", "cpu"})
            check("Actual acknowledged faults persisted", {j["mode"] for j in jobs if j["kind"] == "fault" and j["status"] == "applied"} >= {"crash", "unresponsive"})
            incidents = c.get("/api/v1/history/incidents?limit=100").json()["data"]["items"]
            report["recent_incidents"] = incidents[:5]
            recent_faults = [next(j for j in jobs if j["kind"] == "fault" and j["mode"] == mode and j["status"] == "applied") for mode in ("crash", "unresponsive")]
            check("Most recent browser fault operations have resolved matching incidents", all(any(
                i["status"] == "resolved" and i["data"].get("pod") == job["pod"] and
                (i["data"]["type"] == "unresponsive" if job["mode"] == "unresponsive" else
                 any(t.get("exitCode") == 23 and t.get("finishedAt", "") >= job["started_at"]
                     for t in i["data"].get("last_evidence", {}).get("last_termination", []))) and
                i["data"]["detected_at"] >= job["started_at"] for i in incidents) for job in recent_faults))
            result = c.get("/api/v1/benchmarks").json()["data"]
            check("Evaluation remains actual empty state", result["state"] == "not_run" and result["items"] == [])
            report["snapshot"] = data
        report["passed"] = True
    finally:
        (ROOT/"evidence/phase8-verification.json").write_text(json.dumps(report, indent=2, allow_nan=False)+"\n")
        print(json.dumps({"passed":report.get("passed",False),"checks":len(report["checks"])}))


if __name__ == "__main__":
    main()
