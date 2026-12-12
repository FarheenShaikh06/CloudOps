"""Verify the destructive endpoint in an isolated child process, never the test runner."""

import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time

import httpx


def test_opt_in_crash_exits_only_child_process():
    token = secrets.token_urlsafe(32)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    env = {**os.environ, "CLOUDOPS_TESTING_ENABLED": "true", "CLOUDOPS_TEST_TOKEN": token}
    child = subprocess.Popen([sys.executable, "-m", "uvicorn", "sample_app.main:app",
                              "--host", "127.0.0.1", "--port", str(port)],
                             cwd=Path(__file__).resolve().parents[1], env=env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=3) as client:
            deadline = time.monotonic() + 30
            while True:
                try:
                    if client.get("/health/ready").status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                assert time.monotonic() < deadline and child.poll() is None, "child server failed startup"
                time.sleep(.2)
            response = client.post("/testing/failure", json={"mode": "crash"},
                                   headers={"X-CloudOps-Test-Token": token})
            assert response.status_code == 200
            assert child.wait(timeout=10) == 23
    finally:
        if child.poll() is None:
            child.terminate()
        child.wait(timeout=10)
