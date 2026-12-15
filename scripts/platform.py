"""Safe Windows lifecycle commands for the repository-owned CloudOps platform.

The default lifecycle only resumes or inspects the existing repository-owned
kind cluster.  It never deletes a cluster, rebuilds an image, or terminates a
listener it did not create.  ``start --create`` is the explicit, opt-in path
for a first installation when no ``cloudops`` kind cluster exists.
"""

from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager, ExitStack
from datetime import datetime, timezone
import ipaddress
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
from typing import Any, Iterator
import urllib.error
import urllib.request

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import manage


OWNED_CLUSTER = "cloudops"
OWNED_CONTEXT = "kind-cloudops"
OWNED_NODES = (
    "cloudops-control-plane",
    "cloudops-worker",
    "cloudops-worker2",
)
OWNED_NAMESPACES = (
    "cloudops",
    "cloudops-management",
    "cloudops-monitoring",
    "cloudops-services",
)

WORK = manage.WORK
ACCESS_STATE = WORK / "local-access.json"
ACCESS_STOP = WORK / "local-access.stop"
STOP_RECOVERY = WORK / "platform-stop-recovery.json"

# These are project-level local ports, not ports to be forcefully reclaimed.
LOCAL_SERVICES = {
    "manager": ("cloudops-management", "cloudops-manager", 8081, 18083, "/health/ready"),
    "router": ("cloudops-management", "cloudops-router", 8080, 18081, "/health/ready"),
    "sample": ("cloudops", "cloudops-sample", 8000, 18080, "/health/ready"),
    "prometheus": ("cloudops-monitoring", "prometheus", 9090, 18090, "/-/ready"),
}
REQUIRED_POD_APPS = {
    "cloudops": {"cloudops-sample"},
    "cloudops-management": {"cloudops-manager", "cloudops-router"},
    "cloudops-monitoring": {"cloudops-prometheus", "cloudops-metrics-server"},
}
HEALTH_FORWARD_PORTS = {
    "manager": (19183, 19184, 19185),
    "router": (19181, 19186, 19187),
    "sample": (19180, 19188, 19189),
    "prometheus": (19190, 19191, 19192),
}

FIXED_TWO_POLICY = {
    "mode": "fixed",
    "fixed_replicas": 2,
    "min_replicas": 2,
    "max_replicas": 4,
    "cpu_target_percent": 70,
    "memory_target_fraction": 0.75,
    "rps_per_pod": 4,
    "latency_target_seconds": 0.3,
    "failure_target_fraction": 0.05,
    "scale_up_cooldown": 15,
    "scale_down_cooldown": 30,
    "stabilization_seconds": 60,
}


class LifecycleError(RuntimeError):
    """A safe lifecycle operation could not be completed."""


class OwnershipError(LifecycleError):
    """An object did not prove that it belongs to this repository."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_error(error: BaseException) -> str:
    """Return a non-sensitive error description suitable for JSON output."""

    # Command errors can contain stderr from a component.  Do not echo it:
    # kube/API diagnostics may include credentials or user supplied payloads.
    return type(error).__name__


def run_command(args, *, timeout=120, quiet=True, env=None, cwd=None) -> str:
    """Run a repository command without exposing its captured output.

    ``manage.run`` deliberately anchors commands at the repository root.  A
    fresh frontend build is the one explicit exception and supplies the
    repository's dashboard directory as ``cwd``.
    """

    if cwd is None:
        return manage.run(args, timeout=timeout, quiet=quiet, env=env)
    result = subprocess.run(
        [str(value) for value in args],
        cwd=cwd,
        env=env,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        timeout=timeout,
    )
    if not quiet:
        print(result.stdout, end="", flush=True)
        print(result.stderr, end="", file=sys.stderr, flush=True)
    if result.returncode:
        raise RuntimeError(f"Command failed ({result.returncode}): {args[0]}")
    return result.stdout


def kube(*args, **kwargs) -> str:
    """Run kubectl through the explicit repository kubeconfig/context."""

    return manage.kube(*args, **kwargs)


def _json_command(args, *, timeout=120) -> Any:
    raw = run_command(args, timeout=timeout, quiet=True)
    try:
        return json.loads(raw)
    except (TypeError, ValueError) as error:
        raise LifecycleError("Command returned invalid JSON") from error


def _kube_json(*args, timeout=120) -> Any:
    raw = kube(*args, timeout=timeout, quiet=True)
    try:
        return json.loads(raw)
    except (TypeError, ValueError) as error:
        raise LifecycleError("Kubernetes returned invalid JSON") from error


def _require_owner() -> None:
    try:
        manage.require_owner()
    except Exception as error:
        raise OwnershipError("Repository ownership could not be verified") from error


def _cluster_present() -> bool:
    """Read kind's cluster list and consider only the exact owned name."""

    output = run_command([manage.KIND, "get", "clusters"], timeout=30, quiet=True)
    return OWNED_CLUSTER in {line.strip() for line in output.splitlines()}


def _docker_desktop_candidates() -> list[Path]:
    """Return only official Docker Desktop installation paths on Windows."""

    if os.name != "nt":
        return []
    roots: list[Path] = []
    for key in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
        value = os.environ.get(key)
        if value:
            roots.append(Path(value))
    # Keep a literal fallback for shells where ProgramFiles is unexpectedly
    # absent.  No PATH lookup is used, so an unrelated executable cannot be
    # launched as Docker Desktop.
    roots.append(Path(r"C:\Program Files"))
    return list(dict.fromkeys(root / "Docker" / "Docker" / "Docker Desktop.exe" for root in roots))


