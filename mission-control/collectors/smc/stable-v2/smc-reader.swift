import Foundation
import IOKit

struct SMCVersion {
    var major: UInt8 = 0
    var minor: UInt8 = 0
    var build: UInt8 = 0
    var reserved: UInt8 = 0
    var release: UInt16 = 0
}

struct SMCPLimitData {
    var version: UInt16 = 0
    var length: UInt16 = 0
    var cpuPLimit: UInt32 = 0
    var gpuPLimit: UInt32 = 0
    var memPLimit: UInt32 = 0
}

struct SMCKeyInfo {
    var dataSize: UInt32 = 0
    var dataType: UInt32 = 0
    var dataAttributes: UInt8 = 0
    var padding1: UInt8 = 0
    var padding2: UInt8 = 0
    var padding3: UInt8 = 0
}

struct SMCParam {
    var key: UInt32 = 0
    var version = SMCVersion()
    var pLimitData = SMCPLimitData()
    var keyInfo = SMCKeyInfo()
    var result: UInt8 = 0
    var status: UInt8 = 0
    var data8: UInt8 = 0
    var data32: UInt32 = 0
    var bytes = (
        UInt64(0), UInt64(0),
        UInt64(0), UInt64(0)
    )
}

struct SensorReading: Codable {
    let key: String
    let type: String
    let size: Int
    let value: Double?
    let raw: String
}

enum SMCError: Error {
    case invalidLayout
    case serviceNotFound
    case connectionFailed(Int32)
}

final class SMCReader {
    private var connection: io_connect_t = 0

    init() throws {
        let checks = [
            MemoryLayout<SMCParam>.offset(of: \.key) == 0,
            MemoryLayout<SMCParam>.offset(of: \.version) == 4,
            MemoryLayout<SMCParam>.offset(of: \.pLimitData) == 12,
            MemoryLayout<SMCParam>.offset(of: \.keyInfo) == 28,
            MemoryLayout<SMCParam>.offset(of: \.result) == 40,
            MemoryLayout<SMCParam>.offset(of: \.status) == 41,
            MemoryLayout<SMCParam>.offset(of: \.data8) == 42,
            MemoryLayout<SMCParam>.offset(of: \.data32) == 44,
            MemoryLayout<SMCParam>.offset(of: \.bytes) == 48,
            MemoryLayout<SMCParam>.size == 80,
            MemoryLayout<SMCParam>.stride == 80
        ]

        guard checks.allSatisfy({ $0 }) else {
            throw SMCError.invalidLayout
        }

        let service = IOServiceGetMatchingService(
            kIOMainPortDefault,
            IOServiceMatching("AppleSMC")
        )

        guard service != 0 else {
            throw SMCError.serviceNotFound
        }

        defer { IOObjectRelease(service) }

        let rc = IOServiceOpen(
            service,
            mach_task_self_,
            0,
            &connection
        )

        guard rc == KERN_SUCCESS else {
            throw SMCError.connectionFailed(rc)
        }
    }

    deinit {
        if connection != 0 {
            IOServiceClose(connection)
        }
    }

    private func call(_ input: SMCParam) -> SMCParam? {
        // Allow read-only SMC operations.
        guard [UInt8(5), UInt8(8), UInt8(9)]
            .contains(input.data8) else {
            return nil
        }

        var request = input
        var response = SMCParam()
        var outputSize = MemoryLayout<SMCParam>.stride

        let rc = IOConnectCallStructMethod(
            connection,
            2,
            &request,
            MemoryLayout<SMCParam>.stride,
            &response,
            &outputSize
        )

        guard rc == KERN_SUCCESS,
              response.result == 0,
              outputSize == MemoryLayout<SMCParam>.stride else {
            return nil
        }

        return response
    }

    private func keyCode(_ key: String) -> UInt32 {
        key.utf8.reduce(UInt32(0)) {
            ($0 << 8) | UInt32($1)
        }
    }

    private func fourCC(_ value: UInt32) -> String {
        let bytes = [
            UInt8(truncatingIfNeeded: value >> 24),
            UInt8(truncatingIfNeeded: value >> 16),
            UInt8(truncatingIfNeeded: value >> 8),
            UInt8(truncatingIfNeeded: value)
        ]

        return String(decoding: bytes, as: UTF8.self)
    }

    private func decode(
        _ bytes: [UInt8],
        type: String
    ) -> Double? {
        switch type {
        case "flt " where bytes.count == 4:
            let bits = UInt32(bytes[0])
                | (UInt32(bytes[1]) << 8)
                | (UInt32(bytes[2]) << 16)
                | (UInt32(bytes[3]) << 24)

            let value = Double(Float(bitPattern: bits))
            return value.isFinite ? value : nil

        case "fpe2" where bytes.count == 2:
            let raw = UInt16(bytes[0]) << 8
                | UInt16(bytes[1])
            return Double(raw) / 4.0

        case "sp78" where bytes.count == 2:
            let raw = UInt16(bytes[0]) << 8
                | UInt16(bytes[1])
            return Double(Int16(bitPattern: raw)) / 256.0

        case "ui8 " where bytes.count == 1:
            return Double(bytes[0])

        case "ui16" where bytes.count == 2:
            return Double(
                UInt16(bytes[0]) << 8 | UInt16(bytes[1])
            )

        case "ui32" where bytes.count == 4:
            let raw = bytes.reduce(UInt32(0)) {
                ($0 << 8) | UInt32($1)
            }
            return Double(raw)

        default:
            return nil
        }
    }

