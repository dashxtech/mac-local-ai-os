"""Read-only SMART and provisional NVMe normalization."""

import re

from storage_common import (
    SCHEMA_VERSION,
    ValidationError,
    require_dict,
    require_string,
    require_bool,
    require_uint,
    combine_uint128,
    utc_timestamp,
    monotonic_ns,
    elapsed_ms
)


SMART_KEY = (
    "SMARTDeviceSpecificKeysMayVaryNotGuaranteed"
)

NVME_DATA_UNIT_BYTES = 512000

DEVICE_PATTERN = re.compile(r"disk[0-9]+")

COUNTER_MAP = {
    "CONTROLLER_BUSY_TIME":
        "controller_busy_minutes",
    "DATA_UNITS_READ":
        "data_units_read",
    "DATA_UNITS_WRITTEN":
        "data_units_written",
    "HOST_READ_COMMANDS":
        "host_read_commands",
    "HOST_WRITE_COMMANDS":
        "host_write_commands",
    "MEDIA_ERRORS":
        "media_errors",
    "NUM_ERROR_INFO_LOG_ENTRIES":
        "error_log_entries",
    "POWER_CYCLES":
        "power_cycles",
    "POWER_ON_HOURS":
        "power_on_hours",
    "UNSAFE_SHUTDOWNS":
        "unsafe_shutdowns"
}

SCALAR_MAP = {
    "AVAILABLE_SPARE":
        ("available_spare_percent", 100),

    "AVAILABLE_SPARE_THRESHOLD":
        ("available_spare_threshold_percent", 100),

    "PERCENTAGE_USED":
        ("percentage_used", 255),

    "TEMPERATURE":
        ("temperature_raw", 65535),

    "CRITICAL_WARNING":
        ("critical_warning_raw", 255),

    "WARNING_TEMP_TIME":
        ("warning_temperature_minutes", 2 ** 32 - 1),

    "CRITICAL_COMP_TIME":
        ("critical_temperature_minutes", 2 ** 32 - 1)
}

CORE_SCALARS = {
    "AVAILABLE_SPARE",
    "AVAILABLE_SPARE_THRESHOLD",
    "PERCENTAGE_USED",
    "TEMPERATURE"
}


def normalize_device_id(value):
    value = require_string(
        value,
        "DeviceIdentifier"
    )

    if DEVICE_PATTERN.fullmatch(value) is None:
        raise ValidationError(
            "Invalid whole disk identifier"
        )

    return value


def normalize_smart_status(value):
    if value is None:
        return "unknown"

    if type(value) is not str:
        raise ValidationError(
            "SMARTStatus: expected string"
        )

    normalized = value.strip().lower()

    if normalized == "verified":
        return "verified"

    if normalized == "failing":
        return "failing"

    if normalized in (
        "not supported",
        "unsupported"
    ):
        return "unsupported"

    return "unknown"


def normalize_metadata(raw):
    device_id = normalize_device_id(
        raw.get("DeviceIdentifier")
    )

    device_node = require_string(
        raw.get("DeviceNode"),
        "DeviceNode"
    )

    if device_node != "/dev/" + device_id:
        raise ValidationError(
            "Device node identity mismatch"
        )

    whole = require_bool(
        raw.get("WholeDisk"),
        "WholeDisk"
    )

    if not whole:
        raise ValidationError(
            "SMART requires whole disk"
        )

    size = require_uint(
        raw.get("Size"),
        "Size"
    )

    if size == 0:
        raise ValidationError(
            "Physical disk size is zero"
        )

    total_size = raw.get("TotalSize")

    if total_size is not None:
        total_size = require_uint(
            total_size,
            "TotalSize"
        )

        if total_size != size:
            raise ValidationError(
                "Physical size mismatch"
            )

    metadata = {
        "device_id": device_id,
        "device_node": device_node,
        "size_bytes": size,
        "whole_disk": True
    }

    for native, output in (
        ("MediaName", "model"),
        ("BusProtocol", "bus_protocol")
    ):
        value = raw.get(native)

        if value is not None:
            value = require_string(
                value,
                native
            )

        metadata[output] = value

    for native, output in (
        ("Internal", "internal"),
        ("SolidState", "solid_state"),
        ("Removable", "removable"),
        ("Ejectable", "ejectable")
    ):
        value = raw.get(native)

        if value is not None:
            value = require_bool(
                value,
                native
            )

        metadata[output] = value

    return metadata


