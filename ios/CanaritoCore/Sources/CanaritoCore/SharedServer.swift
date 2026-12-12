import Foundation

/// The project's shared server (docs/app-contract.md 2e): the app joins it at first launch, with no QR.
public struct SharedServer: Equatable, Sendable {
    public let server: URL
    public let relay: URL
    public let serverID: String
    /// Who answers for it (Ley 1581 art. 12(d)), shown on the consent screen: the same as the privacy page.
    public let operatorName: String
    public let operatorPlace: String
    public let email: String
    public let phone: String
    /// The date of the privacy policy this build shows. A new date asks everyone again (`ConsentLog`).
    public let policyDate: Date

    public init(server: URL, relay: URL, serverID: String, operatorName: String, operatorPlace: String, email: String, phone: String,
                policyDate: Date) {
        self.server = server
        self.relay = relay
        self.serverID = serverID
        self.operatorName = operatorName
        self.operatorPlace = operatorPlace
        self.email = email
        self.phone = phone
        self.policyDate = policyDate
    }

    /// nil until the server is deployed and the owner fills it in (panel be0ead, site/build.py placeholders).
    /// With nil the app pairs only by QR, as before.
    public static let `default`: SharedServer? = nil

    /// The shared server has no receptor name and no alert language: its alerts come as keys and are shown
    /// in the phone's language (4b). `receptor` is the name its pushes carry.
    public func pairing(_ credentials: DeviceCredentials) -> Pairing {
        Pairing(server: server, relay: relay, serverID: serverID, deviceID: credentials.deviceID, receptor: "canarito", language: "")
    }

    public func isServer(of pairing: Pairing?) -> Bool { pairing?.server == server }
}
