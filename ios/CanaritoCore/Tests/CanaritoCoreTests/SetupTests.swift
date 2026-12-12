import XCTest
@testable import CanaritoAdapters
@testable import CanaritoCore

extension SharedServer {
    static let example = SharedServer(server: URL(string: "https://shared.example.org")!, relay: URL(string: "https://relay.example.org")!,
                                      serverID: "s2", operatorName: "Nombre", operatorPlace: "Medellín, Colombia",
                                      email: "privacidad@example.org", phone: "+57 300 0000000",
                                      policyDate: Date(timeIntervalSince1970: 1_796_774_400))
}

final class SetupTests: XCTestCase {
    private let shared = SharedServer.example
    private let now = Date(timeIntervalSince1970: 1_796_800_000)
    private var onShared: Pairing { shared.pairing(DeviceCredentials(deviceID: "d_1", deviceKey: "k")) }
    private let own = Pairing(server: URL(string: "https://casa.example.org")!, relay: URL(string: "https://relay.example.org")!,
                              serverID: "s", deviceID: "d_old", receptor: "casa", language: "es")

    private func screen(intro: Bool = true, pairing: Pairing? = nil, consent: ConsentNeed = .none, leftShared: Bool = false,
                        wantsOwn: Bool = false, wantsShared: Bool = false, full: Bool = false) -> SetupScreen? {
        SetupScreen.derive(SetupInputs(hasSeenIntro: intro, pairing: pairing, shared: shared, consent: consent, leftShared: leftShared,
                                       wantsOwnServer: wantsOwn, wantsShared: wantsShared, sharedFull: full))
    }

    // (b) the consent screen comes before /v1/register, after the intro
    func testFirstLaunchAsksForConsentBeforeJoining() {
        XCTAssertEqual(screen(intro: false, consent: .first), .intro)
        XCTAssertEqual(screen(consent: .first), .consent(policyChanged: false))
        XCTAssertEqual(screen(consent: .first, wantsOwn: true), .pair, "«Usar mi propio servidor»")
        XCTAssertEqual(screen(consent: .first, full: true), .full, "(d) 503 full has its own screen")
        XCTAssertNil(screen(pairing: onShared), "joined: home")
    }

    // (c) Settings choices
    func testSettingsCanSwitchEitherWay() {
        XCTAssertEqual(screen(pairing: own, wantsShared: true), .consent(policyChanged: false), "«Usar el servidor por defecto»")
        XCTAssertEqual(screen(pairing: own, wantsShared: true, full: true), .full)
        XCTAssertEqual(screen(pairing: onShared, wantsOwn: true), .pair, "«Usar mi propio servidor»")
        XCTAssertNil(screen(pairing: onShared, wantsShared: true), "already on it")
        XCTAssertEqual(screen(leftShared: true), .pair, "after «Salir de este servidor» it does not join again by itself")
        XCTAssertEqual(screen(leftShared: true, wantsShared: true), .consent(policyChanged: false), "unless asked")
    }

    // (e) a newer policy in the app asks again, before anything else, and only on the shared server
    func testANewerPolicyIsToldBeforeItApplies() {
        XCTAssertEqual(screen(pairing: onShared, consent: .policyChanged), .consent(policyChanged: true))
        XCTAssertEqual(screen(pairing: onShared, consent: .policyChanged, wantsOwn: true), .consent(policyChanged: true))
        XCTAssertNil(screen(pairing: own, consent: .policyChanged), "an own server's policy is not this one")
    }

    // (b) the yes is kept on the phone as proof, with the policy it answered
    func testConsentIsKeptAsProofAndANewPolicyAsksAgain() throws {
        let store = InMemoryStore()
        let log = ConsentLog(store: store)
        XCTAssertEqual(log.need(for: shared), .first)

        log.record(.accepted, to: shared, at: now)
        XCTAssertEqual(log.need(for: shared), .none)
        let proof = try XCTUnwrap(log.acceptance(of: shared))
        XCTAssertEqual(proof, ConsentRecord(answer: .accepted, server: shared.server, policyDate: shared.policyDate, at: now))

        let newer = SharedServer(server: shared.server, relay: shared.relay, serverID: shared.serverID, operatorName: shared.operatorName,
                                 operatorPlace: shared.operatorPlace, email: shared.email, phone: shared.phone,
                                 policyDate: shared.policyDate + 86_400)
        XCTAssertEqual(log.need(for: newer), .policyChanged)

        log.record(.withdrawn, to: shared, at: now + 60)
        XCTAssertEqual(log.need(for: shared), .first, "after leaving, joining again asks again")
        XCTAssertEqual(ConsentLog(store: store).records.map(\.answer), [.accepted, .withdrawn], "every answer is kept, also after leaving")
    }
}
