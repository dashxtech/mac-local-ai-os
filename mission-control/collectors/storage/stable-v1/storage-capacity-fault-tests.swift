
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


var passed = 0
var failed = 0

func check(_ name: String, _ condition: Bool) {
    if condition {
        passed += 1
        print("PASS: \(name)")
    } else {
        failed += 1
        print("FAIL: \(name)")
    }
}

func baseline() -> statfs {
    var fs = statfs()

    fs.f_bsize = 4096
    fs.f_iosize = 1048576
    fs.f_blocks = 1000
    fs.f_bfree = 400
    fs.f_bavail = 350
    fs.f_files = 10000
    fs.f_ffree = 8000

    return fs
}

func isOK(_ record: [String: Any]) -> Bool {
    return record["status"] as? String == "ok"
}

func isError(
    _ record: [String: Any],
    _ expected: String
) -> Bool {
    return record["status"] as? String == "error"
        && record["error"] as? String == expected
        && record["total_bytes"] == nil
}

print("=== Capacity V2 Synthetic Fault Tests ===")
print("UID:", getuid())

guard getuid() != 0 else {
    exit(1)
}

print("\n=== Valid Filesystem Cases ===")

do {
    let result = normalizeFilesystem(baseline())

    check("Valid filesystem accepted", isOK(result))

    check(
        "Total bytes calculation",
        result["total_bytes"] as? UInt64 == 4096000
    )

    check(
        "Free bytes calculation",
        result["free_bytes"] as? UInt64 == 1638400
    )

    check(
        "Available bytes calculation",
        result["available_bytes"] as? UInt64 == 1433600
    )

    check(
        "Used bytes calculation",
        result["used_bytes"] as? UInt64 == 2457600
    )

    check(
        "Utilization calculation",
        result["used_percent"] as? Double == 60.0
    )
}

do {
    var fs = baseline()
    fs.f_blocks = 0
    fs.f_bfree = 0
    fs.f_bavail = 0

    let result = normalizeFilesystem(fs)

    check("Zero capacity accepted", isOK(result))

    check(
        "Zero capacity avoids division by zero",
        result["used_percent"] as? Double == 0
    )
}

do {
    var fs = baseline()
    fs.f_bfree = 0
    fs.f_bavail = 0

    let result = normalizeFilesystem(fs)

    check("Full filesystem accepted", isOK(result))

    check(
        "Full filesystem reports 100 percent",
        result["used_percent"] as? Double == 100
    )
}

do {
    var fs = baseline()
    fs.f_bfree = fs.f_blocks
    fs.f_bavail = fs.f_blocks

    let result = normalizeFilesystem(fs)

    check("Empty filesystem accepted", isOK(result))

    check(
        "Empty filesystem reports zero used bytes",
        result["used_bytes"] as? UInt64 == 0
    )
}

print("\n=== Invalid Numeric Fields ===")

do {
    var fs = baseline()
    fs.f_bsize = 0

    check(
        "Zero block size rejected",
        isError(
            normalizeFilesystem(fs),
            "Invalid filesystem numeric fields"
        )
    )
}

print("\n=== Inconsistent Accounting ===")

do {
    var fs = baseline()
    fs.f_bfree = fs.f_blocks + 1

    check(
        "Free blocks exceeding total rejected",
        isError(
            normalizeFilesystem(fs),
            "Inconsistent filesystem block accounting"
        )
    )
}

do {
    var fs = baseline()
    fs.f_bavail = fs.f_bfree + 1

    check(
        "Available blocks exceeding free rejected",
        isError(
            normalizeFilesystem(fs),
            "Inconsistent filesystem block accounting"
        )
    )
}

print("\n=== Integer Overflow Protection ===")

do {
    var fs = baseline()

    fs.f_blocks = .max
    fs.f_bfree = 0
    fs.f_bavail = 0

    check(
        "Total capacity overflow rejected",
        isError(
            normalizeFilesystem(fs),
            "Filesystem capacity integer overflow"
        )
    )
}

do {
    var fs = baseline()

    fs.f_blocks = .max
    fs.f_bfree = .max
    fs.f_bavail = .max

    check(
        "Multiple capacity overflows rejected",
        isError(
            normalizeFilesystem(fs),
            "Filesystem capacity integer overflow"
        )
    )
}

do {
    var fs = baseline()

    fs.f_blocks = .max
    fs.f_bsize = 1
    fs.f_bfree = 0
    fs.f_bavail = 0

    let result = normalizeFilesystem(fs)

    check(
        "Maximum representable block count accepted",
        isOK(result)
    )
}

print("\n=== Error Isolation and Recovery ===")

do {
    var invalid = baseline()
    invalid.f_bsize = 0

    let records = [
        normalizeFilesystem(baseline()),
        normalizeFilesystem(invalid),
        normalizeFilesystem(baseline())
    ]

    check(
        "Invalid record isolated",
        isOK(records[0])
            && !isOK(records[1])
            && isOK(records[2])
    )

    check(
        "Recovery after invalid input",
        isOK(normalizeFilesystem(baseline()))
    )

    do {
        let data = try JSONSerialization.data(
            withJSONObject: records
        )

        check(
            "Mixed valid and error records serialize",
            !data.isEmpty
        )
    } catch {
        check("JSON serialization", false)
    }
}

print("\n=== Validation Summary ===")
print("Passed:", passed)
print("Failed:", failed)
print("Total:", passed + failed)

if failed > 0 {
    print("Capacity V2 Fault Injection: FAIL")
    exit(1)
}

print("Capacity V2 Fault Injection: PASS")
