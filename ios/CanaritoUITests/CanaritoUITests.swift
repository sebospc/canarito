import XCTest

/// Runs against the app's in-process fake gateway (`-fakeGateway YES`) with a fake APNs token, so it
/// needs no server and cannot reach a live host. Sample screens come from `-state <name>`.
@MainActor
final class PairingFlowUITests: XCTestCase {
    private let link = "canarito://pair?v=1&server=http%3A%2F%2Flocalhost%3A1&secret=\(String(repeating: "3f", count: 16))"
        + "&relay=http%3A%2F%2Flocalhost%3A2&sid=\(String(repeating: "a1", count: 16))"

    /// First run on a clean install: intro, the system prompts, paste a link, confirm, covered.
    /// Run after `xcrun simctl uninstall <udid> app.canarito`.
    func testFirstRunToCoveredWithAPastedLink() throws {
        let app = try firstRunAndPair()
        XCTAssertTrue(app.staticTexts["Avisos activos"].waitForExistence(timeout: 10), "not covered after pairing")
        attach(app, "paired-covered")
    }

    /// Guideline 4.5.4 (App Review, 20 and 22 Oct 2026): notifications are optional. Saying no still pairs, and
    /// home shows the server's state with a card to turn them on, never a button that takes over the screen.
    /// Run after a clean install.
    func testFirstRunWithoutNotificationsStillPairs() throws {
        let app = try firstRunAndPair(refusing: [.notifications])
        XCTAssertTrue(app.staticTexts["Avisos con la app abierta"].waitForExistence(timeout: 10), "home does not show the server's state")
        XCTAssertTrue(app.buttons["notificationsButton"].exists, "no way to turn notifications on")
        XCTAssertFalse(app.buttons["action"].exists, "notifications off must not pin a button over home")
        attach(app, "paired-notifications-off")
    }

    /// Guideline 4.5.4: with notifications off the open app still shows the alert. A shell loop sends the
    /// server's test push (`xcrun simctl push`, with content-available) while this waits on the home screen.
    func testWithoutNotificationsTheOpenAppStillShowsTheAlert() throws {
        try testFirstRunWithoutNotificationsStillPairs()
        let app = XCUIApplication()
        XCTAssertTrue(app.buttons["close"].waitForExistence(timeout: 90), "no alert screen: send the push while this runs")
        attach(app, "alert-with-notifications-off")
    }

    /// Guideline 5.1.1: location is optional too. Refusing every prompt still pairs and shows the server's state,
    /// with a card for each permission that is off. Run after a clean install.
    func testFirstRunRefusingEverythingStillPairs() throws {
        let app = try firstRunAndPair(refusing: Set(Permission.allCases))
        XCTAssertTrue(app.staticTexts["Avisos con la app abierta"].waitForExistence(timeout: 10), "home does not show the server's state")
        XCTAssertTrue(app.buttons["notificationsButton"].exists, "no way to turn notifications on")
        XCTAssertTrue(app.buttons["locationButton"].exists, "no way to turn location on")
        XCTAssertFalse(app.buttons["action"].exists, "a refused permission must not pin a button over home")
        attach(app, "paired-refusing-everything")
    }

    /// cn-31v.9: with a shared server the app works right after install. Intro, the prompts, the consent screen
    /// (nothing is sent before «Aceptar»), then home, with no QR. The server is the debug stand-in (`-sharedServer`).
    /// Run after a clean install.
    func testFirstRunJoinsTheSharedServerAfterConsent() {
        _ = joinSharedServerOnFirstRun()
    }

    /// cn-31v.9: after a real join, Settings shows the proof of the yes. English is a second launch of the joined
    /// app, so one clean install is enough. Run after a clean install, alone.
    func testSettingsShowTheConsentProofAfterJoining() {
        let app = joinSharedServerOnFirstRun()
        attachConsentProof(app, language: "es")
        attachConsentProof(launchApp(sharedServerArguments, language: "en"), language: "en")
    }

    /// cn-31v.9, cn-31v.48: joining needs a position. With location refused, «Aceptar» says why next to the button, on
    /// screen with no scrolling, with a way to Settings. Run after a clean install, alone.
    func testJoiningWithoutLocationSaysWhy() {
        tapAcceptAndReadTheReason(consentOnFirstRun(allowingLocation: false), "necesita tu ubicación", picture: "s2-14-consent-location-refused-es")
        for (language, words) in [("es", "necesita tu ubicación"), ("en", "needs your location")] {
            for (size, category) in [("normal", "UICTContentSizeCategoryL"), ("largest", "UICTContentSizeCategoryAccessibilityXXXL")] {
                let app = launchApp(sharedServerArguments + ["-UIPreferredContentSizeCategoryName", category], language: language)
                tapAcceptAndReadTheReason(app, words, picture: "s2-14-consent-location-refused-\(size)-\(language)")
                XCTAssertTrue(app.buttons["openSettings"].exists, "\(size) \(language): no way to Settings")
            }
        }
    }