def _official_docker_desktop() -> Path | None:
    for candidate in _docker_desktop_candidates():
        try:
            resolved = candidate.resolve(strict=True)
        except OSError:
            continue
        if resolved.is_file() and resolved.name == "Docker Desktop.exe":
            return resolved
    return None


def _docker_info() -> dict[str, Any]:
    value = _json_command(["docker", "info", "--format", "{{json .}}"], timeout=45)
    if not isinstance(value, dict):
        raise LifecycleError("Docker info was not an object")
    return value


def _ensure_linux_docker(*, start_if_needed: bool) -> dict[str, Any]:
    """Verify Docker's Linux engine, starting official Desktop only if needed."""

    try:
        info = _docker_info()
    except Exception as first_error:
        if not start_if_needed or os.name != "nt":
            raise LifecycleError("Docker is not responding") from first_error
        executable = _official_docker_desktop()
        if executable is None:
            raise LifecycleError("Docker Desktop is not available at an official installed path") from first_error
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            subprocess.Popen(
                [str(executable)],
                cwd=manage.ROOT,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
            )
        except OSError as error:
            raise LifecycleError("Docker Desktop could not be started") from error
        deadline = time.monotonic() + 180
        last_error: BaseException = first_error
        while time.monotonic() < deadline:
            try:
                info = _docker_info()
                break
            except Exception as error:  # bounded readiness polling
                last_error = error
                time.sleep(2)
        else:
            raise LifecycleError("Docker did not become ready within 180 seconds") from last_error
    if str(info.get("OSType", "")).lower() != "linux":
        raise LifecycleError("Docker is responding with a non-Linux engine; switch Docker Desktop to Linux")
    return info


def _context_check() -> str:
    value = run_command([*manage.KUBE, "config", "current-context"], timeout=30, quiet=True).strip()
    if value != OWNED_CONTEXT:
        raise OwnershipError("Kubernetes context is not kind-cloudops")
    return value


def _labels_for_container(item: dict[str, Any]) -> dict[str, str]:
    config = item.get("Config") or {}
    labels = config.get("Labels") or {}
    return {str(key): str(value) for key, value in labels.items()}


def _expected_node_role(name: str) -> str:
    return "control-plane" if name == "cloudops-control-plane" else "worker"


def owned_node_containers(*, require_owner=True) -> dict[str, dict[str, Any]]:
    """Inspect exactly three names and prove their kind/cloudops labels.

    This intentionally does not call ``docker ps``, ``docker system prune`` or
    any name wildcard.  A mismatched object aborts the whole operation before
    any start/stop action can occur.
    """

    if require_owner:
        _require_owner()
    inspected = _json_command(["docker", "inspect", *OWNED_NODES], timeout=45)
    if not isinstance(inspected, list) or len(inspected) != len(OWNED_NODES):
        raise OwnershipError("Expected exactly the three owned node containers")
    by_name: dict[str, dict[str, Any]] = {}
    for item in inspected:
        if not isinstance(item, dict):
            raise OwnershipError("Docker inspect returned an unexpected node object")
        name = str(item.get("Name", "")).lstrip("/")
        if name not in OWNED_NODES or name in by_name:
            raise OwnershipError("Docker inspect contained an unexpected node name")
        labels = _labels_for_container(item)
        if labels.get("io.x-k8s.kind.cluster") != OWNED_CLUSTER:
            raise OwnershipError(f"Node {name} is not labeled for kind cloudops")
        if labels.get("io.x-k8s.kind.role") != _expected_node_role(name):
            raise OwnershipError(f"Node {name} has an unexpected kind role")
        state = item.get("State") or {}
        by_name[name] = {
            "name": name,
            "running": bool(state.get("Running")),
            "status": str(state.get("Status", "unknown")),
            "labels": {
                "cluster": labels.get("io.x-k8s.kind.cluster"),
                "role": labels.get("io.x-k8s.kind.role"),
            },
        }
    if set(by_name) != set(OWNED_NODES):
        raise OwnershipError("Owned node set is incomplete")
    return by_name


def _ready_condition(node: dict[str, Any]) -> bool:
    return any(
        condition.get("type") == "Ready" and condition.get("status") == "True"
        for condition in (node.get("status") or {}).get("conditions", [])
    )


def kubernetes_nodes(*, require_owner=True) -> dict[str, dict[str, Any]]:
    if require_owner:
        _require_owner()
    body = _kube_json("get", "nodes", "-o", "json")
    items = body.get("items") if isinstance(body, dict) else None
    if not isinstance(items, list) or {item.get("metadata", {}).get("name") for item in items} != set(OWNED_NODES):
        raise OwnershipError("Kubernetes node topology is not exactly one control plane and two workers")
    result: dict[str, dict[str, Any]] = {}
    for item in items:
        metadata = item.get("metadata") or {}
        name = metadata.get("name")
        labels = metadata.get("labels") or {}
        if name == "cloudops-control-plane":
            if "node-role.kubernetes.io/control-plane" not in labels:
                raise OwnershipError("CloudOps control-plane label is missing")
        elif labels.get("cloudops.io/role") != "workload":
            raise OwnershipError(f"Worker {name} lacks the workload label")
        addresses = (item.get("status") or {}).get("addresses") or []
        internal = next((entry.get("address") for entry in addresses if entry.get("type") == "InternalIP"), None)
        if not internal:
            raise LifecycleError(f"Node {name} has no InternalIP")
        try:
            ipaddress.ip_address(internal)
        except ValueError as error:
            raise LifecycleError(f"Node {name} has an invalid InternalIP") from error
        result[name] = {
            "name": name,
            "ready": _ready_condition(item),
            "internal_ip": internal,
            "uid": metadata.get("uid"),
            "role": "control-plane" if name == "cloudops-control-plane" else "workload",
            "kubelet_version": (item.get("status") or {}).get("nodeInfo", {}).get("kubeletVersion"),
        }
    return result


