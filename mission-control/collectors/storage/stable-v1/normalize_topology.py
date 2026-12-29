"""Physical disk and APFS topology normalization."""

import re
import uuid

from storage_common import (
    SCHEMA_VERSION,
    ValidationError,
    require_dict,
    require_list,
    require_string,
    require_bool,
    require_uint,
    capacity_percent,
    utc_timestamp,
    monotonic_ns,
    elapsed_ms
)


DEVICE_PATTERN = re.compile(
    r"disk[0-9]+(?:s[0-9]+)*"
)


def device_identifier(value, name):
    value = require_string(value, name)

    if DEVICE_PATTERN.fullmatch(value) is None:
        raise ValidationError(
            name + ": invalid disk identifier"
        )

    return value


def normalize_uuid(value, name):
    value = require_string(value, name)

    try:
        return str(uuid.UUID(value)).upper()
    except ValueError:
        raise ValidationError(
            name + ": invalid UUID"
        )


def optional_uuid(value, name):
    if value is None:
        return None

    return normalize_uuid(value, name)


def optional_string(value, name):
    if value is None:
        return None

    if type(value) is not str:
        raise ValidationError(
            name + ": expected string"
        )

    return value


def optional_bool(value, name):
    if value is None:
        return None

    return require_bool(value, name)


def positive_size(value, name):
    value = require_uint(value, name)

    if value == 0:
        raise ValidationError(
            name + ": zero capacity"
        )

    return value


def unique_add(seen, value, name):
    if value in seen:
        raise ValidationError(
            name + ": duplicate " + str(value)
        )

    seen.add(value)


def normalize_partition(raw, parent):
    raw = require_dict(raw, "partition")

    return {
        "device_id": device_identifier(
            raw.get("DeviceIdentifier"),
            "partition.DeviceIdentifier"
        ),
        "parent_disk": parent,
        "size_bytes": positive_size(
            raw.get("Size"),
            "partition.Size"
        ),
        "uuid": optional_uuid(
            raw.get("DiskUUID"),
            "partition.DiskUUID"
        ),
        "content": optional_string(
            raw.get("Content"),
            "partition.Content"
        )
    }


def normalize_physical_disk(raw):
    raw = require_dict(raw, "physical disk")

    disk_id = device_identifier(
        raw.get("DeviceIdentifier"),
        "disk.DeviceIdentifier"
    )

    size = positive_size(
        raw.get("Size"),
        "disk.Size"
    )

    partitions = []
    seen = set()

    for item in require_list(
        raw.get("Partitions", []),
        "disk.Partitions"
    ):
        partition = normalize_partition(
            item,
            disk_id
        )

        unique_add(
            seen,
            partition["device_id"],
            "partition identity"
        )

        if partition["device_id"] == disk_id:
            raise ValidationError(
                "partition equals parent disk"
            )

        partitions.append(partition)

    partition_bytes = sum(
        item["size_bytes"]
        for item in partitions
    )

    if partition_bytes > size:
        raise ValidationError(
            "partition sizes exceed physical disk"
        )

    return {
        "device_id": disk_id,
        "device_node": "/dev/" + disk_id,
        "size_bytes": size,
        "partition_scheme": optional_string(
            raw.get("Content"),
            "disk.Content"
        ),
        "partition_count": len(partitions),
        "partition_bytes": partition_bytes,
        "unaccounted_partition_bytes":
            size - partition_bytes,
        "partitions": partitions
    }


def normalize_physical_inventory(raw):
    raw = require_dict(
        raw,
        "physical inventory"
    )

    whole_disks = set()

    for value in require_list(
        raw.get("WholeDisks"),
        "WholeDisks"
    ):
        disk_id = device_identifier(
            value,
            "WholeDisks item"
        )

        unique_add(
            whole_disks,
            disk_id,
            "whole disk identity"
        )

    disks = []
    disk_ids = set()
    partition_ids = set()
    partition_uuids = set()

    for item in require_list(
        raw.get("AllDisksAndPartitions"),
        "AllDisksAndPartitions"
    ):
        disk = normalize_physical_disk(item)

        unique_add(
            disk_ids,
            disk["device_id"],
            "physical disk identity"
        )

        for partition in disk["partitions"]:
            unique_add(
                partition_ids,
                partition["device_id"],
                "global partition identity"
            )

            if partition["uuid"] is not None:
                unique_add(
                    partition_uuids,
                    partition["uuid"],
                    "global partition UUID"
                )

        disks.append(disk)

    if disk_ids != whole_disks:
        raise ValidationError(
            "physical whole disk inventory mismatch"
        )

    if disk_ids.intersection(partition_ids):
        raise ValidationError(
            "disk and partition identity collision"
        )

    return disks


