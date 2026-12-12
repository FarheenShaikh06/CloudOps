"""Bounded real workload with per-instance telemetry and opt-in fault injection."""

import asyncio
import hashlib
import hmac
import os
import socket
import time
from typing import Literal

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest
from pydantic import BaseModel, Field

app = FastAPI(title="CloudOps Sample", version="0.1.0")
INSTANCE = os.getenv("POD_NAME", socket.gethostname())
NODE = os.getenv("NODE_NAME", "local")
MAX_DELAY = min(5000, max(0, int(os.getenv("CLOUDOPS_MAX_DELAY_MS", "2000"))))
MAX_CPU = min(1000, max(0, int(os.getenv("CLOUDOPS_MAX_CPU_MS", "250"))))
REQUESTS = Counter("cloudops_requests_total", "Completed requests", ["instance", "route", "status"])
LATENCY = Histogram("cloudops_request_duration_seconds", "Request duration", ["instance", "route"],
                    buckets=(.005, .01, .025, .05, .1, .25, .5, 1, 2, 5, 10, 30))
ACTIVE = Gauge("cloudops_active_requests", "In flight application requests", ["instance"])
slots = asyncio.Semaphore(4)
fault = {"mode": "none", "until": 0.0}


def fault_mode() -> str:
    return str(fault["mode"]) if time.monotonic() < float(fault["until"]) else "none"


@app.middleware("http")
async def telemetry(request: Request, call_next):
    route = request.url.path if request.url.path in {"/", "/identity", "/work", "/testing/failure"} else "other"
    if request.url.path.startswith("/health/") or request.url.path == "/metrics":
        return await call_next(request)
    started = time.perf_counter()
    status = 500
    ACTIVE.labels(INSTANCE).inc()
    try:
        response = await call_next(request)
        status = response.status_code
        response.headers["X-CloudOps-Instance"] = INSTANCE
        return response
    finally:
        ACTIVE.labels(INSTANCE).dec()
        REQUESTS.labels(INSTANCE, route, str(status)).inc()
        LATENCY.labels(INSTANCE, route).observe(time.perf_counter() - started)


@app.get("/")
@app.get("/identity")
async def identity():
    return {"service": "cloudops-sample", "instance": INSTANCE, "node": NODE}


@app.get("/health/live")
async def live():
    if fault_mode() == "unresponsive":
        return JSONResponse({"status": "unresponsive", "simulated": True}, status_code=503)
    return {"status": "alive"}


@app.get("/health/ready")
async def ready():
    mode = fault_mode()
    return JSONResponse({"status": "ready" if mode == "none" else mode}, status_code=200 if mode == "none" else 503)


def burn_cpu(milliseconds: int):
    # Bounded by wall time, even when the container is CPU throttled.
    deadline = time.perf_counter() + milliseconds / 1000
    value = b"cloudops"
    iterations = 0
    while time.perf_counter() < deadline:
        value = hashlib.sha256(value).digest()
        iterations += 1
    return iterations


@app.get("/work")
async def work(delay_ms: int = Query(0, ge=0, le=MAX_DELAY), cpu_ms: int = Query(0, ge=0, le=MAX_CPU)):
    if slots.locked():
        raise HTTPException(429, "Workload concurrency limit reached")
    async with slots:
        mode = fault_mode()
        if mode == "unhealthy":
            raise HTTPException(503, "Controlled unhealthy instance")
        if mode == "unresponsive":
            await asyncio.sleep(max(0, float(fault["until"]) - time.monotonic()))
            raise HTTPException(503, "Controlled unresponsive instance")
        await asyncio.sleep(delay_ms / 1000)
        iterations = await asyncio.to_thread(burn_cpu, cpu_ms) if cpu_ms else 0
        return {"instance": INSTANCE, "node": NODE, "delay_ms": delay_ms, "cpu_ms": cpu_ms, "iterations": iterations}


@app.get("/metrics")
async def metrics():
    return Response(generate_latest(), headers={"Content-Type": CONTENT_TYPE_LATEST})


class Failure(BaseModel):
    mode: Literal["unhealthy", "unresponsive", "crash", "reset"]
    duration_seconds: int = Field(default=10, ge=1, le=30)


async def crash_soon():
    await asyncio.sleep(.5)
    os._exit(23)


@app.post("/testing/failure")
async def simulate_failure(body: Failure, x_cloudops_test_token: str = Header(default="")):
    if os.getenv("CLOUDOPS_TESTING_ENABLED", "false").lower() != "true":
        raise HTTPException(403, "Failure simulation disabled")
    expected = os.getenv("CLOUDOPS_TEST_TOKEN", "")
    if len(expected) < 24 or not hmac.compare_digest(expected, x_cloudops_test_token):
        raise HTTPException(403, "Invalid test authorization")
    if body.mode == "crash":
        asyncio.create_task(crash_soon())
    else:
        fault.update(mode="none" if body.mode == "reset" else body.mode,
                     until=time.monotonic() + (0 if body.mode == "reset" else body.duration_seconds))
    return {"instance": INSTANCE, "mode": body.mode, "duration_seconds": body.duration_seconds,
            "simulated": True, "recovery_owner": "kubernetes-native-or-expiry"}
