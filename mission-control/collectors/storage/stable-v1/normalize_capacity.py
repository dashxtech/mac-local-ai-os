"""Normalize native Darwin filesystem capacity telemetry."""

import math

from storage_common import (
    ValidationError,
    require_dict,
    require_list,
    require_string,
    require_bool,
    require_uint,
    require_number,
    capacity_percent
)


PSEUDO_FILESYSTEMS = {
    "devfs",
    "autofs",
    "fdesc",
    "procfs"
}


def normalize_fsid(value):
    value = require_list(value, "filesystem.fsid")

    if len(value) != 2:
        raise ValidationError("Invalid filesystem ID length")

    for item in value:
        if type(item) is not int:
            raise ValidationError("Invalid filesystem ID type")

        if not -(2 ** 31) <= item < 2 ** 31:
            raise ValidationError("Filesystem ID out of range")

    return value.copy()


def normalize_filesystem(raw):
    raw = require_dict(raw, "filesystem")

    status = require_string(
        raw.get("status"), "filesystem.status"
    )

    if status != "ok":
        raise ValidationError(
            "Native filesystem status: " + status
        )

    device = require_string(
        raw.get("device"), "filesystem.device"
    )

    mount_point = require_string(
        raw.get("mount_point"), "filesystem.mount_point"
    )

    filesystem_type = require_string(
        raw.get("filesystem_type"),
        "filesystem.filesystem_type"
    )

    fsid = normalize_fsid(raw.get("filesystem_id"))

    total = require_uint(
        raw.get("total_bytes"), "filesystem.total_bytes"
    )

    free = require_uint(
        raw.get("free_bytes"), "filesystem.free_bytes"
    )

    available = require_uint(
        raw.get("available_bytes"),
        "filesystem.available_bytes"
    )

    used = require_uint(
        raw.get("used_bytes"), "filesystem.used_bytes"
    )

    if free > total:
        raise ValidationError(
            "Free capacity exceeds total capacity"
        )

    if available > free:
        raise ValidationError(
            "Available capacity exceeds free capacity"
        )

    if used != total - free:
        raise ValidationError(
            "Used capacity accounting mismatch"
        )

    percent = capacity_percent(used, total)

    native_percent = require_number(
        raw.get("used_percent"),
        "filesystem.used_percent",
        minimum=0,
        maximum=100
    )

    if percent is not None:
        if not math.isclose(
            percent,
            native_percent,
            rel_tol=1e-9,
            abs_tol=1e-9
        ):
            raise ValidationError(
                "Native capacity percentage mismatch"
            )

    read_only = require_bool(
        raw.get("read_only"), "filesystem.read_only"
    )

    local = require_bool(
        raw.get("local"), "filesystem.local"
    )

    pseudo = filesystem_type in PSEUDO_FILESYSTEMS

    if pseudo:
        category = "pseudo"
    elif not local:
        category = "network"
    elif filesystem_type == "apfs":
        category = "apfs"
    else:
        category = "local"

    return {
        "device": device,
        "mount_point": mount_point,
        "filesystem_type": filesystem_type,
        "fsid": fsid,
        "category": category,
        "read_only": read_only,
        "local": local,
        "pseudo_filesystem": pseudo,
        "shared_capacity": filesystem_type == "apfs",
        "capacity_alert_eligible": (
            not pseudo
            and not read_only
            and local
            and total > 0
        ),
        "total_bytes": total,
        "free_bytes": free,
        "available_bytes": available,
        "used_bytes": used,
        "reserved_bytes": free - available,
        "used_percent": percent,
        "available_percent": (
            available / total * 100.0
            if total else None
        ),
        "status": "ok",
        "complete": True
    }


def error_record(raw, error):
    raw = raw if isinstance(raw, dict) else {}

    result = {}

    for key in (
        "device",
        "mount_point",
        "filesystem_type",
        "path"
    ):
        value = raw.get("requested_path" if key == "path" else key)
        result[key] = value if type(value) is str else None

    result.update({
        "status": "error",
        "complete": False,
        "error": str(error),
        "total_bytes": None,
        "free_bytes": None,
        "available_bytes": None,
        "used_bytes": None,
        "used_percent": None,
        "capacity_alert_eligible": False
    })

    return result


