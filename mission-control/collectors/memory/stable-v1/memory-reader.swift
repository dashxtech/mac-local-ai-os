import Foundation
import Darwin

enum ReaderError: Error {
    case sysctlFailed(String, Int32)
    case invalidSize(String)
    case machFailed(String, kern_return_t)
    case incompleteStatistics
    case invalidPageSize
}

func readSysctl<T>(
    _ name: String,
    initial: T
) throws -> T {
    var value = initial
    var size = MemoryLayout<T>.size

    let result = withUnsafeMutablePointer(to: &value) {
        sysctlbyname(name, $0, &size, nil, 0)
    }

    guard result == 0 else {
        throw ReaderError.sysctlFailed(name, errno)
    }

    guard size == MemoryLayout<T>.size else {
        throw ReaderError.invalidSize(name)
    }

    return value
}

func collectMemory() throws -> [String: Any] {
    let started = DispatchTime.now().uptimeNanoseconds

    let totalBytes = try readSysctl(
        "hw.memsize",
        initial: UInt64(0)
    )

    let host = mach_host_self()

    defer {
        mach_port_deallocate(mach_task_self_, host)
    }

    var pageSize: vm_size_t = 0

    let pageResult = host_page_size(
        host,
        &pageSize
    )

    guard pageResult == KERN_SUCCESS else {
        throw ReaderError.machFailed(
            "host_page_size",
            pageResult
        )
    }

    guard pageSize > 0 else {
        throw ReaderError.invalidPageSize
    }

    var stats = vm_statistics64_data_t()

    let capacity = MemoryLayout<vm_statistics64_data_t>.size
        / MemoryLayout<integer_t>.size

    var count = mach_msg_type_number_t(capacity)

    let result = withUnsafeMutablePointer(to: &stats) {
        pointer in

        pointer.withMemoryRebound(
            to: integer_t.self,
            capacity: capacity
        ) {
            host_statistics64(
                host,
                HOST_VM_INFO64,
                $0,
                &count
            )
        }
    }

    guard result == KERN_SUCCESS else {
        throw ReaderError.machFailed(
            "host_statistics64",
            result
        )
    }

    guard count >= 38 else {
        throw ReaderError.incompleteStatistics
    }

    let pageBytes = UInt64(pageSize)

    func bytes<T: BinaryInteger>(_ pages: T) -> UInt64 {
        UInt64(pages) * pageBytes
    }

    let freePages = UInt64(stats.free_count)
    let speculativePages = UInt64(stats.speculative_count)

    let nonSpeculativeFreePages =
        freePages >= speculativePages
        ? freePages - speculativePages
        : 0

    let swap = try readSysctl(
        "vm.swapusage",
        initial: xsw_usage()
    )

    let pressureLevel = try readSysctl(
        "kern.memorystatus_vm_pressure_level",
        initial: Int32(0)
    )

    let pressureStatus: String

    switch pressureLevel {
    case 1:
        pressureStatus = "normal"
    case 2:
        pressureStatus = "warning"
    case 4:
        pressureStatus = "critical"
    default:
        pressureStatus = "unknown"
    }

    let physical: [String: Any] = [
        "total_bytes": totalBytes,
        "page_size_bytes": pageBytes,
        "free_bytes": bytes(freePages),
        "non_speculative_free_bytes":
            bytes(nonSpeculativeFreePages),
        "active_bytes": bytes(stats.active_count),
        "inactive_bytes": bytes(stats.inactive_count),
        "wired_bytes": bytes(stats.wire_count),
        "speculative_bytes": bytes(stats.speculative_count),
        "purgeable_bytes": bytes(stats.purgeable_count),
        "throttled_bytes": bytes(stats.throttled_count),
        "file_backed_bytes": bytes(stats.external_page_count),
        "anonymous_bytes": bytes(stats.internal_page_count)
    ]

    let compression: [String: Any] = [
        "physical_bytes":
            bytes(stats.compressor_page_count),
        "uncompressed_bytes":
            bytes(stats.total_uncompressed_pages_in_compressor),
        "compressions_total": stats.compressions,
        "decompressions_total": stats.decompressions
    ]

    let counters: [String: Any] = [
        "pageins_total": stats.pageins,
        "pageouts_total": stats.pageouts,
        "swapins_total": stats.swapins,
        "swapouts_total": stats.swapouts,
        "faults_total": stats.faults,
        "cow_faults_total": stats.cow_faults,
        "zero_fill_total": stats.zero_fill_count,
        "reactivations_total": stats.reactivations,
        "purges_total": stats.purges
    ]

    let swapData: [String: Any] = [
        "total_bytes": swap.xsu_total,
        "used_bytes": swap.xsu_used,
        "available_bytes": swap.xsu_avail,
        "page_size_bytes": swap.xsu_pagesize,
        "encrypted": swap.xsu_encrypted != 0
    ]

    let pressure: [String: Any] = [
        "raw_level": pressureLevel,
        "status": pressureStatus
    ]

    let elapsed = Double(
        DispatchTime.now().uptimeNanoseconds - started
    ) / 1_000_000.0

    return [
        "schema_version": 1,
        "collector": "memory",
        "source": "mach_vm_sysctl",
        "timestamp": ISO8601DateFormatter().string(from: Date()),
        "status": "ok",
        "complete": true,
        "physical": physical,
        "compression": compression,
        "swap": swapData,
        "pressure": pressure,
        "counters": counters,
        "mach_statistics_count": count,
        "collection_ms": elapsed
    ]
}

do {
    let record = try collectMemory()

    let data = try JSONSerialization.data(
        withJSONObject: record,
        options: [.prettyPrinted, .sortedKeys]
    )

    print(String(decoding: data, as: UTF8.self))

} catch {
    let record: [String: Any] = [
        "schema_version": 1,
        "collector": "memory",
        "status": "error",
        "complete": false,
        "error": String(describing: error)
    ]

    if let data = try? JSONSerialization.data(
        withJSONObject: record,
        options: [.sortedKeys]
    ) {
        print(String(decoding: data, as: UTF8.self))
    }

    exit(1)
}
