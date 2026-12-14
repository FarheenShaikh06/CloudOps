"""Pinned, bounded Docker Hub prefetch with retries for transient transport errors."""

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import time

ROOT = Path(__file__).resolve().parents[1]
NODE_IMAGE = "kindest/node:v1.34.11@sha256:44e222ee2132dab25ff87301682f89eb82c7880ea3a1bf543bfe9708fd08d67d"
PYTHON_IMAGE = "python:3.12.10-slim-bookworm@sha256:fd95fa221297a88e1cf49c55ec1828edd7c5a428187e67b5d1805692d11588db"
PROMETHEUS_IMAGE = "prom/prometheus:v3.17.0@sha256:d186bac2228c7c13e8e5f882c19239eaea083061282dc8e9586450fcea049bc9"
METRICS_IMAGE = "registry.k8s.io/metrics-server/metrics-server:v0.9.1@sha256:4dbfba731a021437b4cab5ba2092569edbd898030c27d10c6ec85e03b63789f6"
FLOCI_IMAGE = "floci/floci:2.6.0@sha256:a65fabf970a29acbb207df43153335c3b8eb6bd44bd524f2b7758ca3b7c51f2f"
TRANSIENT = re.compile(r"timeout|timed out|unexpected EOF|connection reset|temporary failure|connection refused|TLS handshake", re.I)


def inspect(image):
    result = subprocess.run(["docker", "image", "inspect", image], text=True, encoding="utf-8", errors="replace",
                            capture_output=True, timeout=30)
    return json.loads(result.stdout)[0] if result.returncode == 0 else None


def redact(message):
    # Registry redirects contain signed query strings; they have no diagnostic
    # value and must not enter committed evidence or console logs.
    return re.sub(r"(https?://[^\s\"?]+)\?[^\s\"]+", r"\1?[redacted]", message)


def ensure_image(image, attempts=3):
    if image not in (NODE_IMAGE, PYTHON_IMAGE, PROMETHEUS_IMAGE, METRICS_IMAGE, FLOCI_IMAGE):
        raise ValueError("Only explicitly pinned project images may be prefetched")
    entry = {"observedAt": datetime.now(timezone.utc).isoformat(), "image": image,
             "attempts": [], "passed": False}
    try:
        current = inspect(image)
        if current:
            entry.update(passed=True, source="verified-local-cache", imageId=current["Id"],
                         repoDigests=current.get("RepoDigests", []))
            print(f"Pinned image already cached: {image}", flush=True)
            return
        for attempt in range(1, attempts + 1):
            print(f"Pulling pinned image (attempt {attempt}/{attempts}): {image}", flush=True)
            started = time.monotonic()
            try:
                result = subprocess.run(["docker", "pull", image], capture_output=True, text=True,
                                        encoding="utf-8", errors="replace", timeout=600)
                output = redact(result.stdout + result.stderr)
                success = result.returncode == 0
            except subprocess.TimeoutExpired:
                output, success = "Docker pull exceeded the 600-second bounded timeout", False
            entry["attempts"].append({"attempt": attempt, "passed": success,
                                      "seconds": round(time.monotonic() - started, 3), "output": output[-5000:]})
            print(output[-5000:], flush=True)
            if success:
                current = inspect(image)
                if current is None:
                    raise RuntimeError("Pull returned success but pinned image cannot be inspected")
                entry.update(passed=True, source="registry", imageId=current["Id"],
                             repoDigests=current.get("RepoDigests", []))
                return
            if not TRANSIENT.search(output) or attempt == attempts:
                raise RuntimeError(f"Pinned image download failed: {image}\n{output[-1500:]}")
            time.sleep(attempt * 3)
    finally:
        destination = ROOT / "evidence/image-downloads.jsonl"
        with destination.open("a", encoding="utf-8") as output:
            output.write(json.dumps(entry) + "\n")
