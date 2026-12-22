#if DEBUG
import Foundation

/// `-fakeGateway YES` on launch: the app's relay and server calls are answered here, in process, so a
/// Simulator run or a UI test needs no server and can never reach a live host. Answers follow
/// docs/app-contract.md.
final class FakeGateway: URLProtocol, @unchecked Sendable {
    static func makeSession() -> URLSession {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [FakeGateway.self]
        return URLSession(configuration: configuration)
    }

    /// `-statusFailsFor <seconds>`: how long after the join every status read fails. 0 without it.
    private static var isStatusDown: Bool { Date() < joinedAt + UserDefaults.standard.double(forKey: "statusFailsFor") }

    /// `-listensAfter <seconds>`: how long after the join the server starts to listen to the phone's area. 0 without it.
    nonisolated(unsafe) private static var joinedAt = Date.distantPast
    private static var isListening: Bool { Date() >= joinedAt + UserDefaults.standard.double(forKey: "listensAfter") }

    /// `-gatewayWeek YES`: the status says how the last 7 days went, as a server with a record does.
    private static var week: String {
        guard UserDefaults.standard.bool(forKey: "gatewayWeek") else { return "" }
        return #","last_7_days":{"label":"stable","since":1,"percent_up":100,"outage_count":0,"outages":[],"proven":null}"#
    }

    static func answer(method: String, path: String) -> (status: Int, body: String) {
        switch (method, path) {
        case ("POST", "/v1/handles"): (200, #"{"handle":"fake-handle"}"#)
        case ("POST", "/v1/register"): (200, #"{"device_id":"d_shared","device_key":"fake-shared-key"}"#)
        case ("POST", "/v1/pair"): (200, #"{"device_id":"d_fake","device_key":"fake-key","receptor":"casa","language":"es"}"#)
        case ("PUT", "/v1/device"), ("DELETE", "/v1/device"), ("POST", "/v1/position"), ("POST", "/v1/test"): (204, "")
        case ("GET", "/v1/status") where !isListening:
            (200, #"{"receptor":"canarito","covered":false,"receptor_up":true,"relay_ok":true,"following":true,"listening":false,"channel_ok":true}"#)
        case ("GET", "/v1/status"): (200, #"{"receptor":"casa","covered":true,"receptor_up":true,"relay_ok":true,"following":true\#(week)}"#)
        default: (404, #"{"error":"bad_request"}"#)
        }
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func stopLoading() {}

    override func startLoading() {
        guard let url = request.url else { return client?.urlProtocol(self, didFailWithError: URLError(.badURL)) ?? () }
        if url.path == "/v1/register" { Self.joinedAt = Date() }
        // `-statusDelay <seconds>`: a slow status read, so what home shows before its answer can be seen.
        let delay = url.path == "/v1/status" ? UserDefaults.standard.double(forKey: "statusDelay") : 0
        guard delay > 0 else { return answer(url) }
        DispatchQueue.global().asyncAfter(deadline: .now() + delay) { self.answer(url) }
    }

    private func answer(_ url: URL) {
        let (status, body) = url.path == "/v1/status" && Self.isStatusDown
            ? (503, "") : Self.answer(method: request.httpMethod ?? "GET", path: url.path)
        let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(body.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
}
#endif
