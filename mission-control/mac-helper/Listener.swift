// Records one sentence from the microphone and returns it as a 16 kHz WAV.
import AVFoundation

final class Listener {
    private let engine = AVAudioEngine()
    private var samples: [Int16] = []
    private var spoke = false
    private var quiet = 0.0
    private var length = 0.0
    private var floor: Float = 0.005
    private var finished = true
    private var done: ((Data?) -> Void)?

    var listening: Bool { return !finished }

    func start(_ done: @escaping (Data?) -> Void) throws {
        guard finished else { return }
        let input = engine.inputNode
        let from = input.outputFormat(forBus: 0)
        guard from.sampleRate > 0, from.channelCount > 0,
              let to = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16000, channels: 1, interleaved: true),
              let converter = AVAudioConverter(from: from, to: to) else { throw Failure("No microphone was found") }
        samples = []
        spoke = false
        quiet = 0
        length = 0
        floor = 0.005
        finished = false
        self.done = done
        input.installTap(onBus: 0, bufferSize: 2048, format: from) { [weak self] buffer, _ in
            let room = AVAudioFrameCount(Double(buffer.frameLength) * 16000 / from.sampleRate) + 32
            guard let out = AVAudioPCMBuffer(pcmFormat: to, frameCapacity: room) else { return }
            var given = false
            converter.convert(to: out, error: nil) { _, status in
                if given {
                    status.pointee = .noDataNow
                    return nil
                }
                given = true
                status.pointee = .haveData
                return buffer
            }
            guard let data = out.int16ChannelData else { return }
            let part = Array(UnsafeBufferPointer(start: data[0], count: Int(out.frameLength)))
            DispatchQueue.main.async { self?.heard(part) }
        }
        engine.prepare()
        do {
            try engine.start()
        } catch {
            finish(send: false)
            throw error
        }
    }

    private func heard(_ part: [Int16]) {
        guard !finished, !part.isEmpty else { return }
        samples += part
        let seconds = Double(part.count) / 16000
        length += seconds
        var sum: Float = 0
        for s in part {
            let v = Float(s) / 32768
            sum += v * v
        }
        let level = (sum / Float(part.count)).squareRoot()
        if level > max(0.012, floor * 3) {
            spoke = true
            quiet = 0
        } else {
            quiet += seconds
            if !spoke { floor = floor * 0.9 + level * 0.1 }
        }
        if spoke && quiet > 0.6 {
            finish(send: true)
        } else if length > 30 || (!spoke && length > 6) {
            finish(send: spoke)
        }
    }

    func finish(send: Bool) {
        guard !finished else { return }
        finished = true
        engine.inputNode.removeTap(onBus: 0)
        engine.stop()
        let callback = done
        done = nil
        callback?(send ? wav() : nil)
    }

    private func wav() -> Data {
        var data = Data()
        func add<T: FixedWidthInteger>(_ value: T) { withUnsafeBytes(of: value.littleEndian) { data.append(contentsOf: $0) } }
        let bytes = UInt32(samples.count * 2)
        data.append(contentsOf: Array("RIFF".utf8))
        add(UInt32(36) + bytes)
        data.append(contentsOf: Array("WAVEfmt ".utf8))
        add(UInt32(16))
        add(UInt16(1))
        add(UInt16(1))
        add(UInt32(16000))
        add(UInt32(32000))
        add(UInt16(2))
        add(UInt16(16))
        data.append(contentsOf: Array("data".utf8))
        add(bytes)
        for s in samples { add(s) }
        return data
    }
}
