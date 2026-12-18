import XCTest
@testable import MaironCore

final class ConversationViewportPolicyTests: XCTestCase {
    func testOnlyInitialRowsMayPlaceViewportAndNewContentWaitsForTap() throws {
        var policy = ConversationViewportPolicy()
        XCTAssertNil(policy.update(visit: "one", tail: nil))
        let ticket = try XCTUnwrap(policy.update(visit: "one", tail: .init(id: "old", time: 1)))
        XCTAssertTrue(policy.permitsInitialPlacement(ticket, visit: "one"))
        XCTAssertTrue(policy.canRealignForKeyboard)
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
        XCTAssertNil(policy.update(visit: "one", tail: .init(id: "last", time: 9)))
        XCTAssertNil(policy.update(visit: "one", tail: .init(id: "fallback", time: 2)))
        XCTAssertFalse(policy.hasNewContent)
        XCTAssertNil(policy.update(visit: "one", tail: .init(id: "appended", time: 10)))
        XCTAssertTrue(policy.hasNewContent)
        XCTAssertNotNil(policy.update(visit: "two", tail: .init(id: "fresh", time: 1)))
        XCTAssertFalse(policy.hasNewContent)
        XCTAssertFalse(policy.permitsInitialPlacement(ticket, visit: "one"))
    }
}
