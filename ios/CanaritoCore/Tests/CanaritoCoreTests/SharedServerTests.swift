import Synchronization
import XCTest
@testable import CanaritoAdapters
@testable import CanaritoCore

/// Records the calls the shared-server rules make and answers `removeDevice` from a script.
private final class FakeService: CanaritoService {
    let calls = Mutex<[String]>([])
    let removeAnswers = Mutex<[ServerFailure]>([])

    func handle(relay: URL, serverID: String, apnsToken: String, environment: PushEnvironment) async throws(ServerFailure) -> String { "H" }
    func register(server: URL, handle: String, position: RoundedPosition) async throws(ServerFailure) -> DeviceCredentials {
        DeviceCredentials(deviceID: "d", deviceKey: "k")
    }
    func pair(invite: PairingInvite, handle: String, deviceName: String) async throws(ServerFailure) -> PairResult { throw .retryLater }
    func updateHandle(_ handle: String, pairing: Pairing, deviceKey: String) async throws(ServerFailure) {}
    func removeDevice(pairing: Pairing, deviceKey: String) async throws(ServerFailure) {
        calls.withLock { $0.append("delete \(pairing.serverHost) \(deviceKey)") }
        let failure = removeAnswers.withLock { $0.isEmpty ? nil : $0.removeFirst() }
        if let failure { throw failure }
    }
    func sendPosition(_ position: RoundedPosition, pairing: Pairing, deviceKey: String) async throws(ServerFailure) {}
    func status(pairing: Pairing, deviceKey: String) async throws(ServerFailure) -> ServerStatus { throw .retryLater }
    func requestTestAlert(pairing: Pairing, deviceKey: String) async throws(TestAlertFailure) {}
}

final class SharedServerTests: XCTestCase {
    private let now = Date(timeIntervalSince1970: 1_791_650_000)
    private let own = Pairing(server: URL(string: "https://casa.example.org")!, relay: URL(string: "https://relay.example.org")!,
                              serverID: "s", deviceID: "d_old", receptor: "casa", language: "es")
    private let shared = SharedServer.example

    // (b)
    func testWithNoDefaultServerTheAppBehavesAsNow() {
        func screen(_ shared: SharedServer?, pairing: Pairing?, leftShared: Bool = false) -> SetupScreen? {
            SetupScreen.derive(SetupInputs(hasSeenIntro: true, pairing: pairing, shared: shared, consent: .first, leftShared: leftShared))
        }
        XCTAssertEqual(screen(nil, pairing: nil), .pair, "no default server: the QR, as before")
        XCTAssertEqual(screen(shared, pairing: nil), .consent(policyChanged: false))
        XCTAssertNil(screen(shared, pairing: own), "already has a server")
        XCTAssertEqual(screen(shared, pairing: nil, leftShared: true), .pair, "left it on purpose")
        let pairing = shared.pairing(DeviceCredentials(deviceID: "d_1", deviceKey: "k"))
        XCTAssertEqual(pairing.server, shared.server)
        XCTAssertEqual(pairing.serverID, "s2")
        XCTAssertEqual(pairing.receptor, "canarito")
    }

    // cn-31v.33
    func testTheDefaultServerIsWholeOrAbsent() throws {
        let id = String(repeating: "b2", count: 16)
        let server = try XCTUnwrap(SharedServer.canarito(serverID: id, policyStart: "2026-12-20"))
        XCTAssertEqual(server.server.absoluteString, "https://api.canarito.app", "compiled into every copy: never change it")
        XCTAssertEqual(server.relay.absoluteString, "https://relay.canarito.app", "compiled into every copy: never change it")
        XCTAssertEqual(server.serverID, id)
        for zone in ["America/Bogota", "America/Los_Angeles", "Asia/Tokyo"] {
            var calendar = Calendar(identifier: .gregorian)
            calendar.timeZone = try XCTUnwrap(TimeZone(identifier: zone))
            XCTAssertEqual(calendar.component(.day, from: server.policyDate), 20, "the consent screen shows the policy's day in \(zone)")
        }
        XCTAssertNil(SharedServer.canarito(serverID: nil, policyStart: "2026-12-20"))
        XCTAssertNil(SharedServer.canarito(serverID: id, policyStart: nil))
        XCTAssertNil(SharedServer.canarito(serverID: "{SERVER_ID}", policyStart: "2026-12-20"))
        XCTAssertNil(SharedServer.canarito(serverID: id, policyStart: "20 de diciembre"))
        XCTAssertNotNil(SharedServer.canarito(serverID: SharedServer.relayServerID, policyStart: "2026-12-20"), "the relay id is not valid")
        let policyStart: String? = SharedServer.policyStart
        XCTAssertEqual(SharedServer.default == nil, policyStart == nil, "policyStart is filled in and not a YYYY-MM-DD day")
    }

