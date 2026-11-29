import AVFoundation

/// Microphone in (PCM16 mono 16 kHz, what Gemini Live expects) and agent voice out
/// (PCM16 mono 24 kHz from Gemini Live). Voice processing gives echo cancellation, so the
/// agent's own voice from the speaker is not sent back as the user's speech.
final class AudioIO {
    var onMicChunk: ((Data) -> Void)?

    private let engine = AVAudioEngine()
    private let player = AVAudioPlayerNode()
    private let micFormat = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16_000, channels: 1, interleaved: true)!
    private let voiceFormat = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: 24_000, channels: 1, interleaved: false)!
    private var converter: AVAudioConverter?
    private(set) var running = false

    enum AudioError: LocalizedError {
        case micDenied
        var errorDescription: String? {
            "Microphone access is off. Turn it on in Settings → Privacy & Security → Microphone → Library Sweep."
        }
    }

    /// Ask for the microphone explicitly. Without permission the engine still runs but
    /// records silence, so the agent "can't hear" the user with no error anywhere.
    static func requestPermission() async -> Bool {
        await AVAudioApplication.requestRecordPermission()
    }

    private var chunksSent = 0

    func start() throws {
        guard !running else { return }
        guard AVAudioApplication.shared.recordPermission == .granted else { throw AudioError.micDenied }
        let session = AVAudioSession.sharedInstance()
        try session.setCategory(.playAndRecord, mode: .voiceChat, options: [.defaultToSpeaker, .allowBluetoothHFP])
        try session.setActive(true)

        let input = engine.inputNode
        try? input.setVoiceProcessingEnabled(true)
        let inFormat = input.outputFormat(forBus: 0)
        converter = AVAudioConverter(from: inFormat, to: micFormat)
        NSLog("LibrarySweep audio: input %@, converter %@", inFormat.description, converter == nil ? "FAILED" : "ok")
        input.installTap(onBus: 0, bufferSize: 2048, format: inFormat) { [weak self] buffer, _ in
            self?.forward(buffer, inRate: inFormat.sampleRate)
        }

        engine.attach(player)
        engine.connect(player, to: engine.mainMixerNode, format: voiceFormat)
        try engine.start()
        player.play()
        running = true
    }

    func stop() {
        guard running else { return }
        running = false
        engine.inputNode.removeTap(onBus: 0)
        player.stop()
        engine.stop()
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
    }

    /// Queue one chunk of the agent's voice (little-endian PCM16, 24 kHz).
    func play(pcm16 data: Data) {
        guard running else { return }
        let frames = data.count / 2
        guard frames > 0, let buffer = AVAudioPCMBuffer(pcmFormat: voiceFormat, frameCapacity: AVAudioFrameCount(frames)) else { return }
        buffer.frameLength = AVAudioFrameCount(frames)
        let out = buffer.floatChannelData![0]
        data.withUnsafeBytes { raw in
            let samples = raw.bindMemory(to: Int16.self)
            for i in 0..<frames { out[i] = Float(Int16(littleEndian: samples[i])) / 32768 }
        }
        player.scheduleBuffer(buffer, completionHandler: nil)
    }

    /// The user interrupted: drop whatever the agent had queued.
    func flushPlayback() {
        guard running else { return }
        player.stop()
        player.play()
    }

    private func forward(_ buffer: AVAudioPCMBuffer, inRate: Double) {
        guard let converter else { return }
        let capacity = AVAudioFrameCount(Double(buffer.frameLength) * micFormat.sampleRate / inRate) + 32
        guard let out = AVAudioPCMBuffer(pcmFormat: micFormat, frameCapacity: capacity) else { return }
        var fed = false
        var error: NSError?
        converter.convert(to: out, error: &error) { _, status in
            if fed { status.pointee = .noDataNow; return nil }
            fed = true
            status.pointee = .haveData
            return buffer
        }
        if let error { NSLog("LibrarySweep audio: convert error %@", error) }
        guard error == nil, out.frameLength > 0, let samples = out.int16ChannelData else { return }
        chunksSent += 1
        if chunksSent == 1 || chunksSent % 100 == 0 {
            NSLog("LibrarySweep audio: %d mic chunks sent (%d frames each)", chunksSent, Int(out.frameLength))
        }
        onMicChunk?(Data(bytes: samples[0], count: Int(out.frameLength) * 2))
    }
}
