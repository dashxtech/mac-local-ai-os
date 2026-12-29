#!/usr/bin/env python3

import json
import math
import plistlib
import statistics
import sys
import time
from datetime import datetime, timezone


SCHEMA_VERSION = 1
# Any Apple Silicon Mac: the CPU layout (clusters, core count) is read from
# each sample instead of being fixed to one model.
MAX_CLUSTERS = 16
MAX_CORES = 256
RATIO_TOLERANCE = 0.001


def number(value, name, minimum=0, maximum=None):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < minimum
        or (maximum is not None and value > maximum)
    ):
        raise ValueError(f"Invalid numeric field: {name}")

    return float(value)


def ratio(value, name):
    return number(value, name, 0, 1)


def activity(item, name, has_down=True):
    idle = ratio(item["idle_ratio"], f"{name}.idle_ratio")

    down = (
        ratio(item["down_ratio"], f"{name}.down_ratio")
        if has_down else 0.0
    )

    active = 1 - idle - down

    if not -RATIO_TOLERANCE <= active <= 1 + RATIO_TOLERANCE:
        raise ValueError(f"Invalid activity ratio: {name}")

    residency = sum(
        ratio(state["used_ratio"], f"{name}.dvfm")
        for state in item["dvfm_states"]
    )

    if abs(active - residency) > RATIO_TOLERANCE:
        raise ValueError(f"DVFM activity mismatch: {name}")

    return {
        "active_percent": round(
            min(1, max(0, active)) * 100, 6
        ),
        "idle_percent": round(idle * 100, 6),
        "down_percent": round(down * 100, 6)
    }


def frequency_states(item, name):
    return [
        {
            "frequency_mhz": number(
                state["freq"], f"{name}.frequency"
            ),
            "active_percent": round(
                ratio(
                    state["used_ratio"],
                    f"{name}.used_ratio"
                ) * 100, 6
            )
        }
        for state in item["dvfm_states"]
    ]


def processor_clusters(data):
    processor = data.get("processor")

    if not isinstance(processor, dict):
        return []

    clusters = processor.get("clusters")

    return clusters if isinstance(clusters, list) else []


