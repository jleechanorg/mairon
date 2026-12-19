import XCTest
@testable import MaironCore

final class ConversationViewportPolicyTests: XCTestCase {
    func testOnlyInitialRowsMayPlaceViewportAndNewContentWaitsForTap() throws {
        var policy = ConversationViewportPolicy()
        XCTAssertNil(policy.update(visit: "one", tail: nil))
        let ticket = try XCTUnwrap(policy.update(visit: "one", tail: .init(id: "old", time: 1)))
        XCTAssertTrue(policy.permitsInitialPlacement(ticket, visit: "one"))
        XCTAssertTrue(policy.canRealignForKeyboard)
        policy.confirmInitialPlacement(ticket, visit: "one", targetVisible: true)
        XCTAssertNil(policy.update(visit: "one", tail: .init(id: "new", time: 2)))
        XCTAssertTrue(policy.hasNewContent)
        XCTAssertFalse(policy.canRealignForKeyboard)
        XCTAssertTrue(policy.shouldRecordDrag)
        policy.readerDidNavigate()
        XCTAssertFalse(policy.shouldRecordDrag)
        XCTAssertFalse(policy.canRealignForKeyboard)
        XCTAssertFalse(policy.permitsInitialPlacement(ticket, visit: "one"))
        XCTAssertTrue(policy.hasNewContent)
        policy.acknowledgeLatest()
        XCTAssertFalse(policy.hasNewContent)
        XCTAssertTrue(policy.canRealignForKeyboard)
    }

    func testOlderOrRepeatedTailDoesNotAnnounceNewContentAndVisitResets() throws {
        var policy = ConversationViewportPolicy()
        let ticket = try XCTUnwrap(policy.update(visit: "one", tail: .init(id: "last", time: 9)))
        policy.confirmInitialPlacement(ticket, visit: "one", targetVisible: true)
        XCTAssertNil(policy.update(visit: "one", tail: .init(id: "last", time: 9)))
        XCTAssertNil(policy.update(visit: "one", tail: .init(id: "fallback", time: 2)))
        XCTAssertFalse(policy.hasNewContent)
        XCTAssertNil(policy.update(visit: "one", tail: .init(id: "appended", time: 10)))
        XCTAssertTrue(policy.hasNewContent)
        XCTAssertNotNil(policy.update(visit: "two", tail: .init(id: "fresh", time: 1)))
        XCTAssertFalse(policy.hasNewContent)
        XCTAssertFalse(policy.permitsInitialPlacement(ticket, visit: "one"))
    }

    func testColdCacheAlignsDuringHydrationAndRetriesIfInitiallyInactive() throws {
        var policy = ConversationViewportPolicy()
        let cache = ConversationViewportPolicy.Tail(id: "cache", time: 10)
        let live = ConversationViewportPolicy.Tail(id: "live", time: 20)
        XCTAssertNil(policy.update(visit: "one", tail: cache, authoritative: false, active: false))
        let visible = try XCTUnwrap(policy.update(visit: "one", tail: cache, authoritative: false))
        XCTAssertTrue(policy.permitsInitialPlacement(visible, visit: "one"))
        policy.confirmInitialPlacement(visible, visit: "one", targetVisible: true)
        XCTAssertNil(policy.update(visit: "one", tail: live, authoritative: false))
        XCTAssertFalse(policy.hasNewContent, "incomplete catch-up is still initial hydration")
        let settled = try XCTUnwrap(policy.update(visit: "one", tail: live, authoritative: true))
        XCTAssertTrue(policy.permitsInitialPlacement(settled, visit: "one"))
        XCTAssertFalse(policy.permitsInitialPlacement(visible, visit: "one"))
        policy.confirmInitialPlacement(settled, visit: "one", targetVisible: true)
        XCTAssertNil(policy.update(visit: "one", tail: .init(id: "new", time: 21)))
        XCTAssertTrue(policy.hasNewContent, "a later passive arrival must not reposition")
    }

    func testReaderMovementCancelsColdCatchUpEvenBeforeAuthoritativeRows() throws {
        var policy = ConversationViewportPolicy()
        let cache = ConversationViewportPolicy.Tail(id: "cache", time: 10)
        let scheduled = try XCTUnwrap(policy.update(visit: "one", tail: cache, authoritative: false))
        policy.readerDidNavigate()
        let live = ConversationViewportPolicy.Tail(id: "live", time: 20)
        XCTAssertNil(policy.update(visit: "one", tail: live))
        XCTAssertFalse(policy.permitsInitialPlacement(scheduled, visit: "one"))
        XCTAssertFalse(policy.needsPlacementGeometry(visit: "one"))
        XCTAssertTrue(policy.needsPlacementGeometry(visit: "another"))
        XCTAssertFalse(policy.canRealignForKeyboard)
        XCTAssertTrue(policy.hasNewContent)
    }

    func testInitialPlacementWaitsForLayoutAndRetriesSameTailUntilVisible() throws {
        var policy = ConversationViewportPolicy()
        let tail = ConversationViewportPolicy.Tail(id: "same", time: 10)
        XCTAssertNil(policy.update(visit: "one", tail: tail, layoutReady: false))
        let attempt = try XCTUnwrap(policy.update(visit: "one", tail: tail))
        policy.confirmInitialPlacement(attempt, visit: "one", targetVisible: false)
        let retry = try XCTUnwrap(policy.update(visit: "one", tail: tail))
        XCTAssertFalse(policy.permitsInitialPlacement(attempt, visit: "one"))
        policy.confirmInitialPlacement(retry, visit: "one", targetVisible: true)
        XCTAssertNil(policy.update(visit: "one", tail: tail))
    }

    func testPassiveArrivalCancelsDeferredCatchUpBeforeFocusReturns() throws {
        var policy = ConversationViewportPolicy()
        let cache = ConversationViewportPolicy.Tail(id: "cache", time: 10)
        let catchUp = ConversationViewportPolicy.Tail(id: "catch-up", time: 20)
        let passive = ConversationViewportPolicy.Tail(id: "passive", time: 30)
        let ticket = try XCTUnwrap(policy.update(visit: "one", tail: cache, authoritative: false))
        policy.confirmInitialPlacement(ticket, visit: "one", targetVisible: true)
        XCTAssertNil(policy.update(visit: "one", tail: catchUp, active: false))
        XCTAssertNil(policy.update(visit: "one", tail: passive, active: false))
        XCTAssertTrue(policy.hasNewContent)
        XCTAssertNil(policy.update(visit: "one", tail: passive))
        XCTAssertTrue(policy.hasNewContent)
    }

}