def normalize_physical_store(raw):
    raw = require_dict(raw, "physical store")

    return {
        "device_id": device_identifier(
            raw.get("DeviceIdentifier"),
            "store.DeviceIdentifier"
        ),
        "uuid": optional_uuid(
            raw.get("DiskUUID"),
            "store.DiskUUID"
        ),
        "size_bytes": positive_size(
            raw.get("Size"),
            "store.Size"
        )
    }


def normalize_volume(raw, container_id):
    raw = require_dict(raw, "APFS volume")

    roles = []

    for role in require_list(
        raw.get("Roles", []),
        "volume.Roles"
    ):
        roles.append(
            require_string(
                role,
                "volume role"
            )
        )

    if len(roles) != len(set(roles)):
        raise ValidationError(
            "duplicate APFS volume roles"
        )

    quota = require_uint(
        raw.get("CapacityQuota", 0),
        "volume.CapacityQuota"
    )

    reserve = require_uint(
        raw.get("CapacityReserve", 0),
        "volume.CapacityReserve"
    )

    used = require_uint(
        raw.get("CapacityInUse"),
        "volume.CapacityInUse"
    )

    return {
        "device_id": device_identifier(
            raw.get("DeviceIdentifier"),
            "volume.DeviceIdentifier"
        ),
        "uuid": normalize_uuid(
            raw.get("APFSVolumeUUID"),
            "volume.APFSVolumeUUID"
        ),
        "container_id": container_id,
        "name": optional_string(
            raw.get("Name"),
            "volume.Name"
        ),
        "roles": roles,
        "capacity_in_use_bytes": used,
        "quota_bytes": quota if quota else None,
        "reserve_bytes": reserve,
        "encryption": optional_bool(
            raw.get("Encryption"),
            "volume.Encryption"
        ),
        "filevault": optional_bool(
            raw.get("FileVault"),
            "volume.FileVault"
        ),
        "locked": optional_bool(
            raw.get("Locked"),
            "volume.Locked"
        ),
        "crypto_migration": optional_bool(
            raw.get("CryptoMigrationOn"),
            "volume.CryptoMigrationOn"
        )
    }


def normalize_container(raw):
    raw = require_dict(raw, "APFS container")

    container_id = device_identifier(
        raw.get("ContainerReference"),
        "container.ContainerReference"
    )

    total = positive_size(
        raw.get("CapacityCeiling"),
        "container.CapacityCeiling"
    )

    free = require_uint(
        raw.get("CapacityFree"),
        "container.CapacityFree"
    )

    if free > total:
        raise ValidationError(
            "APFS free capacity exceeds total"
        )

    used = total - free

    stores = []
    store_ids = set()

    for item in require_list(
        raw.get("PhysicalStores"),
        "container.PhysicalStores"
    ):
        store = normalize_physical_store(item)

        unique_add(
            store_ids,
            store["device_id"],
            "container physical store"
        )

        stores.append(store)

    if not stores:
        raise ValidationError(
            "APFS container has no physical stores"
        )

    designated = raw.get(
        "DesignatedPhysicalStore"
    )

    if designated is not None:
        designated = device_identifier(
            designated,
            "container.DesignatedPhysicalStore"
        )

        if designated not in store_ids:
            raise ValidationError(
                "designated physical store not found"
            )

    volumes = []
    volume_ids = set()
    volume_uuids = set()

    for item in require_list(
        raw.get("Volumes"),
        "container.Volumes"
    ):
        volume = normalize_volume(
            item,
            container_id
        )

        unique_add(
            volume_ids,
            volume["device_id"],
            "container volume identity"
        )

        unique_add(
            volume_uuids,
            volume["uuid"],
            "container volume UUID"
        )

        volumes.append(volume)

    return {
        "device_id": container_id,
        "uuid": normalize_uuid(
            raw.get("APFSContainerUUID"),
            "container.APFSContainerUUID"
        ),
        "total_bytes": total,
        "free_bytes": free,
        "used_bytes": used,
        "used_percent": capacity_percent(
            used,
            total
        ),
        "designated_physical_store": designated,
        "physical_store_count": len(stores),
        "physical_stores": stores,
        "volume_count": len(volumes),
        "volumes": volumes,
        "shared_capacity": True
    }


