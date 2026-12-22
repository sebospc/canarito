import Foundation

/// How the server's last 7 days went (docs/app-contract.md 4d). It is about the past: whether alerts arrive now is
/// `HomeState`, which always goes first.
public struct ServerWeek: Equatable, Sendable {
    public enum Label: String, Sendable {
        case stable, intermittent, unstable
        /// Less than a day of record.
        case new
        /// A label this version of the app does not know.
        case unknown
    }

    public enum Cause: String, Sendable {
        case off, channel, receptor, relay, maintenance, unknown
    }

    public struct Outage: Equatable, Sendable {
        public let start: Date
        /// nil while it goes on.
        public let end: Date?
        public let cause: Cause
        /// A short planned restart is listed and does not count as an outage.
        public let isCounted: Bool

        public init(start: Date, end: Date?, cause: Cause, isCounted: Bool) {
            self.start = start
            self.end = end
            self.cause = cause
            self.isCounted = isCounted
        }

        public enum Length: Equatable, Sendable {
            case lasted(TimeInterval), goingOn(TimeInterval)
            /// Still open in the record, and the server says it is fine now. The server reads its state live and closes
            /// an outage at its next look, up to a minute later: "still going on" would contradict what home says.
            case atLeast(TimeInterval)
        }

        public func length(until now: Date, hasProblemNow: Bool) -> Length {
            if let end { return .lasted(end.timeIntervalSince(start)) }
            let soFar = max(now.timeIntervalSince(start), 0)
            return hasProblemNow ? .goingOn(soFar) : .atLeast(soFar)
        }
    }

    /// The last time something really came through the alert channel.
    public struct Proof: Equatable, Sendable {
        /// `canary` and `witness` are test logins of the shared server: what they got can be any alert, a flood for example.
        public enum Source: String, Sendable { case alert, canary, witness, unknown }
        public let at: Date
        public let source: Source

        public init(at: Date, source: Source) {
            self.at = at
            self.source = source
        }
    }

    public let label: Label
    /// When the record starts. It can be more than 7 days ago.
    public let since: Date
    /// Newest first. The server sends the latest 50; `outageCount` has them all.
    public let outages: [Outage]
    public let outageCount: Int
    public let proof: Proof?

    public init(label: Label, since: Date, outages: [Outage], outageCount: Int, proof: Proof?) {
        self.label = label
        self.since = since
        self.outages = outages
        self.outageCount = max(outageCount, outages.count)
        self.proof = proof
    }
}

extension ServerWeek {
    private static let dayLength: TimeInterval = 24 * 60 * 60
    private static let maxOutagesShown = 10

    public enum Day: Equatable, Sendable {
        case fine, outage
        /// Not the whole day is known, so it is not called fine.
        case unknown
    }

    /// The 7 days of 24 h that end at `now`, oldest first.
    public func days(until now: Date) -> [Day] {
        // With outages left out of the answer, nothing is known before the oldest one in it.
        let oldestListed = outageCount > outages.count ? outages.map(\.start).min() ?? now : since
        let knownFrom = max(since, oldestListed)
        return (0..<7).reversed().map { daysAgo -> Day in
            let end = now - Double(daysAgo) * Self.dayLength
            let start = end - Self.dayLength
            let hasOutage = outages.contains { $0.isCounted && $0.start < end && ($0.end ?? now) > start }
            return hasOutage ? .outage : start < knownFrom ? .unknown : .fine
        }
    }

    /// Newest first. An own server restarts its receptor more than once a day: those planned restarts fill only the
    /// places that real outages leave.
    public var latestOutages: [Outage] {
        let counted = outages.filter(\.isCounted).prefix(Self.maxOutagesShown)
        let restarts = outages.filter { !$0.isCounted }.prefix(Self.maxOutagesShown - counted.count)
        return (counted + restarts).sorted { $0.start > $1.start }
    }

    public var unlistedCount: Int { outageCount - latestOutages.count }

    public enum Evidence: Equatable, Sendable {
        case proven(Proof)
        /// No sign of a fault, which is not the same as seen working.
        case unprovenWithNoFault
        case unproven
    }

    public func evidence(hasProblemNow: Bool) -> Evidence {
        if let proof { return .proven(proof) }
        let hasFault = hasProblemNow || label != .stable && label != .new || outageCount > outages.count || outages.contains(where: \.isCounted)
        return hasFault ? .unproven : .unprovenWithNoFault
    }
}

extension HomeState {
    /// The server cannot be counted on right now. It goes before anything good the week says. A problem of this phone
    /// can hide one of the server on home, so the server's last answer counts too.
    public func isServerProblem(lastAnswer: StatusOutcome) -> Bool {
        switch self {
        case .notCovered, .error(.serverUnreachable), .error(.receptorDown), .error(.relayDown), .error(.removedByServer): return true
        case .starting, .noAlertsInCountry, .alertsHereUnknown: return false
        case .notSetUp, .checking, .covered, .alert, .error(.notificationsOff), .error(.timeSensitiveOff), .error(.notRegistered):
            guard case .ok(let status, _) = lastAnswer else { return false }
            return !status.isHealthy
        }
    }
}