    /// cn-31v.48: iOS has no answer about location, as after "Allow once" or on a restored phone: the intro was seen
    /// and nothing was asked. «Aceptar» asks, then joins. Run after a clean install, alone.
    func testJoiningAsksForLocationWhenIOSHasNoAnswer() {
        let app = launchApp(sharedServerArguments + ["-fakePosition", "YES", "-intro-done", "1"], language: "es")
        XCTAssertTrue(app.buttons["acceptConsent"].waitForExistence(timeout: 20), "no consent screen")
        app.buttons["acceptConsent"].tap()
        XCTAssertEqual(answerSystemPrompt(), .location, "«Aceptar» did not ask for location")
        // Next is the intro or home: a Simulator can keep an old answer about notifications.
        XCTAssertTrue(app.buttons["acceptConsent"].waitForNonExistence(timeout: 20), "did not join after the yes")
    }

    /// cn-31v.48: location is on and no reading comes. The reason is not the one of a refused location, and a second
    /// tap is a new try. Run after a clean install, alone.
    func testJoiningWithNoReadingSaysSo() {
        let app = consentOnFirstRun(allowingLocation: true, extraArguments: ["-noPosition", "YES"])
        tapAcceptAndReadTheReason(app, "Acércate a una ventana", picture: "s2-19-consent-no-reading-es")
        XCTAssertFalse(app.buttons["openSettings"].exists, "sends to Settings with location already on")
        app.buttons["acceptConsent"].tap()
        XCTAssertTrue(app.staticTexts["joinProblem"].waitForNonExistence(timeout: 5), "the second tap did not start a new try")
    }

    /// cn-31v.48: Apple refuses the push registration. The consent screen says so, and a phone that joined before
    /// hears it from home, because the app registers again at every launch. Run after a clean install, alone.
    func testAFailedPushRegistrationIsSaid() {
        let failing = ["-failingToken", "YES"]
        tapAcceptAndReadTheReason(consentOnFirstRun(allowingLocation: true, extraArguments: failing), "Apple no dejó registrar",
                                  picture: "s2-20-consent-push-refused-es")
        let joining = launchApp(sharedServerArguments + ["-fakePosition", "YES"], language: "es")
        XCTAssertTrue(joining.buttons["acceptConsent"].waitForExistence(timeout: 20), "no consent screen")
        joining.buttons["acceptConsent"].tap()
        XCTAssertTrue(joining.staticTexts["Avisos activos"].waitForExistence(timeout: 20), "not covered after joining")
        let app = launchApp(sharedServerArguments + failing, language: "es")
        let notRegistered = app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS %@", "aún no está registrado")).firstMatch
        XCTAssertTrue(notRegistered.waitForExistence(timeout: 20), "the launch did not register for push")
    }

    /// cn-31v.9: from an own server, Settings opens the consent screen with «Cancelar», which keeps that server.
    /// The pairing run has no shared server, so it is the same as in the other tests. Run after a clean install, alone.
    func testConsentOpenedFromSettingsCanBeCancelled() throws {
        _ = try firstRunAndPair()
        for (language, cancel) in [("es", "Cancelar"), ("en", "Cancel")] {
            let app = launchApp(sharedServerArguments, language: language)
            openSettings(app)
            let useShared = app.buttons["useSharedServer"]
            scroll(app, to: useShared)
            useShared.tap()
            XCTAssertTrue(app.buttons["acceptConsent"].waitForExistence(timeout: 10), "\(language): no consent screen")
            XCTAssertTrue(app.buttons[cancel].exists, "\(language): no way back to the own server")
            XCTAssertFalse(app.buttons["useOwnServer"].exists, "\(language): offers an own server to a phone that has one")
            attach(app, "s2-15-consent-from-settings-\(language)")
        }
    }

    /// cn-31v.48: the server needs about a minute to listen to a new area. Home says so, with no warning, and turns by
    /// itself long before the one-minute refresh. Run after a clean install, alone.
    func testHomeSaysTheServerIsStartingAndTurnsByItself() {
        let app = consentOnFirstRun(allowingLocation: true, extraArguments: ["-listensAfter", "12"])
        app.buttons["acceptConsent"].tap()
        let starting = app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS %@", "Empezando a escuchar tu zona")).firstMatch
        XCTAssertTrue(starting.waitForExistence(timeout: 10), "does not say that the server is starting")
        XCTAssertFalse(app.staticTexts["Avisos activos"].exists, "covered before the server said so")
        XCTAssertTrue(app.staticTexts["Avisos activos"].waitForExistence(timeout: 30), "home did not turn by itself")
    }

