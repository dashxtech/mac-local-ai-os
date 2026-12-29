"""Normalize native IOKit storage counters and interval metrics."""

import math

from storage_common import (
    ValidationError,
    require_dict,
    require_list,
    require_string,
    require_bool,
    require_uint,
    require_number
)


COUNTER_MAP = {
    "Bytes (Read)": "read_bytes",
    "Bytes (Write)": "write_bytes",
    "Operations (Read)": "read_operations",
    "Operations (Write)": "write_operations",
    "Errors (Read)": "read_errors",
    "Errors (Write)": "write_errors",
    "Retries (Read)": "read_retries",
    "Retries (Write)": "write_retries",
    "Total Time (Read)": "read_total_time_ns",
    "Total Time (Write)": "write_total_time_ns",
    "Latency Time (Read)": "read_latency_time_ns",
    "Latency Time (Write)": "write_latency_time_ns"
}

COUNTER_NAMES = tuple(COUNTER_MAP.values())


def positive_uint(value, name):
    value = require_uint(value, name)

    if value == 0:
        raise ValidationError(name + ": must be positive")

    return value


def optional_string(value, name):
    if value is None:
        return None

    return require_string(value, name, allow_empty=True)


def normalize_media(raw):
    raw = require_dict(raw, "media")

    return {
        "bsd_name": require_string(
            raw.get("bsd_name"), "media.bsd_name"
        ),
        "registry_id": positive_uint(
            raw.get("registry_id"), "media.registry_id"
        ),
        "size_bytes": positive_uint(
            raw.get("size_bytes"), "media.size_bytes"
        ),
        "removable": require_bool(
            raw.get("removable"), "media.removable"
        ),
        "ejectable": require_bool(
            raw.get("ejectable"), "media.ejectable"
        )
    }


def normalize_driver(raw):
    raw = require_dict(raw, "driver")

    driver_id = positive_uint(
        raw.get("driver_registry_id"),
        "driver.registry_id"
    )

    timestamp = positive_uint(
        raw.get("monotonic_timestamp_ns"),
        "driver.monotonic_timestamp_ns"
    )

    native_status = require_string(
        raw.get("status"), "driver.status"
    )

    native_complete = require_bool(
        raw.get("complete"), "driver.complete"
    )

    if native_status not in ("ok", "partial"):
        raise ValidationError("Unknown driver status")

    errors = [
        require_string(item, "driver.error")
        for item in require_list(
            raw.get("errors"), "driver.errors"
        )
    ]

    media = []
    media_ids = set()
    media_names = set()

    for item in require_list(
        raw.get("whole_media"), "driver.whole_media"
    ):
        try:
            normalized = normalize_media(item)

            if (
                normalized["registry_id"] in media_ids
                or normalized["bsd_name"] in media_names
            ):
                raise ValidationError("Duplicate media identity")

            media_ids.add(normalized["registry_id"])
            media_names.add(normalized["bsd_name"])
            media.append(normalized)

        except ValidationError as exc:
            errors.append(str(exc))

    statistics = require_dict(
        raw.get("statistics"), "driver.statistics"
    )

    counters = {}
    invalid_counters = []
    missing_counters = []

    for native_name, normalized_name in COUNTER_MAP.items():
        value = statistics.get(native_name)

        if value is None:
            counters[normalized_name] = None
            missing_counters.append(normalized_name)
            continue

        try:
            counters[normalized_name] = require_uint(
                value, normalized_name
            )

        except ValidationError:
            counters[normalized_name] = None
            invalid_counters.append(normalized_name)

    native_missing = require_list(
        raw.get("missing_counters"),
        "driver.missing_counters"
    )

    native_invalid = require_list(
        raw.get("invalid_counters"),
        "driver.invalid_counters"
    )

    for native_name in native_invalid:
        if native_name not in COUNTER_MAP:
            errors.append("Unknown native invalid counter")
            continue

        name = COUNTER_MAP[native_name]
        counters[name] = None

        if name in missing_counters:
            missing_counters.remove(name)

        if name not in invalid_counters:
            invalid_counters.append(name)

    for native_name in native_missing:
        if native_name not in COUNTER_MAP:
            errors.append("Unknown native missing counter")
            continue

        name = COUNTER_MAP[native_name]
        counters[name] = None

        if (
            name not in missing_counters
            and name not in invalid_counters
        ):
            missing_counters.append(name)

    valid_count = sum(
        value is not None for value in counters.values()
    )

    reported_count = require_uint(
        raw.get("valid_counter_count"),
        "driver.valid_counter_count",
        maximum=len(COUNTER_MAP)
    )

    if reported_count != valid_count:
        errors.append("Native valid counter count mismatch")

    complete = (
        native_complete
        and native_status == "ok"
        and not errors
        and not missing_counters
        and not invalid_counters
        and valid_count == len(COUNTER_MAP)
    )

    return {
        "driver_registry_id": driver_id,
        "monotonic_timestamp_ns": timestamp,
        "product_name": optional_string(
            raw.get("product_name"), "driver.product_name"
        ),
        "vendor_name": optional_string(
            raw.get("vendor_name"), "driver.vendor_name"
        ),
        "device_class": optional_string(
            raw.get("device_class"), "driver.device_class"
        ),
        "physical_interconnect": optional_string(
            raw.get("physical_interconnect"),
            "driver.physical_interconnect"
        ),
        "physical_interconnect_location": optional_string(
            raw.get("physical_interconnect_location"),
            "driver.physical_interconnect_location"
        ),
        "media_present": bool(media),
        "whole_media": media,
        "counters": counters,
        "valid_counter_count": valid_count,
        "missing_counters": missing_counters,
        "invalid_counters": invalid_counters,
        "errors": errors,
        "status": "ok" if complete else "partial",
        "complete": complete
    }


