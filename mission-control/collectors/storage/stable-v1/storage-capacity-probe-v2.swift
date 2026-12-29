
import Foundation
import Darwin

func decodeCString<T>(_ value: T) -> String {
    var copy = value

    return withUnsafeBytes(of: &copy) { buffer in
        let bytes = buffer.prefix { $0 != 0 }
        return String(decoding: bytes, as: UTF8.self)
    }
}

func normalizeFilesystem(
    _ fs: statfs
) -> [String: Any] {

    func invalid(_ reason: String) -> [String: Any] {
        return [
            "device": decodeCString(fs.f_mntfromname),
            "mount_point": decodeCString(fs.f_mntonname),
            "filesystem_type": decodeCString(fs.f_fstypename),
            "status": "error",
            "error": reason
        ]
    }

    guard let blockSize = UInt64(exactly: fs.f_bsize),
          blockSize > 0,
          let totalBlocks = UInt64(exactly: fs.f_blocks),
          let freeBlocks = UInt64(exactly: fs.f_bfree),
          let availableBlocks = UInt64(exactly: fs.f_bavail),
          let ioSize = UInt64(exactly: fs.f_iosize),
          let totalFiles = UInt64(exactly: fs.f_files),
          let freeFiles = UInt64(exactly: fs.f_ffree)
    else {
        return invalid("Invalid filesystem numeric fields")
    }

    guard freeBlocks <= totalBlocks,
          availableBlocks <= freeBlocks
    else {
        return invalid("Inconsistent filesystem block accounting")
    }

    let total = totalBlocks.multipliedReportingOverflow(
        by: blockSize
    )

    let free = freeBlocks.multipliedReportingOverflow(
        by: blockSize
    )

    let available = availableBlocks.multipliedReportingOverflow(
        by: blockSize
    )

    guard !total.overflow,
          !free.overflow,
          !available.overflow
    else {
        return invalid("Filesystem capacity integer overflow")
    }

    let totalBytes = total.partialValue
    let freeBytes = free.partialValue
    let availableBytes = available.partialValue

    let usedBytes = totalBytes - freeBytes

    let flags = UInt64(fs.f_flags)

    let usedPercent = totalBytes > 0
        ? Double(usedBytes) / Double(totalBytes) * 100
        : 0

    return [
        "device": decodeCString(fs.f_mntfromname),
        "mount_point": decodeCString(fs.f_mntonname),
        "filesystem_type": decodeCString(fs.f_fstypename),

        "status": "ok",
        "block_size_bytes": blockSize,
        "io_size_bytes": ioSize,

        "total_blocks": totalBlocks,
        "free_blocks": freeBlocks,
        "available_blocks": availableBlocks,

        "total_bytes": totalBytes,
        "free_bytes": freeBytes,
        "available_bytes": availableBytes,
        "used_bytes": usedBytes,
        "used_percent": usedPercent,

        "total_files": totalFiles,
        "free_files": freeFiles,

        "filesystem_id": [
            Int64(fs.f_fsid.val.0),
            Int64(fs.f_fsid.val.1)
        ],

        "flags": flags,

        "read_only":
            (flags & UInt64(MNT_RDONLY)) != 0,

        "local":
            (flags & UInt64(MNT_LOCAL)) != 0
    ]
}

let started = DispatchTime.now().uptimeNanoseconds

var mounts: UnsafeMutablePointer<statfs>?

let count = getmntinfo(
    &mounts,
    MNT_NOWAIT
)

guard count > 0,
      let mountPointer = mounts else {

    fputs("Filesystem discovery failed\n", stderr)
    exit(1)
}

var filesystems: [[String: Any]] = []

for index in 0..<Int(count) {
    filesystems.append(
        normalizeFilesystem(mountPointer[index])
    )
}

let paths = [
    "/",
    "/System/Volumes/Data",
    NSHomeDirectory()
]

var selectedPaths: [[String: Any]] = []

for path in paths {
    var info = statfs()

    let result = path.withCString {
        statfs($0, &info)
    }

    let savedErrno = errno

    if result == 0 {
        var record = normalizeFilesystem(info)

        record["requested_path"] = path
        selectedPaths.append(record)

    } else {
        selectedPaths.append([
            "requested_path": path,
            "status": "error",
            "errno": savedErrno,
            "error": String(cString: strerror(savedErrno))
        ])
    }
}

let elapsed = Double(
    DispatchTime.now().uptimeNanoseconds - started
) / 1_000_000.0

let filesystemErrors = filesystems.filter {
    $0["status"] as? String != "ok"
}.count

let selectedPathErrors = selectedPaths.filter {
    $0["status"] as? String != "ok"
}.count

let complete = filesystemErrors == 0
    && selectedPathErrors == 0

let output: [String: Any] = [
    "reader_version": 2,
    "status": complete ? "ok" : "partial",
    "complete": complete,
    "filesystem_error_count": filesystemErrors,
    "selected_path_error_count": selectedPathErrors,
    "monotonic_timestamp_ns":
        DispatchTime.now().uptimeNanoseconds,
    "schema_version": 1,
    "collector": "storage_capacity_probe",
    "source": "Darwin_statfs_getmntinfo",
    "timestamp": ISO8601DateFormatter().string(from: Date()),
    "filesystem_count": filesystems.count,
    "filesystems": filesystems,
    "selected_paths": selectedPaths,
    "collection_ms": elapsed
]

do {
    let data = try JSONSerialization.data(
        withJSONObject: output,
        options: [.prettyPrinted, .sortedKeys]
    )

    print(String(decoding: data, as: UTF8.self))

} catch {
    fputs("JSON serialization failed: \(error)\n", stderr)
    exit(1)
}