    /// cn-31v.52: a failure from before is not news. Back in the app, home checks first and then says what the new read
    /// found. Run after a clean install, alone.
    func testComingBackAfterAFailureChecksFirst() {
        let app = consentOnFirstRun(allowingLocation: true, extraArguments: ["-statusFailsFor", "30", "-statusDelay", "5"])
        app.buttons["acceptConsent"].tap()
        func home(says words: String) -> XCUIElement {
            app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS %@", words)).firstMatch
        }
        // Joining reads twice, 5 s each: only the second failure stays on screen.
        XCTAssertTrue(home(says: "No llegamos al servidor").waitForExistence(timeout: 20), "a failed read does not say so")
        Thread.sleep(forTimeInterval: 7)
        XCTAssertTrue(home(says: "No llegamos al servidor").exists, "the failure did not stay on screen")
        XCUIDevice.shared.press(.home)
        XCTAssertTrue(app.wait(for: .runningBackground, timeout: 10) || app.state == .runningBackgroundSuspended, "still in front")
        Thread.sleep(forTimeInterval: 25)
        app.activate()
        XCTAssertTrue(home(says: "Comprobando").waitForExistence(timeout: 4), "does not check first")
        XCTAssertFalse(home(says: "No llegamos al servidor").exists, "the old failure is still on screen")
        XCTAssertTrue(app.staticTexts["Avisos activos"].waitForExistence(timeout: 15), "did not say what the new read found")
    }

    /// cn-31v.48: leaving the app cancels the status read. Back in it, home must not say that the server cannot be
    /// reached. The slow read keeps on screen what was there before the new answer. Run after a clean install, alone.
    func testLeavingTheAppIsNotAServerFailure() {
        let app = consentOnFirstRun(allowingLocation: true, extraArguments: ["-listensAfter", "120", "-statusDelay", "5"])
        app.buttons["acceptConsent"].tap()
        func home(says words: String) -> XCUIElement {
            app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS %@", words)).firstMatch
        }
        XCTAssertTrue(home(says: "Empezando a escuchar tu zona").waitForExistence(timeout: 20), "does not say that the server is starting")
        XCUIDevice.shared.press(.home)
        XCTAssertTrue(app.wait(for: .runningBackground, timeout: 10) || app.state == .runningBackgroundSuspended, "still in front")
        app.activate()
        XCTAssertFalse(home(says: "No llegamos al servidor").waitForExistence(timeout: 3), "leaving the app reads as a server failure")
        XCTAssertTrue(home(says: "Empezando a escuchar tu zona").exists, "home lost its state")
    }

    /// cn-ijv: the week goes from the server's answer to home's card and its screen. Run after a clean install, alone.
    func testTheWeekInTheServersAnswerOpensFromTheCard() {
        let app = consentOnFirstRun(allowingLocation: true, extraArguments: ["-gatewayWeek", "YES"])
        app.buttons["acceptConsent"].tap()
        XCTAssertTrue(app.staticTexts["Avisos activos"].waitForExistence(timeout: 20), "not covered after joining")
        let card = app.buttons["serverCard"]
        XCTAssertTrue(card.label.contains("Semana estable"), "the card says \(card.label)")
        card.tap()
        XCTAssertTrue(app.staticTexts["weekEvidence"].waitForExistence(timeout: 10), "the week did not open")
        XCTAssertTrue(app.staticTexts["weekEvidence"].label.contains("todavía no lo ha demostrado"), "unproven reads as proven")
    }

    private let sharedServerArguments = ["-fakeGateway", "YES", "-fakeToken", "YES", "-sharedServer", "YES"]

    private func joinSharedServerOnFirstRun() -> XCUIApplication {
        let app = consentOnFirstRun(allowingLocation: true)
        XCTAssertTrue(app.buttons["useOwnServer"].exists, "no way to use an own server instead")
        attach(app, "s2-12-first-run-consent-es")
        app.buttons["acceptConsent"].tap()
        XCTAssertTrue(app.staticTexts["Avisos activos"].waitForExistence(timeout: 20), "not covered after joining")
        attach(app, "s2-12-first-run-covered-es")
        return app
    }

