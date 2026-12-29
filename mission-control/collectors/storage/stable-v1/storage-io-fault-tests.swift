import Foundation
import CoreFoundation
import Darwin

func unsignedCounter(_ value: Any?) -> UInt64? {
    guard let number = value as? NSNumber,
          CFGetTypeID(number) != CFBooleanGetTypeID()
    else {
        return nil
    }

    return UInt64(number.stringValue)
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

print("=== IOKit V2 Counter Fault Tests ===")
print("UID:", getuid())

guard getuid() != 0 else {
    exit(1)
}

print("\n=== Valid Counters ===")

check(
    "Zero accepted",
    unsignedCounter(NSNumber(value: 0)) == 0
)

check(
    "Positive integer accepted",
    unsignedCounter(NSNumber(value: 123456)) == 123456
)

check(
    "Real SSD read counter accepted",
    unsignedCounter(
        NSNumber(value: UInt64(702039130112))
    ) == 702039130112
)

check(
    "Real SSD write counter accepted",
    unsignedCounter(
        NSNumber(value: UInt64(157233360896))
    ) == 157233360896
)

check(
    "Int64 maximum accepted",
    unsignedCounter(
        NSNumber(value: Int64.max)
    ) == UInt64(Int64.max)
)

check(
    "UInt64 maximum accepted",
    unsignedCounter(
        NSNumber(value: UInt64.max)
    ) == UInt64.max
)

print("\n=== Invalid Counters ===")

check(
    "Negative integer rejected",
    unsignedCounter(NSNumber(value: -1)) == nil
)

check(
    "Int64 minimum rejected",
    unsignedCounter(
        NSNumber(value: Int64.min)
    ) == nil
)

check(
    "Fractional value rejected",
    unsignedCounter(NSNumber(value: 1.5)) == nil
)

check(
    "NaN rejected",
    unsignedCounter(
        NSNumber(value: Double.nan)
    ) == nil
)

check(
    "Positive infinity rejected",
    unsignedCounter(
        NSNumber(value: Double.infinity)
    ) == nil
)

check(
    "Negative infinity rejected",
    unsignedCounter(
        NSNumber(value: -Double.infinity)
    ) == nil
)

check(
    "Out-of-range decimal rejected",
    unsignedCounter(
        NSDecimalNumber(string: "18446744073709551616")
    ) == nil
)

print("\n=== Invalid Types ===")

check(
    "Boolean true rejected",
    unsignedCounter(NSNumber(value: true)) == nil
)

check(
    "Boolean false rejected",
    unsignedCounter(NSNumber(value: false)) == nil
)

check(
    "Numeric string rejected",
    unsignedCounter("12345") == nil
)

check(
    "Empty string rejected",
    unsignedCounter("") == nil
)

check(
    "Missing value rejected",
    unsignedCounter(nil) == nil
)

check(
    "JSON null rejected",
    unsignedCounter(NSNull()) == nil
)

check(
    "Array rejected",
    unsignedCounter([1, 2, 3]) == nil
)

check(
    "Dictionary rejected",
    unsignedCounter(["value": 100]) == nil
)

print("\n=== Error Isolation and Recovery ===")

let values: [Any?] = [
    NSNumber(value: 100),
    NSNumber(value: -1),
    nil,
    NSNumber(value: true),
    NSNumber(value: 200)
]

let results = values.map {
    unsignedCounter($0)
}

check(
    "Valid counters preserved",
    results[0] == 100 && results[4] == 200
)

check(
    "Invalid counters isolated",
    results[1] == nil
        && results[2] == nil
        && results[3] == nil
)

check(
    "Recovery after invalid input",
    unsignedCounter(
        NSNumber(value: 999)
    ) == 999
)

print("\n=== Validation Summary ===")
print("Passed:", passed)
print("Failed:", failed)
print("Total:", passed + failed)

if failed > 0 {
    print("IOKit V2 Counter Fault Injection: FAIL")
    exit(1)
}

print("IOKit V2 Counter Fault Injection: PASS")
