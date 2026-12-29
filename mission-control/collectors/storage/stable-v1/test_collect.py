#!/usr/bin/python3

import hashlib
import json
import math
import os
import statistics
import subprocess
import time

from pathlib import Path
from unittest.mock import patch

import collect as uc
import storage_common as sc

BASE = Path(__file__).resolve().parent

MODULES = (
    "storage_common.py",
    "normalize_io.py",
    "normalize_capacity.py",
    "normalize_topology.py",
    "normalize_smart.py",
    "collect_directories.py",
    "collect.py",
    "storage-io-probe-v2",
    "storage-capacity-probe-v2"
)

PASSED = 0


def check(name, condition):
    global PASSED

    if not condition:
        raise AssertionError(name)

    PASSED += 1
    print("PASS:", name)


def checksums():
    return {
        name: hashlib.sha256(
            (BASE / name).read_bytes()
        ).hexdigest()
        for name in MODULES
    }


def percentile(values, fraction):
    ordered = sorted(values)

    index = max(
        0,
        math.ceil(len(ordered) * fraction) - 1
    )

    return ordered[index]


def benchmark(name, values):
    if not values:
        print(name + ": unavailable")
        return

    print(name + " count:", len(values))
    print(name + " mean:", round(
        statistics.mean(values), 6
    ))
    print(name + " p95:", round(
        percentile(values, 0.95), 6
    ))
    print(name + " max:", round(
        max(values), 6
    ))


def fake_result(data=None, error=None):
    now = time.monotonic_ns()

    return {
        "data": data,
        "error": error,
        "started_ns": now - 1000000,
        "finished_ns": now
    }