    /// Clean install to the consent screen. Notifications are allowed; a refused location leaves the phone with no position.
    private func consentOnFirstRun(allowingLocation: Bool, extraArguments: [String] = []) -> XCUIApplication {
        let app = launchApp(sharedServerArguments + (allowingLocation ? ["-fakePosition", "YES"] : []) + extraArguments, language: "es")
        if app.buttons["continue"].waitForExistence(timeout: 20) { app.buttons["continue"].tap() }
        let accept = app.buttons["acceptConsent"]
        for _ in 0..<12 where !accept.waitForExistence(timeout: 3) {
            answerSystemPrompt(refusing: allowingLocation ? [] : [.location])
        }
        XCTAssertTrue(accept.exists, "no consent screen before joining")
        // iOS offers "Always" on top of the consent screen, and it would cover the picture.
        if allowingLocation { answerSystemPrompt() }
        return app
    }

    private func openSettings(_ app: XCUIApplication) {
        XCTAssertTrue(app.buttons["settings"].waitForExistence(timeout: 20), "home not shown")
        app.buttons["settings"].tap()
        XCTAssertTrue(app.navigationBars.firstMatch.waitForExistence(timeout: 10), "settings not shown")
    }

    private func attachConsentProof(_ app: XCUIApplication, language: String) {
        openSettings(app)
        scroll(app, to: app.staticTexts["consentProof"])
        attach(app, "s2-13-settings-consent-proof-\(language)")
    }

    private func tapAcceptAndReadTheReason(_ app: XCUIApplication, _ words: String, picture: String) {
        let accept = app.buttons["acceptConsent"]
        XCTAssertTrue(accept.waitForExistence(timeout: 20), "\(picture): no consent screen")
        // At accessibility text sizes the button comes after the whole text.
        for _ in 0..<25 where !accept.isHittable { app.swipeUp() }
        accept.tap()
        assertReasonOnScreen(app, "joinProblem", words, picture: picture)
    }

    private func firstRunAndPair(refusing refused: Set<Permission> = []) throws -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments += ["-fakeGateway", "YES", "-fakeToken", "YES", "-AppleLanguages", "(es)"]
        app.launch()
        let springboard = XCUIApplication(bundleIdentifier: "com.apple.springboard")

        // A phone that already saw the intro goes straight to pairing; a clean install starts here.
        let next = app.buttons["continue"]
        if next.waitForExistence(timeout: 20) {
            XCTAssertFalse(springboard.alerts.firstMatch.waitForExistence(timeout: 2), "a permission prompt before the person read why")
            next.tap()
        }
        var asked: Set<Permission> = []
        for _ in 0..<12 where !app.textFields["pairLink"].waitForExistence(timeout: 3) {
            if let permission = answerSystemPrompt(refusing: refused) { asked.insert(permission) }
        }
        // The pair screen asks for the camera. Unanswered, XCTest allows it by itself at the next tap.
        if refused.contains(.camera), let permission = answerSystemPrompt(refusing: refused) { asked.insert(permission) }
        let neverAsked = refused.subtracting(asked)
        if !neverAsked.isEmpty {
            continueAfterFailure = false
            XCTFail("iOS never asked for \(neverAsked.map { "\($0)" }.sorted().joined(separator: ", ")), so nothing was refused. "
                + "The Simulator can keep a yes to notifications after the app is removed: erase it and run this test alone.")
        }

        let field = app.textFields["pairLink"]
        XCTAssertTrue(field.waitForExistence(timeout: 10), "pair screen not shown")
        field.tap()
        field.typeText(link)
        app.buttons["useLink"].tap()
        let pair = app.buttons["pair"]
        XCTAssertTrue(pair.waitForExistence(timeout: 5), "no confirmation before the secret is spent")
        pair.tap()

        let state = app.descendants(matching: .any)["state"].firstMatch
        XCTAssertTrue(state.waitForExistence(timeout: 20), "home not shown")
        return app
    }

    /// P0 of build 3: tapping a push banner crashed the app. A shell loop sends the server's test push
    /// (`xcrun simctl push`) while this waits on the home screen.
    func testTappingAPushOpensTheAlertScreen() throws {
        try testFirstRunToCoveredWithAPastedLink()
        let app = XCUIApplication()
        XCUIDevice.shared.press(.home)
        let banner = XCUIApplication(bundleIdentifier: "com.apple.springboard").otherElements["NotificationShortLookView"].firstMatch
        XCTAssertTrue(banner.waitForExistence(timeout: 90), "no banner: send the push while this runs")
        banner.tap()
        XCTAssertTrue(app.wait(for: .runningForeground, timeout: 10), "app did not come to the foreground (crash?)")
        XCTAssertTrue(app.buttons["close"].waitForExistence(timeout: 10), "alert screen not shown after the tap")
    }
}

