import Foundation
import XCTest
@testable import MaironCore

final class LiveReviewPresentationTests: XCTestCase {
    private func card(_ metadata: [String: Any] = [:]) throws -> LiveCard {
        var payload: [String: Any] = [
            "repository": "example/review", "title": "Review the exact change",
            "head": String(repeating: "a", count: 40),
            "url": "https://github.com/example/review/pull/42",
            "workflow": "Review", "number": 42, "decisions": true,
            "needsDecision": true, "evidence": [String]()
        ]
        for (key, value) in metadata { payload[key] = value }
        let data = try JSONSerialization.data(withJSONObject: payload)
        return try JSONDecoder().decode(LiveCard.self, from: data)
    }

    func testLegacyMetadataIsUnknownNotZeroOrInventedProof() throws {
        let view = LiveReviewPresentation(card: try card())
        XCTAssertEqual(view.decision, "example/review #42\nReview the exact change\nDecision requested")
        XCTAssertNil(view.reportedVerdict)
        XCTAssertEqual(view.prodLOC, "unknown")
        XCTAssertEqual(view.proof, "unknown")
        XCTAssertEqual(view.keyDetail, "unknown")
        XCTAssertTrue(view.blockers.isEmpty)
    }

    func testReportedVerdictIsSeparateFromDecisionAndUnavailableWhenAbsent() throws {
        let missing: [[String: Any]] = [[:], ["verdict": NSNull()], ["verdict": " \n "]]
        for metadata in missing {
            XCTAssertNil(LiveReviewPresentation(card: try card(metadata)).reportedVerdict)
        }
        let reported = LiveReviewPresentation(card: try card([
            "verdict": " APPROVED ", "decisions": false, "needsDecision": true
        ]))
        XCTAssertEqual(reported.reportedVerdict, "APPROVED")
        XCTAssertTrue(reported.decision.hasSuffix("Read only"))
        XCTAssertEqual(reported.proof, "unknown")

        let recorded = LiveReviewPresentation(card: try card([
            "verdict": "WITHHELD", "decision": "approve"
        ]))
        XCTAssertEqual(recorded.reportedVerdict, "WITHHELD")
        XCTAssertTrue(recorded.decision.hasSuffix("approve"))
        XCTAssertEqual(recorded.proof, "unknown")
    }

    func testExplicitZeroAndNullAreDistinct() throws {
        let zero = LiveReviewPresentation(card: try card(["prodLoc": ["added": 0, "deleted": 0]]))
        let nilLOC = LiveReviewPresentation(card: try card(["prodLoc": NSNull()]))
        XCTAssertEqual(zero.prodLOC, "+0 / −0")
        XCTAssertEqual(nilLOC.prodLOC, "unknown")
    }

    func testTechnicalDetailProductionDeltaAndEveryBlockerArePreserved() throws {
        let blockers = [
            ["kind": "auth", "label": "Pairing required"],
            ["kind": "hold", "label": "Visual proof required"],
            ["kind": "ci", "label": "iphone-simulator failed"],
            ["kind": "conflict", "label": "Base changed"]
        ]
        let view = LiveReviewPresentation(card: try card([
            "evidence": ["Synthetic exact-head test receipt"],
            "keyDetail": "Preserves the original reply target", "prodLoc": ["added": 84, "deleted": 12],
            "blockers": blockers
        ]))
        XCTAssertEqual(view.proof, "Evidence supplied · see review details")
        XCTAssertEqual(view.keyDetail, "Preserves the original reply target")
        XCTAssertEqual(view.prodLOC, "+84 / −12")
        XCTAssertEqual(view.blockers.map(\.kind), ["auth", "hold", "ci", "conflict"])
        XCTAssertEqual(view.blockers.map(\.label), blockers.map { $0["label"]! })
    }

    func testBlankEvidenceAndDetailStayUnknownAndReadOnlyStaysReadOnly() throws {
        let view = LiveReviewPresentation(card: try card([
            "decisions": false, "needsDecision": true, "evidence": ["  "], "keyDetail": "\n"
        ]))
        XCTAssertTrue(view.decision.hasSuffix("Read only"))
        XCTAssertEqual(view.proof, "unknown")
        XCTAssertEqual(view.keyDetail, "unknown")
    }

    func testPresentBlankDecisionIsUnavailableNotRequested() throws {
        for blank in ["", " ", "\t\n"] {
            let value = try card(["decision": blank, "needsDecision": true, "decisions": true])
            XCTAssertNotNil(value.decision)
            XCTAssertTrue(LiveReviewPresentation(card: value).decision.hasSuffix("Decision unavailable"))
        }
        let absent: [[String: Any]] = [[:], ["decision": NSNull()]]
        for metadata in absent {
            XCTAssertTrue(LiveReviewPresentation(card: try card(metadata)).decision.hasSuffix("Decision requested"))
        }
        XCTAssertTrue(LiveReviewPresentation(card: try card(["decision": " approve "])).decision.hasSuffix("approve"))
        XCTAssertTrue(LiveReviewPresentation(card: try card(["decision": "\n", "decisions": false])).decision.hasSuffix("Decision unavailable"))
    }