def run_tests():
    print("=== Unified Storage Regression Tests ===")
    print("UID:", os.geteuid())

    check("Non-root execution", os.geteuid() != 0)

    before = checksums()

    check(
        "Unified collector source integrity",
        before["collect.py"] ==
        "d18078b31a920d341252c183c3a4a014fa"
        "2990bfbe7ddd8a4b5bb39479aa80d0"
    )

    print("\n=== Single Collection Benchmark ===")

    records = []
    durations = []

    for index in range(5):
        started = time.monotonic()

        process = subprocess.run(
            [
                "/usr/bin/python3",
                "-B", "-u",
                str(BASE / "collect.py")
            ],
            capture_output=True,
            text=True,
            timeout=180
        )

        durations.append(
            (time.monotonic() - started) * 1000
        )

        check(
            "Single sample exit " + str(index + 1),
            process.returncode == 0
        )

        record = json.loads(process.stdout)

        check(
            "Single sample complete " + str(index + 1),
            record["complete"] is True
        )

        check(
            "All five sections available",
            record["available_section_count"] == 5
        )

        records.append(record)

    benchmark("Single collection wall ms", durations)

    live = records[-1]

    print("\n=== Fault Isolation Tests ===")

    state = uc.CollectorState("io")

    state.accept(
        fake_result(
            data=live["sections"]["io"]["data"]
        )
    )

    check(
        "Initial I/O sample accepted",
        state.sequence == 1
    )

    check(
        "I/O baseline available",
        state.previous_io is not None
    )

    original = state.data

    state.accept(
        fake_result(error="Synthetic read failure")
    )

    snapshot = state.snapshot(
        time.monotonic_ns()
    )

    check(
        "Failed collection retains cached data",
        state.data is original
    )

    check(
        "Failed collection marked stale",
        snapshot["status"] == "stale"
    )

    check(
        "Stale sample not complete",
        snapshot["complete"] is False
    )

    check(
        "Failure counter increments",
        snapshot["failure_count"] == 1
    )

    check(
        "Failed sample does not advance sequence",
        state.sequence == 1
    )

    check(
        "I/O baseline reset after failure",
        state.previous_io is None
    )

    state.accept(
        fake_result(data=original)
    )

    snapshot = state.snapshot(
        time.monotonic_ns()
    )

    check(
        "Recovery restores OK status",
        snapshot["status"] == "ok"
    )

    check(
        "Recovery clears last error",
        snapshot["last_error"] is None
    )

    check(
        "Recovery advances sequence",
        snapshot["sample_sequence"] == 2
    )

    check(
        "Historical failure count preserved",
        snapshot["failure_count"] == 1
    )

    snapshot = state.snapshot(
        state.sample_ns + 5000000000
    )

    check(
        "Expired I/O sample marked stale",
        snapshot["stale"] is True
    )

    check(
        "Expired sample age correct",
        snapshot["age_seconds"] == 5
    )

    empty = uc.CollectorState("capacity")

    snapshot = empty.snapshot(
        time.monotonic_ns()
    )

    check(
        "Initial unavailable state",
        snapshot["status"] == "unavailable"
    )

    check(
        "Initial sample age unknown",
        snapshot["age_seconds"] is None
    )

    def failing():
        raise RuntimeError("Synthetic failure")

    with patch.dict(
        uc.FUNCTIONS,
        {"capacity": failing}
    ):
        result = uc.execute("capacity")

    check(
        "Worker exception isolated",
        result["data"] is None
    )

    check(
        "Worker error recorded",
        "Synthetic failure" in result["error"]
    )

    for label, invalid in (
        ("Non-dictionary", []),
        ("Invalid status", {
            "status": "invalid",
            "complete": True
        }),
        ("Invalid completeness", {
            "status": "ok",
            "complete": 1
        }),
        ("Non-finite JSON", {
            "status": "ok",
            "complete": True,
            "value": float("nan")
        })
    ):
        with patch.dict(
            uc.FUNCTIONS,
            {"capacity": lambda: invalid}
        ):
            result = uc.execute("capacity")

        check(
            label + " rejected",
            result["error"] is not None
        )

    print("\n=== Continuous Collection Test ===")
    print("Samples: 36")
    print("Expected duration: approximately 70 seconds")
    print("Running...")

    started = time.monotonic()

    process = subprocess.run(
        [
            "/usr/bin/python3",
            "-B", "-u",
            str(BASE / "collect.py"),
            "--stream",
            "--samples", "36"
        ],
        capture_output=True,
        text=True,
        timeout=180
    )

    elapsed = time.monotonic() - started

    if process.stderr:
        print("STDERR:", process.stderr)

    check(
        "Stream exits cleanly",
        process.returncode == 0
    )

    lines = process.stdout.splitlines()

    check("36 JSON Lines received", len(lines) == 36)

    stream = [
        json.loads(line)
        for line in lines
    ]

    check(
        "Output sequence continuous",
        [r["sequence"] for r in stream] ==
        list(range(1, 37))
    )

    check(
        "All envelopes valid",
        all(
            r["schema_version"] == 1 and
            r["collector"] == "storage" and
            r["section_count"] == 5
            for r in stream
        )
    )

    warm = stream[1:]

    check(
        "All post-startup snapshots complete",
        all(r["complete"] for r in warm)
    )

    check(
        "All post-startup sections fresh",
        all(
            not s["stale"]
            for r in warm
            for s in r["sections"].values()
        )
    )

    check(
        "No collection exceptions",
        all(
            s["failure_count"] == 0
            for r in stream
            for s in r["sections"].values()
        )
    )

    intervals = [
        (
            current["monotonic_timestamp_ns"] -
            previous["monotonic_timestamp_ns"]
        ) / 1e6
        for previous, current in zip(
            stream, stream[1:]
        )
    ]

    check(
        "Monotonic output timestamps",
        all(value > 0 for value in intervals)
    )

    check(
        "Output cadence within 1.8-2.5 seconds",
        all(
            1800 <= value <= 2500
            for value in intervals
        )
    )

    print("\n=== Independent Scheduler Validation ===")

    final = stream[-1]["sections"]

    expected_ranges = {
        "io": (33, 36),
        "capacity": (3, 3),
        "topology": (2, 2),
        "smart": (2, 2),
        "directories": (1, 1)
    }

    for name, limits in expected_ranges.items():
        section = final[name]
        count = section["sample_sequence"]

        print("\nSection:", name)
        print("Samples:", count)
        print("Attempts:", section["attempt_count"])
        print("Failures:", section["failure_count"])
        print("Age seconds:", section["age_seconds"])

        check(
            name + " independent cadence",
            limits[0] <= count <= limits[1]
        )

        sequences = [
            r["sections"][name]["sample_sequence"]
            for r in stream
        ]

        check(
            name + " sample sequence nondecreasing",
            all(
                b >= a
                for a, b in zip(
                    sequences, sequences[1:]
                )
            )
        )

        unique = {}

        for record in stream:
            item = record["sections"][name]
            seq = item["sample_sequence"]

            if seq and seq not in unique:
                unique[seq] = item

        check(
            name + " cached sample consistency",
            all(
                item["data"] ==
                unique[item["sample_sequence"]]["data"]
                for record in stream
                for item in [record["sections"][name]]
                if item["sample_sequence"]
            )
        )

        benchmark(
            name + " collection ms",
            [
                item["last_collection_ms"]
                for item in unique.values()
            ]
        )

    print("\n=== I/O Interval Diagnostics ===")

    seen = set()
    interval_count = 0
    interval_statuses = {}

    for record in warm:
        section = record["sections"]["io"]
        sequence = section["sample_sequence"]

        if sequence in seen:
            continue

        seen.add(sequence)

        for driver in section["data"]["drivers"]:
            interval = driver.get("interval")

            if not isinstance(interval, dict):
                continue

            interval_count += 1

            status = interval.get("status", "unknown")

            interval_statuses[status] = (
                interval_statuses.get(status, 0) + 1
            )

    check(
        "I/O interval records present",
        interval_count > 0
    )

    print("Interval records:", interval_count)
    print("Interval statuses:", interval_statuses)

    print("\n=== Stream Performance ===")

    sizes = [
        len(line.encode("utf-8")) + 1
        for line in lines
    ]

    benchmark("Output interval ms", intervals)
    benchmark("JSON payload bytes", sizes)

    daily_bytes = (
        statistics.mean(sizes) *
        86400 / uc.OUTPUT_INTERVAL
    )

    print("Elapsed seconds:", round(elapsed, 3))
    print(
        "Estimated raw stream MiB/day:",
        round(daily_bytes / 2**20, 3)
    )

    print("\n=== Final Source Integrity ===")

    check(
        "All nine existing files unchanged",
        checksums() == before
    )

    print("\n=== Final Summary ===")
    print("Passed checks:", PASSED)
    print("Failed checks: 0")
    print("Existing modules modified: 0")
    print("Services restarted: 0")
    print("Unified Storage Regression Tests: PASS")


if __name__ == "__main__":
    run_tests()
