import Foundation
import XCTest
@testable import MaironCore

final class ConversationStartupCacheTests: XCTestCase {
    func testColdCacheOnlyMatchesPairedOriginAndCanBeCleared() throws {
        let key = UUID().uuidString
        let defaults = try XCTUnwrap(UserDefaults(suiteName: key))
        defer { defaults.removePersistentDomain(forName: key) }
        let origin = "https://fixture.invalid"
        let pairing = UUID().uuidString
        let scope = try XCTUnwrap(ConversationStartupCache.Scope(origin: origin, pairing: pairing,
                                                                  revision: String(repeating: "a", count: 64)))
        var thread = ThreadStore()
        thread.apply(.init(items: [.init(guid: "cold-a", ts: 1, text: "Cached row")],
                           nextAfter: "v3:1:0000000000000000", epoch: "cache-fixture"), kind: .newest)
        ConversationStartupCache.write(thread, scope: scope, to: defaults)
        let cache = try XCTUnwrap(ConversationStartupCache.read(origin: origin, pairing: pairing, from: defaults))
        XCTAssertEqual(cache.scope, scope)
        XCTAssertEqual(cache.thread.items.map(\.guid), ["cold-a"])
        XCTAssertEqual(cache.thread.after, "v3:1:0000000000000000")
        XCTAssertNil(ConversationStartupCache.read(origin: origin, pairing: nil, from: defaults))
        XCTAssertNil(ConversationStartupCache.read(origin: origin, pairing: UUID().uuidString, from: defaults))
        XCTAssertNil(ConversationStartupCache.read(origin: "https://different.invalid", pairing: pairing, from: defaults))
        ConversationStartupCache.clear(from: defaults)
        XCTAssertNil(ConversationStartupCache.read(origin: origin, pairing: pairing, from: defaults))
    }

    func testScopedPreviewRequiresExactUsableInstinctLaneAndBoundPairing() throws {
        let pairing = UUID().uuidString
        let origin = "https://fixture.invalid"
        let revision = String(repeating: "a", count: 64)
        let body = """
        {"scope":"instinct","lanes":[{"id":"instinct","name":"Instinct","kind":"imessage","online":true,"revision":"\(revision)"}]}
        """
        let lane = try InstinctChatClient.decodeInstinctStartupLane(Data(body.utf8))
        let page = ThreadPage(items: [.init(guid: "preview-first", ts: 1, text: "First scoped row")],
                              nextAfter: "v3:1:0000000000000000", epoch: "fixture")
        let preview = try XCTUnwrap(ConversationStartupCache.preview(origin: origin, pairing: pairing, lane: lane, confirmedLane: lane, page: page))
        XCTAssertEqual(preview.thread.items.map(\.guid), ["preview-first"])
        XCTAssertEqual(preview.thread.after, "v3:1:0000000000000000")
        XCTAssertNil(ConversationStartupCache.preview(origin: origin, pairing: nil, lane: lane, confirmedLane: lane, page: page))
        let rotated = try InstinctChatClient.decodeInstinctStartupLane(Data(body.replacingOccurrences(
            of: revision, with: String(repeating: "b", count: 64)).utf8))
        XCTAssertNil(ConversationStartupCache.preview(origin: origin, pairing: pairing, lane: lane,
                                                      confirmedLane: rotated, page: page))
        let lostCursor = ThreadPage(items: page.items, reset: true, epoch: "fixture")
        XCTAssertNil(ConversationStartupCache.preview(origin: origin, pairing: pairing, lane: lane, confirmedLane: lane, page: lostCursor))
        let stale = ThreadPage(items: page.items, nextAfter: page.nextAfter, stale: true, epoch: "fixture")
        XCTAssertNil(ConversationStartupCache.preview(origin: origin, pairing: pairing, lane: lane, confirmedLane: lane, page: stale))
        for malformed in [
            body.replacingOccurrences(of: "\"scope\":\"instinct\"", with: "\"scope\":\"full\""),
            body.replacingOccurrences(of: "\"id\":\"instinct\"", with: "\"id\":\"other\""),
            body.replacingOccurrences(of: "\"online\":true", with: "\"online\":false"),
            body.replacingOccurrences(of: revision, with: "short"),
            body.replacingOccurrences(of: "\"kind\":\"imessage\"", with: "\"kind\":\"https\""),
            "{\"scope\":\"instinct\",\"lanes\":[]}",
        ] {
            XCTAssertThrowsError(try InstinctChatClient.decodeInstinctStartupLane(Data(malformed.utf8)))
        }
    }

    func testOversizedSnapshotTrimsOldRowsAndDoesNotBlankCache() throws {
        let key = UUID().uuidString
        let defaults = try XCTUnwrap(UserDefaults(suiteName: key))
        defer { defaults.removePersistentDomain(forName: key) }
        let pairing = UUID().uuidString
        let origin = "https://fixture.invalid"
        let scope = try XCTUnwrap(ConversationStartupCache.Scope(origin: origin, pairing: pairing,
                                                                  revision: String(repeating: "a", count: 64)))
        let text = String(repeating: "x", count: 56_000)
        let rows = (1...90).map { ThreadItem(guid: "row-\($0)", ts: $0, text: text) }
        var thread = ThreadStore()
        let cursor = "v3:90:0000000000000000"
        thread.apply(.init(items: rows, nextAfter: cursor, epoch: "fixture"), kind: .newest)
        ConversationStartupCache.write(thread, scope: scope, to: defaults)
        let cached = try XCTUnwrap(ConversationStartupCache.read(origin: origin, pairing: pairing, from: defaults))
        XCTAssertLessThan(cached.thread.items.count, rows.count)
        XCTAssertEqual(cached.thread.items.last?.guid, "row-90")
        XCTAssertEqual(cached.thread.after, cursor)
        XCTAssertNil(cached.thread.before)
        XCTAssertTrue(cached.thread.hasEarlier)
    }

}
