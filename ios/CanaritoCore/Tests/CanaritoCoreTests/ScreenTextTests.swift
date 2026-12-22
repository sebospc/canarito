import SwiftUI
import XCTest
@testable import CanaritoCore

final class ScreenTextTests: XCTestCase {
    /// Home before cn-9y1 posted "\(title). \(look.detail ?? "")", with the detail a LocalizedStringKey. A String takes it
    /// through String(describing:), so VoiceOver read the struct, not the words. Kept as the proof and as the trap.
    func testAKeyPutInsideAStringIsReadAsCode() {
        let title = "Avisos activos"
        let detail: LocalizedStringKey? = "Te cubre el servidor de Canarito."
        let postedBefore = "\(title). \(detail ?? "")"
        XCTAssertTrue(postedBefore.contains("LocalizedStringKey("), postedBefore)
        XCTAssertEqual(ScreenText.announcement(title: title, detail: "Te cubre el servidor de Canarito."),
                       "Avisos activos. Te cubre el servidor de Canarito.")
    }

    func testTheTitleThenTheDetailInBothLanguages() {
        XCTAssertEqual(ScreenText.announcement(title: "Los avisos pueden no llegar",
                                               detail: "El servidor de Canarito no está recibiendo alertas ahora. Vuelve a mirar en unos minutos."),
                       "Los avisos pueden no llegar. El servidor de Canarito no está recibiendo alertas ahora. Vuelve a mirar en unos minutos.")
        XCTAssertEqual(ScreenText.announcement(title: "Alerts may not arrive", detail: "Talking to your server."),
                       "Alerts may not arrive. Talking to your server.")
    }

    func testNoDoubleMarkAndNothingAtTheEnd() {
        XCTAssertEqual(ScreenText.announcement(title: "Aviso de sismo", detail: nil), "Aviso de sismo")
        XCTAssertEqual(ScreenText.announcement(title: "Aviso de sismo", detail: "  "), "Aviso de sismo")
        XCTAssertEqual(ScreenText.announcement(title: "Checking ", detail: "Talking to your server. "), "Checking. Talking to your server.")
        XCTAssertEqual(ScreenText.announcement(title: "¿Sigues cubierto?", detail: "Abre la app."), "¿Sigues cubierto? Abre la app.")
        XCTAssertEqual(ScreenText.announcement(title: "Listo.", detail: "Abre la app."), "Listo. Abre la app.")
    }

    func testANumberStaysWithItsUnit() {
        XCTAssertEqual(ScreenText.numbersKeptWithUnits("10 minutos"), "10\u{00A0}minutos")
        XCTAssertEqual(ScreenText.numbersKeptWithUnits("1 día y 2 horas"), "1\u{00A0}día y 2\u{00A0}horas")
        XCTAssertEqual(ScreenText.numbersKeptWithUnits("1 day, 2 hours"), "1\u{00A0}day, 2\u{00A0}hours")
        XCTAssertEqual(ScreenText.numbersKeptWithUnits("sin números aquí"), "sin números aquí")
    }
}
