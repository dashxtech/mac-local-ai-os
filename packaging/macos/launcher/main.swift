// Mac Local AI OS launcher (the app people drag to Applications).
//
// First launch: shows a setup window and runs the bundled install.sh (the same
// script as the README one-liner) as the signed-in user, with a progress bar
// and the full log, then opens the setup wizard in the browser.
// Later launches: starts the background service if needed and opens the panel.
// A newer app opened over an older installed copy updates that copy first.
import AppKit

let port = 8090
let panelURL = URL(string: "http://127.0.0.1:\(port)")!
let healthURL = URL(string: "http://127.0.0.1:\(port)/api/v1/health")!
let serviceLabel = "com.dashx.mac-local-ai-os"
let home = FileManager.default.homeDirectoryForCurrentUser
let agentPlist = home.appendingPathComponent("Library/LaunchAgents/\(serviceLabel).plist")
let logDir = home.appendingPathComponent("Library/Logs/Mac Local AI OS")
let logFile = logDir.appendingPathComponent("install.log")

func isRunning(timeout: TimeInterval = 2) -> Bool {
    var req = URLRequest(url: healthURL)
    req.timeoutInterval = timeout
    let done = DispatchSemaphore(value: 0)
    var ok = false
    URLSession.shared.dataTask(with: req) { _, resp, _ in
        ok = (resp as? HTTPURLResponse)?.statusCode == 200
        done.signal()
    }.resume()
    _ = done.wait(timeout: .now() + timeout + 1)
    return ok
}

@discardableResult
func run(_ path: String, _ args: [String]) -> Int32 {
    let p = Process()
    p.executableURL = URL(fileURLWithPath: path)
    p.arguments = args
    p.standardOutput = FileHandle.nullDevice
    p.standardError = FileHandle.nullDevice
    do { try p.run() } catch { return -1 }
    p.waitUntilExit()
    return p.terminationStatus
}