def normalize_io(raw):
    raw = require_dict(raw, "io")

    if require_uint(raw.get("schema_version"), "schema") != 1:
        raise ValidationError("Unsupported I/O schema")

    if require_uint(raw.get("reader_version"), "reader") != 2:
        raise ValidationError("Unsupported I/O reader")

    if raw.get("collector") != "storage_io_probe":
        raise ValidationError("Unexpected I/O collector")

    if raw.get("source") != "IOKit_IOBlockStorageDriver":
        raise ValidationError("Unexpected I/O source")

    native_status = require_string(
        raw.get("status"), "io.status"
    )

    if native_status not in ("ok", "partial"):
        raise ValidationError("Unknown I/O status")

    native_complete = require_bool(
        raw.get("complete"), "io.complete"
    )

    iterator_valid = require_bool(
        raw.get("iterator_valid"), "io.iterator_valid"
    )

    timestamp = positive_uint(
        raw.get("monotonic_timestamp_ns"),
        "io.monotonic_timestamp_ns"
    )

    collection_ms = require_number(
        raw.get("collection_ms"), "io.collection_ms"
    )

    native_drivers = require_list(
        raw.get("drivers"), "io.drivers"
    )

    reported_count = require_uint(
        raw.get("driver_count"), "io.driver_count"
    )

    errors = []
    drivers = []
    seen = set()
    seen_media_ids = set()
    seen_media_names = set()

    if reported_count != len(native_drivers):
        errors.append("Native driver count mismatch")

    if not iterator_valid:
        errors.append("Native iterator invalid")

    for item in native_drivers:
        try:
            driver = normalize_driver(item)
            identity = driver["driver_registry_id"]

            if identity in seen:
                raise ValidationError("Duplicate driver identity")

            if driver["monotonic_timestamp_ns"] > timestamp:
                raise ValidationError("Driver timestamp exceeds sample")

            for media in driver["whole_media"]:
                if (
                    media["registry_id"] in seen_media_ids
                    or media["bsd_name"] in seen_media_names
                ):
                    raise ValidationError("Duplicate media across drivers")

            seen.add(identity)

            for media in driver["whole_media"]:
                seen_media_ids.add(media["registry_id"])
                seen_media_names.add(media["bsd_name"])

            drivers.append(driver)

        except ValidationError as exc:
            errors.append(str(exc))

    partial_count = sum(
        not driver["complete"] for driver in drivers
    )

    if not drivers:
        errors.append("No valid storage drivers")

    complete = (
        native_complete
        and native_status == "ok"
        and iterator_valid
        and not errors
        and partial_count == 0
        and len(drivers) == len(native_drivers)
    )

    return {
        "schema_version": 1,
        "collector": "storage_io",
        "source": "IOKit_IOBlockStorageDriver",
        "reader_version": 2,
        "timestamp": require_string(
            raw.get("timestamp"), "io.timestamp"
        ),
        "monotonic_timestamp_ns": timestamp,
        "status": (
            "ok" if complete
            else "partial" if drivers
            else "unavailable"
        ),
        "complete": complete,
        "iterator_valid": iterator_valid,
        "driver_count": len(drivers),
        "partial_driver_count": partial_count,
        "media_count": sum(
            len(driver["whole_media"])
            for driver in drivers
        ),
        "drivers": drivers,
        "errors": errors,
        "native_collection_ms": collection_ms
    }


