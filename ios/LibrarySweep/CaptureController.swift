import ARKit
import CoreImage
import Foundation
import RoomPlan

/// One RoomPlan scan drives the whole sweep. RoomPlan measures the room (walls, floor,
/// furniture) and, through its ARSession, also gives us every camera frame with LiDAR
/// depth, intrinsics and camera pose. So the room measurement and the shelf images come
/// from the same single pass, with no separate measuring step.
///
/// Two outputs per sweep:
/// - live frames (~1 fps, 640 px, upright) for the voice model
/// - keyframes (every 1.5 s, full sensor resolution, sensor orientation) with depth,
///   intrinsics and pose for the background stages. Both are face-redacted on device.
final class CaptureController: NSObject, RoomCaptureViewDelegate {
    struct KeyframePayload {
        let jpeg: Data
        let meta: [String: Any]
        let depth: Data?
        let confidence: Data?
    }

    static var isSupported: Bool { RoomCaptureSession.isSupported }

    var onLiveFrame: ((Data) -> Void)?
    var onKeyframe: ((KeyframePayload) -> Void)?
    var onRoomExport: ((Data) -> Void)?
    var onError: ((String) -> Void)?

    private(set) lazy var view: RoomCaptureView = {
        let v = RoomCaptureView(frame: .zero)
        v.delegate = self
        return v
    }()

    private let encodeQueue = DispatchQueue(label: "capture.encode", qos: .userInitiated)
    private let ciContext = CIContext()
    private var liveTimer: Timer?
    private var keyTimer: Timer?
    private var liveBusy = false
    private var keyBusy = false
    private var startedAt = Date()
    private(set) var running = false

    override init() { super.init() }

    // RoomCaptureViewDelegate inherits NSCoding; the controller is never archived.
    required init?(coder: NSCoder) { super.init() }
    func encode(with coder: NSCoder) {}

    // MARK: - Session control

    func start() {
        guard !running else { return }
        running = true
        startedAt = Date()
        view.captureSession.run(configuration: RoomCaptureSession.Configuration())
        liveTimer = Timer.scheduledTimer(withTimeInterval: 1.0, repeats: true) { [weak self] _ in self?.grabLiveFrame() }
        keyTimer = Timer.scheduledTimer(withTimeInterval: 1.5, repeats: true) { [weak self] _ in self?.grabKeyframe() }
    }

    func stop() {
        guard running else { return }
        running = false
        liveTimer?.invalidate()
        keyTimer?.invalidate()
        view.captureSession.stop()   // RoomPlan then processes the scan and calls didPresent
    }

    // MARK: - RoomCaptureViewDelegate

    func captureView(shouldPresent roomDataForProcessing: CapturedRoomData, error: Error?) -> Bool {
        if let error { onError?("Room scan: \(error.localizedDescription)") }
        return true
    }

    func captureView(didPresent processedResult: CapturedRoom, error: Error?) {
        if let error { onError?("Room processing: \(error.localizedDescription)") }
        do {
            let encoder = JSONEncoder()
            encoder.outputFormatting = [.sortedKeys]
            onRoomExport?(try encoder.encode(processedResult))
        } catch {
            onError?("Room export failed: \(error.localizedDescription)")
        }
    }

    // MARK: - Frames

    private var elapsed: Double { Date().timeIntervalSince(startedAt) }

    private func grabLiveFrame() {
        guard !liveBusy, let frame = view.captureSession.arSession.currentFrame else { return }
        liveBusy = true
        let pixels = frame.capturedImage
        encodeQueue.async { [weak self] in
            guard let self else { return }
            let upright = CIImage(cvPixelBuffer: pixels).oriented(.right)
            let scale = 640 / upright.extent.width
            let small = upright.transformed(by: CGAffineTransform(scaleX: scale, y: scale))
            let (redacted, _) = FaceRedactor.redact(target: small, upright: small, uprightToTarget: .identity)
            let jpeg = self.jpeg(redacted, quality: 0.6)
            DispatchQueue.main.async {
                self.liveBusy = false
                if let jpeg { self.onLiveFrame?(jpeg) }
            }
        }
    }

