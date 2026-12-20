import Foundation

/// A single bounded read-only snapshot, bound to the last verified iOS conversation.
public struct ConversationStartupCache: Codable, Equatable, Sendable {
    private static let key = "mairon.ios.conversationStartup.v1"
    private static let maxBytes = 4 * 1024 * 1024

    public struct Scope: Codable, Equatable, Sendable {
        public let origin: String
        public let pairing: UUID
        public let revision: String

        public init?(origin: String, pairing: String?, revision: String?) {
            guard !origin.isEmpty, let pairing, let nonce = UUID(uuidString: pairing),
                  let revision, Self.validRevision(revision) else { return nil }
            self.origin = origin
            self.pairing = nonce
            self.revision = revision
        }

        static func validRevision(_ revision: String) -> Bool {
            revision.utf8.count == 64 && revision.utf8.allSatisfy { (48...57).contains($0) || (97...102).contains($0) }
        }
    }

    public let scope: Scope
    public let thread: ThreadStore

    /// A first read-only page on the paired connection; never grants mutable or reply authority.
    static func preview(origin: String, pairing: String?, lane: ChatLane, confirmedLane: ChatLane,
                        page: ThreadPage) -> Self? {
        guard lane.id == "instinct", lane.kind == "imessage", lane.online,
              confirmedLane.id == lane.id, confirmedLane.kind == lane.kind, confirmedLane.online,
              confirmedLane.revision == lane.revision, confirmedLane.verifiedReplyScope == lane.verifiedReplyScope,
              confirmedLane.verifiedReplyScope.map({ $0.epoch == page.epoch }) ?? true,
              let scope = Scope(origin: origin, pairing: pairing, revision: lane.revision),
              !page.stale, !page.reset, !page.hasMore, page.nextAfter != nil, !page.items.isEmpty else { return nil }
        var thread = ThreadStore()
        thread.apply(page, kind: .newest)
        return Self(scope: scope, thread: thread)
    }

    public static func read(origin: String, pairing: String?, from defaults: UserDefaults = .standard) -> Self? {
        guard let pairing, let nonce = UUID(uuidString: pairing),
              let data = defaults.data(forKey: key), data.count <= maxBytes,
              let cache = try? JSONDecoder().decode(Self.self, from: data),
              cache.scope.origin == origin, cache.scope.pairing == nonce, !cache.thread.isEmpty else { return nil }
        return cache
    }

    public static func write(_ thread: ThreadStore, scope: Scope, to defaults: UserDefaults = .standard) {
        guard !thread.isEmpty else { clear(from: defaults); return }
        let encoder = JSONEncoder()
        var limit = ThreadStore.persistedLimit
        while limit >= 1 {
            if let data = try? encoder.encode(Self(scope: scope, thread: thread.persisted(limit: limit))),
               data.count <= maxBytes {
                defaults.set(data, forKey: key)
                return
            }
            limit /= 2
        }
        // Preserve a last known good snapshot on a storage/size failure, but not an old revision.
        if read(origin: scope.origin, pairing: scope.pairing.uuidString, from: defaults)?.scope != scope {
            clear(from: defaults)
        }
    }

    public static func clear(from defaults: UserDefaults = .standard) { defaults.removeObject(forKey: key) }
}