def _wait_for_nodes() -> dict[str, dict[str, Any]]:
    # Docker can report the node container running before the API accepts TLS
    # requests. Retry observations only; never recreate a stopped installation.
    deadline=time.monotonic()+120
    while True:
        try:
            if kube('get','--raw','/readyz','--request-timeout=5s',timeout=8,quiet=True).strip()=='ok':break
        except Exception:pass
        if time.monotonic()>=deadline:raise LifecycleError('Kubernetes API did not become ready after resume')
        time.sleep(2)
    kube(
        "wait",
        "--for=condition=Ready",
        "nodes",
        "--all",
        "--timeout=180s",
        timeout=210,
        quiet=True,
    )
    nodes = kubernetes_nodes(require_owner=False)
    if not all(value["ready"] for value in nodes.values()):
        raise LifecycleError("Not all owned Kubernetes nodes became Ready")
    return nodes


def _reconcile_node_hosts() -> None:
    """Run the repository helper with the existing venv and bounded output."""

    if not Path(manage.PYTHON).exists():
        raise LifecycleError("Repository .venv Python is missing")
    run_command(
        [manage.PYTHON, "-m", "scripts.reconcile_node_hosts"],
        timeout=240,
        quiet=True,
    )


def _start_owned_nodes() -> dict[str, Any]:
    nodes = owned_node_containers()
    stopped = [name for name in OWNED_NODES if not nodes[name]["running"]]
    if stopped:
        run_command(["docker", "start", *stopped], timeout=120, quiet=True)
    return {"started": stopped, "already_running": [name for name in OWNED_NODES if name not in stopped]}


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        import psutil  # type: ignore

        return psutil.pid_exists(pid)
    except ImportError:
        # PowerShell is part of the supported Windows environment.  Query only
        # this numeric PID when psutil is unavailable; callers never use the
        # result to terminate an unverified process.
        if os.name == "nt":
            try:
                result = subprocess.run(
                    ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                     f"$p=Get-CimInstance Win32_Process -Filter 'ProcessId={pid}'; if ($p) {{ $p.ProcessId }}"],
                    cwd=manage.ROOT, capture_output=True, text=True, timeout=5,
                )
                return result.returncode == 0 and bool(result.stdout.strip())
            except (OSError, subprocess.SubprocessError):
                return False
        # os.kill(0) is not a reliable Windows process query, but it is safe
        # as a liveness hint; callers never use it to terminate a process.
        try:
            os.kill(pid, 0)
            return True
        except (OSError, ProcessLookupError):
            return False


def _helper_script() -> Path:
    return (manage.ROOT / "scripts" / "serve_local.py").resolve()


def _process_command_line(pid: int) -> str:
    """Read one process command line without requiring an optional package."""

    try:
        import psutil  # type: ignore
    except ImportError:
        if os.name == "nt":
            try:
                result = subprocess.run(
                    ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                     f"$p=Get-CimInstance Win32_Process -Filter 'ProcessId={pid}'; if ($p) {{ $p.CommandLine }}"],
                    cwd=manage.ROOT, capture_output=True, text=True, timeout=5,
                )
                return result.stdout if result.returncode == 0 else ""
            except (OSError, subprocess.SubprocessError):
                return ""
        path = Path(f"/proc/{pid}/cmdline")
        if path.exists():
            try:
                return path.read_bytes().replace(b"\x00", b" ").decode(errors="replace")
            except OSError:
                return ""
        return ""
    try:
        return " ".join(psutil.Process(pid).cmdline())
    except (OSError, psutil.Error):
        return ""


def _process_cwd(pid: int) -> str:
    """Return a verified process cwd when psutil is available."""

    try:
        import psutil  # type: ignore
    except ImportError:
        return ""
    try:
        return str(psutil.Process(pid).cwd())
    except (OSError, psutil.Error):
        return ""


def _normalized_process_text(value: str) -> str:
    return os.path.normcase(value.replace("/", "\\")).lower()


def _owned_helper_pid(pid: int) -> bool:
    """Prove that a pid runs this checkout's absolute serve_local script."""

    if pid <= 0 or pid == os.getpid():
        return False
    command = _normalized_process_text(_process_command_line(pid))
    expected_script = _normalized_process_text(str(_helper_script()))
    # The absolute script path prevents adopting a similarly named helper from
    # another checkout.  Older helpers started with ``-m`` are also reusable
    # when psutil proves their cwd is this exact checkout; the stdlib/CIM
    # fallback intentionally accepts only the absolute-script form.
    module_form = "-m scripts.serve_local" in command
    same_repo_cwd = _normalized_process_text(_process_cwd(pid)) == _normalized_process_text(str(manage.ROOT))
    return "python" in command and (expected_script in command or (module_form and same_repo_cwd))


