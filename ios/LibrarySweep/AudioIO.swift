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
        resamplePos = 0
        NSLog("LibrarySweep audio: input %@", inFormat.description)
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

    /// Mic level 0...1 for the on-screen meter (called on the audio thread).
    var onLevel: ((Float) -> Void)?
    private var tapCalls = 0
    private var resamplePos: Double = 0   // fractional read position carried across buffers

    /// Resample the mic tap (Float32, usually 48 kHz, first channel) to PCM16 16 kHz.
    ///
    /// Phone sweep 20261129-000822: with AVAudioConverter fed one buffer per call
    /// (returning .noDataNow afterwards), the engine started and the converter was created,
    /// but not a single chunk came out, so the agent heard nothing. Linear interpolation is
    /// plenty for speech recognition and has no hidden state to starve.
    private func forward(_ buffer: AVAudioPCMBuffer, inRate: Double) {
        tapCalls += 1
        if tapCalls == 1 || tapCalls % 200 == 0 {
            NSLog("LibrarySweep audio: tap call %d, %d frames, %d ch", tapCalls, Int(buffer.frameLength), Int(buffer.format.channelCount))
        }
        guard let channels = buffer.floatChannelData, buffer.frameLength > 0, inRate > 0 else { return }
        let input = channels[0]
        let n = Int(buffer.frameLength)
        let step = inRate / micFormat.sampleRate   // 3.0 for 48 kHz
        var out = [Int16]()
        out.reserveCapacity(Int(Double(n) / step) + 2)
        var sumSquares: Float = 0
        var pos = resamplePos
        while pos < Double(n - 1) {
            let i = Int(pos)
            let frac = Float(pos - Double(i))
            let v = input[i] * (1 - frac) + input[i + 1] * frac
            sumSquares += v * v
            out.append(Int16(max(-1, min(1, v)) * 32767))
            pos += step
        }
        resamplePos = pos - Double(n)   // carry the remainder into the next buffer
        guard !out.isEmpty else { return }
        onLevel?(min(1, sqrt(sumSquares / Float(out.count)) * 8))
        chunksSent += 1
        if chunksSent == 1 || chunksSent % 100 == 0 {
            NSLog("LibrarySweep audio: %d mic chunks sent (%d samples each)", chunksSent, out.count)
        }
        onMicChunk?(out.withUnsafeBufferPointer { Data(buffer: $0) })
    }
}
