// Watches clicks and typing in the one chosen window while the user records.
// The text is read from the field when the user leaves it, never from the
// keys, and nothing is read from password fields.
import AppKit
import Carbon.HIToolbox

final class Recorder {
    private let emit: (Message) -> Void
    private var monitor: Any?
    private var pid = pid_t(0)
    private var window = CGWindowID(0)
    private var frame: () -> CGRect? = { nil }
    private var field: AXUIElement?
    private var value = ""
    private var secret = false

    init(emit: @escaping (Message) -> Void) { self.emit = emit }

    func start(pid: pid_t, window: CGWindowID, frame: @escaping () -> CGRect?) {
        stop()
        self.pid = pid
        self.window = window
        self.frame = frame
        monitor = NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseDown, .keyDown]) { [weak self] event in
            guard let self = self else { return }
            if event.type == .leftMouseDown { self.clicked() } else { self.key(event) }
        }
    }

    func stop() {
        guard let running = monitor else { return }
        flush()
        NSEvent.removeMonitor(running)
        monitor = nil
    }

    private func step(_ content: Message) { emit(["event": "recorded", "step": content]) }

    private func target(_ element: AXUIElement, role: String) -> Message {
        let whole = frame() ?? CGRect(x: 0, y: 0, width: 1, height: 1)
        let own = (AX.frame(element) ?? .zero).intersection(whole)
        let shown = own.isNull ? CGRect.zero : own
        let box = [(shown.minX - whole.minX) / whole.width, (shown.minY - whole.minY) / whole.height,
                   shown.width / whole.width, shown.height / whole.height].map { Double($0) * 1000 }
        return ["role": role, "label": Reader.label(element, role: role), "box": box]
    }

    private func clicked() {
        guard let point = CGEvent(source: nil)?.location, let hit = AX.at(point), AX.pid(hit) == pid else { return }
        if let id = AX.windowID(hit), id != window { return }
        flush()
        // the click may land on the text inside a button: go up to the control
        var element: AXUIElement? = hit
        for _ in 0..<8 {
            guard let e = element else { return }
            if AX.string(e, kAXSubroleAttribute) == kAXSecureTextFieldSubrole { return }
            if let role = Reader.roles[AX.string(e, kAXRoleAttribute)] {
                // typing into a field puts the cursor there by itself
                if role != "text field" && role != "text area" { step(["kind": "click", "target": target(e, role: role)]) }
                return
            }
            element = AX.element(AX.value(e, kAXParentAttribute))
        }
    }

    private func focused() -> AXUIElement? {
        guard NSWorkspace.shared.frontmostApplication?.processIdentifier == pid else { return nil }
        let root = AXUIElementCreateApplication(pid)
        guard let e = AX.element(AX.value(root, kAXFocusedUIElementAttribute)) else { return nil }
        if let id = AX.windowID(e), id != window { return nil }
        return e
    }

    private func key(_ event: NSEvent) {
        guard let e = focused() else { return }
        let names: [UInt16: String] = [36: "return", 48: "tab", 53: "escape", 125: "down", 126: "up", 123: "left", 124: "right"]
        let command = event.modifierFlags.contains(.command)
        let shift = event.modifierFlags.contains(.shift)
        let role = Reader.roles[AX.string(e, kAXRoleAttribute)] ?? ""
        let writing = ["text field", "text area", "combo box"].contains(role)

        if command {
            guard let letter = event.charactersIgnoringModifiers?.lowercased(), Input.codes[letter] != nil else { return }
            // copy, paste and undo inside a field end up in its text
            if writing && ["a", "c", "v", "x", "z"].contains(letter) {
                watch(e, role: role)
                return
            }
            flush()
            step(["kind": "key", "key": shift ? "cmd+shift+" + letter : "cmd+" + letter])
            return
        }
        if let name = names[event.keyCode] {
            let moves = ["down", "up", "left", "right"].contains(name)
            if writing && (moves || (name == "return" && role == "text area")) { return }
            flush()
            step(["kind": "key", "key": name])
            return
        }
        if writing { watch(e, role: role) }
    }

    private func watch(_ e: AXUIElement, role: String) {
        if field == nil || !CFEqual(field, e) {
            flush()
            field = e
            secret = AX.string(e, kAXSubroleAttribute) == kAXSecureTextFieldSubrole || IsSecureEventInputEnabled()
            value = ""
        }
        if secret { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.12) { [weak self] in
            guard let self = self, let f = self.field, CFEqual(f, e) else { return }
            let now = AX.string(e, kAXValueAttribute)
            if !now.isEmpty { self.value = now }
        }
    }

    private func flush() {
        guard let e = field else { return }
        field = nil
        let role = Reader.roles[AX.string(e, kAXRoleAttribute)] ?? "text field"
        if secret {
            step(["kind": "type", "secret": true])
            return
        }
        let now = AX.string(e, kAXValueAttribute)
        let text = now.isEmpty ? value : now
        if !text.isEmpty { step(["kind": "type", "target": target(e, role: role), "text": String(text.prefix(5000))]) }
    }
}
