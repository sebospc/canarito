import XCTest
@testable import CanaritoCore

final class ServerWeekTests: XCTestCase {
    private let now = Date(timeIntervalSince1970: 1_791_650_000)
    private let hour: TimeInterval = 60 * 60
    private var day: TimeInterval { 24 * hour }

    private func outage(_ startAgo: TimeInterval, lasting length: TimeInterval?, _ cause: ServerWeek.Cause = .off, counted: Bool = true) -> ServerWeek.Outage {
        ServerWeek.Outage(start: now - startAgo, end: length.map { now - startAgo + $0 }, cause: cause, isCounted: counted)
    }

    private func week(_ label: ServerWeek.Label = .stable, recordedFor: TimeInterval? = nil, outages: [ServerWeek.Outage] = [], count: Int? = nil,
                      proof: ServerWeek.Proof? = nil) -> ServerWeek {
        ServerWeek(label: label, since: now - (recordedFor ?? 30 * day), outages: outages, outageCount: count ?? outages.count, proof: proof)
    }

    func testAWeekWithNoOutagesIsSevenFineDays() {
        XCTAssertEqual(week().days(until: now), Array(repeating: .fine, count: 7))
        XCTAssertEqual(week(recordedFor: 7 * day).days(until: now), Array(repeating: .fine, count: 7))
    }

    func testEachOutageMarksEveryDayItTouches() {
        let outages = [outage(hour, lasting: nil), outage(2 * day + hour, lasting: 2 * hour), outage(9 * day, lasting: 2 * day + hour)]
        XCTAssertEqual(week(outages: outages).days(until: now), [.outage, .fine, .fine, .fine, .outage, .outage, .outage],
                       "from before the week, across midnight of two days, and going on now")
    }

    func testAShortPlannedRestartIsNotAnOutageAndALongOneIs() {
        XCTAssertEqual(week(outages: [outage(hour, lasting: 600, .maintenance, counted: false)]).days(until: now).last, .fine)
        XCTAssertEqual(week(outages: [outage(hour, lasting: 1800, .maintenance)]).days(until: now).last, .outage)
    }

    func testADayThatIsNotWhollyKnownIsNeverFine() {
        XCTAssertEqual(week(recordedFor: 2.5 * day).days(until: now), [.unknown, .unknown, .unknown, .unknown, .unknown, .fine, .fine])
        XCTAssertEqual(week(.new, recordedFor: hour).days(until: now), Array(repeating: .unknown, count: 7))
        // The server sends 50 at most: before the oldest one it sent, there may be others.
        let cut = week(.unstable, outages: [outage(hour, lasting: 600), outage(1.5 * day, lasting: 600)], count: 60)
        XCTAssertEqual(cut.days(until: now), [.unknown, .unknown, .unknown, .unknown, .unknown, .outage, .outage])
        XCTAssertEqual(week(.unstable, count: 3).days(until: now), Array(repeating: .unknown, count: 7), "a count with no list")
    }

    func testTheLatestTenAreShownAndTheRestCounted() {
        let many = (1...12).map { outage(Double($0) * hour, lasting: 600) }
        XCTAssertEqual(week(outages: many, count: 60).latestOutages.first, many.first)
        XCTAssertEqual(week(outages: many, count: 60).latestOutages.count, 10)
        XCTAssertEqual(week(outages: many, count: 60).unlistedCount, 50)
        XCTAssertEqual(week(outages: many, count: 1).unlistedCount, 2, "a count below the list is not believed")
        XCTAssertEqual(week().unlistedCount, 0)
    }

    func testPlannedRestartsNeverPushAnOutageOutOfTheList() {
        let restarts = (1...12).map { outage(Double($0) * hour, lasting: 540, .maintenance, counted: false) }
        let real = outage(5 * day, lasting: 2 * hour)
        let shown = week(outages: restarts + [real]).latestOutages
        XCTAssertEqual(shown, Array(restarts.prefix(9)) + [real], "newest first, the outage kept")
    }

