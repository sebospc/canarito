import XCTest
@testable import CanaritoAdapters
@testable import CanaritoCore

private final class StubProtocol: URLProtocol, @unchecked Sendable {
    nonisolated(unsafe) static var handler: (@Sendable (URLRequest) -> (Int, String))?
    nonisolated(unsafe) static var seen: [URLRequest] = []
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func stopLoading() {}
    override func startLoading() {
        var request = self.request
        if request.httpBody == nil, let stream = request.httpBodyStream {
            stream.open()
            var data = Data(); var buffer = [UInt8](repeating: 0, count: 1024)
            while stream.hasBytesAvailable { let n = stream.read(&buffer, maxLength: 1024); if n <= 0 { break }; data.append(buffer, count: n) }
            request.httpBody = data
        }
        Self.seen.append(request)
        let (status, body) = Self.handler?(request) ?? (500, "")
        let response = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: nil, headerFields: nil)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(body.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
}

final class ServerClientTests: XCTestCase {
    private let pairing = Pairing(server: URL(string: "https://canarito.example.org")!, relay: URL(string: "https://relay.example.org")!,
                                  serverID: "s", deviceID: "d", receptor: "casa", language: "es")

    private func client(_ handler: @escaping @Sendable (URLRequest) -> (Int, String)) -> ServerClient {
        StubProtocol.handler = handler
        StubProtocol.seen = []
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [StubProtocol.self]
        return ServerClient(session: URLSession(configuration: configuration))
    }

