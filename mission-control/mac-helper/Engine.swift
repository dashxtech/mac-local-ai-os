// The operations the backend can ask for. Each one checks that the one chosen
// window is still held; Stop lets go of it at once.
import AppKit
import AVFoundation
import Carbon.HIToolbox

final class Engine {
    static let shared = Engine()

    struct Held {
        let pid: pid_t
        let window: CGWindowID
        let element: AXUIElement
        let bundle: String
        let name: String
    }

    var emit: (Message) -> Void = { _ in }
    private let lock = NSLock()
    private var held: Held?
    private var last: Snapshot?
    private var counter = 0
    private(set) lazy var recorder = Recorder(emit: { [weak self] in self?.emit($0) })

    // MARK: holding one window

    private func current(_ m: Message) throws -> Held {
        lock.lock()
        let h = held
        lock.unlock()
        guard let h = h else { throw Failure("Stopped", "stopped") }
        guard (m["pid"] as? Int).map(pid_t.init) == h.pid, (m["window"] as? Int).map(CGWindowID.init) == h.window else {
            throw Failure("That window is not the chosen one", "wrong_window")
        }
        return h
    }

    private func holds(_ h: Held) -> Bool {
        lock.lock()
        defer { lock.unlock() }
        return held?.window == h.window && held?.pid == h.pid
    }

    func release() {
        lock.lock()
        held = nil
        last = nil
        lock.unlock()
        DispatchQueue.main.async {
            self.recorder.stop()
            Hud.shared.hide()
        }
    }

    /// Stop button or shortcut: lets go first, tells the backend second.
    func stopNow() {
        release()
        emit(["event": "stop"])
    }

    private func locked() -> Bool {
        let session = CGSessionCopyCurrentDictionary() as? [String: Any]
        return (session?["CGSSessionScreenIsLocked"] as? Bool) ?? false
    }

    private func ready() throws {
        guard AXIsProcessTrusted() else {
            throw Failure("Accessibility is not allowed for Mac Local AI OS Helper (Settings > Mac control)", "permission")
        }
        if locked() { throw Failure("This Mac is locked", "locked") }
    }

    // MARK: requests

