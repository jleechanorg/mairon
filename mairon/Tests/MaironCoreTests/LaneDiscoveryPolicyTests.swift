import XCTest
@testable import MaironCore

final class LaneDiscoveryPolicyTests: XCTestCase {
    func testColdCachedLaneAndRequestErrorAreNotServerOffline() {
        XCTAssertEqual(LaneDiscoveryPresentation.resolve(result: .notChecked, refreshing: true, selectedOnline: false), .checking)
        XCTAssertEqual(LaneDiscoveryPresentation.resolve(result: .failed, refreshing: false, selectedOnline: false), .stale)
        XCTAssertEqual(LaneDiscoveryPresentation.resolve(result: .verified, refreshing: false, selectedOnline: false), .offline)
        XCTAssertEqual(LaneDiscoveryPresentation.resolve(result: .verified, refreshing: false, selectedOnline: true), .available)
        XCTAssertEqual(LaneDiscoveryPresentation.resolve(result: .unpaired, refreshing: true, selectedOnline: nil), .noSelection)
    }

    func testForegroundRecoversWithoutAnyQueuedMessages() {
        for result in [LaneDiscoveryResult.failed, .verified] {
            XCTAssertTrue(LaneDiscoveryPresentation.shouldRetry(result: result, refreshing: false,
                foreground: true, selectedOnline: false, hasQueuedMessage: false))
            XCTAssertFalse(LaneDiscoveryPresentation.shouldRetry(result: result, refreshing: false,
                foreground: false, selectedOnline: false, hasQueuedMessage: false))
            XCTAssertFalse(LaneDiscoveryPresentation.shouldRetry(result: result, refreshing: true,
                foreground: true, selectedOnline: false, hasQueuedMessage: false))
        }
        XCTAssertFalse(LaneDiscoveryPresentation.shouldRetry(result: .verified, refreshing: false,
            foreground: true, selectedOnline: true, hasQueuedMessage: false))
        XCTAssertTrue(LaneDiscoveryPresentation.shouldRetry(result: .failed, refreshing: false,
            foreground: false, selectedOnline: false, hasQueuedMessage: true))
        XCTAssertFalse(LaneDiscoveryPresentation.shouldRetry(result: .unpaired, refreshing: false,
            foreground: true, selectedOnline: nil, hasQueuedMessage: true))
    }
}
