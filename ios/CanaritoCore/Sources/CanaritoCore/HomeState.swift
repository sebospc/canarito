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

    /// What is still worth showing when the person comes back to the app and a new read starts. A failure or an old
    /// answer says nothing about the server now, so home checks again before it says that something is wrong.
    public func onReturn(at now: Date) -> StatusOutcome {
        switch self {
        case .failed: .unknown
        case .ok(_, let at) where HomeState.isStale(answeredAt: at, now: now): .unknown
        case .unknown, .ok, .notPaired: self
        }
    }
}

/// Who asked for a status read.
public enum StatusReader: Sendable {
    case openApp
    /// iOS woke the app: a background refresh or a wake push. Nobody is looking, so only a notification can say it.
    case background
}

extension StatusOutcome {
    /// Does a read that got no answer say something about the server?
    /// With the app open its own read is asking, so a cancelled read, or one from before the person came back, says
    /// nothing. With the app closed no other read is coming: only the open app's own read, cancelled by leaving, says
    /// nothing. One that iOS cut short in the background counts, or the person would never hear of it.
    public static func countsAsFailure(reader: StatusReader, wasCancelled: Bool, startedBeforeReturn: Bool, appIsOpen: Bool) -> Bool {
        if appIsOpen { return !wasCancelled && !startedBeforeReturn }
        return !wasCancelled || reader == .background
    }
}

/// What the home screen shows.
public enum HomeState: Equatable, Sendable {
    case notSetUp
    /// Paired, first answer not in yet.
    case checking
    /// Just joined the shared server, whose listener is not on this phone's area yet. No alert arrives meanwhile.
    case starting
    case covered
    case notCovered
    /// Nothing failed: Google does not send earthquake alerts in this country.
    case noAlertsInCountry
    /// Next to a border, at sea or in a place that Google's list does not settle. An alert may still come.
    case alertsHereUnknown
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
    /// When the phone joined the shared server.
    public var joinedAt: Date?
    public var alert: EarthquakeAlert?
    public var now: Date

    public init(pairing: Pairing?, notifications: NotificationAccess, timeSensitiveOn: Bool = true, location: LocationAccess,
                registration: Registration, status: StatusOutcome, joinedAt: Date? = nil, alert: EarthquakeAlert? = nil, now: Date) {
        self.pairing = pairing
        self.notifications = notifications
        self.timeSensitiveOn = timeSensitiveOn
        self.location = location
        self.registration = registration
        self.status = status
        self.joinedAt = joinedAt
        self.alert = alert
        self.now = now
    }
}

extension HomeState {
    /// How old an answer can be before it counts as no answer. The app asks every minute while open.
    public static let statusFreshness: TimeInterval = 10 * 60

    static func isStale(answeredAt: Date, now: Date) -> Bool { now.timeIntervalSince(answeredAt) > statusFreshness }

    /// How long after a join a server that is not listening to the phone's area is still starting. Its listener gathers
    /// new areas for 60 s and then logs in: 59 s in all on 2026-12-20. Past this it is a problem and says so.
    public static let startingTime: TimeInterval = 3 * 60

    private static func isStarting(_ status: ServerStatus, _ inputs: HomeInputs) -> Bool {
        guard let joinedAt = inputs.joinedAt, status.listening == false, status.channelOK == true else { return false }
        return (0..<startingTime).contains(inputs.now.timeIntervalSince(joinedAt))
    }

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
            if isStale(answeredAt: at, now: inputs.now) { return .error(.serverUnreachable) }
            if !status.relayOK { return .error(.relayDown) }
            if !status.receptorUp { return .error(.receptorDown) }
            // Before "starting", which promises that the screen will turn good by itself.
            if status.alertsHere == .no { return .noAlertsInCountry }
            if isStarting(status, inputs) { return .starting }
            if status.alertsHere == .unknown, status.listening != false, status.channelOK != false { return .alertsHereUnknown }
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
