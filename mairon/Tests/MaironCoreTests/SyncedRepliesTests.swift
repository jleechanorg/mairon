import Foundation
import XCTest
@testable import MaironCore

final class SyncedRepliesTests: XCTestCase {
    let a = "00000000-0000-4000-8000-000000000001"
    let b = "00000000-0000-4000-8000-000000000002"
    let c = "00000000-0000-4000-8000-000000000003"
    let d = "00000000-0000-4000-8000-000000000004"
    let epoch = String(repeating: "e", count: 64)
    let revision = String(repeating: "a", count: 64)
    let binding = String(repeating: "b", count: 64)
    func seal(_ value: String) -> String { String(repeating: value, count: 64) }

    func lane(pair: String? = nil, extra: [String: Any] = [:], scopePatch: [String: Any] = [:]) throws -> ChatLane {
        let descriptor: [String: Any] = ["contract": "scope-receipts-v1", "lane": "instinct", "account": seal("c"),
                                          "conversation": seal("d"), "pairingGeneration": pair ?? seal("f"),
                                          "epoch": epoch, "revision": revision, "provenanceBinding": binding]
        let wire: [String: Any] = ["id": "instinct", "name": "Messages", "kind": "imessage", "online": true,
                                    "threaded_replies": true, "revision": revision,
                                    "transcript_scope": descriptor.merging(scopePatch) { _, latest in latest }]
        return try JSONDecoder().decode(ChatLane.self, from: JSONSerialization.data(withJSONObject: wire.merging(extra) { _, latest in latest }))
    }

    var rows: [ThreadItem] {
        [(a, "fixture-a", "same parent"), (b, "fixture-b", "same parent"), (c, "fixture-c", "child"), (d, "fixture-d", "deeper")]
            .enumerated().map { index, entry in
                ThreadItem(guid: entry.1, ts: 1000 + index, fromMe: true, text: entry.2, origin: "mairon", turn: .init(id: entry.0, state: "pending"))
            }
    }

    func wire(duplicate: Bool = false, cycle: Bool = false, overrides: [String: Any] = [:]) throws -> Data {
        var claims = [(a, "fixture-a", "0"), (b, "fixture-b", "1"), (c, "fixture-c", "2"), (d, "fixture-d", "3")]
            .map { ["logical_id": $0.0, "canonical_guid": $0.1, "direction": "out", "receipt": seal($0.2)] }
        if duplicate { claims.append(["logical_id": a, "canonical_guid": "fixture-b", "direction": "out", "receipt": seal("4")]) }
        var edges = [["child_id": c, "parent_id": b, "parent_kind": "message_id"],
                     ["child_id": d, "parent_id": c, "parent_kind": "message_id"]]
        if cycle { edges.append(["child_id": b, "parent_id": d, "parent_kind": "message_id"]) }
        let wire: [String: Any] = ["stale": false, "reset": false, "epoch": epoch,
                                    "items": try JSONSerialization.jsonObject(with: JSONEncoder().encode(rows)),
                                    "app_reply_links": ["revision": revision, "edges": edges],
                                    "transcript_proof": ["contract": "scope-receipts-v1", "scope": ["binding": binding,
                                         "destination": "instinct", "epoch": epoch], "same_row_receipts": claims]]
        return try JSONSerialization.data(withJSONObject: wire.merging(overrides) { _, latest in latest })
    }

    private func receipt(_ data: Data, _ request: SyncedReplyRequest) throws -> VerifiedSyncedReplyPage? {
        try VerifiedSyncedReplyPage.decodeAuthenticated(data, page: InstinctChatClient.decodeThread(data), requested: request)
    }

    private func session(_ lane: ChatLane) -> SyncedReplySession {
        var session = SyncedReplySession()
        session.bind(scope: lane.verifiedReplyScope, pairing: "fixture-pairing")
        acceptTimeline(&session, ThreadPage(items: rows, epoch: epoch), .newest)
        return session
    }

    private func acceptTimeline(_ state: inout SyncedReplySession, _ page: ThreadPage, _ kind: ThreadPageKind) {
        if let request = state.captureTimeline(kind) { state.acceptTimeline(page, requested: request) }
    }

