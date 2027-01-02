export type Job = {
  id: string;
  host: string;
  submitted_host?: string;
  kind: string;
  status: string;
  payload: string;
  updated_at: number;
  evidence?: unknown[];
  instinct_note?: string;
};
export type Attachment = {
  kind: "image" | "video";
  label?: string;
  id: string;
};
export type ProdLoc = { added: number; deleted: number };
export type ReviewBlocker = { kind: string; label: string };
export type Card = {
  repository: string;
  title: string;
  head: string;
  url: string;
  number: number;
  decisions: boolean;
  needsDecision?: boolean;
  decision?: string;
  verdict?: string;
  workflow: string;
  keyDetail?: string;
  prodLoc?: ProdLoc;
  blockers?: ReviewBlocker[];
  evidence: string[];
  media?: { lane: string; turnID: string; attachments: Attachment[] }[];
};
export type Decision = Pick<Card, "repository" | "number" | "head"> & {
  action: string;
  at: number;
};
export type Snapshot = { cards: Card[]; history: Decision[]; errors: string[] };
export const cardKey = (c: Pick<Card, "repository" | "number" | "head">) =>
  c.repository + "#" + c.number + "@" + c.head;
export const requiresHumanDecision = (c: Card) =>
  c.needsDecision === true && c.decisions && c.decision == null;
export const active = (j: Job) =>
  ["running", "claimed", "stop_requested"].includes(j.status);
export const decisionPayload = (
  c: Card,
  action: "approve" | "request changes",
) => {
  if (!requiresHumanDecision(c))
    throw new Error("Decision unavailable for this review.");
  if (!/^[a-f0-9]{40}([a-f0-9]{24})?$/i.test(c.head))
    throw new Error("A current full revision is required.");
  return {
    op: "decide",
    workflow: c.workflow,
    repository: c.repository,
    number: c.number,
    head: c.head,
    action,
  };
};

const object = (value: unknown): value is Record<string, unknown> =>
  value !== null && typeof value === "object" && !Array.isArray(value);
const strings = (value: unknown): value is string[] =>
  Array.isArray(value) && value.every((item) => typeof item === "string");
const integer = (value: unknown): value is number =>
  typeof value === "number" && Number.isSafeInteger(value);

export function decodeCard(value: unknown): Card {
  if (!object(value) || typeof value.repository !== "string" ||
      typeof value.title !== "string" || typeof value.head !== "string" ||
      typeof value.url !== "string" || !integer(value.number) || value.number <= 0 ||
      typeof value.decisions !== "boolean" || typeof value.workflow !== "string" ||
      !strings(value.evidence) ||
      (value.needsDecision != null && typeof value.needsDecision !== "boolean") ||
      (value.decision != null && typeof value.decision !== "string") ||
      (value.verdict != null && (typeof value.verdict !== "string" || Array.from(value.verdict).length > 120)) ||
      (value.keyDetail != null && typeof value.keyDetail !== "string")) {
    throw new Error("Invalid review card");
  }
  const loc = value.prodLoc;
  if (loc != null && (!object(loc) || !integer(loc.added) || !integer(loc.deleted)))
    throw new Error("Invalid production LOC");
  const blockers = value.blockers;
  if (blockers != null && (!Array.isArray(blockers) || !blockers.every((item) =>
    object(item) && typeof item.kind === "string" && typeof item.label === "string")))
    throw new Error("Invalid review blockers");
  const media = value.media;
  if (media != null && (!Array.isArray(media) || !media.every((group) =>
    object(group) && typeof group.lane === "string" && typeof group.turnID === "string" &&
    Array.isArray(group.attachments) && group.attachments.every((item) =>
      object(item) && (item.kind === "image" || item.kind === "video") &&
      typeof item.id === "string" && (item.label == null || typeof item.label === "string")))))
    throw new Error("Invalid review media");
  // Like the Swift client, missing and null metadata mean absent, not zero.
  return {
    ...value,
    repository: value.repository, title: value.title, head: value.head,
    url: value.url, number: value.number, decisions: value.decisions,
    workflow: value.workflow, evidence: value.evidence,
    needsDecision: value.needsDecision ?? false,
    decision: value.decision ?? undefined,
    verdict: value.verdict ?? undefined,
    keyDetail: value.keyDetail ?? undefined,
    prodLoc: loc ?? undefined,
    blockers: blockers ?? undefined,
    media: media ?? undefined,
  } as Card;
}

export function decodeSnapshot(value: unknown): Snapshot {
  if (!object(value) || !Array.isArray(value.cards) ||
      !Array.isArray(value.history) || !value.history.every((item) =>
        object(item) && typeof item.repository === "string" && integer(item.number) && item.number > 0 &&
        typeof item.head === "string" && typeof item.action === "string" && integer(item.at)) || !strings(value.errors))
    throw new Error("Invalid review snapshot");
  return { cards: value.cards.map(decodeCard), history: value.history as Decision[], errors: value.errors };
}

export function currentReviewCard(cards: Card[], selected: Card): Card | undefined {
  return cards.find((card) => cardKey(card) === cardKey(selected) && card.workflow === selected.workflow);
}

/** Keep the originally selected identity visible, but a cached/removed
 * revision is not current authority to open review evidence. */
export function reviewDetailSelection(cards: Card[], selected: Card, ready: boolean) {
  const currentCard = currentReviewCard(cards, selected);
  return { card: currentCard ?? selected, current: ready && currentCard !== undefined };
}

export function reviewFacts(card: Card, current = true) {
  const decision = card.decision != null
    ? card.decision.trim() || "Decision unavailable"
    : card.needsDecision && card.decisions ? "Decision requested" : "Read only";
  return {
    decision: current ? decision : "Decision unavailable",
    reportedVerdict: card.verdict?.trim() || undefined,
    proof: current && (card.evidence.some((item) => item.trim()) || card.media?.some((item) => item.attachments.length))
      ? "Evidence supplied · see review details" : "unknown",
    keyDetail: card.keyDetail?.trim() || "unknown",
    prodLoc: card.prodLoc ? `+${card.prodLoc.added} / −${card.prodLoc.deleted}` : "unknown",
    blockers: card.blockers ?? [],
  };
}
