import Foundation

/// Which problem the person was last told about with a local notification, so the same one is told once.
public struct ProblemNotice: Equatable, Sendable {
    public var told: String?
    /// When the last notification about the place went out: a country without alerts, or a border.
    public var placeToldAt: Date?

    public init(told: String?, placeToldAt: Date?) {
        self.told = told
        self.placeToldAt = placeToldAt
    }

    /// Someone who crosses a border every day would get one at each crossing.
    public static let placeInterval: TimeInterval = 24 * 3600

    /// Whether to send one now. A failure is told each time it starts, whatever was said about the place before.
    public mutating func shouldTell(_ state: HomeState, at now: Date) -> Bool {
        guard let problem = Self.name(of: state) else { told = nil; return false }
        guard told != problem else { return false }
        if Self.isAboutThePlace(state) {
            if let placeToldAt, (0..<Self.placeInterval).contains(now.timeIntervalSince(placeToldAt)) {
                // Not told: a person still here when the day is over hears it then, and a failure after this counts as new.
                told = nil
                return false
            }
            placeToldAt = now
        }
        told = problem
        return true
    }

    private static func isAboutThePlace(_ state: HomeState) -> Bool { state == .noAlertsInCountry || state == .alertsHereUnknown }

    private static func name(of state: HomeState) -> String? {
        switch state {
        case .error(.notificationsOff), .error(.timeSensitiveOff): nil
        case .error(let problem): String(describing: problem)
        // A shared server not listening on this cell, or its channel in doubt, reads as not covered (4a).
        case .notCovered: "notCovered"
        case .noAlertsInCountry: "noAlertsInCountry"
        case .alertsHereUnknown: "alertsHereUnknown"
        case .notSetUp, .checking, .starting, .covered, .alert: nil
        }
    }
}
