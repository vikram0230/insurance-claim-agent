import CoreImage
import Vision

/// Blurs faces before any frame leaves the phone. The brief forbids capturing people, and
/// frames go to a third-party model. Apple Vision runs on device; detection happens on the
/// upright image (where faces are upright and detection is most reliable), and boxes are
/// mapped into the target image's coordinates before blurring.
///
/// OpenCV's Haar detector was tried first on the server and rejected: on our own frames it
/// boxed book spines and a library label and missed a visible face (docs/SWEEP_NOTES.md).
enum FaceRedactor {
    /// - Parameters:
    ///   - target: the image to blur and return.
    ///   - upright: the same picture, upright, used for detection.
    ///   - uprightToTarget: maps upright pixel coordinates to target pixel coordinates.
    /// - Returns: the redacted image and how many faces were blurred.
    static func redact(target: CIImage, upright: CIImage, uprightToTarget: CGAffineTransform) -> (CIImage, Int) {
        let request = VNDetectFaceRectanglesRequest()
        let handler = VNImageRequestHandler(ciImage: upright, options: [:])
        do { try handler.perform([request]) } catch { return (target, 0) }
        guard let faces = request.results, !faces.isEmpty else { return (target, 0) }

        let w = Int(upright.extent.width), h = Int(upright.extent.height)
        var output = target
        for face in faces {
            // Vision boxes are normalised with a bottom-left origin, the same as Core Image.
            var box = VNImageRectForNormalizedRect(face.boundingBox, w, h)
                .offsetBy(dx: upright.extent.minX, dy: upright.extent.minY)
            box = box.insetBy(dx: -box.width * 0.35, dy: -box.height * 0.45)   // cover hair and chin
            let region = box.applying(uprightToTarget).intersection(target.extent)
            guard !region.isNull, region.width > 1 else { continue }
            let blurred = target.clampedToExtent()
                .applyingGaussianBlur(sigma: max(12, Double(region.width) / 5))
                .cropped(to: region)
            output = blurred.composited(over: output)
        }
        return (output.cropped(to: target.extent), faces.count)
    }
}
