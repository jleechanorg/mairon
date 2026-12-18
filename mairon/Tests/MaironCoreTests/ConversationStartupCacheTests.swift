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
}
