import Foundation

/// Ephemeral capability advertised by the authenticated lanes endpoint. It is
/// separate from the legacy logical-link diagnostic and carries no send grant.
public struct SyncedReplyScope: Codable, Sendable, Hashable {
    static let wireContract = "scope-receipts-v1"
    let contract, lane, account, conversation, epoch, revision, pairingGeneration, provenanceBinding: String

    var isValid: Bool {
        contract == Self.wireContract && lane == "instinct" &&
        [account, conversation, epoch, revision, pairingGeneration, provenanceBinding].allSatisfy(Self.seal)
    }

    static func seal(_ text: String) -> Bool {
        text.utf8.count == 64 && text.utf8.allSatisfy { (48...57).contains($0) || (97...102).contains($0) }
    }
    fileprivate static func logicalID(_ text: String) -> Bool {
        UUID(uuidString: text)?.uuidString.lowercased() == text
    }
    fileprivate static func guid(_ text: String) -> Bool {
        let alphanumeric: (UInt8) -> Bool = { (48...57).contains($0) || (65...90).contains($0) || (97...122).contains($0) }
        return (1...256).contains(text.utf8.count) && text.utf8.first.map(alphanumeric) == true &&
            text.utf8.allSatisfy { alphanumeric($0) || [45, 46, 58, 95].contains($0) }
    }
}

/// A proof request is bound to the current authenticated pair, exact
/// advertisement, live timeline generation, and newest-read transaction.
public struct SyncedReplyRequest: Sendable, Equatable {
    let scope: SyncedReplyScope
    let pairing: String
    let generation: UUID
    let identifier: UUID
}

public struct SyncedReplyProjection: Sendable, Equatable {
    public let topLevel: [ThreadItem]
    public let children: [String: [ThreadItem]]
    private let verifiedGUIDs: Set<String>

    fileprivate init(topLevel: [ThreadItem], children: [String: [ThreadItem]] = [:], verifiedGUIDs: Set<String> = []) {
        self.topLevel = topLevel
        self.children = children
        self.verifiedGUIDs = verifiedGUIDs
    }

    public func canOpenDraft(for guid: String) -> Bool { verifiedGUIDs.contains(guid) }

    /// Route a flat quote to the root whose verified projection owns the target.
    /// A top-level, withdrawn, or otherwise unprojected target needs no sheet.
    public func quoteOwner(for guid: String) -> String? {
        var parents: [String: String] = [:]
        for (parent, rows) in children {
            for row in rows { parents[row.guid] = parent }
        }
        guard parents[guid] != nil else { return nil }
        var root = guid
        var seen = Set<String>()
        while let parent = parents[root] {
            guard seen.insert(root).inserted else { return nil }
            root = parent
        }
        return canOpenDraft(for: root) ? root : nil
    }

    public func descendants(of guid: String) -> [(row: ThreadItem, depth: Int)] {
        var pending = (children[guid] ?? []).reversed().map { (row: $0, depth: 1) }
        var seen: Set<String> = [guid]
        var result: [(row: ThreadItem, depth: Int)] = []
        while let next = pending.popLast() {
            guard seen.insert(next.row.guid).inserted else { continue }
            result.append(next)
            pending.append(contentsOf: (children[next.row.guid] ?? []).reversed().map { (row: $0, depth: next.depth + 1) })
        }
        return result
    }
}

/// An authenticated, strictly matched newest response. Not Codable: neither
/// a cached transcript nor caller-supplied local identities can mint one.
public struct VerifiedSyncedReplyPage: Sendable {
    fileprivate enum Kind: String, Decodable, Sendable { case message = "message_id", reply = "reply_id" }
    fileprivate struct Identity: Hashable, Sendable { let logical: String; let kind: Kind }
    fileprivate struct Binding: Sendable {
        let identity: Identity
        let guid: String
        let seal: String

        func matches(_ row: ThreadItem?) -> Bool {
            guard let row, !row.retracted, let turn = row.turn, turn.state != "uncertain" else { return false }
            switch identity.kind {
            case .message: return row.origin == "mairon" && row.fromMe && turn.id == identity.logical && turn.answers == nil
            // The authenticated relay emits answer overlays on canonical external rows.
            case .reply: return row.origin == "external" && !row.fromMe && turn.state == "replied" && turn.id == nil && turn.answers == identity.logical
            }
        }
    }
    private struct Envelope: Decodable {
        let stale, reset: Bool // Absent, null or non-boolean is not verified.
        let transcript_proof: Proof
        let app_reply_links: AppReplyLinkSnapshot
        struct Proof: Decodable {
            let contract: String
            let scope: Bound
            let same_row_receipts: [Claim]
            struct Bound: Decodable { let binding, destination, epoch: String }
            struct Claim: Decodable { let logical_id, canonical_guid, direction, receipt: String }
        }
    }

