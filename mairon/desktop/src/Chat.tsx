import { decodeCompleteLanes, decodeInstinctBootstrap, LaneDiscoveryFlight, INSTINCT_BOOTSTRAP_DEADLINE_MS,
  LANE_DISCOVERY_DEADLINE_MS, type Lane } from "./laneDiscovery";
import {
  Clock3,
  FilePlus2,
  Image as ImageIcon,
  LoaderCircle,
  Paperclip,
  RefreshCw,
  Reply,
  Send,
  ShieldAlert,
  Video,
  X,
} from "lucide-react";
import {
  forwardRef,
  useCallback,
  useEffect,
  useImperativeHandle,
  useMemo,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import type { ChangeEvent } from "react";
import { chat, chatText, media } from "./api";
import { BrowserShortcuts } from "./BrowserShortcuts";
import { ChatLinkText } from "./ChatLinkText";
import { ImagePreview, ThreadMessages } from "./ThreadMessages";
import { projectReadback, readVerifiedReplyPage } from "./syncedReplyReadback";
import type { NegotiatedReadback, VerifiedReplyPage } from "./syncedReplyReadback";
import { ReviewLinkSession, prepareThreadPage, reviewCardFor, type ReviewBindings, type ReviewRequest } from "./reviewLinkSession";
import {
  deliveryCause,
  ChatReplyTarget,
  ChatMedia,
  ChatTurn,
  LaneDraft,
  ReplyQuote,
  ThreadMode,
  ThreadItem,
  ThreadState,
  blockedExternalReplyTarget,
  clearThread,
  emptyThread,
  externalTargetsAvailable,
  failedDeliveryState,
  loadComposer,
  loadThread,
  loadTurns,
  mergeTurn,
  saveComposer,
  saveThread,
  saveTurns,
  shouldPollTurn,
  turnDeliveryLabel,
  threadList,
  uncoveredTurns,
  withoutTurn,
} from "./chatState";
import "./chat.css";
import {AppConversation} from "./AppConversation";

type TurnResponse = {
  id: string;
  lane?: string;
  text: string;
  reply?: string | null;
  state: "pending" | "replied" | "uncertain" | "failed";
  delivery_failure?: unknown;
  media?: ChatMedia[];
  message_id?: string;
  reply_id?: string;
  reply_to?: ChatReplyTarget;
  verification?: unknown;
};
type AttachmentInput = { kind: string; name: string; data: string };
type DeliveryError = Error & { notSent?: boolean };
type Upload = { file: File; preview?: string };
type FilePreview = { mime: string; size: number; text: string | null; truncated: boolean };

const ATTACHMENT_LIMIT = 32 * 1024 * 1024;
const ATTACHMENT_COUNT_LIMIT = 20;

function attachmentLimit(lane?: Lane): number {
  if (!lane?.attachments) return 0;
  const limit = lane.max_attachments;
  return lane.multiple_attachments === true && typeof limit === "number" &&
    Number.isSafeInteger(limit) && limit > 0 ? Math.min(limit, ATTACHMENT_COUNT_LIMIT) : 1;
}

function countNotice(limit: number): string {
  return limit === 1 ? "This destination supports one attachment per message." :
    `A message can contain at most ${limit} attachments.`;
}
const TEXT_PREVIEW_LIMIT = 12_000;
const POLL_MIN = 500;
const POLL_MAX = 30000;
const POLL_ERROR_MIN = 2000;
const THREAD_LANE = "instinct";
const THREAD_STALE_MS = 60_000;
function laneReviewRoute(entry?: Lane): string {
  const scope = entry?.transcript_scope;
  return JSON.stringify([entry?.revision, entry?.online, entry?.threaded_replies, scope?.contract,
    scope?.lane, scope?.account, scope?.conversation, scope?.epoch, scope?.revision,
    scope?.pairingGeneration, scope?.provenanceBinding]);
}

function pause(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const timer = window.setTimeout(resolve, ms);
    signal.addEventListener(
      "abort",
      () => {
        window.clearTimeout(timer);
        resolve();
      },
      { once: true },
    );
  });
}

type Children = {
  children?: React.ReactNode;
  className?: string;
  accessibilityLabel?: string;
  "data-testid"?: string;
  role?: string;
};
type PressableProps = Children & {
  onPress?: () => void;
  disabled?: boolean;
  accessibilityLabel?: string;
  accessibilityRole?: string;
  accessibilityState?: { selected?: boolean };
};

function View({ children, className, accessibilityLabel, "data-testid": testID, role }: Children) {
  return (
    <div className={className} aria-label={accessibilityLabel} data-testid={testID} role={role}>
      {children}
    </div>
  );
}

function Text({
  children,
  className,
  numberOfLines,
  "data-testid": testID,
  role,
}: Children & { numberOfLines?: number }) {
  const style = numberOfLines
    ? ({
        display: "-webkit-box",
        overflow: "hidden",
        WebkitBoxOrient: "vertical",
        WebkitLineClamp: numberOfLines,
      } as React.CSSProperties)
    : undefined;
  return (
    <span className={className} style={style} data-testid={testID} role={role}>
      {children}
    </span>
  );
}

function Pressable(props: PressableProps) {
  return (
    <button
      type="button"
      className={props.className}
      onClick={props.onPress}
      disabled={props.disabled}
      aria-label={props.accessibilityLabel}
      role={props.accessibilityRole}
      aria-selected={props.accessibilityState?.selected}
      data-testid={props["data-testid"]}
    >
      {props.children}
    </button>
  );
}

function Image({
  source,
  className,
  accessibilityLabel,
}: {
  source: { uri: string };
  className?: string;
  accessibilityLabel?: string;
}) {
  return (
    <img
      src={source.uri}
      className={className}
      alt={accessibilityLabel ?? ""}
    />
  );
}

type ScrollHandle = { scrollToEnd: (options?: { animated?: boolean }) => void };
const ScrollView = forwardRef<
  ScrollHandle,
  Children & { contentContainerClassName?: string }
>(({ children, className, contentContainerClassName }, ref) => {
  const node = useRef<HTMLDivElement>(null);
  useImperativeHandle(ref, () => ({
    scrollToEnd: (options) =>
      node.current?.scrollTo({
        top: node.current.scrollHeight,
        behavior: options?.animated ? "smooth" : "auto",
      }),
  }));
  return (
    <div ref={node} className={className}>
      <div className={contentContainerClassName}>{children}</div>
    </div>
  );
});

function TextInput(props: {
  className?: string;
  value: string;
  onChangeText: (value: string) => void;
  onSubmitEditing?: () => void;
  placeholder?: string;
  multiline?: boolean;
  maxLength?: number;
  accessibilityLabel?: string;
}) {
  return (
    <textarea
      className={props.className}
      value={props.value}
      onChange={(event) => props.onChangeText(event.currentTarget.value)}
      onKeyDown={(event) => {
        if (
          event.key === "Enter" &&
          !event.shiftKey &&
          !event.nativeEvent.isComposing
        ) {
          event.preventDefault();
          props.onSubmitEditing?.();
        }
      }}
      placeholder={props.placeholder}
      maxLength={props.maxLength}
      aria-label={props.accessibilityLabel}
      rows={1}
    />
  );
}

function newId(): string {
  return (
    globalThis.crypto?.randomUUID?.() ??
    Date.now().toString(16) +
      "-" +
      Math.random().toString(16).slice(2, 10) +
      "-4000-8000-" +
      Math.random().toString(16).slice(2, 14)
  );
}

function fileAsBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error("Could not read this file."));
    reader.onload = () => {
      if (typeof reader.result !== "string")
        return reject(new Error("Could not read this file."));
      const value = reader.result.split(",", 2)[1];
      if (!value) return reject(new Error("Could not encode this file."));
      resolve(value);
    };
    reader.readAsDataURL(file);
  });
}

function attachmentKind(file: File): string {
  if (file.type.startsWith("image/")) return "image";
  if (file.type.startsWith("video/")) return "video";
  if (file.type) return "file";
  const extension = file.name.split(".").pop()?.toLowerCase();
  if (["png", "jpg", "jpeg", "gif", "webp", "heic"].includes(extension ?? ""))
    return "image";
  if (["mp4", "mov", "webm"].includes(extension ?? "")) return "video";
  return "file";
}

async function inspectTextFile(blob: Blob): Promise<{ text: string | null; truncated: boolean }> {
  if (blob.type.toLowerCase() !== "application/octet-stream")
    return { text: null, truncated: false };
  try {
    const decoded = new TextDecoder("utf-8", { fatal: true }).decode(
      await blob.arrayBuffer(),
    );
    if (/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/.test(decoded))
      return { text: null, truncated: false };
    return {
      text: decoded.slice(0, TEXT_PREVIEW_LIMIT),
      truncated: decoded.length > TEXT_PREVIEW_LIMIT,
    };
  } catch {
    return { text: null, truncated: false };
  }
}

function formatFileSize(size: number): string {
  if (size < 1024) return `${size} bytes`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
}

