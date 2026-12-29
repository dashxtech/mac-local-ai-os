// A picture of one window (never of the whole screen).
import AppKit
import ScreenCaptureKit

private final class Box<T>: @unchecked Sendable {
    var value: T?
    var error: Error?
}

enum Screen {
    static func capture(_ window: CGWindowID, width: Int) throws -> CGImage {
        guard CGPreflightScreenCaptureAccess() else {
            throw Failure("Screen Recording is not allowed for Mac Local AI OS Helper (Settings > Mac control)", "permission")
        }
        let box = Box<CGImage>()
        let done = DispatchSemaphore(value: 0)
        Task.detached {
            do {
                let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false)
                guard let found = content.windows.first(where: { $0.windowID == window }) else {
                    throw Failure("The window is closed", "window_gone")
                }
                let filter = SCContentFilter(desktopIndependentWindow: found)
                let configuration = SCStreamConfiguration()
                let ratio = found.frame.height / max(1, found.frame.width)
                configuration.width = width
                configuration.height = max(1, Int(CGFloat(width) * ratio))
                configuration.showsCursor = false
                configuration.ignoreShadowsSingleWindow = true
                box.value = try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: configuration)
            } catch {
                box.error = error
            }
            done.signal()
        }
        guard done.wait(timeout: .now() + 10) == .success else { throw Failure("The picture took too long", "timeout") }
        if let image = box.value { return image }
        throw box.error ?? Failure("The picture could not be taken")
    }

    static func jpeg(_ image: CGImage) throws -> String {
        let bitmap = NSBitmapImageRep(cgImage: image)
        guard let data = bitmap.representation(using: .jpeg, properties: [.compressionFactor: 0.7]) else {
            throw Failure("The picture could not be saved")
        }
        return data.base64EncodedString()
    }

    /// 16 x 16 grey values around a point (0-1000), to see whether that place changed.
    static func patch(_ image: CGImage, x: Double, y: Double) throws -> [Int] {
        let px = CGFloat(x) / 1000 * CGFloat(image.width)
        let py = CGFloat(y) / 1000 * CGFloat(image.height)
        let area = CGRect(x: px - 24, y: py - 24, width: 48, height: 48)
            .intersection(CGRect(x: 0, y: 0, width: image.width, height: image.height))
        guard !area.isNull, let part = image.cropping(to: area) else { throw Failure("That place is outside the window") }
        var pixels = [UInt8](repeating: 0, count: 256)
        let drawn = pixels.withUnsafeMutableBytes { raw -> Bool in
            guard let context = CGContext(data: raw.baseAddress, width: 16, height: 16, bitsPerComponent: 8,
                                          bytesPerRow: 16, space: CGColorSpaceCreateDeviceGray(),
                                          bitmapInfo: CGImageAlphaInfo.none.rawValue) else { return false }
            context.draw(part, in: CGRect(x: 0, y: 0, width: 16, height: 16))
            return true
        }
        guard drawn else { throw Failure("The picture could not be compared") }
        return pixels.map { Int($0) }
    }
}
