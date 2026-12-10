import Foundation

/// The local notification that says the server went quiet (design §6). Moved ahead after every healthy
/// status read, so it only fires when the reads stopped; a read that is not healthy warns at once.
public enum SilenceWarning {
    /// A shared server wakes the phone once a day (app-contract 4c), and iOS may hold a wake back.
    public static let sharedDelay: TimeInterval = 30 * 3600
    /// An own server sends no daily wake: the app hears from it only when opened or woken by iOS.
    public static let ownDelay: TimeInterval = 8 * 24 * 3600

    public enum Action: Equatable, Sendable {
        case warnAt(Date)
        case warnNow
        /// No answer: the warning already scheduled stays, it is there for exactly this.
        case keep
    }

    public static func after(_ outcome: StatusOutcome, shared: Bool) -> Action {
        switch outcome {
        case .unknown, .failed: .keep
        case .notPaired: .warnNow
        case .ok(let status, let at): status.isHealthy ? .warnAt(at + (shared ? sharedDelay : ownDelay)) : .warnNow
        }
    }
}
