"""Shared utilities for Mission Control storage telemetry."""

import json
import math
import plistlib
import subprocess
import time

from datetime import datetime, timezone


SCHEMA_VERSION = 1
UINT64_MAX = (1 << 64) - 1
UINT128_MAX = (1 << 128) - 1
MAX_OUTPUT_BYTES = 16 * 1024 * 1024
DEFAULT_TIMEOUT = 5.0


class StorageError(Exception):
    """Base storage collector error."""


class ValidationError(StorageError):
    """Invalid telemetry data."""


class CollectionError(StorageError):
    """Native collection failure."""


def utc_timestamp():
    return datetime.now(timezone.utc).isoformat().replace(
        "+00:00", "Z"
    )


def monotonic_ns():
    return time.monotonic_ns()


def elapsed_ms(started_ns):
    return (monotonic_ns() - started_ns) / 1e6


def require_dict(value, name):
    if not isinstance(value, dict):
        raise ValidationError(name + ": expected dictionary")
    return value


def require_list(value, name):
    if not isinstance(value, list):
        raise ValidationError(name + ": expected list")
    return value


def require_string(value, name, allow_empty=False):
    if type(value) is not str:
        raise ValidationError(name + ": expected string")

    if not allow_empty and not value.strip():
        raise ValidationError(name + ": empty string")

    return value


def require_bool(value, name):
    if type(value) is not bool:
        raise ValidationError(name + ": expected boolean")
    return value


def require_uint(value, name, maximum=UINT64_MAX):
    if type(value) is not int:
        raise ValidationError(name + ": expected integer")

    if value < 0 or value > maximum:
        raise ValidationError(name + ": integer out of range")

    return value


def require_number(value, name, minimum=0, maximum=None):
    if type(value) not in (int, float):
        raise ValidationError(name + ": expected number")

    try:
        finite = math.isfinite(value)
    except OverflowError:
        finite = False

    if not finite:
        raise ValidationError(name + ": non-finite number")

    if value < minimum:
        raise ValidationError(name + ": below minimum")

    if maximum is not None and value > maximum:
        raise ValidationError(name + ": above maximum")

    return value


def checked_multiply(left, right, name, maximum=UINT64_MAX):
    left = require_uint(left, name + ".left", maximum)
    right = require_uint(right, name + ".right", maximum)

    result = left * right

    if result > maximum:
        raise ValidationError(name + ": multiplication overflow")

    return result


def combine_uint128(low, high, name):
    low = require_uint(low, name + ".low")
    high = require_uint(high, name + ".high")

    return (high << 64) | low


def capacity_percent(used, total):
    used = require_uint(used, "used_bytes")
    total = require_uint(total, "total_bytes")

    if used > total:
        raise ValidationError("Used capacity exceeds total")

    if total == 0:
        return None

    return used / total * 100.0


def reject_json_constant(value):
    raise ValidationError("Invalid JSON constant: " + value)


def reject_duplicate_keys(pairs):
    result = {}

    for key, value in pairs:
        if key in result:
            raise ValidationError("Duplicate JSON key: " + key)
        result[key] = value

    return result


def run_command(command, timeout=DEFAULT_TIMEOUT,
                allowed_codes=(0,)):
    if not isinstance(command, (list, tuple)) or not command:
        raise ValidationError("Invalid command")

    if any(type(arg) is not str for arg in command):
        raise ValidationError("Invalid command argument")

    require_number(timeout, "timeout", minimum=0.001)

    started = monotonic_ns()

    try:
        result = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
            shell=False
        )
    except subprocess.TimeoutExpired as exc:
        raise CollectionError(
            "Command timeout: " + command[0]
        ) from exc
    except OSError as exc:
        raise CollectionError(
            "Command execution failed: " + command[0]
        ) from exc

    duration = elapsed_ms(started)

    if result.returncode not in allowed_codes:
        message = result.stderr[:2048].decode(
            "utf-8", errors="replace"
        ).strip()

        raise CollectionError(
            "{} exited {}: {}".format(
                command[0], result.returncode, message
            )
        )

    if len(result.stdout) > MAX_OUTPUT_BYTES:
        raise CollectionError("Command output exceeds limit")

    if not result.stdout:
        raise CollectionError("Command returned empty output")

    return result.stdout, duration, result.returncode


def run_json(command, timeout=DEFAULT_TIMEOUT,
             allowed_codes=(0,)):
    raw, duration, code = run_command(
        command, timeout, allowed_codes
    )

    try:
        record = json.loads(
            raw,
            parse_constant=reject_json_constant,
            object_pairs_hook=reject_duplicate_keys
        )
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise ValidationError("Invalid JSON output") from exc

    return require_dict(record, "JSON root"), duration, code


def run_plist(command, timeout=DEFAULT_TIMEOUT):
    raw, duration, _ = run_command(command, timeout)

    try:
        record = plistlib.loads(raw)
    except Exception as exc:
        raise ValidationError("Invalid plist output") from exc

    return require_dict(record, "Plist root"), duration


def encode_json(record):
    return json.dumps(
        record,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False
    )
