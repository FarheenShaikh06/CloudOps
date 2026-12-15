"""Central API adapters around the existing collectors, controllers and database."""
import asyncio
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import secrets
import time
import json
import hashlib
import tempfile
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict

from cloudops.manager.policy import ScalingPolicy
from cloudops.manager.store import utcnow
from .security import Security, Login, Ticket, authenticated
from .testing import Testing, WindowConfig, FaultConfig
from .workloads import Workloads, TrafficConfig
from cloudops.integrations import Integrations
from cloudops.manager.advanced import AdvancedPolicy
from cloudops.benchmark_results import BenchmarkResults,BenchmarkResultError,MAX_REPORT_BYTES,MAX_ARTIFACT_BYTES
from pydantic import Field


class Envelope(BaseModel):
    available: bool = True
    observed_at: str
    data: Any
    reason: str | None = None


class Strategy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    strategy: Literal["round_robin", "least_connections", "adaptive"]


class Healing(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool


def envelope(data, *, available=True, reason=None, at=None):
    return {"available": available, "observed_at": at or utcnow(), "data": data, "reason": reason}


ROUTER_HEALTH = '(up{job="cloudops-router"} == 1) and ((time()-timestamp(up{job="cloudops-router"})) < 20)'
EXPRESSIONS = {
    "rps": 'sum(rate(cloudops_proxy_incoming_requests_total{job="cloudops-router"}[30s]))',
    "successes": 'sum(cloudops_proxy_client_requests_total{job="cloudops-router",status=~"2..|3.."}) or (sum(cloudops_proxy_client_requests_total{job="cloudops-router"})*0)',
    "failures": 'sum(cloudops_proxy_client_requests_total{job="cloudops-router",status=~"4..|5.."}) or (sum(cloudops_proxy_client_requests_total{job="cloudops-router"})*0)',
    "latency": 'sum(rate(cloudops_proxy_client_duration_seconds_sum{job="cloudops-router"}[30s])) / sum(rate(cloudops_proxy_client_duration_seconds_count{job="cloudops-router"}[30s]))',
    "p95": 'histogram_quantile(0.95,sum by(le)(rate(cloudops_proxy_client_duration_seconds_bucket{job="cloudops-router"}[30s])))',
    "active": 'sum(cloudops_proxy_client_active_requests{job="cloudops-router"})',
    "cpu": 'sum(rate(pod_cpu_usage_seconds_total{job="kubelet-resource",namespace="cloudops"}[1m]))',
    "memory": 'sum(pod_memory_working_set_bytes{job="kubelet-resource",namespace="cloudops"})',
}


class Backend:
    def __init__(self, engine):
        self.e, self.security = engine, Security()
        self.testing, self.workloads = Testing(engine), Workloads(engine.store)
        self.cached, self.cached_at, self.cache_lock = None, 0, asyncio.Lock()
        self.router_instance = None
        self.integrations = Integrations(engine)
        self.benchmarks = BenchmarkResults(engine.store,engine.store.path.parent/'benchmarks')
        self.integrations.benchmark_source=self.benchmarks

    def gather(self):
        infrastructure = self.e.monitor.snapshot()
        errors = list(infrastructure["errors"])
        try:
            reply = self.e.router.get("/admin/state")
            reply.raise_for_status()
            routing = reply.json()
        except Exception:
            routing = None
            errors.append("router_unavailable")
        healthy = self.e.prom.query('up{job="cloudops-router"}')
        if not healthy.available or any(s["value"] != 1 for s in healthy.samples):
            errors.append("prometheus_router_target_unavailable")
        metrics = {}
        for key, expression in EXPRESSIONS.items():
            if key in {"cpu", "memory"}:
                # Resource timestamp gating is already implemented by the shared collector.
                continue
            result = self.e.prom.query(f'({expression}) and on() (min({ROUTER_HEALTH}) == 1)') if healthy.available and all(s["value"] == 1 for s in healthy.samples) else None
            metrics[key] = {"available": bool(result and result.available), "value": result.samples[0]["value"] if result and result.available and len(result.samples) == 1 else None,
                            "reason": result.reason if result else "router_metrics_unavailable"}
        application = self.e.prom.application([p["name"] for p in infrastructure["pods"]]) if healthy.available else {}
        return {"observed_at": utcnow(), "infrastructure": infrastructure, "metrics": metrics, "application_metrics": application,
            "routing": routing, "errors": errors, "sources": {"kubernetes": "verified TLS API/metrics.k8s.io", "traffic": "Prometheus actual proxy/application observations"}}

    async def snapshot(self):
        async with self.cache_lock:
            if self.cached is None or time.monotonic()-self.cached_at > 5:
                self.cached = await asyncio.to_thread(self.gather)
                self.cached_at = time.monotonic()
            data = self.cached.copy()
        incident_page = self.e.store.records("incidents", limit=12)
        active = self.e.store.active_incidents()
        data.update(scaling=self.scaling(data["infrastructure"]), testing=self.testing.state(),
            active_incidents=len(active), incidents=incident_page["items"], recent_events=self.e.store.history("events", 12),
            healing_enabled=self.e.store.get("healing_enabled", True), workloads=self.e.store.jobs(5),
            management_errors={"scaling": self.e.last_error, "recovery": self.e.recovery.error},
            stored_routing_strategy=self.e.store.get("routing_strategy"))
        return envelope(data, available=data["infrastructure"]["complete"] and data["routing"] is not None and not data["errors"],
                        reason=",".join(data["errors"]) or None, at=data["observed_at"])

    def scaling(self, infrastructure):
        last = self.e.store.get("last_scale_at", 0)
        return {"policy": self.e.policy.model_dump(), "leader": self.e.owns(), "deployment": infrastructure.get("deployment"),
            "last_metrics": self.e.last_metrics, "scale_up_cooldown_remaining": max(0, self.e.policy.scale_up_cooldown-(time.time()-last)),
            "scale_down_cooldown_remaining": max(0, self.e.policy.scale_down_cooldown-(time.time()-last)),
            "stabilization_elapsed": time.time()-self.e.low_since if self.e.low_since else None,
            "transitioning": self.e.store.get("transitioning", False)}

    async def strategy(self, strategy):
        async with self.e.lock:
            if not self.e.owns():
                raise RuntimeError("Controller lease unavailable")
            reply = await asyncio.to_thread(self.e.router.put, "/admin/strategy", json={"strategy": strategy})
            reply.raise_for_status()
            self.e.store.set("routing_strategy", strategy)
            self.e.store.event("routing_strategy_changed", {"strategy": strategy, "actor": "administrator"})
            self.cached_at = 0
            return reply.json()

    async def loop(self):
        while True:
            try:
                if self.e.owns():
                    snapshot = await self.snapshot()
                    data = snapshot["data"]
                    dep = data["infrastructure"].get("deployment")
                    self.e.store.sample({"replicas": dep["ready"] if dep else None, "desired": dep["desired"] if dep else None,
                        "source_observed_at": data["observed_at"], "available": snapshot["available"]})
                    pods = await asyncio.to_thread(self.e.api.get, "/api/v1/namespaces/cloudops-management/pods")
                    instances = sorted(c.get("containerID", "") for p in pods["items"] if p["metadata"].get("labels", {}).get("app") == "cloudops-router"
                                       for c in p.get("status", {}).get("containerStatuses", []))
                    instance = tuple(instances)
                    if instance and instance != self.router_instance:
                        saved = self.e.store.get("routing_strategy")
                        if saved:
                            await self.strategy(saved)
                        elif data["routing"]:
                            self.e.store.set("routing_strategy", data["routing"]["strategy"])
                        self.router_instance = instance
            except asyncio.CancelledError:
                raise
            except Exception as error:
                self.e.store.event("backend_observation_error", {"error": type(error).__name__})
            await asyncio.sleep(10)


auth = APIRouter(prefix="/api/v1/auth", tags=["Authentication"])
api = APIRouter(prefix="/api/v1", dependencies=[Depends(authenticated)])


def create_session(request, response, *, token=None, ticket=None):
    sid, session = request.app.state.backend.security.login(request, token, ticket)
    response.set_cookie("cloudops_session", sid, httponly=True, samesite="strict", secure=False, max_age=8*3600, path="/api")
    response.headers["Cache-Control"] = "no-store"
    return {"csrf": session["csrf"], "expires_at": session["expires_at"]}


@auth.post("/login")
async def login(body: Login, request: Request, response: Response):
    return create_session(request, response, token=body.token.get_secret_value())


@auth.post("/redeem")
async def redeem(body: Ticket, request: Request, response: Response):
    return create_session(request, response, ticket=body.ticket.get_secret_value())


@auth.post("/tickets", dependencies=[Depends(authenticated)])
async def ticket(request: Request):
    security = request.app.state.backend.security
    security.prune()
    if len(security.tickets) >= 16:
        raise HTTPException(429, "Too many pending sign-in tickets")
    value = secrets.token_urlsafe(32)
    security.tickets[value] = time.time()+60
    return {"ticket": value, "expires_in_seconds": 60}


@auth.get("/session")
async def session(value=Depends(authenticated)):
    return value


@auth.post("/logout", dependencies=[Depends(authenticated)])
async def logout(request: Request, response: Response):
    request.app.state.backend.security.sessions.pop(request.cookies.get("cloudops_session", ""), None)
    response.delete_cookie("cloudops_session", path="/api")
    return {"signed_out": True}


@api.get("/overview", response_model=Envelope, tags=["Infrastructure"])
async def overview(request: Request):
    return await request.app.state.backend.snapshot()


@api.get("/infrastructure", response_model=Envelope, tags=["Infrastructure"])
async def infrastructure(request: Request):
    snapshot = await request.app.state.backend.snapshot()
    return envelope(snapshot["data"]["infrastructure"], available=snapshot["data"]["infrastructure"]["complete"], reason=snapshot["reason"])


@api.get("/infrastructure/{kind}/{name}", response_model=Envelope, tags=["Infrastructure"])
async def component(request: Request, kind: Literal["nodes", "pods", "deployment"], name: str):
    snapshot = (await request.app.state.backend.snapshot())["data"]["infrastructure"]
    rows = snapshot[kind] if kind != "deployment" else [snapshot["deployment"]] if snapshot["deployment"] else []
    value = next((r for r in rows if r["name"] == name), None)
    if value is None:
        raise HTTPException(404, "Component is not part of the observed CloudOps infrastructure")
    return envelope(value)


@api.get("/metrics", response_model=Envelope, tags=["Monitoring"])
async def metrics(request: Request):
    snapshot = await request.app.state.backend.snapshot()
    available = "prometheus_router_target_unavailable" not in snapshot["data"]["errors"]
    return envelope({"summary": snapshot["data"]["metrics"], "per_pod": snapshot["data"]["application_metrics"]},
                    available=available, reason=None if available else "prometheus_router_target_unavailable")


@api.get("/metrics/history", response_model=Envelope, tags=["Monitoring"])
async def history(request: Request, metric: Literal["rps", "latency", "p95", "cpu", "memory", "active", "replicas"] = "rps",
                  minutes: int = Query(15, ge=1, le=120)):
    e = request.app.state.engine
    if metric == "replicas":
        since = (datetime.now(timezone.utc)-timedelta(minutes=minutes)).isoformat()
        samples = e.store.samples(since)
        valid=any(isinstance(s.get('replicas'),(int,float)) and __import__('math').isfinite(s['replicas']) for s in samples)
        data = {"source": "persisted actual Kubernetes observations", "series": [{"labels": {"metric": "ready_replicas"}, "values": [
            [datetime.fromisoformat(s["at"]).timestamp(), s["replicas"]] for s in samples]}], "reason": None if valid else "no_recorded_observations"}
        return envelope(data, available=valid, reason=data["reason"])
    expression = EXPRESSIONS[metric]
    if metric not in {"cpu", "memory"}:
        expression = f'({expression}) and on() (min({ROUTER_HEALTH}) == 1)'
    else:
        expression += ' and on() (min(up{job="kubelet-resource"}) == 1)'
    value = await asyncio.to_thread(e.prom.range_query, expression, minutes=minutes, step=max(5, minutes*60//480))
    return envelope(value, available=value["available"], reason=value.get("reason"))


@api.get("/scaling", response_model=Envelope, tags=["Scaling"])
async def scaling(request: Request):
    data = (await request.app.state.backend.snapshot())["data"]
    return envelope(data["scaling"])


@api.put("/scaling", response_model=Envelope, tags=["Scaling"])
async def set_scaling(body: ScalingPolicy, request: Request):
    try:
        await request.app.state.engine.change_policy(body)
        request.app.state.backend.cached_at = 0
        return envelope({"policy": body.model_dump(), "transition": "verified"})
    except Exception as error:
        raise HTTPException(409, str(error)) from None


@api.get("/routing", response_model=Envelope, tags=["Routing"])
async def routing(request: Request):
    value = (await request.app.state.backend.snapshot())["data"]["routing"]
    return envelope(value, available=value is not None, reason=None if value else "router_unavailable")


@api.put("/routing", response_model=Envelope, tags=["Routing"])
async def set_routing(body: Strategy, request: Request):
    try:
        return envelope(await request.app.state.backend.strategy(body.strategy))
    except Exception:
        raise HTTPException(503, "Routing service or controller lease unavailable") from None


@api.get("/history/{table}", response_model=Envelope, tags=["History"])
async def records(request: Request, table: Literal["incidents", "actions", "decisions", "events"],
                  limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0, le=10000),
                  status: Literal["open", "resolved", "unresolved"] | None = None,
                  severity: Literal["warning", "error", "critical", "info"] | None = None,
                  incident_type: str | None = Query(None, max_length=64)):
    filters = {"status": status, "severity": severity, "type": incident_type} if table == "incidents" else {}
    return envelope(request.app.state.engine.store.records(table, limit, offset, filters))


@api.put("/healing", response_model=Envelope, tags=["Recovery"])
async def healing(body: Healing, request: Request):
    e = request.app.state.engine
    async with e.lock:
        if not e.owns():
            raise HTTPException(409, "Controller lease unavailable")
        e.store.set("healing_enabled", body.enabled)
        e.store.event("healing_policy_changed", {"enabled": body.enabled, "actor": "administrator"})
    return envelope({"enabled": body.enabled})


@api.get("/tests", response_model=Envelope, tags=["Controlled Testing"])
async def tests(request: Request):
    backend = request.app.state.backend
    return envelope({"window": backend.testing.state(), "jobs": backend.e.store.jobs()})


@api.post("/tests/window", response_model=Envelope, tags=["Controlled Testing"])
async def window(body: WindowConfig, request: Request):
    try:
        return envelope(await request.app.state.backend.testing.window(body))
    except Exception as error:
        raise HTTPException(409, str(error)) from None


@api.post("/tests/fault", response_model=Envelope, tags=["Controlled Testing"])
async def fault(body: FaultConfig, request: Request):
    try:
        return envelope(await request.app.state.backend.testing.fault(body))
    except ValueError as error:
        raise HTTPException(404, str(error)) from None
    except Exception as error:
        raise HTTPException(409, str(error)) from None


@api.post("/tests/traffic", response_model=Envelope, tags=["Controlled Testing"])
async def traffic(body: TrafficConfig, request: Request):
    try:
        value = await request.app.state.backend.workloads.start(body)
        request.app.state.engine.store.event("traffic_started", {"id": value["id"], "config": body.model_dump()})
        return envelope(value)
    except RuntimeError as error:
        raise HTTPException(409, str(error)) from None


@api.delete("/tests/traffic", response_model=Envelope, tags=["Controlled Testing"])
async def stop_traffic(request: Request):
    return envelope(await request.app.state.backend.workloads.stop())


@api.get("/benchmarks", response_model=Envelope, tags=["Evaluation"])
async def benchmarks(request:Request):
    return envelope(await asyncio.to_thread(request.app.state.backend.benchmarks.list))


@api.get('/benchmarks/{identifier}',response_model=Envelope,tags=['Evaluation'])
async def benchmark_result(identifier:str,request:Request):
    result=await asyncio.to_thread(request.app.state.backend.benchmarks.get,identifier)
    if result is None:raise HTTPException(404,'Benchmark run not found')
    return envelope(result)


@api.post('/benchmarks',response_model=Envelope,tags=['Evaluation'])
async def import_benchmark(request:Request):
    data=bytearray()
    try:
        async with asyncio.timeout(30):
            async for chunk in request.stream():
                data.extend(chunk)
                if len(data)>MAX_REPORT_BYTES:raise HTTPException(413,'Benchmark metadata exceeds 512KiB')
    except TimeoutError:raise HTTPException(408,'Benchmark upload timed out') from None
    try:report=json.loads(data)
    except (ValueError,UnicodeError,RecursionError,OverflowError):raise HTTPException(400,'Invalid benchmark JSON') from None
    engine=request.app.state.engine;backend=request.app.state.backend
    async with engine.lock:
        if not engine.owns():raise HTTPException(409,'Controller lease unavailable')
        try:
            saved=await asyncio.to_thread(backend.benchmarks.save,report)
            engine.store.event('benchmark_imported',{'id':saved['id'],'scenario':saved['scenario'],'status':saved['status']})
        except BenchmarkResultError as error:raise HTTPException(422,str(error)) from None
    return envelope({'saved':True,'id':saved['id'],'artifacts':len(saved['artifact_manifest'])})


@api.put('/benchmarks/{identifier}/artifacts/{name}',response_model=Envelope,tags=['Evaluation'])
async def upload_benchmark_artifact(identifier:str,name:str,request:Request):
    backend=request.app.state.backend;engine=request.app.state.engine
    try:backend.benchmarks.artifact_path(identifier,name)
    except BenchmarkResultError as error:raise HTTPException(422,str(error)) from None
    size=0
    with tempfile.SpooledTemporaryFile(max_size=512*1024,dir=backend.benchmarks.root) as source:
        try:
            async with asyncio.timeout(30):
                async for chunk in request.stream():
                    size+=len(chunk)
                    if size>MAX_ARTIFACT_BYTES:raise HTTPException(413,'Artifact exceeds 8MiB')
                    source.write(chunk)
        except TimeoutError:raise HTTPException(408,'Artifact upload timed out') from None
        source.seek(0)
        async with engine.lock:
            if not engine.owns():raise HTTPException(409,'Controller lease unavailable')
            try:metadata=await asyncio.to_thread(backend.benchmarks.write_artifact,identifier,name,source)
            except BenchmarkResultError as error:raise HTTPException(422,str(error)) from None
    return envelope(metadata)


@api.get('/benchmarks/{identifier}/artifacts/{name}',tags=['Evaluation'])
async def download_benchmark_artifact(identifier:str,name:str,request:Request):
    source=request.app.state.backend.benchmarks
    report=await asyncio.to_thread(source.get,identifier)
    recorded=next((a for a in report['artifact_manifest'] if a['name']==name),None) if report else None
    if recorded is None:raise HTTPException(404,'Recorded artifact not found')
    try:
        data=await asyncio.to_thread(source.read_artifact,identifier,name)
        digest=hashlib.sha256(data).hexdigest()
        if len(data)!=recorded['size'] or digest!=recorded['sha256']:
            raise BenchmarkResultError('Artifact differs from its saved manifest')
    except BenchmarkResultError as error:raise HTTPException(409,str(error)) from None
    png=name.lower().endswith('.png')
    return Response(data,media_type='image/png' if png else 'application/octet-stream',headers={
        'Content-Disposition':('inline' if png else 'attachment')+'; filename="'+name+'"',
        'X-Artifact-SHA256':digest,'Content-Security-Policy':"sandbox; default-src 'none'"})


@api.get("/integrations", response_model=Envelope, tags=["Integrations"])
async def integrations(request: Request, category: Literal["all","incidents","actions","events","decisions","backups","benchmarks"] = "all",page_token:str|None=Query(default=None,max_length=2048)):
    state = await asyncio.to_thread(request.app.state.backend.integrations.status,category,page_token)
    return envelope(state, available=state["connected"], reason=state.get("error") or ("integration_disabled" if not state["enabled"] else None))


class IntegrationConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool
    confirm: Literal[True]


class ConfirmOperation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    confirm: Literal[True]


@api.put("/integrations/config", response_model=Envelope, tags=["Integrations"])
async def integration_config(body: IntegrationConfig, request: Request):
    engine = request.app.state.engine
    if body.enabled and not request.app.state.backend.integrations.cloud:
        raise HTTPException(409,"Local emulator endpoint is not configured")
    async with engine.lock:
        if not engine.owns():
            raise HTTPException(409,"Controller lease unavailable")
        engine.store.set("local_cloud_enabled",body.enabled)
        engine.store.event("local_cloud_policy_changed",{"enabled":body.enabled})
    return envelope({"enabled":body.enabled})


@api.post("/integrations/backup", response_model=Envelope, tags=["Integrations"])
async def integration_backup(body: ConfirmOperation, request: Request):
    integration = request.app.state.backend.integrations
    if not integration.enabled:
        raise HTTPException(409,"Optional local cloud is disabled")
    engine=request.app.state.engine
    async with engine.lock:
        if not engine.owns() or engine.store.get('transitioning',False):raise HTTPException(409,'Stable controller ownership is required for configuration backup')
        return envelope(await asyncio.to_thread(integration.backup))


@api.post("/integrations/retry", response_model=Envelope, tags=["Integrations"])
async def integration_retry(body: ConfirmOperation, request: Request):
    engine=request.app.state.engine
    async with engine.lock:
        if not engine.owns():raise HTTPException(409,'Controller lease unavailable')
        return envelope({"requeued":request.app.state.backend.integrations.journal.retry_failed()})


@api.get("/integrations/archive", response_model=Envelope, tags=["Integrations"])
async def integration_archive(request: Request, key: str = Query(min_length=1,max_length=220)):
    try:
        return envelope(await asyncio.to_thread(request.app.state.backend.integrations.archive,key))
    except Exception as error:
        raise HTTPException(409,"Archive unavailable: "+type(error).__name__) from error


def efficiency(pods):
    rows=[]
    for pod in pods:
        usage,resources=pod["usage"],pod.get("resources",{})
        cpu=usage.get("cpu_cores") if usage["available"] else None
        memory=usage.get("memory_bytes") if usage["available"] else None
        cpu_request,mem_request=resources.get("cpu_request_cores"),resources.get("memory_request_bytes")
        cpu_limit,mem_limit=resources.get("cpu_limit_cores"),resources.get("memory_limit_bytes")
        rows.append({"pod":pod["name"],"available":usage["available"],"cpu_cores":cpu,"memory_bytes":memory,**resources,
            "cpu_request_utilization_percent":100*cpu/cpu_request if cpu is not None and cpu_request else None,
            "memory_request_utilization_percent":100*memory/mem_request if memory is not None and mem_request else None,
            "cpu_limit_headroom_cores":max(0,cpu_limit-cpu) if cpu is not None and cpu_limit else None,
            "memory_limit_headroom_bytes":max(0,mem_limit-memory) if memory is not None and mem_limit else None})
    return {"pods":rows,"scope":"Current application observations, not estimated savings",
        "note":"Compare measured use with actual Kubernetes requests/limits. Idle headroom does not establish a safe resource reduction. All nodes share one physical host/VM."}


@api.get("/advanced",response_model=Envelope,tags=["Advanced Management"])
async def advanced(request:Request):
    snapshot=await request.app.state.backend.snapshot()
    return envelope({**request.app.state.engine.recovery.advanced.status(),
        "efficiency":efficiency(snapshot["data"]["infrastructure"]["pods"])},available=snapshot["available"],reason=snapshot["reason"],at=snapshot["observed_at"])


@api.put("/advanced/policy",response_model=Envelope,tags=["Advanced Management"])
async def advanced_policy(body:AdvancedPolicy,request:Request):
    engine=request.app.state.engine
    async with engine.lock:
        if not engine.owns():raise HTTPException(409,"Controller lease unavailable")
        engine.store.set("advanced_policy",body.model_dump())
        engine.store.event("advanced_policy_changed",body.model_dump())
    return envelope(body.model_dump())


class RestoreConfiguration(ConfirmOperation):
    key: str = Field(min_length=1,max_length=220,pattern=r"^backups/[a-zA-Z0-9_.-]+\.json$")


@api.post("/integrations/restore",response_model=Envelope,tags=["Integrations"])
async def restore_configuration(body:RestoreConfiguration,request:Request):
    backend=request.app.state.backend
    engine=request.app.state.engine
    try:
        saved=(await asyncio.to_thread(backend.integrations.archive,body.key))["content"]["record"]
        if saved.get("kind")!="cloudops_configuration" or saved.get("schema_version")!=1:raise ValueError("Unsupported configuration archive")
        from cloudops.manager.recovery import DEP
        dep=await asyncio.to_thread(engine.api.get,DEP)
        if saved["sample"]["deployment_uid"]!=dep["metadata"]["uid"]:raise ValueError("Archive belongs to another deployment")
        policy=ScalingPolicy.model_validate(saved["scaling_policy"])
        strategy=Strategy.model_validate({"strategy":saved["routing_strategy"]})
        advanced_policy=AdvancedPolicy.model_validate(saved.get("advanced_policy",{}))
        if type(saved["healing_enabled"]) is not bool:raise ValueError("Invalid healing policy")
        await engine.change_policy(policy)
        await backend.strategy(strategy.strategy)
        async with engine.lock:
            if not engine.owns() or engine.policy!=policy:raise RuntimeError("Ownership/policy changed during restoration")
            engine.store.set("healing_enabled",saved["healing_enabled"])
            engine.store.set("advanced_policy",advanced_policy.model_dump())
            engine.store.event("configuration_restore_verified",{"key":body.key,"scope":"scaling/routing/healing/advanced policies","deployment_uid":dep["metadata"]["uid"]})
        return envelope({"restored":True,"key":body.key,"scope":"validated management policies; no secret or disk restoration"})
    except Exception as error:
        engine.store.event("configuration_restore_failed",{"key":body.key,"error":type(error).__name__})
        raise HTTPException(409,"Configuration restoration failed: "+type(error).__name__) from error