def _access_state() -> dict[str, Any] | None:
    try:
        state = json.loads(ACCESS_STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return state if isinstance(state, dict) else None


def _access_state_pid(state: dict[str, Any] | None) -> int:
    try:
        return int((state or {}).get("pid", -1))
    except (TypeError, ValueError):
        return -1


def _access_state_bytes() -> bytes | None:
    try:
        return ACCESS_STATE.read_bytes()
    except OSError:
        return None


def _owned_access_port(port: int) -> bool:
    state = _access_state()
    if not state or not _owned_helper_pid(_access_state_pid(state)):
        return False
    managed = state.get("managed_ports") or {}
    return managed.get(str(port)) is True


def _start_access_helper() -> dict[str, Any]:
    state = _access_state()
    previous_pid = _access_state_pid(state)
    if state:
        pid = previous_pid
        if _owned_helper_pid(pid):
            return {"status": "reused", "pid": pid}
        if _pid_alive(pid):
            raise OwnershipError("Existing local access process is not a verified CloudOps helper")
    previous_state = _access_state_bytes()
    ACCESS_STOP.unlink(missing_ok=True)
    if not Path(manage.PYTHON).exists():
        raise LifecycleError("Repository .venv Python is missing")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    process = subprocess.Popen(
        [manage.PYTHON, str(_helper_script())],
        cwd=manage.ROOT,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
    )
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        state = _access_state()
        state_pid = _access_state_pid(state)
        state_changed = state is not None and (state_pid != previous_pid or _access_state_bytes() != previous_state)
        # Windows' venv launcher may return a launcher PID while the actual
        # Python child writes local-access.json.  Accept that child only when
        # its new state is changed, alive and proven to run this checkout's
        # absolute helper script.  Never adopt a merely live/unknown PID.
        if state_changed and state_pid > 0 and _owned_helper_pid(state_pid) and _pid_alive(state_pid):
            return {"status": "started", "pid": state_pid, "launcher_pid": process.pid,
                    "managed_ports": state.get("managed_ports", {})}
        # A genuine process failure with no replacement state can fail early,
        # but a launcher exiting successfully is not itself failure: its child
        # may still be publishing the verified state file.
        if process.poll() is not None and state is None and previous_state is None:
            raise LifecycleError("Local access helper exited before publishing owned state")
        time.sleep(0.25)
    # The process is intentionally left running.  It remains stoppable through
    # its scoped stop flag; no kill is attempted on a timeout.
    raise LifecycleError("Local access helper did not publish owned state")


def _stop_access_helper() -> dict[str, Any]:
    state = _access_state()
    ACCESS_STOP.parent.mkdir(parents=True, exist_ok=True)
    ACCESS_STOP.write_text("stop requested by CloudOps lifecycle\n", encoding="utf-8")
    if not state:
        return {"status": "requested", "helper": "not_running"}
    pid = _access_state_pid(state)
    if not _owned_helper_pid(pid):
        return {"status": "requested", "helper": "unknown_process_not_touched", "pid": pid}
    deadline = time.monotonic() + 20
    while _pid_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.25)
    if _pid_alive(pid):
        return {"status": "requested", "helper": "owned_process_still_exiting", "pid": pid}
    return {"status": "stopped", "pid": pid}


@contextmanager
def _temporary_forward(name: str) -> Iterator[str]:
    namespace, service, remote, preferred, ready_path = LOCAL_SERVICES[name]
    if _owned_access_port(preferred):
        yield f"http://127.0.0.1:{preferred}"
        return
    candidates = (preferred,) + HEALTH_FORWARD_PORTS[name]
    port = next((candidate for candidate in candidates if _port_free(candidate)), None)
    if port is None:
        raise LifecycleError(f"No free scoped health port for {name}")
    process = subprocess.Popen(
        [*manage.KUBE, "port-forward", "-n", namespace, f"service/{service}", f"{port}:{remote}", "--address", "127.0.0.1"],
        cwd=manage.ROOT,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    deadline = time.monotonic() + 30
    ready = False
    while time.monotonic() < deadline:
        if process.poll() is not None:
            break
        status, _ = _http_request(f"http://127.0.0.1:{port}{ready_path}", timeout=2)
        if status == 200:
            ready = True
            break
        time.sleep(0.25)
    if not ready:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            # This is our own child process, never a PID discovered by port.
            process.kill()
        raise LifecycleError(f"Scoped port-forward for {name} did not become ready")
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,request,fp,code,message,headers,newurl):
        return None


def _http_request(url: str, *, method: str = "GET", body: dict[str, Any] | None = None,
                  headers: dict[str, str] | None = None, timeout: float = 8) -> tuple[int | None, bytes]:
    data = None
    request_headers = {"Accept": "application/json"}
    if headers:
        request_headers.update(headers)
    if body is not None:
        data = json.dumps(body, separators=(",", ":")).encode("utf-8")
        request_headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=request_headers, method=method)
    try:
        # Lifecycle traffic is loopback-only.  Do not let an inherited HTTP
        # proxy receive a bearer token or turn a health URL into an external
        # request if NO_PROXY is misconfigured.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),_NoRedirect())
        with opener.open(request, timeout=timeout) as response:
            return int(response.status), response.read(1024 * 1024)
    except urllib.error.HTTPError as error:
        # Read only a bounded body; callers never include it in lifecycle output.
        try:
            return int(error.code), error.read(4096)
        except OSError:
            return int(error.code), b""
    except (urllib.error.URLError, TimeoutError, OSError):
        return None, b""


def _read_admin_token() -> str | None:
    """Read an existing token without creating a Secret or printing its value."""

    raw = kube(
        "get", "secret", "cloudops-admin", "-n", "cloudops-management",
        "--ignore-not-found", "-o", "json", timeout=30, quiet=True,
    )
    if not raw.strip():
        return None
    try:
        encoded = json.loads(raw).get("data", {}).get("token")
        if not encoded:
            return None
        return base64.b64decode(encoded, validate=True).decode("utf-8")
    except (ValueError, KeyError, TypeError, UnicodeDecodeError) as error:
        raise LifecycleError("Existing administrator Secret is malformed") from error


