import Foundation

/// Display-only projection. Never use these strings to dispatch a decision.
public struct LiveReviewPresentation: Equatable, Sendable {
    public let decision: String
    /// Reported metadata, independent of recorded or requested decisions.
    public let reportedVerdict: String?
    public let proof: String
    public let keyDetail: String
    public let prodLOC: String
    public let blockers: [ReviewBlocker]

    public init(card: LiveCard, current: Bool = true) {
        let recordedState = card.decision.map { Self.nonempty($0) ?? "Decision unavailable" }
            ?? (card.needsDecision && card.decisions ? "Decision requested" : "Read only")
        let state = current ? recordedState : "Decision unavailable"
        decision = "\(card.repository) #\(card.number)\n\(card.title)\n\(state)"
        reportedVerdict = Self.nonempty(card.verdict)
        let hasEvidence = card.evidence.contains { Self.nonempty($0) != nil }
        let hasMedia = (card.media ?? []).contains { !$0.attachments.isEmpty }
        // A supplied receipt is not proof of verification or authorization.
        proof = current && (hasEvidence || hasMedia) ? "Evidence supplied · see review details" : "unknown"
        keyDetail = Self.nonempty(card.keyDetail) ?? "unknown"
        prodLOC = card.prodLoc.map { "+\($0.added) / −\($0.deleted)" } ?? "unknown"
        blockers = card.blockers ?? []
    }

    private static func nonempty(_ value: String?) -> String? {
        guard let trimmed = value?.trimmingCharacters(in: .whitespacesAndNewlines), !trimmed.isEmpty else { return nil }
        return trimmed
    }
}

/// Observed relay namespace. An absent nonce is the legacy origin-only identity.
public struct LiveReviewSource: Equatable, Hashable, Sendable {
    public let origin: String
    public let pairing: String?

    public init(origin: String, pairing: String?) {
        self.origin = origin
        self.pairing = pairing
    }

    public static func configured(origin: String, pairing: String) -> Self? {
        guard let origin = PendingWorkSubmission.validatedEndpoint(origin) else { return nil }
        return Self(origin: origin, pairing: pairing.isEmpty ? nil : pairing)
    }
}

/// Display-only selection; a retained navigation card is not evidence authority.
public struct LiveReviewDetailSelection: Equatable, Sendable {
    public let card: LiveCard
    public let current: Bool
    public var evidence: [String] { current ? card.evidence : [] }
    public var media: [ReviewMedia] { current ? card.media ?? [] : [] }

    /// A fresh, uniquely bound review can be acted on only in the foreground.
    public func decisionCard(active: Bool) -> LiveCard? {
        guard active, current, card.needsDecision, card.decisions, card.decision == nil else { return nil }
        return card
    }

    public init(selected: LiveCard, selectedSource: LiveReviewSource?,
                cards: [LiveCard], loadedSource: LiveReviewSource?,
                configuredSource: LiveReviewSource?, fresh: Bool) {
        let matches = cards.filter {
            $0.repository == selected.repository && $0.number == selected.number
                && $0.head == selected.head && $0.workflow == selected.workflow
        }
        let sameSource = selectedSource != nil && selectedSource == loadedSource
            && selectedSource == configuredSource
        card = sameSource && matches.count == 1 ? matches[0] : selected
        current = fresh && sameSource && matches.count == 1
    }
}

/// Review requests are scoped to one foreground generation. A response can
/// publish a current snapshot only while active and still the latest request.
public struct LiveReviewRefreshFence: Sendable {
    private var generation = UUID()

    public init() {}

    public mutating func begin(active: Bool) -> UUID? {
        guard active else { return nil }
        generation = UUID()
        return generation
    }

    public mutating func invalidate() {
        generation = UUID()
    }

    public func accepts(_ request: UUID, active: Bool) -> Bool {
        active && request == generation
    }
}
