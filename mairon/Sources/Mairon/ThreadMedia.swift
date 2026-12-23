import AVKit
import Foundation
import MaironCore
import SwiftUI

#if os(iOS)
import UIKit
#elseif os(macOS)
import AppKit
#endif

/// Loads private media for one lane and turn. Temporary files are unique to
/// this view instance and are removed when the thread leaves the screen.
struct ThreadMedia: View {
    let lane: String
    var turnID: UUID? = nil
    /// A whole-conversation message GUID; when set, bytes come from the thread media request.
    var itemGUID: String? = nil
    let attachments: [ChatMedia]
    var access: Access = .unavailable

    @MainActor struct Access {
        enum Identity: Hashable { case unavailable, legacy, verified(AttachmentScope), review(LiveReviewSource) }
        let identity: Identity
        let client: @MainActor () -> InstinctChatClient?
        static let unavailable = Self(identity: .unavailable, client: { nil })
        static let legacy = Self(identity: .legacy, client: { InstinctChatClient.paired() })
        static func review(_ source: LiveReviewSource) -> Self {
            Self(identity: .review(source), client: {
                guard let live = InstinctChatClient.paired(), live.origin == source.origin,
                      live.currentReplyPairing == source.pairing else { return nil }
                let defaults = UserDefaults.standard
                guard LiveReviewSource.configured(
                    origin: defaults.string(forKey: "instinctChatOrigin") ?? "",
                    pairing: defaults.string(forKey: "instinctChatPairingNonce") ?? ""
                ) == source else { return nil }
                return live
            })
        }
        var pairing: String? {
            switch identity {
            case .verified(let scope): scope.pairing
            case .review(let source): source.pairing
            default: nil
            }
        }
        @MainActor func isCurrent() -> Bool {
            switch identity {
            case .unavailable: return false
            case .legacy: return true
            case .review: return client() != nil
            case .verified(let scope):
                guard let pairing = scope.pairing, let live = client() else { return false }
                return live.origin == scope.origin && live.currentReplyPairing == pairing
            }
        }
    }

    @State private var states: [String: LoadState] = [:]
    @State private var players: [String: AVPlayer] = [:]
    @State private var retryTasks: [String: Task<Void, Never>] = [:]

    @State private var generation = UUID()
    @State private var renderedIdentity: RequestIdentity?

    private struct RequestIdentity: Hashable {
        let access: Access.Identity
        let lane: String
        let item: String
        let attachments: [String]
    }
    private var requestIdentity: RequestIdentity {
        .init(access: access.identity, lane: lane, item: itemGUID ?? turnID?.uuidString ?? "",
              attachments: attachments.map(\.id))
    }

    @MainActor private func owns(_ identity: RequestIdentity, _ run: UUID) -> Bool {
        !Task.isCancelled && generation == run && renderedIdentity == identity && access.isCurrent()
    }

    private var comparison: (before: ChatMedia, after: ChatMedia)? {
        guard let before = attachments.first(where: { $0.kind == "image" && $0.label == "before" }),
              let after = attachments.first(where: { $0.kind == "image" && $0.label == "after" })
        else { return nil }
        return (before, after)
    }

