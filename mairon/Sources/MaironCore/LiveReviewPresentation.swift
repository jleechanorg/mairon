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

    public init(card: LiveCard) {
        let state = Self.nonempty(card.decision) ?? (card.needsDecision && card.decisions ? "Decision requested" : "Read only")
        decision = "\(card.repository) #\(card.number)\n\(card.title)\n\(state)"
        reportedVerdict = Self.nonempty(card.verdict)
        let hasEvidence = card.evidence.contains { Self.nonempty($0) != nil }
        let hasMedia = (card.media ?? []).contains { !$0.attachments.isEmpty }
        // A supplied receipt is not proof of verification or authorization.
        proof = hasEvidence || hasMedia ? "Evidence supplied · see review details" : "unknown"
        keyDetail = Self.nonempty(card.keyDetail) ?? "unknown"
        prodLOC = card.prodLoc.map { "+\($0.added) / −\($0.deleted)" } ?? "unknown"
        blockers = card.blockers ?? []
    }

    private static func nonempty(_ value: String?) -> String? {
        guard let trimmed = value?.trimmingCharacters(in: .whitespacesAndNewlines), !trimmed.isEmpty else { return nil }
        return trimmed
    }
}
