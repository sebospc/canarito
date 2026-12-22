import Foundation

/// Words already in the phone's language, put together for the screen or for VoiceOver.
public enum ScreenText {
    /// What VoiceOver says when home's state changes: the title, then the detail, the words on the screen (cn-9y1).
    /// A period goes between them only when the title has no end mark of its own.
    public static func announcement(title: String, detail: String?) -> String {
        let title = title.trimmingCharacters(in: .whitespacesAndNewlines)
        let detail = detail?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        guard !detail.isEmpty else { return title }
        guard let end = title.last else { return detail }
        return title + (".!?…".contains(end) ? " " : ". ") + detail
    }

    /// A no-break space between a number and the word after it: "10 minutos" never splits at large text (cn-v3j).
    public static func numbersKeptWithUnits(_ text: String) -> String {
        text.replacingOccurrences(of: #"(\d) "#, with: "$1\u{00A0}", options: .regularExpression)
    }
}