def _stop_manager_safely() -> dict[str, Any]:
    """Quietly disable controlled traffic/faults and restore fixed two replicas."""

    report: dict[str, Any] = {"available": False, "disarmed": False, "actions": []}
    try:
        token = _read_admin_token()
    except Exception as error:
        report["reason"] = "admin_secret_unreadable"
        report["error"] = _safe_error(error)
        report["warning"] = "Manager cleanup was not confirmed; inspect the retained stop record after resume."
        return report
    if not token:
        report["reason"] = "admin_secret_not_present"
        report["warning"] = "Manager cleanup was not attempted because no existing admin Secret was available."
        return report
    try:
        with _temporary_forward("manager") as base:
            headers = {"Authorization": "Bearer " + token}
            actions = [
                ("stop_traffic", "DELETE", "/api/v1/tests/traffic", None, 20),
                # Window restoration waits for the original Deployment to be
                # stable; keep that wait bounded but long enough for a normal
                # local rollout.
                ("disable_fault_window", "POST", "/api/v1/tests/window", {"enabled": False, "confirm": True}, 120),
                ("fixed_two_replicas", "PUT", "/api/v1/scaling", FIXED_TWO_POLICY, 120),
            ]
            for name, method, path, body, timeout in actions:
                status, _ = _http_request(base + path, method=method, body=body, headers=headers, timeout=timeout)
                report["actions"].append({"name": name, "status": status, "ok": status is not None and 200 <= status < 300})
            report["available"] = True
            report["disarmed"] = all(action["ok"] for action in report["actions"])
            if not report["disarmed"]:
                report["warning"] = "One or more authenticated manager cleanup actions failed; disarm is not claimed."
    except Exception as error:
        report["reason"] = "manager_api_unavailable"
        report["error"] = _safe_error(error)
        report["warning"] = "Manager cleanup was not confirmed; inspect the retained stop record after resume."
    # The bearer token is deliberately not returned or persisted.
    return report


def _stop_owned_nodes() -> dict[str, Any]:
    nodes = owned_node_containers()
    running = [name for name in OWNED_NODES if nodes[name]["running"]]
    if running:
        run_command(["docker", "stop", "--time", "30", *running], timeout=45, quiet=True)
    return {"stopped": running, "already_stopped": [name for name in OWNED_NODES if name not in running]}


def _write_stop_recovery(manager: dict[str, Any], helper: dict[str, Any], nodes: dict[str, Any]) -> str:
    """Persist sanitized stop/disarm status for review after offline stops."""

    STOP_RECOVERY.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "observed_at": _utc_now(),
        "manager_available": bool(manager.get("available")),
        "manager_disarmed": bool(manager.get("disarmed")),
        "manager_action_status": [
            {"name": action.get("name"), "status": action.get("status"), "ok": bool(action.get("ok"))}
            for action in manager.get("actions", [])
        ],
        "warning": manager.get("warning") or (None if manager.get("disarmed") else "Manager disarm was not confirmed."),
        "helper_status": helper.get("status"),
        "nodes_stopped": nodes.get("stopped", []),
        "requires_review_before_fault_testing": not bool(manager.get("disarmed")),
        "note": "This record is an observation of the stop attempt; it does not infer fault expiry or restoration when the manager API was unavailable.",
    }
    STOP_RECOVERY.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    try:
        return str(STOP_RECOVERY.relative_to(manage.ROOT))
    except ValueError:
        return str(STOP_RECOVERY)


def _pod_ready(pod: dict[str, Any]) -> bool:
    return any(
        condition.get("type") == "Ready" and condition.get("status") == "True"
        for condition in (pod.get("status") or {}).get("conditions", [])
    )


def _pod_report() -> dict[str, Any]:
    result: dict[str, Any] = {"namespaces": {}, "ready": True, "probes": True, "resources": True,
                              "required_apps": True, "placements": []}
    for namespace in OWNED_NAMESPACES:
        try:
            body = _kube_json("get", "pods", "-n", namespace, "-o", "json")
        except Exception:
            if namespace != "cloudops-services":
                raise
            # Floci is optional; absence of its namespace is an explicit
            # unavailable state, not permission to infer a healthy emulator.
            result["namespaces"][namespace] = {"available": False, "optional": True, "count": 0, "ready": 0,
                                                 "missing_required_apps": [], "pods": []}
            continue
        pods = body.get("items", [])
        observed_apps = {str((pod.get("metadata") or {}).get("labels", {}).get("app")) for pod in pods}
        missing_apps = sorted(REQUIRED_POD_APPS.get(namespace, set()) - observed_apps)
        if missing_apps:
            result["required_apps"] = False
        rows = []
        for pod in pods:
            metadata = pod.get("metadata") or {}
            spec = pod.get("spec") or {}
            status = pod.get("status") or {}
            containers = spec.get("containers") or []
            statuses = status.get("containerStatuses") or []
            probes = all(container.get("readinessProbe") and container.get("livenessProbe") for container in containers)
            resources = all((container.get("resources") or {}).get("requests") and (container.get("resources") or {}).get("limits") for container in containers)
            ready = _pod_ready(pod)
            result["ready"] = result["ready"] and ready
            result["probes"] = result["probes"] and probes
            result["resources"] = result["resources"] and resources
            row = {
                "name": metadata.get("name"),
                "namespace": namespace,
                "ready": ready,
                "phase": status.get("phase"),
                "node": spec.get("nodeName"),
                "restarts": sum(int(item.get("restartCount", 0)) for item in statuses),
            }
            rows.append(row)
            if namespace == "cloudops" and metadata.get("labels", {}).get("app") == "cloudops-sample":
                result["placements"].append({"name": row["name"], "node": row["node"], "ready": ready})
        result["namespaces"][namespace] = {"count": len(rows), "ready": sum(1 for row in rows if row["ready"]),
                                             "missing_required_apps": missing_apps, "pods": rows}
    return result