function safeMimeType(value?: unknown): string {
  const normalized = typeof value === "string" ? value.trim().toLowerCase() : "";
  return normalized && /^[a-z0-9!#$&^_.+-]+\/[a-z0-9!#$&^_.+-]+$/.test(normalized)
    ? normalized
    : "application/octet-stream";
}

function formatTime(timestamp: number): string {
  return new Intl.DateTimeFormat(undefined, {
    hour: "numeric",
    minute: "2-digit",
  }).format(timestamp);
}

export default function Chat({ icon }: { icon: string }) {
  const [lanes, setLanes] = useState<Lane[]>([]);
  const currentLanes = useRef<Lane[]>([]);
  const completeRoster = useRef<Lane[] | null>(null);
  const [fullReplyDiscovery, setFullReplyDiscovery] = useState(false);
  const [selectedLane, setSelectedLane] = useState("instinct");
  const [savedSelected, setSavedSelected] = useState(false);
  const [appRefresh, setAppRefresh] = useState(0);
  const [relayReachable, setRelayReachable] = useState(false);
  const laneFlight = useRef(new LaneDiscoveryFlight());
  const attemptedStartupDiscovery = useRef(false);
  const [turns, setTurns] = useState<Record<string, ChatTurn[]>>(() =>
    loadTurns(),
  );
  const [drafts, setDrafts] = useState<Record<string, LaneDraft>>(
    () => loadComposer(turns).drafts,
  );
  const [quotes, setQuotes] = useState<Record<string, ReplyQuote | null>>(
    () => loadComposer(turns).quotes,
  );
  const quotesRef = useRef(quotes);
  quotesRef.current = quotes;
  const [uploads, setUploads] = useState<Record<string, Upload[]>>({});
  const [mediaUrls, setMediaUrls] = useState<Record<string, string>>({});
  const [filePreviews, setFilePreviews] = useState<Record<string, FilePreview>>({});
  const [mediaErrors, setMediaErrors] = useState<Record<string, boolean>>({});
  const [loadingLanes, setLoadingLanes] = useState(true);
  const [laneError, setLaneError] = useState("");
  const [retryingLanes, setRetryingLanes] = useState(false);
  const [sendError, setSendError] = useState("");
  const [composerSaveFailed, setComposerSaveFailed] = useState(false);
  const [attachmentNotice, setAttachmentNotice] = useState("");
  const [dropping, setDropping] = useState(false);
  const dropDepth = useRef(0);
  const outgoingImages = useRef(new Map<string, (string | undefined)[]>());
  const [thread, setThread] = useState<ThreadState>(() => loadThread());
  const [threadSupported, setThreadSupported] = useState(true);
  const [threadStale, setThreadStale] = useState(false);
  const [loadingEarlier, setLoadingEarlier] = useState(false);
  const earlierFlight = useRef<object | null>(null);
  const visibilityRevision = useRef(0);
  const [visibleRevision, setVisibleRevision] = useState(0);
  const hiddenAt = useRef<number | null>(document.hidden ? Date.now() : null);
  const visibilityCatchUp = useRef(false);
  const threadRef = useRef(thread);
  // Only a live accepted timeline page can authorize a separately fetched receipt.
  const timelineAuthority = useRef<{ epoch: string | null; generation: number }>({epoch: null, generation: 0});
  const [liveTimeline, setLiveTimeline] = useState(timelineAuthority.current);
  const reviewSession = useRef(new ReviewLinkSession());
  const [reviewBindings, setReviewBindings] = useState<ReviewBindings>(() => reviewSession.current.clear());
  const needsNewest = useRef<false | "anchor" | "reset">(false);
  const [syncedProof, setSyncedProof] = useState<{ request: string; page: VerifiedReplyPage; generation: number } | null>(null);
  const [syncedSelection, setSyncedSelection] = useState<{ guid: string; key: string } | null>(null);
  const [syncedDrafts, setSyncedDrafts] = useState<Record<string, string>>({});
  const syncedDialog = useRef<HTMLDialogElement>(null);

  // Every writer goes through commitTurns, so the ref is always the newest turns even
  // before React renders; a handler in the same task never builds on a stale copy.
  const turnsRef = useRef(turns);
  const commitTurns = useCallback((change: (current: typeof turns) => typeof turns) => {
    const current = turnsRef.current;
    const next = change(current);
    if (next === current) return;
    turnsRef.current = next;
    setTurns(next);
  }, []);
  const mediaUrlsRef = useRef(mediaUrls);
  const filePreviewsRef = useRef(filePreviews);
  const mediaInflightRef = useRef(new Set<string>());
  const objectUrlsRef = useRef(new Set<string>());
  const mountedRef = useRef(true);
  const scrollRef = useRef<ScrollHandle>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  const lane = lanes.find((item) => item.id === selectedLane);
  const savedLane = lanes.find(item => item.id === "instinct" && item.app_history === true && item.revision);
  const savedOpen = !!savedLane && selectedLane === "instinct" && savedSelected;
  const laneTurns = turns[selectedLane] ?? [];
  const threadMode = selectedLane === THREAD_LANE && threadSupported;
  const threadItems = useMemo(
    () => (threadMode ? threadList(thread) : []),
    [thread, threadMode],
  );
  const advertised = lane?.transcript_scope;
  const account = advertised?.account;
  const conversation = advertised?.conversation;
  const epoch = advertised?.epoch;
  const pairingGeneration = advertised?.pairingGeneration;
  const provenanceBinding = advertised?.provenanceBinding;
  const receiptRevision = advertised?.revision;
  const receiptContract = advertised?.contract;
  const receiptLane = advertised?.lane;
  // Depend on the validated scope fields, not the decoded metadata object's identity.
  const currentScope = useMemo<NegotiatedReadback["scope"] | null>(() => {
    if (!relayReachable || !threadMode || savedOpen || lane?.online !== true ||
        lane.threaded_replies !== true || receiptContract !== "scope-receipts-v1" ||
        receiptLane !== THREAD_LANE || receiptRevision !== lane.revision ||
        !account || !conversation || !epoch || !pairingGeneration || !provenanceBinding || !receiptRevision) return null;
    return {lane: THREAD_LANE, account, conversation, epoch, pairingGeneration,
            provenanceBinding, revision: receiptRevision};
  }, [relayReachable, threadMode, savedOpen, lane?.online, lane?.threaded_replies, lane?.revision,
      account, conversation, epoch, pairingGeneration, provenanceBinding, receiptRevision, receiptContract, receiptLane]);
  const cardForRow = (row: ThreadItem) => liveTimeline.epoch === thread.epoch &&
    timelineAuthority.current === liveTimeline
    ? reviewCardFor(reviewBindings, row, currentScope, thread.epoch, thread.retractedGUIDs ?? [])
    : undefined;
  const activeProof = syncedProof?.generation === liveTimeline.generation ? syncedProof : null;
  const syncedProjection = useMemo(() => projectReadback({
    rows: threadItems, withdrawnGUIDs: thread.retractedGUIDs ?? [],
    threadedReplies: Boolean(currentScope && liveTimeline.epoch === currentScope.epoch && thread.epoch === currentScope.epoch),
    currentScope, newestRequest: activeProof?.request ?? "", verifiedPage: activeProof?.page ?? null,
  }), [currentScope, activeProof, thread.epoch, thread.retractedGUIDs, threadItems, liveTimeline]);
  const scopeKey = currentScope ? JSON.stringify(currentScope) : null;
  const reviewRouteKey = JSON.stringify([selectedLane, threadSupported, savedOpen, relayReachable, laneReviewRoute(lane)]);
  const lastReviewScopeKey = useRef<string | null>(null);
  const syncedTarget = syncedSelection && scopeKey && syncedSelection.key === JSON.stringify([scopeKey, syncedSelection.guid]) &&
    syncedProjection.replyTargets.has(syncedSelection.guid) ? threadItems.find(item => item.guid === syncedSelection.guid) : undefined;
  const syncedDescendants = useMemo(() => {
    const rows: ThreadItem[] = [];
    const depth = new Map<string, number>();
    if (!syncedTarget) return {rows, depth};
    const seen = new Set([syncedTarget.guid]);
    const queue = [...(syncedProjection.childrenByParent.get(syncedTarget.guid) ?? [])].reverse()
      .map(item => ({item, level: 1}));
    while (queue.length) {
      const next = queue.pop()!;
      if (seen.has(next.item.guid)) continue;
      seen.add(next.item.guid);
      rows.push(next.item);
      depth.set(next.item.guid, next.level);
      for (const child of [...(syncedProjection.childrenByParent.get(next.item.guid) ?? [])].reverse())
        queue.push({item: child, level: next.level + 1});
    }
    return {rows, depth};
  }, [syncedTarget, syncedProjection.childrenByParent]);
  const quoteOwner = useMemo(() => {
    const parents = new Map<string, string>();
    for (const [parent, children] of syncedProjection.childrenByParent)
      for (const child of children) parents.set(child.guid, parent);
    return (guid: string) => {
      if (!parents.has(guid)) return undefined;
      let root = guid;
      const seen = new Set<string>();
      while (parents.has(root)) {
        if (seen.has(root)) return undefined;
        seen.add(root);
        root = parents.get(root)!;
      }
      return syncedProjection.replyTargets.has(root) ? root : undefined;
    };
  }, [syncedProjection.childrenByParent, syncedProjection.replyTargets]);
  const [threadJump, setThreadJump] = useState<{key: string; guid: string} | null>(null);
  const openSyncedReply = (guid: string, jumpTo?: string) => {
    if (!scopeKey || liveTimeline !== timelineAuthority.current || !syncedProjection.replyTargets.has(guid)) return;
    const key = JSON.stringify([scopeKey, guid]);
    setSyncedSelection({guid, key});
    setThreadJump(jumpTo ? {key, guid: jumpTo} : null);
    const dialog = syncedDialog.current;
    if (dialog && !dialog.open) dialog.showModal();
  };
  useEffect(() => {
    if (!threadJump) return;
    setThreadJump(null);
    if (threadJump.key !== syncedSelection?.key || !syncedTarget || liveTimeline !== timelineAuthority.current) return;
    const target = syncedDialog.current?.querySelector<HTMLElement>('[data-guid="' + CSS.escape(threadJump.guid) + '"]');
    target?.scrollIntoView({block: "center"});
    target?.focus({preventScroll: true});
  }, [threadJump, syncedSelection, syncedTarget, liveTimeline]);
  const visibleTurns = threadMode ? uncoveredTurns(laneTurns, thread) : laneTurns;
  const lastReply = laneTurns.at(-1)?.reply;
  const lastThreadGuid = threadItems.at(-1)?.guid;
  useEffect(() => {
    scrollRef.current?.scrollToEnd({ animated: false });
  }, [selectedLane, lastReply, laneTurns.length, lastThreadGuid]);
  const text = drafts[selectedLane]?.text ?? "";
  const quote = quotes[selectedLane] ?? null;
  const laneUploads = uploads[selectedLane] ?? [];
  const limit = attachmentLimit(lane);
  const resetDrop = () => { dropDepth.current = 0; setDropping(false); };
  useEffect(() => {
    resetDrop();
    setAttachmentNotice("");
  }, [selectedLane]);
  const hasUpload = laneUploads.length > 0;
  const messageText = text.trim();
  const uploadKinds = lane?.attachment_kinds ??
    (lane?.attachments ? ["image", "video", "file"] : []);
  const uploadLimitError = laneUploads.some(
    (item) => !uploadKinds.includes(attachmentKind(item.file)),
  )
    ? "This destination does not accept every selected attachment type."
    : laneUploads.length > limit && limit > 0
      ? countNotice(limit)
      : null;
  const attachmentCapabilityNotice = !lane
    ? ""
    : !lane.attachments
      ? "Attachments are unavailable for this destination."
      : [
          limit > 1 ? `Up to ${limit} attachments per message.` : "One attachment per message.",
          lane.attachment_kinds &&
          lane.attachment_kinds.length < 3
            ? "Accepts " +
              lane.attachment_kinds.join(" and ") +
              " attachments."
            : "",
        ]
          .filter(Boolean)
          .join(" ");
  const newSendRequired = drafts[selectedLane]?.requiresNewSend === true;
  const replyLimitError = newSendRequired
    ? "The saved reply target is unavailable. The draft has not been sent."
    : quote ? !fullReplyDiscovery
      ? "Checking reply capability. Your draft has not been sent."
      : lane?.threaded_replies !== true
      ? "This destination cannot send a native threaded reply. Cancel the reply to start a new message."
      : quote.lane !== selectedLane
        ? "The reply belongs to another conversation. Cancel it before sending."
        : quote.revision !== lane.revision
          ? "The destination changed. Refresh this conversation and choose the reply again."
          : null
    : null;
  const canCompose = Boolean(messageText || hasUpload);
  const canSend =
    canCompose && !uploadLimitError && !replyLimitError && relayReachable && Boolean(lane);
  const queuedFiles = useRef(new Map<string, File[]>());
  const dispatching = useRef(new Set<string>());
  const pollState = useRef(new Map<string, number>());
  const mediaRetry = (key: string) => {
    setMediaUrls((current) => {
      const oldUrl = current[key];
      if (oldUrl) {
        URL.revokeObjectURL(oldUrl);
        objectUrlsRef.current.delete(oldUrl);
      }
      const next = { ...current };
      delete next[key];
      mediaUrlsRef.current = next;
      return next;
    });
    setMediaErrors((current) => {
      const next = { ...current };
      delete next[key];
      return next;
    });
    setFilePreviews((current) => {
      const next = { ...current };
      delete next[key];
      filePreviewsRef.current = next;
      return next;
    });
  };
  const mediaFailed = (key: string) => {
    setMediaUrls((current) => {
      const oldUrl = current[key];
      if (oldUrl) {
        URL.revokeObjectURL(oldUrl);
        objectUrlsRef.current.delete(oldUrl);
      }
      const next = { ...current };
      delete next[key];
      mediaUrlsRef.current = next;
      return next;
    });
    setMediaErrors((current) => ({ ...current, [key]: true }));
  };
  useEffect(() => {
    mediaUrlsRef.current = mediaUrls;
  }, [mediaUrls]);
  useEffect(() => {
    filePreviewsRef.current = filePreviews;
  }, [filePreviews]);
  useEffect(() => {
    saveTurns(turns);
  }, [turns]);
  useEffect(() => {
    setComposerSaveFailed(!saveComposer({ drafts, quotes }));
  }, [drafts, quotes]);

  const invalidateTimeline = useCallback(() => {
    const denied = {epoch: null, generation: timelineAuthority.current.generation + 1};
    timelineAuthority.current = denied;
    setLiveTimeline(denied);
    setSyncedProof(null);
    setReviewBindings(reviewSession.current.clear());
    setThreadStale(true);
  }, []);

  useLayoutEffect(() => {
    const cleared = reviewSession.current.bind(currentScope, reviewRouteKey);
    if (cleared) setReviewBindings(cleared);
    // A newly negotiated scope may have the same epoch as the legacy cache or
    // previous pairing. Its first snapshot must not bind rows from that cache.
    if (scopeKey && scopeKey !== lastReviewScopeKey.current) {
      needsNewest.current = "reset";
      threadRef.current = emptyThread();
      clearThread();
      setThread(threadRef.current);
      invalidateTimeline();
    }
    lastReviewScopeKey.current = scopeKey;
  }, [currentScope, scopeKey, reviewRouteKey, invalidateTimeline]);
  useLayoutEffect(() => () => { reviewSession.current.bind(null, "unmounted"); }, []);

  // Revoke both read authorities synchronously, before old promises can resolve.
  // A hide/show in one React batch still advances the revision and restarts polling.
  useLayoutEffect(() => {
    if (!threadMode || savedOpen) return;
    let hidden = document.hidden;
    const changed = () => {
      if (hidden === document.hidden) return;
      hidden = document.hidden;
      if (hidden) {
        hiddenAt.current = Date.now();
      } else {
        visibilityCatchUp.current = visibilityCatchUp.current ||
          (hiddenAt.current !== null && Date.now() - hiddenAt.current > THREAD_STALE_MS);
        hiddenAt.current = null;
      }
      // Preserve the forward cursor and cached rows; anchor first, then drain it.
      needsNewest.current ||= "anchor";
      invalidateTimeline();
      earlierFlight.current = null;
      setLoadingEarlier(false);
      setVisibleRevision(++visibilityRevision.current);
    };
    document.addEventListener("visibilitychange", changed);
    return () => document.removeEventListener("visibilitychange", changed);
  }, [threadMode, savedOpen, invalidateTimeline]);

  const applyThread = useCallback((raw: unknown, mode: ThreadMode, reviewRequest: ReviewRequest) => {
    const state = threadRef.current;
    const prepared = prepareThreadPage(raw, state, mode, reviewRequest, reviewSession.current, needsNewest.current === "reset");
    if (prepared.kind === "ignored") return "ignored";
    const {page} = prepared;
    if (prepared.kind === "invalid") {
      // A same-epoch stale read is incomplete, not a rejected cursor. Anchor
      // to regain authority, then drain the original forward cursor to avoid gaps.
      needsNewest.current = needsNewest.current === "reset" || page.reset || state.epoch !== page.epoch
        ? "reset" : "anchor";
      invalidateTimeline();
      return "invalid";
    }
    const {next} = prepared;
    if (mode === "newest") needsNewest.current = false;
    threadRef.current = next;
    setThread(next);
    saveThread(next);
    const binding = reviewSession.current.accept(raw, page, threadList(next), reviewRequest, mode === "before");
    if (binding) setReviewBindings(binding);
    if (mode !== "before") {
      const authority = timelineAuthority.current;
      if (authority.epoch !== page.epoch) {
        const live = {epoch: page.epoch, generation: authority.generation + 1};
        timelineAuthority.current = live;
        setLiveTimeline(live);
        setSyncedProof(null);
      }
    }
    return "applied";
  }, [invalidateTimeline]);

  useEffect(() => {
    if (selectedLane !== THREAD_LANE || !threadSupported || savedOpen || document.hidden) return;
    const revision = visibleRevision;
    const controller = new AbortController();
    const { signal } = controller;
    const run = async () => {
      let delay = POLL_ERROR_MIN;
      while (!signal.aborted && visibilityRevision.current === revision && !document.hidden) {
        const catchUp = visibilityCatchUp.current;
        const cursor = threadRef.current.after;
        const mode: ThreadMode = catchUp || needsNewest.current || !cursor ? "newest" : "after";
        const reviewRequest = reviewSession.current.request();
        try {
          const page = await chat<unknown>({
            op: "thread", lane: THREAD_LANE, limit: catchUp ? 200 : 100,
            ...(reviewRequest.scope ? { transcript_contract: "scope-receipts-v1" } : {}),
            ...(mode === "after" ? { after: cursor, wait_ms: 6000 } : {}),
          }, signal);
          if (signal.aborted || visibilityRevision.current !== revision || document.hidden) break;
          if (applyThread(page, mode, reviewRequest) !== "applied") {
            await pause(POLL_ERROR_MIN, signal);
            continue;
          }
          visibilityCatchUp.current = false;
          delay = POLL_ERROR_MIN;
          setThreadStale(false);
        } catch (error) {
          if (signal.aborted || visibilityRevision.current !== revision || document.hidden) break;
          if (!reviewSession.current.owns(reviewRequest)) continue;
          invalidateTimeline();
          const failure = error as { status?: number; body?: { error?: string } };
          if (failure.status === 400 && failure.body?.error === "invalid operation") {
            setThreadSupported(false);
            break;
          }
          await pause(delay, signal);
          delay = Math.min(POLL_MAX, delay * 2);
        }
      }
    };
    void run();
    return () => controller.abort();
  }, [selectedLane, threadSupported, savedOpen, applyThread, invalidateTimeline, visibleRevision]);

  useEffect(() => {
    setSyncedProof(null);
    if (!currentScope || document.hidden || liveTimeline.epoch !== currentScope.epoch || timelineAuthority.current !== liveTimeline) return;
    const controller = new AbortController();
    const { signal } = controller;
    // Proof is a bounded latest-window capability read, never a timeline/cursor writer.
    const refreshProof = async () => {
      while (!signal.aborted) {
        if (document.hidden || timelineAuthority.current !== liveTimeline) return;
        const request = crypto.randomUUID();
        const expected: NegotiatedReadback = {
          scope: currentScope, request, mode: "newest", transcriptContract: "scope-receipts-v1",
        };
        const page = await readVerifiedReplyPage(expected, async receipt => {
          const body = await chatText({op: "thread", lane: THREAD_LANE, limit: 100,
            transcript_contract: receipt.transcriptContract}, AbortSignal.any([signal, AbortSignal.timeout(8500)]));
          return signal.aborted ? null : {body, receipt};
        });
        if (signal.aborted || document.hidden || timelineAuthority.current !== liveTimeline) return;
        setSyncedProof(page ? {request, page, generation: liveTimeline.generation} : null);
        await pause(2500, signal);
      }
    };
    void refreshProof();
    return () => controller.abort();
  }, [currentScope, liveTimeline]);

  const loadEarlier = async () => {
    const cursor = threadRef.current.before;
    if (!cursor || earlierFlight.current || needsNewest.current || document.hidden) return;
    const authority = timelineAuthority.current;
    const reviewRequest = reviewSession.current.request();
    const flight = {};
    earlierFlight.current = flight;
    setLoadingEarlier(true);
    try {
      const raw = await chat<unknown>({ op: "thread", lane: THREAD_LANE, before: cursor, limit: 100,
        ...(reviewRequest.scope ? { transcript_contract: "scope-receipts-v1" } : {}) });
      if (!document.hidden && authority === timelineAuthority.current) applyThread(raw, "before", reviewRequest);
    } catch {
      if (!document.hidden && authority === timelineAuthority.current && reviewSession.current.owns(reviewRequest)) invalidateTimeline();
    } finally {
      if (earlierFlight.current === flight) {
        earlierFlight.current = null;
        setLoadingEarlier(false);
      }
    }
  };

  const revision = lane?.revision;
  const revisionRef = useRef<string | undefined>(undefined);
  useEffect(() => {
    if (selectedLane !== THREAD_LANE || !revision) return;
    if (revisionRef.current && revisionRef.current !== revision) {
      clearThread();
      invalidateTimeline();
      threadRef.current = emptyThread();
      setThread(threadRef.current);
    }
    revisionRef.current = revision;
  }, [selectedLane, revision, invalidateTimeline]);

  const refreshLanes = useCallback(async () => {
    const flight = laneFlight.current;
    const request = flight.begin();
    if (request === null) return;
    setRetryingLanes(true);
    const deadline = window.setTimeout(() => request.abort(), LANE_DISCOVERY_DEADLINE_MS);
    const coldStart = !attemptedStartupDiscovery.current && currentLanes.current.length === 0;
    attemptedStartupDiscovery.current = true;
    const scopeRequest = new AbortController();
    const cancelScope = () => scopeRequest.abort();
    request.signal.addEventListener("abort", cancelScope, { once: true });
    let scopeDeadline: number | undefined;
    let scopedReady = false;
    let fullReady = false;
    const complete = chat<unknown>({ op: "lanes" }, request.signal);
    const bootstrap = !coldStart ? Promise.resolve() : Promise.race([
      new Promise<void>(resolve => {
        scopeDeadline = window.setTimeout(() => { scopeRequest.abort(); resolve(); }, INSTINCT_BOOTSTRAP_DEADLINE_MS);
      }),
      chat<unknown>({ op: "lanes", scope: "instinct" }, scopeRequest.signal)
        .then(raw => {
          if (!flight.owns(request) || request.signal.aborted || scopeRequest.signal.aborted || fullReady ||
              currentLanes.current.length !== 0) return;
          const instinct = decodeInstinctBootstrap(raw);
          scopedReady = true;
          currentLanes.current = [instinct];
          setLanes([instinct]);
          setRelayReachable(true);
          setLoadingLanes(false);
        })
        .catch(() => { /* Unsupported or unverified bootstrap; only full discovery may update the UI. */ }),
    ]);
    try {
      const result = await complete;
      if (!flight.owns(request)) return;
      if (request.signal.aborted) throw new Error("Discovery deadline expired");
      const next = decodeCompleteLanes(result);
      fullReady = true;
      scopeRequest.abort();
      // Close the request fence synchronously, before React commits new route
      // discovery. No late old response may repopulate the changed timeline.
      const beforeInstinct = currentLanes.current.find(entry => entry.id === THREAD_LANE);
      const afterInstinct = next.find(entry => entry.id === THREAD_LANE);
      if (laneReviewRoute(beforeInstinct) !== laneReviewRoute(afterInstinct)) {
        const cleared = reviewSession.current.bind(null, "discovery-changed");
        if (cleared) setReviewBindings(cleared);
      }
      const changed = new Set(currentLanes.current.filter((old) => old.id !== THREAD_LANE &&
        old.revision !== next.find((entry) => entry.id === old.id)?.revision).map((old) => old.id));
      currentLanes.current = next;
      completeRoster.current = next;
      setFullReplyDiscovery(true);
      if (changed.size) commitTurns((current) => {
        const revised = { ...current };
        for (const id of changed) if (revised[id]) revised[id] = revised[id].map((turn) =>
          turn.externalHistory === "session"
            ? { ...turn, externalHistory: "outside-limit", externalHistoryRevision: undefined }
            : turn);
        return revised;
      });
      setLanes(next);
      setRelayReachable(true);
      setLaneError("");
    } catch {
      if (!flight.owns(request)) return;
      await bootstrap;
      if (!flight.owns(request)) return;
      if (scopedReady) {
        // Preserve only this startup request's verified local lane. There is no
        // evidence that any other lane is online, offline, or even configured.
        setLaneError("Couldn’t check the other destinations. Retry to refresh the list.");
      } else {
        const cleared = reviewSession.current.bind(null, "discovery-unavailable");
        if (cleared) setReviewBindings(cleared);
        setRelayReachable(false);
        setLaneError(request.signal.aborted
          ? "Checking destinations timed out. Retry when the relay is available."
          : "Couldn’t check destinations. Your draft stays on this computer.");
      }
    } finally {
      request.signal.removeEventListener("abort", cancelScope);
      scopeRequest.abort();
      if (scopeDeadline !== undefined) window.clearTimeout(scopeDeadline);
      window.clearTimeout(deadline);
      if (flight.owns(request)) {
        setLoadingLanes(false);
        setRetryingLanes(false);
      }
      flight.finish(request);
    }
  }, [commitTurns]);

  useEffect(() => {
    void refreshLanes();
    const interval = window.setInterval(() => { void refreshLanes(); }, 15000);
    return () => { laneFlight.current.cancel(); window.clearInterval(interval); };
  }, [refreshLanes]);

  const updateTurn = useCallback(
    (laneId: string, id: string, change: Partial<ChatTurn>) => {
      commitTurns((current) => {
        const existing = current[laneId]?.find((turn) => turn.id === id);
        if (!existing) return current;
        return {
          ...current,
          [laneId]: current[laneId].map((turn) =>
            turn.id === id ? mergeTurn(existing, change) : turn,
          ),
        };
      });
    },
    [commitTurns],
  );
  const applyReceipt = useCallback(
    (laneId: string, id: string, result: TurnResponse, expectedRevision?: string, freshSend = false) => {
      const { delivery_failure: diagnostic, verification } = result;
      const change: Partial<ChatTurn> = { state: result.state, reply: result.reply, media: result.media };
      const previous = turnsRef.current[laneId]?.find((turn) => turn.id === id);
      const external = laneId !== THREAD_LANE;
      const session = external && Boolean(expectedRevision &&
        currentLanes.current.find((lane) => lane.id === laneId)?.revision === expectedRevision &&
        (freshSend || previous?.externalHistory === "session" && previous.externalHistoryRevision === expectedRevision));
      if (laneId !== THREAD_LANE && (verification === "archived" || result.state === "replied")) {
        if (verification === "archived") change.archived = true;
        const old = turnsRef.current[laneId]?.find((turn) => turn.id === id);
        if (old && (change.archived || old.externalHistory === "unchecked")) {
          const lostTarget = (target?: ChatReplyTarget | null) => {
            if (!target || target.lane !== laneId) return false;
            const previousId = target.kind === "reply_id" ? old.replyId : old.messageId;
            const checkedId = target.kind === "reply_id" ? result.reply_id : result.message_id;
            return target.id === previousId && (change.archived || target.id !== checkedId);
          };
          if (lostTarget(quotesRef.current[laneId])) {
            setDrafts((current) => ({ ...current, [laneId]: {
              ...current[laneId], text: current[laneId]?.text ?? "", replyTo: null, requiresNewSend: true,
            } }));
          }
          setQuotes((current) => lostTarget(current[laneId]) ? { ...current, [laneId]: null } : current);
          commitTurns((current) => {
            const turns = current[laneId] ?? [];
            if (!turns.some((turn) => turn.state === "queued" && lostTarget(turn.replyTo))) return current;
            return { ...current, [laneId]: turns.map((turn) =>
              turn.state === "queued" && lostTarget(turn.replyTo)
                ? mergeTurn(turn, { state: "not_sent", error: "The saved reply target is unavailable. Nothing was sent." })
                : turn) };
          });
        }
      }
      if (result.state === "failed" || result.state === "uncertain") {
        const cause = deliveryCause(diagnostic);
        if (cause) change.error = cause;
      } else {
        change.error = undefined;
      }
      if (!external || session) {
        if (typeof result.message_id === "string") change.messageId = result.message_id;
        if (typeof result.reply_id === "string") change.replyId = result.reply_id;
      } else change.media = [];
      if (session && !change.archived) {
        change.externalHistory = "session";
        change.externalHistoryRevision = expectedRevision;
      }
      updateTurn(laneId, id, change);
    },
    [commitTurns, updateTurn],
  );

  useEffect(() => {
    let stopped = false;
    const poll = async (turn: ChatTurn) => {
      const { lane, id, text } = turn;
      const key = lane + ":" + id;
      if (pollState.current.has(key)) return;
      pollState.current.set(key, 1);
      let delay = POLL_MIN;
      try {
        while (!stopped) {
          await new Promise((resolve) => setTimeout(resolve, delay));
          if (
            stopped ||
            !turnsRef.current[lane]?.some(
              (t) => t.id === id && shouldPollTurn(t),
            )
          )
            break;
          try {
            const result = await chat<TurnResponse>({
              op: "status",
              lane,
              id,
              ...(lane === THREAD_LANE ? { wait_ms: 6000 } : { revision: turn.revision }),
            });
            if (
              result.id !== id ||
              (result.lane && result.lane !== lane) ||
              result.text !== text
            )
              throw Error("Mismatched receipt");
            if (stopped) break;
            applyReceipt(lane, id, result, turn.revision);
            if ((lane !== "instinct" && result.verification === "archived") || result.state === "replied" || result.state === "failed") break;
            delay = lane === "instinct" ? POLL_MIN : 2200;
          } catch {
            delay = Math.min(POLL_MAX, Math.max(POLL_ERROR_MIN, delay * 2));
          }
        }
      } finally {
        pollState.current.delete(key);
      }
    };
    const timer = setInterval(() => {
      for (const messages of Object.values(turnsRef.current))
        for (const turn of messages) {
          if (shouldPollTurn(turn))
            void poll(turn);
        }
    }, 250);
    return () => {
      stopped = true;
      clearInterval(timer);
    };
  }, [applyReceipt]);

  // One durable migration cohort, with one pass per capability/revision in
  // this session. A Python-shaped response never consumes archive eligibility;
  // discovery of the archive-aware relay triggers a pass even at the same revision.
  const historyAttempts = useRef(new Set<string>());
  useEffect(() => {
    const revision = lane?.revision;
    const capability = lane?.external_history_verification;
    if (!revision || selectedLane === THREAD_LANE) return;
    const stop = new AbortController();
    const check = async () => {
      const matches = (turnsRef.current[selectedLane] ?? [])
        .filter((turn) => turn.externalHistoryCohort && turn.externalHistory === "unchecked" && !turn.archived)
        .slice(-16).reverse();
      for (const { id, text } of matches) {
        if (stop.signal.aborted) return;
        const key = JSON.stringify([selectedLane, revision, capability, id]);
        if (historyAttempts.current.has(key)) continue;
        try {
          const receipt = await chat<TurnResponse>({ op: "status", lane: selectedLane, id, revision },
            AbortSignal.any([stop.signal, AbortSignal.timeout(5000)]));
          if (stop.signal.aborted) return;
          const latest = currentLanes.current.find((entry) => entry.id === selectedLane);
          if (latest?.revision !== revision || latest.external_history_verification !== capability) return;
          if (receipt.id === id && receipt.lane === selectedLane && receipt.text === text &&
              receipt.verification === "archived" && (receipt.state === "replied" || receipt.state === "pending" || receipt.state === "uncertain")) {
            applyReceipt(selectedLane, id, receipt, revision);
          }
        } catch {
          // Cached text stays readable. A future archive-aware session can recheck.
        } finally {
          if (!stop.signal.aborted) historyAttempts.current.add(key);
        }
      }
    };
    void check();
    return () => stop.abort();
  }, [selectedLane, lane?.revision, lane?.external_history_verification, applyReceipt]);

  useEffect(() => {
    for (const [laneId, items] of Object.entries(turns)) {
      if (laneId !== selectedLane) continue;
      for (const turn of items) {
        const revision = lane?.revision;
        if (turn.state !== "replied" || !externalTargetsAvailable(turn, revision)) continue;
        for (const item of turn.media ?? []) {
          const key = JSON.stringify([laneId, laneId === THREAD_LANE ? null : revision, turn.id, item.id]);
          if (
            mediaUrlsRef.current[key] ||
            filePreviewsRef.current[key] ||
            mediaInflightRef.current.has(key) ||
            mediaErrors[key]
          )
            continue;
          mediaInflightRef.current.add(key);
          const current = () => mountedRef.current && (laneId === THREAD_LANE ||
            externalTargetsAvailable(turnsRef.current[laneId]?.find((entry) => entry.id === turn.id) ?? turn,
              currentLanes.current.find((entry) => entry.id === laneId)?.revision));
          void media(laneId, turn.id, item.id,
            laneId !== THREAD_LANE && lane?.external_history_verification ? revision : undefined)
            .then(async (blob) => {
              if (!current()) return;
              if (item.kind === "file") {
                const preview = await inspectTextFile(blob);
                if (!mountedRef.current) return;
                const reportedSize = item.size;
                const info = {
                  mime: safeMimeType(item.mime || blob.type),
                  size:
                    Number.isSafeInteger(reportedSize) && (reportedSize ?? -1) >= 0
                      ? reportedSize!
                      : blob.size,
                  ...preview,
                };
                filePreviewsRef.current = {
                  ...filePreviewsRef.current,
                  [key]: info,
                };
                setFilePreviews((value) => ({ ...value, [key]: info }));
                return;
              }
              const url = URL.createObjectURL(blob);
              objectUrlsRef.current.add(url);
              mediaUrlsRef.current = { ...mediaUrlsRef.current, [key]: url };
              setMediaUrls((value) => ({ ...value, [key]: url }));
            })
            .catch(() => {
              if (mountedRef.current)
                setMediaErrors((value) => ({ ...value, [key]: true }));
            })
            .finally(() => {
              mediaInflightRef.current.delete(key);
            });
        }
      }
    }
  }, [turns, mediaErrors, selectedLane, lane?.revision, lane?.external_history_verification]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      objectUrlsRef.current.forEach(URL.revokeObjectURL);
      objectUrlsRef.current.clear();
      outgoingImages.current.clear();
    };
  }, []);

  const setDraft = (value: string) =>
    setDrafts((all) => ({
      ...all,
      [selectedLane]: {
        ...all[selectedLane],
        text: value,
        replyTo: all[selectedLane]?.replyTo ?? null,
      },
    }));

  const addFiles = (files: File[]) => {
    if (!files.length) return;
    if (!lane?.attachments) {
      setAttachmentNotice("Attachments are unavailable for this destination.");
      return;
    }
    const existing = uploads[selectedLane] ?? [];
    const allFiles = [...existing.map((item) => item.file), ...files];
    const allowed = lane.attachment_kinds ??
      (lane.attachments ? ["image", "video", "file"] : []);
    if (allFiles.length > limit) {
      setAttachmentNotice(countNotice(limit));
      return;
    }
    if (allFiles.some((item) => !allowed.includes(attachmentKind(item)))) {
      setAttachmentNotice("This destination does not accept every selected attachment type.");
      return;
    }
    if (
      allFiles.some((item) => item.size <= 0) ||
      allFiles.reduce((total, item) => total + item.size, 0) > ATTACHMENT_LIMIT
    ) {
      setAttachmentNotice("Attachments must total 32 MB or less.");
      return;
    }
    setAttachmentNotice("");
    const next = [
      ...existing,
      ...files.map((file) => {
        const preview = file.type.startsWith("image/") ? URL.createObjectURL(file) : undefined;
        if (preview) objectUrlsRef.current.add(preview);
        return { file, preview };
      }),
    ];
    setUploads((all) => ({
      ...all,
      [selectedLane]: next,
    }));
  };

  const selectFile = (event: ChangeEvent<HTMLInputElement>) => {
    addFiles(Array.from(event.currentTarget.files ?? []));
    event.currentTarget.value = "";
  };
  const releasePreview = (url?: string) => {
    if (!url) return;
    URL.revokeObjectURL(url);
    objectUrlsRef.current.delete(url);
  };
  const clearUpload = (index: number) => {
    const current = uploads[selectedLane] ?? [];
    const removed = current[index];
    releasePreview(removed?.preview);
    setAttachmentNotice("");
    setUploads((all) => ({
      ...all,
      [selectedLane]: current.filter((_, position) => position !== index),
    }));
  };

  const cancelQueued = (turn: ChatTurn) => {
    if (dispatching.current.has(turn.id)) return;
    queuedFiles.current.delete(turn.id);
    outgoingImages.current.get(turn.id)?.forEach(releasePreview);
    outgoingImages.current.delete(turn.id);
    commitTurns((current) => withoutTurn(current, turn.lane, turn.id));
  };
  const dispatch = async (turn: ChatTurn) => {
    const { id, lane: laneId, text } = turn;
    if (dispatching.current.has(id)) return;
    // Bootstrap verifies the Instinct destination, not its reply capabilities.
    // A stale click must not convert a durable queued reply to a negative receipt.
    const replyRoster = completeRoster.current;
    if (turn.replyTo && replyRoster === null) return;
    const destination = (turn.replyTo ? replyRoster : lanes)?.find((item) => item.id === laneId);
    if (
      turn.replyTo &&
      (!destination ||
        destination.threaded_replies !== true ||
        turn.replyTo.lane !== laneId ||
        blockedExternalReplyTarget(turnsRef.current, turn.replyTo, destination.revision) ||
        turn.replyRevision !== destination.revision)
    ) {
      updateTurn(laneId, id, {
        state: "not_sent",
        error: "The selected native reply target is unavailable. Nothing was sent.",
      });
      return;
    }
    const files = queuedFiles.current.get(id) ?? [];
    const requiredFiles = turn.attachmentNames?.length ??
      (turn.attachmentName ? 1 : 0);
    if (requiredFiles && files.length !== requiredFiles) {
      updateTurn(laneId, id, {
        state: "not_sent",
        error: "Reattach every file before sending.",
      });
      return;
    }
    if (files.length > attachmentLimit(destination)) {
      updateTurn(laneId, id, {
        state: "not_sent",
        error: "The destination no longer accepts this attachment batch. Nothing was sent.",
      });
      return;
    }
    // Save the exact ID and recipient before the adapter can see any bytes.
    const snapshot = turnsRef.current;
    const reserved = {
      ...snapshot,
      [laneId]: (snapshot[laneId] ?? []).map((t) =>
        t.id === id ? { ...t, state: "sending" as const } : t,
      ),
    };
    if (!reserved[laneId].some((t) => t.id === id) || !saveTurns(reserved)) {
      setSendError("Couldn’t save the message ID. Nothing was sent.");
      return;
    }
    turnsRef.current = reserved;
    setTurns(reserved);
    dispatching.current.add(id);
    let submitted = false;
    let attachmentCount = 0;
    try {
      const attachments = await Promise.all(
        files.map(async (file) => ({
          kind: attachmentKind(file),
          name: file.name,
          data: await fileAsBase64(file),
        })),
      );
      attachmentCount = attachments.length;
      submitted = true;
      const result = await chat<TurnResponse>({
        op: "send",
        revision: turn.revision,
        lane: laneId,
        id,
        text,
        ...(turn.replyTo
          ? {
              reply_to: {
                lane: turn.replyTo.lane,
                kind: turn.replyTo.kind,
                id: turn.replyTo.id,
              },
            }
          : {}),
        ...(attachments.length === 1
          ? { attachment: attachments[0] }
          : attachments.length > 1
            ? { attachments }
            : {}),
      });
      if (
        result.id !== id ||
        result.text !== text ||
        (result.lane && result.lane !== laneId)
      )
        throw Error("Receipt mismatch");
      applyReceipt(laneId, id, result, turn.revision, true);
    } catch (error) {
      const failure = error as DeliveryError & { status?: number };
      updateTurn(laneId, id, {
        state: failedDeliveryState(submitted, failure),
        error:
          turn.replyTo && failure.status === 422
            ? "This destination cannot send native threaded replies. The message was not sent."
            : attachmentCount > 1 && failure.status === 422
              ? "This destination did not accept the attachment batch. Nothing was sent."
              : failure.message,
      });
    } finally {
      queuedFiles.current.delete(id);
      dispatching.current.delete(id);
    }
  };
  const send = async () => {
    if (!lane || !canCompose || !relayReachable || (quote && completeRoster.current === null)) return;
    if (!lane.attachments && hasUpload) {
      setAttachmentNotice("Attachments are unavailable for this destination.");
      return;
    }
    if (uploadLimitError) {
      setAttachmentNotice(uploadLimitError);
      return;
    }
    if (replyLimitError) {
      setSendError(replyLimitError);
      return;
    }
    const turn: ChatTurn = {
      id: newId(),
      lane: lane.id,
      text: messageText,
      state: "queued",
      revision: lane.revision,
      createdAt: Date.now(),
      attachmentName: laneUploads[0]?.file.name,
      attachmentNames: laneUploads.map((item) => item.file.name),
      replyTo: quote
        ? { lane: quote.lane, kind: quote.kind, id: quote.id }
        : undefined,
      replyRevision: quote?.revision,
      replyText: quote?.text,
    };
    // Mark the persisted draft before recording its turn or contacting the
    // relay. On reload only the matching durable turn consumes this draft.
    if (!saveComposer({
      drafts: { ...drafts, [lane.id]: { ...drafts[lane.id], text, sendingTurnId: turn.id } },
      quotes,
    })) {
      setComposerSaveFailed(true);
      setSendError("Couldn’t save the draft. Nothing was sent.");
      return;
    }
    if (hasUpload) queuedFiles.current.set(turn.id, laneUploads.map((item) => item.file));
    const queued = {
      ...turnsRef.current,
      [lane.id]: [...(turnsRef.current[lane.id] ?? []), turn],
    };
    if (!saveTurns(queued)) {
      queuedFiles.current.delete(turn.id);
      setSendError("Couldn’t save the draft. Nothing was sent.");
      return;
    }
    const previewUrls = laneUploads.map((item) => item.preview);
    if (previewUrls.some(Boolean)) outgoingImages.current.set(turn.id, previewUrls);
    turnsRef.current = queued;
    setTurns(queued);
    cancelDraft(true);
    if (lane.online) void dispatch(turn);
    requestAnimationFrame(() =>
      scrollRef.current?.scrollToEnd({ animated: true }),
    );
  };

  const cancelDraft = (keepPreviews = false) => {
    if (!keepPreviews) laneUploads.forEach((item) => releasePreview(item.preview));
    setAttachmentNotice("");
    setDrafts((all) => ({
      ...all,
      [selectedLane]: { text: "", replyTo: null },
    }));
    setQuotes((all) => ({ ...all, [selectedLane]: null }));
    setUploads((all) => ({ ...all, [selectedLane]: [] }));
    setSendError("");
  };

  const quoteReply = (turn: ChatTurn, kind: "reply_id" | "message_id") => {
    if (!externalTargetsAvailable(turn, lane?.revision) || lane?.threaded_replies !== true) return;
    const id = kind === "reply_id" ? turn.replyId : turn.messageId;
    const quoted = kind === "reply_id" ? turn.reply : turn.text;
    if (!id || !quoted || turn.lane !== selectedLane) return;
    if (newSendRequired) setDrafts((all) => ({ ...all, [selectedLane]: {
      ...all[selectedLane], requiresNewSend: undefined,
    } }));
    setQuotes((all) => ({
      ...all,
      [selectedLane]: {
        lane: turn.lane,
        kind,
        id,
        text: quoted.trim().slice(0, 700),
        revision: lane.revision,
      },
    }));
    window.setTimeout(
      () =>
        document
          .querySelector<HTMLTextAreaElement>(".chat-composer__input")
          ?.focus(),
      0,
    );
  };

  const renderOutgoingAttachments = (turn: ChatTurn) => {
    const names = turn.attachmentNames ?? (turn.attachmentName ? [turn.attachmentName] : []);
    if (!names.length) return null;
    const batch = outgoingImages.current.get(turn.id);
    const gallery = names.length > 1 && batch?.every(Boolean);
    return (
      <div className={gallery ? "chat-attachment-gallery" : "chat-attachment-stack"}>
        {names.map((name, index) => {
          const url = batch?.[index];
          return url ? <ImagePreview key={index} url={url} name={name} /> : (
            <View key={index} className="chat-message__attachment">
              <Paperclip size={15} />
              <Text>{name}</Text>
            </View>
          );
        })}
      </div>
    );
  };

  const renderLocalTurn = (turn: ChatTurn) => (
    <View key={turn.lane + ":" + turn.id} className="chat-exchange">
      <View className="chat-message chat-message--outgoing">
        {turn.replyTo && turn.replyText && (
          <div className="chat-message__quoted">
            <span>Replying to</span>
            <Text>{turn.replyText}</Text>
          </div>
        )}
        <Text className="chat-message__text"><ChatLinkText text={turn.text} /></Text>
        {renderOutgoingAttachments(turn)}
        <View className="chat-message__meta">
          <Text>{formatTime(turn.createdAt)}</Text>
          <Text className={"chat-state chat-state--" + turn.state}>
            {turnDeliveryLabel(turn.lane, turn.state, turn.archived)}
          </Text>
          {lane?.threaded_replies === true && externalTargetsAvailable(turn, lane?.revision) && turn.messageId && (
            <Pressable
              className="chat-reply"
              accessibilityLabel="Reply to sent message"
              onPress={() => quoteReply(turn, "message_id")}
            >
              <Reply size={14} />
              <Text>Reply</Text>
            </Pressable>
          )}
        </View>
      </View>
      {turn.replyTo && turn.replyText && (
        <View className="chat-delivery-note" data-testid="sent-reply-target">
          <Reply size={14} />
          <Text>Threaded reply to {turn.replyText}</Text>
        </View>
      )}
      {turn.state === "replied" && turn.reply && (
        <View className="chat-message chat-message--incoming">
          <View className="chat-message__sender">
            <View className="chat-avatar">
              {(lane?.name ?? "M").slice(0, 1).toUpperCase()}
            </View>
            <Text>{lane?.name ?? "Reply"}</Text>
          </View>
          <Text className="chat-message__text"><ChatLinkText text={turn.reply} /></Text>
          {(externalTargetsAvailable(turn, lane?.revision) ? turn.media ?? [] : []).map((item) => {
            const key = JSON.stringify([turn.lane, turn.lane === THREAD_LANE ? null : lane?.revision, turn.id, item.id]);
            const url = mediaUrls[key];
            const filePreview = filePreviews[key];
            const fileName =
              (typeof item.name === "string" && item.name.trim()) ||
              "Received file";
            const fileMime = filePreview?.mime ?? safeMimeType(item.mime);
            const reportedSize = item.size;
            const fileSize =
              filePreview?.size ??
              (Number.isSafeInteger(reportedSize) && (reportedSize ?? -1) >= 0
                ? reportedSize
                : undefined);
            return (
              <View key={item.id} className="chat-media">
                {url && !mediaErrors[key] && item.kind === "image" && (
                  <img
                    src={url}
                    className="chat-media__image"
                    alt={
                      item.label
                        ? item.label + " image"
                        : "Shared image"
                    }
                    onError={() => mediaFailed(key)}
                  />
                )}
                {url && !mediaErrors[key] && item.kind === "video" && (
                  <video
                    src={url}
                    className="chat-media__video"
                    controls
                    onError={() => mediaFailed(key)}
                  />
                )}
                {item.kind === "file" && (
                  <div className="chat-media__file">
                    <div
                      className="chat-media__file-metadata"
                      data-testid="chat-file-metadata"
                    >
                      <Paperclip size={16} aria-hidden="true" />
                      <span className="chat-media__file-details">
                        <strong className="chat-media__file-name">
                          {fileName}
                        </strong>
                        <span className="chat-media__file-info">
                          {fileMime}
                          {fileSize !== undefined
                            ? ` · ${formatFileSize(fileSize)}`
                            : ""}
                        </span>
                      </span>
                    </div>
                    {filePreview?.text !== null &&
                      filePreview?.text !== undefined && (
                        <pre
                          className="chat-media__file-text"
                          data-testid="chat-file-text-preview"
                          aria-label={`Text preview of ${fileName}`}
                        >
                          {filePreview.text || "(Empty text file)"}
                        </pre>
                      )}
                    {filePreview?.truncated && (
                      <Text className="chat-media__file-truncated">
                        Preview truncated
                      </Text>
                    )}
                    {!filePreview && !mediaErrors[key] && (
                      <View className="chat-media__loading">
                        <LoaderCircle size={15} />
                        <Text>Loading file preview</Text>
                      </View>
                    )}
                    {mediaErrors[key] && (
                      <div className="chat-media__failure">
                        <Text className="chat-media__error">File contents unavailable.</Text>
                        <button onClick={() => mediaRetry(key)}>Retry</button>
                      </div>
                    )}
                  </div>
                )}
                {item.kind !== "file" && mediaErrors[key] && (
                  <div className="chat-media__failure">
                    <Text className="chat-media__error">Attachment unavailable.</Text>
                    <button onClick={() => mediaRetry(key)}>Retry</button>
                  </div>
                )}
                {item.kind !== "file" && !url && !mediaErrors[key] && (
                  <View className="chat-media__loading">
                    <LoaderCircle size={15} />
                    <Text>Loading attachment</Text>
                  </View>
                )}
                {item.label && (
                  <Text className="chat-media__label">
                    {item.label}
                  </Text>
                )}
              </View>
            );
          })}
          <View className="chat-message__footer">
            <Text className="chat-message__meta-text">{formatTime(turn.createdAt)}</Text>
            {lane?.threaded_replies === true && externalTargetsAvailable(turn, lane?.revision) && turn.replyId && (
              <Pressable
                className="chat-reply"
                accessibilityLabel="Reply to received message"
                onPress={() => quoteReply(turn, "reply_id")}
              >
                <Reply size={14} />
                <Text>Reply</Text>
              </Pressable>
            )}
          </View>
        </View>
      )}
      {turn.state === "queued" && (
        <div className="chat-delivery-note">
          <span>
            {relayReachable && lane?.online
              ? turn.replyTo && !fullReplyDiscovery ? "Waiting to verify reply capability" : "Ready when you are"
              : "Queued for " + (lane?.name || turn.lane)}
          </span>
          {relayReachable && lane?.online && (!turn.replyTo || fullReplyDiscovery) && (
            <button onClick={() => void dispatch(turn)}>
              Send now
            </button>
          )}
          <button onClick={() => cancelQueued(turn)}>Cancel</button>
        </div>
      )}
      {!turn.archived && turn.state === "replied" && !externalTargetsAvailable(turn, lane?.revision) && (
        <View className="chat-delivery-note">
          <Clock3 size={14} />
          <Text>Saved reply. Reply targets and attachments are not verified.</Text>
        </View>
      )}
      {turn.archived && turn.state !== "replied" && (
        <View className="chat-delivery-note">
          <Clock3 size={14} />
          <Text>Archived before a reply was verified. No new check was made.</Text>
        </View>
      )}
      {!turn.archived && turn.state === "uncertain" && (
        <View className="chat-delivery-note">
          <Clock3 size={14} />
          <Text>
            {turn.error ? "Delivery unconfirmed. " + turn.error
              : "Delivery is uncertain. Checking this message before taking another action."}
          </Text>
        </View>
      )}
      {(turn.state === "not_sent" || turn.state === "failed") && (
        <View className="chat-delivery-note chat-delivery-note--error">
          <ShieldAlert size={14} />
          <Text>{turn.error || "This message was not sent."}</Text>
        </View>
      )}
    </View>
  );

  return (
    <View className="mairon-chat">
      <View className="chat-topbar">
        <View className="chat-brand">
          <Image
            source={{ uri: icon }}
            className="chat-brand__portrait"
            accessibilityLabel="Mairon"
          />
          <View>
            <Text className="chat-brand__title">Mairon</Text>
          </View>
        </View>
        <View className="chat-topbar__actions">
          <BrowserShortcuts />
          <Text className="chat-secure">
            <span className="chat-secure__dot" /> Private workspace
          </Text>
          <Pressable
            className="chat-icon-button"
            accessibilityLabel="Refresh destinations"
            onPress={() => { setAppRefresh(value => value + 1); void refreshLanes(); }}
          >
            <RefreshCw size={17} />
          </Pressable>
        </View>
      </View>
      <View className="chat-lanes" accessibilityLabel="Conversations">
        {loadingLanes && !lanes.length && (
          <View className="chat-lane-skeleton" role="status">
            <Text className="chat-muted">Checking destinations…</Text>
          </View>
        )}
        {lanes.map((item) => (
          <Pressable
            key={item.id}
            className={
              "chat-lane " +
              (selectedLane === item.id ? "chat-lane--selected" : "")
            }
            onPress={() => {
              setSelectedLane(item.id);
              setSendError("");
              setAttachmentNotice("");
            }}
            accessibilityRole="tab"
            accessibilityState={{ selected: selectedLane === item.id }}
          >
            <View className="chat-lane__label">
              <Text className="chat-lane__name">{item.name}</Text>
              <Text className="chat-lane__kind">
                {item.kind === "imessage"
                  ? "Messages"
                  : item.kind === "dot"
                    ? "Browser"
                    : "Secure chat"}
              </Text>
              {(item.account_name || item.account_email) && (
                <Text className="chat-lane__account">
                  {[item.account_name, item.account_email]
                    .filter(Boolean)
                    .join(" · ")}
                </Text>
              )}
            </View>
            <View
              className={
                "chat-presence " +
                (relayReachable && item.online
                  ? "chat-presence--online"
                  : "chat-presence--offline")
              }
            >
              <span />
              <Text>{!relayReachable ? "Unverified" : item.online ? "Available" : "Offline"}</Text>
            </View>
          </Pressable>
        ))}
        {!loadingLanes && !lanes.length && !laneError && (
          <View className="chat-lane-empty">
            <Text className="chat-lane-empty__title">No destinations yet</Text>
            <Text className="chat-muted">
              Set up a destination to start a conversation.
            </Text>
          </View>
        )}
      </View>
      {laneError && (
        <View className="chat-banner chat-banner--error" role="alert">
          <ShieldAlert size={16} />
          <Text>{laneError}</Text>
          <Pressable
            className="chat-banner__action"
            onPress={() => void refreshLanes()}
            disabled={retryingLanes}
          >
            <Text>{retryingLanes ? "Checking…" : "Retry"}</Text>
          </Pressable>
        </View>
      )}
      {selectedLane === "instinct" && savedLane && <div className="app-history__switch" aria-label="Conversation view">
        <button type="button" aria-pressed={!savedSelected} onClick={() => setSavedSelected(false)}>Messages</button>
        <button type="button" aria-pressed={savedSelected} onClick={() => setSavedSelected(true)}>Mairon</button>
      </div>}
      {savedLane?.revision && <AppConversation key={savedLane.revision} revision={savedLane.revision} active={savedOpen} connected={relayReachable && savedLane.online === true} refreshKey={appRefresh} reconnect={() => void refreshLanes()} />}
      {!savedOpen && <><View className="chat-thread">
        {threadMode && threadStale && (
          <View className="chat-banner chat-banner--notice" role="status">
            <Text>
              {thread.syncedAt
                ? "Showing the saved conversation as of " + formatTime(thread.syncedAt) + "."
                : "The conversation could not be loaded."}
            </Text>
          </View>
        )}
        {sendError && (
          <View className="chat-banner chat-banner--notice">
            <Text>{sendError}</Text>
            <Pressable
              accessibilityLabel="Dismiss message"
              onPress={() => setSendError("")}
            >
              <X size={16} />
            </Pressable>
          </View>
        )}
        <ScrollView
          ref={scrollRef}
          className="chat-thread__scroll"
          contentContainerClassName="chat-thread__content"
        >
          {visibleTurns.length === 0 && threadItems.length === 0 ? (
            <View className="chat-welcome">
              <Image
                source={{ uri: icon }}
                className="chat-welcome__portrait"
                accessibilityLabel="Mairon"
              />
              <Text className="chat-welcome__eyebrow">
                {lane?.name ?? "Mairon"}
              </Text>
              <Text className="chat-welcome__title">
                What would you like to work on?
              </Text>
              <Text className="chat-welcome__body">
                Send a note to {lane?.name ?? "this destination"}. Your
                conversation stays in this lane.
              </Text>
              {!lane?.online && (
                <View className="chat-welcome__offline">
                  <Clock3 size={14} />
                  <Text>
                    {!relayReachable
                      ? "Drafts stay here until the destination is verified."
                      : "Drafts stay here while this destination is offline."}
                  </Text>
                </View>
              )}
            </View>
          ) : (
            <View className="chat-messages">
              {threadMode && thread.hasEarlier && (
                <Pressable
                  className="chat-thread__earlier"
                  data-testid="thread-load-earlier"
                  disabled={loadingEarlier}
                  onPress={() => void loadEarlier()}
                >
                  <Text>{loadingEarlier ? "Loading…" : "Load earlier messages"}</Text>
                </Pressable>
              )}
              {threadMode ? (
                <ThreadMessages
                  items={[...syncedProjection.topLevel]}
                  reviewCard={cardForRow}
                  canReply={guid => syncedProjection.replyTargets.has(guid)}
                  onReply={openSyncedReply}
                  canRevealQuote={guid => quoteOwner(guid) !== undefined}
                  onRevealQuote={guid => { const root = quoteOwner(guid); if (root) openSyncedReply(root, guid); }}
                  retractedGUIDs={thread.retractedGUIDs}
                  lane={THREAD_LANE}
                  laneName={lane?.name ?? "Instinct"}
                  visibleTurns={visibleTurns}
                  renderTurn={renderLocalTurn}
                />
              ) : visibleTurns.map(renderLocalTurn)}
            </View>
          )}
        </ScrollView>
      </View>
      <dialog ref={syncedDialog} className="chat-synced-thread" aria-labelledby="synced-thread-title">
        <div className="chat-synced-thread__header">
          <h2 id="synced-thread-title">Thread reply</h2>
          <form method="dialog"><button type="submit">Close</button></form>
        </div>
        {syncedTarget ? (
          <>
            <section aria-label="Original message" className="chat-synced-thread__original">
              <h3>Original message</h3>
              <ThreadMessages items={[syncedTarget]} reviewCard={cardForRow} lane={THREAD_LANE} laneName={lane?.name ?? "Conversation"}
                visibleTurns={[]} renderTurn={() => null} />
            </section>
            <section aria-label="Thread replies" className="chat-synced-thread__replies">
              <h3>Replies</h3>
              <ThreadMessages items={syncedDescendants.rows} reviewCard={cardForRow} depthByGUID={syncedDescendants.depth}
                retractedGUIDs={thread.retractedGUIDs} lane={THREAD_LANE} laneName={lane?.name ?? "Conversation"}
                visibleTurns={[]} renderTurn={() => null} />
            </section>
          </>
        ) : <p role="status">The reply target is no longer verified. Your draft stays here.</p>}
        {syncedSelection && (
          <label>Thread draft
            <textarea maxLength={12000} readOnly={!syncedTarget} value={syncedDrafts[syncedSelection.key] ?? ""}
              onChange={event => {
                const value = event.currentTarget.value;
                const key = syncedSelection.key;
                if (syncedTarget) setSyncedDrafts(all => ({ ...all, [key]: value }));
              }} />
          </label>
        )}
        <p className="chat-synced-thread__note">This draft stays on this screen. Sending from a synced thread is not yet available.</p>
      </dialog>
      <div
        className={"chat-composer" + (dropping ? " chat-composer--dropping" : "")}
        onDragEnter={(event) => {
          if (!event.dataTransfer.types.includes("Files")) return;
          event.preventDefault();
          dropDepth.current += 1;
          setDropping(true);
        }}
        onDragOver={(event) => {
          if (!event.dataTransfer.types.includes("Files")) return;
          event.preventDefault();
          event.dataTransfer.dropEffect = limit > laneUploads.length ? "copy" : "none";
        }}
        onDragLeave={() => {
          if (dropDepth.current > 0 && --dropDepth.current === 0) resetDrop();
        }}
        onDrop={(event) => {
          if (!event.dataTransfer.types.includes("Files")) return;
          event.preventDefault();
          resetDrop();
          addFiles(Array.from(event.dataTransfer.files));
        }}
      >
        {dropping && <div className="chat-composer__drop-hint" data-testid="chat-drop-hint" role="status">
          {limit > laneUploads.length ? "Drop files to attach" : "No space for more attachments"}
        </div>}
        {composerSaveFailed && (
          <Text className="chat-composer__notice" role="status">
            Draft could not be saved on this device. Copy your text before reloading.
          </Text>
        )}
        {quote && (
          <View className="chat-quote">
            <View className="chat-quote__bar" />
            <View className="chat-quote__copy">
              <Text className="chat-quote__label">Replying to</Text>
              <Text className="chat-quote__text" numberOfLines={2}>
                {quote.text}
              </Text>
            </View>
            <Pressable
              accessibilityLabel="Cancel native reply"
              data-testid="cancel-native-reply"
              className="chat-quote__close"
              onPress={() =>
                setQuotes((all) => ({ ...all, [selectedLane]: null }))
              }
            >
              <X size={15} />
            </Pressable>
          </View>
        )}
        {laneUploads.length > 0 && (
          <div className="chat-upload-panel">
            <Text className="chat-composer__notice">{laneUploads.length} of {limit} attachments</Text>
            <div className="chat-upload-list" data-testid="chat-upload-list">
            {laneUploads.map((item, index) => (
              <View className="chat-upload" key={item.file.name + ":" + index}>
                {item.preview ? (
                  <img src={item.preview} className="chat-upload__image" alt={"Preview of " + item.file.name} />
                ) : (
                  <Paperclip size={16} />
                )}
                <View className="chat-upload__details">
                  <Text className="chat-upload__name">{item.file.name}</Text>
                  <Text className="chat-upload__size">
                    {Math.max(1, Math.ceil(item.file.size / 1024))} KB
                  </Text>
                </View>
                <Pressable
                  className="chat-upload__remove"
                  accessibilityLabel={"Remove attachment " + item.file.name}
                  data-testid={"remove-upload-" + index}
                  onPress={() => clearUpload(index)}
                >
                  <X size={16} />
                </Pressable>
              </View>
            ))}
            </div>
          </div>
        )}
        {attachmentNotice && (
          <Text className="chat-composer__notice">{attachmentNotice}</Text>
        )}
        {attachmentCapabilityNotice && (
          <Text className="chat-composer__capability" role="status" data-testid="chat-attachment-capability">
            {attachmentCapabilityNotice}
          </Text>
        )}
        {uploadLimitError && (
          <Text className="chat-composer__notice" role="status" data-testid="chat-attachment-limit">
            {uploadLimitError}
          </Text>
        )}
        {newSendRequired && (
          <button type="button" onClick={() => setDrafts((all) => ({ ...all, [selectedLane]: {
            ...all[selectedLane], replyTo: null, requiresNewSend: undefined,
          } }))}>Use draft as a new message</button>
        )}
        {replyLimitError && (
          <Text className="chat-composer__notice" role="status" data-testid="chat-reply-limit">
            {replyLimitError}
          </Text>
        )}
        <View
          className={
            "chat-composer__bar " +
            (!relayReachable || !lane?.online ? "chat-composer__bar--offline" : "")
          }
        >
          <Pressable
            className="chat-composer__attach"
            accessibilityLabel="Attach a file"
            onPress={() => fileRef.current?.click()}
            disabled={
              laneUploads.length >= limit
            }
          >
            <FilePlus2 size={19} />
          </Pressable>
          <input
            ref={fileRef}
            className="chat-file-input"
            type="file"
            multiple={limit > 1}
            accept={lane?.attachment_kinds?.length
              ? lane.attachment_kinds.map((kind) =>
                  kind === "image" ? "image/*" : kind === "video" ? "video/*" : "*/*",
                ).join(",")
              : undefined}
            onChange={selectFile}
            aria-label="Choose a photo, video or file"
          />
          <TextInput
            className="chat-composer__input"
            value={text}
            onChangeText={setDraft}
            onSubmitEditing={() => void send()}
            placeholder={
              !relayReachable ? "Write an unsent draft…" : lane?.online
                ? "Message " + lane.name + "…"
                : "Draft for " + (lane?.name ?? "this lane") + " while offline…"
            }
            multiline
            maxLength={12000}
            accessibilityLabel="Write a message"
          />
          {(canCompose || quote) && (
            <Pressable
              className="chat-composer__cancel"
              accessibilityLabel="Clear unsent draft"
              onPress={() => cancelDraft()}
            >
              <X size={17} />
            </Pressable>
          )}
          <Pressable
            className={
              "chat-composer__send " +
              (canSend ? "chat-composer__send--ready" : "")
            }
            accessibilityLabel="Send message"
            disabled={!canSend}
            onPress={() => void send()}
          >
            <Send size={17} />
          </Pressable>
        </View>
        <View className="chat-composer__bottom">
          <Text className="chat-composer__hint">
            {!relayReachable ? "Draft only · destination not verified" : lane?.online
              ? "Return to send · Shift + Return for a new line"
              : "Offline · send to queue here, then confirm when online"}
          </Text>
          <Text className="chat-composer__privacy">
            {!relayReachable ? "Draft stored on this computer" : lane?.kind === "imessage"
              ? "Sent through Messages"
              : "Sent to this destination"}
          </Text>
        </View>
      </div></>}
    </View>
  );
}
