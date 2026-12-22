import XCTest
@testable import CanaritoAdapters
@testable import CanaritoCore

final class AlertTests: XCTestCase {
    private let sentAt = Date(timeIntervalSince1970: 1_791_650_000)

    private func payload(canarito: [String: Any]? = nil, body: String? = "Sismo M5.4 cerca de tu zona. Protégete ahora.") -> [AnyHashable: Any] {
        var alert: [String: Any] = ["title": "Alerta de sismo"]
        if let body { alert["body"] = body }
        return ["aps": ["alert": alert],
                "canarito": canarito ?? ["v": 1, "id": "ntfy-1", "receptor": "casa", "lang": "es", "sent_at": 1_791_650_000]]
    }

    func testReadsTheContractPayload() throws {
        let alert = try XCTUnwrap(EarthquakeAlert(userInfo: payload()))
        XCTAssertEqual(alert.id, "ntfy-1")
        XCTAssertEqual(alert.title, "Alerta de sismo")
        XCTAssertEqual(alert.body, "Sismo M5.4 cerca de tu zona. Protégete ahora.")
        XCTAssertEqual(alert.sentAt, sentAt)
        XCTAssertNil(alert.magnitude)
        XCTAssertFalse(alert.isLate)
        XCTAssertFalse(alert.isTest)
    }

    func testReadsMagnitudeOriginTimeLateAndTest() throws {
        let alert = try XCTUnwrap(EarthquakeAlert(userInfo: payload(canarito: [
            "id": "x", "sent_at": 1_791_650_000, "magnitude": 5.4, "occurred_at": 1_791_649_900, "late": true, "test": true])))
        XCTAssertEqual(alert.magnitude, 5.4)
        XCTAssertEqual(alert.occurredAt, sentAt - 100)
        XCTAssertTrue(alert.isLate)
        XCTAssertTrue(alert.isTest)
    }

    func testADrillIsMarkedAndKeepsTheFullAlertScreen() throws {
        let drill = try XCTUnwrap(EarthquakeAlert(userInfo: payload(canarito: ["id": "drill-1", "sent_at": 1_791_650_000, "drill": true])))
        XCTAssertTrue(drill.isDrill)
        let screen = AlertScreen(drill, now: sentAt, locale: Locale(identifier: "es"))
        XCTAssertEqual(screen.kind, .drill)
        XCTAssertTrue(screen.showsProtectiveLine)
        XCTAssertTrue(screen.showsAfterSteps)
        XCTAssertFalse(try XCTUnwrap(EarthquakeAlert(userInfo: payload())).isDrill)
    }

    func testLateIsInferredFromTheOriginTimeWhenTheFlagIsMissing() throws {
        let late = try XCTUnwrap(EarthquakeAlert(userInfo: payload(canarito: ["id": "x", "sent_at": 1_791_650_000, "occurred_at": 1_791_649_900])))
        let onTime = try XCTUnwrap(EarthquakeAlert(userInfo: payload(canarito: ["id": "y", "sent_at": 1_791_650_000, "occurred_at": 1_791_649_990])))
        XCTAssertTrue(late.isLate)
        XCTAssertFalse(onTime.isLate)
    }

    /// A shared server sends keys (app-contract 4b); the app fills them from its own strings.
    func testALocalizedAlertIsResolvedWithTheAppsStrings() throws {
        let strings = ["ALERT_TITLE": "Alerta de sismo", "ALERT_TAKE_ACTION_M": "Sismo M%@ cerca de tu zona. Protégete ahora."]
        let userInfo: [AnyHashable: Any] = [
            "aps": ["alert": ["title-loc-key": "ALERT_TITLE", "loc-key": "ALERT_TAKE_ACTION_M", "loc-args": ["5.4"]]],
            "canarito": ["v": 1, "id": "q1:take_action", "receptor": "canarito", "sent_at": 1_791_650_000, "magnitude": 5.4]]
        let alert = try XCTUnwrap(EarthquakeAlert(userInfo: userInfo, locale: Locale(identifier: "es_CO"), localized: { strings[$0] ?? $0 }))
        XCTAssertEqual(alert.id, "q1:take_action")
        XCTAssertEqual(alert.title, "Alerta de sismo")
        XCTAssertEqual(alert.body, "Sismo M5,4 cerca de tu zona. Protégete ahora.")
        XCTAssertEqual(alert.magnitude, 5.4)

        // A key the app does not know yet still rings, shown as the key, the way iOS shows it in the banner.
        let unknown = try XCTUnwrap(EarthquakeAlert(userInfo: ["aps": ["alert": ["loc-key": "ALERT_NEW"]], "canarito": ["id": "q2"]],
                                                    localized: { $0 }))
        XCTAssertEqual(unknown.body, "ALERT_NEW")
        XCTAssertEqual(EarthquakeAlert.fill("M%@ y %@", with: ["5.4"]), "M5.4 y ", "fewer args than the text expects: a blank, no crash")
    }