    fileprivate let request: SyncedReplyRequest
    fileprivate let edges: [AppReplyLinkSnapshot.Edge]
    fileprivate let bindings: [Binding]

    static func decodeAuthenticated(_ data: Data, page: ThreadPage, requested: SyncedReplyRequest) -> Self? {
        let scope = requested.scope
        guard scope.isValid, data.count <= 4 * 1024 * 1024,
              let envelope = try? JSONDecoder().decode(Envelope.self, from: data),
              !envelope.stale, !envelope.reset, !page.stale, !page.reset, page.epoch == scope.epoch,
              envelope.app_reply_links.revision == scope.revision, envelope.app_reply_links.edges.count <= 50,
              envelope.transcript_proof.contract == scope.contract,
              envelope.transcript_proof.scope.binding == scope.provenanceBinding,
              envelope.transcript_proof.scope.destination == scope.lane,
              envelope.transcript_proof.scope.epoch == scope.epoch,
              envelope.transcript_proof.same_row_receipts.count <= 2048 else { return nil }
        var claims: [Binding] = []
        var identities: [Identity: Int] = [:], guids: [String: Int] = [:], seals: [String: Int] = [:]
        for claim in envelope.transcript_proof.same_row_receipts {
            guard SyncedReplyScope.logicalID(claim.logical_id), SyncedReplyScope.guid(claim.canonical_guid),
                  SyncedReplyScope.seal(claim.receipt), ["in", "out"].contains(claim.direction) else { return nil }
            if claim.canonical_guid.hasPrefix("turn:") || claim.canonical_guid.hasPrefix("placeholder:") { continue }
            let identity = Identity(logical: claim.logical_id, kind: claim.direction == "in" ? .reply : .message)
            claims.append(Binding(identity: identity, guid: claim.canonical_guid, seal: claim.receipt))
            identities[identity, default: 0] += 1
            guids[claim.canonical_guid, default: 0] += 1
            seals[claim.receipt, default: 0] += 1
        }
        let rows = Dictionary(grouping: page.items, by: \.guid)
        let verified = claims.filter { claim in
            let matches = rows[claim.guid] ?? []
            return identities[claim.identity] == 1 && guids[claim.guid] == 1 && seals[claim.seal] == 1 &&
                matches.count == 1 && claim.matches(matches.first)
        }
        return Self(request: requested, edges: envelope.app_reply_links.edges, bindings: verified)
    }

    fileprivate func project(_ rows: [ThreadItem], withdrawn: Set<String>) -> SyncedReplyProjection {
        let visible = Dictionary(grouping: rows, by: \.guid)
        var verified: [Identity: Binding] = [:]
        for binding in bindings where !withdrawn.contains(binding.guid) {
            let matches = visible[binding.guid] ?? []
            if matches.count == 1 && binding.matches(matches.first) { verified[binding.identity] = binding }
        }
        let groupedEdges = Dictionary(grouping: edges, by: \.childID)
        var links: [String: (child: Binding, parent: Binding)] = [:]
        for edge in edges {
            guard groupedEdges[edge.childID]?.count == 1, edge.childID != edge.parentID,
                  let kind = Kind(rawValue: edge.parentKind),
                  let child = verified[Identity(logical: edge.childID, kind: .message)],
                  let parent = verified[Identity(logical: edge.parentID, kind: kind)] else { continue }
            links[edge.childID] = (child, parent)
        }
        var parents: [String: String] = [:]
        for (id, link) in links {
            var seen: Set<String> = []
            var cursor = id
            while let next = links[cursor], seen.insert(cursor).inserted { cursor = next.parent.identity.logical }
            if !seen.contains(cursor) { parents[link.child.guid] = link.parent.guid }
        }
        var children: [String: [ThreadItem]] = [:]
        for row in rows {
            if let parent = parents[row.guid] { children[parent, default: []].append(row) }
        }
        return SyncedReplyProjection(topLevel: rows.filter { parents[$0.guid] == nil }, children: children,
                                     verifiedGUIDs: Set(verified.values.map(\.guid)))
    }
}

