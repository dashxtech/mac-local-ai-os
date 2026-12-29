// Reading windows through the macOS accessibility API.
import AppKit
import ApplicationServices

@_silgen_name("_AXUIElementGetWindow")
func _AXUIElementGetWindow(_ element: AXUIElement, _ id: UnsafeMutablePointer<CGWindowID>) -> AXError

enum AX {
    static func value(_ element: AXUIElement, _ name: String) -> CFTypeRef? {
        var out: CFTypeRef?
        return AXUIElementCopyAttributeValue(element, name as CFString, &out) == .success ? out : nil
    }

    static func string(_ element: AXUIElement, _ name: String) -> String {
        return text(value(element, name))
    }

    static func text(_ value: CFTypeRef?) -> String {
        if let s = value as? String { return s }
        if let s = value as? NSAttributedString { return s.string }
        return ""
    }

    static func bool(_ element: AXUIElement, _ name: String) -> Bool? {
        return (value(element, name) as? NSNumber)?.boolValue
    }

    static func element(_ value: CFTypeRef?) -> AXUIElement? {
        guard let value = value, CFGetTypeID(value) == AXUIElementGetTypeID() else { return nil }
        return (value as! AXUIElement)
    }

    static func elements(_ value: CFTypeRef?) -> [AXUIElement] {
        guard let list = value as? [AnyObject] else { return [] }
        return list.compactMap { element($0) }
    }

    static func children(_ element: AXUIElement) -> [AXUIElement] {
        return elements(value(element, kAXChildrenAttribute))
    }

    static func rect(position: CFTypeRef?, size: CFTypeRef?) -> CGRect? {
        guard let position = position, let size = size, CFGetTypeID(position) == AXValueGetTypeID(),
              CFGetTypeID(size) == AXValueGetTypeID() else { return nil }
        var origin = CGPoint.zero
        var extent = CGSize.zero
        guard AXValueGetValue(position as! AXValue, .cgPoint, &origin),
              AXValueGetValue(size as! AXValue, .cgSize, &extent) else { return nil }
        return CGRect(origin: origin, size: extent)
    }

    static func frame(_ element: AXUIElement) -> CGRect? {
        return rect(position: value(element, kAXPositionAttribute), size: value(element, kAXSizeAttribute))
    }

    static func windowID(_ element: AXUIElement) -> CGWindowID? {
        var id = CGWindowID(0)
        return _AXUIElementGetWindow(element, &id) == .success && id != 0 ? id : nil
    }

    static func pid(_ element: AXUIElement) -> pid_t {
        var pid = pid_t(0)
        AXUIElementGetPid(element, &pid)
        return pid
    }

    static func actions(_ element: AXUIElement) -> [String] {
        var names: CFArray?
        guard AXUIElementCopyActionNames(element, &names) == .success else { return [] }
        return (names as? [String]) ?? []
    }

    @discardableResult
    static func set(_ element: AXUIElement, _ name: String, _ value: CFTypeRef) -> Bool {
        return AXUIElementSetAttributeValue(element, name as CFString, value) == .success
    }

    static func at(_ point: CGPoint) -> AXUIElement? {
        var found: AXUIElement?
        let all = AXUIElementCreateSystemWide()
        guard AXUIElementCopyElementAtPosition(all, Float(point.x), Float(point.y), &found) == .success else { return nil }
        return found
    }

    static func windows(_ pid: pid_t) -> [(id: CGWindowID, element: AXUIElement, title: String)] {
        let app = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(app, 3)
        var out: [(id: CGWindowID, element: AXUIElement, title: String)] = []
        for window in elements(value(app, kAXWindowsAttribute)) {
            let subrole = string(window, kAXSubroleAttribute)
            guard subrole == kAXStandardWindowSubrole || subrole == kAXDialogSubrole || subrole.isEmpty,
                  let id = windowID(window) else { continue }
            out.append((id: id, element: window, title: string(window, kAXTitleAttribute)))
        }
        return out
    }
}

/// One control or piece of text in a snapshot.
struct Item {
    let element: AXUIElement
    let role: String
    let label: String
    let value: String
    let enabled: Bool
    let focused: Bool
    let frame: CGRect
}

struct Snapshot {
    let id: Int
    let items: [Item]
    let texts: [(String, CGRect)]
    let url: String
    let secure: Bool
    let hasPage: Bool
    let truncated: Bool
    let window: CGRect
}

/// Walks one window and keeps what a person can see and use.
final class Reader {
    static let roles: [String: String] = [
        "AXButton": "button", "AXLink": "link", "AXTextField": "text field", "AXTextArea": "text area",
        "AXComboBox": "combo box", "AXCheckBox": "checkbox", "AXRadioButton": "radio button",
        "AXPopUpButton": "menu button", "AXMenuButton": "menu button", "AXMenuItem": "menu item",
        "AXSlider": "slider", "AXDisclosureTriangle": "expander", "AXRow": "row", "AXSwitch": "switch",
    ]
    static let attributes: [String] = [
        kAXRoleAttribute, kAXSubroleAttribute, kAXTitleAttribute, kAXDescriptionAttribute, kAXValueAttribute,
        kAXEnabledAttribute, kAXFocusedAttribute, kAXPositionAttribute, kAXSizeAttribute, kAXChildrenAttribute,
        "AXPlaceholderValue", kAXHelpAttribute,
    ]
    private var items: [Item] = []
    private var texts: [(String, CGRect)] = []
    private var url = ""
    private var secure = false
    private var hasPage = false
    private var truncated = false
    private var visited = 0
    private let deadline = Date().addingTimeInterval(4)

