"""Resource-gated optional Floci installation; preserves all core components."""
import ctypes
import json
from pathlib import Path
import sys

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import manage
from scripts.image_downloads import FLOCI_IMAGE, ensure_image


def main():
    manage.require_owner()
    if sys.platform == "win32":
        # Recheck immediately before introducing a container, not only in plans.
        class MemoryStatus(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                (key, ctypes.c_ulonglong) for key in ("total", "available", "page_total", "page_available", "virtual_total", "virtual_available", "extended")]
        status = MemoryStatus()
        status.length = ctypes.sizeof(status)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            raise OSError("Cannot measure available host memory")
        vm_available = int(next(line.split()[1] for line in manage.run(
            ["docker", "exec", "cloudops-control-plane", "cat", "/proc/meminfo"], quiet=True).splitlines() if line.startswith("MemAvailable:")))/1024
        (ROOT/"evidence/phase9-deployment-resource-gate.json").write_text(json.dumps({
            "availableMiB":round(status.available/1024**2,1), "requiredMiB":384,
            "sharedVmAvailableMiB":round(vm_available,1), "requiredVmMiB":512, "emulatorLimitMiB":64,
            "method":"Windows GlobalMemoryStatusEx; avoids spawning another PowerShell runtime"},indent=2)+"\n")
        if status.available < 384*1024**2 or vm_available < 512:
            raise RuntimeError("Insufficient host/shared-VM headroom for capped optional emulator")
    ensure_image(FLOCI_IMAGE)
    # Docker's digest-only OCI export has no RepoTag for kind/CRI registration.
    # This private local alias is always made from the verified immutable source;
    # imagePullPolicy Never prevents any registry/tag fallback at runtime.
    manage.run(["docker", "tag", FLOCI_IMAGE, "cloudops-floci:2.6.0"])
    manage.run([manage.KIND, "load", "docker-image", "cloudops-floci:2.6.0", "--name", "cloudops"], timeout=240)
    manage.kube("apply", "-f", "infra/floci/resources.yaml")
    manage.kube("rollout", "status", "deployment/floci", "-n", "cloudops-services", "--timeout=120s", timeout=150)


if __name__ == "__main__":
    main()
