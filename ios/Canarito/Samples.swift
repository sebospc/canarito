import CanaritoCore
import Foundation

/// `-state <name>` on launch shows a sample screen, for Simulator screenshots and the audit. Debug
/// builds only: in Release every property is nil or false, so no sample can reach a person.
enum Samples {
    #if DEBUG
    private static let name = UserDefaults.standard.string(forKey: "state")
    static var fakeGateway: Bool { UserDefaults.standard.bool(forKey: "fakeGateway") }
    /// Apple answers every push registration with a made-up token, or with a failure, which wins.
    static var fakeToken: Bool { UserDefaults.standard.bool(forKey: "fakeToken") }
    static var failingToken: Bool { UserDefaults.standard.bool(forKey: "failingToken") }
    /// A sample screen or a fake gateway: the real server must not show up in it, or a UI test would join it.
    static var isUsed: Bool { name != nil || fakeGateway }
    /// A rounded position before any fix, so `/v1/register` can run on a Simulator with no location set.
    static var fakePosition: Bool { UserDefaults.standard.bool(forKey: "fakePosition") }
    /// Location is on and no reading ever comes, whatever place the Simulator has set.
    static var noPosition: Bool { UserDefaults.standard.bool(forKey: "noPosition") }
    /// `-sharedServer YES`, or any shared-server sample: the Canarito server at addresses that do not exist, so
    /// no sample or UI test can reach the real one. With `-fakeGateway YES` the whole join runs in process.
    static var sharedServer: SharedServer? {
        guard UserDefaults.standard.bool(forKey: "sharedServer") || isShared || sharedNames.contains(name ?? "") else { return nil }
        return SharedServer(server: URL(string: "https://shared.example.org")!, relay: URL(string: "https://relay.example.org")!,
                            serverID: String(repeating: "b2", count: 16),
                            // The same day at every launch, or a joined phone would be asked again.
                            policyDate: SharedServer.default?.policyDate ?? Date(timeIntervalSince1970: 1_796_774_400))
    }
    private static let sharedNames: Set<String> = ["consent", "consent-changed", "full"]
    /// `shared`, or `shared-` and a home state: that state on the shared server.
    static var isShared: Bool { name == "shared" || name?.hasPrefix("shared-") == true }

    private static let sentAt = Date()
    /// The receptor writes the alert in its own language, so the sample follows the phone's.
    private static let isEnglish = Bundle.main.preferredLocalizations.first?.hasPrefix("en") == true
    private static let sampleAlert = EarthquakeAlert(id: "sample", title: isEnglish ? "Earthquake alert" : "Alerta de sismo",
                                                     body: isEnglish ? "Earthquake M5.4 near your area. Protect yourself now." : "Sismo M5.4 cerca de tu zona. Protégete ahora.",
                                                     magnitude: 5.4, occurredAt: sentAt - 3, sentAt: sentAt)
    private static func status(covered: Bool = true, receptorUp: Bool = true, relayOK: Bool = true) -> ServerStatus {
        ServerStatus(receptor: "casa", covered: covered, receptorUp: receptorUp, relayOK: relayOK, following: true)
    }

    static var state: HomeState? {
        switch name {
        case "covered", "travel-warning", "location-off": .covered
        case "not-covered", "shared-not-listening": .notCovered
        case "shared": .covered
        case "checking", "shared-checking": .checking
        case "shared-starting": .starting
        case "alert", "after": .alert(sampleAlert)
        case "alert-late":
            .alert(EarthquakeAlert(id: "late", title: "Alerta de sismo", body: "Sismo M4.8 cerca de tu zona.", magnitude: 4.8,
                                   occurredAt: sentAt - 95, sentAt: sentAt, isLate: true))
        case "alert-test":
            .alert(EarthquakeAlert(id: "test", title: "Aviso de prueba", body: "Esto es una prueba.", sentAt: sentAt, isTest: true))
        case "alert-drill":
            .alert(EarthquakeAlert(id: "drill-1", title: "SIMULACRO: Alerta de sismo", body: "SIMULACRO: sismo M5.4 cerca de tu zona. Protégete ahora.",
                                   magnitude: 5.4, sentAt: sentAt, isDrill: true))
        case "unreachable", "shared-unreachable": .error(.serverUnreachable)
        case "relay-down", "shared-relay-down": .error(.relayDown)
        case "receptor-down", "shared-receptor-down": .error(.receptorDown)
        case "notifications-off": .error(.notificationsOff)
        case "time-sensitive-off": .error(.timeSensitiveOff)
        case "not-registered": .error(.notRegistered)
        case "removed": .error(.removedByServer)
        default: nil
        }
    }

    static var showsSetup: SetupScreen? {
        switch name {
        case "intro": .intro
        case "pair": .pair
        case "consent": .consent(policyChanged: false)
        case "consent-changed": .consent(policyChanged: true)
        case "full": .full
        default: nil
        }
    }

    static var startsOnAfterScreen: Bool { name == "after" }
    static var locationNotice: LocationNotice? {
        switch name {
        case "travel-warning": .travel
        case "location-off": .off
        default: nil
        }
    }
    static var showsNotificationsOff: Bool { name == "notifications-off" }
    static var opensSettings: Bool { UserDefaults.standard.string(forKey: "sheet") == "settings" }
    static var pairing: Pairing? {
        if isShared, let sharedServer { return sharedServer.pairing(DeviceCredentials(deviceID: "d_1", deviceKey: "k")) }
        return name == nil ? nil : Pairing(server: URL(string: "https://canarito.example.org")!, relay: URL(string: "https://relay.example.org")!,
                                           serverID: "a1", deviceID: "d_1", receptor: "casa", language: "es")
    }
    #else
    static let fakeGateway = false
    static let isUsed = false
    static let noPosition = false
    static let sharedServer: SharedServer? = nil
    static let isShared = false
    static let state: HomeState? = nil
    static let showsSetup: SetupScreen? = nil
    static let startsOnAfterScreen = false
    static let locationNotice: LocationNotice? = nil
    static let showsNotificationsOff = false
    static let opensSettings = false
    static let pairing: Pairing? = nil
    #endif
}
