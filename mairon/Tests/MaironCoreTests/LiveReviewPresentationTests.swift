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
}
