# Technical demonstration checklist

This is an operator runbook, not an academic report or a recording script.
Phases 10–11 remain in progress until the actual matrix, browser, lifecycle and
final audit gates pass. Do not run interactive workload/fault controls while the
sequential benchmark matrix owns the platform.

1. From this checkout run `python -m scripts.platform check` using the repository
   `.venv` Python, then `python -m scripts.platform start` and `health`. Normal
   start resumes the existing owned nodes and preserves images/PVCs. It does not
   recreate the cluster. Inspect every failing health check before continuing.
2. Run `.\.venv\Scripts\python.exe -m scripts.open_dashboard` to open a local
   one-use authenticated session. Dashboard/API: `http://127.0.0.1:18083/`;
   locally served Swagger: `/docs`; OpenAPI: `/openapi.json`. Keep credentials
   and one-use ticket URLs out of screenshots and messages.
3. Overview/Infrastructure should show three original Ready nodes, two baseline
   application replicas placed on different workers, fresh metrics and actual
   topology. These nodes share one physical laptop/VM; this is not physical HA.
4. Load Balancing exposes Round Robin, Least Connections and adaptive routing.
   Check actual backend identities and observed traffic, not invented counters.
   The router URL is `http://127.0.0.1:18081/identity`.
5. Auto-Scaling provides fixed/HPA/custom modes with one owner at a time.
   Generate bounded workload through Testing and observe actual replica changes,
   newly discovered backend pods and recorded verified scaling decisions.
6. Arm only the bounded testing window, inject an allowed failure on a selected
   owned pod UID and inspect its actual incident timeline. Distinguish native
   kubelet restart/replacement, custom action and workload-fault expiry. A
   successful request fraction is not the same as readiness or availability.
7. Cloud Services should show the matching incident notification and processed
   SQS receipt, S3 archive and actual CloudWatch event. Floci is local and
   optional; core Kubernetes, monitoring and recovery remain authoritative.
8. Evaluation must show measured CSV/JSON-backed attempts, all retained failures,
   graph trial counts/variability and downloads. A pilot or a functional test is
   not a repeated comparison. Null/censored observations must remain unavailable.
9. Stop test traffic, disarm the fault window and return to fixed two, adaptive
   routing, healing enabled, rollback disabled. Confirm no active faults,
   competing HPA or excess replicas. Leave services running for demonstration,
   or use `.\scripts\Stop-CloudOps.ps1` for the owned persistent stop path.

The populated Evaluation inspection, complete integrated Locust/browser proof,
stop/start persistence and final clean-checkout gates require their own saved
evidence before this checklist can be called fully verified. Consult
`PROJECT_STATUS.md` and `FINAL_PROJECT_AUDIT.md` for actual status.