def _deployment_report() -> dict[str, Any]:
    result: dict[str, Any] = {"ready": True, "deployments": {}}
    for namespace in OWNED_NAMESPACES:
        try:
            body = _kube_json("get", "deployments", "-n", namespace, "-o", "json")
        except Exception:
            if namespace != "cloudops-services":
                raise
            result["deployments"][namespace] = {"available": False, "optional": True, "items": []}
            continue
        rows = []
        for deployment in body.get("items", []):
            metadata = deployment.get("metadata") or {}
            spec = deployment.get("spec") or {}
            status = deployment.get("status") or {}
            desired = int(spec.get("replicas", 0) or 0)
            available = int(status.get("availableReplicas", 0) or 0)
            ready = available >= desired
            result["ready"] = result["ready"] and ready
            rows.append({"name": metadata.get("name"), "desired": desired, "available": available,
                         "ready": ready, "updated": int(status.get("updatedReplicas", 0) or 0)})
        result["deployments"][namespace] = rows
    return result


def _metrics_api_report() -> dict[str, Any]:
    nodes = _kube_json("get", "--raw", "/apis/metrics.k8s.io/v1beta1/nodes")
    pods = _kube_json("get", "--raw", "/apis/metrics.k8s.io/v1beta1/pods")
    pod_items = [item for item in pods.get("items", []) if item.get("metadata", {}).get("namespace") in OWNED_NAMESPACES]
    return {"available": True, "nodes": len(nodes.get("items", [])), "owned_pods": len(pod_items)}


def _rbac_report() -> dict[str, Any]:
    checks = [
        ("observer_list_pods", "list", "pods", "cloudops", "system:serviceaccount:cloudops:cloudops-observer", "yes", None),
        ("observer_get_secrets", "get", "secrets", "cloudops", "system:serviceaccount:cloudops:cloudops-observer", "no", None),
        ("observer_delete_pods", "delete", "pods", "cloudops", "system:serviceaccount:cloudops:cloudops-observer", "no", None),
        ("manager_get_pod_logs", "get", "pods", "cloudops", "system:serviceaccount:cloudops-management:cloudops-manager", "yes", "log"),
        ("manager_delete_workload_pods", "delete", "pods", "cloudops", "system:serviceaccount:cloudops-management:cloudops-manager", "yes", None),
        ("manager_cannot_delete_system_pods", "delete", "pods", "kube-system", "system:serviceaccount:cloudops-management:cloudops-manager", "no", None),
    ]
    rows = []
    passed = True
    for name, verb, resource, namespace, subject, expected, subresource in checks:
        args = [*manage.KUBE, "auth", "can-i", verb, resource]
        if subresource:
            # Kubernetes' supported syntax is --subresource=log, not pods/log.
            args.append("--subresource=" + subresource)
        args.extend(["-n", namespace, "--as", subject])
        reply = subprocess.run([str(a) for a in args], cwd=manage.ROOT,
                               capture_output=True, text=True, timeout=30)
        observed = reply.stdout.strip().lower()
        ok = observed == expected and reply.returncode == (0 if expected == 'yes' else 1)
        passed = passed and ok
        rows.append({"name": name, "expected": expected, "observed": observed, "passed": ok})
    return {"passed": passed, "checks": rows}


def _http_health_report() -> dict[str, Any]:
    report: dict[str, Any] = {"services": {}, "targets": {"available": False}}
    with ExitStack() as stack:
        endpoints: dict[str, str] = {}
        for name in LOCAL_SERVICES:
            try:
                endpoints[name] = stack.enter_context(_temporary_forward(name))
            except Exception as error:
                report["services"][name] = {"ready": False, "error": _safe_error(error)}
        for name, base in endpoints.items():
            ready_path = LOCAL_SERVICES[name][4]
            status, _ = _http_request(base + ready_path, timeout=8)
            report["services"][name] = {"ready": status == 200, "status": status}
        prom = endpoints.get("prometheus")
        if prom:
            status, payload = _http_request(prom + "/api/v1/targets", timeout=8)
            active = []
            if status == 200:
                try:
                    active = (json.loads(payload).get("data") or {}).get("activeTargets") or []
                except (ValueError, TypeError):
                    active = []
            report["targets"] = {
                "available": status == 200,
                "status": status,
                "active": len(active),
                "up": sum(1 for target in active if target.get("health") == "up"),
                "jobs": sorted({str(target.get("labels", {}).get("job")) for target in active if target.get("labels", {}).get("job")}),
            }
    report["ready"] = all(value.get("ready") for value in report["services"].values()) and report["targets"].get("available")
    return report


