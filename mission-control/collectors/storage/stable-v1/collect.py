#!/usr/bin/python3
"""Unified read-only storage telemetry collector."""

import argparse
import math
import os
import signal
import sys
import time

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import storage_common as sc
import normalize_io as nio
import normalize_capacity as nc
import normalize_topology as nt
import normalize_smart as ns
import collect_directories as nd


BASE = Path(__file__).resolve().parent

INTERVALS = {
    "io": 2,
    "capacity": 30,
    "topology": 60,
    "smart": 60,
    "directories": 300
}

OUTPUT_INTERVAL = 2
MAX_IO_GAP_SECONDS = 10

STOP = False


def stop_handler(signum, frame):
    global STOP
    STOP = True


def collect_io(previous=None):
    raw, duration, code = sc.run_json([
        str(BASE / "storage-io-probe-v2")
    ])

    current = nio.normalize_io(raw)

    if previous is not None:
        gap = (
            current["monotonic_timestamp_ns"] -
            previous["monotonic_timestamp_ns"]
        ) / 1e9

        if gap <= 0 or gap > MAX_IO_GAP_SECONDS:
            previous = None

    return nio.attach_intervals(previous, current)


def collect_capacity():
    raw, duration, code = sc.run_json([
        str(BASE / "storage-capacity-probe-v2")
    ])

    return nc.normalize_capacity(raw)


def physical_inventory():
    raw, duration = sc.run_plist([
        "/usr/sbin/diskutil",
        "list", "-plist", "physical"
    ])

    return raw


def collect_topology():
    physical = physical_inventory()

    apfs, duration = sc.run_plist([
        "/usr/sbin/diskutil",
        "apfs", "list", "-plist"
    ])

    return nt.normalize_topology(
        physical,
        apfs
    )


def collect_smart():
    physical = physical_inventory()

    identifiers = sc.require_list(
        physical.get("WholeDisks"),
        "WholeDisks"
    )

    devices = []
    collection_errors = []

    for device_id in identifiers:
        try:
            device_id = ns.normalize_device_id(
                device_id
            )

            info, duration = sc.run_plist([
                "/usr/sbin/diskutil",
                "info", "-plist", device_id
            ])

            if info.get("DeviceIdentifier") != device_id:
                raise sc.ValidationError(
                    "SMART device identity mismatch"
                )

            devices.append(info)

        except Exception as exc:
            collection_errors.append({
                "device_id": str(device_id),
                "error": str(exc)[:1024]
            })

    result = ns.normalize_smart(devices)

    result["expected_device_count"] = len(
        identifiers
    )

    result["collection_errors"] = collection_errors

    if collection_errors:
        result["complete"] = False

        result["status"] = (
            "partial" if devices
            else "unavailable"
        )

    return result


FUNCTIONS = {
    "io": collect_io,
    "capacity": collect_capacity,
    "topology": collect_topology,
    "smart": collect_smart,
    "directories": nd.collect_directories
}


def execute(name, previous=None):
    started = time.monotonic_ns()

    try:
        function = FUNCTIONS[name]

        result = (
            function(previous)
            if name == "io"
            else function()
        )

        if not isinstance(result, dict):
            raise sc.ValidationError(
                "Collector result must be a dictionary"
            )

        if result.get("status") not in (
            "ok", "partial", "unavailable"
        ):
            raise sc.ValidationError(
                "Unexpected collector status"
            )

        if type(result.get("complete")) is not bool:
            raise sc.ValidationError(
                "Invalid completeness flag"
            )

        sc.encode_json(result)

        return {
            "data": result,
            "error": None,
            "started_ns": started,
            "finished_ns": time.monotonic_ns()
        }

    except Exception as exc:
        return {
            "data": None,
            "error": (
                type(exc).__name__ + ": " + str(exc)
            )[:1024],
            "started_ns": started,
            "finished_ns": time.monotonic_ns()
        }


