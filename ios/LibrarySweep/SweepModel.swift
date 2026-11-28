import Foundation
import SwiftUI
import UIKit

/// Coordinates one sweep: server session, live socket, audio, RoomPlan capture, uploads.
/// The inventory shown on screen comes only from the server's state messages, so what the
/// user sees is what has actually been recorded.
@MainActor
final class SweepModel: ObservableObject {
    enum Phase: Equatable { case setup, live, finishing, done, failed(String) }

    @Published var phase: Phase = .setup
    @Published var serverURL: String = UserDefaults.standard.string(forKey: "serverURL") ?? "http://192.168.1.10:8000"
    @Published var sweepID = ""
    @Published var liveModel = ""
    @Published var agentLine = ""
    @Published var userLine = ""
    @Published var notice = ""
    @Published var currentShelf = "-"
    @Published var shelves: [String] = []
    @Published var sightings: [String] = []
    @Published var keyframesSaved = 0
    @Published var uploadsFailed = 0
    @Published var depthOnLastKeyframe: Bool?
    @Published var facesBlurred = 0
    @Published var roomExported = false

    let capture = CaptureController()
    private let audio = AudioIO()
    private let socket = LiveSocket()
    private var api: SweepAPI?
    private var pendingUploads = 0

    var supported: Bool { CaptureController.isSupported }

    func start() async {
        let trimmed = serverURL.trimmingCharacters(in: .whitespaces)
        guard let base = URL(string: trimmed), base.scheme?.hasPrefix("http") == true else {
            phase = .failed("Enter the server address, e.g. http://192.168.1.10:8000")
            return
        }
        UserDefaults.standard.set(trimmed, forKey: "serverURL")
        let api = SweepAPI(base: base)
        self.api = api
        do {
            sweepID = try await api.startSweep(device: "\(UIDevice.current.model) iOS \(UIDevice.current.systemVersion)")
        } catch {
            phase = .failed("Could not reach the server: \(error.localizedDescription)")
            return
        }
        wireCapture()
        socket.onMessage = { [weak self] msg in Task { @MainActor in self?.handle(msg) } }
        socket.onClose = { [weak self] reason in Task { @MainActor in self?.socketClosed(reason) } }
        socket.connect(api.liveSocketURL(sweepID))
        phase = .live   // shows the RoomPlan view, which starts the capture
    }

    func beginCapture() { capture.start() }

    func finish() {
        guard phase == .live else { return }
        phase = .finishing
        socket.send(["type": "end"])
        capture.stop()          // RoomPlan processes the scan, then onRoomExport fires
    }

    // MARK: - Capture wiring

    private func wireCapture() {
        capture.onLiveFrame = { [weak self] jpeg in
            self?.socket.send(["type": "frame", "data": jpeg.base64EncodedString()])
        }
        capture.onKeyframe = { [weak self] kf in self?.upload(kf) }
        capture.onRoomExport = { [weak self] json in
            guard let self, let api = self.api else { return }
            Task { @MainActor in
                do {
                    try await api.uploadRoom(sweepID: self.sweepID, json: json)
                    self.roomExported = true
                } catch {
                    self.notice = "Room upload failed: \(error.localizedDescription)"
                }
                self.phase = .done
            }
        }
        capture.onError = { [weak self] message in Task { @MainActor in self?.notice = message } }
    }

    private func upload(_ kf: CaptureController.KeyframePayload) {
        guard let api, pendingUploads < 3 else { uploadsFailed += 1; return }   // drop rather than build a backlog
        pendingUploads += 1
        depthOnLastKeyframe = kf.depth != nil
        facesBlurred += (kf.meta["faces_redacted"] as? Int) ?? 0
        let id = sweepID
        Task { @MainActor in
            defer { pendingUploads -= 1 }
            do { _ = try await api.uploadKeyframe(sweepID: id, kf) } catch { uploadsFailed += 1 }
        }
    }

    // MARK: - Server messages

    private func handle(_ msg: [String: Any]) {
        switch msg["type"] as? String {
        case "ready":
            liveModel = msg["model"] as? String ?? ""
            audio.onMicChunk = { [weak self] pcm in
                self?.socket.send(["type": "audio", "data": pcm.base64EncodedString()])
            }
            do { try audio.start() } catch { notice = "Microphone: \(error.localizedDescription)" }
        case "audio":
            if let b64 = msg["data"] as? String, let data = Data(base64Encoded: b64) { audio.play(pcm16: data) }
        case "interrupted":
            audio.flushPlayback()
        case "transcript":
            let text = msg["text"] as? String ?? ""
            if (msg["speaker"] as? String) == "agent" { agentLine = text } else { userLine = text }
        case "notice":
            notice = msg["text"] as? String ?? ""
        case "state":
            applyState(msg["state"] as? [String: Any] ?? [:])
        case "error":
            notice = msg["message"] as? String ?? "Error"
        default:
            break
        }
    }

    private func applyState(_ state: [String: Any]) {
        if let status = state["status"] as? [String: Any] {
            keyframesSaved = status["keyframes_saved"] as? Int ?? keyframesSaved
            currentShelf = status["current_shelf"] as? String ?? "-"
        }
        if let list = state["shelves"] as? [[String: Any]] {
            shelves = list.map { s in
                let label = s["label"] as? String ?? "?"
                let good = s["good_keyframes"] as? Int ?? 0
                let excluded = (s["excluded"] as? Bool) == true ? " · excluded" : ""
                return "\(label): \(good) sharp\(excluded)"
            }
        }
        if let list = state["sightings"] as? [[String: Any]] {
            sightings = list.map { s in
                let icon = (s["kind"] as? String) == "book" ? "📕" : "▫️"
                return "\(icon) \(s["label"] as? String ?? "")"
            }
        }
    }

    private func socketClosed(_ reason: String) {
        audio.stop()
        if phase == .live { notice = "Connection closed: \(reason)" }
    }
}
