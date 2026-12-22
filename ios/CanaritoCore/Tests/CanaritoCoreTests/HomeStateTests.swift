import XCTest
@testable import CanaritoCore

final class HomeStateTests: XCTestCase {
    private let now = Date(timeIntervalSince1970: 1_791_650_000)
    private let pairing = Pairing(server: URL(string: "https://canarito.example.org")!, relay: URL(string: "https://relay.example.org")!,
                                  serverID: "s", deviceID: "d", receptor: "casa", language: "es")

    private func status(covered: Bool = true, receptorUp: Bool = true, relayOK: Bool = true, following: Bool = true) -> ServerStatus {
        ServerStatus(receptor: "casa", covered: covered, receptorUp: receptorUp, relayOK: relayOK, following: following)
    }

    private func inputs(pairing: Pairing?? = nil, notifications: NotificationAccess = .granted, timeSensitiveOn: Bool = true,
                        location: LocationAccess = .always, registration: Registration = .registered,
                        status: StatusOutcome? = nil, joinedAgo: TimeInterval? = nil, alert: EarthquakeAlert? = nil) -> HomeInputs {
        HomeInputs(pairing: pairing ?? self.pairing, notifications: notifications, timeSensitiveOn: timeSensitiveOn, location: location,
                   registration: registration, status: status ?? .ok(self.status(), at: now), joinedAt: joinedAgo.map { now - $0 }, alert: alert, now: now)
    }

    private func alert(sentAgo: TimeInterval) -> EarthquakeAlert {
        EarthquakeAlert(id: "e1", title: "Alerta de sismo", body: "Sismo M5.4", sentAt: now - sentAgo)
    }

    func testAllGoodIsCovered() {
        XCTAssertEqual(HomeState.derive(inputs()), .covered)
    }

    func testNotPairedOrNeverAskedIsNotSetUp() {
        XCTAssertEqual(HomeState.derive(inputs(pairing: .some(nil))), .notSetUp)
        XCTAssertEqual(HomeState.derive(inputs(notifications: .notDetermined)), .notSetUp)
        XCTAssertEqual(HomeState.derive(inputs(location: .notDetermined)), .notSetUp)
    }

    func testNotificationsOffStillShowsTheServerState() {
        XCTAssertEqual(HomeState.derive(inputs(notifications: .denied, status: .failed)), .error(.serverUnreachable))
        XCTAssertEqual(HomeState.derive(inputs(notifications: .denied, status: .ok(status(covered: false), at: now))), .notCovered)
        XCTAssertEqual(HomeState.derive(inputs(notifications: .denied)), .error(.notificationsOff))
    }

    /// Guideline 5.1.1: location is optional. A refusal shows the server's state, with a card (locationNotice).
    func testLocationOffStillShowsTheServerState() {
        XCTAssertEqual(HomeState.derive(inputs(location: .denied)), .covered)
        XCTAssertEqual(HomeState.derive(inputs(location: .denied, status: .failed)), .error(.serverUnreachable))
    }

    func testAnActiveAlertWinsOverEverything() {
        let live = alert(sentAgo: 5)
        XCTAssertEqual(HomeState.derive(inputs(pairing: .some(nil), status: .failed, alert: live)), .alert(live))
    }

    func testAnExpiredAlertNoLongerCoversTheScreen() {
        XCTAssertEqual(HomeState.derive(inputs(alert: alert(sentAgo: 181))), .covered)
    }

    func testEachProblemIsLoudNeverGreen() {
        XCTAssertEqual(HomeState.derive(inputs(notifications: .denied)), .error(.notificationsOff))
        XCTAssertEqual(HomeState.derive(inputs(registration: .pending)), .error(.notRegistered))
        XCTAssertEqual(HomeState.derive(inputs(status: .failed)), .error(.serverUnreachable))
        XCTAssertEqual(HomeState.derive(inputs(status: .notPaired)), .error(.removedByServer))
        XCTAssertEqual(HomeState.derive(inputs(status: .ok(status(relayOK: false), at: now))), .error(.relayDown))
        XCTAssertEqual(HomeState.derive(inputs(status: .ok(status(receptorUp: false), at: now))), .error(.receptorDown))
        XCTAssertEqual(HomeState.derive(inputs(timeSensitiveOn: false)), .error(.timeSensitiveOff))
    }

    func testAnOldAnswerCountsAsNoAnswer() {
        let old = StatusOutcome.ok(status(), at: now - HomeState.statusFreshness - 1)
        XCTAssertEqual(HomeState.derive(inputs(status: old)), .error(.serverUnreachable))
    }

