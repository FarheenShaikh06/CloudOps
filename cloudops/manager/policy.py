import math
from typing import Literal

from pydantic import BaseModel, Field, model_validator


class ScalingPolicy(BaseModel):
    model_config = {"extra": "forbid"}
    mode: Literal["fixed", "hpa", "custom"] = "fixed"
    fixed_replicas: int = Field(2, ge=2, le=4)
    min_replicas: int = Field(2, ge=2, le=4)
    max_replicas: int = Field(4, ge=2, le=4)
    cpu_target_percent: float = Field(70, ge=20, le=95)
    memory_target_fraction: float = Field(.75, ge=.5, le=.9)
    rps_per_pod: float = Field(4, ge=.5, le=100)
    latency_target_seconds: float = Field(.3, ge=.05, le=2)
    failure_target_fraction: float = Field(.05, ge=.01, le=.5)
    scale_up_cooldown: int = Field(15, ge=5, le=300)
    scale_down_cooldown: int = Field(30, ge=10, le=600)
    stabilization_seconds: int = Field(60, ge=20, le=600)

    @model_validator(mode="after")
    def limits(self):
        if self.min_replicas > self.max_replicas or not self.min_replicas <= self.fixed_replicas <= self.max_replicas:
            raise ValueError("Replica bounds/fixed count conflict")
        return self


def analyze(policy, metrics, *, now, last_scale=0, low_since=None, previous_rps=None):
    current = metrics["current"]
    def hold(reason, low=None):
        return {"desired": current, "reason": reason, "low_since": low, "action": "hold"}
    if not metrics.get("complete"):
        return hold("Missing, stale, unready or incomplete telemetry: " + ",".join(metrics.get("errors", [])))
    if policy.mode != "custom":
        return hold("No custom ownership in " + policy.mode + " mode")
    rps, cpu, memory = metrics["rps"], metrics["cpu_percent"], metrics["memory_fraction"]
    latency, failure = metrics.get("latency_seconds"), metrics["failure_fraction"]
    ratios = [cpu / policy.cpu_target_percent, (rps / current) / policy.rps_per_pod,
              memory / policy.memory_target_fraction, failure / policy.failure_target_fraction]
    if latency is not None and rps > .2:
        ratios.append(latency / policy.latency_target_seconds)
    trend = max(-1, min(1, (rps - previous_rps) / max(previous_rps, 1))) if previous_rps is not None else 0
    pressure = max(ratios) * (1 + .15 * max(0, trend))
    reason = (f"cpu={cpu:.1f}% request, memory={memory:.3f} limit, arrivals={rps:.3f}/s, "
              f"latency={latency}, infrastructure_failure_fraction={failure:.4f}, trend={trend:.3f}, pressure={pressure:.3f}")
    cap = min(policy.max_replicas, metrics.get("capacity_replicas", policy.max_replicas))
    if pressure >= 1.15 and current < cap:
        if now - last_scale < policy.scale_up_cooldown:
            return hold("Scale-up cooldown; " + reason)
        desired = min(cap, current + 1, max(current + 1, math.ceil(current * min(pressure, 2))))
        return {"desired": desired, "reason": "Scale up: " + reason, "low_since": None, "action": "up"}
    low = (cpu < policy.cpu_target_percent * .85 and memory < min(.65, policy.memory_target_fraction)
           and rps / current < policy.rps_per_pod * .3 and failure < .01 and metrics["active"] == 0
           and (latency is None and rps == 0 or latency is not None and latency < policy.latency_target_seconds * .7))
    if low and current > policy.min_replicas:
        since = now if low_since is None else low_since
        if now - since >= policy.stabilization_seconds and now - last_scale >= policy.scale_down_cooldown:
            return {"desired": current - 1, "reason": "Quiet, drained and stabilized: " + reason, "low_since": None, "action": "down"}
        return hold("Scale-down stabilization/cooldown; " + reason, since)
    if current >= cap and pressure >= 1.15:
        return hold("At replica/resource capacity bound; " + reason)
    return hold("Within separate up/down thresholds; " + reason)
