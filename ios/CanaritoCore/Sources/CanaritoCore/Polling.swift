import Foundation

public enum Polling {
    /// Checks `value` every `interval` until it returns something, `giveUp` says stop, or `attempts` run out.
    /// Used for what iOS delivers through a delegate callback at its own pace. `retry` runs before each pause: the
    /// place to ask again for something that failed.
    @MainActor
    public static func wait<Value>(attempts: Int, interval: Duration, giveUp: () -> Bool = { false }, retry: () -> Void = {},
                                   value: () -> Value?) async -> Value? {
        for attempt in 0..<attempts {
            if let found = value() { return found }
            if giveUp() || attempt == attempts - 1 { return nil }
            retry()
            try? await Task.sleep(for: interval)
        }
        return nil
    }

    /// Up to `tries` requests, each followed by its own wait, for a system that may refuse one or never answer it.
    /// A refusal ends that wait early, and the next request goes out after `pause`.
    @MainActor
    public static func request<Value>(tries: Int, pause: Duration, attempts: Int, interval: Duration, start: () -> Void,
                                      failed: () -> Bool, value: () -> Value?) async -> Value? {
        if let found = value() { return found }
        for remaining in (0..<tries).reversed() {
            start()
            if let found = await wait(attempts: attempts, interval: interval, giveUp: failed, value: value) { return found }
            if failed(), remaining > 0 { try? await Task.sleep(for: pause) }
        }
        return nil
    }
}
