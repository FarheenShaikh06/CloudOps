from dataclasses import dataclass
import time


@dataclass
class Backend:
    name: str
    uid: str
    ip: str
    cpu_limit: float | None = None
    in_service: bool = True
    ready: bool = False
    health_at: float = 0
    active: int = 0
    completed: int = 0
    failures: int = 0
    ewma_latency: float | None = None
    latency_at: float = 0
    cpu_cores: float | None = None
    cpu_at: float = 0
    observed_active: float | None = None
    rps: float | None = None
    metric_at: float = 0
    circuit_until: float = 0

    def eligible(self, now=None):
        now = time.monotonic() if now is None else now
        return self.in_service and self.ready and now - self.health_at < 6 and self.circuit_until <= now

    def score(self, now=None):
        now = time.monotonic() if now is None else now
        fresh = now - self.metric_at < 20
        active = max(self.active, self.observed_active or 0) if fresh else self.active
        recent_latency = self.ewma_latency if self.ewma_latency is not None and now - self.latency_at < 30 else None
        latency = recent_latency if recent_latency is not None else .05
        cpu = self.cpu_cores / self.cpu_limit if fresh and now-self.cpu_at < 45 and self.cpu_cores is not None and self.cpu_limit else None
        rps = self.rps if fresh and self.rps is not None else None
        value = (1 + active) * (1 + latency / .1) * (1 + .5 * min(cpu, 2) if cpu is not None else 1) * (1 + .1 * min(rps / 10, 2) if rps is not None else 1)
        return value, {"local_active": self.active, "effective_active": active, "latency_seconds": recent_latency,
                       "latency_prior_used": recent_latency is None, "cpu_fraction_of_limit": cpu, "observed_rps": rps,
                       "metrics_fresh": fresh, "score": value}


class Scheduler:
    def __init__(self):
        self.cursor = 0

    def choose(self, backends, strategy, now=None):
        eligible = sorted((b for b in backends if b.eligible(now) and b.active < 4), key=lambda b: b.uid)
        if not eligible:
            return None, None
        offset = self.cursor % len(eligible)
        ordered = eligible[offset:] + eligible[:offset]
        self.cursor += 1
        if strategy == "round_robin":
            chosen = ordered[0]
        elif strategy == "least_connections":
            chosen = min(ordered, key=lambda b: b.active)
        elif strategy == "adaptive":
            chosen = min(ordered, key=lambda b: b.score(now)[0])
        else:
            raise ValueError("Unknown strategy")
        return chosen, chosen.score(now)[1]
