"""Loopback-only access to the owned cluster; reconnect after pod replacement.

Stop with Ctrl-C or create work/local-access.stop. Only child processes created
by this invocation are terminated. Occupied ports are left untouched.
"""
import json
from pathlib import Path
import socket
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import manage

SERVICES = [(18083, "cloudops-management", "cloudops-manager", 8081),
            (18081, "cloudops-management", "cloudops-router", 8080),
            (18080, "cloudops", "cloudops-sample", 8000),
            (18090, "cloudops-monitoring", "prometheus", 9090)]


def free(port):
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def main():
    manage.require_owner()
    stop = manage.WORK/"local-access.stop"
    stop.unlink(missing_ok=True)
    processes, occupied = {}, set()
    try:
        while not stop.exists():
            for port, namespace, service, remote in SERVICES:
                if port in occupied:
                    continue
                process = processes.get(port)
                if process and process.poll() is None:
                    continue
                if not free(port):
                    occupied.add(port)
                    print(f"Port {port} already occupied; left untouched", flush=True)
                    continue
                processes[port] = subprocess.Popen([*manage.KUBE, "port-forward", "-n", namespace,
                    "service/"+service, f"{port}:{remote}", "--address", "127.0.0.1"],
                    cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
                print(f"Opening local service {service} on 127.0.0.1:{port}", flush=True)
            (manage.WORK/"local-access.json").write_text(json.dumps({
                "pid": __import__("os").getpid(), "unmanaged_ports": sorted(occupied),
                "managed_ports": {str(p): proc.poll() is None for p, proc in processes.items()}}))
            time.sleep(3)
    except KeyboardInterrupt:
        pass
    finally:
        for process in processes.values():
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()


if __name__ == "__main__":
    main()
