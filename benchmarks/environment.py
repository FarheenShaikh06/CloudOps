"""Low-overhead host resource observations; no global settings changes."""
import ctypes
from datetime import datetime,timezone
import importlib.metadata
import os
import shutil


def observe(root):
    data={'observed_at':datetime.now(timezone.utc).isoformat(),'disk_free_bytes':shutil.disk_usage(root).free,
        'versions':{name:importlib.metadata.version(name) for name in ('locust','matplotlib','httpx','boto3')}}
    if os.name=='nt':
        class Memory(ctypes.Structure):
            _fields_=[('length',ctypes.c_ulong),('load',ctypes.c_ulong)]+[(k,ctypes.c_ulonglong) for k in ('total','available','page_total','page_available','virtual_total','virtual_available','extended')]
        value=Memory();value.length=ctypes.sizeof(value)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(value)):raise ctypes.WinError()
        data.update(host_available_bytes=value.available,host_total_bytes=value.total)
    else:
        import psutil
        memory=psutil.virtual_memory();data.update(host_available_bytes=memory.available,host_total_bytes=memory.total)
    return data


def matched_worker_placement(pods):
    """Check the measured two-replica topology used by the primary matrix."""
    return len(pods) == 2 and {pod.get("node") for pod in pods} == {
        "cloudops-worker", "cloudops-worker2",
    }
