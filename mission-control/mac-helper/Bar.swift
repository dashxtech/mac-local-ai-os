// The floating bar: ask, talk or start an agent without leaving the app in
// front. It never activates, so voice commands reach the app below it.
import AppKit
import AVFoundation

final class BarPanel: NSPanel {
    override var canBecomeKey: Bool { return true }
    override func cancelOperation(_ sender: Any?) { Bar.shared.close() }
}

final class Bar: NSObject, NSTextFieldDelegate {
    static let shared = Bar()
    private let width: CGFloat = 620
    private var panel: BarPanel?
    private let field = NSTextField()
    private let mode = NSSegmentedControl(labels: ["Chat", "Agent"], trackingMode: .selectOne, target: nil, action: nil)
    private let mic = NSButton()
    private let answer = NSTextField(wrappingLabelWithString: "")
    private let scroll = NSScrollView()
    private let buttons = NSStackView()
    private let stack = NSStackView()
    private let listener = Listener()
    private var scrollHeight: NSLayoutConstraint?
    private var ask = 0
    private var approval: String?

    // MARK: opening

    /// First press opens the bar, the next one starts listening, one more sends.
    func shortcut() {
        guard let panel = panel, panel.isVisible else {
            open()
            return
        }
        micPressed()
    }

    private func open() {
        if panel == nil { build() }
        guard let panel = panel else { return }
        let mouse = NSEvent.mouseLocation
        let screen = NSScreen.screens.first { $0.frame.contains(mouse) } ?? NSScreen.main
        layout()
        if let area = screen?.visibleFrame {
            panel.setFrameTopLeftPoint(NSPoint(x: area.midX - width / 2, y: area.maxY - area.height * 0.22))
        }
        panel.makeKeyAndOrderFront(nil)
        panel.makeFirstResponder(field)
    }

    func close() {
        listener.finish(send: false)
        panel?.orderOut(nil)
        field.stringValue = ""
        setAnswer("")
        showButtons([])
        ask += 1        // a late answer belongs to a closed bar
    }

