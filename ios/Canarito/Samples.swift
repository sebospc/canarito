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
    /// The words of a real alert: the ones the app fills in for the shared server, in the phone's language.
    private static func alertText(_ key: String) -> String { Bundle.main.localizedString(forKey: key, value: nil, table: nil) }
    /// The number as the app writes it in the sentence and the badge: the phone's decimal separator.
    private static func number(_ magnitude: Double) -> String { EarthquakeAlert.magnitudeNumber(magnitude, locale: .current) }
    private static let sampleAlert = EarthquakeAlert(id: "sample", title: alertText("ALERT_TITLE"),
                                                     body: alertText("ALERT_TAKE_ACTION_M").replacingOccurrences(of: "%@", with: number(5.4)),
                                                     magnitude: 5.4, occurredAt: sentAt - 3, sentAt: sentAt)
    private static func status(covered: Bool = true, receptorUp: Bool = true, relayOK: Bool = true) -> ServerStatus {
        ServerStatus(receptor: "casa", covered: covered, receptorUp: receptorUp, relayOK: relayOK, following: true)
    }

    static var state: HomeState? {
        switch name {
        case "covered", "travel-warning", "location-off": .covered
        case "not-covered", "shared-not-listening": .notCovered
        case "no-alerts", "shared-no-alerts": .noAlertsInCountry
        case "alerts-unknown", "shared-alerts-unknown": .alertsHereUnknown
        case "shared": .covered
        case "checking", "shared-checking": .checking
        case "shared-starting": .starting
        case "alert", "after": .alert(sampleAlert)
        // An own server writes its own sentence, which can be longer than the app's.
        case "alert-long":
            .alert(EarthquakeAlert(id: "long", title: "Alerta de sismo",
                                   body: "Sismo M\(number(5.4)) cerca de tu zona. Aléjate de ventanas y de objetos que puedan caer, métete debajo de una mesa firme y agárrate de ella hasta que pare. Protégete ahora.",
                                   magnitude: 5.4, occurredAt: sentAt - 4, sentAt: sentAt))
        case "alert-late":
            .alert(EarthquakeAlert(id: "late", title: alertText("ALERT_TITLE"),
                                   body: alertText("ALERT_BE_AWARE_M").replacingOccurrences(of: "%@", with: number(4.8)), magnitude: 4.8,
                                   occurredAt: sentAt - 95, sentAt: sentAt, isLate: true))
        case "alert-test":
            .alert(EarthquakeAlert(id: "test", title: "Aviso de prueba", body: "Esto es una prueba.", sentAt: sentAt, isTest: true))
        case "alert-drill":
            .alert(EarthquakeAlert(id: "drill-1", title: "SIMULACRO: Alerta de sismo", body: "SIMULACRO: sismo M\(number(5.4)) cerca de tu zona. Protégete ahora.",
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

    /// `-week <name>` next to `-state`: a made-up week for the server card and its screen.
    static var week: (days: ServerWeek, asOf: Date)? {
        let hour: TimeInterval = 60 * 60, day = 24 * hour
        func outage(_ ago: TimeInterval, _ length: TimeInterval?, _ cause: ServerWeek.Cause, counted: Bool = true) -> ServerWeek.Outage {
            ServerWeek.Outage(start: sentAt - ago, end: length.map { sentAt - ago + $0 }, cause: cause, isCounted: counted)
        }
        func week(_ label: ServerWeek.Label, days: Double = 30, _ outages: [ServerWeek.Outage] = [], count: Int = 0, proof: ServerWeek.Proof? = nil) -> ServerWeek {
            ServerWeek(label: label, since: sentAt - days * day, outages: outages, outageCount: count, proof: proof)
        }
        // Only an own server has a receptor to restart.
        let restart = isShared ? [] : [outage(3 * hour, 540, .maintenance, counted: false)]
        let sample: ServerWeek? = switch UserDefaults.standard.string(forKey: "week") {
        case "stable": week(.stable, restart)
        case "proven": week(.stable, proof: ServerWeek.Proof(at: sentAt - 2 * day, source: .alert))
        case "canary": week(.stable, proof: ServerWeek.Proof(at: sentAt - hour, source: .canary))
        case "intermittent": week(.intermittent, [outage(hour, 600, .channel), outage(6 * hour, 900, .relay), outage(20 * hour, 420, .off)])
        // Every outage has ended: the week sheet opens over a home that says alerts on, and an open one would contradict it (cn-yhh).
        case "unstable": week(.unstable, [outage(2 * hour, 1500, .relay)] + restart + [outage(30 * hour, 26 * hour, .off), outage(4 * day, 2 * hour, .relay)], count: 60)
        // An outage still going on, "lasted at least": only under a home that has the problem too (screen week-open).
        case "open": week(.unstable, [outage(2 * hour, nil, .relay)])
        case "new": week(.new, days: 0.2)
        case "unknown": week(.unknown, days: 3, [outage(hour, 600, .unknown)])
        default: nil
        }
        return sample.map { ($0, sentAt) }
    }

    static var showsSetup: SetupScreen? {
        switch name {
        case "intro": .intro
        case "pair", "pair-no-camera": .pair
        case "consent": .consent(policyChanged: false)
        case "consent-changed": .consent(policyChanged: true)
        case "full": .full
        default: nil
        }
    }

    static var startsOnAfterScreen: Bool { name == "after" }
    /// The Simulator has no camera, so it cannot refuse it either.
    static var cameraDenied: Bool { name == "pair-no-camera" }
    static var locationNotice: LocationNotice? {
        switch name {
        case "travel-warning": .travel
        case "location-off": .off
        default: nil
        }
    }
    static var showsNotificationsOff: Bool { name == "notifications-off" }
    static var opensSettings: Bool { UserDefaults.standard.string(forKey: "sheet") == "settings" }
    static var opensWeek: Bool { UserDefaults.standard.string(forKey: "sheet") == "week" }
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
    static let week: (days: ServerWeek, asOf: Date)? = nil
    static let showsSetup: SetupScreen? = nil
    static let startsOnAfterScreen = false
    static let cameraDenied = false
    static let locationNotice: LocationNotice? = nil
    static let showsNotificationsOff = false
    static let opensSettings = false
    static let opensWeek = false
    static let pairing: Pairing? = nil
    #endif
}
