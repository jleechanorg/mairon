/// A new delivery can announce itself, but does not take over the reader's viewport.
public struct ConversationViewportPolicy: Sendable {
    public struct Tail: Equatable, Sendable {
        public let id: String
        public let time: Double

        public init(id: String, time: Double) {
            self.id = id
            self.time = time
        }
    }

    public enum ScrollMotion: Equatable, Sendable {
        case idle, reading, programmatic, inFlight
    }

    /// A gesture phase by itself does not prove the viewport moved.
    public struct ManualScrollMotionEvidence: Sendable {
        private var reference: Double?
        private var moved = false

        public init() {}

        public mutating func sample(offset: Double, phase: ScrollMotion) -> ScrollMotion {
            guard offset.isFinite else { return .inFlight }
            guard phase == .reading else {
                reference = offset
                moved = false
                return phase
            }
            if let reference, abs(offset - reference) > 0.5 { moved = true }
            if reference == nil { reference = offset }
            return moved ? .reading : .inFlight
        }
    }

    public struct BottomSample: Sendable {
        public let incomingSequence: UInt64
        public let visible: Bool?
        public let manualCrossingID: UInt64?
        public let crossingProvedMovement: Bool

        public init(incomingSequence: UInt64, visible: Bool?, manualCrossingID: UInt64? = nil,
                    crossingProvedMovement: Bool = false) {
            self.incomingSequence = incomingSequence
            self.visible = visible
            self.manualCrossingID = manualCrossingID
            self.crossingProvedMovement = crossingProvedMovement
        }
    }

    /// Bridges a real manual crossing across one deferred native view publication.
    /// A subsequent off-bottom frame must not overwrite the observed crossing.
    public struct ManualBottomWitness: Sendable {
        public private(set) var pending = false
        private var wasReadingAtBottom = false

        public init() {}

        public mutating func observe(motion: ScrollMotion, visible: Bool?) {
            let readingAtBottom = motion == .reading && visible == true
            if readingAtBottom && !wasReadingAtBottom { pending = true }
            wasReadingAtBottom = readingAtBottom
        }

        public mutating func drain() -> Bool {
            let observed = pending
            pending = false
            return observed
        }
    }

    private var visit: String?
    private var tail: Tail?
    private var lastIncomingSequence: UInt64 = 0
    private var pendingIncoming = false
    private var confirmedAway = false
    private var foregroundLayoutGeneration: UInt64?
    private var lastManualCrossingID: UInt64 = 0
    private var placedInitial = false
    private var initialPending = false
    private var authoritativeReached = false
    private var readerChoseHistory = false
    private var generation: UInt64 = 0
    public private(set) var hasNewContent = false

    public init() {}

