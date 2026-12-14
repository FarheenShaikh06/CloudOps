# Acknowledgements and project tools

CloudOps is a local CE408 engineering project. The Kubernetes cluster, Docker
engine, monitoring services, manager, dashboard, benchmark runner and optional
Floci emulator run on the project Windows laptop. No AWS, Azure or Google Cloud
account, credential, billable service or public deployment is part of this
repository.

## Toolchain used by the repository

The source and lockfiles are the version authorities. The current recorded
toolchain is:

- Docker Desktop Linux/WSL2, with the dedicated kind cluster created by kind
  `v0.33.0` and the repository-pinned Kubernetes node image (`v1.34.11`). The
  repository-local kind binary and checksum are recorded under `.tools/` and
  `evidence/kind-tool.json` after setup.
- Windows PowerShell 7, Python `3.12.10`, Node `22.15.0`/npm `10.9.2`, Git and
  kubectl `1.34.1` in the inspected environment. The dashboard declares its
  minimum supported Node version in `dashboard/package.json`.
- FastAPI/Uvicorn, Pydantic, httpx, Prometheus client libraries and the other
  Python runtime components pinned in `requirements-runtime.lock.txt` and
  `requirements-dev.lock.txt`.
- React `19.3.1`, React DOM `19.3.1`, Vite `8.4.2`, uPlot `1.6.32` and local
  Swagger UI assets pinned in `dashboard/package-lock.json`. A clean checkout
  uses `npm.cmd ci` before `npm.cmd run build` on the explicit `--create` path.
- Prometheus `3.17.0`, Metrics Server `0.9.1` and the local optional Floci
  `2.6.0` deployment described in the manifests and service-contract docs.
- Locust `2.48.0` and matplotlib `3.11.2`, plus their locked transitive
  dependencies, only for the host-side benchmark matrix. They are not runtime
  requirements.

The custom manager, router, scaling/healing engine, dashboard and lifecycle
wrappers are maintained in this repository. Kubernetes API behavior, kind
cluster behavior, Prometheus collection and the optional emulator remain
distinct upstream components; CloudOps records observed local contracts rather
than claiming to implement or certify those projects.

## Upstream acknowledgement boundary

This page names the tools actually used and points to the repository's pinned
versions. It intentionally does not invent a license inventory, compatibility
guarantee or AWS-compatibility claim. Consult each upstream project's own
documentation and distribution metadata for its terms. See
[`PROJECT_SPEC.md`](../PROJECT_SPEC.md),
[`docs/floci-assessment.md`](floci-assessment.md),
[`docs/benchmark-methodology.md`](benchmark-methodology.md) and the lockfiles
for scope and reproducibility details.
