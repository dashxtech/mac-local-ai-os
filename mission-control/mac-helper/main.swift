// Mac Local AI OS Helper: the only part of the app that can see and use other
// apps. It obeys one client, the backend, which knows the key in the config
// folder. Everything here is limited to one window, and Stop works without the
// backend.
import AppKit

func argument(_ name: String) -> String? {
    let args = CommandLine.arguments
    guard let i = args.firstIndex(of: name), i + 1 < args.count else { return nil }
    return args[i + 1]
}

guard let socketPath = argument("--socket"), let keyPath = argument("--key") else {
    FileHandle.standardError.write("This app is started by Mac Local AI OS.\n".data(using: .utf8)!)
    exit(1)
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let server = Server(socketPath: socketPath, keyPath: keyPath)
server.start()
app.run()
