import Foundation

/// JSON messages over one WebSocket to /ws/sweeps/{id} (see claimagent/app/live.py).
final class LiveSocket {
    var onMessage: (([String: Any]) -> Void)?
    var onClose: ((String) -> Void)?

    private var task: URLSessionWebSocketTask?

    func connect(_ url: URL) {
        let t = URLSession.shared.webSocketTask(with: url)
        t.maximumMessageSize = 4 * 1024 * 1024
        task = t
        t.resume()
        receive()
    }

    func send(_ message: [String: Any]) {
        guard let task,
              let data = try? JSONSerialization.data(withJSONObject: message),
              let text = String(data: data, encoding: .utf8) else { return }
        task.send(.string(text)) { _ in }
    }

    func close() {
        task?.cancel(with: .normalClosure, reason: nil)
        task = nil
    }

    private func receive() {
        task?.receive { [weak self] result in
            guard let self else { return }
            switch result {
            case .success(.string(let text)):
                if let data = text.data(using: .utf8),
                   let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] {
                    self.onMessage?(obj)
                }
                self.receive()
            case .success:
                self.receive()
            case .failure(let error):
                self.onClose?(error.localizedDescription)
            }
        }
    }
}