/// cn-31v.9: one picture of each shared-server screen, in Spanish and English, for a person to look at. Sample
/// states only, so no clean install between them: the whole class runs in one go. Names: `s2-NN-<state>-<language>`;
/// `-end` is the same screen scrolled down.
@MainActor
final class SharedServerScreensUITests: XCTestCase {
    func testIntroWithTheSharedServer() { capture("01-intro-shared", ["-sharedServer", "YES", "-state", "intro"], wait: "continue", isLong: true) }
    func testIntroWithAnOwnServer() { capture("02-intro-own", ["-state", "intro"], wait: "continue") }
    func testConsent() { capture("03-consent", ["-state", "consent"], wait: "useOwnServer", isLong: true) }
    func testConsentChanged() { capture("04-consent-changed", ["-state", "consent-changed"], wait: "leaveShared", isLong: true) }
    func testFull() { capture("05-full", ["-state", "full"], wait: "retryJoin") }
    /// cn-31v.48: the same fault on the two other screens that say why something failed.
    func testFullSaysWhyTheRetryFailed() {
        let app = launchApp(["-state", "full", "-fakeGateway", "YES", "-failingToken", "YES"], language: "es")
        XCTAssertTrue(app.buttons["retryJoin"].waitForExistence(timeout: 20), "full screen not shown")
        app.buttons["retryJoin"].tap()
        // Asked only if this Simulator has no answer yet. Either reason will do: what is tested is that it shows.
        answerSystemPrompt()
        assertReasonOnScreen(app, "joinProblem", "", picture: "s2-21-full-reason-es")
    }

    func testPairSaysWhyALinkIsWrong() {
        for (size, category) in [("normal", "UICTContentSizeCategoryL"), ("accessibility", "UICTContentSizeCategoryAccessibilityM")] {
            let app = launchApp(["-sharedServer", "YES", "-state", "pair", "-UIPreferredContentSizeCategoryName", category], language: "es")
            let field = app.textFields["pairLink"]
            XCTAssertTrue(field.waitForExistence(timeout: 20), "\(size): pair screen not shown")
            answerSystemPrompt()
            field.tap()
            field.typeText("hola")
            app.buttons["useLink"].tap()
            assertReasonOnScreen(app, "pairProblem", "no es de Canarito", picture: "s2-22-pair-reason-\(size)-es")
        }
    }

    func testPair() { capture("06-pair-optional", ["-sharedServer", "YES", "-state", "pair"], wait: "useSharedServer", isLong: true, asksForCamera: true) }
    func testHomeCovered() { capture("07-home-covered", ["-state", "shared"], wait: "serverCard") }
    func testHomeNotListening() { capture("08-home-not-listening", ["-state", "shared-not-listening"], wait: "action") }
    func testHomeChecking() { capture("15-home-checking", ["-state", "shared-checking"], wait: "serverCard") }
    func testHomeStarting() { capture("23-home-starting", ["-state", "shared-starting"], wait: "serverCard") }
    func testHomeUnreachable() { capture("16-home-unreachable", ["-state", "shared-unreachable"], wait: "action") }
    func testHomeReceptorDown() { capture("17-home-receptor-down", ["-state", "shared-receptor-down"], wait: "action") }
    func testHomeRelayDown() { capture("18-home-relay-down", ["-state", "shared-relay-down"], wait: "action") }

    func testSettingsOnTheSharedServerAndLeaving() {
        for (language, question) in [("es", "¿Salir del servidor de Canarito?"), ("en", "Leave the Canarito server?")] {
            let app = captureSettings("09-settings-shared", ["-state", "shared"], scrollingTo: "leaveShared", language: language)
            app.buttons["leaveShared"].tap()
            let dialog = app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS %@", question)).firstMatch
            XCTAssertTrue(dialog.waitForExistence(timeout: 10), "\(language): leaving does not ask first")
            attach(app, "s2-10-leave-dialog-\(language)")
        }
    }

