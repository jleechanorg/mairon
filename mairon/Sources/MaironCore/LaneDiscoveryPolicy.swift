public enum LaneDiscoveryResult: Equatable, Sendable {
    case notChecked, unpaired, verified, failed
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