def normalize_apfs_inventory(raw):
    raw = require_dict(raw, "APFS inventory")

    containers = []
    container_ids = set()
    container_uuids = set()
    store_ids = set()
    volume_ids = set()
    volume_uuids = set()

    for item in require_list(
        raw.get("Containers"),
        "Containers"
    ):
        container = normalize_container(item)

        unique_add(
            container_ids,
            container["device_id"],
            "global container identity"
        )

        unique_add(
            container_uuids,
            container["uuid"],
            "global container UUID"
        )

        for store in container["physical_stores"]:
            unique_add(
                store_ids,
                store["device_id"],
                "global physical store identity"
            )

        for volume in container["volumes"]:
            unique_add(
                volume_ids,
                volume["device_id"],
                "global volume identity"
            )

            unique_add(
                volume_uuids,
                volume["uuid"],
                "global volume UUID"
            )

        containers.append(container)

    if container_ids.intersection(volume_ids):
        raise ValidationError(
            "container and volume identity collision"
        )

    return containers


def link_physical_stores(disks, containers):
    physical_index = {}

    for disk in disks:
        physical_index[disk["device_id"]] = {
            "parent_disk": disk["device_id"],
            "size_bytes": disk["size_bytes"],
            "uuid": None,
            "kind": "whole_disk"
        }

        for partition in disk["partitions"]:
            physical_index[
                partition["device_id"]
            ] = {
                "parent_disk": disk["device_id"],
                "size_bytes": partition["size_bytes"],
                "uuid": partition["uuid"],
                "kind": "partition"
            }

    errors = []

    for container in containers:
        parent_disks = set()
        complete = True

        for store in container["physical_stores"]:
            store_id = store["device_id"]

            physical = physical_index.get(
                store_id
            )

            store["parent_disk"] = None
            store["physical_kind"] = None
            store["mapping_status"] = "unresolved"

            if physical is None:
                errors.append(
                    store_id + ": physical store not found"
                )

                complete = False
                continue

            if (
                store["size_bytes"]
                != physical["size_bytes"]
            ):
                errors.append(
                    store_id + ": physical size mismatch"
                )

                complete = False
                continue

            if (
                store["uuid"] is not None
                and physical["uuid"] is not None
                and store["uuid"] != physical["uuid"]
            ):
                errors.append(
                    store_id + ": physical UUID mismatch"
                )

                complete = False
                continue

            store["parent_disk"] = physical[
                "parent_disk"
            ]

            store["physical_kind"] = physical[
                "kind"
            ]

            store["mapping_status"] = "resolved"

            parent_disks.add(
                physical["parent_disk"]
            )

        container["parent_physical_disks"] = sorted(
            parent_disks
        )

        container["physical_mapping_complete"] = (
            complete
        )

    return errors


def normalize_topology(physical_raw, apfs_raw):
    started = monotonic_ns()

    disks = normalize_physical_inventory(
        physical_raw
    )

    containers = normalize_apfs_inventory(
        apfs_raw
    )

    errors = link_physical_stores(
        disks,
        containers
    )

    if not disks:
        errors.append(
            "no physical disks discovered"
        )

    if not disks and not containers:
        status = "unavailable"
    elif errors:
        status = "partial"
    else:
        status = "ok"

    return {
        "schema_version": SCHEMA_VERSION,
        "collector": "storage_topology",
        "source": "diskutil_plist",
        "timestamp": utc_timestamp(),
        "monotonic_timestamp_ns": monotonic_ns(),
        "status": status,
        "complete": status == "ok",
        "physical_disk_count": len(disks),
        "physical_partition_count": sum(
            disk["partition_count"]
            for disk in disks
        ),
        "physical_capacity_bytes": (
            sum(
                disk["size_bytes"]
                for disk in disks
            )
            if disks else None
        ),
        "apfs_container_count": len(containers),
        "apfs_physical_store_count": sum(
            container["physical_store_count"]
            for container in containers
        ),
        "apfs_volume_count": sum(
            container["volume_count"]
            for container in containers
        ),
        "physical_disks": disks,
        "apfs_containers": containers,
        "capacity_aggregation": {
            "physical_disks_summed_once": True,
            "partitions_added_to_physical_total": False,
            "containers_added_to_physical_total": False,
            "volumes_added_to_physical_total": False,
            "snapshots_counted_as_volumes": False
        },
        "errors": errors,
        "normalization_ms": elapsed_ms(started)
    }
