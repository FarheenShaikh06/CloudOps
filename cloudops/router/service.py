import asyncio
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime
import hmac
import ipaddress
import os
import time
from typing import Literal

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response
import httpx
from prometheus_client import Counter, Gauge, Histogram, CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field

from cloudops.monitoring import KubernetesAPI, PrometheusClient
from cloudops.monitoring.kubernetes import quantity, resource_sample
from .policy import Backend, Scheduler

REQUESTS = Counter("cloudops_proxy_requests_total", "Actual completed routed attempts", ["strategy", "pod", "status"])
LATENCY = Histogram("cloudops_proxy_request_duration_seconds", "Actual proxy request duration", ["strategy", "pod"], buckets=(.01,.025,.05,.1,.25,.5,1,2,5,10))
ACTIVE = Gauge("cloudops_proxy_active_requests", "Local in-flight requests", ["pod"])
HEALTH = Gauge("cloudops_proxy_backend_ready", "Backend eligible after readiness/probe/circuit checks", ["pod"])
EWMA = Gauge("cloudops_proxy_backend_ewma_seconds", "Observed backend response latency EWMA", ["pod"])
INCOMING = Counter("cloudops_proxy_incoming_requests_total", "Actual proxy arrivals including queued/rejected requests")
CLIENT_ACTIVE = Gauge("cloudops_proxy_client_active_requests", "All active proxy requests including bounded queue")
CLIENT_RESULTS = Counter("cloudops_proxy_client_requests_total", "Actual client responses", ["status"])
CLIENT_LATENCY = Histogram("cloudops_proxy_client_duration_seconds", "Client duration including router queue", buckets=(.01,.025,.05,.1,.25,.5,1,2,5,10))


def discovered_backends(slices, pods):
    valid = {p["metadata"]["uid"]: p for p in pods if p["metadata"].get("labels", {}).get("app") == "cloudops-sample"
             and not p["metadata"].get("deletionTimestamp") and p["status"].get("phase") == "Running"
             and any(c["type"] == "Ready" and c["status"] == "True" for c in p["status"].get("conditions", []))}
    result = {}
    for item in slices:
        if item["metadata"].get("labels", {}).get("kubernetes.io/service-name") != "cloudops-sample":
            continue
        if not any(p.get("name") == "http" and p.get("port") == 8000 for p in item.get("ports", [])):
            continue
        for endpoint in item.get("endpoints", []):
            condition = endpoint.get("conditions", {})
            pod = valid.get(endpoint.get("targetRef", {}).get("uid"))
            if not pod or condition.get("ready") is not True or condition.get("terminating") is True or condition.get("serving") is False:
                continue
            ip = pod["status"].get("podIP")
            if ip not in endpoint.get("addresses", []):
                continue
            try:address = ipaddress.ip_address(ip)
            except ValueError:continue
            if not address.is_private or address.is_loopback or address.is_link_local:
                continue
            limits = [c.get("resources", {}).get("limits", {}) for c in pod["spec"]["containers"]]
            cpu = sum(quantity(c["cpu"], cpu=True) for c in limits) if all("cpu" in c for c in limits) else None
            result[pod["metadata"]["uid"]] = Backend(pod["metadata"]["name"], pod["metadata"]["uid"], ip, cpu)
    return result