class CollectorState:

    def __init__(self, name):
        self.name = name
        self.interval = INTERVALS[name]
        self.next_due_ns = 0
        self.future = None

        self.data = None
        self.sample_ns = None
        self.last_attempt_ns = None
        self.last_duration_ms = None
        self.last_error = None

        self.sequence = 0
        self.attempts = 0
        self.failures = 0

        self.previous_io = None

    def accept(self, result):
        self.attempts += 1

        self.last_attempt_ns = result[
            "finished_ns"
        ]

        self.last_duration_ms = (
            result["finished_ns"] -
            result["started_ns"]
        ) / 1e6

        self.last_error = result["error"]

        if result["error"] is not None:
            self.failures += 1

            if self.name == "io":
                self.previous_io = None

            return

        self.data = result["data"]
        self.sample_ns = result["finished_ns"]
        self.sequence += 1

        if self.name == "io":
            self.previous_io = (
                self.data
                if self.data["complete"]
                else None
            )

    def poll(self, executor, now_ns):
        if self.future is not None:
            if self.future.done():
                self.accept(
                    self.future.result()
                )

                self.future = None

        if (
            self.future is None and
            now_ns >= self.next_due_ns
        ):
            self.next_due_ns = (
                now_ns + self.interval * 10**9
            )

            self.future = executor.submit(
                execute,
                self.name,
                self.previous_io
            )

    def snapshot(self, now_ns):
        age = (
            max(0, now_ns - self.sample_ns) / 1e9
            if self.sample_ns is not None
            else None
        )

        stale = (
            age is None or
            age > self.interval * 2 or
            self.last_error is not None
        )

        if self.data is None:
            status = "unavailable"

        elif stale:
            status = "stale"

        else:
            status = self.data["status"]

        return {
            "status": status,
            "complete": (
                status == "ok" and
                self.data is not None and
                self.data["complete"]
            ),
            "stale": stale,
            "age_seconds": age,
            "poll_interval_seconds": self.interval,
            "collection_in_progress":
                self.future is not None,
            "sample_sequence": self.sequence,
            "attempt_count": self.attempts,
            "failure_count": self.failures,
            "last_attempt_monotonic_ns":
                self.last_attempt_ns,
            "last_collection_ms":
                self.last_duration_ms,
            "last_error": self.last_error,
            "data": self.data
        }


def build_snapshot(states, sequence):
    now = time.monotonic_ns()

    sections = {
        name: state.snapshot(now)
        for name, state in states.items()
    }

    complete = all(
        section["complete"]
        for section in sections.values()
    )

    available = sum(
        section["data"] is not None and
        section["status"] != "unavailable"
        for section in sections.values()
    )

    status = (
        "ok" if complete
        else "partial" if available
        else "unavailable"
    )

    return {
        "schema_version": sc.SCHEMA_VERSION,
        "collector": "storage",
        "source": "darwin_unified_storage",
        "timestamp": sc.utc_timestamp(),
        "monotonic_timestamp_ns": now,
        "sequence": sequence,
        "status": status,
        "complete": complete,
        "output_interval_seconds": OUTPUT_INTERVAL,
        "section_count": len(sections),
        "available_section_count": available,
        "sections": sections
    }


def emit(record):
    print(
        sc.encode_json(record),
        flush=True
    )


def run_once():
    states = {
        name: CollectorState(name)
        for name in FUNCTIONS
    }

    with ThreadPoolExecutor(
        max_workers=len(states)
    ) as executor:

        futures = {
            name: executor.submit(execute, name)
            for name in states
        }

        for name, future in futures.items():
            states[name].accept(
                future.result()
            )

    record = build_snapshot(states, 1)
    emit(record)

    return (
        1 if record["status"] == "unavailable"
        else 0
    )


def run_stream(samples):
    states = {
        name: CollectorState(name)
        for name in FUNCTIONS
    }

    sequence = 0
    next_output_ns = time.monotonic_ns()

    with ThreadPoolExecutor(
        max_workers=len(states)
    ) as executor:

        while not STOP:
            now = time.monotonic_ns()

            for state in states.values():
                state.poll(executor, now)

            if now >= next_output_ns:
                sequence += 1

                emit(
                    build_snapshot(
                        states,
                        sequence
                    )
                )

                if samples and sequence >= samples:
                    break

                next_output_ns = (
                    now + OUTPUT_INTERVAL * 10**9
                )

            time.sleep(0.05)

    return 0


def main():
    if os.geteuid() == 0:
        print(
            "Root execution refused",
            file=sys.stderr
        )
        return 1

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--stream",
        action="store_true"
    )

    parser.add_argument(
        "--samples",
        type=int,
        default=0
    )

    args = parser.parse_args()

    if args.samples < 0:
        parser.error("samples must be non-negative")

    if args.samples and not args.stream:
        parser.error("--samples requires --stream")

    signal.signal(signal.SIGTERM, stop_handler)
    signal.signal(signal.SIGINT, stop_handler)

    try:
        if args.stream:
            return run_stream(args.samples)

        return run_once()

    except BrokenPipeError:
        return 1


if __name__ == "__main__":
    sys.exit(main())