    func read(_ key: String) -> SensorReading? {
        guard key.utf8.count == 4 else {
            return nil
        }

        var request = SMCParam()
        request.key = keyCode(key)
        request.data8 = 9

        guard let info = call(request),
              info.keyInfo.dataSize > 0,
              info.keyInfo.dataSize <= 32 else {
            return nil
        }

        request = SMCParam()
        request.key = keyCode(key)
        request.keyInfo.dataSize = info.keyInfo.dataSize
        request.data8 = 5

        guard var response = call(request) else {
            return nil
        }

        let size = Int(info.keyInfo.dataSize)
        let type = fourCC(info.keyInfo.dataType)

        let bytes = withUnsafeBytes(of: &response.bytes) {
            Array($0.prefix(size))
        }

        return SensorReading(
            key: key,
            type: type,
            size: size,
            value: decode(bytes, type: type),
            raw: bytes.map {
                String(format: "%02X", $0)
            }.joined(separator: " ")
        )
    }

    func keyCount() -> Int? {
        guard let value = read("#KEY")?.value,
              value >= 0,
              value <= 65536,
              value.rounded() == value else {
            return nil
        }

        return Int(value)
    }

    func keyAtIndex(_ index: Int) -> String? {
        guard index >= 0, index < 65536 else {
            return nil
        }

        var request = SMCParam()
        request.data8 = 8
        request.data32 = UInt32(index)

        guard let response = call(request) else {
            return nil
        }

        return fourCC(response.key)
    }
}

do {
    let smc = try SMCReader()
    let mode = CommandLine.arguments.dropFirst().first ?? "fans"

    var output: [String: Any] = [
        "source": "AppleSMC",
        "timestamp": ISO8601DateFormatter().string(from: Date())
    ]

    var readings: [SensorReading] = []

    switch mode {
    case "fans":
        if let count = smc.read("FNum") {
            readings.append(count)

            if let value = count.value,
               value >= 0,
               value <= 10,
               value.rounded() == value {
                for index in 0..<Int(value) {
                    for suffix in ["Ac", "Mn", "Mx"] {
                        if let reading = smc.read("F\(index)\(suffix)") {
                            readings.append(reading)
                        }
                    }
                }
            }
        }

    case "read":
        let requested = Array(CommandLine.arguments.dropFirst(2))

        guard !requested.isEmpty else {
            fputs("Usage: smc-reader read KEY [KEY ...]\n", stderr)
            exit(1)
        }

        guard requested.allSatisfy({
            $0.utf8.count == 4 &&
            $0.utf8.allSatisfy { $0 >= 32 && $0 <= 126 }
        }) else {
            fputs("ERROR: SMC keys must contain four ASCII characters\n", stderr)
            exit(1)
        }

        var seen = Set<String>()
        let keys = requested.filter { seen.insert($0).inserted }
        var missing: [String] = []

        for key in keys {
            if let reading = smc.read(key) {
                readings.append(reading)
            } else {
                missing.append(key)
            }
        }

        output["mode"] = "read"
        output["requested_keys"] = keys
        output["requested_count"] = keys.count
        output["read_count"] = readings.count
        output["missing_keys"] = missing
        output["complete"] = missing.isEmpty

    case "temperatures":
        guard let count = smc.keyCount() else {
            throw NSError(
                domain: "SMCReader",
                code: 1,
                userInfo: [
                    NSLocalizedDescriptionKey: "Cannot read SMC key count"
                ]
            )
        }

        output["total_smc_keys"] = count

        for index in 0..<count {
            guard let key = smc.keyAtIndex(index),
                  key.hasPrefix("T"),
                  let reading = smc.read(key) else {
                continue
            }

            readings.append(reading)
        }

    case "keys":
        guard let count = smc.keyCount() else {
            throw NSError(domain: "SMCReader", code: 2)
        }

        output["total_smc_keys"] = count
        output["keys"] = (0..<count).compactMap {
            smc.keyAtIndex($0)
        }

    default:
        fputs("Usage: smc-reader [fans|temperatures|keys|read KEY ...]\n", stderr)
        exit(1)
    }

    let encoded = try JSONEncoder().encode(readings)
    output["readings"] = try JSONSerialization.jsonObject(
        with: encoded
    )

    let json = try JSONSerialization.data(
        withJSONObject: output,
        options: [.prettyPrinted, .sortedKeys]
    )

    print(String(decoding: json, as: UTF8.self))

} catch {
    fputs("SMC error: \(error)\n", stderr)
    exit(1)
}