    func testPairingFollowsTheContractOrder() async throws {
        let client = client { request in
            switch request.url!.path {
            case "/v1/handles": (200, #"{"handle":"H1"}"#)
            case "/v1/pair": (200, #"{"device_id":"d_1","device_key":"KEY","receptor":"casa","language":"en"}"#)
            default: (404, "")
            }
        }
        let invite = try PairingCode.parse("canarito://pair?v=1&server=https%3A%2F%2Fcanarito.example.org&secret=\(String(repeating: "3f", count: 16))&relay=https%3A%2F%2Frelay.example.org&sid=\(String(repeating: "a1", count: 16))")
        let handle = try await client.handle(relay: invite.relay, serverID: invite.serverID, apnsToken: "abcd", environment: .sandbox)
        let result = try await client.pair(invite: invite, handle: handle, deviceName: "iPhone")
        XCTAssertEqual(result, PairResult(deviceID: "d_1", deviceKey: "KEY", receptor: "casa", language: "en"))

        let handlesBody = try JSONSerialization.jsonObject(with: XCTUnwrap(StubProtocol.seen[0].httpBody)) as? [String: String]
        XCTAssertEqual(handlesBody, ["server_id": invite.serverID, "apns_token": "abcd", "environment": "sandbox"])
        XCTAssertEqual(StubProtocol.seen[0].url?.host, "relay.example.org")
        XCTAssertNil(StubProtocol.seen[0].value(forHTTPHeaderField: "Authorization"))
        let pairBody = try JSONSerialization.jsonObject(with: XCTUnwrap(StubProtocol.seen[1].httpBody)) as? [String: String]
        XCTAssertEqual(pairBody?["secret"], invite.secret)
        XCTAssertEqual(pairBody?["handle"], "H1")
    }

    func testPositionIsSentRoundedWithTheBearerKey() async throws {
        let client = client { _ in (204, "") }
        try await client.sendPosition(PositionPolicy.rounded(Fix(lat: 4.71234, lon: -74.07456, timestamp: .now)), pairing: pairing, deviceKey: "KEY")
        let request = StubProtocol.seen[0]
        XCTAssertEqual(request.httpMethod, "POST")
        XCTAssertEqual(request.url?.path, "/v1/position")
        XCTAssertEqual(request.value(forHTTPHeaderField: "Authorization"), "Bearer KEY")
        let body = try JSONSerialization.jsonObject(with: XCTUnwrap(request.httpBody)) as? [String: Double]
        XCTAssertEqual(body, ["lat": 4.71, "lon": -74.07])
    }

    func testErrorsMapToFailures() async {
        let cases: [(Int, String, ServerFailure)] = [
            (403, #"{"error":"bad_secret"}"#, .rejected(code: "bad_secret")),
            (401, #"{"error":"bad_key"}"#, .unauthorized),
            (429, #"{"error":"slow_down"}"#, .tooMany),
            (503, "", .retryLater),
            (400, "not json", .rejected(code: "http_400")),
            // Cloudflare refusing the call before the relay sees it: said as a refusal, not as "could not reach".
            (403, "error code: 1010", .rejected(code: "http_403")),
        ]
        for (status, body, expected) in cases {
            let client = client { _ in (status, body) }
            do {
                try await client.sendPosition(RoundedPosition(lat: 1, lon: 1), pairing: pairing, deviceKey: "K")
                XCTFail("expected \(expected)")
            } catch {
                XCTAssertEqual(error, expected, "\(status)")
            }
        }
    }

    func testStatusIsRead() async throws {
        let client = client { _ in (200, #"{"receptor":"casa","covered":true,"receptor_up":true,"relay_ok":false,"following":false}"#) }
        let status = try await client.status(pairing: pairing, deviceKey: "K")
        XCTAssertEqual(status, ServerStatus(receptor: "casa", covered: true, receptorUp: true, relayOK: false, following: false))
        XCTAssertNil(status.listening, "a self-hosted server does not send it")
    }

    // (b) app-contract 2e
    func testRegisterJoinsTheSharedServerWithNoScan() async throws {
        let client = client { _ in (200, #"{"device_id":"d_1","device_key":"KEY"}"#) }
        let credentials = try await client.register(server: URL(string: "https://shared.example.org")!, handle: "H1",
                                                    position: RoundedPosition(lat: 4.71, lon: -74.07))
        XCTAssertEqual(credentials, DeviceCredentials(deviceID: "d_1", deviceKey: "KEY"))
        let request = StubProtocol.seen[0]
        XCTAssertEqual(request.httpMethod, "POST")
        XCTAssertEqual(request.url?.absoluteString, "https://shared.example.org/v1/register")
        XCTAssertNil(request.value(forHTTPHeaderField: "Authorization"))
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: XCTUnwrap(request.httpBody)) as? [String: Any])
        XCTAssertEqual(body["handle"] as? String, "H1")
        XCTAssertEqual(body["lat"] as? Double, 4.71)
        XCTAssertEqual(body["lon"] as? Double, -74.07)
    }

    // (d) 503 full is its own failure; a 503 with no such body is still a retry.
    func testAFullSharedServerIsNotARetry() async {
        let cases: [(String, ServerFailure)] = [(#"{"error":"full"}"#, .full), ("", .retryLater)]
        for (body, expected) in cases {
            let client = client { _ in (503, body) }
            do {
                _ = try await client.register(server: URL(string: "https://shared.example.org")!, handle: "H",
                                              position: RoundedPosition(lat: 1, lon: 1))
                XCTFail("expected \(expected)")
            } catch {
                XCTAssertEqual(error, expected)
            }
        }
    }

    // (d) a shared server adds listening and channel_ok (4a). An own server has no channel_ok, and an older one no listening.
    func testSharedStatusFieldsAreRead() async throws {
        let client = client { _ in (200, #"{"receptor":"canarito","covered":false,"receptor_up":true,"relay_ok":true,"following":true,"listening":true,"channel_ok":false}"#) }
        let status = try await client.status(pairing: pairing, deviceKey: "K")
        XCTAssertEqual(status.listening, true)
        XCTAssertEqual(status.channelOK, false)
        XCTAssertFalse(status.isHealthy)
    }

    /// cn-nel: a word this app does not know reads as an older server, and `covered` still decides.
    func testAlertsHereIsRead() async throws {
        for (field, expected) in [(#","alerts_here":"no""#, ServerStatus.AlertsHere.no), (#","alerts_here":"unknown""#, .unknown),
                                  (#","alerts_here":"yes""#, .yes), (#","alerts_here":"later""#, nil), ("", nil)] as [(String, ServerStatus.AlertsHere?)] {
            let client = client { _ in (200, #"{"receptor":"canarito","covered":false,"receptor_up":true,"relay_ok":true,"following":true\#(field)}"#) }
            let status = try await client.status(pairing: pairing, deviceKey: "K")
            XCTAssertEqual(status.alertsHere, expected, field)
        }
    }

    private func statusWith(week: String) async throws -> ServerStatus {
        let client = client { _ in (200, #"{"receptor":"casa","covered":true,"receptor_up":true,"relay_ok":true,"following":true,"last_7_days":\#(week)}"#) }
        return try await client.status(pairing: pairing, deviceKey: "K")
    }

    // cn-ijv, app-contract 4d: the example there
    func testTheLastSevenDaysAreRead() async throws {
        let status = try await statusWith(week: """
            {"label": "stable", "since": 1791045200, "percent_up": 99.87, "outage_count": 2,
             "outages": [{"start": 1791648000, "end": null, "kind": "relay", "counted": true},
                         {"start": 1791560000, "end": 1791560540, "kind": "maintenance", "counted": false}],
             "proven": {"at": 1791400000, "by": "alert"}}
            """)
        let outages = [ServerWeek.Outage(start: Date(timeIntervalSince1970: 1_791_648_000), end: nil, cause: .relay, isCounted: true),
                       ServerWeek.Outage(start: Date(timeIntervalSince1970: 1_791_560_000), end: Date(timeIntervalSince1970: 1_791_560_540),
                                         cause: .maintenance, isCounted: false)]
        XCTAssertEqual(status.week, ServerWeek(label: .stable, since: Date(timeIntervalSince1970: 1_791_045_200), outages: outages, outageCount: 2,
                                               proof: ServerWeek.Proof(at: Date(timeIntervalSince1970: 1_791_400_000), source: .alert)))
    }

    func testWordsFromANewerServerReadAsUnknown() async throws {
        let status = try await statusWith(week: """
            {"label": "superb", "since": 1, "outage_count": 1, "outages": [{"start": 1, "end": 2, "kind": "gremlins", "counted": true}],
             "proven": {"at": 3, "by": "oracle"}}
            """)
        XCTAssertEqual(status.week?.label, .unknown)
        XCTAssertEqual(status.week?.outages.first?.cause, .unknown)
        XCTAssertEqual(status.week?.proof?.source, .unknown)
    }

    func testEveryKnownProofIsRead() async throws {
        for (word, source) in [("alert", ServerWeek.Proof.Source.alert), ("canary", .canary), ("witness", .witness)] {
            let status = try await statusWith(week: #"{"label":"stable","since":1,"outage_count":0,"outages":[],"proven":{"at":3,"by":"\#(word)"}}"#)
            XCTAssertEqual(status.week?.proof?.source, source, word)
        }
    }

    /// The week is extra: whatever is wrong in it, the status around it is read, and no week is shown.
    func testAMalformedWeekNeverBreaksTheStatus() async throws {
        let broken = ["null", "7", #""stable""#, "[]", "{}", #"{"label":"stable"}"#,
                      #"{"label":"stable","since":"x","outage_count":0,"outages":[],"proven":null}"#,
                      #"{"label":"stable","since":1e300,"outage_count":0,"outages":[],"proven":null}"#,
                      #"{"label":"stable","since":-5,"outage_count":0,"outages":[],"proven":null}"#,
                      #"{"label":"stable","since":1,"outage_count":1,"outages":[{"start":5}],"proven":null}"#,
                      #"{"label":"stable","since":1,"outage_count":1,"outages":[{"start":5,"end":4,"kind":"off","counted":true}],"proven":null}"#,
                      #"{"label":"stable","since":1,"outage_count":0,"outages":[],"proven":{"at":1e300,"by":"alert"}}"#,
                      #"{"label":"stable","since":1,"outage_count":0,"outages":[],"proven":7}"#]
        for week in broken {
            let status = try await statusWith(week: week)
            XCTAssertNil(status.week, week)
            XCTAssertTrue(status.covered, week)
        }
    }

    func testAnUnreadableStatusIsRejectedNotTrusted() async {
        let client = client { _ in (200, "{}") }
        do { _ = try await client.status(pairing: pairing, deviceKey: "K"); XCTFail("expected failure") } catch {
            XCTAssertEqual(error, .rejected(code: "unreadable_answer"))
        }
    }

    func testTestAlertTooSoon() async {
        let client = client { _ in (429, #"{"error":"slow_down"}"#) }
        do { try await client.requestTestAlert(pairing: pairing, deviceKey: "K"); XCTFail("expected failure") } catch {
            XCTAssertEqual(error, .tooSoon)
        }
    }

    func testNoNetworkIsRetryLater() async {
        let client = client { _ in (0, "") }
        StubProtocol.handler = nil
        let failing = ServerClient(session: URLSession(configuration: { let c = URLSessionConfiguration.ephemeral; c.protocolClasses = []; return c }()))
        _ = client
        do {
            try await failing.sendPosition(RoundedPosition(lat: 1, lon: 1), pairing: Pairing(server: URL(string: "https://nonexistent.invalid")!,
                relay: pairing.relay, serverID: "s", deviceID: "d", receptor: "r", language: "es"), deviceKey: "K")
            XCTFail("expected failure")
        } catch {
            XCTAssertEqual(error, .retryLater)
        }
    }
}