class Router:
    def __init__(self, api, prom):
        self.api, self.prom = api, prom
        self.client = httpx.AsyncClient(trust_env=False, timeout=httpx.Timeout(4, connect=.7, pool=.5),
                                      limits=httpx.Limits(max_connections=64, max_keepalive_connections=24))
        self.lock, self.scheduler = asyncio.Lock(), Scheduler()
        self.backends, self.strategy, self.discovery_at = {}, "round_robin", 0
        self.history = deque(maxlen=100)
        self.quiesce_until = 0
        self.errors = {}

    async def discover(self):
        slices, pods = await asyncio.gather(asyncio.to_thread(self.api.get, "/apis/discovery.k8s.io/v1/namespaces/cloudops/endpointslices"),
                                           asyncio.to_thread(self.api.get, "/api/v1/namespaces/cloudops/pods"))
        discovered = discovered_backends(slices["items"], pods["items"])
        async with self.lock:
            for uid, previous in self.backends.items():
                if uid not in discovered:
                    previous.ready = False
                    previous.in_service = False
                    HEALTH.labels(previous.name).set(0)
            merged = {}
            for uid, backend in discovered.items():
                merged[uid] = self.backends.get(uid, backend)
                merged[uid].in_service = True
            # Keep only in-flight tombstones until completion; stale endpoints never route.
            merged.update({uid: b for uid, b in self.backends.items() if uid not in discovered and b.active})
            self.backends = merged
            self.discovery_at = time.monotonic()

    async def probe(self):
        async with self.lock:
            backends = list(self.backends.values())
        async def one(backend):
            ready = False
            try:
                reply = await self.client.get(f"http://{backend.ip}:8000/health/ready", timeout=.7)
                body=reply.json()
                ready = reply.status_code == 200 and isinstance(body,dict) and body.get("status") == "ready"
            except (httpx.HTTPError, ValueError):
                pass
            async with self.lock:
                if backend.uid in self.backends:
                    backend.ready, backend.health_at = ready, time.monotonic()
                    HEALTH.labels(backend.name).set(int(backend.eligible()))
        await asyncio.gather(*(one(b) for b in backends))

    async def telemetry(self):
        app, usage = await asyncio.gather(asyncio.to_thread(self.prom.application),
            asyncio.to_thread(self.api.get, "/apis/metrics.k8s.io/v1beta1/namespaces/cloudops/pods"))
        resources = {p["metadata"]["name"]: resource_sample(p) for p in usage.get("items", [])}
        def samples(key):
            return {s["labels"]["pod"]: s["value"] for s in app[key]["samples"]}
        active, rps = samples("active_requests"), samples("requests_per_second")
        async with self.lock:
            for backend in self.backends.values():
                value = resources.get(backend.name, {})
                backend.cpu_cores = value.get("cpu_cores") if value.get("available") else None
                if value.get("available"):
                    age = time.time() - datetime.fromisoformat(value["timestamp"].replace("Z", "+00:00")).timestamp()
                    backend.cpu_at = time.monotonic() - age
                backend.observed_active, backend.rps = active.get(backend.name), rps.get(backend.name)
                complete=app['active_requests']['available'] and app['requests_per_second']['available'] and backend.name in active and backend.name in rps and value.get('available')
                backend.metric_at = time.monotonic() if complete else 0

    async def loop(self, operation, seconds):
        while True:
            try:
                await operation()
                self.errors.pop(operation.__name__, None)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                self.errors[operation.__name__] = type(error).__name__
            await asyncio.sleep(seconds)

    async def state(self):
        async with self.lock:
            now = time.monotonic()
            rows = [{**asdict(b), "eligible": b.eligible(now), "score_components": b.score(now)[1]} for b in self.backends.values()]
            return {"strategy": self.strategy, "discovery_age_seconds": now - self.discovery_at,
                    "quiesced": now < self.quiesce_until, "backends": rows, "errors": self.errors.copy(), "recent_selections": list(self.history)}

    async def route(self, request, path):
        # Bounded queue during an explicitly requested, expiring quiesce period.
        end = time.monotonic() + 8
        while time.monotonic() < self.quiesce_until:
            if time.monotonic() > end:
                raise HTTPException(503, "Routing temporarily quiesced")
            await asyncio.sleep(.05)
        while True:
            async with self.lock:
                if time.monotonic() - self.discovery_at > 6:
                    raise HTTPException(503, "Backend discovery is stale")
                if not any(b.eligible() for b in self.backends.values()):
                    raise HTTPException(503, "No healthy ready backend")
                backend, score = self.scheduler.choose(self.backends.values(), self.strategy)
                if backend is not None:
                    strategy = self.strategy
                    backend.active += 1
                    ACTIVE.labels(backend.name).inc()
                    self.history.append({"pod": backend.name, "uid": backend.uid, "strategy": strategy, "score": score,
                                         "selected_at": time.time(), "active_after_selection": backend.active})
                    break
            if time.monotonic() > end:
                raise HTTPException(429, "All backends at bounded work capacity")
            await asyncio.sleep(.01)
        started, status = time.monotonic(), 502
        try:
            query = request.url.query
            if len(query) > 2048:
                raise HTTPException(414, "Query too long")
            reply = await self.client.get(f"http://{backend.ip}:8000/{path}" + ("?" + query if query else ""))
            status = reply.status_code
            if len(reply.content) > 65536:
                raise HTTPException(502, "Backend response exceeds limit")
            return Response(reply.content, status_code=status, headers={"Content-Type": reply.headers.get("content-type", "application/json"),
                "X-CloudOps-Backend-Pod": backend.name, "X-CloudOps-Backend-Uid": backend.uid, "X-CloudOps-Strategy": strategy})
        except httpx.HTTPError as error:
            status = 504 if isinstance(error, httpx.TimeoutException) else 502
            async with self.lock:
                backend.ready = False
                backend.circuit_until = time.monotonic() + 5
                HEALTH.labels(backend.name).set(0)
            return JSONResponse({"error": "backend_timeout" if status == 504 else "backend_unreachable", "pod": backend.name}, status_code=status)
        finally:
            elapsed = time.monotonic() - started
            async with self.lock:
                backend.active -= 1
                backend.completed += 1
                backend.failures += int(status >= 500)
                backend.ewma_latency = elapsed if backend.ewma_latency is None else .2 * elapsed + .8 * backend.ewma_latency
                backend.latency_at = time.monotonic()
                EWMA.labels(backend.name).set(backend.ewma_latency)
                ACTIVE.labels(backend.name).dec()
                REQUESTS.labels(strategy, backend.name, str(status)).inc()
                LATENCY.labels(strategy, backend.name).observe(elapsed)


