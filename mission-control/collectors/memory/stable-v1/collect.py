#!/usr/bin/env python3

import json
import math
import os
import subprocess
import sys
import time

from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent

MEMORY_READER = BASE / "memory-reader"
PROCESS_READER = BASE / "process-memory-probe"

COMMAND_TIMEOUT = 2.0
SCHEMA_VERSION = 1

PRESSURE_LEVELS = {
    1: "normal",
    2: "warning",
    4: "critical"
}


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def run_json(command, allow_partial=False):
    result = subprocess.run(
        [str(item) for item in command],
        capture_output=True,
        text=True,
        timeout=COMMAND_TIMEOUT
    )

    if result.returncode != 0:
        if not allow_partial or result.returncode != 1:
            raise RuntimeError(
                f"{command[0]} exited with "
                f"status {result.returncode}: "
                f"{result.stderr.strip()[:500]}"
            )

    record = json.loads(result.stdout)

    if not isinstance(record, dict):
        raise ValueError("Expected JSON object")

    return record


def unsigned(value, name):
    if type(value) is not int or value < 0:
        raise ValueError(f"Invalid unsigned integer: {name}")

    return value


def validate_fields(section, fields):
    if not isinstance(section, dict):
        raise ValueError("Invalid telemetry section")

    for field in fields:
        unsigned(section[field], field)


def validate_memory(record):
    if record.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("Unsupported memory schema")

    if record.get("collector") != "memory":
        raise ValueError("Unexpected memory collector")

    if record.get("status") != "ok":
        raise ValueError("Native memory collection failed")

    if record.get("complete") is not True:
        raise ValueError("Incomplete native memory record")

    physical = record["physical"]
    compression = record["compression"]
    swap = record["swap"]
    pressure = record["pressure"]
    counters = record["counters"]

    validate_fields(physical, (
        "total_bytes",
        "page_size_bytes",
        "free_bytes",
        "non_speculative_free_bytes",
        "active_bytes",
        "inactive_bytes",
        "wired_bytes",
        "speculative_bytes",
        "purgeable_bytes",
        "throttled_bytes",
        "file_backed_bytes",
        "anonymous_bytes"
    ))

    validate_fields(compression, (
        "physical_bytes",
        "uncompressed_bytes",
        "compressions_total",
        "decompressions_total"
    ))

    validate_fields(swap, (
        "total_bytes",
        "used_bytes",
        "available_bytes",
        "page_size_bytes"
    ))

    validate_fields(counters, (
        "pageins_total",
        "pageouts_total",
        "swapins_total",
        "swapouts_total",
        "faults_total",
        "cow_faults_total",
        "zero_fill_total",
        "reactivations_total",
        "purges_total"
    ))

    total = physical["total_bytes"]
    page_size = physical["page_size_bytes"]

    if total <= 0 or page_size <= 0:
        raise ValueError("Invalid physical memory capacity")

    if total % page_size:
        raise ValueError("Invalid physical memory alignment")

    for name, value in physical.items():
        if name == "page_size_bytes":
            continue

        if type(value) is not int:
            raise ValueError(f"Invalid physical field: {name}")

        if value < 0 or value > total:
            raise ValueError(f"Invalid physical range: {name}")

        if value % page_size:
            raise ValueError(f"Invalid page alignment: {name}")

    if physical["speculative_bytes"] > physical["free_bytes"]:
        raise ValueError("Invalid speculative memory accounting")

    if physical["non_speculative_free_bytes"] != (
        physical["free_bytes"]
        - physical["speculative_bytes"]
    ):
        raise ValueError("Invalid free memory calculation")

    if swap["used_bytes"] > swap["total_bytes"]:
        raise ValueError("Invalid swap capacity")

    if swap["used_bytes"] + swap["available_bytes"] != (
        swap["total_bytes"]
    ):
        raise ValueError("Invalid swap accounting")

    if type(swap["encrypted"]) is not bool:
        raise ValueError("Invalid swap encryption status")

    level = unsigned(pressure["raw_level"], "pressure level")

    expected = PRESSURE_LEVELS.get(level, "unknown")

    if pressure["status"] != expected:
        raise ValueError("Invalid memory pressure mapping")

    duration = record["collection_ms"]

    if (
        type(duration) not in (int, float)
        or not math.isfinite(duration)
        or duration < 0
    ):
        raise ValueError("Invalid native collection duration")


