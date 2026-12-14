import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import hmac
import json
import os
import time
import uuid
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Request, Query
from fastapi.responses import JSONResponse
import httpx

from cloudops.monitoring import KubernetesAPI, InfrastructureMonitor, PrometheusClient
from cloudops.monitoring.kubernetes import quantity
from .control import ControlAPI, SCALE, HPA, LEASE, LEASES
from .policy import ScalingPolicy, analyze
from .store import Store, utcnow
from .recovery import Recovery
from pydantic import BaseModel, ConfigDict
from cloudops.backend.service import Backend, api as public_api, auth as auth_api
from cloudops.backend.security import ORIGINS
from fastapi.middleware.cors import CORSMiddleware
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import RedirectResponse


class Engine:
    def __init__(self):
        self.api = KubernetesAPI.in_cluster()
        self.control = ControlAPI(self.api)
        self.monitor = InfrastructureMonitor(self.api)
        self.prom = PrometheusClient("http://prometheus.cloudops-monitoring.svc:9090")
        self.store = Store(os.getenv("CLOUDOPS_DB_PATH", "/data/cloudops.db"))
        self.policy = ScalingPolicy(**self.store.get("policy", {}))
        self.store.set("policy", self.policy.model_dump())
        self.lock = asyncio.Lock()
        self.owner = os.getenv("POD_NAME", "cloudops-manager") + ":" + uuid.uuid4().hex[:12]
        self.leader, self.lease_until = False, 0
        self.low_since, self.last_metrics, self.last_error = None, None, None
        self.transition_recovery = self.store.get("transitioning", False)
        self.store.event("engine_started", {"identity": self.owner, "policy": self.policy.model_dump()})
        self.router = httpx.Client(base_url="http://cloudops-router.cloudops-management.svc:8080", trust_env=False, timeout=4,
                                  headers={"X-CloudOps-Token": os.environ["CLOUDOPS_ADMIN_TOKEN"]})

    def leadership(self):
        existing = self.control.request("GET", LEASE, optional=True)
        now = datetime.now(timezone.utc)
        if existing:
            spec = existing["spec"]
            renewed = datetime.fromisoformat(spec.get("renewTime", "1970-01-01T00:00:00Z").replace("Z", "+00:00"))
            if spec.get("holderIdentity") != self.owner and (now - renewed).total_seconds() < spec.get("leaseDurationSeconds", 15):
                return False
            self.control.request("PATCH", LEASE, {"metadata": {"resourceVersion": existing["metadata"]["resourceVersion"]},
                "spec": {"holderIdentity": self.owner, "leaseDurationSeconds": 15, "renewTime": now.isoformat()}})
        else:
            self.control.request("POST", LEASES, {"apiVersion": "coordination.k8s.io/v1", "kind": "Lease", "metadata": {
                "name": "cloudops-manager", "namespace": "cloudops-management", "labels": {"app.kubernetes.io/part-of": "cloudops"}},
                "spec": {"holderIdentity": self.owner, "leaseDurationSeconds": 15, "renewTime": now.isoformat()}})
        return True

    async def lease_loop(self):
        while True:
            try:
                self.leader = await asyncio.to_thread(self.leadership)
                if self.leader:
                    self.lease_until = time.monotonic() + 10
            except Exception:
                self.leader = False
            await asyncio.sleep(3)

    def owns(self):
        return self.leader and time.monotonic() < self.lease_until

    def collect(self):
        snapshot = self.monitor.snapshot()
        current = snapshot["deployment"]["desired"] if snapshot["deployment"] else self.policy.fixed_replicas
        errors = list(snapshot["errors"])
        pods = [p for p in snapshot["pods"] if p["name"].startswith("cloudops-sample-")]
        complete = snapshot["complete"] and len(pods) == current and all(p["ready"] for p in pods) and all(n["ready"] for n in snapshot["nodes"])
        if not complete:
            errors.append("resource_telemetry_or_replica_readiness")
        if any(p["usage"].get("cpu_percent_of_request") is None or p["usage"].get("memory_percent_of_limit") is None for p in pods):
            complete = False
            errors.append("missing_resource_denominator")
        cpu = sum(p["usage"].get("cpu_percent_of_request") or 0 for p in pods) / len(pods) if complete and pods else None
        mem = max((p["usage"].get("memory_percent_of_limit") or 0 for p in pods), default=0) / 100 if complete else None
        def scalar(expression, required=True):
            nonlocal complete
            result = self.prom.query(expression, max_age=20)
            if result.available and len(result.samples) == 1:
                return result.samples[0]["value"]
            if required:
                complete = False
                errors.append("prometheus_metric_unavailable")
            elif result.reason not in {"non_finite_no_observations", "no_fresh_samples"}:
                complete = False
                errors.append("optional_metric_transport_or_stale_error")
            return None
        source = self.prom.query('up{job="cloudops-router"}')
        if not source.available or not all(s["value"] == 1 for s in source.samples):
            complete = False
            errors.append("router_scrape_unhealthy")
        rps = scalar('sum(rate(cloudops_proxy_incoming_requests_total{job="cloudops-router"}[30s]))')
        latency = scalar('sum(rate(cloudops_proxy_client_duration_seconds_sum{job="cloudops-router"}[30s])) / sum(rate(cloudops_proxy_client_duration_seconds_count{job="cloudops-router"}[30s]))', required=False)
        failures = scalar('(sum(rate(cloudops_proxy_client_requests_total{job="cloudops-router",status=~"429|5.."}[30s])) or (sum(rate(cloudops_proxy_client_requests_total{job="cloudops-router"}[30s])) * 0))', required=False)
        completions = scalar('sum(rate(cloudops_proxy_client_requests_total{job="cloudops-router"}[30s]))', required=False)
        router_state = self.router.get("/admin/state")
        router_state.raise_for_status()
        router_state = router_state.json()
        active = sum(b["active"] for b in router_state["backends"])
        if router_state["discovery_age_seconds"] > 6 or len([b for b in router_state["backends"] if b["eligible"]]) != current:
            complete = False
            errors.append("router_discovery_or_readiness")
        if rps is not None and rps > .05 and latency is None:
            complete = False
            errors.append("latency_missing_during_traffic")
        failure_fraction = failures / completions if failures is not None and completions else 0 if rps == 0 else None
        if failure_fraction is None:
            complete = False
            errors.append("failure_metric_unavailable")
        capacity = current
        if snapshot["complete"]:
            nodes = snapshot["nodes"]
            memory_budget = min(n["capacity_memory_bytes"] for n in nodes) * .8
            cpu_budget = min(n["capacity_cpu_cores"] for n in nodes) * .8
            memory_used = sum(n["usage"]["memory_bytes"] for n in nodes)
            cpu_used = sum(n["usage"]["cpu_cores"] for n in nodes)
            allowed = max(0, min(int((memory_budget-memory_used)/(128*1024**2)), int((cpu_budget-cpu_used)/.5)))
            # Also honor scheduler allocatable capacity and existing pod requests,
            # including init-container maxima and overhead, on Ready workers.
            raw_nodes = self.api.get("/api/v1/nodes")["items"]
            raw_pods = self.api.get("/api/v1/pods")["items"]
            schedulable = 0
            for node in raw_nodes:
                if node["metadata"].get("labels", {}).get("cloudops.io/role") != "workload" or node["spec"].get("unschedulable"):
                    continue
                if not any(c["type"] == "Ready" and c["status"] == "True" for c in node["status"]["conditions"]):
                    continue
                occupied = {"cpu": 0, "memory": 0}
                for pod in raw_pods:
                    if pod["spec"].get("nodeName") != node["metadata"]["name"] or pod["status"].get("phase") in {"Succeeded", "Failed"}:
                        continue
                    for key in occupied:
                        requests = [c.get("resources", {}).get("requests", {}).get(key, "0") for c in pod["spec"].get("containers", [])]
                        init = [c.get("resources", {}).get("requests", {}).get(key, "0") for c in pod["spec"].get("initContainers", [])]
                        occupied[key] += max(sum(quantity(v, cpu=key == "cpu") for v in requests), max((quantity(v, cpu=key == "cpu") for v in init), default=0))
                        occupied[key] += quantity(pod["spec"].get("overhead", {}).get(key, "0"), cpu=key == "cpu")
                alloc = node["status"]["allocatable"]
                schedulable += max(0, min(int((quantity(alloc["cpu"], cpu=True)-occupied["cpu"])/.05),
                                           int((quantity(alloc["memory"])-occupied["memory"])/(64*1024**2))))
            allowed = min(allowed, schedulable)
            capacity = min(4, current + allowed)
            if any(n["conditions"].get("MemoryPressure") == "True" or n["conditions"].get("DiskPressure") == "True" for n in nodes):
                capacity = current
        return {"observed_at": utcnow(), "complete": bool(complete), "errors": errors, "current": current,
            "cpu_percent": cpu, "memory_fraction": mem, "rps": rps, "latency_seconds": latency,
            "failure_fraction": failure_fraction, "active": active, "capacity_replicas": capacity,
            "ready_replicas": snapshot["deployment"]["ready"] if snapshot["deployment"] else None}

    async def wait_ready(self, desired):
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            dep = await asyncio.to_thread(self.api.get, "/apis/apps/v1/namespaces/cloudops/deployments/cloudops-sample")
            status = dep.get("status", {})
            if status.get("readyReplicas") == desired and status.get("availableReplicas") == desired and status.get("replicas") == desired:
                return True
            await asyncio.sleep(2)
        return False

    async def scale(self, desired, mode, reason, inputs, actor="cloudops-scaler"):
        if not self.owns():
            raise RuntimeError("No active controller lease")
        hpas = await asyncio.to_thread(self.control.hpas)
        if any(h["spec"]["scaleTargetRef"].get("name") == "cloudops-sample" for h in hpas):
            raise RuntimeError("HPA owns the deployment; custom/fixed write refused")
        current = (await asyncio.to_thread(self.control.request, "GET", SCALE))["spec"]["replicas"]
        if desired > current:
            capacity = inputs if inputs.get("complete") else await asyncio.to_thread(self.collect)
            if not capacity.get("complete") or capacity.get("capacity_replicas", current) < desired:
                raise RuntimeError("Scale-up refused: resource capacity/telemetry is insufficient")
        decision = self.store.decision(actor, mode, current, desired, reason, inputs)
        quiesced = False
        try:
            if desired < current:
                reply = await asyncio.to_thread(self.router.post, "/admin/quiesce", json={"seconds": 10})
                reply.raise_for_status()
                quiesced = True
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    data = (await asyncio.to_thread(self.router.get, "/admin/state")).json()
                    if all(b["active"] == 0 for b in data["backends"]):
                        break
                    await asyncio.sleep(.2)
                else:
                    raise RuntimeError("Safe downscale drain timed out")
            scale = await asyncio.to_thread(self.control.request, "GET", SCALE)
            if scale["spec"]["replicas"] != current or not self.owns():
                raise RuntimeError("Ownership/replicas changed before write")
            await asyncio.to_thread(self.control.request, "PATCH", SCALE, {"metadata": {"resourceVersion": scale["metadata"]["resourceVersion"]}, "spec": {"replicas": desired}})
            self.store.set("last_scale_at", time.time())
            self.low_since = None
            # Do not queue arrivals during the whole pod-termination grace period.
            if quiesced:
                await asyncio.sleep(2.5)
                await asyncio.to_thread(self.router.post, "/admin/quiesce", json={"seconds": 0})
                quiesced = False
            verified = await self.wait_ready(desired)
            self.store.finish(decision, "verified_ready" if verified else "readiness_timeout")
            if not verified:
                raise RuntimeError("Requested replicas did not become ready")
        except Exception as error:
            self.store.finish(decision, "failed: " + str(error))
            raise
        finally:
            if quiesced:
                await asyncio.to_thread(self.router.post, "/admin/quiesce", json={"seconds": 0})

    async def change_policy(self, policy, *, resume=False):
        async with self.lock:
            if not self.owns():
                raise RuntimeError("Controller lease unavailable")
            prior=self.store.get('policy_transition',{})
            record={"id":prior.get('id') if resume else uuid.uuid4().hex,"old_policy":prior.get('old_policy',self.policy.model_dump()) if resume else self.policy.model_dump(),
                    "target":policy.model_dump(),"stage":"preparing","attempts":prior.get('attempts',0)+1 if resume else 1,"at":utcnow()}
            self.store.event("mode_transition_started", {"from": self.policy.mode, "to": policy.mode})
            self.store.set_many({"transitioning":True,"policy_transition":record})
            try:
                hpas = await asyncio.to_thread(self.control.hpas)
                for hpa in hpas:
                    if hpa["spec"]["scaleTargetRef"].get("name") == "cloudops-sample":
                        if not self.control.owned_hpa(hpa):
                            raise RuntimeError("Refusing to replace an unowned HPA")
                        await asyncio.to_thread(self.control.request, "DELETE", HPA)
                        # Allow in-flight native HPA writes to settle while the
                        # custom loop is serialized and explicitly paused.
                        await asyncio.sleep(15)
                if await asyncio.to_thread(self.control.hpas):
                    raise RuntimeError("HPA deletion not yet observed")
                record['stage']='previous_owner_disabled';self.store.set('policy_transition',record)
                if policy.mode == "hpa":
                    await asyncio.to_thread(self.control.create_hpa, policy)
                    activated=await asyncio.to_thread(self.control.hpas)
                    if len(activated)!=1 or not self.control.owned_hpa(activated[0]) or activated[0]['spec']['scaleTargetRef'].get('name')!='cloudops-sample':
                        raise RuntimeError('Requested HPA ownership was not observed')
                elif policy.mode == "fixed":
                    current = (await asyncio.to_thread(self.control.request, "GET", SCALE))["spec"]["replicas"]
                    if current != policy.fixed_replicas:
                        await self.scale(policy.fixed_replicas, "fixed", "Operator-selected fixed replica count", {}, "operator-fixed")
                if not self.owns():raise RuntimeError('Lease expired before policy activation')
                record.update(stage='activated',verified_at=utcnow())
                with self.store.lock:
                    self.store.set_many({'policy':policy.model_dump(),'previous_rps':None,'transitioning':False,'policy_transition':record})
                    self.policy=policy
                self.low_since=None;self.transition_recovery=False
                self.store.event("mode_transition_verified", {"policy": policy.model_dump(), "hpa_exists": policy.mode == "hpa"})
            except Exception as error:
                record.update(stage='failed_pending_repair',error=type(error).__name__,failed_at=utcnow())
                self.store.set_many({'transitioning':True,'policy_transition':record})
                self.transition_recovery=True
                self.store.event("mode_transition_failed", {"to": policy.mode, "error": str(error)})
                raise

    async def cycle(self):
        async with self.lock:
            if not self.owns() or self.store.get("transitioning", False):
                return
            metrics = await asyncio.to_thread(self.collect)
            self.last_metrics = metrics
            current = metrics["current"]
            prior = self.store.get("last_observed_replicas")
            if prior is not None and prior != current and self.policy.mode == "hpa":
                self.store.decision("kubernetes-hpa", "hpa", prior, current, "Observed native CPU HPA change; CloudOps did not write /scale", metrics, "observed_native")
            self.store.set("last_observed_replicas", current)
            if self.policy.mode != "custom":
                if self.policy.mode == "fixed" and current != self.policy.fixed_replicas:
                    await self.scale(self.policy.fixed_replicas, "fixed", "Reconcile fixed replica policy", metrics, "cloudops-fixed-reconciler")
                    return
                self.store.decision("cloudops-observer", self.policy.mode, current, current, "Observe only; custom scaling disabled", metrics, "observed")
                return
            hpas = await asyncio.to_thread(self.control.hpas)
            if hpas:
                self.store.decision("cloudops-scaler", "custom", current, current, "HPA detected; custom action suppressed", metrics, "suppressed")
                return
            previous = self.store.get("previous_rps")
            recent = previous["value"] if isinstance(previous, dict) and time.time()-previous["at"] < 20 else None
            decision = analyze(self.policy, metrics, now=time.time(), last_scale=self.store.get("last_scale_at", 0),
                               low_since=self.low_since, previous_rps=recent)
            self.low_since = decision["low_since"]
            if metrics.get("rps") is not None:
                self.store.set("previous_rps", {"value": metrics["rps"], "at": time.time()})
            if decision["desired"] != current:
                await self.scale(decision["desired"], "custom", decision["reason"], metrics)
            else:
                self.store.decision("cloudops-scaler", "custom", current, current, decision["reason"], metrics, "maintain_or_suppressed")

    async def loop(self):
        while True:
            try:
                if self.transition_recovery and self.owns():
                    transition=self.store.get('policy_transition',{})
                    if transition.get('attempts',0)>=3:
                        self.last_error='Policy activation remains paused after three attempts; submit a validated policy to repair'
                        await asyncio.sleep(5)
                        continue
                    await self.change_policy(ScalingPolicy(**transition.get('target',self.policy.model_dump())),resume=True)
                else:
                    await self.cycle()
                self.last_error = None
            except asyncio.CancelledError:
                raise
            except Exception as error:
                self.last_error = str(error)
                self.store.event("cycle_error", {"error": self.last_error})
            await asyncio.sleep(5)


