"""Freeze tested Python 3.12 dependencies for Windows development and Linux runtime.

Run in the repository venv after a deliberate dependency update, then run tests
and rebuild the container. Locks are version pins, not wheel integrity hashes.
"""

from importlib.metadata import distribution
from pathlib import Path

from packaging.markers import default_environment
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[1]


def closure(roots):
    found = {}
    pending = list(roots)
    environments = [default_environment(), {**default_environment(), "os_name": "posix",
                                            "sys_platform": "linux", "platform_system": "Linux"}]
    while pending:
        name = canonicalize_name(pending.pop())
        if name in found:
            continue
        package = distribution(name)
        found[name] = package.version
        for text in package.requires or []:
            required = Requirement(text)
            if required.marker is None or any(required.marker.evaluate({**env, "extra": ""}) for env in environments):
                pending.append(required.name)
    return "# Tested Python 3.12 dependency versions; regenerate with scripts/lock_dependencies.py\n" + "".join(
        f"{name}=={version}\n" for name, version in sorted(found.items()))


if __name__ == "__main__":
    runtime = ["fastapi", "uvicorn", "prometheus-client"]
    (ROOT / "requirements.lock.txt").write_text(closure(runtime))
    (ROOT / "requirements-dev.lock.txt").write_text(closure(runtime + ["httpx", "pytest", "PyYAML", "boto3"]), encoding="utf-8")