    private var remainingAttachments: [ChatMedia] {
        guard let comparison else { return attachments }
        return attachments.filter { $0.id != comparison.before.id && $0.id != comparison.after.id }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            if let comparison {
                HStack(alignment: .top, spacing: 10) {
                    attachmentTile(comparison.before)
                        .frame(maxWidth: .infinity)
                    attachmentTile(comparison.after)
                        .frame(maxWidth: .infinity)
                }
            }
            ForEach(remainingAttachments) { attachment in
                attachmentTile(attachment)
            }
        }
        .task(id: requestIdentity) { await loadAttachments() }
        .onDisappear {
            generation = UUID()
            renderedIdentity = nil
            removeTemporaryMedia()
        }
    }

    @ViewBuilder
    private func attachmentTile(_ attachment: ChatMedia) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(attachment.label?.capitalized ?? attachment.kind.capitalized)
                .font(.caption.weight(.semibold))
                .foregroundStyle(.secondary)
            if access.identity == .unavailable || !access.isCurrent() {
                Label("Attachment available after reconnecting", systemImage: "paperclip")
                    .font(.caption).foregroundStyle(.secondary)
                    .accessibilityIdentifier("thread-media-placeholder-\(attachment.id)")
            } else {
              switch renderedIdentity == requestIdentity ? states[attachment.id] : nil {
            case .loading, nil:
                ProgressView()
                    .frame(maxWidth: .infinity, minHeight: 100)
                    .accessibilityLabel("Loading \(attachment.label ?? attachment.kind)")
            case .failed:
                VStack(spacing: 8) {
                    Label("Media could not be loaded", systemImage: "exclamationmark.triangle")
                        .font(.caption)
                    Button("Retry") { retry(attachment) }
                        .buttonStyle(.bordered)
                }
                .frame(maxWidth: .infinity, minHeight: 100)
            case .file(let size, let preview):
                Label(ByteCountFormatter.string(fromByteCount: Int64(size), countStyle: .file), systemImage: "doc")
                if let preview {
                    Text(verbatim: preview).font(.callout.monospaced()).lineLimit(8).textSelection(.enabled)
                }
            case .loaded(let url):
                if attachment.kind == "video", let player = players[attachment.id] {
                    VideoPlayer(player: player)
                        .accessibilityLabel("Received video")
                        .accessibilityIdentifier("thread-video-\(attachment.id)")
                        .frame(maxWidth: .infinity)
                        .frame(height: 260)
                        .clipShape(RoundedRectangle(cornerRadius: 12))
                } else if attachment.kind == "image", let image = image(at: url) {
                    image
                        .resizable()
                        .scaledToFit()
                        .accessibilityLabel("Received image attachment")
                        .accessibilityIdentifier("thread-image-\(attachment.id)")
                        .frame(maxWidth: .infinity)
                        .frame(maxHeight: 300)
                        .clipShape(RoundedRectangle(cornerRadius: 12))
                } else {
                    VStack(spacing: 8) {
                        Label("Media could not be displayed", systemImage: "exclamationmark.triangle")
                            .font(.caption)
                        Button("Retry") { retry(attachment) }
                            .buttonStyle(.bordered)
                    }
                    .frame(maxWidth: .infinity, minHeight: 100)
                }
              }
            }
        }
    }

    @MainActor
    private func loadAttachments() async {
        removeTemporaryMedia()
        generation = UUID()
        renderedIdentity = requestIdentity
        let expected = requestIdentity, run = generation
        guard !attachments.isEmpty, owns(expected, run) else { return }
        guard let client = access.client() else {
            for item in attachments { states[item.id] = .failed }
            return
        }
        for attachment in attachments {
            guard owns(expected, run) else { return }
            states[attachment.id] = .loading
            await load(attachment, client: client, expected: expected, run: run)
        }
    }

    @MainActor
    private func retry(_ attachment: ChatMedia) {
        let expected = requestIdentity, run = generation
        guard owns(expected, run), let client = access.client() else { return }
        removeTemporaryMedia(for: attachment.id)
        states[attachment.id] = .loading
        retryTasks[attachment.id] = Task {
            await load(attachment, client: client, expected: expected, run: run)
            if owns(expected, run) { retryTasks[attachment.id] = nil }
        }
    }

    @MainActor
    private func load(_ attachment: ChatMedia, client: InstinctChatClient, expected: RequestIdentity, run: UUID) async {
        guard owns(expected, run) else { return }
        var temporaryDirectory: URL?
        do {
            guard ["image", "video", "file"].contains(attachment.kind) else {
                throw MediaError.unsupportedType
            }
            let data: Data
            if let itemGUID {
                data = try await client.threadMedia(
                    guid: itemGUID,
                    attachment: ThreadItemAttachment(id: attachment.id, kind: attachment.kind),
                    expectedPairing: access.pairing
                )
            } else if let turnID {
                data = try await client.media(lane: lane, id: turnID, attachment: attachment, expectedPairing: access.pairing)
            } else {
                throw MediaError.unsupportedType
            }
            guard owns(expected, run) else { return }
            guard !data.isEmpty else { throw MediaError.empty }

            if attachment.kind == "file" {
                // Display bounded, inert text. Never open a received file automatically.
                let preview = String(data: data.prefix(4096), encoding: .utf8)
                states[attachment.id] = .file(data.count, preview?.contains("\0") == false ? preview : nil)
                return
            }
            let directory = FileManager.default.temporaryDirectory
                .appending(path: "mairon-thread-\(UUID().uuidString)", directoryHint: .isDirectory)
            temporaryDirectory = directory
            let url = directory.appending(path: attachment.kind == "video" ? "attachment.mp4" : "attachment.img")
            func stage() throws {
                try FileManager.default.createDirectory(
                    at: directory, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700]
                )
                try data.write(to: url, options: .atomic)
                try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: url.path)
            }
            guard owns(expected, run) else { return }
            if let pairing = access.pairing { try client.whilePairingIsCurrent(pairing, stage) }
            else { try stage() }

            if attachment.kind == "image" {
                guard image(at: url) != nil else {
                    try? FileManager.default.removeItem(at: directory)
                    throw MediaError.invalidImage
                }
            } else if attachment.kind == "video" {
                let asset = AVURLAsset(url: url)
                guard try await asset.load(.isPlayable) else {
                    throw MediaError.invalidVideo
                }
                guard owns(expected, run) else {
                    try? FileManager.default.removeItem(at: directory)
                    temporaryDirectory = nil
                    return
                }
                players[attachment.id] = AVPlayer(url: url)
            } else {
                try? FileManager.default.removeItem(at: directory)
                temporaryDirectory = nil
                throw MediaError.unsupportedType
            }
            guard owns(expected, run) else {
                players[attachment.id]?.pause()
                players[attachment.id] = nil
                try? FileManager.default.removeItem(at: directory)
                temporaryDirectory = nil
                return
            }
            states[attachment.id] = .loaded(url)
            temporaryDirectory = nil
        } catch {
            if let temporaryDirectory {
                try? FileManager.default.removeItem(at: temporaryDirectory)
            }
            guard owns(expected, run) else { return }
            states[attachment.id] = .failed
        }
    }

    @MainActor
    private func removeTemporaryMedia(for onlyID: String? = nil) {
        let ids = onlyID.map { [$0] } ?? Array(Set(states.keys).union(players.keys).union(retryTasks.keys))
        for id in ids {
            retryTasks[id]?.cancel()
            retryTasks[id] = nil
            players[id]?.pause()
            players[id] = nil
            if case .loaded(let url) = states[id] {
                try? FileManager.default.removeItem(at: url.deletingLastPathComponent())
            }
            states[id] = nil
        }
    }

    private func image(at url: URL) -> Image? {
        #if os(iOS)
        guard let image = UIImage(contentsOfFile: url.path) else { return nil }
        return Image(uiImage: image)
        #elseif os(macOS)
        guard let image = NSImage(contentsOf: url) else { return nil }
        return Image(nsImage: image)
        #else
        return nil
        #endif
    }
}

private enum LoadState {
    case loading
    case loaded(URL)
    case file(Int, String?)
    case failed
}

private enum MediaError: Error {
    case empty
    case invalidImage
    case invalidVideo
    case unsupportedType
}
