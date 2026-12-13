"""Bounded asynchronous real traffic; no additional scaling/recovery controller."""
import asyncio
from collections import Counter, deque
import time
import uuid
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from cloudops.manager.store import utcnow


class TrafficConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    profile: Literal["normal", "increased", "spike", "cpu"] = "normal"
    duration_seconds: int = Field(30, ge=5, le=180)
    concurrency: int = Field(2, ge=1, le=12)


class Workloads:
    def __init__(self, store):
        self.store = store
        self.task, self.identifier, self.stop_event = None, None, None
        for job in store.jobs(50):
            if job["status"] == "running":
                job.update(status="interrupted", ended_at=utcnow(), reason="Manager restarted; traffic was not resumed")
                store.save_job(job)

    async def start(self, config):
        if self.task and not self.task.done():
            raise RuntimeError("A bounded workload is already running; stop it first")
        self.identifier, self.stop_event = uuid.uuid4().hex, asyncio.Event()
        job = {"id": self.identifier, "kind": "traffic", "status": "running", "started_at": utcnow(), "config": config.model_dump(),
               "responses": {}, "pod_distribution": {}, "successful_pod_distribution": {}, "completed": 0, "elapsed_seconds": 0}
        self.store.save_job(job)
        self.task = asyncio.create_task(self.run(job, config))
        return job

    async def run(self, job, config):
        started = time.monotonic()
        counts, pods, successes, latencies = Counter(), Counter(), Counter(), deque(maxlen=2000)
        path = {"normal": "/work?delay_ms=200&cpu_ms=5", "increased": "/work?delay_ms=300&cpu_ms=10",
                "spike": "/work?delay_ms=300&cpu_ms=10", "cpu": "/work?cpu_ms=150"}[config.profile]
        async def worker(client):
            while not self.stop_event.is_set() and time.monotonic()-started < config.duration_seconds:
                before = time.monotonic()
                try:
                    response = await client.get(path)
                    status, pod = str(response.status_code), response.headers.get("x-cloudops-backend-pod", "none")
                except httpx.HTTPError:
                    status, pod = "transport_error", "none"
                counts[status] += 1
                pods[pod] += 1
                if status.startswith("2"):
                    successes[pod] += 1
                latencies.append(time.monotonic()-before)
                await asyncio.sleep(.02)
        async with httpx.AsyncClient(base_url="http://cloudops-router.cloudops-management.svc:8080", trust_env=False, timeout=12,
                                     limits=httpx.Limits(max_connections=12)) as client:
            workers = [asyncio.create_task(worker(client)) for _ in range(config.concurrency)]
            try:
                while any(not t.done() for t in workers):
                    job.update(responses=dict(counts), pod_distribution=dict(pods), successful_pod_distribution=dict(successes),
                        completed=sum(counts.values()), elapsed_seconds=time.monotonic()-started,
                        average_client_latency_seconds=sum(latencies)/len(latencies) if latencies else None)
                    self.store.save_job(job)
                    await asyncio.sleep(1)
            finally:
                for task in workers:
                    task.cancel()
                await asyncio.gather(*workers, return_exceptions=True)
                job.update(status="stopped" if self.stop_event.is_set() else "completed", ended_at=utcnow(), responses=dict(counts),
                    pod_distribution=dict(pods), successful_pod_distribution=dict(successes), completed=sum(counts.values()), elapsed_seconds=time.monotonic()-started)
                self.store.save_job(job)
                self.store.event("traffic_finished", {"id": job["id"], "responses": dict(counts)})

    async def stop(self):
        if self.stop_event:
            self.stop_event.set()
        if self.task:
            await self.task
        return {"stopped": True, "id": self.identifier}