    /// Cache may position one cold view immediately; its first completed
    /// authoritative catch-up may align once more before ordinary arrivals.
    /// A missed/inactive placement stays pending, not falsely completed.
    public mutating func update(
        visit: String, tail next: Tail?, incomingSequence: UInt64 = 0, incomingVisit: String? = nil,
        bottom: BottomSample? = nil,
        authoritative: Bool = true, active: Bool = true, foreground: Bool = true,
        foregroundGeneration: UInt64 = 0, motion: ScrollMotion = .idle, layoutReady: Bool = true
    ) -> UInt64? {
        if self.visit != visit {
            self.visit = visit
            tail = nil
            pendingIncoming = false
            confirmedAway = false
            placedInitial = false
            initialPending = false
            authoritativeReached = false
            readerChoseHistory = false
            hasNewContent = false
            generation &+= 1
        }
        let reachedNow = authoritative && !authoritativeReached
        authoritativeReached = authoritativeReached || authoritative
        guard let next else {
            hasNewContent = false
            pendingIncoming = false
            confirmedAway = false
            return nil
        }
        let old = tail
        tail = next
        // Only a new incoming event from an applied forward page can advance this value.
        let advancedIncoming = incomingSequence > lastIncomingSequence && incomingVisit == visit
        if advancedIncoming { lastIncomingSequence = incomingSequence }
        // Keep the measured reading position across arrivals while there is
        // still an unread notice in this foreground visit. The new marker must
        // still prove bottom; a later receipt cannot invalidate the user's drag.
        if (advancedIncoming && !pendingIncoming) || !foreground || foregroundLayoutGeneration != foregroundGeneration {
            confirmedAway = false
        }
        foregroundLayoutGeneration = foregroundGeneration
        if advancedIncoming {
            // A real delivery takes precedence over any deferred first alignment.
            placedInitial = true
            pendingIncoming = true
            initialPending = false
        } else if !placedInitial {
            placedInitial = true
            initialPending = true
        } else if reachedNow && !readerChoseHistory && !pendingIncoming {
            initialPending = true
            hasNewContent = false
        } else if (authoritativeReached || readerChoseHistory), let old,
                  old.id != next.id && next.time >= old.time {
            // This is a later delivery, not part of the requested initial alignment.
            // A deferred scroll would take the reader to the new sentinel anyway.
            initialPending = false
        }
        if let bottom, bottom.incomingSequence == incomingSequence {
            let unseenCrossing: Bool
            if let crossing = bottom.manualCrossingID, crossing > lastManualCrossingID {
                // Retire the event on first observation even if this mount cannot
                // acknowledge it. SwiftUI may replay the same retained sample later.
                lastManualCrossingID = crossing
                unseenCrossing = true
            } else { unseenCrossing = false }
            // A current, measured bottom during real user motion is itself
            // enough. Touch tracking and programmatic motion are not reading.
            // A synchronous native crossing with actual motion remains
            // evidence after reversal. An unproven token still needs away.
            let reachedBottom = (bottom.visible == true && (motion == .idle || motion == .reading))
                || (unseenCrossing && (bottom.crossingProvedMovement || confirmedAway))
            if foreground && reachedBottom {
                pendingIncoming = false
                confirmedAway = false
                hasNewContent = false
            } else if foreground, let visible = bottom.visible {
                if !visible && motion != .inFlight && pendingIncoming {
                    // A measured off-bottom position can precede a manual
                    // crossing, even if an animation was moving the viewport.
                    confirmedAway = true
                }
                // Programmatic/in-flight frames never show or hide the pill.
                // Reconcile its display only at rest or during real user motion.
                if motion == .idle || motion == .reading {
                    hasNewContent = !visible && pendingIncoming
                }
            }
            // A retained crossing can have no current geometry; unknown is
            // never converted to evidence that the reader is away from bottom.
        }
        guard initialPending, !readerChoseHistory else { return nil }
        // Every new observation invalidates scheduled placement for an older
        // viewport snapshot, including an inactive-to-active scene transition.
        generation &+= 1
        return active && layoutReady ? generation : nil
    }

    public func mayAnchorNewScrollView(visit: String) -> Bool {
        self.visit != visit || (!readerChoseHistory && !pendingIncoming)
    }

    /// Once a reader owns the viewport, ignore per-frame bottom changes.
    public func needsPlacementGeometry(visit: String) -> Bool {
        self.visit != visit || (!readerChoseHistory && (initialPending || !placedInitial || !authoritativeReached))
    }

    /// A gesture beats a scheduled initial placement, and never clears a new-content notice.
    public var shouldRecordDrag: Bool { !readerChoseHistory || initialPending }
    public var canRealignForKeyboard: Bool { placedInitial && !readerChoseHistory && !pendingIncoming }

    public mutating func readerDidNavigate() {
        initialPending = false
        readerChoseHistory = true
        placedInitial = true
        generation &+= 1
    }

    public func permitsInitialPlacement(_ ticket: UInt64, visit: String) -> Bool {
        initialPending && self.visit == visit && generation == ticket
    }

    /// Only a layout observation can acknowledge that the requested target is visible.
    public mutating func confirmInitialPlacement(_ ticket: UInt64, visit: String, targetVisible: Bool) {
        guard targetVisible, permitsInitialPlacement(ticket, visit: visit) else { return }
        initialPending = false
    }

    public mutating func acknowledgeLatest() {
        hasNewContent = false
        pendingIncoming = false
        confirmedAway = false
        readerDidNavigate()
        readerChoseHistory = false
    }
}
