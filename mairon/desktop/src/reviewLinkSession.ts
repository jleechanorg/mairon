import { decodeCard, type Card } from "./model.ts";
import { mergeThread, parseThreadPage, type ThreadItem, type ThreadPage, type ThreadState, type ThreadMode } from "./chatState.ts";
import type { NegotiatedReadback } from "./syncedReplyReadback.ts";

type Scope = NegotiatedReadback["scope"];
type Identity = Pick<Card, "repository" | "number" | "head" | "workflow">;
type Bound = Readonly<{ row: string; card: Card }>;
export type ReviewRequest = Readonly<{ scope: Scope | null; generation: number; routeGeneration: number }>;
export type ReviewBindings = Readonly<{ scope: Scope | null; rows: ReadonlyMap<string, Bound> }>;
const scopeKeys = ["lane", "account", "conversation", "epoch", "revision", "pairingGeneration", "provenanceBinding"] as const;
const contract = "scope-receipts-v1";
const object = (value: unknown): value is Record<string, unknown> =>
  value !== null && typeof value === "object" && !Array.isArray(value);
function validScope(value: unknown): value is Scope {
  return object(value) && value.lane === "instinct" &&
    scopeKeys.every(k => typeof value[k] === "string" && value[k].trim() !== "") &&
    typeof value.revision === "string" && /^[a-f0-9]{64}$/.test(value.revision) &&
    typeof value.provenanceBinding === "string" && /^[a-f0-9]{64}$/.test(value.provenanceBinding);
}
function sameScope(a: Scope | null, b: Scope | null): boolean {
  return a === null || b === null ? a === b : scopeKeys.every(k => a[k] === b[k]);
}
function identity(value: unknown): value is Identity {
  return object(value) && typeof value.repository === "string" &&
    /^[A-Za-z0-9_.-]{1,100}\/[A-Za-z0-9_.-]{1,100}$/.test(value.repository) &&
    !value.repository.split("/").some(p => p === "." || p === "..") &&
    typeof value.number === "number" && Number.isSafeInteger(value.number) && value.number > 0 &&
    typeof value.head === "string" && /^[a-f0-9]{40}([a-f0-9]{24})?$/i.test(value.head) &&
    typeof value.workflow === "string" && value.workflow.trim() !== "" && value.workflow.length <= 120;
}
const key = (i: Identity) => JSON.stringify([i.repository, i.number, i.head, i.workflow]);
const rowKey = (row: ThreadItem) => JSON.stringify(row); // shared parser normalizes row fields
const eligible = (row: ThreadItem) => !row.from_me && !row.retracted && !row.edited && !row.truncated &&
  /^[A-Za-z0-9][A-Za-z0-9:._-]{0,255}$/.test(row.guid) &&
  !row.guid.startsWith("turn:") && !row.guid.startsWith("placeholder:");
function uniqueRows(rows: readonly ThreadItem[]) {
  const result = new Map<string, ThreadItem | null>();
  for (const row of rows) result.set(row.guid, result.has(row.guid) ? null : row);
  return result;
}

function decodeBindings(raw: unknown, page: ThreadPage, visible: readonly ThreadItem[], scope: Scope | null): ReviewBindings {
  const rows = new Map<string, Bound>();
  const empty = {scope, rows};
  if (!scope || !object(raw) || raw.stale !== false || raw.reset !== false ||
      raw.has_more !== false || page.epoch !== scope.epoch) return empty;
  const snapshot = raw.review_links;
  if (!object(snapshot) || snapshot.complete !== true || !validScope(snapshot.scope) ||
      (snapshot.scope as unknown as Record<string, unknown>).contract !== contract ||
      !sameScope(scope, snapshot.scope) || !Array.isArray(snapshot.links) || snapshot.links.length > 100 ||
      !Array.isArray(snapshot.cards) || snapshot.cards.length > 100) return empty;
  const cards = new Map<string, Card | null>();
  for (const rawCard of snapshot.cards) {
    try {
      const card = decodeCard(rawCard);
      if (!identity(card) || card.decisions || card.needsDecision || card.url !== `https://github.com/${card.repository}/pull/${card.number}` ||
          (card.prodLoc && (card.prodLoc.added < 0 || card.prodLoc.deleted < 0))) return empty;
      const id = key(card);
      cards.set(id, cards.has(id) ? null : card);
    } catch { return empty; }
  }
  const pageRows = uniqueRows(page.items), loaded = uniqueRows(visible);
  const seen = new Set<string>(), duplicate = new Set<string>();
  for (const link of snapshot.links) {
    const guid = object(link) ? link.row_guid : undefined;
    if (typeof guid !== "string" || !identity(link)) return empty;
    if (seen.has(guid)) duplicate.add(guid);
    seen.add(guid);
  }
  for (const link of snapshot.links as (Identity & { row_guid: string })[]) {
    const guid = link.row_guid, row = loaded.get(guid), candidate = pageRows.get(guid);
    const card = cards.get(key(link));
    if (duplicate.has(guid) || !row || !eligible(row) || !card ||
        (pageRows.has(guid) && (!candidate || rowKey(candidate) !== rowKey(row)))) continue;
    rows.set(guid, {row: rowKey(row), card});
  }
  return empty;
}

