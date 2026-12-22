/// Where an address or a command a person types may go to a new line: an address after a dot, a slash, an @ or a space,
/// the places the text itself gives; a command only at its spaces, as "canarito. / py pair" reads as a space to type (cn-54z).
/// At large text iOS hyphenates inside a word, and a hyphen is valid in a host name, so "canarito.ex-ample.org" would read
/// as another server (cn-tec). Each piece is drawn on one line, which iOS never hyphenates.
public enum AddressBreaks {
    private static let addressBreaks: Set<Character> = [".", "/", "@", " "]
    private static let commandBreaks: Set<Character> = [" "]

    /// The pieces, in order: joined they give `text` back. A run such as "//" stays in one piece.
    public static func pieces(_ text: String, isCommand: Bool = false) -> [String] {
        let breakAfter = isCommand ? commandBreaks : addressBreaks
        let characters = Array(text)
        var pieces: [String] = []
        var piece = ""
        for (index, character) in characters.enumerated() {
            piece.append(character)
            let next = index + 1 < characters.count ? characters[index + 1] : nil
            if breakAfter.contains(character), let next, !breakAfter.contains(next) {
                pieces.append(piece)
                piece = ""
            }
        }
        if !piece.isEmpty { pieces.append(piece) }
        return pieces
    }
}
