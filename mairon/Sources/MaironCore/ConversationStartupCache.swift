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
                  let revision, revision.utf8.count == 64,
                  revision.utf8.allSatisfy({ (48...57).contains($0) || (97...102).contains($0) }) else { return nil }
            self.origin = origin
            self.pairing = nonce
            self.revision = revision
        }
    }

    public let scope: Scope
    public let thread: ThreadStore

    public static func read(origin: String, pairing: String?, from defaults: UserDefaults = .standard) -> Self? {
        guard let pairing, let nonce = UUID(uuidString: pairing),
              let data = defaults.data(forKey: key), data.count <= maxBytes,
              let cache = try? JSONDecoder().decode(Self.self, from: data),
              cache.scope.origin == origin, cache.scope.pairing == nonce, !cache.thread.items.isEmpty else { return nil }
        return cache
    }

    public static func write(_ thread: ThreadStore, scope: Scope, to defaults: UserDefaults = .standard) {
        guard !thread.items.isEmpty,
              let data = try? JSONEncoder().encode(Self(scope: scope, thread: thread.persisted())),
              data.count <= maxBytes else { clear(from: defaults); return }
        defaults.set(data, forKey: key)
    }

    public static func clear(from defaults: UserDefaults = .standard) { defaults.removeObject(forKey: key) }
}
