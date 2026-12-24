import Foundation

public struct ReviewMedia: Decodable, Hashable, Sendable {
    public let lane: String
    public let turnID: UUID
    public let attachments: [ChatMedia]
}

public struct ProdLoc: Decodable, Equatable, Sendable {
    public let added: Int
    public let deleted: Int
}

public struct ReviewBlocker: Decodable, Equatable, Sendable {
    public let kind: String
    public let label: String
}

public struct LiveCard: Decodable, Equatable, Identifiable, Sendable {
    public let repository, title, head, url, workflow: String
    public let number: Int
    public let decisions: Bool
    public let needsDecision: Bool
    public let decision: String?
    public let evidence: [String]
    public let media: [ReviewMedia]?
    public let keyDetail: String?
    public let prodLoc: ProdLoc?
    public let blockers: [ReviewBlocker]?
    /// Reported at this review identity; never a recorded decision or grant.
    public let verdict: String?
    public var id: String { "\(repository)#\(number)@\(head)" }
    public var pullRequest: URL? {
        guard url == "https://github.com/\(repository)/pull/\(number)",
              repository.range(of: #"^[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+$"#, options: .regularExpression) != nil
        else { return nil }
        return URL(string: url)
    }

    private enum CodingKeys: String, CodingKey {
        case repository, title, head, url, workflow, number, decisions, needsDecision
        case decision, evidence, media, keyDetail, prodLoc, blockers, verdict
    }

    public init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        repository = try values.decode(String.self, forKey: .repository)
        title = try values.decode(String.self, forKey: .title)
        head = try values.decode(String.self, forKey: .head)
        url = try values.decode(String.self, forKey: .url)
        workflow = try values.decode(String.self, forKey: .workflow)
        number = try values.decode(Int.self, forKey: .number)
        decisions = try values.decode(Bool.self, forKey: .decisions)
        needsDecision = try values.decodeIfPresent(Bool.self, forKey: .needsDecision) ?? false
        decision = try values.decodeIfPresent(String.self, forKey: .decision)
        evidence = try values.decode([String].self, forKey: .evidence)
        media = try values.decodeIfPresent([ReviewMedia].self, forKey: .media)
        keyDetail = try values.decodeIfPresent(String.self, forKey: .keyDetail)
        prodLoc = try values.decodeIfPresent(ProdLoc.self, forKey: .prodLoc)
        blockers = try values.decodeIfPresent([ReviewBlocker].self, forKey: .blockers)
        verdict = try values.decodeIfPresent(String.self, forKey: .verdict)
        // The relay and desktop bound this display-only field by Unicode
        // code points, not grapheme clusters or UTF-16 code units.
        if let verdict, verdict.unicodeScalars.count > 120 {
            throw DecodingError.dataCorruptedError(forKey: .verdict, in: values,
                debugDescription: "Reported verdict exceeds 120 Unicode code points")
        }
    }
}

public struct RecordedReview: Decodable, Sendable {
    public let repository, head, action: String
    public let number, at: Int
}

public struct ReviewSnapshot: Decodable, Sendable {
    public let cards: [LiveCard]
    public let history: [RecordedReview]
    public let errors: [String]
}

extension InstinctChatClient {
    private func reviewRequest(_ fields: [String: Any]) throws -> URLRequest {
        var request = URLRequest(url: endpoint.appending(path: "v1/chat"), timeoutInterval: 45)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONSerialization.data(withJSONObject: fields)
        return request
    }

    public func reviews(expectedPairing: String? = nil) async throws -> ReviewSnapshot {
        let data = try await fetch(reviewRequest(["op": "reviews"]), expectedPairing: expectedPairing)
        return try JSONDecoder().decode(ReviewSnapshot.self, from: data)
    }

    func decisionRequest(_ action: DecisionAction, card: LiveCard) throws -> URLRequest {
        // The request builder must fail closed even if called outside the Work UI.
        guard card.needsDecision, card.decisions, card.decision == nil,
              card.pullRequest != nil, card.number > 0,
              card.head.range(of: #"^[a-fA-F0-9]{40}([a-fA-F0-9]{24})?$"#, options: .regularExpression) != nil
        else { throw InstinctClientError.invalidResponse }
        return try reviewRequest(["op": "decide", "repository": card.repository,
                                  "number": card.number, "head": card.head, "workflow": card.workflow, "action": action.rawValue])
    }

    static func recordedDecision(_ data: Data) throws -> DecisionAction? {
        struct Receipt: Decodable {
            let ok: Bool
            let already_recorded: Bool?
            let decision: DecisionAction?
        }
        let receipt = try JSONDecoder().decode(Receipt.self, from: data)
        guard receipt.ok else { throw InstinctClientError.invalidResponse }
        guard receipt.already_recorded == true else { return nil }
        guard let action = receipt.decision else { throw InstinctClientError.invalidResponse }
        return action
    }

    public func decide(_ action: DecisionAction, card: LiveCard, expectedPairing: String? = nil) async throws -> DecisionAction? {
        let data = try await fetch(decisionRequest(action, card: card), expectedPairing: expectedPairing)
        return try Self.recordedDecision(data)
    }
}