    private func project(_ state: SyncedReplySession, withdrawal: Set<String> = []) -> SyncedReplyProjection {
        state.projection(rows: rows, withdrawn: withdrawal, currentScope: try? lane().verifiedReplyScope,
                         currentPairing: "fixture-pairing")
    }

    func testIncomingRelayAnswerUsesExactReceiptNotGenericExternalText() throws {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
        let bytes = try Data(contentsOf: root.appendingPathComponent("fixtures/synced-reply-incoming.json"))
        let fixture = try XCTUnwrap(JSONSerialization.jsonObject(with: bytes) as? [String: Any])
        func data(_ key: String) throws -> Data { try JSONSerialization.data(withJSONObject: XCTUnwrap(fixture[key])) }
        let lane = try XCTUnwrap(InstinctChatClient.decodeLanes(data("lanes")).first { $0.id == "instinct" })
        let legacy = try InstinctChatClient.decodeThread(data("legacy"))
        var state = SyncedReplySession()
        state.bind(scope: lane.verifiedReplyScope, pairing: "fixture-pairing")
        acceptTimeline(&state, legacy, .newest)
        let pending = try XCTUnwrap(state.requestNewest())
        state.accept(try receipt(data("verified"), pending), requested: pending)
        let result = state.projection(rows: legacy.items, currentScope: lane.verifiedReplyScope, currentPairing: "fixture-pairing")
        XCTAssertTrue(result.canOpenDraft(for: "fixture-answer-b"))
        XCTAssertFalse(result.canOpenDraft(for: "fixture-generic-incoming"))
        XCTAssertTrue(result.descendants(of: "fixture-answer-a").isEmpty)
        XCTAssertEqual(result.descendants(of: "fixture-answer-b").map(\.row.guid), ["fixture-child"])
        XCTAssertEqual(result.quoteOwner(for: "fixture-child"), "fixture-answer-b")
        XCTAssertNil(result.quoteOwner(for: "fixture-generic-incoming"))
        XCTAssertNil(state.projection(rows: legacy.items, withdrawn: ["fixture-child"],
                                      currentScope: lane.verifiedReplyScope, currentPairing: "fixture-pairing")
            .quoteOwner(for: "fixture-child"))
        let noProof = try XCTUnwrap(state.requestNewest())
        state.accept(try receipt(data("legacy"), noProof), requested: noProof)
        let denied = state.projection(rows: legacy.items, currentScope: lane.verifiedReplyScope, currentPairing: "fixture-pairing")
        XCTAssertFalse(denied.canOpenDraft(for: "fixture-answer-b"))
        XCTAssertEqual(denied.topLevel, legacy.items)
        XCTAssertNil(denied.quoteOwner(for: "fixture-child"))
    }

    func testAfterPageCannotRearmDeniedOrRotatedTimeline() throws {
        let live = try lane()
        var state = session(live)
        let page = ThreadPage(items: rows, epoch: epoch)
        for fault in [ThreadPage(items: [], stale: true, epoch: epoch), ThreadPage(items: [], reset: true, epoch: epoch)] {
            let delayedBeforeFault = try XCTUnwrap(state.captureTimeline(.newest))
            acceptTimeline(&state, fault, .after)
            acceptTimeline(&state, page, .after)
            state.acceptTimeline(page, requested: delayedBeforeFault)
            XCTAssertTrue(state.requiresNewestTimeline)
            XCTAssertNil(state.requestNewest())
            acceptTimeline(&state, page, .newest)
            XCTAssertNotNil(state.requestNewest())
        }
        let delayedBeforeRotation = try XCTUnwrap(state.captureTimeline(.newest))
        state.bind(scope: try lane(pair: seal("0")).verifiedReplyScope, pairing: "different-pairing")
        acceptTimeline(&state, page, .after)
        state.acceptTimeline(page, requested: delayedBeforeRotation)
        XCTAssertNil(state.requestNewest())
        acceptTimeline(&state, page, .newest)
        XCTAssertNotNil(state.requestNewest())
        state.rejectTimeline(requested: delayedBeforeRotation)
        XCTAssertFalse(state.requiresNewestTimeline)
    }

