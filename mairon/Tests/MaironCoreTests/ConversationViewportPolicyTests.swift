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
        XCTAssertNil(policy.update(visit: "one", tail: .init(id: "new", time: 2),
                                   incoming: .init(id: "new", time: 2), bottomVisible: false))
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
        XCTAssertNil(policy.update(visit: "one", tail: .init(id: "appended", time: 10),
                                   incoming: .init(id: "appended", time: 10), bottomVisible: false))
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
        XCTAssertNil(policy.update(visit: "one", tail: .init(id: "new", time: 21),
                                   incoming: .init(id: "new", time: 21), bottomVisible: false))
        XCTAssertTrue(policy.hasNewContent, "a later passive arrival must not reposition")
    }

    func testReaderMovementCancelsColdCatchUpEvenBeforeAuthoritativeRows() throws {
        var policy = ConversationViewportPolicy()
        let cache = ConversationViewportPolicy.Tail(id: "cache", time: 10)
        let scheduled = try XCTUnwrap(policy.update(visit: "one", tail: cache, authoritative: false))
        policy.readerDidNavigate()
        let live = ConversationViewportPolicy.Tail(id: "live", time: 20)
        XCTAssertNil(policy.update(visit: "one", tail: live, incoming: live, bottomVisible: false))
        XCTAssertFalse(policy.permitsInitialPlacement(scheduled, visit: "one"))
        XCTAssertFalse(policy.needsPlacementGeometry(visit: "one"))
        XCTAssertTrue(policy.needsPlacementGeometry(visit: "another"))
        XCTAssertFalse(policy.canRealignForKeyboard)
        XCTAssertTrue(policy.hasNewContent)
    }

    func testOnlyNewIncomingRowsAnnounceEvenBehindAnOutgoingTail() throws {
        var policy = ConversationViewportPolicy()
        let first = ConversationViewportPolicy.Tail(id: "first-incoming", time: 1)
        let sent = ConversationViewportPolicy.Tail(id: "sent", time: 3)
        let echo = ConversationViewportPolicy.Tail(id: "sent-relay-echo", time: 3)
        let received = ConversationViewportPolicy.Tail(id: "next-incoming", time: 2)
        let ticket = try XCTUnwrap(policy.update(visit: "one", tail: first, incoming: first, bottomVisible: true))
        policy.confirmInitialPlacement(ticket, visit: "one", targetVisible: true)
        policy.readerDidNavigate()
        XCTAssertNil(policy.update(visit: "one", tail: sent, incoming: first, bottomVisible: false))
        XCTAssertNil(policy.update(visit: "one", tail: echo, incoming: first, bottomVisible: false))
        XCTAssertFalse(policy.hasNewContent, "an outgoing send and relay echo are not new content notices")
        XCTAssertNil(policy.update(visit: "one", tail: echo, incoming: received, bottomVisible: false))
        XCTAssertTrue(policy.hasNewContent, "the new incoming row still counts when the visible tail is outgoing")
        XCTAssertNil(policy.update(visit: "one", tail: echo, incoming: received, bottomVisible: true))
        XCTAssertFalse(policy.hasNewContent)
        XCTAssertNil(policy.update(visit: "one", tail: echo, incoming: first, bottomVisible: false))
        XCTAssertNil(policy.update(visit: "one", tail: echo, incoming: received, bottomVisible: false))
        XCTAssertFalse(policy.hasNewContent, "falling back to an older row cannot renew the already seen notice")
    }

    func testBottomVisibilityAcknowledgesAndDoesNotRenewAnExistingNotice() throws {
        var policy = ConversationViewportPolicy()
        let first = ConversationViewportPolicy.Tail(id: "first", time: 1)
        let second = ConversationViewportPolicy.Tail(id: "second", time: 2)
        let third = ConversationViewportPolicy.Tail(id: "third", time: 3)
        let ticket = try XCTUnwrap(policy.update(visit: "one", tail: first, incoming: first, bottomVisible: true))
        policy.confirmInitialPlacement(ticket, visit: "one", targetVisible: true)
        XCTAssertNil(policy.update(visit: "one", tail: second, incoming: second))
        XCTAssertFalse(policy.hasNewContent, "wait for current-tail geometry before rendering the pill")
        XCTAssertNil(policy.update(visit: "one", tail: second, incoming: second, bottomVisible: false))
        XCTAssertTrue(policy.hasNewContent)
        XCTAssertNil(policy.update(visit: "one", tail: second, incoming: second, bottomVisible: true))
        XCTAssertFalse(policy.hasNewContent, "manually reaching the bottom clears the pill")
        XCTAssertNil(policy.update(visit: "one", tail: third, incoming: third, bottomVisible: true))
        XCTAssertFalse(policy.hasNewContent, "a new row that is already visible needs no pill")
        XCTAssertNil(policy.update(visit: "one", tail: third, incoming: third, bottomVisible: false))
        XCTAssertFalse(policy.hasNewContent, "scrolling away again does not resurrect a seen notice")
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
        XCTAssertNil(policy.update(visit: "one", tail: passive, incoming: passive, bottomVisible: false, active: false))
        XCTAssertTrue(policy.hasNewContent)
        XCTAssertNil(policy.update(visit: "one", tail: passive))
        XCTAssertTrue(policy.hasNewContent)
    }

}
