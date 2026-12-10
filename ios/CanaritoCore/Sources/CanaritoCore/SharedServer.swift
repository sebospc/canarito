import Foundation

/// The project's shared server (docs/app-contract.md 2e): the app joins it at first launch, with no QR.
public struct SharedServer: Equatable, Sendable {
    public let server: URL
    public let relay: URL
    public let serverID: String

    public init(server: URL, relay: URL, serverID: String) {
        self.server = server
        self.relay = relay
        self.serverID = serverID
    }

    /// nil until the owner picks the address (panel be0ead). With nil the app pairs only by QR, as before.
    public static let `default`: SharedServer? = nil

    /// The shared server has no receptor name and no alert language: its alerts come as keys and are shown
    /// in the phone's language (4b). `receptor` is the name its pushes carry.
    public func pairing(_ credentials: DeviceCredentials) -> Pairing {
        Pairing(server: server, relay: relay, serverID: serverID, deviceID: credentials.deviceID, receptor: "canarito", language: "")
    }

    /// Join with no scan only on a phone with no server, and never after the person left on purpose.
    public static func joinsOnLaunch(_ shared: SharedServer?, pairing: Pairing?, leftOnPurpose: Bool) -> Bool {
        shared != nil && pairing == nil && !leftOnPurpose
    }
}