func output(_ path: String, _ args: [String]) -> String {
    let p = Process()
    p.executableURL = URL(fileURLWithPath: path)
    p.arguments = args
    let pipe = Pipe()
    p.standardOutput = pipe
    p.standardError = FileHandle.nullDevice
    do { try p.run() } catch { return "" }
    let data = pipe.fileHandleForReading.readDataToEndOfFile()
    p.waitUntilExit()
    return String(decoding: data, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
}

// The port answers, but not from a program of this macOS account (lsof lists only
// your own): someone else is signed in and runs their copy.
func runsInAnotherAccount() -> Bool {
    return run("/usr/sbin/lsof", ["-nP", "-iTCP:\(port)", "-sTCP:LISTEN"]) != 0
}

let triedKey = "updateTriedForCommit"

// The commit this app carries, when the installed copy is older. Tried once per version.
func newerCommit() -> String? {
    let dir = home.appendingPathComponent("Mac Local AI OS").path
    guard FileManager.default.fileExists(atPath: dir + "/.git"),
          let file = Bundle.main.url(forResource: "commit", withExtension: nil),
          let text = try? String(contentsOf: file, encoding: .utf8) else { return nil }
    let parts = text.split(whereSeparator: { $0 == " " || $0 == "\n" }).map(String.init)
    guard parts.count == 2, let mine = Int(parts[1]),
          UserDefaults.standard.string(forKey: triedKey) != parts[0],
          run("/usr/bin/git", ["-C", dir, "merge-base", "--is-ancestor", parts[0], "HEAD"]) != 0,
          let installed = Int(output("/usr/bin/git", ["-C", dir, "log", "-1", "--format=%ct", "HEAD"])),
          mine > installed else { return nil }
    return parts[0]
}

func startService() {
    let domain = "gui/\(getuid())"
    if run("/bin/launchctl", ["print", "\(domain)/\(serviceLabel)"]) != 0 {
        run("/bin/launchctl", ["bootstrap", domain, agentPlist.path])
    }
    run("/bin/launchctl", ["kickstart", "\(domain)/\(serviceLabel)"])
}

func waitUntilRunning(seconds: Int) -> Bool {
    for _ in 0..<seconds {
        if isRunning(timeout: 1) { return true }
        Thread.sleep(forTimeInterval: 1)
    }
    return false
}

final class SetupController: NSObject, NSWindowDelegate {
    let window: NSWindow
    let title = NSTextField(labelWithString: "Setting up Mac Local AI OS")
    let step = NSTextField(labelWithString: "Getting ready…")
    let hint = NSTextField(wrappingLabelWithString: "")
    let bar = NSProgressIndicator()
    let logView = NSTextView()
    let logScroll = NSScrollView()
    let primary = NSButton(title: "Cancel", target: nil, action: nil)
    let secondary = NSButton(title: "Show details", target: nil, action: nil)
    var process: Process?
    var logHandle: FileHandle?
    var buffer = ""
    var okCount = 0.0
    // about how many "✓" lines install.sh prints on a new Mac
    let expectedSteps = 14.0
    var finished = false
    var updating = false

    override init() {
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 560, height: 220),
                          styleMask: [.titled, .closable, .miniaturizable], backing: .buffered, defer: false)
        super.init()
        window.title = "Mac Local AI OS"
        window.delegate = self
        window.isReleasedWhenClosed = false

        let icon = NSImageView(image: NSApp.applicationIconImage)
        icon.imageScaling = .scaleProportionallyUpOrDown
        title.font = .boldSystemFont(ofSize: 17)
        step.font = .systemFont(ofSize: 13)
        step.lineBreakMode = .byTruncatingTail
        hint.font = .systemFont(ofSize: 12)
        hint.textColor = .secondaryLabelColor
        hint.stringValue = "This takes about 5 to 15 minutes on a new Mac. Everything goes into your own user folder; no password is needed."
        bar.isIndeterminate = false
        bar.minValue = 0; bar.maxValue = 1; bar.doubleValue = 0.02
        bar.style = .bar

        logView.isEditable = false
        logView.font = .monospacedSystemFont(ofSize: 11, weight: .regular)
        logView.textContainerInset = NSSize(width: 6, height: 6)
        logScroll.documentView = logView
        logScroll.hasVerticalScroller = true
        logScroll.borderType = .bezelBorder
        logScroll.isHidden = true
        logView.autoresizingMask = [.width]
        logView.isVerticallyResizable = true
        logView.maxSize = NSSize(width: CGFloat.greatestFiniteMagnitude, height: CGFloat.greatestFiniteMagnitude)

        primary.target = self; primary.action = #selector(primaryClicked)
        primary.keyEquivalent = "\r"
        secondary.target = self; secondary.action = #selector(toggleLog)
        secondary.bezelStyle = .rounded; primary.bezelStyle = .rounded

        let textStack = NSStackView(views: [title, step, bar, hint])
        textStack.orientation = .vertical; textStack.alignment = .leading; textStack.spacing = 8
        let top = NSStackView(views: [icon, textStack])
        top.alignment = .top; top.spacing = 16
        let buttons = NSStackView(views: [NSView(), secondary, primary])
        buttons.spacing = 8
        let root = NSStackView(views: [top, logScroll, buttons])
        root.orientation = .vertical; root.alignment = .leading; root.spacing = 14
        root.edgeInsets = NSEdgeInsets(top: 20, left: 20, bottom: 16, right: 20)
        root.translatesAutoresizingMaskIntoConstraints = false
        window.contentView = NSView()
        window.contentView!.addSubview(root)
        NSLayoutConstraint.activate([
            root.leadingAnchor.constraint(equalTo: window.contentView!.leadingAnchor),
            root.trailingAnchor.constraint(equalTo: window.contentView!.trailingAnchor),
            root.topAnchor.constraint(equalTo: window.contentView!.topAnchor),
            root.bottomAnchor.constraint(equalTo: window.contentView!.bottomAnchor),
            icon.widthAnchor.constraint(equalToConstant: 64), icon.heightAnchor.constraint(equalToConstant: 64),
            textStack.widthAnchor.constraint(equalToConstant: 440),
            bar.widthAnchor.constraint(equalTo: textStack.widthAnchor),
            hint.widthAnchor.constraint(equalTo: textStack.widthAnchor),
            logScroll.widthAnchor.constraint(equalToConstant: 520),
            logScroll.heightAnchor.constraint(equalToConstant: 240),
            buttons.widthAnchor.constraint(equalToConstant: 520),
        ])
        window.center()
    }

    func show() {
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        start()
    }

    func start() {
        finished = false; okCount = 0; buffer = ""
        bar.doubleValue = 0.02
        step.stringValue = "Getting ready…"
        title.stringValue = updating ? "Updating Mac Local AI OS" : "Setting up Mac Local AI OS"
        if updating { hint.stringValue = "This takes a few minutes. Your chats, settings and models stay as they are." }
        primary.title = "Cancel"
        logView.string = ""
        guard let script = Bundle.main.url(forResource: "install", withExtension: "sh") else {
            fail("The installer script is missing from the app. Download Mac Local AI OS again."); return
        }
        try? FileManager.default.createDirectory(at: logDir, withIntermediateDirectories: true)
        FileManager.default.createFile(atPath: logFile.path, contents: nil)
        logHandle = try? FileHandle(forWritingTo: logFile)

        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/zsh")
        p.arguments = [script.path]
        var env = ProcessInfo.processInfo.environment
        let localBin = home.appendingPathComponent(".local/bin").path
        env["PATH"] = "\(localBin):/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
        env["LAIOS_NO_OPEN"] = "1"      // the app opens the browser itself when everything is up
        env["LAIOS_FROM_APP"] = "1"
        env["TERM"] = "dumb"
        p.environment = env
        p.currentDirectoryURL = home
        let pipe = Pipe()
        p.standardOutput = pipe
        p.standardError = pipe
        pipe.fileHandleForReading.readabilityHandler = { [weak self] h in
            let data = h.availableData
            guard !data.isEmpty else { return }
            self?.logHandle?.write(data)
            let text = String(decoding: data, as: UTF8.self)
            DispatchQueue.main.async { self?.consume(text) }
        }
        p.terminationHandler = { [weak self] proc in
            pipe.fileHandleForReading.readabilityHandler = nil
            DispatchQueue.main.async { self?.done(status: proc.terminationStatus) }
        }
        do { try p.run(); process = p } catch { fail("Could not start the installer: \(error.localizedDescription)") }
    }

    static let ansi = try! NSRegularExpression(pattern: "\u{1B}\\[[0-9;?]*[ -/]*[@-~]")

    func consume(_ chunk: String) {
        let clean = SetupController.ansi.stringByReplacingMatches(
            in: chunk, range: NSRange(chunk.startIndex..., in: chunk), withTemplate: "")
        logView.textStorage?.append(NSAttributedString(string: clean, attributes: [
            .font: NSFont.monospacedSystemFont(ofSize: 11, weight: .regular), .foregroundColor: NSColor.labelColor]))
        logView.scrollToEndOfDocument(nil)
        buffer += clean
        while let nl = buffer.firstIndex(of: "\n") {
            let line = buffer[..<nl].trimmingCharacters(in: .whitespaces)
            buffer.removeSubrange(...nl)
            handle(line: line)
        }
    }

    func handle(line: String) {
        guard !line.isEmpty else { return }
        if line.hasPrefix("✓") {
            okCount += 1
            bar.doubleValue = min(0.95, max(bar.doubleValue, okCount / expectedSteps))
        } else if line.hasPrefix("!") || line.hasPrefix("✗") {
            // warnings and errors stay in the log
        } else if !line.hasPrefix(" ") && line.count < 90 && !line.contains("://") {
            step.stringValue = line   // the bold step headings of install.sh
        }
        if line.contains("Command Line Tools") && line.hasPrefix("Installing") {
            hint.stringValue = "macOS shows a window to install Apple's Command Line Tools. Click Install there; this window carries on by itself."
            NSApp.requestUserAttention(.criticalRequest)
        }
    }

    func done(status: Int32) {
        process = nil
        try? logHandle?.close(); logHandle = nil
        if status == 0 {
            step.stringValue = "Starting Mac Local AI OS…"
            DispatchQueue.global().async {
                if !isRunning() { startService() }
                let up = waitUntilRunning(seconds: 60)
                DispatchQueue.main.async {
                    self.finished = true
                    self.bar.doubleValue = 1
                    if up {
                        self.title.stringValue = "Mac Local AI OS is ready"
                        self.step.stringValue = "The setup window opens in your browser."
                        self.hint.stringValue = "Next time, open Mac Local AI OS from Launchpad or Applications."
                        self.primary.title = "Done"
                        NSWorkspace.shared.open(panelURL)
                        DispatchQueue.main.asyncAfter(deadline: .now() + 2.5) { NSApp.terminate(nil) }
                    } else {
                        self.fail("Everything is installed, but the app did not answer yet. Open it again in a minute.")
                    }
                }
            }
        } else if status == 15 || status == 143 {
            NSApp.terminate(nil)  // cancelled
        } else {
            fail("The setup stopped. The details below say why; fix that and click Try again.")
        }
    }

    func fail(_ message: String) {
        finished = true
        title.stringValue = "Setup did not finish"
        step.stringValue = message
        hint.stringValue = "Log: ~/Library/Logs/Mac Local AI OS/install.log"
        primary.title = "Try again"
        if logScroll.isHidden { toggleLog() }
    }

    @objc func primaryClicked() {
        switch primary.title {
        case "Cancel": confirmCancel()
        case "Try again": start()
        default: NSApp.terminate(nil)
        }
    }

    func confirmCancel() {
        let a = NSAlert()
        a.messageText = "Stop the setup?"
        a.informativeText = "You can finish it later by opening Mac Local AI OS again."
        a.addButton(withTitle: "Keep going"); a.addButton(withTitle: "Stop")
        if a.runModal() == .alertSecondButtonReturn {
            process?.interrupt()
            process?.terminate()
            NSApp.terminate(nil)
        }
    }

    @objc func toggleLog() {
        logScroll.isHidden.toggle()
        secondary.title = logScroll.isHidden ? "Show details" : "Hide details"
        window.layoutIfNeeded()
        var f = window.frame
        let size = window.contentView!.fittingSize
        let newH = window.frameRect(forContentRect: NSRect(origin: .zero, size: size)).height
        f.origin.y += f.height - newH; f.size.height = newH
        window.setFrame(f, display: true, animate: true)
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        if process != nil && !finished { confirmCancel(); return false }
        NSApp.terminate(nil); return true
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate {
    var setup: SetupController?

    func applicationDidFinishLaunching(_ note: Notification) {
        if !isRunningFromApplications() && !askToMoveFirst() { NSApp.terminate(nil); return }
        DispatchQueue.global().async {
            let up = isRunning()
            if up && runsInAnotherAccount() {
                DispatchQueue.main.async { self.otherAccount() }
                return
            }
            if let commit = newerCommit() {
                UserDefaults.standard.set(commit, forKey: triedKey)
                DispatchQueue.main.async { self.showSetup(updating: true) }
                return
            }
            if up { self.openAndQuit(); return }
            if FileManager.default.fileExists(atPath: agentPlist.path) {
                startService()
                if waitUntilRunning(seconds: 45) { self.openAndQuit(); return }
            }
            DispatchQueue.main.async { self.showSetup() }   // first launch, or repair
        }
    }

    func openAndQuit() {
        DispatchQueue.main.async {
            NSWorkspace.shared.open(panelURL)
            NSApp.terminate(nil)
        }
    }

    func otherAccount() {
        let a = NSAlert()
        a.messageText = "Mac Local AI OS runs in another account of this Mac"
        a.informativeText = "Only one account can run it at a time. In the other account open Settings > Startup and turn it off, or sign that account out. Then open the app here again."
        a.addButton(withTitle: "OK")
        NSApp.activate(ignoringOtherApps: true)
        a.runModal()
        NSApp.terminate(nil)
    }

    func showSetup(updating: Bool = false) {
        let s = SetupController()
        s.updating = updating
        setup = s
        s.show()
    }

    func isRunningFromApplications() -> Bool {
        let path = Bundle.main.bundlePath
        return !(path.hasPrefix("/Volumes/") || path.contains("/AppTranslocation/"))
    }

    // Started straight from the disk image: ask to drag it to Applications first.
    func askToMoveFirst() -> Bool {
        let a = NSAlert()
        a.messageText = "Move Mac Local AI OS to Applications"
        a.informativeText = "Drag the Mac Local AI OS icon onto the Applications folder in this window, then open it from Applications or Launchpad."
        a.addButton(withTitle: "OK"); a.addButton(withTitle: "Continue anyway")
        NSApp.activate(ignoringOtherApps: true)
        return a.runModal() == .alertSecondButtonReturn
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ app: NSApplication) -> Bool { true }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