    func testDetailUsesOnlyFreshUniqueExactReviewEvidence() throws {
        let old = try card(["evidence": ["old receipt"], "media": [
            ["lane": "synthetic", "turnID": "12345678-1234-1234-1234-123456789abc",
             "attachments": [["kind": "image", "id": "old-media"]]]
        ]])
        let refreshed = try card(["evidence": ["fresh receipt"], "media": [
            ["lane": "synthetic", "turnID": "12345678-1234-1234-1234-123456789abc",
             "attachments": [["kind": "image", "id": "fresh-media"]]]
        ]])
        let source = LiveReviewSource(origin: "https://example.test", pairing: "pair-a")
        let current = LiveReviewDetailSelection(selected: old, selectedSource: source,
                                                cards: [refreshed], loadedSource: source,
                                                configuredSource: source, fresh: true)
        XCTAssertTrue(current.current)
        XCTAssertEqual(current.card, refreshed)
        XCTAssertEqual(current.evidence, ["fresh receipt"])
        XCTAssertEqual(current.media.flatMap(\.attachments).map(\.id), ["fresh-media"])

        let stale = LiveReviewDetailSelection(selected: old, selectedSource: source,
                                              cards: [refreshed], loadedSource: source,
                                              configuredSource: source, fresh: false)
        XCTAssertFalse(stale.current)
        XCTAssertTrue(stale.evidence.isEmpty)
        XCTAssertTrue(stale.media.isEmpty)
        XCTAssertEqual(stale.card.head, old.head)

        let replacements = try [
            card(["head": String(repeating: "b", count: 40)]),
            card(["workflow": "Different workflow"]),
            card(["number": 43]),
            card(["repository": "other/review"]),
        ]
        for candidates in replacements.map({ [$0] }) + [[], [old, refreshed]] {
            let historical = LiveReviewDetailSelection(selected: old, selectedSource: source,
                                                       cards: candidates, loadedSource: source,
                                                       configuredSource: source, fresh: true)
            XCTAssertFalse(historical.current)
            XCTAssertEqual(historical.card, old)
            XCTAssertTrue(historical.evidence.isEmpty)
            XCTAssertTrue(historical.media.isEmpty)
        }
    }

    func testReviewSourceMismatchRevokesEvenIdenticalCardIdentity() throws {
        let old = try card(["evidence": ["old receipt"]])
        let replacement = try card(["evidence": ["different source receipt"]])
        let source = LiveReviewSource(origin: "https://example.test", pairing: "pair-a")
        let newPair = LiveReviewSource(origin: source.origin, pairing: "pair-b")
        let newOrigin = LiveReviewSource(origin: "https://other.test", pairing: source.pairing)
        let legacy = LiveReviewSource(origin: source.origin, pairing: nil)
        let changed: [LiveReviewSource?] = [newPair, newOrigin, legacy, nil]
        for other in changed {
            for (loaded, configured) in [(other, other), (source, other), (other, source)] {
                let selection = LiveReviewDetailSelection(selected: old, selectedSource: source,
                                                          cards: [replacement], loadedSource: loaded,
                                                          configuredSource: configured, fresh: true)
                XCTAssertFalse(selection.current)
                XCTAssertEqual(selection.card, old)
                XCTAssertTrue(selection.evidence.isEmpty)
                XCTAssertTrue(selection.media.isEmpty)
            }
        }
        let freshLegacy = LiveReviewDetailSelection(selected: old, selectedSource: legacy,
                                                    cards: [replacement], loadedSource: legacy,
                                                    configuredSource: legacy, fresh: true)
        XCTAssertTrue(freshLegacy.current)
        XCTAssertEqual(freshLegacy.evidence, ["different source receipt"])
        let unbound = LiveReviewDetailSelection(selected: old, selectedSource: nil,
                                               cards: [replacement], loadedSource: nil,
                                               configuredSource: nil, fresh: true)
        XCTAssertFalse(unbound.current)
        XCTAssertTrue(unbound.evidence.isEmpty)
    }

    func testMediaDescriptorChangesEvenWithSameLocatorIDs() throws {
        func group(kind: String, label: String) throws -> ReviewMedia {
            let value = try card(["media": [
                ["lane": "synthetic", "turnID": "12345678-1234-1234-1234-123456789abc",
                 "attachments": [["kind": kind, "id": "same-media-id", "label": label]]]
            ]])
            return try XCTUnwrap(value.media?.first)
        }
        let original = try group(kind: "image", label: "before")
        let changedLabel = try group(kind: "image", label: "after")
        let changedKind = try group(kind: "video", label: "before")
        XCTAssertEqual(original.attachments.map(\.id), changedLabel.attachments.map(\.id))
        XCTAssertEqual(original.attachments.map(\.id), changedKind.attachments.map(\.id))
        XCTAssertEqual(Set([original, changedLabel, changedKind]).count, 3)
    }
}