    // (c)
    func testSwitchIsMakeBeforeBreakAndAFailedLeaveIsRetriedAtLaunch() async throws {
        let service = FakeService()
        let store = InMemoryStore()
        let leaves = PendingLeaves(store: store, secrets: store, service: service)

        // A join that fails leaves the old server alone.
        do {
            _ = try await leaves.switchServer(from: own, oldDeviceKey: "OLD") { () async throws(ServerFailure) -> Int in throw .full }
            XCTFail("expected .full")
        } catch {
            XCTAssertEqual(error, .full)
        }
        XCTAssertEqual(service.calls.withLock { $0 }, [])

        // The join worked, the old server did not answer: kept for later.
        service.removeAnswers.withLock { $0 = [.retryLater] }
        let joined = try await leaves.switchServer(from: own, oldDeviceKey: "OLD") { () async throws(ServerFailure) -> String in
            service.calls.withLock { $0.append("join") }
            return "new"
        }
        XCTAssertEqual(joined, "new")
        XCTAssertEqual(service.calls.withLock { $0 }, ["join", "delete casa.example.org OLD"])
        XCTAssertEqual(leaves.pending, [own])

        // Next launch: still down, then up.
        service.removeAnswers.withLock { $0 = [.retryLater] }
        await leaves.retry()
        XCTAssertEqual(leaves.pending, [own])
        await leaves.retry()
        XCTAssertEqual(leaves.pending, [])
        XCTAssertEqual(service.calls.withLock { $0 }.filter { $0.hasPrefix("delete") }.count, 3)
        XCTAssertNil(store.data(forKey: PendingLeaves.key))

        // A server that already forgot the phone (401) is done, not retried.
        service.removeAnswers.withLock { $0 = [.unauthorized] }
        await leaves.leave(own, deviceKey: "OLD")
        XCTAssertEqual(leaves.pending, [])
    }

    // (e)
    func testSilenceWarningMovesAfterAHealthyReadAndWarnsNowOtherwise() {
        func read(_ status: ServerStatus) -> StatusOutcome { .ok(status, at: now) }
        let healthy = ServerStatus(receptor: "canarito", covered: true, receptorUp: true, relayOK: true, following: true,
                                   listening: true, channelOK: true)
        XCTAssertEqual(SilenceWarning.after(read(healthy), shared: true), .warnAt(now + 30 * 3600))
        XCTAssertEqual(SilenceWarning.after(read(healthy), shared: false), .warnAt(now + 8 * 24 * 3600), "an own server keeps the 8 days")

        let channelDown = ServerStatus(receptor: "canarito", covered: false, receptorUp: true, relayOK: true, following: true,
                                       listening: true, channelOK: false)
        XCTAssertEqual(SilenceWarning.after(read(channelDown), shared: true), .warnNow)
        XCTAssertEqual(SilenceWarning.after(read(ServerStatus(receptor: "casa", covered: true, receptorUp: true, relayOK: false,
                                                              following: false)), shared: false), .warnNow)
        XCTAssertEqual(SilenceWarning.after(.notPaired, shared: true), .warnNow)
        XCTAssertEqual(SilenceWarning.after(.failed, shared: true), .keep, "no answer: the scheduled warning is the one that covers it")
        XCTAssertEqual(SilenceWarning.after(.unknown, shared: true), .keep)

        XCTAssertTrue(SilenceWarning.isWake(userInfo: ["aps": ["content-available": 1], "canarito": ["v": 1, "wake": true]]))
        XCTAssertFalse(SilenceWarning.isWake(userInfo: ["aps": ["alert": ["body": "x"]], "canarito": ["id": "a"]]))
    }
}
