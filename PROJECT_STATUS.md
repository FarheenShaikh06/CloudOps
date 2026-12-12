# CloudOps project status

Updated 2026-12-13 PKT. No runtime claim is implied by the existence of code.

## Current phase

Phase 1: verified environment inventory and planning complete; local milestone commit `8fcf9eb`.
Phase 2: sample workload, manifests and repository-scoped lifecycle scripts implemented. Local dependencies installed and **6 tests passed** (including a real subprocess HTTP/crash test). kind v0.33.0 installed with official checksum verification. Cluster deployment is **not verified**: Docker Hub image downloads failed with TLS timeout and truncated-layer EOF. Retries in progress.

## Observed environment

- Windows 11 Pro build 26300; i5-1235U, 10 cores / 12 logical CPUs; ~7.68 GiB usable RAM, initial ~0.69 GiB free; C: ~28.9 GiB free.
- Docker Desktop initially stopped; started for CloudOps; Linux API reported engine 29.1.3, 12 CPUs, ~3.66 GiB VM RAM. WSL2 installed; HypervisorPresent=true. Need verify sustained engine responsiveness and available resources before kind creation.
- Python 3.12.10, Node 22.15.0, npm 10.9.2, Git 2.55.0, gh 2.80.0, kubectl 1.34.1; kind not initially installed.
- No existing Kubernetes contexts reported. Initial Docker startup inventory briefly reported one container; subsequent `docker ps` returned no running containers. No pre-existing container was stopped, removed or changed.

## Blockers and limitations

1. GitHub CLI authentication is invalid for the configured account. Private GitHub creation/push cannot be verified. Required user action: `gh auth login --hostname github.com`, then rerun repository publication. Do not paste tokens into chat. Local development continues. GitHub plugin catalog checked; its listed capabilities do not include repository creation, so no plugin installation is needed for this step.
2. Low free RAM and small Docker VM may prevent a stable three-node cluster; test before claiming feasibility. No reduction of required topology authorized.
3. GitHub unauthenticated release API is rate limited from this connection; use official release pages/assets rather than inventing release metadata.
4. Docker Hub network reliability: first kind create failed before node creation with registry TLS handshake timeout; direct node pull then failed with `expected 254163349 bytes but got 12230147: unexpected EOF`. First application image build also failed resolving the Python base image due TLS handshake timeout. No Kubernetes node or application pod success claimed.

## Verification record

Actual commands executed: CIM hardware/OS inventory, filesystem free space, command discovery/version checks, `docker version/info`, `docker context ls`, `kubectl config get-contexts`, WSL status/list, `gh auth status`, Git identity checks. Results summarized above. Official kind and Floci documentation reviewed; Floci operations remain **not runtime verified**.

Phase 2 local checks: `python -m compileall`, PowerShell parser check, `git diff --check`, venv `pip check` passed. `python -m pytest -q --junitxml=evidence/unit-tests.xml`: **6 passed in 3.72s**, one Starlette warning about future httpx test-client deprecation. Tests cover real recorded counters/work delays/CPU, bounds, disabled/authorized faults and expiry, concurrent work rejection, isolated HTTP crash exit code 23, and manifest security/topology invariants. These are application/config tests, not proof of a running cluster. Initial pip download timed out; retry with a 90-second read timeout succeeded.

## Pending requirements

All phase 2 runtime acceptance checks, followed by phases 3–11 in docs/roadmap.md. No monitoring deployment, custom router/scaler/healer, management API/SQLite, React UI, advanced rollback, Locust benchmarks or Floci integration is complete. No results or performance improvements claimed. Academic deliverables remain out of scope.