    /// cn-ijv: what happens now is above the week, in home's words.
    func testWeekOpensFromTheServerCard() {
        for (language, card, label, now) in [("es", "Semana inestable", "Inestable", "Avisos activos"), ("en", "Unstable week", "Unstable", "Alerts on")] {
            let app = launchApp(["-state", "shared", "-week", "unstable"], language: language)
            XCTAssertTrue(app.buttons["serverCard"].waitForExistence(timeout: 20), "\(language): no server card")
            XCTAssertTrue(app.buttons["serverCard"].label.contains(card), "\(language): the card says \(app.buttons["serverCard"].label)")
            attach(app, "s2-24-home-week-\(language)")
            app.buttons["serverCard"].tap()
            let nowRow = element(app, "weekNow"), labelRow = element(app, "weekLabel")
            XCTAssertTrue(nowRow.waitForExistence(timeout: 10), "\(language): the week did not open")
            XCTAssertTrue(nowRow.label.contains(now), "\(language): now says \(nowRow.label)")
            XCTAssertTrue(labelRow.label.contains(label), "\(language): the label says \(labelRow.label)")
            XCTAssertLessThan(nowRow.frame.maxY, labelRow.frame.minY, "\(language): the week goes before now")
            attach(app, "s2-25-week-unstable-\(language)")
            scrollToEnd(app)
            attach(app, "s2-25-week-unstable-end-\(language)")
        }
    }

    func testAProblemNowGoesBeforeAStableWeek() {
        let app = launchApp(["-state", "shared-relay-down", "-week", "stable"], language: "es")
        let card = app.buttons["serverCard"]
        XCTAssertTrue(card.waitForExistence(timeout: 20), "no server card")
        XCTAssertTrue(card.label.contains("Problema ahora"), "the card says \(card.label)")
        XCTAssertFalse(card.label.contains("Semana estable"), "a stable week hides the problem")
        card.tap()
        XCTAssertTrue(element(app, "weekNow").waitForExistence(timeout: 10), "the week did not open")
        XCTAssertTrue(element(app, "weekNow").label.contains("Los avisos pueden no llegar"), "now says \(element(app, "weekNow").label)")
        XCTAssertFalse(app.staticTexts["weekEvidence"].label.contains("No hay señales de falla"), "says there is no fault during one")
        attach(app, "s2-26-week-problem-now-es")
    }