def preserve_raw_fields(raw):
    preserved = {}

    for key, value in raw.items():
        if type(key) is not str:
            continue

        if type(value) is int:
            preserved[key] = str(value)

        elif type(value) in (str, bool):
            preserved[key] = value

        elif value is None:
            preserved[key] = None

        elif type(value) is bytes:
            preserved[key] = {
                "encoding": "hex",
                "value": value.hex()
            }

        else:
            preserved[key] = {
                "unsupported_type":
                    type(value).__name__
            }

    return preserved


def normalize_counter(raw, name):
    low_key = name + "_0"
    high_key = name + "_1"

    if low_key not in raw and high_key not in raw:
        return None

    if low_key not in raw or high_key not in raw:
        raise ValidationError(
            name + ": incomplete counter pair"
        )

    low = require_uint(
        raw[low_key],
        low_key
    )

    high = require_uint(
        raw[high_key],
        high_key
    )

    combined = combine_uint128(
        low,
        high,
        name
    )

    return {
        "word_0_decimal": str(low),
        "word_1_decimal": str(high),
        "value_decimal": str(combined),
        "word_order": "word_0_low_word_1_high",
        "interpretation": "provisional"
    }


def decode_critical_warning(value):
    if value is None:
        return None

    return {
        "available_spare_below_threshold":
            bool(value & 0x01),

        "temperature_threshold":
            bool(value & 0x02),

        "reliability_degraded":
            bool(value & 0x04),

        "media_read_only":
            bool(value & 0x08),

        "volatile_memory_backup_failed":
            bool(value & 0x10),

        "persistent_memory_region_warning":
            bool(value & 0x20),

        "unknown_bits":
            value & 0xC0
    }


def normalize_smart_device(raw):
    raw = require_dict(
        raw,
        "SMART device"
    )

    metadata = normalize_metadata(raw)

    errors = []
    missing = []
    missing_optional = []

    status_raw = raw.get("SMARTStatus")

    try:
        health = normalize_smart_status(
            status_raw
        )

    except ValidationError as exc:
        health = "unknown"
        errors.append(str(exc))

    detail = raw.get(SMART_KEY)

    detail_available = isinstance(
        detail,
        dict
    ) and bool(detail)

    if detail is not None and not isinstance(
        detail,
        dict
    ):
        errors.append(
            "SMART detail is not a dictionary"
        )

    if not isinstance(detail, dict):
        detail = {}

    counters = {}
    metrics = {}

    for native, output in COUNTER_MAP.items():
        counters[output] = None
        metrics[output] = None

        try:
            counter = normalize_counter(
                detail,
                native
            )

            if counter is None:
                missing.append(native)
                continue

            counters[output] = counter

            metrics[output] = counter[
                "value_decimal"
            ]

        except ValidationError as exc:
            errors.append(str(exc))

    for native, contract in SCALAR_MAP.items():
        output, maximum = contract

        metrics[output] = None

        if native not in detail:
            if native in CORE_SCALARS:
                missing.append(native)
            else:
                missing_optional.append(native)

            continue

        try:
            metrics[output] = require_uint(
                detail[native],
                native,
                maximum=maximum
            )

        except ValidationError as exc:
            errors.append(str(exc))

    metrics["temperature_celsius_estimated"] = None

    temperature = metrics["temperature_raw"]

    if temperature is not None:
        if temperature == 0:
            errors.append(
                "TEMPERATURE: zero or unavailable"
            )

        else:
            celsius = temperature - 273.15

            if -40 <= celsius <= 150:
                metrics[
                    "temperature_celsius_estimated"
                ] = round(celsius, 2)

            else:
                errors.append(
                    "TEMPERATURE: outside "
                    "configured plausibility range"
                )

    for counter_key, output in (
        (
            "data_units_read",
            "host_read_bytes_estimated_decimal"
        ),
        (
            "data_units_written",
            "host_written_bytes_estimated_decimal"
        )
    ):
        value = metrics[counter_key]

        metrics[output] = (
            str(
                int(value) * NVME_DATA_UNIT_BYTES
            )
            if value is not None
            else None
        )

    metrics["critical_warning_flags"] = (
        decode_critical_warning(
            metrics["critical_warning_raw"]
        )
    )

    metrics["spare_below_threshold"] = None

    spare = metrics[
        "available_spare_percent"
    ]

    threshold = metrics[
        "available_spare_threshold_percent"
    ]

    if spare is not None and threshold is not None:
        metrics["spare_below_threshold"] = (
            spare < threshold
        )

    metrics["rated_endurance_reached"] = None

    wear = metrics["percentage_used"]

    if wear is not None:
        metrics["rated_endurance_reached"] = (
            wear >= 100
        )

    if not detail_available:
        status = (
            "partial"
            if errors
            else "unavailable"
        )

    elif errors or missing:
        status = "partial"

    else:
        status = "ok"

    return {
        **metadata,

        "status": status,
        "complete": status == "ok",

        "smart_status_raw": (
            status_raw
            if type(status_raw) is str
            else None
        ),

        "smart_health": health,

        "smart_detail_available":
            detail_available,

        "metrics": metrics,
        "counters": counters,

        "raw_smart_fields":
            preserve_raw_fields(detail),

        "missing_fields": missing,

        "missing_optional_fields":
            missing_optional,

        "errors": errors,

        "interpretation": {
            "profile":
                "apple_diskutil_nvme_provisional",

            "apple_word_order_verified": False,

            "nvme_unit_mapping_verified": False,

            "data_unit_bytes":
                NVME_DATA_UNIT_BYTES,

            "temperature_assumed_unit":
                "kelvin",

            "temperature_plausibility_min_c":
                -40,

            "temperature_plausibility_max_c":
                150,

            "counter_encoding":
                "decimal_string",

            "critical_warning_decoding":
                "provisional",

            "host_bytes_are_nand_bytes":
                False,

            "automatic_alerts_enabled":
                False
        }
    }