def discover_processes():
    result = subprocess.run(
        ["/bin/ps", "-axo", "pid=,ppid=,comm="],
        capture_output=True,
        text=True,
        timeout=COMMAND_TIMEOUT,
        check=True
    )

    processes = {}

    for line in result.stdout.splitlines():
        parts = line.strip().split(None, 2)

        if len(parts) != 3:
            continue

        pid_text, ppid_text, executable = parts

        if "/splash/" in executable:
            if executable.endswith("/engine/splash"):
                role = "splash_engine"
            else:
                role = "splash_api"

            service = "splash"

        elif "/open-webui/" in executable:
            role = "open_webui_process"
            service = "open_webui"

        else:
            continue

        pid = int(pid_text)

        processes[pid] = {
            "pid": pid,
            "ppid": int(ppid_text),
            "service": service,
            "role": role,
            "executable": executable
        }

    return processes


def collect_processes():
    discovered = discover_processes()

    if not discovered:
        return {
            "status": "unavailable",
            "complete": False,
            "requested_count": 0,
            "successful_count": 0,
            "processes": []
        }

    native = run_json(
        [PROCESS_READER] + sorted(discovered),
        allow_partial=True
    )

    if native.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("Unsupported process schema")

    if native.get("collector") != "process_memory_probe":
        raise ValueError("Unexpected process collector")

    records = native["processes"]

    if not isinstance(records, list):
        raise ValueError("Invalid process records")

    seen = set()
    successful = 0
    normalized = []

    for record in records:
        pid = unsigned(record["pid"], "pid")

        if pid not in discovered or pid in seen:
            raise ValueError("Unexpected or duplicate PID")

        seen.add(pid)

        if record.get("status") == "ok":
            validate_fields(record, (
                "resident_bytes",
                "physical_footprint_bytes",
                "wired_bytes",
                "lifetime_peak_footprint_bytes",
                "interval_peak_footprint_bytes",
                "pageins_total",
                "process_start_abstime",
                "disk_read_bytes_total",
                "disk_write_bytes_total"
            ))

            successful += 1

        elif record.get("status") != "error":
            raise ValueError("Invalid process status")

        normalized.append({
            **record,
            **discovered[pid]
        })

    if seen != set(discovered):
        raise ValueError("Missing process records")

    if native["requested_count"] != len(discovered):
        raise ValueError("Process request count mismatch")

    if native["successful_count"] != successful:
        raise ValueError("Process success count mismatch")

    complete = successful == len(discovered)

    if native["complete"] is not complete:
        raise ValueError("Process completeness mismatch")

    return {
        "status": (
            "ok" if complete
            else "partial" if successful
            else "unavailable"
        ),
        "complete": complete,
        "requested_count": len(discovered),
        "successful_count": successful,
        "collection_ms": native["collection_ms"],
        "processes": normalized
    }


def collect():
    started = time.monotonic()

    memory = run_json([MEMORY_READER])
    validate_memory(memory)

    physical = memory["physical"]
    compression = memory["compression"]

    total = physical["total_bytes"]

    accounted = sum(
        physical[name] for name in (
            "free_bytes",
            "active_bytes",
            "inactive_bytes",
            "wired_bytes",
            "throttled_bytes"
        )
    ) + compression["physical_bytes"]

    accounting = {
        "accounted_bytes": accounted,
        "difference_bytes": total - accounted,
        "coverage_percent": round(
            accounted / total * 100, 6
        )
    }

    try:
        processes = collect_processes()

    except Exception as exc:
        processes = {
            "status": "error",
            "complete": False,
            "error": f"{type(exc).__name__}: {exc}",
            "processes": []
        }

    complete = (
        processes["complete"]
        and memory["pressure"]["status"] != "unknown"
    )

    return {
        "schema_version": SCHEMA_VERSION,
        "collector": "memory",
        "source": "mach_vm_sysctl_proc_rusage",
        "timestamp": timestamp(),
        "status": "ok" if complete else "degraded",
        "complete": complete,
        "physical": physical,
        "compression": compression,
        "swap": memory["swap"],
        "pressure": memory["pressure"],
        "counters": memory["counters"],
        "accounting": accounting,
        "process_memory": processes,
        "native_collection_ms": memory["collection_ms"],
        "collection_ms": round(
            (time.monotonic() - started) * 1000, 6
        )
    }


def main():
    try:
        record = collect()

    except Exception as exc:
        record = {
            "schema_version": SCHEMA_VERSION,
            "collector": "memory",
            "timestamp": timestamp(),
            "status": "error",
            "complete": False,
            "error": f"{type(exc).__name__}: {exc}"
        }

    print(json.dumps(
        record,
        separators=(",", ":"),
        allow_nan=False
    ))

    return 1 if record["status"] == "error" else 0


if __name__ == "__main__":
    sys.exit(main())