    /// The record can keep an outage open for up to a minute after the server is fine again.
    func testAnOutageGoesOnOnlyWhileThereIsAProblemNow() {
        for (state, shown, hidden) in [("shared", "Duró al menos", "Sigue ahora"), ("shared-relay-down", "Sigue ahora", "Duró al menos")] {
            let app = launchApp(["-state", state, "-week", "unstable", "-sheet", "week"], language: "es")
            XCTAssertTrue(element(app, "weekNow").waitForExistence(timeout: 20), "\(state): the week did not open")
            func row(saying words: String) -> XCUIElement { app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS %@", words)).firstMatch }
            XCTAssertTrue(row(saying: shown).exists, "\(state): no outage says «\(shown)»")
            XCTAssertFalse(row(saying: hidden).exists, "\(state): an outage says «\(hidden)»")
            XCTAssertFalse(app.staticTexts["weekBar"].label.contains(" 0 "), "\(state): the bar's sentence counts zeros")
            attach(app, "s2-28-week-open-outage-\(state)-es")
        }
    }

    /// An older server, or one with no record yet: the card is the one of before, and opens Settings.
    func testWithNoWeekTheCardOpensSettings() {
        let app = launchApp(["-state", "shared"], language: "es")
        let card = app.buttons["serverCard"]
        XCTAssertTrue(card.waitForExistence(timeout: 20), "no server card")
        XCTAssertFalse(card.label.contains("Semana"), "the card says \(card.label)")
        card.tap()
        XCTAssertTrue(app.navigationBars["Ajustes"].waitForExistence(timeout: 10), "settings not shown")
    }

    /// Every other week, for a person to look at, and the fullest one at the largest text size.
    func testWeekPictures() {
        let largest = ["-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityXXXL"]
        let shots: [(String, String, [String])] = [("stable", "covered", []), ("proven", "covered", []), ("canary", "shared", []), ("intermittent", "shared", []), ("new", "covered", []),
                     ("unknown", "shared", []), ("unstable", "covered", largest)]
        for (week, state, size) in shots {
            let app = launchApp(["-state", state, "-week", week, "-sheet", "week"] + size, language: "es")
            XCTAssertTrue(element(app, "weekNow").waitForExistence(timeout: 20), "\(week): the week did not open")
            attach(app, "s2-27-week-\(week)\(size.isEmpty ? "" : "-largest")-es")
            scroll(app, to: app.staticTexts["weekEvidence"])
            attach(app, "s2-27-week-\(week)\(size.isEmpty ? "" : "-largest")-end-es")
        }
    }

    private func element(_ app: XCUIApplication, _ identifier: String) -> XCUIElement { app.descendants(matching: .any)[identifier].firstMatch }

    func testSettingsOnAnOwnServer() {
        for language in ["es", "en"] {
            _ = captureSettings("11-settings-own", ["-sharedServer", "YES", "-state", "covered"], scrollingTo: "useSharedServer", language: language)
        }
    }

    private func capture(_ name: String, _ arguments: [String], wait identifier: String, isLong: Bool = false, asksForCamera: Bool = false) {
        for language in ["es", "en"] {
            let app = launchApp(arguments, language: language)
            XCTAssertTrue(app.buttons[identifier].waitForExistence(timeout: 20), "\(name) \(language): \(identifier) missing")
            if asksForCamera { answerSystemPrompt() }
            attach(app, "s2-\(name)-\(language)")
            guard isLong else { continue }
            scrollToEnd(app)
            attach(app, "s2-\(name)-end-\(language)")
        }
    }

    private func captureSettings(_ name: String, _ arguments: [String], scrollingTo identifier: String, language: String) -> XCUIApplication {
        let app = launchApp(arguments + ["-sheet", "settings"], language: language)
        XCTAssertTrue(app.navigationBars.firstMatch.waitForExistence(timeout: 20), "\(name) \(language): settings not shown")
        attach(app, "s2-\(name)-\(language)")
        scroll(app, to: app.buttons[identifier])
        attach(app, "s2-\(name)-end-\(language)")
        return app
    }
}

/// cn-31v.29: the App Store pictures, named `store-<locale>-<place in the store>-<screen>`. App Store Connect takes
/// them only at 1320x2868, an iPhone 18 Pro Max: on any other Simulator this is skipped. The 9:41 status bar is set
/// from outside, with `simctl status_bar`. How to run and save: ios/appstore/screenshots/README.md.
@MainActor
final class StoreScreenshotsUITests: XCTestCase {
    func testStoreScreenshots() throws {
        let shots = [("1-intro", ["-sharedServer", "YES", "-state", "intro"], "continue"),
                     ("2-covered", ["-state", "shared"], "serverCard"),
                     ("3-alert", ["-state", "alert"], "close"),
                     ("4-unreachable", ["-state", "shared-unreachable"], "action")]
        for (locale, language) in [("es-MX", "es"), ("en-US", "en")] {
            for (name, arguments, button) in shots {
                let app = launchApp(arguments, language: language)
                try XCTSkipUnless(app.frame.size == CGSize(width: 440, height: 956), "not an iPhone 18 Pro Max: \(app.frame.size)")
                XCTAssertTrue(app.buttons[button].waitForExistence(timeout: 20), "\(name) \(locale): \(button) missing")
                attach(app, "store-\(locale)-\(name)")
            }
            // An own server: on the Canarito server this screen shows the operator's phone number.
            let app = launchApp(["-sharedServer", "YES", "-state", "covered", "-sheet", "settings"], language: language)
            XCTAssertTrue(app.navigationBars.firstMatch.waitForExistence(timeout: 20), "settings \(locale): not shown")
            attach(app, "store-\(locale)-5-settings")
        }
    }
}

/// The system accessibility audit on each sample screen: contrast, hit areas, labels, Dynamic Type clipping.
@MainActor
final class AccessibilityAuditUITests: XCTestCase {
    private func audit(_ state: String, wait identifier: String, asksForCamera: Bool = false, arguments: [String] = [],
                       leavingOut isKnown: @escaping (XCUIAccessibilityAuditIssue) -> Bool = { _ in false }) throws {
        let app = XCUIApplication()
        app.launchArguments += ["-state", state, "-AppleLanguages", "(es)"] + arguments
        app.launch()
        XCTAssertTrue(app.descendants(matching: .any)[identifier].firstMatch.waitForExistence(timeout: 10), "\(state): \(identifier) missing")
        if asksForCamera { answerSystemPrompt() }
        // With a system prompt on top, the audit only says -902 "Invalid target app", and a prompt left open
        // does the same to the tests that follow.
        let prompt = XCUIApplication(bundleIdentifier: "com.apple.springboard").alerts.firstMatch
        XCTAssertTrue(prompt.waitForNonExistence(timeout: 5), "\(state): a system prompt covers the app: \(prompt.label)")
        try app.performAccessibilityAudit { isKnown($0) }
    }