def error_device(raw, error):
    device_id = None

    if isinstance(raw, dict):
        value = raw.get(
            "DeviceIdentifier"
        )

        if type(value) is str:
            device_id = value

    return {
        "device_id": device_id,
        "status": "error",
        "complete": False,
        "smart_health": "unknown",
        "smart_detail_available": False,
        "metrics": {},
        "counters": {},
        "raw_smart_fields": {},
        "missing_fields": [],
        "missing_optional_fields": [],
        "errors": [str(error)]
    }


def normalize_smart(raw_devices):
    started = monotonic_ns()

    if not isinstance(raw_devices, list):
        raise ValidationError(
            "SMART inventory: expected list"
        )

    devices = []
    seen = set()
    errors = []

    for raw in raw_devices:
        try:
            device = normalize_smart_device(
                raw
            )

            device_id = device["device_id"]

            if device_id in seen:
                raise ValidationError(
                    "Duplicate SMART device: "
                    + device_id
                )

            seen.add(device_id)

        except ValidationError as exc:
            device = error_device(
                raw,
                exc
            )

        devices.append(device)

        for error in device["errors"]:
            errors.append({
                "device_id":
                    device["device_id"],
                "error": error
            })

    valid = sum(
        device["status"] != "error"
        for device in devices
    )

    complete = sum(
        device["complete"] is True
        for device in devices
    )

    available = sum(
        device["smart_detail_available"]
        is True
        for device in devices
    )

    if not devices or not valid:
        status = "unavailable"

    elif complete == len(devices):
        status = "ok"

    elif not available and not errors:
        status = "unavailable"

    else:
        status = "partial"

    return {
        "schema_version": SCHEMA_VERSION,
        "collector": "storage_smart",
        "source": "diskutil_info_plist",
        "timestamp": utc_timestamp(),
        "monotonic_timestamp_ns":
            monotonic_ns(),

        "status": status,
        "complete": status == "ok",

        "device_count": len(devices),
        "valid_device_count": valid,
        "complete_device_count": complete,
        "smart_available_device_count":
            available,

        "devices": devices,
        "errors": errors,

        "normalization_ms":
            elapsed_ms(started)
    }
