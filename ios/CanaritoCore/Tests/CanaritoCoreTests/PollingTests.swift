import XCTest
@testable import CanaritoCore

@MainActor
final class PollingTests: XCTestCase {
    func testReturnsTheValueThatArrivesLate() async {
        var calls = 0
        let found = await Polling.wait(attempts: 10, interval: .milliseconds(1)) { () -> String? in
            calls += 1
            return calls == 4 ? "token" : nil
        }
        XCTAssertEqual(found, "token")
        XCTAssertEqual(calls, 4)
    }

    func testGivesUpAfterTheLastAttempt() async {
        var calls = 0
        let found = await Polling.wait(attempts: 3, interval: .milliseconds(1)) { () -> String? in calls += 1; return nil }
        XCTAssertNil(found)
        XCTAssertEqual(calls, 3)
    }

    func testStopsEarlyWhenToldTheWaitIsPointless() async {
        var calls = 0
        let found = await Polling.wait(attempts: 100, interval: .milliseconds(1), giveUp: { true }) { () -> String? in calls += 1; return nil }
        XCTAssertNil(found)
        XCTAssertEqual(calls, 1)
    }

    func testAsksAgainBeforeEachPauseAndNotAfterTheLastLook() async {
        var retries = 0
        let found = await Polling.wait(attempts: 4, interval: .milliseconds(1), retry: { retries += 1 }) { () -> String? in nil }
        XCTAssertNil(found)
        XCTAssertEqual(retries, 3)
    }

    private func request(failing failures: Int, answers: Bool = true, starts: inout Int) async -> String? {
        var started = 0, failed = false, token: String?
        let found = await Polling.request(tries: 3, pause: .milliseconds(1), attempts: 2, interval: .milliseconds(1), start: {
            started += 1
            failed = started <= failures
            if !failed, answers { token = "token" }
        }, failed: { failed }, value: { token })
        starts = started
        return found
    }

    func testARequestThatFailsOnceIsMadeAgain() async {
        var starts = 0
        let found = await request(failing: 1, starts: &starts)
        XCTAssertEqual(found, "token")
        XCTAssertEqual(starts, 2)
    }

    func testARequestThatAlwaysFailsOrIsNeverAnsweredStopsAfterItsTries() async {
        var starts = 0
        let refused = await request(failing: 99, starts: &starts)
        XCTAssertNil(refused)
        XCTAssertEqual(starts, 3)
        let unanswered = await request(failing: 0, answers: false, starts: &starts)
        XCTAssertNil(unanswered)
        XCTAssertEqual(starts, 3)
    }

    func testNothingIsRequestedWhenTheValueIsAlreadyThere() async {
        var starts = 0
        let found = await Polling.request(tries: 3, pause: .zero, attempts: 2, interval: .milliseconds(1), start: { starts += 1 },
                                          failed: { false }, value: { "token" })
        XCTAssertEqual(found, "token")
        XCTAssertEqual(starts, 0)
    }
}
