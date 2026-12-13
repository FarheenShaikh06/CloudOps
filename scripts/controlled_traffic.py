"""Bounded actual HTTP traffic shared by live verification, never synthetic metrics."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import threading
import time

import httpx


class Traffic:
    def __init__(self, url, *, concurrency=8, path="/work?delay_ms=300&cpu_ms=10", maximum_seconds=180):
        if not 1 <= concurrency <= 24 or not 1 <= maximum_seconds <= 300:
            raise ValueError("Traffic safety bounds exceeded")
        self.url, self.path, self.maximum = url, path, maximum_seconds
        self.concurrency = concurrency
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.counts, self.pods = Counter(), Counter()
        self.pool = None
        self.started_at = None

    def start(self):
        self.started_at = time.monotonic()
        self.pool = ThreadPoolExecutor(max_workers=self.concurrency)
        self.jobs = [self.pool.submit(self.worker) for _ in range(self.concurrency)]
        return self

    def worker(self):
        with httpx.Client(base_url=self.url, trust_env=False, timeout=15) as client:
            while not self.stop_event.is_set() and time.monotonic() - self.started_at < self.maximum:
                try:
                    reply = client.get(self.path)
                    status = str(reply.status_code)
                    pod = reply.headers.get("x-cloudops-backend-pod", "none")
                except httpx.HTTPError:
                    status, pod = "transport_error", "none"
                with self.lock:
                    self.counts[status] += 1
                    self.pods[pod] += 1

    def stop(self):
        self.stop_event.set()
        if self.pool:
            self.pool.shutdown(wait=True)
            self.pool = None
        return self.snapshot()

    def snapshot(self):
        with self.lock:
            return {"responses": dict(self.counts), "pod_distribution": dict(self.pods),
                    "elapsed_seconds": time.monotonic()-self.started_at if self.started_at else 0}
