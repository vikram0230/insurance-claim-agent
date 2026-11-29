import Foundation

/// HTTP calls to the claim server on the Mac (claimagent/app/server.py).
struct SweepAPI {
    let base: URL

    enum APIError: LocalizedError {
        case http(Int, String)
        var errorDescription: String? {
            switch self { case .http(let code, let body): return "Server returned \(code): \(body.prefix(200))" }
        }
    }

    var liveSocketURL: (String) -> URL {
        { id in
            var c = URLComponents(url: base, resolvingAgainstBaseURL: false)!
            c.scheme = (c.scheme == "https") ? "wss" : "ws"
            c.path = "/ws/sweeps/\(id)"
            return c.url!
        }
    }

    /// Cheap GET of the server's front page. The first local-network request is what makes
    /// iOS show the Local Network permission prompt, so the app calls this on launch.
    func ping() async throws {
        var req = URLRequest(url: base)
        req.timeoutInterval = 6
        let (_, resp) = try await URLSession.shared.data(for: req)
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(code) else { throw APIError.http(code, "server page") }
    }

    func startSweep(device: String) async throws -> String {
        var req = URLRequest(url: base.appendingPathComponent("api/sweeps"))
        req.timeoutInterval = 8
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try JSONSerialization.data(withJSONObject: ["device": device])
        let json = try await send(req)
        guard let id = json["sweep_id"] as? String else { throw APIError.http(0, "no sweep_id") }
        return id
    }

    func uploadKeyframe(sweepID: String, _ kf: CaptureController.KeyframePayload) async throws -> [String: Any] {
        var form = Multipart()
        form.addFile(name: "image", filename: "keyframe.jpg", type: "image/jpeg", data: kf.jpeg)
        form.addField(name: "meta", value: String(data: try JSONSerialization.data(withJSONObject: kf.meta), encoding: .utf8)!)
        if let d = kf.depth { form.addFile(name: "depth", filename: "depth.f32", type: "application/octet-stream", data: d) }
        if let c = kf.confidence { form.addFile(name: "confidence", filename: "conf.u8", type: "application/octet-stream", data: c) }
        var req = URLRequest(url: base.appendingPathComponent("api/sweeps/\(sweepID)/keyframes"))
        req.httpMethod = "POST"
        req.setValue(form.contentType, forHTTPHeaderField: "Content-Type")
        req.httpBody = form.finish()
        req.timeoutInterval = 20
        return try await send(req)
    }

    func uploadRoom(sweepID: String, json: Data) async throws {
        var req = URLRequest(url: base.appendingPathComponent("api/sweeps/\(sweepID)/room"))
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = json
        req.timeoutInterval = 30
        _ = try await send(req)
    }

    private func send(_ req: URLRequest) async throws -> [String: Any] {
        let (data, resp) = try await URLSession.shared.data(for: req)
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(code) else { throw APIError.http(code, String(data: data, encoding: .utf8) ?? "") }
        return (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] ?? [:]
    }
}

private struct Multipart {
    let boundary = "sweep-\(UUID().uuidString)"
    private var body = Data()
    var contentType: String { "multipart/form-data; boundary=\(boundary)" }

    mutating func addField(name: String, value: String) {
        body.append("--\(boundary)\r\nContent-Disposition: form-data; name=\"\(name)\"\r\n\r\n\(value)\r\n".data(using: .utf8)!)
    }

    mutating func addFile(name: String, filename: String, type: String, data: Data) {
        body.append("--\(boundary)\r\nContent-Disposition: form-data; name=\"\(name)\"; filename=\"\(filename)\"\r\nContent-Type: \(type)\r\n\r\n".data(using: .utf8)!)
        body.append(data)
        body.append("\r\n".data(using: .utf8)!)
    }

    mutating func finish() -> Data {
        body.append("--\(boundary)--\r\n".data(using: .utf8)!)
        return body
    }
}
