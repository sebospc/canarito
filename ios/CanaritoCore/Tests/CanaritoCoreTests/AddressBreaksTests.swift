import XCTest
@testable import CanaritoCore

final class AddressBreaksTests: XCTestCase {
    func testBreaksOnlyWhereTheTextHasADotASlashAnAtOrASpace() {
        XCTAssertEqual(AddressBreaks.pieces("canarito.example.org"), ["canarito.", "example.", "org"])
        XCTAssertEqual(AddressBreaks.pieces("support@canarito.app"), ["support@", "canarito.", "app"])
        XCTAssertEqual(AddressBreaks.pieces("canarito.py pair"), ["canarito.", "py ", "pair"])
        XCTAssertEqual(AddressBreaks.pieces("+57 300 1234567"), ["+57 ", "300 ", "1234567"])
        XCTAssertEqual(AddressBreaks.pieces("mi-casa.duckdns.org"), ["mi-casa.", "duckdns.", "org"], "a hyphen of the name is no place to break")
    }

    func testACommandBreaksOnlyAtItsSpaces() {
        XCTAssertEqual(AddressBreaks.pieces("canarito.py pair", isCommand: true), ["canarito.py ", "pair"], "no 'canarito.' / 'py pair'")
        XCTAssertEqual(AddressBreaks.pieces("python3 tools/x.py --to a@b.c", isCommand: true), ["python3 ", "tools/x.py ", "--to ", "a@b.c"])
        XCTAssertEqual(AddressBreaks.pieces("canarito.py  pair", isCommand: true), ["canarito.py  ", "pair"])
        XCTAssertEqual(AddressBreaks.pieces("canarito.example.org", isCommand: true), ["canarito.example.org"], "one piece, it gets smaller")
        XCTAssertEqual(AddressBreaks.pieces("canarito.example.org"), ["canarito.", "example.", "org"], "an address still breaks after a dot")
    }

    func testARunOfBreakCharactersStaysTogether() {
        XCTAssertEqual(AddressBreaks.pieces("https://a.b/c"), ["https://", "a.", "b/", "c"])
        XCTAssertEqual(AddressBreaks.pieces("a. b"), ["a. ", "b"])
    }

    func testThePiecesGiveTheTextBack() {
        for text in ["", ".", "org.", "/a//b/", "192.168.1.20", "canarito.example.org", "x"] {
            XCTAssertEqual(AddressBreaks.pieces(text).joined(), text)
        }
        XCTAssertEqual(AddressBreaks.pieces(""), [])
        XCTAssertEqual(AddressBreaks.pieces("org."), ["org."], "nothing after the dot, no empty piece")
    }
}