    func testHeldOldCleanAndFaultResultsCannotMutateTimelineAfterBindingRotation() throws {
        let old = try XCTUnwrap(lane().verifiedReplyScope)
        let rotated = try XCTUnwrap(lane(scopePatch: ["provenanceBinding": seal("9")]).verifiedReplyScope)
        let samePairing = "fixture-pairing"
        var state = session(try lane())
        var timeline = ThreadStore()
        let retained = ThreadPage(items: rows, nextAfter: "v3:10:0000000000000000", epoch: epoch)
        timeline.apply(retained, kind: .newest)
        let preRotation = try XCTUnwrap(state.captureTimeline(.after))

        // A new descriptor can already be visible even before the UI rebinds the session.
        XCTAssertFalse(state.permitsTimelineSideEffects(preRotation, currentScope: rotated, currentPairing: samePairing))
        state.bind(scope: rotated, pairing: samePairing)
        let baseline = timeline
        let foreign = ThreadItem(guid: "late-old-clean", ts: 9000, text: "Older binding must stay out")
        let held = [ThreadPage(items: [foreign], nextAfter: "v3:99:0000000000000000", epoch: epoch),
                    ThreadPage(items: [foreign], stale: true, epoch: epoch),
                    ThreadPage(items: [foreign], reset: true, epoch: epoch)]
        func applyResult(_ page: ThreadPage, request: SyncedTimelineRead, state: inout SyncedReplySession, store: inout ThreadStore) {
            guard state.permitsTimelineSideEffects(request, currentScope: rotated, currentPairing: samePairing) else { return }
            if page.stale || page.reset { store.invalidateCursors() }
            else { store.apply(page, kind: .after) }
            state.acceptTimeline(page, requested: request)
        }
        // Release an old clean reply before recovery. It may not change rows or cursors or re-arm proof.
        applyResult(held[0], request: preRotation, state: &state, store: &timeline)
        XCTAssertTrue(state.requiresNewestTimeline)
        XCTAssertEqual(timeline, baseline)

        // Accept a clean newest for the new binding, then release both an old stale and an old reset.
        acceptTimeline(&state, retained, .newest)
        XCTAssertFalse(state.requiresNewestTimeline)
        for fault in held.dropFirst() { applyResult(fault, request: preRotation, state: &state, store: &timeline) }
        if state.permitsTimelineSideEffects(preRotation, currentScope: rotated, currentPairing: samePairing) {
            // Same result gate covers a delayed HTTP failure or invalid-cursor exception.
            state.rejectTimeline(requested: preRotation)
            timeline.invalidateCursors()
        }
        XCTAssertFalse(state.requiresNewestTimeline)
        XCTAssertEqual(timeline, baseline)
        XCTAssertNotNil(state.requestNewest())
    }