// Caller-owned ephemeral read authority; never serialized with ThreadState.
export class ReviewLinkSession {
  private scope: Scope | null = null;
  private generation = 0;
  private routeGeneration = 0;
  private routeKey = "";

  bind(scope: Scope | null, routeKey = ""): ReviewBindings | undefined {
    const next = validScope(scope) ? Object.freeze({...scope}) : null;
    if (sameScope(this.scope, next) && this.routeKey === routeKey) return undefined;
    this.scope = next;
    this.routeKey = routeKey;
    this.routeGeneration++;
    return this.clear();
  }

  clear(): ReviewBindings {
    this.generation++;
    return {scope: this.scope, rows: new Map()};
  }

  request(): ReviewRequest {
    return {scope: this.scope, generation: this.generation, routeGeneration: this.routeGeneration};
  }

  sameRoute(request: ReviewRequest): boolean {
    return request.routeGeneration === this.routeGeneration && sameScope(request.scope, this.scope);
  }

  owns(request: ReviewRequest): boolean {
    return this.sameRoute(request) && request.generation === this.generation;
  }

  accept(raw: unknown, page: ThreadPage, visible: readonly ThreadItem[], request: ReviewRequest,
         earlier = false): ReviewBindings | undefined {
    if (!this.owns(request)) return undefined;
    // Earlier and foreground can overlap: earlier-first must not invalidate an in-flight
    // foreground; foreground completion supersedes any older still-pending earlier read.
    if (!earlier) this.generation++;
    return decodeBindings(raw, page, visible, this.scope);
  }
}

// Gate the physical transcript before merging or persisting. An old same-route
// earlier success can still add history, but an old partial/error cannot revoke
// a newer foreground result. No page from another route can update cursors.
export function prepareThreadPage(raw: unknown, state: ThreadState, mode: ThreadMode,
                                  request: ReviewRequest, session: ReviewLinkSession, reset: boolean) {
  if (!session.sameRoute(request) || (mode !== "before" && !session.owns(request)))
    return {kind: "ignored"} as const;
  let page: ThreadPage;
  try { page = parseThreadPage(raw); }
  catch (error) {
    if (!session.owns(request)) return {kind: "ignored"} as const;
    throw error;
  }
  if (page.stale || page.reset || (request.scope && page.epoch !== request.scope.epoch) ||
      (mode !== "newest" && state.epoch !== null && state.epoch !== page.epoch)) {
    if (!session.owns(request)) return {kind: "ignored"} as const;
    return {kind: "invalid", page} as const;
  }
  const next = mergeThread(reset && mode === "newest"
    ? {...state, after: null, before: null, hasEarlier: false} : state, page, mode);
  return {kind: "applied", page, next} as const;
}

export function reviewCardFor(bindings: ReviewBindings, row: ThreadItem, scope: Scope | null,
                              epoch: string | null, withdrawn: readonly string[]): Card | undefined {
  if (!scope || !sameScope(bindings.scope, scope) || epoch !== scope.epoch ||
      !eligible(row) || withdrawn.includes(row.guid)) return undefined;
  const bound = bindings.rows.get(row.guid);
  return bound?.row === rowKey(row) ? bound.card : undefined;
}
