import Foundation
import Darwin

func readProcess(_ pid: Int32) -> [String: Any] {
    var usage = rusage_info_v4()

    let result = withUnsafeMutablePointer(to: &usage) {
        pointer in

        pointer.withMemoryRebound(
            to: rusage_info_t?.self,
            capacity: 1
        ) {
            proc_pid_rusage(
                pid,
                RUSAGE_INFO_V4,
                $0
            )
        }
    }

    let savedErrno = errno

    guard result == 0 else {
        return [
            "pid": pid,
            "status": "error",
            "errno": savedErrno,
            "error": String(cString: strerror(savedErrno))
        ]
    }

    return [
        "pid": pid,
        "status": "ok",
        "resident_bytes": usage.ri_resident_size,
        "physical_footprint_bytes": usage.ri_phys_footprint,
        "wired_bytes": usage.ri_wired_size,
        "lifetime_peak_footprint_bytes":
            usage.ri_lifetime_max_phys_footprint,
        "interval_peak_footprint_bytes":
            usage.ri_interval_max_phys_footprint,
        "pageins_total": usage.ri_pageins,
        "process_start_abstime": usage.ri_proc_start_abstime,
        "disk_read_bytes_total": usage.ri_diskio_bytesread,
        "disk_write_bytes_total": usage.ri_diskio_byteswritten
    ]
}

let arguments = CommandLine.arguments.dropFirst()

guard !arguments.isEmpty else {
    fputs("Usage: process-memory-probe PID [PID ...]\n", stderr)
    exit(2)
}

var pids: [Int32] = []

for argument in arguments {
    guard let pid = Int32(argument), pid > 0 else {
        fputs("Invalid PID: \(argument)\n", stderr)
        exit(2)
    }

    if !pids.contains(pid) {
        pids.append(pid)
    }
}

let started = DispatchTime.now().uptimeNanoseconds

let records = pids.map { readProcess($0) }

let elapsed = Double(
    DispatchTime.now().uptimeNanoseconds - started
) / 1_000_000.0

let successful = records.filter {
    ($0["status"] as? String) == "ok"
}.count

let output: [String: Any] = [
    "schema_version": 1,
    "collector": "process_memory_probe",
    "source": "proc_pid_rusage_v4",
    "timestamp": ISO8601DateFormatter().string(from: Date()),
    "requested_count": pids.count,
    "successful_count": successful,
    "complete": successful == pids.count,
    "collection_ms": elapsed,
    "processes": records
]

do {
    let data = try JSONSerialization.data(
        withJSONObject: output,
        options: [.prettyPrinted, .sortedKeys]
    )

    print(String(decoding: data, as: UTF8.self))
    exit(successful == pids.count ? 0 : 1)

} catch {
    fputs("JSON serialization failed: \(error)\n", stderr)
    exit(1)
}
