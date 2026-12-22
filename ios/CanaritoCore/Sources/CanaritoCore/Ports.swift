import Foundation

public enum PushEnvironment: String, Codable, Sendable {
    case production, sandbox
}

public struct PairResult: Equatable, Sendable {
    public let deviceID: String
    public let deviceKey: String
    public let receptor: String
    public let language: String

    public init(deviceID: String, deviceKey: String, receptor: String, language: String) {
        self.deviceID = deviceID
        self.deviceKey = deviceKey
        self.receptor = receptor
        self.language = language
    }
}

/// `GET /v1/status`: what the server knows about this phone's coverage right now.
public struct ServerStatus: Equatable, Sendable {
    public let receptor: String
    /// Some receptor covers this phone's position.
    public let covered: Bool
    public let receptorUp: Bool
    /// The push relay answered the server's last push.
    public let relayOK: Bool
    /// The receptor moves with the phone, so the phone's position matters.
    public let following: Bool
    /// Something on the server hears Google for this phone now (4a): the listener's live login on this phone's cell, or
    /// a receptor on an own server. nil from an older own server.
    public let listening: Bool?
    /// Shared server only: the listener's logins are up and its canary and missed-quake checks pass.
    public let channelOK: Bool?
    /// nil from an older server, with no record yet, or when the answer cannot be read. Never part of `isHealthy`.
    public let week: ServerWeek?
    /// Whether Google says that it sends earthquake alerts at this phone's place (4a). nil from an older server.
    public let alertsHere: AlertsHere?

    public enum AlertsHere: String, Sendable { case yes, no, unknown }

    public init(receptor: String, covered: Bool, receptorUp: Bool, relayOK: Bool, following: Bool,
                listening: Bool? = nil, channelOK: Bool? = nil, week: ServerWeek? = nil, alertsHere: AlertsHere? = nil) {
        self.receptor = receptor
        self.covered = covered
        self.receptorUp = receptorUp
        self.relayOK = relayOK
        self.following = following
        self.listening = listening
        self.channelOK = channelOK
        self.week = week
        self.alertsHere = alertsHere
    }

    /// Everything that lets an alert reach this phone is fine. Anything less warns now (design §6).
    public var isHealthy: Bool { covered && receptorUp && relayOK && listening != false && channelOK != false }
}

/// What `/v1/register` gives a phone that joins a shared server (2e): no receptor, no name, no language.
public struct DeviceCredentials: Equatable, Sendable {
    public let deviceID: String
    public let deviceKey: String

    public init(deviceID: String, deviceKey: String) {
        self.deviceID = deviceID
        self.deviceKey = deviceKey
    }
}

/// What the app asks of the relay and of its server (docs/app-contract.md). One port, one adapter
/// (`ServerClient`), and a fake in the app for the Simulator and the UI tests.
public protocol CanaritoService: Sendable {
    /// 2a. The relay seals the APNs token into a handle bound to this server.
    func handle(relay: URL, serverID: String, apnsToken: String, environment: PushEnvironment) async throws(ServerFailure) -> String
    /// 2e. Joining a shared server with no QR. `position` is required by the server.
    func register(server: URL, handle: String, position: RoundedPosition) async throws(ServerFailure) -> DeviceCredentials
    /// 2b.
    func pair(invite: PairingInvite, handle: String, deviceName: String) async throws(ServerFailure) -> PairResult
    /// 2c. A new APNs token gave a new handle.
    func updateHandle(_ handle: String, pairing: Pairing, deviceKey: String) async throws(ServerFailure)
    func removeDevice(pairing: Pairing, deviceKey: String) async throws(ServerFailure)
    /// 3.
    func sendPosition(_ position: RoundedPosition, pairing: Pairing, deviceKey: String) async throws(ServerFailure)
    func status(pairing: Pairing, deviceKey: String) async throws(ServerFailure) -> ServerStatus
    func requestTestAlert(pairing: Pairing, deviceKey: String) async throws(TestAlertFailure)
}

/// Small local state. Same three value kinds as UserDefaults.
public protocol KeyValueStore: Sendable {
    func data(forKey key: String) -> Data?
    func string(forKey key: String) -> String?
    func set(data: Data?, forKey key: String)
    func set(string: String?, forKey key: String)
}

/// The device key: the app's only credential for the server. The Keychain in the app.
public protocol SecretStore: Sendable {
    func secret(forKey key: String) -> String?
    func set(secret: String?, forKey key: String)
}
