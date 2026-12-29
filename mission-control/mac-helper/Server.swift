// JSON lines over a Unix socket. One client at a time; the first line must be
// {"hello": key}.
import AppKit

struct Failure: Error {
    let message: String
    let code: String
    init(_ message: String, _ code: String = "error") {
        self.message = message
        self.code = code
    }
}

typealias Message = [String: Any]

final class Server {
    private let socketPath: String
    private let keyPath: String
    private let engine = Engine.shared
    private let work = DispatchQueue(label: "work")
    private let sendLock = NSLock()
    private var client: Int32 = -1
    private var quitTimer: DispatchWorkItem?

    init(socketPath: String, keyPath: String) {
        self.socketPath = socketPath
        self.keyPath = keyPath
    }

    func start() {
        signal(SIGPIPE, SIG_IGN)
        engine.emit = { [weak self] message in self?.send(message) }
        let thread = Thread { [weak self] in self?.listenForever() }
        thread.stackSize = 1 << 20
        thread.start()
        quitWhenAlone()
    }

    private func listenForever() {
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        var address = sockaddr_un()
        address.sun_family = sa_family_t(AF_UNIX)
        let bytes = Array(socketPath.utf8)
        let room = MemoryLayout.size(ofValue: address.sun_path)
        guard fd >= 0, bytes.count < room else { exit(2) }
        withUnsafeMutableBytes(of: &address.sun_path) { raw in
            raw.copyBytes(from: bytes)
            raw[bytes.count] = 0
        }
        unlink(socketPath)
        umask(0o077)
        let size = socklen_t(MemoryLayout<sockaddr_un>.size)
        let bound = withUnsafePointer(to: &address) { pointer in
            pointer.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(fd, $0, size) }
        }
        guard bound == 0, chmod(socketPath, 0o600) == 0, listen(fd, 4) == 0 else { exit(3) }
        while true {
            let connection = accept(fd, nil, nil)
            if connection < 0 { continue }
            let thread = Thread { [weak self] in self?.serve(connection) }
            thread.start()
        }
    }

    private func keyMatches(_ given: String) -> Bool {
        guard let raw = try? String(contentsOfFile: keyPath, encoding: .utf8) else { return false }
        let expected = Array(raw.trimmingCharacters(in: .whitespacesAndNewlines).utf8)
        let actual = Array(given.utf8)
        guard expected.count >= 64, expected.count == actual.count else { return false }
        var difference: UInt8 = 0
        for i in 0..<expected.count { difference |= expected[i] ^ actual[i] }
        return difference == 0
    }

    private func serve(_ fd: Int32) {
        var uid: uid_t = 0
        var gid: gid_t = 0
        guard getpeereid(fd, &uid, &gid) == 0, uid == getuid() else {
            close(fd)
            return
        }
        var timeout = timeval(tv_sec: 5, tv_usec: 0)
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, socklen_t(MemoryLayout<timeval>.size))
        var buffer = Data()
        guard let first = readLine(fd, &buffer), let hello = parse(first),
              let given = hello["hello"] as? String, keyMatches(given) else {
            write(fd, ["ok": false, "error": "The key does not match"])
            close(fd)
            return
        }
        timeout = timeval(tv_sec: 0, tv_usec: 0)
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, socklen_t(MemoryLayout<timeval>.size))

        sendLock.lock()
        let old = client
        client = fd
        sendLock.unlock()
        if old >= 0 { shutdown(old, SHUT_RDWR) }
        DispatchQueue.main.async { self.quitTimer?.cancel() }
        engine.release()
        write(fd, ["ok": true, "version": "1.0"])

        while let line = readLine(fd, &buffer) {
            guard let message = parse(line) else { continue }
            work.async { self.handle(message) }
        }

        sendLock.lock()
        let current = client == fd
        if current { client = -1 }
        close(fd)
        sendLock.unlock()
        if current {
            // the backend went away: nothing may keep moving
            engine.release()
            DispatchQueue.main.async { self.quitWhenAlone() }
        }
    }

    private func quitWhenAlone() {
        quitTimer?.cancel()
        let item = DispatchWorkItem { NSApplication.shared.terminate(nil) }
        quitTimer = item
        DispatchQueue.main.asyncAfter(deadline: .now() + 90, execute: item)
    }

    private func readLine(_ fd: Int32, _ buffer: inout Data) -> Data? {
        var chunk = [UInt8](repeating: 0, count: 65536)
        while true {
            if let end = buffer.firstIndex(of: 10) {
                let line = buffer.subdata(in: buffer.startIndex..<end)
                buffer.removeSubrange(buffer.startIndex...end)
                return line
            }
            if buffer.count > 4_000_000 { return nil }
            let n = read(fd, &chunk, chunk.count)
            if n <= 0 { return nil }
            buffer.append(contentsOf: chunk[0..<n])
        }
    }

    private func parse(_ data: Data) -> Message? {
        return (try? JSONSerialization.jsonObject(with: data)) as? Message
    }

    private func write(_ fd: Int32, _ message: Message) {
        guard JSONSerialization.isValidJSONObject(message),
              var data = try? JSONSerialization.data(withJSONObject: message) else { return }
        data.append(10)
        data.withUnsafeBytes { raw in
            guard let base = raw.baseAddress else { return }
            var sent = 0
            while sent < raw.count {
                let n = Darwin.write(fd, base + sent, raw.count - sent)
                if n <= 0 { return }
                sent += n
            }
        }
    }

    func send(_ message: Message) {
        sendLock.lock()
        defer { sendLock.unlock() }
        if client >= 0 { write(client, message) }
    }

    private func handle(_ message: Message) {
        guard let id = message["id"] as? Int, let op = message["op"] as? String else { return }
        do {
            let result = try engine.perform(op, message)
            send(["id": id, "ok": true, "result": result])
        } catch let failure as Failure {
            send(["id": id, "ok": false, "error": failure.message, "code": failure.code])
        } catch {
            send(["id": id, "ok": false, "error": error.localizedDescription, "code": "error"])
        }
    }
}