def health_report() -> dict[str, Any]:
    """Collect bounded, read-only status for the owned cluster and services."""

    report: dict[str, Any] = {"observed_at": _utc_now(), "ok": False, "checks": {}}
    try:
        _require_owner()
        report["checks"]["ownership"] = {"ok": True, "cluster": OWNED_CLUSTER, "context": OWNED_CONTEXT}
    except Exception as error:
        report["checks"]["ownership"] = {"ok": False, "error": _safe_error(error)}
        return report
    try:
        _context_check()
        report["checks"]["context"] = {"ok": True, "context": OWNED_CONTEXT}
    except Exception as error:
        report["checks"]["context"] = {"ok": False, "error": _safe_error(error)}
    try:
        info = _ensure_linux_docker(start_if_needed=False)
        report["checks"]["docker"] = {"ok": True, "server": info.get("ServerVersion"), "os": info.get("OSType"),
                                        "memory_bytes": info.get("MemTotal"), "cpus": info.get("NCPU")}
    except Exception as error:
        report["checks"]["docker"] = {"ok": False, "error": _safe_error(error)}
    try:
        containers = owned_node_containers(require_owner=False)
        report["checks"]["node_containers"] = {"ok": all(row["running"] for row in containers.values()),
                                                 "nodes": [{"name": name, "running": row["running"], "status": row["status"]} for name, row in containers.items()]}
    except Exception as error:
        report["checks"]["node_containers"] = {"ok": False, "error": _safe_error(error)}
    try:
        nodes = kubernetes_nodes(require_owner=False)
        report["checks"]["nodes"] = {"ok": all(row["ready"] for row in nodes.values()), "nodes": list(nodes.values())}
    except Exception as error:
        report["checks"]["nodes"] = {"ok": False, "error": _safe_error(error)}
    try:
        report["checks"]["pods"] = _pod_report()
        report["checks"]["pods"]["ok"] = all(report["checks"]["pods"].get(key, False) for key in ("ready", "probes", "resources", "required_apps"))
    except Exception as error:
        report["checks"]["pods"] = {"ok": False, "error": _safe_error(error)}
    try:
        report["checks"]["deployments"] = _deployment_report()
        report["checks"]["deployments"]["ok"] = report["checks"]["deployments"].get("ready", False)
    except Exception as error:
        report["checks"]["deployments"] = {"ok": False, "error": _safe_error(error)}
    try:
        report["checks"]["metrics_api"] = _metrics_api_report()
        report["checks"]["metrics_api"]["ok"] = report["checks"]["metrics_api"].get("available", False)
    except Exception as error:
        report["checks"]["metrics_api"] = {"ok": False, "error": _safe_error(error)}
    try:
        report["checks"]["rbac"] = _rbac_report()
        report["checks"]["rbac"]["ok"] = report["checks"]["rbac"].get("passed", False)
    except Exception as error:
        report["checks"]["rbac"] = {"ok": False, "error": _safe_error(error)}
    try:
        report["checks"]["http"] = _http_health_report()
        report["checks"]["http"]["ok"] = report["checks"]["http"].get("ready", False)
    except Exception as error:
        report["checks"]["http"] = {"ok": False, "error": _safe_error(error)}
    report["ok"] = all(value.get("ok", False) for value in report["checks"].values())
    return report


def check_report() -> dict[str, Any]:
    """Read-only prerequisite/ownership report; never starts Docker or nodes."""

    report: dict[str, Any] = {"observed_at": _utc_now(), "ok": False, "checks": {}}
    prerequisites = {
        "venv_python": Path(manage.PYTHON).exists(),
        "kind_binary": Path(manage.KIND).exists(),
        "kubectl": shutil.which("kubectl") is not None,
        "docker_cli": shutil.which("docker") is not None,
    }
    report["checks"]["prerequisites"] = {"ok": all(prerequisites.values()), **prerequisites}
    try:
        report["checks"]["docker"] = {"ok": False, "error": None}
        info = _ensure_linux_docker(start_if_needed=False)
        report["checks"]["docker"] = {"ok": True, "server": info.get("ServerVersion"), "os": info.get("OSType"),
                                        "memory_bytes": info.get("MemTotal"), "cpus": info.get("NCPU")}
    except Exception as error:
        report["checks"]["docker"] = {"ok": False, "error": _safe_error(error)}
    try:
        report["checks"]["cluster"] = {"ok": _cluster_present(), "name": OWNED_CLUSTER}
    except Exception as error:
        report["checks"]["cluster"] = {"ok": False, "error": _safe_error(error)}
    try:
        _require_owner()
        report["checks"]["ownership"] = {"ok": True, "repository": str(manage.ROOT)}
    except Exception as error:
        report["checks"]["ownership"] = {"ok": False, "error": _safe_error(error)}
    if report["checks"]["ownership"].get("ok") and report["checks"]["cluster"].get("ok"):
        for name, operation in (
            ("context", _context_check),
            ("node_containers", lambda: owned_node_containers(require_owner=False)),
            ("nodes", lambda: kubernetes_nodes(require_owner=False)),
        ):
            try:
                value = operation()
                report["checks"][name] = {"ok": True, "value": value if name == "nodes" else None}
            except Exception as error:
                report["checks"][name] = {"ok": False, "error": _safe_error(error)}
    report["ok"] = all(value.get("ok", False) for value in report["checks"].values())
    return report


def _create_fresh_platform() -> None:
    """Explicit first-install path.  Never called for an existing cluster."""

    # If kind is absent, installing only the pinned repository tool is the
    # minimum needed to determine whether a working cluster already exists.
    # Do this before dependency/frontend work so --create cannot rebuild a
    # functioning cluster merely because the checkout lacks .tools/kind.exe.
    if not Path(manage.KIND).exists():
        manage.install_tools()
    if _cluster_present():
        raise LifecycleError("kind cloudops already exists; refusing --create on a working cluster")
    # This path is intentionally invasive only because the operator supplied
    # --create.  Install the pinned Python development/runtime set even when a
    # venv happens to pre-exist: a fresh checkout may otherwise lack modules
    # needed by the deployment helpers.
    manage.setup()
    _build_frontend()
    manage.create()
    manage.build()
    manage.deploy()
    for module, timeout in (
        ("scripts.deploy_monitoring", 900),
        ("scripts.deploy_router", 900),
        ("scripts.deploy_manager", 900),
    ):
        run_command([manage.PYTHON, "-m", module], timeout=timeout, quiet=True)
    # Do not introduce the optional emulator until the core has passed actual
    # node/pod/metrics/target/HTTP/RBAC checks.  The health report is read-only
    # and does not generate workload or alter the running core.
    core_health = health_report()
    if not core_health.get("ok"):
        failed = sorted(name for name, value in core_health.get("checks", {}).items() if not value.get("ok"))
        raise LifecycleError("Core readiness/health failed before optional Floci: " + ",".join(failed))
    run_command([manage.PYTHON, "-m", "scripts.deploy_floci"], timeout=600, quiet=True)


