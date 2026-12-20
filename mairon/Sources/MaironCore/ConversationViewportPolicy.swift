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

    private var visit: String?
    private var tail: Tail?
    private var latestIncoming: Tail?
    private var pendingIncoming = false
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
        visit: String, tail next: Tail?, incoming: Tail? = nil, bottomVisible: Bool? = nil,
        authoritative: Bool = true, active: Bool = true, layoutReady: Bool = true
    ) -> UInt64? {
        if self.visit != visit {
            self.visit = visit
            tail = nil
            latestIncoming = nil
            pendingIncoming = false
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
            return nil
        }
        let old = tail
        tail = next
        // The rendered tail can be one of the user's messages. Track received rows
        // separately, without moving backward when a row disappears or history loads.
        let advancedIncoming = incoming.map { row in
            latestIncoming.map { previous in
                (row.time, row.id) > (previous.time, previous.id)
            } ?? true
        } ?? false
        if advancedIncoming { latestIncoming = incoming }
        if !placedInitial {
            placedInitial = true
            initialPending = true
        } else if reachedNow && !readerChoseHistory {
            initialPending = true
            hasNewContent = false
            pendingIncoming = false
        } else if (authoritativeReached || readerChoseHistory), let old,
                  advancedIncoming || (old.id != next.id && next.time >= old.time) {
            pendingIncoming = pendingIncoming || advancedIncoming
            // This is a later delivery, not part of the requested initial alignment.
            // A deferred scroll would take the reader to the new sentinel anyway.
            initialPending = false
        }
        if let bottomVisible {
            if bottomVisible { hasNewContent = false }
            else if pendingIncoming { hasNewContent = true }
            // Await geometry for the current tail, not the prior row's frame.
            pendingIncoming = false
        }
        guard initialPending, !readerChoseHistory else { return nil }
        // Every new observation invalidates scheduled placement for an older
        // viewport snapshot, including an inactive-to-active scene transition.
        generation &+= 1
        return active && layoutReady ? generation : nil
    }

    public func mayAnchorNewScrollView(visit: String) -> Bool {
        self.visit != visit || (!readerChoseHistory && !hasNewContent)
    }

    /// Once a reader owns the viewport, ignore per-frame bottom changes.
    public func needsPlacementGeometry(visit: String) -> Bool {
        self.visit != visit || (!readerChoseHistory && (initialPending || !placedInitial || !authoritativeReached))
    }

    /// A gesture beats a scheduled initial placement, and never clears a new-content notice.
    public var shouldRecordDrag: Bool { !readerChoseHistory || initialPending }
    public var canRealignForKeyboard: Bool { placedInitial && !readerChoseHistory && !hasNewContent }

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
        readerDidNavigate()
        readerChoseHistory = false
    }
}
