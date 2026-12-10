import Foundation

public enum NotificationAccess: Equatable, Sendable {
    case notDetermined, denied, granted
}

public enum LocationAccess: Equatable, Sendable {
    case notDetermined, denied, whileUsing, always
}

/// Did the server accept this phone's push handle yet.
public enum Registration: Equatable, Sendable {
    case pending, registered
}

/// Last answer of `GET /v1/status`. Never persisted: a new launch starts at `.unknown`.
public enum StatusOutcome: Equatable, Sendable {
    case unknown
    case ok(ServerStatus, at: Date)
    case failed
    /// 401: the server removed this phone.
    case notPaired
}

/// What the home screen shows.
public enum HomeState: Equatable, Sendable {
    case notSetUp
    /// Paired, first answer not in yet.
    case checking
    case covered
    case notCovered
    case alert(EarthquakeAlert)
    case error(Problem)

    public enum Problem: Equatable, Sendable {
        case notificationsOff
        /// Alerts arrive, but a Focus may silence them.
        case timeSensitiveOff
        /// The server has not accepted the push handle: no alert can reach this phone.
        case notRegistered
        case serverUnreachable
        case receptorDown
        case relayDown
        /// The server forgot this phone.
        case removedByServer
    }
}

public enum LocationNotice: Equatable, Sendable {
    /// "While using": the receptor follows the area of the last app open, not the person.
    case travel
    /// Refused: the receptor stays where it is.
    case off
}

public struct HomeInputs: Sendable {
    public var pairing: Pairing?
    public var notifications: NotificationAccess
    public var timeSensitiveOn: Bool
    public var location: LocationAccess
    public var registration: Registration
    public var status: StatusOutcome
    public var alert: EarthquakeAlert?
    public var now: Date

    public init(pairing: Pairing?, notifications: NotificationAccess, timeSensitiveOn: Bool = true, location: LocationAccess,
                registration: Registration, status: StatusOutcome, alert: EarthquakeAlert? = nil, now: Date) {
        self.pairing = pairing
        self.notifications = notifications
        self.timeSensitiveOn = timeSensitiveOn
        self.location = location
        self.registration = registration
        self.status = status
        self.alert = alert
        self.now = now
    }
}

extension HomeState {
    /// How old an answer can be before it counts as no answer. The app asks every minute while open.
    public static let statusFreshness: TimeInterval = 10 * 60

    /// The only place that decides the screen. Anything unknown or broken ends in `.error`, never in
    /// a green state: a silent failure is worse than a loud one.
    public static func derive(_ inputs: HomeInputs) -> HomeState {
        if let alert = inputs.alert, alert.isActive(at: inputs.now) { return .alert(alert) }
        guard inputs.pairing != nil, inputs.notifications != .notDetermined, inputs.location != .notDetermined
        else { return .notSetUp }
        if inputs.status == .notPaired { return .error(.removedByServer) }
        if inputs.registration == .pending { return .error(.notRegistered) }

        switch inputs.status {
        case .unknown: return .checking
        case .failed, .notPaired: return .error(.serverUnreachable)
        case .ok(let status, let at):
            if inputs.now.timeIntervalSince(at) > statusFreshness { return .error(.serverUnreachable) }
            if !status.relayOK { return .error(.relayDown) }
            if !status.receptorUp { return .error(.receptorDown) }
            // A shared server's listener not on this cell, or its channel in doubt: alerts may not arrive (4a).
            if !status.covered || status.listening == false || status.channelOK == false { return .notCovered }
            // Guideline 4.5.4: notifications are optional. With them off the app still shows the server's state;
            // only an all-good server turns into this calm notice instead of a green one.
            if inputs.notifications == .denied { return .error(.notificationsOff) }
            if !inputs.timeSensitiveOn { return .error(.timeSensitiveOff) }
            return .covered
        }
    }

    /// A card under any state, only where a receptor that follows the phone needs its position. Guideline
    /// 5.1.1: location is optional, so a refusal never takes over home.
    public static func locationNotice(location: LocationAccess, status: StatusOutcome) -> LocationNotice? {
        guard case .ok(let status, _) = status, status.following else { return nil }
        return switch location {
        case .whileUsing: .travel
        case .denied: .off
        case .notDetermined, .always: nil
        }
    }
}
