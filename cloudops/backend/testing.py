import asyncio
import os
import time
import uuid
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from cloudops.manager.recovery import DEP, RS, BASE, owned_pods, ready
from cloudops.manager.store import utcnow


class WindowConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool
    confirm: Literal[True]
    duration_seconds: int = Field(180, ge=60, le=300)


class FaultConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    pod_uid: str = Field(min_length=10, max_length=64, pattern=r"^[a-zA-Z0-9-]+$")
    mode: Literal["crash", "unresponsive", "unhealthy"]
    duration_seconds: int = Field(15, ge=1, le=30)
    confirm: Literal[True]


class Testing:
    def __init__(self, engine):
        self.e = engine

    async def stable(self, timeout=100):
        end = time.monotonic()+timeout
        while time.monotonic() < end:
            dep = await asyncio.to_thread(self.e.api.get, DEP)
            count, status = dep["spec"]["replicas"], dep.get("status", {})
            if status.get("observedGeneration", 0) >= dep["metadata"]["generation"] and all(status.get(k) == count for k in ("replicas", "updatedReplicas", "readyReplicas", "availableReplicas")):
                return
            await asyncio.sleep(2)
        raise RuntimeError("Testing environment rollout did not stabilize; restoration remains scheduled")

    async def window(self, config):
        async with self.e.lock:
            if not self.e.owns():
                raise RuntimeError("Controller lease unavailable")
            existing = self.e.store.get("testing_window")
            if not config.enabled:
                return await self.restore(existing)
            if existing and existing.get("state") != "disabled":
                raise RuntimeError("A testing window is already armed or being restored")
            if self.e.policy.mode != "fixed" or await asyncio.to_thread(self.e.control.hpas):
                raise RuntimeError("Arm the failure window in fixed mode before switching scaling modes")
            dep = await asyncio.to_thread(self.e.api.get, DEP)
            original = dep["spec"]["template"]["spec"]["containers"][0].get("env", [])
            if any('value' in v and any(word in v.get('name','').lower() for word in ('token','password','secret','credential','access_key')) for v in original):
                raise RuntimeError('Use Kubernetes Secret references for literal credentials before arming fault controls')
            data = {"state": "arming", "original_env": original, "expires_at": time.time()+config.duration_seconds, "requested_at": utcnow()}
            self.e.store.set("testing_window", data)
            env = [v for v in original if v["name"] not in {"CLOUDOPS_TESTING_ENABLED", "CLOUDOPS_TEST_TOKEN"}]
            env += [{"name": "CLOUDOPS_TESTING_ENABLED", "value": "true"}, {"name": "CLOUDOPS_TEST_TOKEN", "valueFrom": {
                "secretKeyRef": {"name": "cloudops-demo-controls", "key": "token"}}}]
            try:
                await asyncio.to_thread(self.e.control.testing_environment, env)
                await self.stable()
            except Exception:
                data.update(state='restoring',expires_at=time.time(),arming_failed_at=utcnow())
                self.e.store.set('testing_window',data)
                try:await self.restore(data)
                except Exception:pass
                raise RuntimeError('Fault-window arming failed; original environment restoration is immediate or remains scheduled') from None
            # The configured window starts after the opt-in rollout, not before it.
            data.update(state="armed", expires_at=time.time()+config.duration_seconds)
            self.e.store.set("testing_window", data)
            self.e.store.event("testing_window_armed", {"expires_at": data["expires_at"]})
            return self.state()

    def state(self):
        value = self.e.store.get("testing_window", {"state": "disabled"})
        return {k: v for k, v in value.items() if k != "original_env"}

    async def restore(self, data):
        if not data or data.get("state") == "disabled":
            return {"state": "disabled"}
        data["state"] = "restoring"
        self.e.store.set("testing_window", data)
        await asyncio.to_thread(self.e.control.testing_environment, data["original_env"])
        await self.stable()
        self.e.store.set("testing_window", {"state": "disabled", "restored_at": utcnow()})
        self.e.store.event("testing_window_disabled", {"restored_original_env": True})
        return self.state()

    async def fault(self, config):
        async with self.e.lock:
            window = self.e.store.get("testing_window", {})
            if not self.e.owns() or window.get("state") != "armed" or window.get("expires_at", 0)-time.time() < config.duration_seconds+5:
                raise RuntimeError("An active testing window with enough remaining time is required")
            dep = await asyncio.to_thread(self.e.api.get, DEP)
            replicasets = await asyncio.to_thread(self.e.api.get, RS)
            pods = await asyncio.to_thread(self.e.api.get, BASE+"/pods")
            candidates = owned_pods(dep, replicasets["items"], pods["items"])
            pod = next((p for p in candidates if p["metadata"]["uid"] == config.pod_uid and ready(p)), None)
            if not pod:
                raise ValueError("Selected pod is absent, unready or outside the sample Deployment")
            previous = self.e.store.get("last_operator_fault", 0)
            if time.time()-previous < 15:
                raise RuntimeError("Wait 15 seconds between fault requests")
            job = {"id": uuid.uuid4().hex, "kind": "fault", "status": "requested", "started_at": utcnow(),
                   "pod": pod["metadata"]["name"], "pod_uid": config.pod_uid, "mode": config.mode, "duration_seconds": config.duration_seconds}
            self.e.store.save_job(job)
            self.e.store.set("last_operator_fault", time.time())
            try:
                async with httpx.AsyncClient(trust_env=False, timeout=4) as client:
                    response = await client.post(f'http://{pod["status"]["podIP"]}:8000/testing/failure', json={
                        "mode": config.mode, "duration_seconds": config.duration_seconds}, headers={"X-CloudOps-Test-Token": os.environ["CLOUDOPS_FAULT_TOKEN"]})
                    response.raise_for_status()
                job.update(status="applied", applied_at=utcnow())
                self.e.store.event("operator_fault_applied", {k: job[k] for k in ("id", "pod", "pod_uid", "mode")})
            except Exception:
                job.update(status="failed", reason="Application rejected or did not acknowledge the fault request; no retry")
                self.e.store.save_job(job)
                raise RuntimeError(job["reason"]) from None
            self.e.store.save_job(job)
            return job

    async def loop(self):
        while True:
            try:
                data = self.e.store.get("testing_window", {})
                if data.get("state") in {"arming", "armed", "restoring"} and (data.get("expires_at", 0) < time.time() or data["state"] == "restoring") and self.e.owns():
                    async with self.e.lock:
                        await self.restore(data)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                self.e.store.event("testing_restoration_error", {"error": str(error)})
            await asyncio.sleep(3)
