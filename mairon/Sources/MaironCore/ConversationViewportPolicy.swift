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
    private var placedInitial = false
    private var initialPending = false
    private var readerChoseHistory = false
    private var generation: UInt64 = 0
    public private(set) var hasNewContent = false

    public init() {}

    /// Returns a ticket only for the first nonempty render in a conversation visit.
    public mutating func update(visit: String, tail next: Tail?) -> UInt64? {
        if self.visit != visit {
            self.visit = visit
            tail = nil
            placedInitial = false
            initialPending = false
            readerChoseHistory = false
            hasNewContent = false
            generation &+= 1
        }
        guard let next else { return nil }
        let old = tail
        tail = next
        guard placedInitial else {
            placedInitial = true
            initialPending = true
            return generation
        }
        if let old, old.id != next.id, next.time >= old.time { hasNewContent = true }
        return nil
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

    public mutating func completeInitialPlacement() { initialPending = false }

    public mutating func acknowledgeLatest() {
        hasNewContent = false
        readerDidNavigate()
        readerChoseHistory = false
    }
}
