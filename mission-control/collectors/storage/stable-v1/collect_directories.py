"""Read-only directory allocation accounting."""

import os
import stat
from pathlib import Path

from storage_common import (
    SCHEMA_VERSION,
    CollectionError,
    ValidationError,
    require_uint,
    run_command,
    utc_timestamp,
    monotonic_ns,
    elapsed_ms
)

POLL_INTERVAL_SECONDS = 300
SCAN_TIMEOUT_SECONDS = 15


def directory_specs(home=None):
    home = Path.home() if home is None else Path(home)

    return (
        ("huggingface", home / ".cache/huggingface", None),
        ("huggingface_hub", home / ".cache/huggingface/hub",
         "huggingface"),
        ("local_ai", home / ".local/share/local-ai", None),
        ("open_webui", home / ".local/share/local-ai/open-webui",
         "local_ai"),
        ("open_webui_data",
         home / ".local/share/local-ai/open-webui/data",
         "open_webui"),
        ("backups", home / ".local/share/local-ai/backups",
         "local_ai"),
        ("mission_control",
         home / ".local/share/local-ai/mission-control",
         "local_ai"),
        ("configuration", home / ".config/local-ai", None),
        ("logs", home / "Library/Logs/LocalAI", None)
    )


def parse_du(raw):
    if type(raw) is not bytes:
        raise ValidationError("du output must be bytes")

    lines = raw.splitlines()

    if len(lines) != 1:
        raise ValidationError("Unexpected du output")

    fields = lines[0].split(b"\t", 1)

    if len(fields) != 2 or not fields[0].isdigit():
        raise ValidationError("Invalid du output")

    kib = require_uint(
        int(fields[0]),
        "allocated_kib"
    )

    return require_uint(
        kib * 1024,
        "allocated_bytes"
    )


def scan_directory(key, directory, parent):
    started = monotonic_ns()
    directory = Path(directory)

    record = {
        "id": key,
        "path": str(directory),
        "parent_id": parent,
        "aggregation_root": parent is None,
        "allocated_bytes": None,
        "status": "unknown",
        "error": None
    }

    try:
        info = directory.lstat()

        if stat.S_ISLNK(info.st_mode):
            raise ValidationError(
                "Root symlink not followed"
            )

        if not stat.S_ISDIR(info.st_mode):
            raise ValidationError(
                "Expected directory"
            )

        raw, duration, code = run_command(
            [
                "/usr/bin/du",
                "-skx",
                str(directory)
            ],
            timeout=SCAN_TIMEOUT_SECONDS
        )

        record["allocated_bytes"] = parse_du(raw)
        record["status"] = "ok"

    except FileNotFoundError:
        record["status"] = "missing"

    except (
        OSError,
        CollectionError,
        ValidationError
    ) as exc:
        record["status"] = "error"
        record["error"] = str(exc)

    record["collection_ms"] = elapsed_ms(started)

    return record


def summarize(records):
    roots = [
        record for record in records
        if record["aggregation_root"]
    ]

    valid_roots = [
        record for record in roots
        if record["status"] == "ok"
    ]

    valid = sum(
        record["status"] == "ok"
        for record in records
    )

    missing = sum(
        record["status"] == "missing"
        for record in records
    )

    errors = sum(
        record["status"] == "error"
        for record in records
    )

    if not valid:
        status = "unavailable"

    elif missing or errors:
        status = "partial"

    else:
        status = "ok"

    return {
        "status": status,
        "complete": status == "ok",
        "directory_count": len(records),
        "valid_directory_count": valid,
        "missing_directory_count": missing,
        "error_directory_count": errors,
        "aggregation_root_count": len(roots),
        "valid_aggregation_root_count": len(valid_roots),
        "observed_root_allocated_bytes": (
            sum(
                record["allocated_bytes"]
                for record in valid_roots
            )
            if valid_roots else None
        ),
        "all_roots_measured": (
            bool(roots) and
            len(valid_roots) == len(roots)
        )
    }


def collect_directories(home=None):
    started = monotonic_ns()

    records = [
        scan_directory(key, directory, parent)
        for key, directory, parent
        in directory_specs(home)
    ]

    return {
        "schema_version": SCHEMA_VERSION,
        "collector": "storage_directories",
        "source": "darwin_du_skx",
        "timestamp": utc_timestamp(),
        "monotonic_timestamp_ns": monotonic_ns(),
        **summarize(records),
        "directories": records,
        "accounting": {
            "measurement": "allocated_bytes",
            "nested_directories_summed": False,
            "unique_physical_blocks": False,
            "cross_root_hardlinks_deduplicated": False,
            "apfs_clones_deduplicated": False,
            "root_symlinks_followed": False,
            "cross_filesystem_traversal": False,
            "atomic_snapshot": False
        },
        "poll_interval_seconds": POLL_INTERVAL_SECONDS,
        "collection_ms": elapsed_ms(started)
    }