    /// The sentence writes the number as the badge does, with the phone's separator and the server's digits.
    func testTheSentenceWritesTheMagnitudeAsTheBadgeDoes() throws {
        let template = "Sismo M%@ cerca de tu zona. Protégete ahora."
        func alert(_ magnitude: Double?, args: [String]?, _ identifier: String) throws -> EarthquakeAlert {
            var apsAlert: [String: Any] = ["loc-key": "ALERT_TAKE_ACTION_M"]
            if let args { apsAlert["loc-args"] = args }
            var canarito: [String: Any] = ["id": "q1:take_action"]
            if let magnitude { canarito["magnitude"] = magnitude }
            return try XCTUnwrap(EarthquakeAlert(userInfo: ["aps": ["alert": apsAlert], "canarito": canarito],
                                                 locale: Locale(identifier: identifier), localized: { _ in template }))
        }
        // What shared.py writes for Google's magnitudes (f"{m:.1f}"); 4.45, 4.55 and 4.75 came in real alerts.
        for (magnitude, server) in [(5.4, "5.4"), (4.45, "4.5"), (4.55, "4.5"), (4.75, "4.8"), (5.05, "5.0")] {
            for (identifier, number) in [("es_CO", server.replacingOccurrences(of: ".", with: ",")), ("en_US", server)] {
                let shown = try alert(magnitude, args: [server], identifier)
                XCTAssertEqual(shown.body, "Sismo M\(number) cerca de tu zona. Protégete ahora.", "\(magnitude) \(identifier)")
                XCTAssertEqual(shown.magnitudeText(locale: Locale(identifier: identifier)), "M\(number)", "badge \(magnitude) \(identifier)")
            }
        }
        XCTAssertEqual(try alert(nil, args: ["5.4"], "es_CO").body, "Sismo M5.4 cerca de tu zona. Protégete ahora.",
                       "no magnitude field: the server's argument as it came")
        XCTAssertEqual(try alert(5.4, args: nil, "es_CO").body, "Sismo M cerca de tu zona. Protégete ahora.",
                       "fewer args than the text expects: still a sentence, with a blank, as before")
    }

    func testNotAnAlertIsNil() {
        XCTAssertNil(EarthquakeAlert(userInfo: ["aps": ["alert": ["body": "hola"]]]), "no canarito.id")
        XCTAssertNil(EarthquakeAlert(userInfo: payload(body: nil)), "no text to show")
        XCTAssertNil(EarthquakeAlert(userInfo: payload(body: "")))
    }

    func testTheSameAlertRingsOnce() {
        let seen = SeenAlerts(store: InMemoryStore())
        XCTAssertTrue(seen.markSeen("a"))
        XCTAssertFalse(seen.markSeen("a"))
        XCTAssertTrue(seen.markSeen("b"))
    }

    func testSeenAlertsKeepOnlyTheLatestFifty() {
        let seen = SeenAlerts(store: InMemoryStore())
        for index in 0..<60 { _ = seen.markSeen("id-\(index)") }
        XCTAssertTrue(seen.markSeen("id-0"), "forgotten")
        XCTAssertFalse(seen.markSeen("id-59"))
    }

    func testMagnitudeUsesThePhonesDecimalSeparator() {
        let alert = EarthquakeAlert(id: "m", title: "", body: "b", magnitude: 5.4, sentAt: sentAt)
        XCTAssertEqual(alert.magnitudeText(locale: Locale(identifier: "es_CO")), "M5,4")
        XCTAssertEqual(alert.magnitudeText(locale: Locale(identifier: "en_US")), "M5.4")
    }

    func testScreenKindsAndWhatEachShows() {
        let now = sentAt + 12
        let onTime = AlertScreen(EarthquakeAlert(id: "1", title: "t", body: "b", magnitude: 5.4, occurredAt: sentAt - 2, sentAt: sentAt),
                                 now: now, locale: Locale(identifier: "en_US"))
        XCTAssertEqual(onTime.kind, .alert)
        XCTAssertTrue(onTime.showsProtectiveLine)
        XCTAssertTrue(onTime.showsAfterSteps)
        XCTAssertEqual(onTime.elapsed, .seconds(14))

        let late = AlertScreen(EarthquakeAlert(id: "2", title: "t", body: "b", sentAt: sentAt, isLate: true), now: now, locale: .current)
        XCTAssertEqual(late.kind, .late)
        XCTAssertFalse(late.showsProtectiveLine)
        XCTAssertFalse(late.showsAfterSteps)

        let test = AlertScreen(EarthquakeAlert(id: "3", title: "t", body: "b", sentAt: sentAt, isTest: true), now: now, locale: .current)
        XCTAssertEqual(test.kind, .test)
        XCTAssertTrue(test.showsProtectiveLine)
        XCTAssertFalse(test.showsAfterSteps)
    }

    func testElapsedSwitchesToMinutes() {
        XCTAssertEqual(AlertScreen.elapsed(since: sentAt, now: sentAt + 59), .seconds(59))
        XCTAssertEqual(AlertScreen.elapsed(since: sentAt, now: sentAt + 125), .minutes(2))
        XCTAssertEqual(AlertScreen.elapsed(since: sentAt, now: sentAt - 5), .seconds(0), "a fast phone clock never shows a negative")
    }
}