    func testAnOpenOutageGoesOnOnlyWhileTheServerHasAProblemNow() {
        let open = outage(2 * hour, lasting: nil, .relay)
        XCTAssertEqual(open.length(until: now, hasProblemNow: true), .goingOn(2 * hour))
        XCTAssertEqual(open.length(until: now, hasProblemNow: false), .atLeast(2 * hour))
        XCTAssertEqual(outage(2 * hour, lasting: 600).length(until: now, hasProblemNow: true), .lasted(600), "another one is over")
        XCTAssertEqual(outage(-60, lasting: nil).length(until: now, hasProblemNow: true), .goingOn(0), "the phone's clock is behind")
    }

    func testWithNoProofItNeverSaysItWorksNorHidesAFault() {
        XCTAssertEqual(week().evidence(hasProblemNow: false), .unprovenWithNoFault)
        XCTAssertEqual(week(.new, recordedFor: hour).evidence(hasProblemNow: false), .unprovenWithNoFault)
        XCTAssertEqual(week(outages: [outage(hour, lasting: 600, .maintenance, counted: false)]).evidence(hasProblemNow: false), .unprovenWithNoFault)
        XCTAssertEqual(week().evidence(hasProblemNow: true), .unproven)
        XCTAssertEqual(week(outages: [outage(hour, lasting: 600)]).evidence(hasProblemNow: false), .unproven)
        XCTAssertEqual(week(count: 1).evidence(hasProblemNow: false), .unproven)
        XCTAssertEqual(week(.unknown).evidence(hasProblemNow: false), .unproven)
        let proof = ServerWeek.Proof(at: now - day, source: .alert)
        XCTAssertEqual(week(proof: proof).evidence(hasProblemNow: true), .proven(proof))
    }

    func testOnlyTheServersOwnProblemsGoBeforeTheWeek() {
        let problems: [HomeState] = [.notCovered, .error(.serverUnreachable), .error(.receptorDown), .error(.relayDown), .error(.removedByServer)]
        let others: [HomeState] = [.checking, .starting, .noAlertsInCountry, .alertsHereUnknown, .covered, .error(.notificationsOff), .error(.timeSensitiveOff), .error(.notRegistered)]
        func answer(relayOK: Bool, listening: Bool = true) -> StatusOutcome {
            .ok(ServerStatus(receptor: "canarito", covered: relayOK && listening, receptorUp: true, relayOK: relayOK, following: true,
                             listening: listening, channelOK: true), at: now)
        }
        for lastAnswer in [answer(relayOK: true), .unknown, .failed] {
            XCTAssertTrue(problems.allSatisfy { $0.isServerProblem(lastAnswer: lastAnswer) })
            XCTAssertFalse(others.contains { $0.isServerProblem(lastAnswer: lastAnswer) })
        }
        XCTAssertTrue(HomeState.error(.notRegistered).isServerProblem(lastAnswer: answer(relayOK: false)), "the phone's problem hides the server's on home")
        XCTAssertFalse(HomeState.starting.isServerProblem(lastAnswer: answer(relayOK: true, listening: false)), "a normal start")
    }

    func testAStableWeekChangesNothingAboutNow() {
        let status = ServerStatus(receptor: "canarito", covered: true, receptorUp: true, relayOK: false, following: true, week: week())
        XCTAssertFalse(status.isHealthy)
        let pairing = Pairing(server: URL(string: "https://a.example.org")!, relay: URL(string: "https://b.example.org")!, serverID: "s",
                              deviceID: "d", receptor: "casa", language: "es")
        XCTAssertEqual(HomeState.derive(HomeInputs(pairing: pairing, notifications: .granted, location: .always, registration: .registered,
                                                   status: .ok(status, at: now), now: now)), .error(.relayDown))
    }
}
