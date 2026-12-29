#!/usr/bin/env python3

import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path
from datetime import datetime, timezone

BASE = Path(__file__).resolve().parent
# Other Mac models: the app passes a sensors file found on this Mac.
CONFIG = Path(os.environ.get("LOCAL_AI_SMC_CONFIG") or BASE / "sensors.json")
BINARY = BASE / "smc-reader"


def collect():
    started = time.perf_counter()

    with CONFIG.open() as f:
        config = json.load(f)

    keys = list(dict.fromkeys(
        key
        for group in config["groups"]
        for key in group["keys"]
    ))

    result = subprocess.run(
        [str(BINARY), "read", *keys],
        capture_output=True,
        text=True,
        check=True,
        timeout=config["timeout_seconds"]
    )

    raw = json.loads(result.stdout)

    readings = {
        item["key"]: item
        for item in raw["readings"]
    }

    metrics = {}

    for group in config["groups"]:
        values = {}
        unavailable = []

        for key in group["keys"]:
            item = readings.get(key, {})
            value = item.get("value")

            valid = (
                isinstance(value, (int, float))
                and not isinstance(value, bool)
                and math.isfinite(value)
            )

            if valid:
                if group["unit"] == "celsius":
                    valid = 0 < value <= 120
                elif group["unit"] == "rpm":
                    valid = 0 <= value <= 10000
                else:
                    valid = False

            if valid:
                values[key] = value
            else:
                unavailable.append(key)

        value = None

        if values:
            if group["aggregation"] == "max":
                value = max(values.values())
            elif group["aggregation"] == "single":
                value = next(iter(values.values()))
            else:
                raise ValueError("Unsupported aggregation")

        if not values:
            status = "unavailable"
        elif unavailable:
            status = "partial"
        else:
            status = "ok"

        metrics[group["id"]] = {
            "label": group["label"],
            "value": round(value, 2) if value is not None else None,
            "unit": group["unit"],
            "status": status,
            "confidence": group["confidence"],
            "aggregation": group["aggregation"],
            "sensor_count": len(group["keys"]),
            "available_count": len(values),
            "unavailable_keys": unavailable,
            "sensors": values
        }

    complete = (
        raw["complete"]
        and all(
            metric["status"] == "ok"
            for metric in metrics.values()
        )
    )

    return {
        "schema_version": config["schema_version"],
        "collector": "apple_smc",
        "source": raw["source"],
        "hardware_model": config["hardware_model"],
        "timestamp": raw["timestamp"],
        "status": "ok" if complete else "degraded",
        "complete": complete,
        "requested_count": len(keys),
        "read_count": raw["read_count"],
        "missing_keys": raw["missing_keys"],
        "metrics": metrics,
        "collection_ms": round(
            (time.perf_counter() - started) * 1000, 2
        )
    }


if __name__ == "__main__":
    try:
        print(json.dumps(
            collect(),
            indent=2,
            allow_nan=False
        ))
    except Exception as exc:
        print(json.dumps({
            "schema_version": 1,
            "collector": "apple_smc",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "status": "error",
            "complete": False,
            "error": str(exc),
            "metrics": {}
        }, indent=2))
        sys.exit(1)
