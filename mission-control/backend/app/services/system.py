import functools
import json
import platform
import socket
import subprocess
import time
from datetime import datetime, timezone

import psutil


@functools.lru_cache(maxsize=1)
def mac_identity():
    """Friendly machine name and chip, e.g. "Mac Studio" / "Apple M5 Max".
    Read once (system_profiler is slow); empty strings off macOS."""
    name = chip = ""
    try:
        out = subprocess.run(["/usr/sbin/system_profiler", "-json", "SPHardwareDataType"],
                             capture_output=True, text=True, timeout=10).stdout
        hw = (json.loads(out).get("SPHardwareDataType") or [{}])[0]
        name = hw.get("machine_name") or ""
        chip = hw.get("chip_type") or hw.get("cpu_type") or ""
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    if not chip:
        try:
            chip = subprocess.run(["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"],
                                  capture_output=True, text=True, timeout=3).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            chip = ""
    return name, chip


def system_info():
    name, chip = mac_identity()
    return {
        "machine_name": name or platform.node() or "This Mac",
        "chip": chip or platform.machine(),
        "hostname": socket.gethostname(),
        "platform": platform.system(),
        "os_version": platform.mac_ver()[0],
        "architecture": platform.machine(),
        "logical_cpus": psutil.cpu_count(),
        "physical_cpus": psutil.cpu_count(logical=False),
        "memory_total_bytes": psutil.virtual_memory().total,
        "boot_time": psutil.boot_time(),
        "uptime_seconds": max(0, time.time() - psutil.boot_time()),
    }


def system_snapshot():
    memory = psutil.virtual_memory()
    swap = psutil.swap_memory()
    disk = psutil.disk_usage("/System/Volumes/Data")

    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "cpu": {
            "utilization_percent": psutil.cpu_percent(interval=0.1),
            "load_average": list(psutil.getloadavg()),
        },
        "memory": {
            "total_bytes": memory.total,
            "available_bytes": memory.available,
            "used_bytes": memory.used,
            "utilization_percent": memory.percent,
            "swap_total_bytes": swap.total,
            "swap_used_bytes": swap.used,
        },
        "storage": {
            "total_bytes": disk.total,
            "used_bytes": disk.used,
            "free_bytes": disk.free,
            "utilization_percent": disk.percent,
        },
    }