    private func grabKeyframe() {
        guard !keyBusy, let frame = view.captureSession.arSession.currentFrame else { return }
        keyBusy = true
        // Copy everything we need off the ARFrame now, so ARKit can recycle it.
        let pixels = frame.capturedImage
        let k = frame.camera.intrinsics
        let pose = frame.camera.transform
        let tracking = Self.describe(frame.camera.trackingState)
        let sceneDepth = frame.sceneDepth ?? frame.smoothedSceneDepth
        let depth = sceneDepth.map { Self.copyPlane($0.depthMap, bytesPerPixel: 4) }
        let conf = sceneDepth?.confidenceMap.map { Self.copyPlane($0, bytesPerPixel: 1) }
        let t = elapsed
        let capturedAt = ISO8601DateFormatter().string(from: Date())

        encodeQueue.async { [weak self] in
            guard let self else { return }
            // Keyframes stay in sensor orientation so intrinsics and depth line up with the
            // pixels. Faces are found on the upright view and mapped back.
            let sensor = CIImage(cvPixelBuffer: pixels)
            let toUpright = sensor.orientationTransform(for: .right)
            let upright = sensor.oriented(.right)
            let (redacted, faces) = FaceRedactor.redact(target: sensor, upright: upright,
                                                        uprightToTarget: toUpright.inverted())
            guard let jpeg = self.jpeg(redacted, quality: 0.85) else {
                DispatchQueue.main.async { self.keyBusy = false }
                return
            }
            var meta: [String: Any] = [
                "t_s": (t * 100).rounded() / 100,
                "captured_at": capturedAt,
                // ARKit intrinsics are column-major: fx = [0][0], fy = [1][1], cx = [2][0], cy = [2][1]
                "intrinsics": ["fx": k.columns.0.x, "fy": k.columns.1.y, "cx": k.columns.2.x, "cy": k.columns.2.y],
                "camera_to_world": Self.rowMajor(pose),
                "tracking_state": tracking,
                "display_rotation_cw": 90,
                "faces_redacted": faces,
            ]
            if let depth {
                meta["depth"] = ["width": depth.width, "height": depth.height, "has_confidence": conf != nil]
            }
            let payload = KeyframePayload(jpeg: jpeg, meta: meta, depth: depth?.data, confidence: conf?.data)
            DispatchQueue.main.async {
                self.keyBusy = false
                self.onKeyframe?(payload)
            }
        }
    }

    private func jpeg(_ image: CIImage, quality: CGFloat) -> Data? {
        let options: [CIImageRepresentationOption: Any] = [
            CIImageRepresentationOption(rawValue: kCGImageDestinationLossyCompressionQuality as String): quality,
        ]
        return ciContext.jpegRepresentation(of: image, colorSpace: CGColorSpace(name: CGColorSpace.sRGB)!, options: options)
    }

    // MARK: - Helpers

    private static func copyPlane(_ buffer: CVPixelBuffer, bytesPerPixel: Int) -> (data: Data, width: Int, height: Int) {
        CVPixelBufferLockBaseAddress(buffer, .readOnly)
        defer { CVPixelBufferUnlockBaseAddress(buffer, .readOnly) }
        let w = CVPixelBufferGetWidth(buffer), h = CVPixelBufferGetHeight(buffer)
        let rowBytes = CVPixelBufferGetBytesPerRow(buffer)
        var data = Data(capacity: w * h * bytesPerPixel)
        if let base = CVPixelBufferGetBaseAddress(buffer) {
            for row in 0..<h {   // rows can be padded; copy only the pixels
                data.append(base.advanced(by: row * rowBytes).assumingMemoryBound(to: UInt8.self), count: w * bytesPerPixel)
            }
        }
        return (data, w, h)
    }

    private static func rowMajor(_ m: simd_float4x4) -> [[Float]] {
        let c = [m.columns.0, m.columns.1, m.columns.2, m.columns.3]
        return (0..<4).map { r in c.map { $0[r] } }
    }

    private static func describe(_ state: ARCamera.TrackingState) -> String {
        switch state {
        case .normal: return "normal"
        case .notAvailable: return "not_available"
        case .limited(let reason):
            switch reason {
            case .excessiveMotion: return "limited_excessive_motion"
            case .insufficientFeatures: return "limited_insufficient_features"
            case .initializing: return "limited_initializing"
            case .relocalizing: return "limited_relocalizing"
            @unknown default: return "limited"
            }
        }
    }
}