def driver_identity(driver):
    media = tuple(sorted(
        (
            item["registry_id"],
            item["bsd_name"],
            item["size_bytes"]
        )
        for item in driver["whole_media"]
    ))

    return driver["driver_registry_id"], media


def empty_interval(status, reason):
    return {
        "status": status,
        "reason": reason,
        "elapsed_seconds": None,
        "deltas": None,
        "read_bytes_per_second": None,
        "write_bytes_per_second": None,
        "read_iops": None,
        "write_iops": None,
        "read_errors_per_second": None,
        "write_errors_per_second": None,
        "read_retries_per_second": None,
        "write_retries_per_second": None,
        "average_read_duration_ms": None,
        "average_write_duration_ms": None
    }


def calculate_interval(previous, current):
    if not current["complete"]:
        return empty_interval(
            "unavailable", "incomplete_current_sample"
        )

    if not current["media_present"]:
        return empty_interval(
            "unavailable", "no_media"
        )

    if previous is None:
        return empty_interval(
            "warming_up", "first_sample"
        )

    if not previous["complete"]:
        return empty_interval(
            "warming_up", "incomplete_previous_sample"
        )

    if driver_identity(previous) != driver_identity(current):
        return empty_interval(
            "reset", "device_identity_changed"
        )

    elapsed_ns = (
        current["monotonic_timestamp_ns"]
        - previous["monotonic_timestamp_ns"]
    )

    if elapsed_ns <= 0:
        return empty_interval(
            "reset", "invalid_time_interval"
        )

    elapsed = elapsed_ns / 1e9

    deltas = {}

    for name in COUNTER_NAMES:
        old = previous["counters"][name]
        new = current["counters"][name]

        if old is None or new is None:
            return empty_interval(
                "unavailable", "missing_counter"
            )

        if new < old:
            return empty_interval(
                "reset", "counter_regression:" + name
            )

        deltas[name] = new - old

    read_ops = deltas["read_operations"]
    write_ops = deltas["write_operations"]

    return {
        "status": "ok",
        "reason": None,
        "elapsed_seconds": elapsed,
        "deltas": deltas,
        "read_bytes_per_second":
            deltas["read_bytes"] / elapsed,
        "write_bytes_per_second":
            deltas["write_bytes"] / elapsed,
        "read_iops": read_ops / elapsed,
        "write_iops": write_ops / elapsed,
        "read_errors_per_second":
            deltas["read_errors"] / elapsed,
        "write_errors_per_second":
            deltas["write_errors"] / elapsed,
        "read_retries_per_second":
            deltas["read_retries"] / elapsed,
        "write_retries_per_second":
            deltas["write_retries"] / elapsed,
        "average_read_duration_ms": (
            deltas["read_total_time_ns"] / read_ops / 1e6
            if read_ops else None
        ),
        "average_write_duration_ms": (
            deltas["write_total_time_ns"] / write_ops / 1e6
            if write_ops else None
        )
    }


def attach_intervals(previous, current):
    previous_drivers = {}

    if previous is not None and previous["complete"]:
        previous_drivers = {
            driver["driver_registry_id"]: driver
            for driver in previous["drivers"]
        }

    result = dict(current)
    result["drivers"] = []

    for driver in current["drivers"]:
        item = dict(driver)

        if not current["iterator_valid"]:
            item["interval"] = empty_interval(
                "unavailable", "invalid_iterator"
            )
        else:
            item["interval"] = calculate_interval(
                previous_drivers.get(
                    driver["driver_registry_id"]
                ),
                driver
            )

        result["drivers"].append(item)

    return result