def _build_frontend() -> None:
    """Build ignored dashboard/dist from the pinned package-lock on --create."""

    dashboard = manage.ROOT / "dashboard"
    if not (dashboard / "package.json").exists() or not (dashboard / "package-lock.json").exists():
        raise LifecycleError("Dashboard package manifests are missing; cannot build the runtime assets")
    npm = "npm.cmd" if os.name == "nt" else "npm"
    if shutil.which(npm) is None:
        raise LifecycleError(f"{npm} is required for explicit --create frontend setup")
    run_command([npm, "ci"], cwd=dashboard, timeout=900, quiet=True)
    run_command([npm, "run", "build"], cwd=dashboard, timeout=900, quiet=True)
    if not (dashboard / "dist" / "index.html").exists():
        raise LifecycleError("Frontend build completed without dashboard/dist/index.html")


def start(*, create=False, dashboard=False) -> dict[str, Any]:
    """Resume owned nodes and loopback access, optionally creating from empty."""

    owner_verified = False
    if not create:
        # Verify ownership before even attempting to resume Docker for an
        # existing installation.  A missing/mismatched owner record therefore
        # cannot trigger a host-side lifecycle change.
        _require_owner()
        owner_verified = True
    _ensure_linux_docker(start_if_needed=True)
    # A fresh checkout may not have kind yet.  Let _create_fresh_platform
    # install that pinned tool only long enough to detect an existing cluster,
    # then run setup/frontend work.  A normal resume never installs tools.
    if create and not Path(manage.KIND).exists():
        present = False
    else:
        present = _cluster_present()
    if not present:
        if not create:
            raise LifecycleError("kind cloudops is absent; rerun start with explicit --create for first installation")
        _create_fresh_platform()
    elif not owner_verified:
        _require_owner()
    # A fresh create wrote the owner record; existing start checked it before
    # Docker/node operations.
    if not owner_verified:
        _require_owner()
    _context_check()
    node_action = _start_owned_nodes()
    nodes = _wait_for_nodes()
    _reconcile_node_hosts()
    access = _start_access_helper()
    if dashboard:
        deadline=time.monotonic()+120
        while True:
            if _owned_access_port(18083) and _http_request('http://127.0.0.1:18083/health/ready')[0]==200:break
            if time.monotonic()>=deadline:raise LifecycleError('Owned dashboard endpoint did not become ready; administrator sign-in was not attempted')
            time.sleep(2)
        run_command([manage.PYTHON, "-m", "scripts.open_dashboard"], timeout=30, quiet=True)
    return {"started_at": _utc_now(), "cluster": OWNED_CLUSTER, "nodes": node_action,
            "ready_nodes": list(nodes), "access": access, "dashboard": bool(dashboard)}


def stop() -> dict[str, Any]:
    """Disarm owned manager controls, stop helper, then stop only owned nodes."""

    _require_owner()
    manager = _stop_manager_safely()
    helper = _stop_access_helper()
    nodes = _stop_owned_nodes()
    recovery_record = _write_stop_recovery(manager, helper, nodes)
    helper_stopped = helper.get("helper") not in {"unknown_process_not_touched", "owned_process_still_exiting"}
    manager_ok = bool(manager.get("disarmed"))
    warnings = []
    if not manager_ok:
        warnings.append(manager.get("warning") or "Manager traffic/fault disarm was not confirmed.")
    if not helper_stopped:
        warnings.append("The recorded local access process was not verified or has not exited; no PID was killed.")
    return {"stopped_at": _utc_now(), "manager": manager, "access": helper, "nodes": nodes,
            "pvc_preserved": True, "cluster_deleted": False, "recovery_record": recovery_record,
            "warnings": warnings, "ok": manager_ok and helper_stopped}


# Small public aliases make the four lifecycle operations convenient to call
# from an operator's Python session without introducing another command path.
check = check_report
health = health_report


def _print_json(value: Any) -> None:
    print(json.dumps(value, indent=2, sort_keys=True, default=str))


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("check", help="read-only prerequisite and ownership check")
    start_parser = subparsers.add_parser("start", help="resume the owned platform")
    start_parser.add_argument("--create", action="store_true", help="explicitly create/deploy when cloudops is absent")
    start_parser.add_argument("--dashboard", "--open-dashboard", dest="dashboard", action="store_true",
                              help="open a one-use authenticated dashboard session")
    subparsers.add_parser("health", help="read-only live status of owned infrastructure")
    subparsers.add_parser("stop", help="disarm controls and stop owned access/nodes, preserving PVCs")
    args = parser.parse_args(argv)
    try:
        WORK.mkdir(exist_ok=True)
        if args.command == "check":
            report = check_report()
        elif args.command == "start":
            report = start(create=args.create, dashboard=args.dashboard)
        elif args.command == "health":
            report = health_report()
        else:
            report = stop()
        _print_json(report)
        return 0 if report.get("ok", True) else 1
    except Exception as error:
        print(json.dumps({"ok": False, "error": _safe_error(error)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
