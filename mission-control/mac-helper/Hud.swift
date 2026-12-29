// The strip at the top of the screen while something controls an app.
import AppKit

final class Hud: NSObject {
    static let shared = Hud()
    var stopKey = "⌃⌥Esc"
    private var panel: NSPanel?

    func show(who: String, app: String) {
        hide()
        let dot = NSTextField(labelWithString: "●")
        dot.textColor = .systemRed
        let label = NSTextField(labelWithString: "\(who) is using \(app)")
        label.font = .systemFont(ofSize: 13, weight: .medium)
        label.lineBreakMode = .byTruncatingTail
        label.widthAnchor.constraint(lessThanOrEqualToConstant: 420).isActive = true
        let stop = NSButton(title: "Stop  \(stopKey)", target: self, action: #selector(stopPressed))
        stop.bezelStyle = .rounded
        stop.bezelColor = .systemRed
        let row = NSStackView(views: [dot, label, stop])
        row.spacing = 8
        row.edgeInsets = NSEdgeInsets(top: 8, left: 14, bottom: 8, right: 10)
        let size = row.fittingSize
        let back = NSVisualEffectView(frame: NSRect(origin: .zero, size: size))
        back.material = .hudWindow
        back.state = .active
        back.wantsLayer = true
        back.layer?.cornerRadius = 12
        row.frame = back.bounds
        row.autoresizingMask = [.width, .height]
        back.addSubview(row)

        let new = NSPanel(contentRect: back.frame, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        new.contentView = back
        new.isOpaque = false
        new.backgroundColor = .clear
        new.level = .statusBar
        new.hidesOnDeactivate = false
        new.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        if let screen = NSScreen.main {
            let area = screen.visibleFrame
            new.setFrameOrigin(NSPoint(x: area.midX - size.width / 2, y: area.maxY - size.height - 6))
        }
        new.orderFrontRegardless()
        panel = new
    }

    func hide() {
        panel?.orderOut(nil)
        panel = nil
    }

    @objc private func stopPressed() { Engine.shared.stopNow() }
}
