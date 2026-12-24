import Foundation
import XCTest
@testable import MaironCore

final class LiveReviewTests: XCTestCase {
    func testDecisionUsesOnlyDisplayedRepositoryNumberAndFullHead() throws {
        let client = InstinctChatClient(endpoint: URL(string: "https://example.test")!)
        func card(_ head: String, enabled: Bool = true) throws -> LiveCard {
            let input: [String: Any] = ["title":"Review", "repository":"owner/repo", "number":77,
                "head":head, "url":"https://github.com/owner/repo/pull/77",
                "workflow":"custom", "evidence":["checked"], "decisions":enabled, "needsDecision":true]
            return try JSONDecoder().decode(LiveCard.self, from: JSONSerialization.data(withJSONObject: input))
        }
        let head = String(repeating: "f", count: 40)
        let req = try client.decisionRequest(.approve, card: card(head))
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: XCTUnwrap(req.httpBody)) as? [String:Any])
        XCTAssertEqual(json["workflow"] as? String, "custom")
        XCTAssertEqual(json["head"] as? String, head)
        XCTAssertEqual(json["number"] as? Int, 77)
        XCTAssertEqual(json["repository"] as? String, "owner/repo")
        XCTAssertEqual(json["action"] as? String, "approve")
        XCTAssertThrowsError(try client.decisionRequest(.approve, card: card("abc123")))
        XCTAssertThrowsError(try client.decisionRequest(.approve, card: card(head, enabled:false)))
    }

    func testDuplicateDecisionShowsOriginalOutcomeAndRejectsMissingOrUnknownActions() throws {
        let first = Data(#"{"ok":true}"#.utf8)
        XCTAssertNil(try InstinctChatClient.recordedDecision(first))
        let duplicate = Data(#"{"ok":true,"already_recorded":true,"decision":"request changes"}"#.utf8)
        XCTAssertEqual(try InstinctChatClient.recordedDecision(duplicate), .requestChanges)
        for response in [#"{"ok":true,"already_recorded":true}"#, #"{"ok":false}"#,
                         #"{"ok":true,"already_recorded":true,"decision":"unknown"}"#] {
            XCTAssertThrowsError(try InstinctChatClient.recordedDecision(Data(response.utf8)))
        }
    }

    func testNeedsDecisionIsExplicitAndLegacyCardsFailClosed() throws {
        let base: [String: Any] = ["title":"Review", "repository":"owner/repo", "number":77,
            "head":String(repeating: "a", count: 40), "url":"https://github.com/owner/repo/pull/77",
            "workflow":"custom", "evidence":[], "decisions":true]
        var requested = base
        requested["needsDecision"] = true
        let human = try JSONDecoder().decode(LiveCard.self, from: JSONSerialization.data(withJSONObject: requested))
        XCTAssertTrue(human.needsDecision)

        requested["needsDecision"] = false
        let routine = try JSONDecoder().decode(LiveCard.self, from: JSONSerialization.data(withJSONObject: requested))
        XCTAssertFalse(routine.needsDecision)

        let legacy = try JSONDecoder().decode(LiveCard.self, from: JSONSerialization.data(withJSONObject: base))
        XCTAssertFalse(legacy.needsDecision)
    }

    func testDecisionRequestRequiresExplicitPendingHumanDecision() throws {
        let client = InstinctChatClient(endpoint: URL(string: "https://example.test")!)
        let invalid: [[String: Any]] = [
            [:], // Legacy cards omit needsDecision.
            ["needsDecision": false, "verdict": "APPROVED"],
            ["needsDecision": true, "decisions": false],
            ["needsDecision": true, "decision": "approve"],
            ["needsDecision": true, "decision": " "],
            ["needsDecision": true, "decision": ""]
        ]
        for fields in invalid {
            let card = try reviewCard(fields)
            XCTAssertThrowsError(try client.decisionRequest(.approve, card: card))
            XCTAssertThrowsError(try client.decisionRequest(.requestChanges, card: card))
        }
        let pending = try reviewCard(["needsDecision": true, "decision": NSNull(), "verdict": "WITHHELD"])
        XCTAssertNotNil(try client.decisionRequest(.approve, card: pending).httpBody)
        XCTAssertNotNil(try client.decisionRequest(.requestChanges, card: pending).httpBody)
    }

    private func reviewCard(_ fields: [String: Any] = [:]) throws -> LiveCard {
        var input: [String: Any] = [
            "title": "Review", "repository": "owner/repo", "number": 77,
            "head": String(repeating: "a", count: 40),
            "url": "https://github.com/owner/repo/pull/77",
            "workflow": "custom", "evidence": ["checked"], "decisions": true
        ]
        for (key, value) in fields { input[key] = value }
        return try JSONDecoder().decode(LiveCard.self, from: JSONSerialization.data(withJSONObject: input))
    }

    func testLegacyCardWithoutReviewDetailsDecodes() throws {
        let card = try reviewCard()
        XCTAssertNil(card.keyDetail)
        XCTAssertNil(card.prodLoc)
        XCTAssertNil(card.blockers)
        XCTAssertNil(card.verdict)
        XCTAssertEqual(card.evidence, ["checked"])
        XCTAssertFalse(card.needsDecision)
    }

    func testFullCardDecodesReviewDetails() throws {
        let card = try reviewCard([
            "keyDetail": "Moves portrait generation off the turn path",
            "prodLoc": ["added": 84, "deleted": 12],
            "blockers": [["kind": "hold", "label": "Visual review required"]],
            "needsDecision": true
        ])
        XCTAssertEqual(card.keyDetail, "Moves portrait generation off the turn path")
        XCTAssertEqual(card.prodLoc?.added, 84)
        XCTAssertEqual(card.prodLoc?.deleted, 12)
        XCTAssertEqual(card.blockers?.first?.kind, "hold")
        XCTAssertEqual(card.blockers?.first?.label, "Visual review required")
        XCTAssertTrue(card.needsDecision)
    }

    func testReportedVerdictNeverGrantsDecisionOrChangesReceipt() throws {
        let client = InstinctChatClient(endpoint: URL(string: "https://example.test")!)
        XCTAssertNil(try reviewCard(["verdict": NSNull()]).verdict)
        let reported = try reviewCard(["verdict": "APPROVED", "decisions": false, "needsDecision": false])
        XCTAssertEqual(reported.verdict, "APPROVED")
        XCTAssertNil(reported.decision)
        XCTAssertFalse(reported.needsDecision)
        XCTAssertThrowsError(try client.decisionRequest(.approve, card: reported))
        let withVerdict = try reviewCard(["verdict": "WITHHELD", "needsDecision": true])
        let body = try XCTUnwrap(try client.decisionRequest(.approve, card: withVerdict).httpBody)
        let payload = try XCTUnwrap(JSONSerialization.jsonObject(with: body) as? [String: Any])
        XCTAssertNil(payload["verdict"])
        XCTAssertEqual(payload["action"] as? String, "approve")
    }

    func testHistoricalCompactReviewMasksProofAndDecisionWithoutErasingReportedFacts() throws {
        let card = try reviewCard(["verdict": "WITHHELD", "needsDecision": true,
            "keyDetail": "Historical detail", "prodLoc": ["added": 0, "deleted": 2],
            "blockers": [["kind": "hold", "label": "Review required"]]])
        let source = LiveReviewSource(origin: "https://example.test", pairing: "fixture")
        let selections = [
            LiveReviewDetailSelection(selected: card, selectedSource: source, cards: [card],
                loadedSource: source, configuredSource: source, fresh: true),
            LiveReviewDetailSelection(selected: card, selectedSource: source, cards: [card],
                loadedSource: source, configuredSource: source, fresh: false),
            LiveReviewDetailSelection(selected: card, selectedSource: source, cards: [card],
                loadedSource: source, configuredSource: .init(origin: source.origin, pairing: "changed"), fresh: true),
            LiveReviewDetailSelection(selected: card, selectedSource: source, cards: [card, card],
                loadedSource: source, configuredSource: source, fresh: true)
        ]
        for (index, selection) in selections.enumerated() {
            let current = index == 0
            XCTAssertEqual(selection.current, current)
            let facts = LiveReviewPresentation(card: selection.card, current: selection.current)
            XCTAssertTrue(facts.decision.hasSuffix(current ? "Decision requested" : "Decision unavailable"))
            XCTAssertEqual(facts.proof, current ? "Evidence supplied · see review details" : "unknown")
            XCTAssertEqual(facts.reportedVerdict, "WITHHELD")
            XCTAssertEqual(facts.keyDetail, "Historical detail")
            XCTAssertEqual(facts.prodLOC, "+0 / −2")
            XCTAssertEqual(facts.blockers.first?.label, "Review required")
        }
        XCTAssertEqual(LiveReviewPresentation(card: card), LiveReviewPresentation(card: card, current: true))
    }

    func testDecisionRevalidationRejectsSamePairChangedEligibilityBeforeSend() throws {
        let requested = try reviewCard(["needsDecision": true])
        let source = LiveReviewSource(origin: "https://example.test", pairing: "fixture")
        func select(_ cards: [LiveCard], fresh: Bool = true, active: Bool = true,
                    configured: LiveReviewSource? = nil) -> LiveCard? {
            LiveReviewDetailSelection(selected: requested, selectedSource: source,
                cards: cards, loadedSource: source, configuredSource: configured ?? source,
                fresh: fresh).decisionCard(active: active)
        }
        // A tap sees a valid request, then a same-pair refresh or foreground
        // transition changes it before the queued send starts.
        XCTAssertEqual(select([requested]), requested)
        XCTAssertNil(select([requested], fresh: false))
        XCTAssertNil(select([requested], active: false))
        XCTAssertNil(select([]))
        XCTAssertNil(select([requested, requested]))
        XCTAssertNil(select([requested], configured: .init(origin: source.origin, pairing: "changed")))
        let changedCards: [[String: Any]] = [
            ["needsDecision": false],
            ["needsDecision": true, "decisions": false],
            ["needsDecision": true, "decision": "approve"],
            ["needsDecision": true, "decision": " "],
            ["needsDecision": true, "workflow": "different"],
            ["needsDecision": true, "head": String(repeating: "b", count: 40)]
        ]
        for changed in changedCards {
            XCTAssertNil(select([try reviewCard(changed)]))
        }
        let updated = try reviewCard(["needsDecision": true, "verdict": "WITHHELD"])
        XCTAssertEqual(select([updated]), updated) // display-only verdict is not authority
    }

    func testReviewRefreshFenceRejectsDelayedPreBackgroundCompletion() throws {
        var fence = LiveReviewRefreshFence()
        let beforeBackground = try XCTUnwrap(fence.begin(active: true))
        XCTAssertTrue(fence.accepts(beforeBackground, active: true))
        XCTAssertFalse(fence.accepts(beforeBackground, active: false))
        fence.invalidate()
        XCTAssertNil(fence.begin(active: false))
        XCTAssertFalse(fence.accepts(beforeBackground, active: false))
        // Resuming does not restore freshness before a new request starts.
        XCTAssertFalse(fence.accepts(beforeBackground, active: true))
        let resumed = try XCTUnwrap(fence.begin(active: true))
        XCTAssertFalse(fence.accepts(beforeBackground, active: true))
        XCTAssertTrue(fence.accepts(resumed, active: true))
        let newer = try XCTUnwrap(fence.begin(active: true))
        XCTAssertFalse(fence.accepts(resumed, active: true))
        XCTAssertTrue(fence.accepts(newer, active: true))
    }

    func testReportedVerdictWireBoundMatchesUnicodeCodePointContract() throws {
        let accepted = [
            "", "  ", String(repeating: "a", count: 120),
            String(repeating: "\u{1F680}", count: 120),
            String(repeating: "e\u{0301}", count: 60)
        ]
        for value in accepted {
            let card = try reviewCard(["verdict": value])
            XCTAssertEqual(card.verdict, value)
            XCTAssertEqual(card.verdict?.unicodeScalars.count, value.unicodeScalars.count)
        }
        XCTAssertNil(try reviewCard().verdict)
        XCTAssertNil(try reviewCard(["verdict": NSNull()]).verdict)
        for value in [
            String(repeating: "a", count: 121),
            String(repeating: "\u{1F680}", count: 121),
            String(repeating: "e\u{0301}", count: 60) + "e",
            String(repeating: " ", count: 121)
        ] {
            XCTAssertThrowsError(try reviewCard(["verdict": value]), "Reject 121 code points before trimming") {
                guard case DecodingError.dataCorrupted(let context) = $0 else {
                    return XCTFail("Expected verdict decoding corruption")
                }
                XCTAssertEqual(context.codingPath.last?.stringValue, "verdict")
            }
        }
        XCTAssertThrowsError(try reviewCard(["verdict": 1]))
    }

    func testNullProdLocRemainsUnknownAndExplicitZeroRemainsZero() throws {
        XCTAssertNil(try reviewCard(["prodLoc": NSNull()]).prodLoc)
        let zero = try reviewCard(["prodLoc": ["added": 0, "deleted": 0]])
        XCTAssertEqual(zero.prodLoc?.added, 0)
        XCTAssertEqual(zero.prodLoc?.deleted, 0)
    }

    func testBlockersPreserveLabelsKindsOrderAndEmptyArray() throws {
        let rows = [
            ["kind": "auth", "label": "Not authorized"],
            ["kind": "hold", "label": "Visual proof required"],
            ["kind": "ci", "label": "iphone-simulator"],
            ["kind": "conflict", "label": "Merge conflict"]
        ]
        let card = try reviewCard(["blockers": rows])
        XCTAssertEqual(card.blockers?.map(\.kind), ["auth", "hold", "ci", "conflict"])
        XCTAssertEqual(card.blockers?.map(\.label),
                       ["Not authorized", "Visual proof required", "iphone-simulator", "Merge conflict"])
        XCTAssertEqual(try reviewCard(["blockers": []]).blockers, [])
        XCTAssertNil(try reviewCard(["blockers": NSNull()]).blockers)
    }
}
