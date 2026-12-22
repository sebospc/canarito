import XCTest
@testable import CanaritoCore

final class ProblemNoticeTests: XCTestCase {
    private let start = Date(timeIntervalSince1970: 1_797_000_000)
    private let hour: TimeInterval = 3600

    /// Each state with the hour it is read, and whether it must send a notification.
    private func check(_ reads: [(Double, HomeState, Bool)], file: StaticString = #filePath, line: UInt = #line) {
        var notice = ProblemNotice(told: nil, placeToldAt: nil)
        for (hours, state, isTold) in reads {
            XCTAssertEqual(notice.shouldTell(state, at: start + hours * hour), isTold, "\(state) at hour \(hours)", file: file, line: line)
        }
    }

    func testAFailureIsToldOnceAndAgainEachTimeItStarts() {
        check([(0, .notCovered, true), (1, .notCovered, false), (30, .notCovered, false), (31, .covered, false), (31.5, .notCovered, true),
               (32, .error(.relayDown), true), (33, .error(.serverUnreachable), true), (34, .covered, false), (34.5, .error(.relayDown), true)])
    }

    func testCrossingABorderEveryDayIsToldAtMostOnceADay() {
        check([(0, .noAlertsInCountry, true), (8, .covered, false), (9, .noAlertsInCountry, false), (10, .covered, false),
               (11, .alertsHereUnknown, false), (12, .noAlertsInCountry, false), (20, .covered, false), (24, .noAlertsInCountry, true)])
    }

    func testStayingInACountryWithoutAlertsIsToldOnceNotDaily() {
        check([(0, .noAlertsInCountry, true), (24, .noAlertsInCountry, false), (48, .noAlertsInCountry, false), (200, .noAlertsInCountry, false)])
    }

    func testACrossingNotToldIsToldWhenTheDayIsOverIfThePersonIsStillThere() {
        check([(0, .alertsHereUnknown, true), (1, .covered, false), (2, .noAlertsInCountry, false), (23, .noAlertsInCountry, false),
               (24, .noAlertsInCountry, true), (25, .noAlertsInCountry, false)])
    }

    func testAPlaceNeverHoldsBackAFailure() {
        check([(0, .noAlertsInCountry, true), (1, .error(.relayDown), true), (2, .noAlertsInCountry, false), (3, .error(.relayDown), true),
               (4, .notCovered, true), (5, .alertsHereUnknown, false), (6, .notCovered, true)])
    }

    func testAClockThatWentBackDoesNotSilenceThePlace() {
        check([(100, .noAlertsInCountry, true), (101, .covered, false), (0, .noAlertsInCountry, true)])
    }

    func testAProblemOfThePhoneAloneSendsNothing() {
        check([(0, .error(.notificationsOff), false), (1, .error(.timeSensitiveOff), false), (2, .error(.notRegistered), true),
               (3, .error(.removedByServer), true), (4, .starting, false)])
    }
}