    func testScopeAdvertisedOnlyOnValidLiveLaneAndNeverCached() throws {
        let live = try lane()
        XCTAssertNotNil(live.verifiedReplyScope)
        XCTAssertNil(try lane(extra: ["online": false]).verifiedReplyScope)
        XCTAssertNil(try lane(extra: ["id": "other"]).verifiedReplyScope)
        XCTAssertNil(try lane(extra: ["revision": seal("1")]).verifiedReplyScope)
        XCTAssertNil(try lane(scopePatch: ["account": "invalid"]).verifiedReplyScope)
        XCTAssertNil(try lane(extra: ["transcript_scope": "invalid"]).verifiedReplyScope)
        let cached = try JSONEncoder().encode(live)
        XCTAssertNil(try JSONDecoder().decode(ChatLane.self, from: cached).verifiedReplyScope)
        let req = try XCTUnwrap(session(live).requestNewestCopy())
        let client = InstinctChatClient(endpoint: try XCTUnwrap(URL(string: "https://localhost")))
        let request = try client.verifiedNewestRequest(req)
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: XCTUnwrap(request.httpBody)) as? [String: Any])
        XCTAssertEqual(Set(body.keys), ["op", "lane", "limit", "transcript_contract"])
        XCTAssertEqual(body["transcript_contract"] as? String, "scope-receipts-v1")
        XCTAssertEqual(request.value(forHTTPHeaderField: "Cache-Control"), "no-store")
    }

    func testDuplicateTextExactIdentityAndNestedDescendantsOnFreshRead() throws {
        var state = session(try lane())
        let request = try XCTUnwrap(state.requestNewest())
        state.accept(try receipt(wire(), request), requested: request)
        let projection = project(state)
        XCTAssertEqual(projection.topLevel.map(\.guid), ["fixture-a", "fixture-b"])
        XCTAssertTrue(projection.canOpenDraft(for: "fixture-b"))
        XCTAssertFalse(state.projection(rows: rows, currentScope: try lane(pair: seal("0")).verifiedReplyScope,
                                        currentPairing: "fixture-pairing").canOpenDraft(for: "fixture-b"))
        XCTAssertTrue(projection.descendants(of: "fixture-a").isEmpty)
        XCTAssertEqual(projection.descendants(of: "fixture-b").map(\.row.guid), ["fixture-c", "fixture-d"])
        XCTAssertEqual(projection.descendants(of: "fixture-b").map(\.depth), [1, 2])
        XCTAssertFalse(project(state, withdrawal: ["fixture-b"]).canOpenDraft(for: "fixture-b"))
    }

    func testNoProofAmbiguousProofCycleAndWrongBindingFailClosed() throws {
        var state = session(try lane())
        var pending = try XCTUnwrap(state.requestNewest())
        state.accept(try receipt(wire(duplicate: true), pending), requested: pending)
        XCTAssertFalse(project(state).canOpenDraft(for: "fixture-b"))
        XCTAssertTrue(project(state).descendants(of: "fixture-b").isEmpty)
        pending = try XCTUnwrap(state.requestNewest())
        state.accept(try receipt(wire(cycle: true), pending), requested: pending)
        XCTAssertEqual(project(state).topLevel, rows)
        for patch: [String: Any] in [["transcript_proof": NSNull()], ["stale": NSNull()], ["reset": true],
                                    ["transcript_proof": ["contract": "scope-receipts-v1", "scope": ["binding": seal("9"), "destination": "instinct", "epoch": epoch], "same_row_receipts": []]]] {
            pending = try XCTUnwrap(state.requestNewest())
            let proof = try receipt(wire(overrides: patch), pending)
            XCTAssertNil(proof)
            state.accept(proof, requested: pending)
            XCTAssertEqual(project(state).topLevel, rows)
        }
    }

    func testSameScopeRefreshPreservesProofButFaultOrRotationRejectsDelayedProof() throws {
        let live = try lane()
        var state = session(live)
        let first = try XCTUnwrap(state.requestNewest())
        state.accept(try receipt(wire(), first), requested: first)
        state.bind(scope: try lane().verifiedReplyScope, pairing: "fixture-pairing")
        XCTAssertTrue(project(state).canOpenDraft(for: "fixture-b"))
        for (stale, reset) in [(true, false), (false, true)] {
            let old = try XCTUnwrap(state.requestNewest())
            acceptTimeline(&state, ThreadPage(items: [], stale: stale, reset: reset, epoch: epoch), .after)
            XCTAssertNil(state.requestNewest())
            state.accept(try receipt(wire(), old), requested: old)
            XCTAssertEqual(project(state).topLevel, rows)
            acceptTimeline(&state, ThreadPage(items: rows, epoch: epoch), .newest)
            XCTAssertFalse(project(state).canOpenDraft(for: "fixture-b"))
            let next = try XCTUnwrap(state.requestNewest())
            state.accept(try receipt(wire(), old), requested: next)
            XCTAssertFalse(project(state).canOpenDraft(for: "fixture-b"))
            let fresh = try XCTUnwrap(state.requestNewest())
            state.accept(try receipt(wire(), fresh), requested: fresh)
            XCTAssertTrue(project(state).canOpenDraft(for: "fixture-b"))
        }
        let ending = try XCTUnwrap(state.requestNewest())
        state.bind(scope: try lane(pair: seal("0")).verifiedReplyScope, pairing: "fixture-pairing")
        state.accept(try receipt(wire(), ending), requested: ending)
        XCTAssertNil(state.requestNewest())
        XCTAssertEqual(project(state).topLevel, rows)
    }
}

private extension SyncedReplySession {
    func requestNewestCopy() -> SyncedReplyRequest? { var copy = self; return copy.requestNewest() }
}