    func perform(_ op: String, _ m: Message) throws -> Message {
        switch op {
        case "status": return status()
        case "configure": return configure(m)
        case "request_permission": return requestPermission(m["kind"] as? String ?? "")
        case "quit":
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) { NSApplication.shared.terminate(nil) }
            return [:]
        case "end":
            release()
            return [:]
        case "bar":
            DispatchQueue.main.async { Bar.shared.show(answer: m) }
            return [:]
        default: break
        }
        try ready()
        switch op {
        case "find_app": return try findApp(m["name"] as? String ?? "")
        case "open_app": return try openByName(m["name"] as? String ?? "")
        case "begin": return try begin(m)
        case "snapshot": return try snapshot(current(m))
        case "click", "type": return try useControl(op, m, current(m))
        case "click_at": return try clickAt(m, current(m))
        case "type_focused": return try typeFocused(m, current(m))
        case "press": return try press(m, current(m))
        case "scroll":
            let h = try current(m)
            try bringUp(h)
            guard let frame = AX.frame(h.element) else { throw Failure("The window is closed", "window_gone") }
            try Input.checkOnTop(CGPoint(x: frame.midX, y: frame.midY), pid: h.pid, window: h.window)
            try Input.scroll(frame, direction: m["direction"] as? String ?? "down", amount: m["amount"] as? Int ?? 1)
            return [:]
        case "screenshot":
            let h = try current(m)
            let width = max(200, min(2000, m["width"] as? Int ?? 900))
            return ["jpeg": try Screen.jpeg(Screen.capture(h.window, width: width))]
        case "patch":
            let h = try current(m)
            return ["patch": try Screen.patch(Screen.capture(h.window, width: 1000), x: number(m["x"]), y: number(m["y"]))]
        case "front": return try front(m)
        case "record": return try record(m)
        default: throw Failure("Unknown request \(op)")
        }
    }

    private func number(_ value: Any?) -> Double {
        return (value as? NSNumber)?.doubleValue ?? 0
    }

    private func status() -> Message {
        return ["accessibility": AXIsProcessTrusted(), "screen": CGPreflightScreenCaptureAccess(),
                "microphone": AVCaptureDevice.authorizationStatus(for: .audio) == .authorized, "locked": locked(),
                "shortcut_problem": DispatchQueue.main.sync { Hotkeys.shared.problem }]
    }

    private func configure(_ m: Message) -> Message {
        let bar = m["bar"] as? Bool ?? false
        let barKey = m["bar_key"] as? String ?? ""
        let stopKey = m["stop_key"] as? String ?? ""
        DispatchQueue.main.sync {
            Hotkeys.shared.set(bar: bar ? barKey : nil, stop: stopKey)
            Hud.shared.stopKey = Hotkeys.symbols(stopKey)
            if !bar { Bar.shared.close() }
        }
        return [:]
    }

    private func requestPermission(_ kind: String) -> Message {
        func open(_ pane: String) {
            if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?" + pane) {
                NSWorkspace.shared.open(url)
            }
        }
        DispatchQueue.main.async {
            switch kind {
            case "accessibility":
                let prompt = kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String
                if !AXIsProcessTrustedWithOptions([prompt: true] as CFDictionary) { open("Privacy_Accessibility") }
            case "screen":
                if !CGRequestScreenCaptureAccess() { open("Privacy_ScreenCapture") }
            case "microphone":
                if AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined {
                    AVCaptureDevice.requestAccess(for: .audio) { _ in }
                } else {
                    open("Privacy_Microphone")
                }
            default: break
            }
        }
        return [:]
    }

    // MARK: apps

    private func locate(_ name: String) throws -> (url: URL, bundle: String, name: String, running: NSRunningApplication?) {
        let wanted = name.lowercased().trimmingCharacters(in: .whitespaces)
        guard !wanted.isEmpty, !wanted.contains("/") else { throw Failure("No app with that name") }
        for app in NSWorkspace.shared.runningApplications where app.activationPolicy == .regular {
            let names = [app.localizedName, app.bundleIdentifier, app.bundleURL?.deletingPathExtension().lastPathComponent]
            if names.contains(where: { $0?.lowercased() == wanted }), let url = app.bundleURL, let id = app.bundleIdentifier {
                return (url, id, app.localizedName ?? name, app)
            }
        }
        if let url = NSWorkspace.shared.urlForApplication(withBundleIdentifier: name), let id = Bundle(url: url)?.bundleIdentifier {
            return (url, id, title(url), nil)
        }
        let files = FileManager.default
        let home = files.homeDirectoryForCurrentUser.path
        var folders = ["/Applications", "/System/Applications", "/System/Applications/Utilities", "/Applications/Utilities",
                       home + "/Applications", "/System/Cryptexes/App/System/Applications", "/System/Library/CoreServices"]
        for item in (try? files.contentsOfDirectory(atPath: "/Applications")) ?? [] where !item.contains(".") {
            folders.append("/Applications/" + item)
        }
        for folder in folders {
            for item in (try? files.contentsOfDirectory(atPath: folder)) ?? [] where item.hasSuffix(".app") {
                let url = URL(fileURLWithPath: folder).appendingPathComponent(item)
                if String(item.dropLast(4)).lowercased() == wanted || title(url).lowercased() == wanted,
                   let id = Bundle(url: url)?.bundleIdentifier {
                    let running = NSRunningApplication.runningApplications(withBundleIdentifier: id).first
                    return (url, id, title(url), running)
                }
            }
        }
        throw Failure("No app called \"\(name)\" on this Mac", "no_app")
    }

    private func title(_ url: URL) -> String {
        let name = FileManager.default.displayName(atPath: url.path)
        return name.hasSuffix(".app") ? String(name.dropLast(4)) : name
    }

    private func findApp(_ name: String) throws -> Message {
        let app = try locate(name)
        var windows: [Message] = []
        if let running = app.running {
            windows = AX.windows(running.processIdentifier).map { ["id": Int($0.id), "title": $0.title] }
        }
        return ["name": app.name, "bundle": app.bundle, "running": app.running != nil, "windows": windows]
    }

    private func launch(_ url: URL) throws -> NSRunningApplication {
        let done = DispatchSemaphore(value: 0)
        var result: NSRunningApplication?
        let configuration = NSWorkspace.OpenConfiguration()
        configuration.activates = true
        NSWorkspace.shared.openApplication(at: url, configuration: configuration) { app, _ in
            result = app
            done.signal()
        }
        guard done.wait(timeout: .now() + 15) == .success, let app = result else { throw Failure("The app did not open") }
        return app
    }

    private func openByName(_ name: String) throws -> Message {
        let app = try locate(name)
        _ = try launch(app.url)
        return ["name": app.name]
    }

    private func begin(_ m: Message) throws -> Message {
        guard let bundle = m["bundle"] as? String,
              let url = NSWorkspace.shared.urlForApplication(withBundleIdentifier: bundle) else { throw Failure("The app was not found") }
        let wanted = (m["window"] as? Int).map(CGWindowID.init)
        let app = try launch(url)
        guard app.bundleIdentifier == bundle else { throw Failure("A different app opened") }
        let pid = app.processIdentifier
        // Chrome and Electron apps describe their pages only when asked to
        let root = AXUIElementCreateApplication(pid)
        AX.set(root, "AXManualAccessibility", kCFBooleanTrue)
        AX.set(root, "AXEnhancedUserInterface", kCFBooleanTrue)
        var pick: (id: CGWindowID, element: AXUIElement, title: String)?
        let until = Date().addingTimeInterval(12)
        while pick == nil && Date() < until {
            let windows = AX.windows(pid)
            if let wanted = wanted {
                pick = windows.first { $0.id == wanted }
                if pick == nil && !windows.isEmpty { throw Failure("That window is closed. Open the app again.", "window_gone") }
            } else if let main = AX.element(AX.value(root, kAXFocusedWindowAttribute)), let id = AX.windowID(main) {
                pick = windows.first { $0.id == id } ?? windows.first
            } else {
                pick = windows.first
            }
            if pick == nil { usleep(300_000) }
        }
        guard let window = pick else { throw Failure("The app has no window open") }
        let name = app.localizedName ?? title(url)
        let new = Held(pid: pid, window: window.id, element: window.element, bundle: bundle, name: name)
        lock.lock()
        held = new
        last = nil
        lock.unlock()
        let who = m["who"] as? String ?? "An agent"
        DispatchQueue.main.async { Hud.shared.show(who: who, app: name) }
        try bringUp(new)
        usleep(400_000)      // time for the page to describe itself
        return ["app": name, "bundle": bundle, "pid": Int(pid), "window": Int(window.id), "title": window.title]
    }

    private func bringUp(_ h: Held) throws {
        guard let app = NSRunningApplication(processIdentifier: h.pid), !app.isTerminated else {
            throw Failure("\(h.name) was closed", "window_gone")
        }
        if NSWorkspace.shared.frontmostApplication?.processIdentifier != h.pid {
            app.activate(options: [])
            AX.set(AXUIElementCreateApplication(h.pid), kAXFrontmostAttribute, kCFBooleanTrue)
        }
        AXUIElementPerformAction(h.element, kAXRaiseAction as CFString)
        AX.set(h.element, kAXMainAttribute, kCFBooleanTrue)
        for _ in 0..<20 where NSWorkspace.shared.frontmostApplication?.processIdentifier != h.pid { usleep(50_000) }
    }

    /// Keys go to the app's focused window, so that must be the chosen one.
    private func checkFocus(_ h: Held) throws {
        guard holds(h) else { throw Failure("Stopped", "stopped") }
        let root = AXUIElementCreateApplication(h.pid)
        guard let window = AX.element(AX.value(root, kAXFocusedWindowAttribute)) else { throw Failure("The window lost the keyboard") }
        if AX.windowID(window) == h.window { return }
        // a sheet or pop-over that belongs to the window
        if let parent = AX.element(AX.value(window, kAXParentAttribute)), AX.windowID(parent) == h.window { return }
        throw Failure("Another window of \(h.name) is in front, so nothing was typed", "wrong_window")
    }

    // MARK: looking

    private func box(_ frame: CGRect, in window: CGRect) -> [Double] {
        func part(_ value: CGFloat, _ whole: CGFloat) -> Double { return (Double(value / whole) * 10000).rounded() / 10 }
        return [part(frame.minX - window.minX, window.width), part(frame.minY - window.minY, window.height),
                part(frame.width, window.width), part(frame.height, window.height)]
    }

    private func snapshot(_ h: Held) throws -> Message {
        counter += 1
        let s = try Reader.read(h.element, id: counter)
        lock.lock()
        last = s
        lock.unlock()
        let elements: [Message] = s.items.prefix(400).enumerated().map { index, item in
            return ["n": index + 1, "role": item.role, "label": item.label, "value": item.value, "enabled": item.enabled,
                    "focused": item.focused, "box": box(item.frame, in: s.window)] as Message
        }
        let texts: [Message] = s.texts.prefix(600).map { ["t": $0.0, "box": box($0.1, in: s.window)] as Message }
        return ["id": s.id, "app": h.name, "bundle": h.bundle, "pid": Int(h.pid),
                "window": ["id": Int(h.window), "title": AX.string(h.element, kAXTitleAttribute)] as Message,
                "url": s.url, "no_page": !s.hasPage, "secure": s.secure,
                "elements": elements, "texts": texts, "truncated": s.truncated || s.items.count > 400]
    }

    // MARK: acting

    private func useControl(_ op: String, _ m: Message, _ h: Held) throws -> Message {
        lock.lock()
        let s = last
        lock.unlock()
        guard let s = s, m["snapshot"] as? Int == s.id, let n = m["n"] as? Int, n >= 1, n <= s.items.count else {
            throw Failure("The window changed, so nothing was done", "changed")
        }
        let item = s.items[n - 1]
        // the element itself must still be what the user said yes to
        guard item.role == m["role"] as? String, item.label == m["label"] as? String,
              Reader.label(item.element, role: item.role) == item.label, AX.windowID(item.element) ?? h.window == h.window else {
            throw Failure("The window changed, so nothing was done", "changed")
        }
        try bringUp(h)
        guard holds(h) else { throw Failure("Stopped", "stopped") }
        if op == "click" {
            try click(item, h)
            return [:]
        }
        AX.set(item.element, kAXFocusedAttribute, kCFBooleanTrue)
        usleep(120_000)
        if AX.bool(item.element, kAXFocusedAttribute) != true {
            try mouse(item.element, h)
            usleep(150_000)
        }
        guard AX.bool(item.element, kAXFocusedAttribute) == true else {
            throw Failure("The field did not take the cursor, so nothing was typed", "focus")
        }
        let old = AX.string(item.element, kAXValueAttribute)
        if !old.isEmpty {
            var range = CFRange(location: 0, length: old.utf16.count)
            var selected = false
            if let all = AXValueCreate(.cfRange, &range) { selected = AX.set(item.element, kAXSelectedTextRangeAttribute, all) }
            if !selected {
                try checkFocus(h)
                try Input.press("cmd+a", pid: h.pid)
            }
        }
        try enter(m, h)
        return [:]
    }

    private func enter(_ m: Message, _ h: Held) throws {
        try checkFocus(h)
        try Input.type(m["text"] as? String ?? "", pid: h.pid, stillAllowed: { self.holds(h) })
        if m["submit"] as? Bool == true {
            usleep(150_000)
            try checkFocus(h)
            try Input.press("return", pid: h.pid)
        }
    }

    private func click(_ item: Item, _ h: Held) throws {
        if item.role == "text field" || item.role == "text area" {
            if AX.set(item.element, kAXFocusedAttribute, kCFBooleanTrue) { return }
        } else if item.role == "row" {
            if AX.set(item.element, kAXSelectedAttribute, kCFBooleanTrue) { return }
        } else if AX.actions(item.element).contains(kAXPressAction) {
            let result = AXUIElementPerformAction(item.element, kAXPressAction as CFString)
            // "cannot complete" often means the press opened a menu or dialog: do not click twice
            if result == .success || result == .cannotComplete { return }
        }
        try mouse(item.element, h)
    }

    private func mouse(_ element: AXUIElement, _ h: Held) throws {
        guard let frame = AX.frame(element), let window = AX.frame(h.element) else { throw Failure("The control is gone", "changed") }
        let visible = frame.intersection(window)
        guard !visible.isNull, visible.width > 0, visible.height > 0 else { throw Failure("The control is not visible", "changed") }
        let point = CGPoint(x: visible.midX, y: visible.midY)
        try Input.checkOnTop(point, pid: h.pid, window: h.window)
        guard holds(h) else { throw Failure("Stopped", "stopped") }
        try Input.click(point)
    }

    private func clickAt(_ m: Message, _ h: Held) throws -> Message {
        try bringUp(h)
        guard let window = AX.frame(h.element) else { throw Failure("The window is closed", "window_gone") }
        let x = number(m["x"]), y = number(m["y"])
        guard (0...1000).contains(x), (0...1000).contains(y) else { throw Failure("That place is outside the window") }
        let point = CGPoint(x: window.minX + window.width * CGFloat(x) / 1000, y: window.minY + window.height * CGFloat(y) / 1000)
        try Input.checkOnTop(point, pid: h.pid, window: h.window)
        guard holds(h) else { throw Failure("Stopped", "stopped") }
        try Input.click(point)
        return [:]
    }

    private func typeFocused(_ m: Message, _ h: Held) throws -> Message {
        try enter(m, h)
        return [:]
    }

    private func press(_ m: Message, _ h: Held) throws -> Message {
        try bringUp(h)
        try checkFocus(h)
        try Input.press(m["key"] as? String ?? "", pid: h.pid)
        return [:]
    }

    /// Voice commands: scroll or a harmless shortcut in the app in front.
    private func front(_ m: Message) throws -> Message {
        guard let app = NSWorkspace.shared.frontmostApplication, let bundle = app.bundleIdentifier,
              app.processIdentifier != getpid() else { throw Failure("No app is in front") }
        let pid = app.processIdentifier
        if m["do"] as? String == "scroll" {
            let root = AXUIElementCreateApplication(pid)
            guard let window = AX.element(AX.value(root, kAXFocusedWindowAttribute)), let frame = AX.frame(window) else {
                throw Failure("\(app.localizedName ?? "The app") has no window to scroll")
            }
            try Input.scroll(frame, direction: m["direction"] as? String ?? "down", amount: m["amount"] as? Int ?? 1)
            return [:]
        }
        let blocked = (m["blocked"] as? [String] ?? []).map { $0.lowercased() }
        if blocked.contains(bundle.lowercased()) { throw Failure("Voice shortcuts are off in \(app.localizedName ?? "this app")") }
        try Input.press(m["key"] as? String ?? "", pid: pid)
        return [:]
    }

    private func record(_ m: Message) throws -> Message {
        if m["on"] as? Bool == true {
            let h = try current(m)
            DispatchQueue.main.sync { recorder.start(pid: h.pid, window: h.window, frame: { AX.frame(h.element) }) }
        } else {
            DispatchQueue.main.sync { recorder.stop() }
        }
        return [:]
    }
}
