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
                                   incomingSequence: 1, incomingVisit: "one", bottom: .init(incomingSequence: 1, visible: false)))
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
                                   incomingSequence: 1, incomingVisit: "one", bottom: .init(incomingSequence: 1, visible: false)))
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
                                   incomingSequence: 1, incomingVisit: "one", bottom: .init(incomingSequence: 1, visible: false)))
        XCTAssertTrue(policy.hasNewContent, "a later passive arrival must not reposition")
    }

    func testReaderMovementCancelsColdCatchUpEvenBeforeAuthoritativeRows() throws {
        var policy = ConversationViewportPolicy()
        let cache = ConversationViewportPolicy.Tail(id: "cache", time: 10)
        let scheduled = try XCTUnwrap(policy.update(visit: "one", tail: cache, authoritative: false))
        policy.readerDidNavigate()
        let live = ConversationViewportPolicy.Tail(id: "live", time: 20)
        XCTAssertNil(policy.update(visit: "one", tail: live, incomingSequence: 1, incomingVisit: "one", bottom: .init(incomingSequence: 1, visible: false)))
        XCTAssertFalse(policy.permitsInitialPlacement(scheduled, visit: "one"))
        XCTAssertFalse(policy.needsPlacementGeometry(visit: "one"))
        XCTAssertTrue(policy.needsPlacementGeometry(visit: "another"))
        XCTAssertFalse(policy.canRealignForKeyboard)
        XCTAssertTrue(policy.hasNewContent)
    }

    func testOnlyNewIncomingEventsAnnounceEvenBehindAnOutgoingTail() throws {
        var policy = ConversationViewportPolicy()
        let first = ConversationViewportPolicy.Tail(id: "initial", time: 1)
        let sent = ConversationViewportPolicy.Tail(id: "sent", time: 3)
        let echo = ConversationViewportPolicy.Tail(id: "sent-relay-echo", time: 3)
        let oldBottom = ConversationViewportPolicy.BottomSample(incomingSequence: 0, visible: true)
        let ticket = try XCTUnwrap(policy.update(visit: "one", tail: first, bottom: oldBottom))
        policy.confirmInitialPlacement(ticket, visit: "one", targetVisible: true)
        policy.readerDidNavigate()
        XCTAssertNil(policy.update(visit: "one", tail: sent, bottom: .init(incomingSequence: 0, visible: false)))
        XCTAssertNil(policy.update(visit: "one", tail: echo, bottom: .init(incomingSequence: 0, visible: false)))
        XCTAssertFalse(policy.hasNewContent, "an outgoing send and relay echo are not new content notices")
        XCTAssertNil(policy.update(visit: "one", tail: echo, incomingSequence: 1, incomingVisit: "one", bottom: oldBottom))
        XCTAssertFalse(policy.hasNewContent, "the old visible sample cannot decide the new event")
        XCTAssertNil(policy.update(visit: "one", tail: echo, incomingSequence: 1, incomingVisit: "one",
                                   bottom: .init(incomingSequence: 1, visible: false)))
        XCTAssertTrue(policy.hasNewContent, "fresh geometry announces the incoming event even with the same outgoing tail")
        XCTAssertNil(policy.update(visit: "one", tail: echo, incomingSequence: 2, incomingVisit: "one", bottom: oldBottom))
        XCTAssertTrue(policy.hasNewContent, "a delayed bottom sample cannot clear an existing notice")
        XCTAssertNil(policy.update(visit: "one", tail: echo, incomingSequence: 2, incomingVisit: "one",
                                   bottom: .init(incomingSequence: 2, visible: true)))
        XCTAssertFalse(policy.hasNewContent)
    }

    func testBottomVisibilityAcknowledgesAndDoesNotRenewAnExistingNotice() throws {
        var policy = ConversationViewportPolicy()
        let first = ConversationViewportPolicy.Tail(id: "first", time: 1)
        let second = ConversationViewportPolicy.Tail(id: "second", time: 2)
        let third = ConversationViewportPolicy.Tail(id: "third", time: 3)
        let ticket = try XCTUnwrap(policy.update(visit: "one", tail: first,
                                                bottom: .init(incomingSequence: 0, visible: true)))
        policy.confirmInitialPlacement(ticket, visit: "one", targetVisible: true)
        XCTAssertNil(policy.update(visit: "one", tail: second, incomingSequence: 1, incomingVisit: "one"))
        XCTAssertFalse(policy.hasNewContent, "wait for current-tail geometry before rendering the pill")
        XCTAssertNil(policy.update(visit: "one", tail: second, incomingSequence: 1, incomingVisit: "one",
                                   bottom: .init(incomingSequence: 1, visible: false)))
        XCTAssertTrue(policy.hasNewContent)
        XCTAssertNil(policy.update(visit: "one", tail: second, incomingSequence: 1, incomingVisit: "one",
                                   bottom: .init(incomingSequence: 1, visible: true)))
        XCTAssertFalse(policy.hasNewContent, "manually reaching the bottom clears the pill")
        XCTAssertNil(policy.update(visit: "one", tail: third, incomingSequence: 2, incomingVisit: "one",
                                   bottom: .init(incomingSequence: 2, visible: true)))
        XCTAssertFalse(policy.hasNewContent, "a new row that is already visible needs no pill")
        XCTAssertNil(policy.update(visit: "one", tail: third, incomingSequence: 2, incomingVisit: "one",
                                   bottom: .init(incomingSequence: 2, visible: false)))
        XCTAssertFalse(policy.hasNewContent, "scrolling away again does not resurrect a seen notice")
    }

    func testTransientVisibleBottomCannotConsumeAnIncomingEvent() throws {
        var policy = ConversationViewportPolicy()
        let outgoing = ConversationViewportPolicy.Tail(id: "outgoing-tail", time: 12)
        let ticket = try XCTUnwrap(policy.update(visit: "one", tail: outgoing))
        policy.confirmInitialPlacement(ticket, visit: "one", targetVisible: true)
        let visible = ConversationViewportPolicy.BottomSample(incomingSequence: 1, visible: true)
        let offscreen = ConversationViewportPolicy.BottomSample(incomingSequence: 1, visible: false)
        XCTAssertNil(policy.update(visit: "one", tail: outgoing, incomingSequence: 1, incomingVisit: "one",
                                   bottom: visible, motion: .inFlight))
        XCTAssertFalse(policy.hasNewContent, "the preliminary visible frame hides without consuming")
        XCTAssertNil(policy.update(visit: "one", tail: outgoing, incomingSequence: 1, incomingVisit: "one",
                                   bottom: visible, foreground: false))
        XCTAssertNil(policy.update(visit: "one", tail: outgoing, incomingSequence: 1, incomingVisit: "one", bottom: offscreen))
        XCTAssertTrue(policy.hasNewContent, "in-flight and inactive frames cannot consume the event")
        XCTAssertNil(policy.update(visit: "one", tail: outgoing, incomingSequence: 1, incomingVisit: "one",
                                   bottom: visible, motion: .reading))
        XCTAssertFalse(policy.hasNewContent, "manual arrival at the proven bottom consumes an already pending notice")
        XCTAssertNil(policy.update(visit: "one", tail: outgoing, incomingSequence: 1, incomingVisit: "one",
                                   bottom: offscreen, motion: .reading))
        XCTAssertFalse(policy.hasNewContent, "leaving immediately cannot resurrect that notice")
    }

    func testCoalescedLegacyCrossingSurvivesReversalBeforePublication() throws {
        var witness = ConversationViewportPolicy.ManualBottomWitness()
        witness.observe(motion: .programmatic, visible: true)
        XCTAssertFalse(witness.drain())
        witness.observe(motion: .reading, visible: false)
        witness.observe(motion: .reading, visible: true)
        witness.observe(motion: .reading, visible: false)
        XCTAssertTrue(witness.pending)

        var policy = ConversationViewportPolicy()
        let tail = ConversationViewportPolicy.Tail(id: "tail", time: 2)
        let first = try XCTUnwrap(policy.update(visit: "one", tail: tail))
        policy.confirmInitialPlacement(first, visit: "one", targetVisible: true)
        XCTAssertNil(policy.update(visit: "one", tail: tail, incomingSequence: 1, incomingVisit: "one",
                                   bottom: .init(incomingSequence: 1, visible: false)))
        XCTAssertTrue(policy.hasNewContent)
        XCTAssertNil(policy.update(visit: "one", tail: tail, incomingSequence: 1, incomingVisit: "one",
                                   bottom: .init(incomingSequence: 1, visible: false,
                                                 manualCrossingID: witness.drain() ? 1 : nil), motion: .reading))
        XCTAssertFalse(policy.hasNewContent, "the already-observed visit survives a reverse before UI publication")
        XCTAssertFalse(witness.drain(), "the observation can only be delivered once")
    }

    func testForegroundReplacementCannotReuseOldAwayConfirmation() throws {
        var policy = ConversationViewportPolicy()
        let tail = ConversationViewportPolicy.Tail(id: "tail", time: 2)
        let first = try XCTUnwrap(policy.update(visit: "one", tail: tail, foregroundGeneration: 1))
        policy.confirmInitialPlacement(first, visit: "one", targetVisible: true)
        let away = ConversationViewportPolicy.BottomSample(incomingSequence: 1, visible: false)
        XCTAssertNil(policy.update(visit: "one", tail: tail, incomingSequence: 1, incomingVisit: "one",
                                   bottom: away, foregroundGeneration: 1))
        XCTAssertTrue(policy.hasNewContent)
        XCTAssertNil(policy.update(visit: "one", tail: tail, incomingSequence: 1, incomingVisit: "one",
                                   foreground: false, foregroundGeneration: 2))
        let crossing = ConversationViewportPolicy.BottomSample(incomingSequence: 1, visible: false, manualCrossingID: 1)
        XCTAssertNil(policy.update(visit: "one", tail: tail, incomingSequence: 1, incomingVisit: "one",
                                   bottom: crossing, foregroundGeneration: 3, motion: .reading))
        XCTAssertTrue(policy.hasNewContent, "the replacement observer must establish away before it can acknowledge")
        let newCrossing = ConversationViewportPolicy.BottomSample(incomingSequence: 1, visible: false, manualCrossingID: 2)
        XCTAssertNil(policy.update(visit: "one", tail: tail, incomingSequence: 1, incomingVisit: "one",
                                   bottom: newCrossing, foregroundGeneration: 3, motion: .reading))
        XCTAssertFalse(policy.hasNewContent)
    }

    func testSecondArrivalDuringManualScrollKeepsAQuickBottomVisitAuthoritative() throws {
        var policy = ConversationViewportPolicy()
        let tail = ConversationViewportPolicy.Tail(id: "first-tail", time: 2)
        let next = ConversationViewportPolicy.Tail(id: "second-tail", time: 3)
        let first = try XCTUnwrap(policy.update(visit: "one", tail: tail, foregroundGeneration: 1))
        policy.confirmInitialPlacement(first, visit: "one", targetVisible: true)
        let initialAway = ConversationViewportPolicy.BottomSample(incomingSequence: 1, visible: false)
        XCTAssertNil(policy.update(visit: "one", tail: tail, incomingSequence: 1, incomingVisit: "one",
                                   bottom: initialAway, foregroundGeneration: 1))
        XCTAssertTrue(policy.hasNewContent)
        XCTAssertNil(policy.update(visit: "one", tail: next, incomingSequence: 2, incomingVisit: "one",
                                   bottom: initialAway, foregroundGeneration: 1, motion: .reading, layoutReady: false))
        XCTAssertTrue(policy.hasNewContent, "the second receive does not move the reader or use old geometry")
        XCTAssertNil(policy.update(visit: "one", tail: next, incomingSequence: 2, incomingVisit: "one",
                                   bottom: .init(incomingSequence: 2, visible: true),
                                   foregroundGeneration: 1, motion: .reading))
        XCTAssertFalse(policy.hasNewContent)
        XCTAssertNil(policy.update(visit: "one", tail: next, incomingSequence: 2, incomingVisit: "one",
                                   bottom: .init(incomingSequence: 2, visible: false),
                                   foregroundGeneration: 1, motion: .reading))
        XCTAssertFalse(policy.hasNewContent, "a quick reversal before idle must not undo the bottom visit")
    }

    func testOutgoingEchoDoesNotStrandConfirmedIncomingNotice() throws {
        var policy = ConversationViewportPolicy()
        let tail = ConversationViewportPolicy.Tail(id: "incoming-tail", time: 2)
        let echo = ConversationViewportPolicy.Tail(id: "outgoing-echo", time: 3)
        let first = try XCTUnwrap(policy.update(visit: "one", tail: tail, foregroundGeneration: 1))
        policy.confirmInitialPlacement(first, visit: "one", targetVisible: true)
        let away = ConversationViewportPolicy.BottomSample(incomingSequence: 1, visible: false)
        XCTAssertNil(policy.update(visit: "one", tail: tail, incomingSequence: 1, incomingVisit: "one",
                                   bottom: away, foregroundGeneration: 1))
        XCTAssertTrue(policy.hasNewContent)
        // No current-tail geometry yet: the old observer is no longer eligible.
        XCTAssertNil(policy.update(visit: "one", tail: echo, incomingSequence: 1, incomingVisit: "one",
                                   foregroundGeneration: 1, motion: .reading, layoutReady: false))
        XCTAssertTrue(policy.hasNewContent, "an outgoing echo cannot discard the unread notice")
        XCTAssertNil(policy.update(visit: "one", tail: echo, incomingSequence: 1, incomingVisit: "one",
                                   bottom: .init(incomingSequence: 1, visible: true),
                                   foregroundGeneration: 1, motion: .reading))
        XCTAssertFalse(policy.hasNewContent)
        XCTAssertNil(policy.update(visit: "one", tail: echo, incomingSequence: 1, incomingVisit: "one",
                                   bottom: away, foregroundGeneration: 1, motion: .reading))
        XCTAssertFalse(policy.hasNewContent, "immediate reversal after the measured manual visit must not resurrect it")
    }

    func testUnknownLayoutWithCrossingCannotEstablishAway() throws {
        var policy = ConversationViewportPolicy()
        let tail = ConversationViewportPolicy.Tail(id: "tail", time: 2)
        let first = try XCTUnwrap(policy.update(visit: "one", tail: tail))
        policy.confirmInitialPlacement(first, visit: "one", targetVisible: true)
        let unknown = ConversationViewportPolicy.BottomSample(incomingSequence: 1, visible: nil, manualCrossingID: 1)
        XCTAssertNil(policy.update(visit: "one", tail: tail, incomingSequence: 1, incomingVisit: "one",
                                   bottom: unknown, motion: .reading, layoutReady: false))
        XCTAssertFalse(policy.hasNewContent, "an unknown geometry sample does not show a badge or confirm away")
        let away = ConversationViewportPolicy.BottomSample(incomingSequence: 1, visible: false, manualCrossingID: 2)
        XCTAssertNil(policy.update(visit: "one", tail: tail, incomingSequence: 1, incomingVisit: "one",
                                   bottom: away, motion: .reading))
        XCTAssertTrue(policy.hasNewContent, "the first measured away event must not be pre-acknowledged")
        let actualCrossing = ConversationViewportPolicy.BottomSample(incomingSequence: 1, visible: nil, manualCrossingID: 3)
        XCTAssertNil(policy.update(visit: "one", tail: tail, incomingSequence: 1, incomingVisit: "one",
                                   bottom: actualCrossing, motion: .reading, layoutReady: false))
        XCTAssertFalse(policy.hasNewContent, "a distinct real crossing still clears an already confirmed-away notice")
    }

    func testStickyCrossingCannotBeReplayedAfterAwayBecomesConfirmed() throws {
        var policy = ConversationViewportPolicy()
        let tail = ConversationViewportPolicy.Tail(id: "tail", time: 2)
        let first = try XCTUnwrap(policy.update(visit: "one", tail: tail))
        policy.confirmInitialPlacement(first, visit: "one", targetVisible: true)
        let sticky = ConversationViewportPolicy.BottomSample(incomingSequence: 1, visible: false, manualCrossingID: 1)
        XCTAssertNil(policy.update(visit: "one", tail: tail, incomingSequence: 1, incomingVisit: "one",
                                   bottom: sticky, motion: .reading))
        XCTAssertTrue(policy.hasNewContent, "first sample can establish away, not acknowledge retroactively")
        XCTAssertNil(policy.update(visit: "one", tail: tail, incomingSequence: 1, incomingVisit: "one",
                                   bottom: sticky, motion: .reading))
        XCTAssertTrue(policy.hasNewContent, "reconciling a retained sample must not replay a one-shot crossing")
        let next = ConversationViewportPolicy.BottomSample(incomingSequence: 1, visible: false, manualCrossingID: 2)
        XCTAssertNil(policy.update(visit: "one", tail: tail, incomingSequence: 1, incomingVisit: "one",
                                   bottom: next, motion: .reading))
        XCTAssertFalse(policy.hasNewContent)
    }

    func testProgrammaticVisibilityDoesNotDismissConfirmedNotice() throws {
        var policy = ConversationViewportPolicy()
        let tail = ConversationViewportPolicy.Tail(id: "tail", time: 2)
        let first = try XCTUnwrap(policy.update(visit: "one", tail: tail))
        policy.confirmInitialPlacement(first, visit: "one", targetVisible: true)
        let away = ConversationViewportPolicy.BottomSample(incomingSequence: 1, visible: false)
        let bottom = ConversationViewportPolicy.BottomSample(incomingSequence: 1, visible: true)
        XCTAssertNil(policy.update(visit: "one", tail: tail, incomingSequence: 1, incomingVisit: "one", bottom: away))
        XCTAssertTrue(policy.hasNewContent)
        XCTAssertNil(policy.update(visit: "one", tail: tail, incomingSequence: 1, incomingVisit: "one",
                                   bottom: bottom, motion: .programmatic))
        XCTAssertTrue(policy.hasNewContent, "a programmatic pass over bottom must not hide or consume the notice")
        XCTAssertNil(policy.update(visit: "one", tail: tail, incomingSequence: 1, incomingVisit: "one",
                                   bottom: away, motion: .programmatic))
        XCTAssertTrue(policy.hasNewContent)
        XCTAssertNil(policy.update(visit: "one", tail: tail, incomingSequence: 1, incomingVisit: "one",
                                   bottom: bottom, motion: .reading))
        XCTAssertFalse(policy.hasNewContent)
        XCTAssertNil(policy.update(visit: "one", tail: tail, incomingSequence: 1, incomingVisit: "one",
                                   bottom: away, motion: .reading))
        XCTAssertFalse(policy.hasNewContent, "a real bottom visit consumes the notice even without an idle phase")
    }

    func testDragPhaseWithNoOffsetChangeCannotAcknowledgeProgrammaticallyVisibleBottom() throws {
        var evidence = ConversationViewportPolicy.ManualScrollMotionEvidence()
        var policy = ConversationViewportPolicy()
        let tail = ConversationViewportPolicy.Tail(id: "tail", time: 2)
        let first = try XCTUnwrap(policy.update(visit: "one", tail: tail))
        policy.confirmInitialPlacement(first, visit: "one", targetVisible: true)
        let away = ConversationViewportPolicy.BottomSample(incomingSequence: 1, visible: false)
        let bottom = ConversationViewportPolicy.BottomSample(incomingSequence: 1, visible: true)
        XCTAssertNil(policy.update(visit: "one", tail: tail, incomingSequence: 1, incomingVisit: "one", bottom: away))
        XCTAssertTrue(policy.hasNewContent)
        _ = evidence.sample(offset: 200, phase: .programmatic)
        _ = evidence.sample(offset: 200, phase: .inFlight)
        let dragWithoutMotion = evidence.sample(offset: 200, phase: .reading)
        XCTAssertEqual(dragWithoutMotion, .inFlight)
        XCTAssertNil(policy.update(visit: "one", tail: tail, incomingSequence: 1, incomingVisit: "one",
                                   bottom: bottom, motion: dragWithoutMotion))
        XCTAssertTrue(policy.hasNewContent, "a gesture reported at a stationary bottom is not a manual visit")
        let realDrag = evidence.sample(offset: 197, phase: .reading)
        XCTAssertEqual(realDrag, .reading)
        XCTAssertNil(policy.update(visit: "one", tail: tail, incomingSequence: 1, incomingVisit: "one",
                                   bottom: bottom, motion: realDrag))
        XCTAssertFalse(policy.hasNewContent)
    }

    func testFirstProvedLegacyCrossingAcknowledgesEvenAfterCoalescedReversal() throws {
        var evidence = ConversationViewportPolicy.ManualScrollMotionEvidence()
        var witness = ConversationViewportPolicy.ManualBottomWitness()
        _ = evidence.sample(offset: 180, phase: .inFlight)
        witness.observe(motion: evidence.sample(offset: 180, phase: .reading), visible: true)
        XCTAssertFalse(witness.pending, "stationary interaction cannot witness a bottom visit")
        witness.observe(motion: evidence.sample(offset: 200, phase: .reading), visible: true)
        witness.observe(motion: evidence.sample(offset: 185, phase: .reading), visible: false)
        XCTAssertTrue(witness.drain())
        var policy = ConversationViewportPolicy()
        let tail = ConversationViewportPolicy.Tail(id: "tail", time: 2)
        let first = try XCTUnwrap(policy.update(visit: "one", tail: tail))
        policy.confirmInitialPlacement(first, visit: "one", targetVisible: true)
        let reversed = ConversationViewportPolicy.BottomSample(incomingSequence: 1, visible: false,
                                                               manualCrossingID: 1, crossingProvedMovement: true)
        XCTAssertNil(policy.update(visit: "one", tail: tail, incomingSequence: 1, incomingVisit: "one",
                                   bottom: reversed, motion: .reading))
        XCTAssertFalse(policy.hasNewContent, "the measured crossing should survive coalescing without prior away")
    }

    func testTrackingAloneCannotConfirmAwayOrConsumeButMeasuredManualBottomDoes() throws {
        var policy = ConversationViewportPolicy()
        let tail = ConversationViewportPolicy.Tail(id: "tail", time: 2)
        let initial = try XCTUnwrap(policy.update(visit: "one", tail: tail))
        policy.confirmInitialPlacement(initial, visit: "one", targetVisible: true)
        let away = ConversationViewportPolicy.BottomSample(incomingSequence: 1, visible: false)
        let bottom = ConversationViewportPolicy.BottomSample(incomingSequence: 1, visible: true)
        XCTAssertNil(policy.update(visit: "one", tail: tail, incomingSequence: 1, incomingVisit: "one",
                                   bottom: away, motion: .inFlight))
        XCTAssertFalse(policy.hasNewContent)
        XCTAssertNil(policy.update(visit: "one", tail: tail, incomingSequence: 1, incomingVisit: "one",
                                   bottom: bottom, motion: .inFlight))
        var unacknowledged = policy
        XCTAssertNil(unacknowledged.update(visit: "one", tail: tail, incomingSequence: 1, incomingVisit: "one",
                                            bottom: .init(incomingSequence: 1, visible: false, manualCrossingID: 1),
                                            motion: .reading))
        XCTAssertTrue(unacknowledged.hasNewContent, "tracking did not consume or establish away for a coalesced crossing")
        XCTAssertNil(policy.update(visit: "one", tail: tail, incomingSequence: 1, incomingVisit: "one",
                                   bottom: bottom, motion: .reading))
        XCTAssertNil(policy.update(visit: "one", tail: tail, incomingSequence: 1, incomingVisit: "one",
                                   bottom: away, motion: .reading))
        XCTAssertFalse(policy.hasNewContent, "verified manual bottom consumes before reversal, even without prior away")
    }

    func testFirstProgrammaticAwayThenManualBottomCannotResurrectNotice() throws {
        var policy = ConversationViewportPolicy()
        let tail = ConversationViewportPolicy.Tail(id: "tail", time: 2)
        let first = try XCTUnwrap(policy.update(visit: "one", tail: tail))
        policy.confirmInitialPlacement(first, visit: "one", targetVisible: true)
        let away = ConversationViewportPolicy.BottomSample(incomingSequence: 1, visible: false)
        let bottom = ConversationViewportPolicy.BottomSample(incomingSequence: 1, visible: true)
        XCTAssertNil(policy.update(visit: "one", tail: tail, incomingSequence: 1, incomingVisit: "one",
                                   bottom: away, motion: .programmatic))
        XCTAssertFalse(policy.hasNewContent, "the initial motion sample must not flash a new pill")
        XCTAssertNil(policy.update(visit: "one", tail: tail, incomingSequence: 1, incomingVisit: "one",
                                   bottom: bottom, motion: .reading))
        XCTAssertFalse(policy.hasNewContent)
        XCTAssertNil(policy.update(visit: "one", tail: tail, incomingSequence: 1, incomingVisit: "one",
                                   bottom: away, motion: .reading))
        XCTAssertFalse(policy.hasNewContent, "the real manual crossing must be consumed before a fast reversal")
    }

    func testIncomingAtFirstAuthoritativeCatchUpCancelsDeferredPlacement() throws {
        var policy = ConversationViewportPolicy()
        let cache = ConversationViewportPolicy.Tail(id: "cache", time: 1)
        let live = ConversationViewportPolicy.Tail(id: "live", time: 2)
        let deferred = try XCTUnwrap(policy.update(visit: "one", tail: cache, authoritative: false))
        XCTAssertNil(policy.update(visit: "one", tail: live, incomingSequence: 1, incomingVisit: "one",
                                   bottom: .init(incomingSequence: 1, visible: false), authoritative: true))
        XCTAssertFalse(policy.permitsInitialPlacement(deferred, visit: "one"))
        XCTAssertTrue(policy.hasNewContent)
    }

    func testFirstRenderedDeliveryWithMatchingVisitIsNotDiscardedAsBaseline() {
        let arrival = ConversationViewportPolicy.Tail(id: "first-incoming", time: 1)
        let bottom = ConversationViewportPolicy.BottomSample(incomingSequence: 1, visible: false)
        var policy = ConversationViewportPolicy()
        XCTAssertNil(policy.update(visit: "thread|epoch", tail: nil))
        XCTAssertNil(policy.update(visit: "thread|epoch", tail: arrival, incomingSequence: 1,
                                   incomingVisit: "thread|epoch", bottom: bottom))
        XCTAssertTrue(policy.hasNewContent)
        var coalesced = ConversationViewportPolicy()
        XCTAssertNil(coalesced.update(visit: "thread|epoch", tail: arrival, incomingSequence: 1,
                                      incomingVisit: "thread|epoch", bottom: bottom))
        XCTAssertTrue(coalesced.hasNewContent)
        var anotherVisit = ConversationViewportPolicy()
        XCTAssertNotNil(anotherVisit.update(visit: "other|epoch", tail: arrival, incomingSequence: 1,
                                            incomingVisit: "thread|epoch", bottom: bottom))
        XCTAssertFalse(anotherVisit.hasNewContent)
    }

    func testForwardArrivalBeforeAuthorityIsNotLostToLaterAlignment() throws {
        var policy = ConversationViewportPolicy()
        let cache = ConversationViewportPolicy.Tail(id: "cache", time: 1)
        let live = ConversationViewportPolicy.Tail(id: "live", time: 2)
        let first = try XCTUnwrap(policy.update(visit: "one", tail: cache, authoritative: false))
        XCTAssertNil(policy.update(visit: "one", tail: live, incomingSequence: 1, incomingVisit: "one",
                                   bottom: .init(incomingSequence: 1, visible: false), authoritative: false))
        XCTAssertTrue(policy.hasNewContent)
        XCTAssertNil(policy.update(visit: "one", tail: live, incomingSequence: 1, incomingVisit: "one",
                                   bottom: .init(incomingSequence: 1, visible: false), authoritative: true))
        XCTAssertTrue(policy.hasNewContent)
        XCTAssertFalse(policy.permitsInitialPlacement(first, visit: "one"))
    }

    func testReplacingTranscriptEpochClearsPendingNoticeEvenWithSameRowIdentity() throws {
        var policy = ConversationViewportPolicy()
        let tail = ConversationViewportPolicy.Tail(id: "same", time: 1)
        let start = try XCTUnwrap(policy.update(visit: "scope|old-epoch", tail: tail))
        policy.confirmInitialPlacement(start, visit: "scope|old-epoch", targetVisible: true)
        XCTAssertNil(policy.update(visit: "scope|old-epoch", tail: tail, incomingSequence: 1, incomingVisit: "scope|old-epoch",
                                   bottom: .init(incomingSequence: 1, visible: false)))
        XCTAssertTrue(policy.hasNewContent)
        XCTAssertNotNil(policy.update(visit: "scope|new-epoch", tail: tail, incomingSequence: 1, incomingVisit: "scope|old-epoch",
                                      bottom: .init(incomingSequence: 1, visible: false)))
        XCTAssertFalse(policy.hasNewContent)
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
        XCTAssertNil(policy.update(visit: "one", tail: passive, incomingSequence: 1, incomingVisit: "one", bottom: .init(incomingSequence: 1, visible: false), active: false))
        XCTAssertTrue(policy.hasNewContent)
        XCTAssertNil(policy.update(visit: "one", tail: passive, incomingSequence: 1, incomingVisit: "one"))
        XCTAssertTrue(policy.hasNewContent)
    }

}
