// Shortcuts that work in every app. Stop is handled right here.
import AppKit
import Carbon.HIToolbox

final class Hotkeys {
    static let shared = Hotkeys()
    private var keys: [EventHotKeyRef] = []
    private var installed = false
    private(set) var problem = ""

    static func symbols(_ name: String) -> String {
        let marks = ["cmd": "⌘", "ctrl": "⌃", "alt": "⌥", "shift": "⇧", "escape": "Esc", "space": "Space"]
        return name.split(separator: "+").map { marks[String($0)] ?? $0.uppercased() }.joined()
    }

    func set(bar: String?, stop: String) {
        install()
        for key in keys { UnregisterEventHotKey(key) }
        keys = []
        problem = ""
        register(stop, id: 1)
        if let bar = bar { register(bar, id: 2) }
    }

    private func register(_ name: String, id: UInt32) {
        let codes: [String: Int] = ["space": kVK_Space, "escape": kVK_Escape, "m": kVK_ANSI_M, "s": kVK_ANSI_S]
        let parts = name.split(separator: "+").map(String.init)
        guard let last = parts.last, let code = codes[last] else { return }
        var modifiers = 0
        if parts.contains("cmd") { modifiers |= cmdKey }
        if parts.contains("ctrl") { modifiers |= controlKey }
        if parts.contains("alt") { modifiers |= optionKey }
        if parts.contains("shift") { modifiers |= shiftKey }
        var reference: EventHotKeyRef?
        let hotKey = EventHotKeyID(signature: OSType(0x4C41494F), id: id)
        let result = RegisterEventHotKey(UInt32(code), UInt32(modifiers), hotKey, GetApplicationEventTarget(), 0, &reference)
        if result == noErr, let reference = reference {
            keys.append(reference)
        } else {
            problem = "\(Hotkeys.symbols(name)) is used by another app. Pick another shortcut."
        }
    }

    private func install() {
        if installed { return }
        installed = true
        var kind = EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed))
        InstallEventHandler(GetApplicationEventTarget(), { _, event, _ -> OSStatus in
            var id = EventHotKeyID()
            GetEventParameter(event, EventParamName(kEventParamDirectObject), EventParamType(typeEventHotKeyID), nil,
                              MemoryLayout<EventHotKeyID>.size, nil, &id)
            if id.id == 1 {
                Engine.shared.stopNow()
            } else {
                DispatchQueue.main.async { Bar.shared.shortcut() }
            }
            return noErr
        }, 1, &kind, nil, nil)
    }
}
