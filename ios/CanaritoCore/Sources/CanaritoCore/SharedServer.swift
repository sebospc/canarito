import Foundation

/// The project's shared server (docs/app-contract.md 2e): the app joins it at first launch, with no QR.
public struct SharedServer: Equatable, Sendable {
    public let server: URL
    public let relay: URL
    public let serverID: String
    /// Who answers for it (Ley 1581 art. 12(d)), shown on the consent screen and in Settings: the same as the privacy
    /// page. The phone number is a person's own: nowhere else (test_canarito.py checks).
    public let operatorName: String
    public let operatorPlace: String
    public let email: String
    public let phone: String
    /// The date of the privacy policy this build shows. A new date asks everyone again (`ConsentLog`).
    public let policyDate: Date

    public init(server: URL, relay: URL, serverID: String, operatorName: String = "Sebastian Ospina",
                operatorPlace: String = "Medellín, Colombia", email: String = "support@canarito.app",
                phone: String = "+57 3225862723", policyDate: Date) {
        self.server = server
        self.relay = relay
        self.serverID = serverID
        self.operatorName = operatorName
        self.operatorPlace = operatorPlace
        self.email = email
        self.phone = phone
        self.policyDate = policyDate
    }

    /// nil until the policy's day below is in. With nil the app pairs only by QR, as before.
    public static let `default`: SharedServer? = canarito(serverID: relayServerID, policyStart: policyStart)

    /// The server's id at the relay, 32 lowercase hex characters (deploy/RUNBOOK.md 3b). Not a secret.
    static let relayServerID = "fbbfb43b7910721091b0a288b93c982f"

    /// The day the policy applies from: the day the store build is made. Fill it in here and nowhere else, as
    /// `static let policyStart = "YYYY-MM-DD"`; site/build.py reads this line for the privacy page.
    static let policyStart = nil as String?
    #if !DEBUG
    /// A release build does not compile while the day above is empty: nil does not fit in a String.
    private static let releaseNeedsPolicyStart: String = policyStart
    #endif

    /// The project's server, or nil while a value is missing or malformed: half an address would reach every phone.
    /// The two names are compiled into every installed copy, so they never change. They are Canarito's own and
    /// forward to wherever the server and the relay run (forwarder/, deploy/RUNBOOK.md section 8).
    static func canarito(serverID: String?, policyStart: String?) -> SharedServer? {
        guard let serverID, serverID.count == 32, serverID.allSatisfy({ "0123456789abcdef".contains($0) }),
              // Noon UTC: midnight would show as the day before in Colombia.
              let policyStart, let policyDate = try? Date("\(policyStart)T12:00:00Z", strategy: .iso8601)
        else { return nil }
        return SharedServer(server: URL(string: "https://api.canarito.app")!, relay: URL(string: "https://relay.canarito.app")!,
                            serverID: serverID, policyDate: policyDate)
    }

    /// The shared server has no receptor name and no alert language: its alerts come as keys and are shown
    /// in the phone's language (4b). `receptor` is the name its pushes carry.
    public func pairing(_ credentials: DeviceCredentials) -> Pairing {
        Pairing(server: server, relay: relay, serverID: serverID, deviceID: credentials.deviceID, receptor: "canarito", language: "")
    }

    public func isServer(of pairing: Pairing?) -> Bool { pairing?.server == server }
}