    func testCovered() throws { try audit("covered", wait: "state") }
    func testUnreachable() throws { try audit("unreachable", wait: "action") }
    func testNotificationsOff() throws { try audit("notifications-off", wait: "notificationsButton") }
    func testTravelWarning() throws { try audit("travel-warning", wait: "travelWarningButton") }
    func testLocationOff() throws { try audit("location-off", wait: "locationButton") }
    func testAlert() throws { try audit("alert", wait: "close") }
    func testLateAlert() throws { try audit("alert-late", wait: "lateTag") }
    func testDrillAlert() throws { try audit("alert-drill", wait: "drillBand") }
    func testTestAlert() throws { try audit("alert-test", wait: "testBand") }
    func testAfter() throws { try audit("after", wait: "afterTitle") }
    func testIntro() throws { try audit("intro", wait: "continue") }
    /// Left out: contrast and Dynamic Type of «Listo», and nothing else. It is the system's button in the navigation bar,
    /// and the Settings sheet gets the same two findings for the same button (iOS 27.0 Simulator, 2026-12-20). iOS does
    /// not grow the text of a bar button, and no variant of it passed both. Its contrast, measured on the picture, is
    /// 5.9:1 on its glass, over the 4.5:1 of PRODUCT.md.
    func testWeek() throws {
        try audit("covered", wait: "weekNow", arguments: ["-week", "unstable", "-sheet", "week"], leavingOut: { issue in
            issue.element?.label == "Listo" && (issue.auditType == .contrast || issue.auditType == .dynamicType)
        })
    }
    func testPair() throws { try audit("pair", wait: "pairLink", asksForCamera: true) }
}

/// System prompts come in the Simulator's language, not the app's.
private let allowLabels = ["Allow", "Permitir", "Allow While Using App", "Permitir al usar la app", "Keep Only While Using", "Mantener solo al usar la app", "OK"]
private let denyLabels = ["Don’t Allow", "Don't Allow", "No permitir"]

/// What a system prompt asks for, read from its title. The order says nothing: iOS skips a prompt it already has an answer for.
private enum Permission: CaseIterable {
    case notifications, location, camera

    var titleWords: [String] {
        switch self {
        case .notifications: ["notific"]
        case .location: ["location", "ubicación"]
        case .camera: ["camera", "cámara"]
        }
    }
}

@MainActor
private extension XCTestCase {
    /// The region goes with the language: dates on screen follow it.
    func launchApp(_ arguments: [String], language: String) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = arguments + ["-AppleLanguages", "(\(language))", "-AppleLocale", language == "es" ? "es_CO" : "en_US"]
        app.launch()
        return app
    }

    /// Answers the prompt on screen, if there is one, and says what it asked for.
    @discardableResult
    func answerSystemPrompt(refusing refused: Set<Permission> = []) -> Permission? {
        let alert = XCUIApplication(bundleIdentifier: "com.apple.springboard").alerts.firstMatch
        guard alert.waitForExistence(timeout: 3) else { return nil }
        let title = alert.label
        guard let permission = Permission.allCases.first(where: { $0.titleWords.contains(where: title.localizedCaseInsensitiveContains) }) else {
            XCTFail("unknown system prompt: \(title)")
            return nil
        }
        let labels = refused.contains(permission) ? denyLabels : allowLabels
        guard let button = alert.buttons.allElementsBoundByIndex.first(where: { labels.contains($0.label) }) else {
            XCTFail("no known button on the system prompt: \(title)")
            return nil
        }
        button.tap()
        return permission
    }

    /// Slow swipes: a fast one can throw a row of the list past the top, and the list then drops it from the tree.
    func scroll(_ app: XCUIApplication, to element: XCUIElement) {
        func isOnScreen() -> Bool { element.exists && element.isHittable && app.frame.contains(element.frame) }
        for _ in 0..<10 where !isOnScreen() { app.swipeUp(velocity: .slow) }
        XCTAssertTrue(isOnScreen(), "could not scroll to \(element)")
    }

    /// No scrolling here on purpose: the person does not know there is something to look for.
    func assertReasonOnScreen(_ app: XCUIApplication, _ identifier: String, _ words: String, picture: String) {
        let reason = app.staticTexts[identifier]
        XCTAssertTrue(reason.waitForExistence(timeout: 75), "\(picture): no reason shown")
        attach(app, picture)
        XCTAssertTrue(reason.isHittable, "\(picture): the reason is not on screen")
        XCTAssertGreaterThanOrEqual(reason.frame.minY, app.frame.minY, "\(picture): the reason starts above the screen")
        if !words.isEmpty { XCTAssertTrue(reason.label.contains(words), "\(picture): says \(reason.label)") }
    }

    func scrollToEnd(_ app: XCUIApplication) {
        for _ in 0..<3 { app.swipeUp() }
    }

    func attach(_ app: XCUIApplication, _ name: String) {
        // An element is in the tree before its sheet, dialog or fade has finished moving.
        Thread.sleep(forTimeInterval: 1)
        let shot = XCTAttachment(screenshot: app.screenshot())
        shot.name = name
        shot.lifetime = .keepAlways
        add(shot)
    }
}
