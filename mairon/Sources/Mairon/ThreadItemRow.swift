import MaironCore
import SwiftUI

/// One message of the whole Instinct conversation: typed in Messages, on another device, or sent by Mairon.
struct ThreadItemRow: View {
    let item: ThreadItem
    /// The peer's answer to this Mairon turn is in the thread, so no delivery status applies any more.
    var answered = false
    var quoteLoaded = false
    var showQuote = true
    var onQuote: (String) -> Void = { _ in }
    var onVerifiedReply: (() -> Void)?
    var mediaAccess: ThreadMedia.Access = .unavailable
    /// Supplied only by a verified row-to-review binding; never infer from text.
    var reviewCard: LiveCard? = nil

    var body: some View {
        let content = ThreadReviewRowContent(item: item, boundCard: reviewCard)
        VStack(alignment: item.fromMe ? .trailing : .leading, spacing: 4) {
            if showQuote, let quote = item.replyTo {
                quoteHeader(quote)
            }
            if item.retracted {
                Text("Message unsent").font(.callout.italic()).foregroundStyle(.secondary)
                    .accessibilityIdentifier("thread-retracted-\(item.guid)")
            } else if let text = content.text {
                if item.fromMe {
                    HStack {
                        Spacer(minLength: 40)
                        messageContent(text)
                            .font(.body).foregroundStyle(.white)
                            .padding(.horizontal, 15).padding(.vertical, 10)
                            .background(Color.accentColor, in: RoundedRectangle(cornerRadius: 21, style: .continuous))
                    }
                } else {
                    messageContent(text).font(.body)
                        .padding(.trailing, 36)
                }
            }
            if let card = content.card {
                VStack(alignment: .leading, spacing: 7) {
                    Text("Verified review context").font(.caption.weight(.semibold))
                    CompactLiveReviewCard(card: card)
                    if let url = card.pullRequest {
                        Link("Open pull request", destination: url).font(.caption)
                            .accessibilityIdentifier("inline-review-details-\(item.guid)")
                    }
                    Text("Read-only context · Decisions stay in Work.")
                        .font(.caption).foregroundStyle(.secondary)
                }
                .padding(.trailing, 36)
                .accessibilityIdentifier("inline-review-context-\(item.guid)")
            }
            if !item.attachments.isEmpty && !item.retracted {
                ThreadMedia(
                    lane: "instinct",
                    itemGUID: item.guid,
                    attachments: item.attachments.map { ChatMedia(id: $0.id, kind: $0.kind) },
                    access: mediaAccess
                )
                .frame(maxWidth: 260, alignment: item.fromMe ? .trailing : .leading)
            }
            if !item.reactions.isEmpty && !item.retracted {
                reactionChips
            }
            footer
            if let onVerifiedReply {
                Button(action: onVerifiedReply) {
                    Label("Reply", systemImage: "arrowshape.turn.up.left").font(.caption)
                }
                .buttonStyle(.borderless)
                .accessibilityIdentifier("verified-thread-reply-\(item.guid)")
            }
        }
        .contextMenu {
            if let onVerifiedReply {
                Button(action: onVerifiedReply) { Label("Reply", systemImage: "arrowshape.turn.up.left") }
                    .accessibilityIdentifier("verified-thread-context-reply-\(item.guid)")
            }
        }
        .frame(maxWidth: .infinity, alignment: item.fromMe ? .trailing : .leading)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("thread-item-\(item.guid)")
    }

    @ViewBuilder private func messageContent(_ text: String) -> some View {
        if item.truncated {
            Text(text).textSelection(.enabled)
        } else {
            ChatLinkedMessage(message: text)
        }
    }

    private func quoteHeader(_ quote: ThreadQuote) -> some View {
        let label = Label(quote.excerpt ?? "Earlier message", systemImage: "arrow.turn.up.left")
            .font(.caption).foregroundStyle(.secondary).lineLimit(2)
        return Group {
            if quoteLoaded {
                Button { onQuote(quote.guid) } label: { label }.buttonStyle(.plain)
            } else {
                label
            }
        }
        .accessibilityIdentifier("thread-quote-\(item.guid)")
    }

    private var reactionChips: some View {
        let groups = Dictionary(grouping: item.reactions, by: { Self.symbol($0) })
        return HStack(spacing: 6) {
            ForEach(groups.keys.sorted(), id: \.self) { symbol in
                Text(groups[symbol]!.count > 1 ? "\(symbol) \(groups[symbol]!.count)" : symbol)
                    .font(.caption)
                    .padding(.horizontal, 8).padding(.vertical, 3)
                    .background(.quaternary, in: Capsule())
            }
        }
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("thread-reactions-\(item.guid)")
    }

    @ViewBuilder private var footer: some View {
        if item.origin == "mairon", item.fromMe, !item.retracted, !answered, let state = item.turn?.state {
            switch state {
            case "pending":
                Text(pendingLabel).font(.caption).foregroundStyle(.secondary)
            case "uncertain":
                Text("Delivery uncertain").font(.caption).foregroundStyle(.orange)
            case "failed":
                Text("Not delivered").font(.caption).foregroundStyle(.orange)
            default: EmptyView()
            }
        }
        if item.edited && !item.retracted {
            Text("Edited").font(.caption2).foregroundStyle(.secondary)
        }
        if let caption = item.trackCaption {
            Text(caption).font(.caption2).foregroundStyle(.secondary)
                .accessibilityIdentifier("thread-track-\(item.guid)")
        }
        if item.truncated {
            Text("Long message shortened").font(.caption2).foregroundStyle(.secondary)
        }
    }

    /// Thread timestamps are relay-emitted unix milliseconds. Mac acceptance is
    /// not confirmed delivery, so an hour-old pending turn is reported with its
    /// age instead of a bare "Sent".
    private var pendingLabel: String {
        let ageSeconds = Date().timeIntervalSince1970 - Double(item.ts) / 1000
        guard ageSeconds >= 3600 else { return "Accepted · awaiting reply" }
        return "Accepted · awaiting reply · \(Int(ageSeconds / 3600))h, no reply yet"
    }

    private static func symbol(_ reaction: ThreadReaction) -> String {
        switch reaction.type {
        case "love": return "\u{2764}\u{FE0F}"
        case "like": return "\u{1F44D}"
        case "dislike": return "\u{1F44E}"
        case "laugh": return "\u{1F602}"
        case "emphasis": return "\u{203C}\u{FE0F}"
        case "question": return "\u{2753}"
        default: return reaction.emoji ?? "\u{2022}"
        }
    }
}


/// Shared display-only card. Existing verified review navigation owns proof and decisions.
struct CompactLiveReviewCard: View {
    let card: LiveCard
    var current: Bool = true

    var body: some View {
        let summary = LiveReviewPresentation(card: card, current: current)
        VStack(alignment: .leading, spacing: 7) {
            field("Decision", summary.decision)
            if let verdict = summary.reportedVerdict {
                field("Reported verdict", verdict)
            }
            field("Proof", summary.proof)
            field("Key technical detail", summary.keyDetail)
            field("Prod LOC", summary.prodLOC)
            ForEach(Array(summary.blockers.enumerated()), id: \.offset) { _, blocker in
                Label("\(blocker.kind): \(blocker.label)", systemImage: "exclamationmark.triangle")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.orange)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("compact-review-card-\(card.id)")
    }

    private func field(_ title: String, _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title).font(.caption.weight(.semibold)).foregroundStyle(.secondary)
            Text(value).font(.callout).fixedSize(horizontal: false, vertical: true)
        }
    }
}
