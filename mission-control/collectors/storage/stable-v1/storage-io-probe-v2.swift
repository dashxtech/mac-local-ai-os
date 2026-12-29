
import Foundation
import IOKit
import CoreFoundation

func properties(
    _ entry: io_registry_entry_t
) -> [String: Any] {
    var result: Unmanaged<CFMutableDictionary>?

    let status = IORegistryEntryCreateCFProperties(
        entry,
        &result,
        kCFAllocatorDefault,
        0
    )

    guard status == KERN_SUCCESS,
          let dictionary = result else {
        return [:]
    }

    return dictionary.takeRetainedValue()
        as? [String: Any] ?? [:]
}

func registryID(
    _ entry: io_registry_entry_t
) -> UInt64 {
    var identifier: UInt64 = 0

    let status = IORegistryEntryGetRegistryEntryID(
        entry,
        &identifier
    )

    guard status == KERN_SUCCESS else {
        return 0
    }

    return identifier
}

func parentProperties(
    _ entry: io_registry_entry_t
) -> [String: Any] {
    var parent: io_registry_entry_t = 0

    let status = IORegistryEntryGetParentEntry(
        entry,
        kIOServicePlane,
        &parent
    )

    guard status == KERN_SUCCESS else {
        return [:]
    }

    defer {
        IOObjectRelease(parent)
    }

    return properties(parent)
}

func unsignedCounter(_ value: Any?) -> UInt64? {
    guard let number = value as? NSNumber,
          CFGetTypeID(number) != CFBooleanGetTypeID()
    else {
        return nil
    }

    return UInt64(number.stringValue)
}

func wholeMedia(
    _ entry: io_registry_entry_t,
    errors: inout [String]
) -> [[String: Any]] {
    var iterator: io_iterator_t = 0

    let status = IORegistryEntryGetChildIterator(
        entry,
        kIOServicePlane,
        &iterator
    )

    guard status == KERN_SUCCESS else {
        errors.append("Media discovery failed: \(status)")
        return []
    }

    defer {
        IOObjectRelease(iterator)
    }

    var media: [[String: Any]] = []

    while true {
        let child = IOIteratorNext(iterator)

        if child == 0 {
            break
        }

        defer {
            IOObjectRelease(child)
        }

        guard IOObjectConformsTo(child, "IOMedia") != 0
        else {
            continue
        }

        let data = properties(child)

        guard !data.isEmpty else {
            errors.append("Media properties unavailable")
            continue
        }

        guard data["Whole"] as? Bool == true,
              let bsdName = data["BSD Name"] as? String
        else {
            continue
        }

        let mediaID = registryID(child)

        guard mediaID != 0, !bsdName.isEmpty else {
            errors.append("Invalid media identity")
            continue
        }

        guard let size = unsignedCounter(data["Size"]),
              size > 0
        else {
            errors.append("Invalid media size: \(bsdName)")
            continue
        }

        media.append([
            "bsd_name": bsdName,
            "registry_id": mediaID,
            "size_bytes": size,
            "removable": data["Removable"] ?? NSNull(),
            "ejectable": data["Ejectable"] ?? NSNull()
        ])
    }

    if IOIteratorIsValid(iterator) == 0 {
        errors.append("Media iterator invalidated")
    }

    return media
}

let started = DispatchTime.now().uptimeNanoseconds

var iterator: io_iterator_t = 0

let status = IOServiceGetMatchingServices(
    kIOMainPortDefault,
    IOServiceMatching("IOBlockStorageDriver"),
    &iterator
)

guard status == KERN_SUCCESS else {
    fputs("IOKit discovery failed: \(status)\n", stderr)
    exit(1)
}

defer {
    IOObjectRelease(iterator)
}

let keys = [
    "Bytes (Read)",
    "Bytes (Write)",
    "Operations (Read)",
    "Operations (Write)",
    "Errors (Read)",
    "Errors (Write)",
    "Retries (Read)",
    "Retries (Write)",
    "Total Time (Read)",
    "Total Time (Write)",
    "Latency Time (Read)",
    "Latency Time (Write)"
]

var drivers: [[String: Any]] = []

while true {
    let driver = IOIteratorNext(iterator)

    if driver == 0 {
        break
    }

    defer {
        IOObjectRelease(driver)
    }

    let data = properties(driver)
    let parent = parentProperties(driver)

    let statistics =
        data["Statistics"] as? [String: Any] ?? [:]

    let characteristics =
        parent["Device Characteristics"]
        as? [String: Any] ?? [:]

    let protocolData =
        parent["Protocol Characteristics"]
        as? [String: Any] ?? [:]

    var counters: [String: Any] = [:]
    var missingCounters: [String] = []
    var invalidCounters: [String] = []
    var errors: [String] = []

    let driverID = registryID(driver)

    if driverID == 0 {
        errors.append("Invalid driver registry ID")
    }

    if data.isEmpty {
        errors.append("Driver properties unavailable")
    }

    for key in keys {
        if let raw = statistics[key] {
            if let value = unsignedCounter(raw) {
                counters[key] = value
            } else {
                counters[key] = NSNull()
                invalidCounters.append(key)
            }
        } else {
            counters[key] = NSNull()
            missingCounters.append(key)
        }
    }

    let media = wholeMedia(driver, errors: &errors)

    let complete = errors.isEmpty
        && missingCounters.isEmpty
        && invalidCounters.isEmpty

    drivers.append([
        "driver_registry_id": driverID,
        "status": complete ? "ok" : "partial",
        "complete": complete,
        "errors": errors,
        "missing_counters": missingCounters,
        "invalid_counters": invalidCounters,
        "valid_counter_count":
            keys.count
            - missingCounters.count
            - invalidCounters.count,
        "monotonic_timestamp_ns":
            DispatchTime.now().uptimeNanoseconds,
        "device_class": parent["IOClass"] ?? NSNull(),
        "product_name":
            characteristics["Product Name"] ?? NSNull(),
        "vendor_name":
            characteristics["Vendor Name"] ?? NSNull(),
        "physical_interconnect":
            protocolData["Physical Interconnect"] ?? NSNull(),
        "physical_interconnect_location":
            protocolData["Physical Interconnect Location"]
                ?? NSNull(),
        "whole_media": media,
        "statistics": counters
    ])
}

let elapsed = Double(
    DispatchTime.now().uptimeNanoseconds - started
) / 1_000_000.0

let iteratorValid = IOIteratorIsValid(iterator) != 0

let partialDrivers = drivers.filter {
    $0["complete"] as? Bool != true
}.count

let complete = iteratorValid && partialDrivers == 0

let output: [String: Any] = [
    "reader_version": 2,
    "status": complete ? "ok" : "partial",
    "complete": complete,
    "iterator_valid": iteratorValid,
    "partial_driver_count": partialDrivers,
    "monotonic_timestamp_ns":
        DispatchTime.now().uptimeNanoseconds,
    "schema_version": 1,
    "collector": "storage_io_probe",
    "source": "IOKit_IOBlockStorageDriver",
    "timestamp": ISO8601DateFormatter().string(from: Date()),
    "driver_count": drivers.count,
    "collection_ms": elapsed,
    "drivers": drivers
]

do {
    let json = try JSONSerialization.data(
        withJSONObject: output,
        options: [.prettyPrinted, .sortedKeys]
    )

    print(String(decoding: json, as: UTF8.self))

} catch {
    fputs("JSON serialization failed: \(error)\n", stderr)
    exit(1)
}