    /// cn-31v.52: back in the app, home checks before it says that the server cannot be reached.
    func testComingBackAfterAFailureOrAnOldAnswerIsCheckingAgain() {
        let old = StatusOutcome.ok(status(), at: now - HomeState.statusFreshness - 1)
        for outcome in [StatusOutcome.failed, old, .unknown] {
            XCTAssertEqual(HomeState.derive(inputs(status: outcome.onReturn(at: now))), .checking, "\(outcome)")
        }
    }

    func testComingBackKeepsWhatIsStillTrue() {
        let fresh = StatusOutcome.ok(status(), at: now - HomeState.statusFreshness)
        XCTAssertEqual(fresh.onReturn(at: now), fresh)
        XCTAssertEqual(HomeState.derive(inputs(status: fresh.onReturn(at: now))), .covered)
        let freshProblem = StatusOutcome.ok(status(relayOK: false), at: now - 60)
        XCTAssertEqual(HomeState.derive(inputs(status: freshProblem.onReturn(at: now))), .error(.relayDown))
        XCTAssertEqual(StatusOutcome.notPaired.onReturn(at: now), .notPaired)
    }

    /// cn-31v.53: iOS can freeze a background read, and it then fails just after the person comes back.
    func testAReadFromBeforeComingBackPutsNoErrorOnTheOpenApp() {
        for reader in [StatusReader.openApp, .background] {
            XCTAssertFalse(StatusOutcome.countsAsFailure(reader: reader, wasCancelled: false, startedBeforeReturn: true, appIsOpen: true), "\(reader)")
        }
        // Back in the app and out again: no other read is coming, so the failure must reach the person.
        XCTAssertTrue(StatusOutcome.countsAsFailure(reader: .background, wasCancelled: false, startedBeforeReturn: true, appIsOpen: false))
    }

    /// cn-31v.51: the time of a background refresh ran out with no answer.
    func testABackgroundReadThatIOSCutsShortIsAFailure() {
        XCTAssertTrue(StatusOutcome.countsAsFailure(reader: .background, wasCancelled: true, startedBeforeReturn: false, appIsOpen: false))
    }

    func testACancelledReadOfTheAppItselfIsNotAFailure() {
        for isOpen in [true, false] {
            XCTAssertFalse(StatusOutcome.countsAsFailure(reader: .openApp, wasCancelled: true, startedBeforeReturn: false, appIsOpen: isOpen), "open: \(isOpen)")
        }
        XCTAssertFalse(StatusOutcome.countsAsFailure(reader: .background, wasCancelled: true, startedBeforeReturn: false, appIsOpen: true), "the open app is asking")
    }

    func testAReadThatEndsByItselfWithNoAnswerIsAFailure() {
        for reader in [StatusReader.openApp, .background] {
            for isOpen in [true, false] {
                XCTAssertTrue(StatusOutcome.countsAsFailure(reader: reader, wasCancelled: false, startedBeforeReturn: false, appIsOpen: isOpen), "\(reader), open: \(isOpen)")
            }
        }
    }

    func testNoAnswerYetIsChecking() {
        XCTAssertEqual(HomeState.derive(inputs(status: .unknown)), .checking)
    }

    func testNotCoveredIsItsOwnStateAndBrokenWinsOverIt() {
        XCTAssertEqual(HomeState.derive(inputs(status: .ok(status(covered: false), at: now))), .notCovered)
        XCTAssertEqual(HomeState.derive(inputs(status: .ok(status(covered: false, relayOK: false), at: now))), .error(.relayDown))
    }

    /// (d) Either shared field false: alerts may not arrive, even if a server ever said covered.
    func testASharedServerNotListeningOrWithTheChannelInDoubtIsNotCovered() {
        func shared(listening: Bool, channelOK: Bool) -> StatusOutcome {
            .ok(ServerStatus(receptor: "canarito", covered: true, receptorUp: true, relayOK: true, following: true,
                             listening: listening, channelOK: channelOK), at: now)
        }
        XCTAssertEqual(HomeState.derive(inputs(status: shared(listening: true, channelOK: true))), .covered)
        XCTAssertEqual(HomeState.derive(inputs(status: shared(listening: false, channelOK: true))), .notCovered)
        XCTAssertEqual(HomeState.derive(inputs(status: shared(listening: true, channelOK: false))), .notCovered)
    }

