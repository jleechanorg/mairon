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

    func testSendRefusalDoesNotMakeAnUnverifiedLaneLookServerOffline() {
        let refused = LaneDiscoveryResult.verified.forLane(refusedSend: true)
        XCTAssertEqual(LaneDiscoveryPresentation.resolve(result: refused, refreshing: false, selectedOnline: false), .stale)
        XCTAssertEqual(LaneDiscoveryResult.verified.forLane(refusedSend: false), .verified)
        XCTAssertEqual(LaneQueueCopy.renderedNote("Queued · Instinct is offline", recipient: "Instinct"), LaneQueueCopy.waiting)
        XCTAssertEqual(LaneQueueCopy.renderedNote("Check destination", recipient: "Instinct"), "Check destination")
        XCTAssertEqual(LaneQueueCopy.renderedNote(nil, recipient: "Instinct"), "Queued for Instinct")
        XCTAssertFalse(LaneQueueCopy.notSent.contains("offline"))
    }

    func testOlderInFlightDiscoveryCannotClearNewRefusal() {
        var fence = LaneSendRefusalFence()
        let earlier = fence.stamp
        fence.refuse("instinct")
        fence.acceptDiscovery(startedAt: earlier)
        XCTAssertTrue(fence.contains("instinct"))
        XCTAssertFalse(fence.contains("dot"))
        fence.acceptDiscovery(startedAt: fence.stamp)
        XCTAssertFalse(fence.contains("instinct"))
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
