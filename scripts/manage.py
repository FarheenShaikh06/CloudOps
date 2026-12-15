"""Repository-scoped Windows/local lifecycle commands; no global kubeconfig mutation."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone

if __package__:
    from .image_downloads import ensure_image, NODE_IMAGE, PYTHON_IMAGE
else:
    from image_downloads import ensure_image, NODE_IMAGE, PYTHON_IMAGE

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / "work"
TOOLS = ROOT / ".tools"
KUBECONFIG = WORK / "cloudops.kubeconfig"
OWNER = WORK / "cluster-owner.json"
KIND_VERSION = "v0.33.0"
KIND = TOOLS / ("kind.exe" if os.name == "nt" else "kind")
PYTHON = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
KUBE = ["kubectl", "--kubeconfig", str(KUBECONFIG), "--context", "kind-cloudops", "--request-timeout=30s"]
GITHUB_REPOSITORY = "CloudOps"


def run(args, timeout=120, quiet=False, env=None):
    result = subprocess.run([str(a) for a in args], cwd=ROOT, env=env, text=True,
                            encoding="utf-8", errors="replace", capture_output=True, timeout=timeout)
    if not quiet:
        print(result.stdout, end="", flush=True)
        print(result.stderr, end="", file=sys.stderr, flush=True)
    if result.returncode:
        raise RuntimeError(f"Command failed ({result.returncode}): {args[0]}\n{result.stderr[-4000:]}")
    return result.stdout


def kube(*args, **kwargs):
    return run([*KUBE, *args], **kwargs)


def require_owner():
    if not OWNER.exists() or json.loads(OWNER.read_text())["repository"] != str(ROOT):
        raise RuntimeError("No matching repository ownership record; refusing to mutate cluster")


def install_tools():
    TOOLS.mkdir(exist_ok=True)
    name = "kind-windows-amd64" if os.name == "nt" else "kind-linux-amd64"
    url = f"https://github.com/kubernetes-sigs/kind/releases/download/{KIND_VERSION}/{name}"
    if KIND.exists():
        version = run([KIND, "version"], timeout=20, quiet=True)
        if KIND_VERSION not in version:
            raise RuntimeError(f"Unexpected existing kind version: {version}")
        print(version)
        return
    print(f"Downloading official kind {KIND_VERSION} and SHA256", flush=True)
    checksum = urllib.request.urlopen(url + ".sha256sum", timeout=60).read().decode().split()[0]
    binary = urllib.request.urlopen(url, timeout=60).read()
    if hashlib.sha256(binary).hexdigest() != checksum:
        raise RuntimeError("kind download checksum mismatch")
    KIND.write_bytes(binary)
    if os.name != "nt":
        KIND.chmod(0o755)
    (ROOT / "evidence" / "kind-tool.json").write_text(json.dumps({
        "version": KIND_VERSION, "download": url, "sha256": checksum}, indent=2) + "\n")
    run([KIND, "version"], timeout=20)


def setup():
    if not PYTHON.exists():
        run([sys.executable, "-m", "venv", ROOT / ".venv"], timeout=120)
    requirements = "requirements-dev.lock.txt" if (ROOT / "requirements-dev.lock.txt").exists() else "requirements-dev.txt"
    run([PYTHON, "-m", "pip", "install", "--timeout", "90", "--retries", "3", "--progress-bar", "off",
         "-r", requirements], timeout=600)
    run([PYTHON, "-m", "pip", "check"])


def create():
    install_tools()
    info = json.loads(run(["docker", "info", "--format", "{{json .}}"], timeout=45, quiet=True))
    if info["OSType"] != "linux" or info["MemTotal"] < 3.5 * 1024**3:
        raise RuntimeError("Linux Docker with at least 3.5 GiB VM RAM required for three-node attempt")
    print(json.dumps({k: info[k] for k in ["ServerVersion", "OSType", "MemTotal", "NCPU", "ContainersRunning"]}), flush=True)
    env = os.environ.copy()
    env["KUBECONFIG"] = str(KUBECONFIG)
    env["KIND_EXPERIMENTAL_PROVIDER"] = "docker"
    clusters = run([KIND, "get", "clusters"], env=env, quiet=True).splitlines()
    if "cloudops" in clusters:
        require_owner()
        run([KIND, "export", "kubeconfig", "--name", "cloudops", "--kubeconfig", KUBECONFIG], env=env)
    else:
        # Fail on transport errors before provisioning any nodes; keep the two
        # large project pulls sequential and retain successful content in cache.
        ensure_image(NODE_IMAGE)
        OWNER.write_text(json.dumps({"repository": str(ROOT), "name": "cloudops",
                                     "createdAt": datetime.now(timezone.utc).isoformat()}, indent=2))
        run([KIND, "create", "cluster", "--name", "cloudops", "--config", ROOT / "infra/kind/cluster.yaml",
             "--image", NODE_IMAGE, "--kubeconfig", KUBECONFIG, "--wait", "180s", "--retain"], timeout=900, env=env)
    kube("wait", "--for=condition=Ready", "nodes", "--all", "--timeout=180s", timeout=210)
    kube("get", "nodes", "-o", "wide")


def build():
    ensure_image(PYTHON_IMAGE)
    run(["docker", "build", "--tag", "cloudops-sample:0.1.0", "."], timeout=900)


def deploy():
    require_owner()
    run([KIND, "load", "docker-image", "cloudops-sample:0.1.0", "--name", "cloudops"], timeout=300)
    kube("apply", "-f", "infra/kubernetes/core.yaml")
    kube("rollout", "status", "deployment/cloudops-sample", "-n", "cloudops", "--timeout=180s", timeout=210)


def verify():
    require_owner()
    report = {"observedAt": datetime.now(timezone.utc).isoformat(), "checks": [], "passed": False}

    def check(name, passed, detail=None):
        report["checks"].append({"name": name, "passed": bool(passed), "detail": detail})
        if not passed:
            raise RuntimeError(f"Verification failed: {name}: {detail}")

    try:
        nodes = json.loads(kube("get", "nodes", "-o", "json", quiet=True))["items"]
        check("exactly three ready nodes", len(nodes) == 3 and all(
            any(c["type"] == "Ready" and c["status"] == "True" for c in n["status"]["conditions"]) for n in nodes),
            [n["metadata"]["name"] for n in nodes])
        control_planes = [n["metadata"]["name"] for n in nodes
                          if "node-role.kubernetes.io/control-plane" in n["metadata"]["labels"]]
        check("exactly one control plane", len(control_planes) == 1, control_planes)
        workers = [n["metadata"]["name"] for n in nodes
                   if n["metadata"]["labels"].get("cloudops.io/role") == "workload"]
        check("two labeled workers", len(workers) == 2, workers)
        report["nodes"] = [{"name": n["metadata"]["name"],
                            "kubeletVersion": n["status"]["nodeInfo"]["kubeletVersion"],
                            "conditions": {c["type"]: c["status"] for c in n["status"]["conditions"]}}
                           for n in nodes]
        deployment = json.loads(kube("get", "deployment", "cloudops-sample", "-n", "cloudops", "-o", "json", quiet=True))
        check("two ready available replicas", deployment["status"].get("readyReplicas") == 2
              and deployment["status"].get("availableReplicas") == 2)
        pods = json.loads(kube("get", "pods", "-n", "cloudops", "-l", "app=cloudops-sample", "-o", "json", quiet=True))["items"]
        check("replicas placed on both workers", {p["spec"]["nodeName"] for p in pods} == set(workers))
        check("no sample on control plane", all(p["spec"]["nodeName"] not in control_planes for p in pods))
        identities = []
        for pod in pods:
            pod_name = pod["metadata"]["name"]
            # Direct per-pod requests run inside the target container; no service distribution assumption.
            code = "import json,urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/identity',timeout=5).read().decode())"
            identity = json.loads(kube("exec", "-n", "cloudops", pod_name, "--", "python", "-c", code, quiet=True))
            check(f"identity matches {pod_name}", identity["instance"] == pod_name and identity["node"] == pod["spec"]["nodeName"])
            identities.append(identity)
        report["identities"] = identities
        # In-cluster DNS and Service reachability.
        code = "import urllib.request; print(urllib.request.urlopen('http://cloudops-sample.cloudops.svc.cluster.local:8000/health/ready',timeout=5).status)"
        check("in-cluster Service DNS and HTTP", kube("exec", "-n", "cloudops", pods[0]["metadata"]["name"], "--", "python", "-c", code, quiet=True).strip() == "200")
        sa = "system:serviceaccount:cloudops:cloudops-observer"
        for verb, resource, expected, extra in [("list", "pods", "yes", []), ("list", "endpointslices.discovery.k8s.io", "yes", []),
                                          ("delete", "pods", "no", []), ("get", "secrets", "no", []),
                                          ("patch", "deployments", "no", ["--subresource=scale"])]:
            result = subprocess.run([*KUBE, "auth", "can-i", verb, resource, *extra, "-n", "cloudops", "--as", sa],
                                    capture_output=True, text=True, timeout=45)
            check(f"RBAC {verb} {resource} = {expected}", result.stdout.strip() == expected)
        import httpx
        forward = subprocess.Popen([*KUBE, "port-forward", "-n", "cloudops", "service/cloudops-sample", "18080:8000", "--address", "127.0.0.1"],
                                   cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            with httpx.Client(base_url="http://127.0.0.1:18080", timeout=10, trust_env=False) as client:
                deadline = time.monotonic() + 30
                while True:
                    try:
                        response = client.get("/health/ready")
                        if response.status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    if time.monotonic() > deadline:
                        raise RuntimeError("Loopback port-forward did not become ready")
                    time.sleep(.5)
                check("host loopback HTTP access", response.status_code == 200)
                start = time.perf_counter()
                result = client.get("/work?delay_ms=25&cpu_ms=10")
                check("actual bounded CPU and delay", result.status_code == 200 and result.json()["iterations"] > 0 and time.perf_counter()-start >= .025)
                check("workload limits validated", client.get("/work?cpu_ms=1001").status_code == 422)
                check("fault control disabled", client.post("/testing/failure", json={"mode": "crash"}).status_code == 403)
                response = client.get("/metrics")
                check("real Prometheus endpoint", response.status_code == 200 and "cloudops_requests_total" in response.text)
        finally:
            forward.terminate()
            forward.wait(timeout=15)
        # Native recovery only; custom healing is a later phase.
        victim = pods[0]["metadata"]["name"]
        started = time.monotonic()
        kube("delete", "pod", victim, "-n", "cloudops", "--wait=true", "--timeout=60s")
        kube("rollout", "status", "deployment/cloudops-sample", "-n", "cloudops", "--timeout=180s", timeout=210)
        replaced = json.loads(kube("get", "pods", "-n", "cloudops", "-l", "app=cloudops-sample", "-o", "json", quiet=True))["items"]
        check("native Deployment replacement", len(replaced) == 2 and all(p["metadata"]["name"] != victim for p in replaced)
              and all(any(c["type"] == "Ready" and c["status"] == "True" for c in p["status"]["conditions"]) for p in replaced))
        check("worker placement preserved after replacement", {p["spec"]["nodeName"] for p in replaced} == set(workers))
        report["finalPods"] = [{"name": p["metadata"]["name"], "node": p["spec"]["nodeName"],
                               "restartCount": sum(c["restartCount"] for c in p["status"].get("containerStatuses", []))}
                              for p in replaced]
        report["nativeRecoveryObservationSeconds"] = round(time.monotonic() - started, 3)
        report["nativeRecoveryNote"] = "Single functional replacement check, not a controlled performance benchmark"
        report["passed"] = True
    except Exception as exc:
        report["error"] = str(exc)
        raise
    finally:
        (ROOT / "evidence/phase2-verification.json").write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps(report, indent=2))


def access():
    require_owner()
    print("Sample at http://127.0.0.1:18080; Ctrl+C to stop tunnel", flush=True)
    subprocess.run([*KUBE, "port-forward", "-n", "cloudops", "service/cloudops-sample", "18080:8000", "--address", "127.0.0.1"], cwd=ROOT, check=True)


def cleanup():
    require_owner()
    run([KIND, "delete", "cluster", "--name", "cloudops"], timeout=180,
        env={**os.environ, "KUBECONFIG": str(KUBECONFIG)})
    OWNER.unlink()
    KUBECONFIG.unlink(missing_ok=True)
    print("Deleted only repository-owned kind cloudops cluster; images and unrelated workloads retained")


def _github_repository_details(repository):
    return json.loads(run(["gh", "repo", "view", repository, "--json", "name,isPrivate,owner"], quiet=True))


def _repository_not_found(error):
    message = str(error).lower()
    return "could not resolve to a repository" in message or "not found" in message or "http 404" in message


def _origin_matches(origin, repository):
    normalized = origin.strip().rstrip("/").removesuffix(".git").lower()
    expected = repository.lower()
    return normalized in {f"https://github.com/{expected}", f"git@github.com:{expected}",
                          f"ssh://git@github.com/{expected}"}


def publish():
    # A failed auth check must not mutate origin or attempt a push.
    run(["gh", "auth", "status"], timeout=30)
    if run(["git", "status", "--porcelain"], quiet=True).strip():
        raise RuntimeError("Commit and review pending changes before publishing")
    login = run(["gh", "api", "user", "--jq", ".login"], quiet=True).strip()
    if not login:
        raise RuntimeError("GitHub authentication did not return an account login")
    repository = f"{login}/{GITHUB_REPOSITORY}"
    remotes = run(["git", "remote"], quiet=True).splitlines()
    if "origin" not in remotes:
        try:
            _github_repository_details(repository)
        except RuntimeError as error:
            if not _repository_not_found(error):
                raise
            run(["gh", "repo", "create", GITHUB_REPOSITORY, "--public", "--source", ".", "--remote", "origin"], timeout=60)
        else:
            run(["git", "remote", "add", "origin", f"https://github.com/{repository}.git"])
    origin = run(["git", "remote", "get-url", "origin"], quiet=True).strip()
    if not _origin_matches(origin, repository):
        raise RuntimeError("Origin must point to the authenticated user's CloudOps repository")
    details = _github_repository_details(repository)
    if details["name"] != GITHUB_REPOSITORY or details["isPrivate"] or details["owner"]["login"].lower() != login.lower():
        raise RuntimeError("Remote must be the authenticated user's public CloudOps repository")
    run(["git", "push", "-u", "origin", "main"], timeout=180)


def main():
    # gh/kind emit Unicode status symbols; Windows redirected consoles can default
    # to cp1252 even though child output is decoded as UTF-8 above.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["install-tools", "setup", "create", "build", "deploy", "verify", "access", "cleanup", "publish"])
    command = parser.parse_args().command
    WORK.mkdir(exist_ok=True)
    attempt = {"command": command, "startedAt": datetime.now(timezone.utc).isoformat(), "passed": False}
    try:
        globals()[command.replace("-", "_")]()
        attempt["passed"] = True
    except (RuntimeError, subprocess.SubprocessError, OSError, ValueError) as exc:
        attempt["error"] = str(exc)[-5000:]
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        attempt["finishedAt"] = datetime.now(timezone.utc).isoformat()
        # Publishing must leave the reviewed checkout clean; record its verified
        # URL/commit in PROJECT_STATUS instead of modifying a tracked log on push.
        if command != "publish":
            with (ROOT / "evidence/lifecycle-attempts.jsonl").open("a", encoding="utf-8") as output:
                output.write(json.dumps(attempt) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