    /// cn-31v.48: the listener needs about a minute to reach a new area. For a fixed time that is not a problem yet.
    func testRightAfterJoiningTheServerIsStartingAndNeverCovered() {
        func state(joinedAgo: TimeInterval?, covered: Bool = false, receptorUp: Bool = true, relayOK: Bool = true, listening: Bool? = false,
                   channelOK: Bool? = true, notifications: NotificationAccess = .granted) -> HomeState {
            let status = ServerStatus(receptor: "canarito", covered: covered, receptorUp: receptorUp, relayOK: relayOK, following: true,
                                      listening: listening, channelOK: channelOK)
            return HomeState.derive(inputs(notifications: notifications, status: .ok(status, at: now), joinedAgo: joinedAgo))
        }
        XCTAssertEqual(state(joinedAgo: 0), .starting)
        XCTAssertEqual(state(joinedAgo: HomeState.startingTime - 1), .starting)
        XCTAssertEqual(state(joinedAgo: 5, notifications: .denied), .starting)
        XCTAssertEqual(state(joinedAgo: 5, covered: true), .starting, "not listening is never covered")
        XCTAssertEqual(state(joinedAgo: 5, covered: true, listening: true), .covered, "as soon as the server says so")

        XCTAssertEqual(state(joinedAgo: HomeState.startingTime), .notCovered, "the time ran out")
        XCTAssertEqual(state(joinedAgo: nil), .notCovered, "joined with an older version")
        XCTAssertEqual(state(joinedAgo: -60), .notCovered, "the phone's clock went back")
        XCTAssertEqual(state(joinedAgo: 5, channelOK: false), .notCovered, "the channel is in doubt")
        XCTAssertEqual(state(joinedAgo: 5, receptorUp: false), .error(.receptorDown))
        XCTAssertEqual(state(joinedAgo: 5, relayOK: false), .error(.relayDown))
        XCTAssertEqual(state(joinedAgo: 5, listening: nil, channelOK: nil), .notCovered, "an own server does not start like this")
    }

    /// cn-nel: Google sends no alerts in some countries. That is not a failure, and never covered.
    func testWhereGoogleDoesNotAlertTheReasonIsTheCountry() {
        func state(_ alertsHere: ServerStatus.AlertsHere?, covered: Bool = false, receptorUp: Bool = true, listening: Bool? = true,
                   channelOK: Bool? = true, joinedAgo: TimeInterval? = nil) -> HomeState {
            let status = ServerStatus(receptor: "canarito", covered: covered, receptorUp: receptorUp, relayOK: true, following: true,
                                      listening: listening, channelOK: channelOK, alertsHere: alertsHere)
            return HomeState.derive(inputs(status: .ok(status, at: now), joinedAgo: joinedAgo))
        }
        XCTAssertEqual(state(.no), .noAlertsInCountry)
        XCTAssertEqual(state(.no, covered: true), .noAlertsInCountry, "never covered, whatever the server says")
        XCTAssertEqual(state(.no, listening: false, joinedAgo: 5), .noAlertsInCountry, "not \"starting\": it will not turn good by itself")
        XCTAssertEqual(state(.no, channelOK: false), .noAlertsInCountry)
        XCTAssertEqual(state(.no, listening: nil, channelOK: nil), .noAlertsInCountry, "an own server")
        XCTAssertEqual(state(.no, receptorUp: false), .error(.receptorDown), "a broken server goes first")

        XCTAssertEqual(state(.unknown), .alertsHereUnknown)
        XCTAssertEqual(state(.unknown, covered: true), .alertsHereUnknown)
        XCTAssertEqual(state(.unknown, listening: false, joinedAgo: 5), .starting)
        XCTAssertEqual(state(.unknown, listening: false), .notCovered)
        XCTAssertEqual(state(.unknown, channelOK: false), .notCovered)
        XCTAssertEqual(state(.unknown, listening: false, channelOK: nil), .notCovered, "an own server whose receptor does not hear")
        XCTAssertEqual(state(.unknown, listening: false, channelOK: nil, joinedAgo: 5), .notCovered, "and it is never starting")

        XCTAssertEqual(state(.yes, covered: true), .covered)
        XCTAssertEqual(state(nil, covered: true), .covered, "an older server")
        XCTAssertEqual(state(nil), .notCovered)
    }

    func testLocationNoticeOnlyForAFollowingReceptor() {
        let following = StatusOutcome.ok(status(), at: now)
        XCTAssertEqual(HomeState.locationNotice(location: .whileUsing, status: following), .travel)
        XCTAssertEqual(HomeState.locationNotice(location: .denied, status: following), .off)
        XCTAssertNil(HomeState.locationNotice(location: .always, status: following))
        XCTAssertNil(HomeState.locationNotice(location: .denied, status: .ok(status(following: false), at: now)), "a fixed receptor needs no position")
        XCTAssertNil(HomeState.locationNotice(location: .whileUsing, status: .failed))
    }
}