    static func read(_ window: AXUIElement, id: Int) throws -> Snapshot {
        guard let frame = AX.frame(window), frame.width > 1, frame.height > 1 else {
            throw Failure("The window is closed or cannot be read", "window_gone")
        }
        let reader = Reader()
        reader.walk(window, clip: frame, depth: 0, silent: false)
        return Snapshot(id: id, items: reader.items, texts: reader.texts, url: reader.url, secure: reader.secure,
                        hasPage: reader.hasPage, truncated: reader.truncated, window: frame)
    }

    private static func attributes(of element: AXUIElement) -> [CFTypeRef?] {
        var raw: CFArray?
        let names = attributes as CFArray
        guard AXUIElementCopyMultipleAttributeValues(element, names, AXCopyMultipleAttributeOptions(), &raw) == .success,
              let list = raw as? [AnyObject], list.count == attributes.count else { return [] }
        return list.map { item in
            // a missing attribute comes back as an AXValue holding an error
            if CFGetTypeID(item) == AXValueGetTypeID(), AXValueGetType(item as! AXValue) == .axError { return nil }
            return item
        }
    }

    private static func clean(_ text: String) -> String {
        let words = text.components(separatedBy: .whitespacesAndNewlines).filter { !$0.isEmpty }
        return String(words.joined(separator: " ").prefix(200))
    }

    /// Text inside a control that has no title of its own.
    static func innerText(_ element: AXUIElement, depth: Int = 0, budget: inout Int) -> String {
        guard depth < 6, budget > 0 else { return "" }
        budget -= 1
        let role = AX.string(element, kAXRoleAttribute)
        if role == "AXStaticText" { return AX.string(element, kAXValueAttribute) }
        if role == "AXImage" { return AX.string(element, kAXDescriptionAttribute) }
        var parts: [String] = []
        for child in AX.children(element).prefix(12) {
            let part = innerText(child, depth: depth + 1, budget: &budget)
            if !part.isEmpty { parts.append(part) }
        }
        return parts.joined(separator: " ")
    }

    static func label(_ element: AXUIElement, role: String, title: String, description: String, placeholder: String,
                      help: String) -> String {
        for text in [title, description] where !clean(text).isEmpty { return clean(text) }
        if let named = AX.element(AX.value(element, kAXTitleUIElementAttribute)) {
            let text = clean(AX.string(named, kAXValueAttribute) + AX.string(named, kAXTitleAttribute))
            if !text.isEmpty { return text }
        }
        if !clean(placeholder).isEmpty { return clean(placeholder) }
        if role != "text field" && role != "text area" && role != "combo box" {
            var budget = 40
            let text = clean(innerText(element, budget: &budget))
            if !text.isEmpty { return text }
        }
        return clean(help)
    }

    static func label(_ element: AXUIElement, role: String) -> String {
        return label(element, role: role, title: AX.string(element, kAXTitleAttribute),
                     description: AX.string(element, kAXDescriptionAttribute),
                     placeholder: AX.string(element, "AXPlaceholderValue"), help: AX.string(element, kAXHelpAttribute))
    }

    private func walk(_ element: AXUIElement, clip: CGRect, depth: Int, silent: Bool) {
        visited += 1
        if visited > 6000 || depth > 80 || Date() > deadline {
            truncated = true
            return
        }
        let a = Reader.attributes(of: element)
        guard !a.isEmpty else { return }
        let rawRole = AX.text(a[0])
        let subrole = AX.text(a[1])
        let frame = AX.rect(position: a[7], size: a[8])
        var visible = clip
        if let frame = frame, frame.width > 0, frame.height > 0 {
            visible = frame.intersection(clip)
            if visible.isNull || visible.width < 1 || visible.height < 1 { return }
        }
        if subrole == kAXSecureTextFieldSubrole {
            secure = true
            return
        }
        if rawRole == "AXWebArea" {
            if !hasPage, let address = a.isEmpty ? nil : AX.value(element, kAXURLAttribute) {
                url = (address as? URL)?.absoluteString ?? AX.text(address)
            }
            hasPage = true
        }
        let title = AX.text(a[2])
        let description = AX.text(a[3])
        var role = Reader.roles[rawRole]
        if role == nil, rawRole == "AXImage" || rawRole == "AXGroup", !(title + description).isEmpty,
           AX.actions(element).contains(kAXPressAction) {
            role = "button"
        }
        var inside = silent
        if let role = role, let frame = frame, frame.width > 1, frame.height > 1 {
            let label = Reader.label(element, role: role, title: title, description: description,
                                     placeholder: AX.text(a[10]), help: AX.text(a[11]))
            var value = ""
            if ["text field", "text area", "combo box"].contains(role) {
                value = String(AX.text(a[4]).prefix(2000))
            } else if ["checkbox", "radio button", "switch"].contains(role), let on = a[4] as? NSNumber {
                value = on.intValue != 0 ? "on" : "off"
            } else if role == "slider", let number = a[4] as? NSNumber {
                value = number.stringValue
            } else if role == "menu button" {
                value = String(AX.text(a[4]).prefix(200))
            }
            items.append(Item(element: element, role: role, label: label, value: value,
                              enabled: (a[5] as? NSNumber)?.boolValue ?? true,
                              focused: (a[6] as? NSNumber)?.boolValue ?? false, frame: visible))
            // the text of a button is its label already; rows and fields keep their children
            if role != "row" && role != "combo box" { inside = true }
            if role == "text field" || role == "text area" { return }
        }
        if rawRole == "AXStaticText" {
            let text = AX.text(a[4]).trimmingCharacters(in: .whitespacesAndNewlines)
            if !inside, !text.isEmpty { texts.append((String(text.prefix(2000)), visible)) }
            return
        }
        for child in AX.elements(a[9]) { walk(child, clip: visible, depth: depth + 1, silent: inside) }
    }
}