def authorize(token):
    expected = os.getenv("CLOUDOPS_ADMIN_TOKEN", "")
    if len(expected) < 24 or not hmac.compare_digest(expected.encode(), token.encode()):
        raise HTTPException(403, "Controller administration denied")


@asynccontextmanager
async def lifespan(app):
    engine = Engine()
    app.state.engine = engine
    engine.recovery = Recovery(engine)
    backend = Backend(engine)
    app.state.backend = backend
    tasks = [asyncio.create_task(engine.lease_loop()), asyncio.create_task(engine.loop()), asyncio.create_task(engine.recovery.loop()),
             asyncio.create_task(backend.loop()), asyncio.create_task(backend.testing.loop()), asyncio.create_task(backend.integrations.loop())]
    try:
        yield
    finally:
        await backend.workloads.stop()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        engine.api.close()
        engine.prom.close()
        engine.router.close()
        engine.recovery.http.close()
        backend.integrations.close()


app = FastAPI(title="CloudOps Management API", version="0.10.0", lifespan=lifespan,docs_url=None,redoc_url=None,swagger_ui_oauth2_redirect_url=None,
              description="Local Kubernetes infrastructure, real telemetry and coordinated management. No public cloud resources.")
app.add_middleware(CORSMiddleware, allow_origins=sorted(ORIGINS), allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"], allow_headers=["Authorization", "Content-Type", "X-CloudOps-CSRF"])
app.include_router(auth_api)
app.include_router(public_api)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    path=request.url.path
    limit=512*1024 if path=='/api/v1/benchmarks' else 8*1024**2 if path.startswith('/api/v1/benchmarks/') and '/artifacts/' in path else 16384
    try:length=int(request.headers.get('content-length','0'))
    except ValueError:return JSONResponse({'detail':'Invalid content length'},status_code=400)
    if path.startswith('/api/') and length>limit:
        return JSONResponse({'detail':'Request body exceeds endpoint bound'},status_code=413)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(RequestValidationError)
async def validation_error(request, error):
    return JSONResponse({"detail": [{"loc": e["loc"], "msg": e["msg"], "type": e["type"]} for e in error.errors()]}, status_code=422)


@app.get("/health/ready")
async def health(request: Request):
    engine = request.app.state.engine
    return JSONResponse({"leader": engine.owns()}, status_code=200 if engine.owns() else 503)


@app.get('/health/live',include_in_schema=False)
async def live():
    return {'alive':True}


@app.get("/docs",include_in_schema=False)
async def local_documentation():
    return get_swagger_ui_html(openapi_url="/openapi.json",title="CloudOps API documentation",
        swagger_js_url="/docs-assets/swagger-ui-bundle.js",swagger_css_url="/docs-assets/swagger-ui.css",
        swagger_favicon_url="/cloudops.svg",swagger_ui_parameters={"validatorUrl":None,"persistAuthorization":False})


@app.get("/redoc",include_in_schema=False)
async def legacy_documentation():
    return RedirectResponse("/docs")


@app.get("/admin/state")
async def state(request: Request, x_cloudops_token: str = Header(default=""), limit: int = Query(100, ge=1, le=500)):
    authorize(x_cloudops_token)
    engine = request.app.state.engine
    return {"leader": engine.owns(), "identity": engine.owner, "policy": engine.policy.model_dump(), "last_metrics": engine.last_metrics,
            "last_error": engine.last_error, "recovery_error": engine.recovery.error, "healing_enabled": engine.store.get("healing_enabled", True),
            "incidents": engine.store.history("incidents", limit), "actions": engine.store.history("actions", limit),
            "decisions": engine.store.history("decisions", limit), "events": engine.store.history("events", min(limit, 100))}


class HealingPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool


@app.put("/admin/healing")
async def healing(body: HealingPolicy, request: Request, x_cloudops_token: str = Header(default="")):
    authorize(x_cloudops_token)
    engine = request.app.state.engine
    async with engine.lock:
        if not engine.owns():
            raise HTTPException(409, "Controller lease unavailable")
        engine.store.set("healing_enabled", body.enabled)
        engine.store.event("healing_policy_changed", {"enabled": body.enabled})
    return {"enabled": body.enabled}


@app.put("/admin/scaling")
async def policy(body: ScalingPolicy, request: Request, x_cloudops_token: str = Header(default="")):
    authorize(x_cloudops_token)
    try:
        await request.app.state.engine.change_policy(body)
    except Exception as error:
        raise HTTPException(409, str(error)) from error
    return body.model_dump()


# Registered last so API, health and OpenAPI routes keep their own semantics.
# The UI uses hash navigation; unknown API paths still return a genuine 404.
dashboard_path = Path(__file__).resolve().parents[2] / "dashboard"
if (dashboard_path / "dist/index.html").is_file():
    dashboard_path = dashboard_path / "dist"
if (dashboard_path / "index.html").is_file():
    app.mount("/", StaticFiles(directory=dashboard_path, html=True), name="dashboard")