public struct SyncedTimelineRead: Sendable, Equatable {
    fileprivate let scope: SyncedReplyScope
    fileprivate let pairing: String
    fileprivate let generation: UUID
    fileprivate let kind: ThreadPageKind
}

/// UI-owned, volatile fence across independent timeline and receipt reads.
public struct SyncedReplySession: Sendable {
    private var scope: SyncedReplyScope?
    private var pairing: String?
    private var liveEpoch: String?
    private var generation = UUID()
    private var newest: SyncedReplyRequest?
    private var accepted: VerifiedSyncedReplyPage?
    public init() {}

    public mutating func bind(scope: SyncedReplyScope?, pairing: String?) {
        guard self.scope != scope || self.pairing != pairing else { return }
        self.scope = scope
        self.pairing = pairing
        invalidateTimeline()
    }

    public mutating func invalidateTimeline() {
        liveEpoch = nil
        generation = UUID()
        newest = nil
        accepted = nil
    }

    public var requiresNewestTimeline: Bool { scope != nil && pairing != nil && liveEpoch == nil }

    public func captureTimeline(_ kind: ThreadPageKind) -> SyncedTimelineRead? {
        guard let scope, scope.isValid, let pairing else { return nil }
        return SyncedTimelineRead(scope: scope, pairing: pairing, generation: generation, kind: kind)
    }

    public func isCurrent(_ read: SyncedTimelineRead) -> Bool {
        read.scope == scope && read.pairing == pairing && read.generation == generation
    }

    /// Check before changing either the proof session or the physical timeline cache.
    public func permitsTimelineSideEffects(_ read: SyncedTimelineRead?, currentScope: SyncedReplyScope?,
                                            currentPairing: String?) -> Bool {
        guard currentScope == scope, currentPairing == pairing else { return false }
        if let read { return isCurrent(read) }
        return scope == nil && pairing == nil
    }

    public mutating func acceptTimeline(_ page: ThreadPage, requested read: SyncedTimelineRead) {
        guard isCurrent(read) else { return }
        guard !page.stale, !page.reset, read.scope.epoch == page.epoch else { invalidateTimeline(); return }
        // After, before, and anchor requests can never re-arm a denied generation.
        if read.kind == .newest { liveEpoch = page.epoch }
    }

    public mutating func rejectTimeline(requested read: SyncedTimelineRead) {
        if isCurrent(read) { invalidateTimeline() }
    }

    public mutating func requestNewest() -> SyncedReplyRequest? {
        guard let scope, scope.isValid, let pairing, liveEpoch == scope.epoch else { return nil }
        let request = SyncedReplyRequest(scope: scope, pairing: pairing, generation: generation, identifier: UUID())
        newest = request
        return request
    }

    public mutating func accept(_ page: VerifiedSyncedReplyPage?, requested: SyncedReplyRequest) {
        guard newest == requested, requested.generation == generation else { return }
        accepted = page?.request == requested ? page : nil
        newest = nil
    }

    public func projection(rows: [ThreadItem], withdrawn: Set<String> = [],
                           currentScope: SyncedReplyScope?, currentPairing: String?) -> SyncedReplyProjection {
        guard currentScope == scope, currentPairing == pairing, let accepted, accepted.request.generation == generation,
              accepted.request.scope == scope, accepted.request.pairing == pairing,
              accepted.request.scope.epoch == liveEpoch else { return SyncedReplyProjection(topLevel: rows) }
        return accepted.project(rows, withdrawn: withdrawn)
    }
}
