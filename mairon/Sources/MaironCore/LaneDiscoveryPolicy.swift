public enum LaneDiscoveryResult: Equatable, Sendable {
    case notChecked, unpaired, verified, failed

    public func forLane(refusedSend: Bool) -> Self {
        self == .verified && refusedSend ? .failed : self
    }
}

public enum LaneDiscoveryPresentation: Equatable, Sendable {
    case checking, stale, offline, available, noSelection

    public static func resolve(result: LaneDiscoveryResult, refreshing: Bool,
                               selectedOnline: Bool?) -> Self {
        if result == .unpaired { return .noSelection }
        if refreshing && (result != .verified || selectedOnline != true) { return .checking }
        switch result {
        case .notChecked: return .checking
        case .failed: return .stale
        case .verified:
            guard let selectedOnline else { return .noSelection }
            return selectedOnline ? .available : .offline
        case .unpaired: return .noSelection
        }
    }

    public static func shouldRetry(result: LaneDiscoveryResult, refreshing: Bool,
                                   foreground: Bool, selectedOnline: Bool?,
                                   hasQueuedMessage: Bool) -> Bool {
        guard !refreshing, result != .unpaired else { return false }
        if hasQueuedMessage { return true } // Preserve the existing outbox retry path.
        guard foreground else { return false }
        return result == .failed || result == .notChecked || (result == .verified && selectedOnline == false)
    }
}

public enum LaneQueueCopy {
    public static let waiting = "Queued · waiting to reconnect"
    public static let notSent = "Nothing was sent. Mairon will check the connection again."

    public static func renderedNote(_ saved: String?, recipient: String) -> String {
        guard let saved else { return "Queued for \(recipient)" }
        // Old app versions stored capability assertions on individual drafts.
        // Preserve those drafts on disk, but do not render an old claim as live status.
        if saved.hasPrefix("Queued · "), saved.hasSuffix(" is offline") { return waiting }
        return saved
    }
}

public struct LaneSendRefusalFence: Sendable {
    public private(set) var stamp: UInt64 = 0
    private var pending: [String: UInt64] = [:]

    public init() {}

    public mutating func refuse(_ lane: String) {
        stamp &+= 1
        pending[lane] = stamp
    }

    public mutating func acceptDiscovery(startedAt: UInt64) {
        pending = pending.filter { $0.value > startedAt }
    }

    public func contains(_ lane: String) -> Bool { pending[lane] != nil }
}
