import CanaritoCore
import Foundation

extension EarthquakeAlert {
    /// Reads the APNs payload of docs/app-contract.md, section 4. nil for anything that is not an
    /// alert: no `canarito.id`, or no text to show.
    ///
    /// A shared server sends keys instead of text (4b). They are filled in from the app's own strings
    /// (`localized`, the app's Localizable table), in the phone's language, as iOS does for the banner.
    public init?(userInfo: [AnyHashable: Any], locale: Locale = .current,
                 localized: (String) -> String = { Bundle.main.localizedString(forKey: $0, value: nil, table: nil) }) {
        guard let canarito = userInfo["canarito"] as? [String: Any], let id = canarito["id"] as? String,
              let alert = (userInfo["aps"] as? [String: Any])?["alert"] as? [String: Any]
        else { return nil }
        let magnitude = (canarito["magnitude"] as? NSNumber)?.doubleValue
        var arguments = alert["loc-args"] as? [String] ?? []
        // The argument is the magnitude, written by the server with a dot (4b). On the app's screen it follows the
        // phone, as the badge does. The banner keeps the dot: iOS fills it in, and the server does not know the locale.
        if let magnitude, !arguments.isEmpty { arguments[0] = EarthquakeAlert.magnitudeNumber(magnitude, locale: locale) }
        // A local func, not a closure: it may capture the non-escaping `localized`.
        func text(_ textKey: String, _ locKey: String) -> String? {
            if let text = alert[textKey] as? String, !text.isEmpty { return text }
            guard let key = alert[locKey] as? String else { return nil }
            return EarthquakeAlert.fill(localized(key), with: arguments)
        }
        guard let body = text("body", "loc-key"), !body.isEmpty else { return nil }
        let epoch = { (key: String) in (canarito[key] as? NSNumber).map { Date(timeIntervalSince1970: $0.doubleValue) } }
        self.init(id: id, title: text("title", "title-loc-key") ?? "", body: body,
                  magnitude: magnitude,
                  occurredAt: epoch("occurred_at"), sentAt: epoch("sent_at") ?? Date(),
                  isLate: (canarito["late"] as? NSNumber)?.boolValue,
                  isTest: (canarito["test"] as? NSNumber)?.boolValue ?? false,
                  isDrill: (canarito["drill"] as? NSNumber)?.boolValue ?? false)
    }

    /// `%@` in order, like `String(format:)` for strings, but a missing argument leaves a blank instead of
    /// crashing on a server that sent fewer `loc-args` than the text expects.
    static func fill(_ template: String, with arguments: [String]) -> String {
        var pieces = template.components(separatedBy: "%@")
        var filled = pieces.removeFirst()
        for (index, piece) in pieces.enumerated() {
            filled += (index < arguments.count ? arguments[index] : "") + piece
        }
        return filled
    }
}

extension SilenceWarning {
    /// The daily background push of a shared server (app-contract 4c): no text, only a reason to read the status.
    public static func isWake(userInfo: [AnyHashable: Any]) -> Bool {
        ((userInfo["canarito"] as? [String: Any])?["wake"] as? NSNumber)?.boolValue ?? false
    }
}