class Strategy(BaseModel):
    strategy: Literal["round_robin", "least_connections", "adaptive"]


class Quiesce(BaseModel):
    seconds: int = Field(default=0, ge=0, le=10)


def authorized(token):
    expected = os.getenv("CLOUDOPS_ADMIN_TOKEN", "")
    if len(expected) < 24 or not hmac.compare_digest(expected.encode(), token.encode()):
        raise HTTPException(403, "Router administration denied")


@asynccontextmanager
async def lifespan(app):
    api, prom = KubernetesAPI.in_cluster(), PrometheusClient("http://prometheus.cloudops-monitoring.svc:9090")
    router = Router(api, prom)
    app.state.router = router
    tasks = [asyncio.create_task(router.loop(router.discover, 2)), asyncio.create_task(router.loop(router.probe, 1)),
             asyncio.create_task(router.loop(router.telemetry, 5))]
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await router.client.aclose()
        api.close()
        prom.close()


app = FastAPI(title="CloudOps internal pod router", lifespan=lifespan)


@app.get("/health/ready")
async def health(request: Request):
    state = await request.app.state.router.state()
    ready = state["discovery_age_seconds"] < 6 and any(b["eligible"] for b in state["backends"])
    return JSONResponse({"ready": ready}, status_code=200 if ready else 503)


@app.get('/health/live')
async def live():
    return {'alive':True}


@app.get("/metrics")
async def metrics():
    return Response(generate_latest(), headers={"Content-Type": CONTENT_TYPE_LATEST})


@app.get("/admin/state")
async def state(request: Request, x_cloudops_token: str = Header(default="")):
    authorized(x_cloudops_token)
    return await request.app.state.router.state()


@app.put("/admin/strategy")
async def strategy(body: Strategy, request: Request, x_cloudops_token: str = Header(default="")):
    authorized(x_cloudops_token)
    async with request.app.state.router.lock:
        request.app.state.router.strategy = body.strategy
    return {"strategy": body.strategy}


@app.post("/admin/quiesce")
async def quiesce(body: Quiesce, request: Request, x_cloudops_token: str = Header(default="")):
    authorized(x_cloudops_token)
    async with request.app.state.router.lock:
        request.app.state.router.quiesce_until = time.monotonic() + body.seconds
    return {"seconds": body.seconds}


@app.post('/admin/reset-observations')
async def reset_observations(request:Request,x_cloudops_token:str=Header(default='')):
    authorized(x_cloudops_token)
    router=request.app.state.router
    async with router.lock:
        if any(b.active for b in router.backends.values()) or CLIENT_ACTIVE._value.get()>0:
            raise HTTPException(409,'Drain active requests before resetting routing observations')
        router.scheduler.cursor=0;router.history.clear()
        for backend in router.backends.values():
            backend.ewma_latency=None;backend.latency_at=0;backend.completed=0;backend.failures=0
            backend.observed_active=None;backend.rps=None;backend.cpu_cores=None;backend.cpu_at=0;backend.metric_at=0;backend.circuit_until=0
            try:EWMA.remove(backend.name)
            except KeyError:pass
        return {'reset_at':datetime.now().astimezone().isoformat(),'pods':[b.uid for b in router.backends.values()],
                'counter_policy':'Prometheus request counters and histograms retained; run timestamps define deltas'}


@app.get("/{path:path}")
async def proxy(path: str, request: Request):
    if path not in {"", "identity", "work"}:
        raise HTTPException(404, "Only managed sample GET endpoints are routed")
    INCOMING.inc()
    CLIENT_ACTIVE.inc()
    started, status = time.monotonic(), 500
    try:
        response = await request.app.state.router.route(request, path)
        status = response.status_code
        return response
    except HTTPException as error:
        status = error.status_code
        raise
    finally:
        CLIENT_ACTIVE.dec()
        CLIENT_RESULTS.labels(str(status)).inc()
        CLIENT_LATENCY.observe(time.monotonic() - started)
