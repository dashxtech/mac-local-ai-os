// Mouse and keyboard, always aimed at one window.
import AppKit
import Carbon.HIToolbox

enum Input {
    static let codes: [String: CGKeyCode] = [
        "a": 0, "s": 1, "f": 3, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "r": 15, "t": 17, "=": 24, "-": 27, "0": 29,
        "]": 30, "u": 32, "[": 33, "i": 34, "l": 37, "k": 40, "n": 45, "g": 5,
        "return": 36, "tab": 48, "space": 49, "delete": 51, "escape": 53, "forwarddelete": 117, "home": 115,
        "end": 119, "pageup": 116, "pagedown": 121, "left": 123, "right": 124, "down": 125, "up": 126,
    ]

    static func refuseSecure() throws {
        if IsSecureEventInputEnabled() {
            throw Failure("A password field is active on this Mac, so nothing was typed", "secure")
        }
    }

    static func press(_ name: String, pid: pid_t) throws {
        try refuseSecure()
        let parts = name.split(separator: "+", omittingEmptySubsequences: false).map(String.init)
        guard let last = parts.last, let code = codes[last] else { throw Failure("Unknown key \(name)") }
        var flags: CGEventFlags = []
        for part in parts.dropLast() {
            switch part {
            case "cmd": flags.insert(.maskCommand)
            case "ctrl": flags.insert(.maskControl)
            case "alt": flags.insert(.maskAlternate)
            case "shift": flags.insert(.maskShift)
            default: throw Failure("Unknown key \(name)")
            }
        }
        let source = CGEventSource(stateID: .privateState)
        for down in [true, false] {
            guard let event = CGEvent(keyboardEventSource: source, virtualKey: code, keyDown: down) else {
                throw Failure("The key could not be pressed")
            }
            event.flags = flags
            event.postToPid(pid)
            usleep(12_000)
        }
    }

    static func type(_ text: String, pid: pid_t, stillAllowed: () -> Bool) throws {
        let source = CGEventSource(stateID: .privateState)
        var part: [UniChar] = []
        func flush() throws {
            guard !part.isEmpty else { return }
            guard stillAllowed() else { throw Failure("Stopped", "stopped") }
            try refuseSecure()
            for down in [true, false] {
                guard let event = CGEvent(keyboardEventSource: source, virtualKey: 0, keyDown: down) else {
                    throw Failure("The text could not be typed")
                }
                event.flags = []
                event.keyboardSetUnicodeString(stringLength: part.count, unicodeString: part)
                event.postToPid(pid)
            }
            usleep(8_000)
            part = []
        }
        for character in text {
            // whole characters only: an emoji must not be split
            let units = Array(String(character).utf16)
            if part.count + units.count > 16 { try flush() }
            part += units
        }
        try flush()
    }

    /// Runs with the pointer at `point`, then puts it back.
    private static func pointer(at point: CGPoint, _ body: () throws -> Void) rethrows {
        let before = CGEvent(source: nil)?.location
        CGWarpMouseCursorPosition(point)
        usleep(30_000)
        defer {
            usleep(30_000)
            if let before = before { CGWarpMouseCursorPosition(before) }
            CGAssociateMouseAndMouseCursorPosition(1)
        }
        try body()
    }

    static func checkOnTop(_ point: CGPoint, pid: pid_t, window: CGWindowID) throws {
        guard let hit = AX.at(point), AX.pid(hit) == pid else {
            throw Failure("Another window covers that place, so nothing was clicked", "covered")
        }
        if let id = AX.windowID(hit), id != window {
            throw Failure("Another window covers that place, so nothing was clicked", "covered")
        }
    }

    static func click(_ point: CGPoint) throws {
        try pointer(at: point) {
            for type in [CGEventType.leftMouseDown, .leftMouseUp] {
                guard let event = CGEvent(mouseEventSource: nil, mouseType: type, mouseCursorPosition: point,
                                          mouseButton: .left) else { throw Failure("The click failed") }
                event.flags = []
                event.setIntegerValueField(.mouseEventClickState, value: 1)
                event.post(tap: .cghidEventTap)
                usleep(40_000)
            }
        }
    }

    static func scroll(_ frame: CGRect, direction: String, amount: Int) throws {
        let point = CGPoint(x: frame.midX, y: frame.midY)
        let vertical = direction == "up" || direction == "down"
        let length = (vertical ? frame.height : frame.width) * 0.7 * CGFloat(max(1, min(10, amount)))
        let sign: CGFloat = (direction == "up" || direction == "left") ? 1 : -1
        let steps = 8 * max(1, min(10, amount))
        let each = Int32((sign * length / CGFloat(steps)).rounded())
        try pointer(at: point) {
            for _ in 0..<steps {
                guard let event = CGEvent(scrollWheelEvent2Source: nil, units: .pixel, wheelCount: 2,
                                          wheel1: vertical ? each : 0, wheel2: vertical ? 0 : each, wheel3: 0) else {
                    throw Failure("Scrolling failed")
                }
                event.location = point
                event.flags = []
                event.post(tap: .cghidEventTap)
                usleep(8_000)
            }
        }
    }
}