    private func build() {
        field.placeholderString = "Ask anything, or say \"scroll down\""
        field.font = .systemFont(ofSize: 18)
        field.isBordered = false
        field.drawsBackground = false
        field.focusRingType = .none
        field.target = self
        field.action = #selector(send)
        field.cell?.sendsActionOnEndEditing = false
        field.setContentHuggingPriority(.defaultLow, for: .horizontal)
        mode.selectedSegment = 0
        mic.image = NSImage(systemSymbolName: "mic", accessibilityDescription: "Speak")
        mic.bezelStyle = .circular
        mic.target = self
        mic.action = #selector(micPressed)
        let top = NSStackView(views: [field, mode, mic])
        top.spacing = 10

        answer.font = .systemFont(ofSize: 14)
        answer.isSelectable = true
        answer.preferredMaxLayoutWidth = width - 48
        answer.translatesAutoresizingMaskIntoConstraints = false
        scroll.documentView = answer
        scroll.drawsBackground = false
        scroll.hasVerticalScroller = true
        scroll.autohidesScrollers = true
        scroll.translatesAutoresizingMaskIntoConstraints = false
        scrollHeight = scroll.heightAnchor.constraint(equalToConstant: 0)
        scrollHeight?.isActive = true
        answer.widthAnchor.constraint(equalToConstant: width - 48).isActive = true

        buttons.spacing = 8
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 10
        stack.edgeInsets = NSEdgeInsets(top: 14, left: 18, bottom: 14, right: 18)
        for view in [top, scroll, buttons] as [NSView] { stack.addArrangedSubview(view) }
        top.widthAnchor.constraint(equalToConstant: width - 36).isActive = true
        scroll.widthAnchor.constraint(equalToConstant: width - 36).isActive = true
        scroll.isHidden = true
        buttons.isHidden = true

        let back = NSVisualEffectView()
        back.material = .popover
        back.state = .active
        back.wantsLayer = true
        back.layer?.cornerRadius = 16
        stack.translatesAutoresizingMaskIntoConstraints = false
        back.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.topAnchor.constraint(equalTo: back.topAnchor), stack.bottomAnchor.constraint(equalTo: back.bottomAnchor),
            stack.leadingAnchor.constraint(equalTo: back.leadingAnchor), stack.trailingAnchor.constraint(equalTo: back.trailingAnchor),
        ])
        let new = BarPanel(contentRect: NSRect(x: 0, y: 0, width: width, height: 60),
                           styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        new.contentView = back
        new.isOpaque = false
        new.backgroundColor = .clear
        new.hasShadow = true
        new.level = .floating
        new.hidesOnDeactivate = false
        new.isMovableByWindowBackground = true
        new.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        panel = new
    }

    /// Grows and shrinks downwards, the input line stays where it is.
    private func layout() {
        guard let panel = panel else { return }
        let height = max(58, stack.fittingSize.height)
        let top = panel.frame.maxY
        panel.setFrame(NSRect(x: panel.frame.minX, y: top - height, width: width, height: height), display: true)
    }

    private func setAnswer(_ text: String) {
        answer.stringValue = text
        scroll.isHidden = text.isEmpty
        let needed = answer.sizeThatFits(NSSize(width: width - 48, height: .greatestFiniteMagnitude)).height
        scrollHeight?.constant = min(320, needed)
        layout()
    }

    private func showButtons(_ list: [NSButton]) {
        for view in buttons.arrangedSubviews { view.removeFromSuperview() }
        for button in list { buttons.addArrangedSubview(button) }
        buttons.isHidden = list.isEmpty
        layout()
    }

    // MARK: asking

    private var agentMode: String { return mode.selectedSegment == 1 ? "agent" : "chat" }

    @objc private func send() {
        let text = field.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        if text.isEmpty { return }
        ask += 1
        setAnswer("Thinking…")
        showButtons([])
        Engine.shared.emit(["event": "ask", "id": ask, "text": text, "mode": agentMode])
        field.stringValue = ""
    }

    @objc private func micPressed() {
        if listener.listening {
            listener.finish(send: true)
            return
        }
        switch AVCaptureDevice.authorizationStatus(for: .audio) {
        case .authorized: listen()
        case .notDetermined:
            AVCaptureDevice.requestAccess(for: .audio) { ok in
                DispatchQueue.main.async { if ok { self.listen() } }
            }
        default: setAnswer("Allow the microphone in the app: Settings > Mac control.")
        }
    }

    private func listen() {
        do {
            try listener.start { [weak self] wav in
                guard let self = self else { return }
                self.mic.contentTintColor = nil
                guard let wav = wav else {
                    if self.panel?.isVisible == true { self.setAnswer("") }
                    return
                }
                self.ask += 1
                self.setAnswer("…")
                Engine.shared.emit(["event": "audio", "id": self.ask, "wav": wav.base64EncodedString(), "mode": self.agentMode])
            }
            mic.contentTintColor = .systemRed
            showButtons([])
            setAnswer("Listening…")
        } catch let failure as Failure {
            setAnswer(failure.message)
        } catch {
            setAnswer("The microphone could not be used.")
        }
    }

    // MARK: answers from the backend

    func show(answer m: Message) {
        guard m["ask"] as? Int == ask, panel?.isVisible == true else { return }
        if let heard = m["heard"] as? String {
            setAnswer("“\(heard)”")
            return
        }
        setAnswer(m["text"] as? String ?? "")
        var list: [NSButton] = []
        approval = nil
        if let a = m["approval"] as? Message, let id = a["id"] as? String, a["can_answer"] as? Bool == true {
            approval = id
            let yes = NSButton(title: a["yes"] as? String ?? "Allow", target: self, action: #selector(allow))
            yes.bezelColor = .controlAccentColor
            list = [yes, NSButton(title: "Reject", target: self, action: #selector(reject))]
        }
        if m["task_id"] is String { list.append(NSButton(title: "Open in app", target: self, action: #selector(openApp))) }
        showButtons(list)
    }

    private func decide(_ ok: Bool) {
        guard let id = approval else { return }
        approval = nil
        showButtons([])
        setAnswer(ok ? "Working…" : "Rejected.")
        Engine.shared.emit(["event": "decide", "approval": id, "ok": ok])
    }

    @objc private func allow() { decide(true) }
    @objc private func reject() { decide(false) }
    @objc private func openApp() {
        if let url = URL(string: "http://127.0.0.1:8090/") { NSWorkspace.shared.open(url) }
        close()
    }
}