def normalize_capacity(raw):
    raw = require_dict(raw, "capacity")

    if require_uint(
        raw.get("schema_version"), "schema"
    ) != 1:
        raise ValidationError(
            "Unsupported capacity schema"
        )

    if require_uint(
        raw.get("reader_version"), "reader"
    ) != 2:
        raise ValidationError(
            "Unsupported capacity reader"
        )

    if raw.get("collector") != "storage_capacity_probe":
        raise ValidationError(
            "Unexpected capacity collector"
        )

    if raw.get("source") != "Darwin_statfs_getmntinfo":
        raise ValidationError(
            "Unexpected capacity source"
        )

    native_status = require_string(
        raw.get("status"), "capacity.status"
    )

    if native_status not in ("ok", "partial"):
        raise ValidationError(
            "Unknown native capacity status"
        )

    native_complete = require_bool(
        raw.get("complete"), "capacity.complete"
    )

    timestamp = require_uint(
        raw.get("monotonic_timestamp_ns"),
        "capacity.monotonic_timestamp_ns"
    )

    if timestamp == 0:
        raise ValidationError(
            "Invalid monotonic timestamp"
        )

    collection_ms = require_number(
        raw.get("collection_ms"),
        "capacity.collection_ms"
    )

    native_filesystems = require_list(
        raw.get("filesystems"),
        "capacity.filesystems"
    )

    native_paths = require_list(
        raw.get("selected_paths"),
        "capacity.selected_paths"
    )

    errors = []
    filesystems = []
    selected_paths = []
    seen_mounts = set()
    seen_paths = set()

    reported_count = require_uint(
        raw.get("filesystem_count"),
        "capacity.filesystem_count"
    )

    if reported_count != len(native_filesystems):
        errors.append(
            "Native filesystem count mismatch"
        )

    for item in native_filesystems:
        try:
            fs = normalize_filesystem(item)

            mount = fs["mount_point"]

            if mount in seen_mounts:
                raise ValidationError(
                    "Duplicate mount point: " + mount
                )

            seen_mounts.add(mount)
            filesystems.append(fs)

        except ValidationError as exc:
            filesystems.append(error_record(item, exc))
            errors.append(str(exc))

    for item in native_paths:
        try:
            item = require_dict(item, "selected_path")

            selected_path = require_string(
                item.get("requested_path"), "selected_path.path"
            )

            if selected_path in seen_paths:
                raise ValidationError(
                    "Duplicate selected path: " + selected_path
                )

            seen_paths.add(selected_path)

            fs = normalize_filesystem(item)
            fs["path"] = selected_path
            selected_paths.append(fs)

        except ValidationError as exc:
            selected_paths.append(error_record(item, exc))
            errors.append(str(exc))

    valid_filesystems = [
        item for item in filesystems
        if item["complete"]
    ]

    valid_paths = [
        item for item in selected_paths
        if item["complete"]
    ]

    if not valid_filesystems:
        errors.append("No valid filesystems")

    if not valid_paths:
        errors.append("No valid selected paths")

    complete = (
        native_complete
        and native_status == "ok"
        and not errors
        and bool(valid_filesystems)
        and bool(valid_paths)
    )

    return {
        "schema_version": 1,
        "collector": "storage_capacity",
        "source": "Darwin_statfs_getmntinfo",
        "reader_version": 2,
        "timestamp": require_string(
            raw.get("timestamp"), "capacity.timestamp"
        ),
        "monotonic_timestamp_ns": timestamp,
        "status": (
            "ok" if complete
            else "partial" if valid_filesystems or valid_paths
            else "unavailable"
        ),
        "complete": complete,
        "filesystem_count": len(filesystems),
        "valid_filesystem_count": len(valid_filesystems),
        "selected_path_count": len(selected_paths),
        "valid_selected_path_count": len(valid_paths),
        "pseudo_filesystem_count": sum(
            item["pseudo_filesystem"]
            for item in valid_filesystems
        ),
        "apfs_filesystem_count": sum(
            item["filesystem_type"] == "apfs"
            for item in valid_filesystems
        ),
        "filesystems": filesystems,
        "selected_paths": selected_paths,
        "capacity_aggregation": {
            "filesystem_totals_summed": False,
            "physical_capacity_source": "disk_inventory",
            "apfs_capacity_source": "apfs_topology"
        },
        "errors": errors,
        "native_collection_ms": collection_ms
    }
