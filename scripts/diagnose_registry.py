import concurrent.futures
import hashlib
import json
import pathlib
import re
import socket
import subprocess
import time
import urllib.request
from datetime import datetime, timezone

root = pathlib.Path(__file__).resolve().parents[1]
report = {"observedAt": datetime.now(timezone.utc).isoformat(), "probes": []}
accept = ",".join(["application/vnd.oci.image.index.v1+json", "application/vnd.docker.distribution.manifest.list.v2+json",
                   "application/vnd.oci.image.manifest.v1+json", "application/vnd.docker.distribution.manifest.v2+json"])


def probe(repo, reference):
    started = time.monotonic()
    result = {"repository": repo, "reference": reference}
    try:
        token_url = f"https://auth.docker.io/token?service=registry.docker.io&scope=repository:{repo}:pull"
        token = json.load(urllib.request.urlopen(token_url, timeout=30))["token"]

        def get(path):
            request = urllib.request.Request("https://registry-1.docker.io/v2/" + repo + path,
                                             headers={"Authorization": "Bearer " + token, "Accept": accept})
            response = urllib.request.urlopen(request, timeout=45)
            return response.read()

        raw = get("/manifests/" + reference)
        result["indexDigest"] = "sha256:" + hashlib.sha256(raw).hexdigest()
        if reference.startswith("sha256:") and result["indexDigest"] != reference:
            raise ValueError("Index checksum mismatch")
        manifest = json.loads(raw)
        if "manifests" in manifest:
            descriptor = next(d for d in manifest["manifests"] if d.get("platform", {}).get("os") == "linux"
                              and d.get("platform", {}).get("architecture") == "amd64")
            raw = get("/manifests/" + descriptor["digest"])
            if "sha256:" + hashlib.sha256(raw).hexdigest() != descriptor["digest"]:
                raise ValueError("Platform manifest checksum mismatch")
            manifest = json.loads(raw)
        config = get("/blobs/" + manifest["config"]["digest"])
        if "sha256:" + hashlib.sha256(config).hexdigest() != manifest["config"]["digest"]:
            raise ValueError("Config checksum mismatch")
        result.update(passed=True, manifestAndConfigVerified=True,
                      compressedLayerBytes=sum(d["size"] for d in manifest["layers"]))
    except Exception as error:
        result.update(passed=False, error=re.sub(r"https?://[^\s]+", "[URL]", str(error)))
    result["seconds"] = round(time.monotonic() - started, 3)
    return result


with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
    report["probes"] = list(pool.map(lambda args: probe(*args), [
        ("library/python", "3.12.10-slim-bookworm"),
        ("kindest/node", "sha256:44e222ee2132dab25ff87301682f89eb82c7880ea3a1bf543bfe9708fd08d67d")]))

report["registryAddresses"] = sorted({item[4][0] for item in socket.getaddrinfo("registry-1.docker.io", 443)})
try:
    logs = pathlib.Path.home() / "AppData/Local/Docker/log/vm"
    lines = []
    for filename in ["init.log.1", "init.log.0", "init.log"]:
        source = logs / filename
        if source.exists():
            for line in source.read_text(encoding="utf-8", errors="replace").splitlines():
                if re.search(r"TLS handshake timeout|unexpected EOF|proxyconnect|i/o timeout|connection reset", line, re.I) and any(
                    word in line for word in ["docker.io", "cloudfront", "kindest"]):
                    line = re.sub(r"https?://[^\s\"\\]+", "[registry URL redacted]", line)
                    lines.append(line[-700:])
    report["sanitizedRegistryErrors"] = lines[-12:]
except OSError as error:
    report["logInspectionError"] = str(error)

destination = root / "evidence/registry-diagnosis.json"
destination.write_text(json.dumps(report, indent=2) + "\n")
print(json.dumps(report, indent=2), flush=True)