def normalize(data):
    started = time.perf_counter()

    model = data.get("hw_model")

    if not isinstance(model, str) or not model.strip():
        raise ValueError("Missing hardware model")

    if not processor_clusters(data):
        raise ValueError("Unsupported Mac: PowerMetrics reports no CPU clusters (Apple Silicon needed)")

    if data["is_delta"] is not True:
        raise ValueError("Expected delta sample")

    elapsed_ns = number(
        data["elapsed_ns"], "elapsed_ns", 1
    )

    seconds = elapsed_ns / 1e9

    timestamp = data["timestamp"]

    if not isinstance(timestamp, datetime):
        raise ValueError("Invalid sample timestamp")

    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)

    processor = data["processor"]
    gpu = data["gpu"]

    clusters = []
    all_cores = []
    core_ids = []
    cluster_names = []

    for cluster in processor["clusters"]:
        name = cluster["name"]
        cluster_names.append(name)

        cores = []

        for core in cluster["cpus"]:
            cpu_id = core["cpu"]

            if type(cpu_id) is not int:
                raise ValueError("Invalid CPU identifier")

            core_ids.append(cpu_id)

            metric = {
                "id": cpu_id,
                "frequency_mhz": round(
                    number(
                        core["freq_hz"],
                        f"cpu{cpu_id}.frequency"
                    ) / 1e6, 3
                ),
                **activity(core, f"cpu{cpu_id}")
            }

            cores.append(metric)
            all_cores.append(metric["active_percent"])

        if not cores:
            raise ValueError(f"Empty CPU cluster: {name}")

        clusters.append({
            "name": name,
            "core_count": len(cores),
            "frequency_mhz": round(
                number(
                    cluster["freq_hz"],
                    f"{name}.frequency"
                ) / 1e6, 3
            ),
            **activity(cluster, name),
            "mean_core_activity_percent": round(
                statistics.mean(
                    core["active_percent"]
                    for core in cores
                ), 6
            ),
            "frequency_states": frequency_states(
                cluster, name
            ),
            "cores": cores
        })

    if not 1 <= len(clusters) <= MAX_CLUSTERS:
        raise ValueError("Unexpected CPU cluster count")

    if len(set(cluster_names)) != len(cluster_names):
        raise ValueError("Duplicate CPU cluster name")

    if len(core_ids) > MAX_CORES or len(set(core_ids)) != len(core_ids) or min(core_ids) < 0:
        raise ValueError("Unexpected CPU topology")

    power = {}
    energy = {}

    # Some chips and macOS versions leave out the Neural Engine numbers.
    for component in ("cpu", "gpu", "ane"):
        power_mw = number(
            processor.get(f"{component}_power", 0),
            f"{component}_power"
        )

        energy_mj = number(
            processor.get(f"{component}_energy", 0),
            f"{component}_energy"
        )

        if not math.isclose(
            power_mw,
            energy_mj / seconds,
            rel_tol=0.01,
            abs_tol=0.01
        ):
            raise ValueError(
                f"Power and energy mismatch: {component}"
            )

        power[f"{component}_w"] = round(
            power_mw / 1000, 8
        )

        energy[f"{component}_j"] = round(
            energy_mj / 1000, 8
        )

    combined_mw = number(
        processor["combined_power"], "combined_power"
    )

    expected_mw = sum(
        processor.get(f"{component}_power", 0)
        for component in ("cpu", "gpu", "ane")
    )

    if not math.isclose(
        combined_mw,
        expected_mw,
        rel_tol=0.001,
        abs_tol=0.01
    ):
        raise ValueError("Combined power mismatch")

    power["combined_w"] = round(combined_mw / 1000, 8)

    energy["combined_j"] = round(
        sum(energy.values()), 8
    )

    thermal = data["thermal_pressure"]

    if not isinstance(thermal, str) or not thermal:
        raise ValueError("Invalid thermal pressure")

    return {
        "schema_version": SCHEMA_VERSION,
        "collector": "powermetrics",
        "source": "Apple PowerMetrics",
        "hardware_model": model,
        "os_build": str(data.get("kern_osversion") or ""),
        "timestamp": timestamp.astimezone(
            timezone.utc
        ).isoformat().replace("+00:00", "Z"),
        "status": "ok",
        "complete": True,
        "sample_interval_ms": round(elapsed_ns / 1e6, 3),
        "cpu": {
            "core_count": len(all_cores),
            "cluster_count": len(clusters),
            "active_percent": round(
                statistics.mean(all_cores), 6
            ),
            "clusters": clusters
        },
        "gpu": {
            "frequency_mhz": number(
                gpu["freq_hz"], "gpu.frequency"
            ),
            **activity(gpu, "gpu", has_down=False),
            "frequency_states": frequency_states(
                gpu, "gpu"
            )
        },
        "power": power,
        "energy": energy,
        "thermal_pressure": thermal,
        "normalization_ms": round(
            (time.perf_counter() - started) * 1000, 3
        )
    }


def normalize_frame(frame):
    return normalize(plistlib.loads(frame))


if __name__ == "__main__":
    try:
        raw = sys.stdin.buffer.read()

        frames = [
            frame.strip()
            for frame in raw.split(b"\x00")
            if frame.strip()
        ]

        if not frames:
            raise ValueError("No PowerMetrics samples")

        for frame in frames:
            print(json.dumps(
                normalize_frame(frame),
                allow_nan=False,
                separators=(",", ":")
            ))

    except Exception as exc:
        print(json.dumps({
            "schema_version": SCHEMA_VERSION,
            "collector": "powermetrics",
            "timestamp": datetime.now(
                timezone.utc
            ).isoformat(),
            "status": "error",
            "complete": False,
            "error": str(exc)
        }))
        sys.exit(1)
