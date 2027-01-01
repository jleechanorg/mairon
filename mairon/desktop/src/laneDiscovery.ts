import type { NegotiatedReadback } from "./syncedReplyReadback";

export type Lane = {
  revision?: string;
  id: string;
  name: string;
  kind: string;
  online: boolean;
  attachments?: boolean;
  multiple_attachments?: boolean;
  max_attachments?: number;
  attachment_kinds?: string[];
  threaded_replies?: boolean;
  app_history?: boolean;
  external_history_verification?: "archive-aware-v1";
  account_name?: string;
  account_email?: string;
  transcript_scope?: NegotiatedReadback["scope"] & { contract: string };
};

const destinationId = /^[a-zA-Z0-9_-]{1,64}$/;
const revisionToken = /^[a-f0-9]{64}$/;
const optionalBooleans = ["attachments", "multiple_attachments", "threaded_replies", "app_history"] as const;
const attachmentKinds = new Set(["image", "video", "file"]);

function object(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function validLane(lane: unknown): lane is Lane {
  if (!object(lane) || typeof lane.id !== "string" || !destinationId.test(lane.id) ||
      typeof lane.name !== "string" || !lane.name.trim() || typeof lane.online !== "boolean" ||
      (lane.id === "instinct" ? lane.kind !== "imessage" : lane.kind !== "https" && lane.kind !== "dot")) return false;
  if (optionalBooleans.some(key => lane[key] !== undefined && typeof lane[key] !== "boolean")) return false;
  if (lane.external_history_verification !== undefined &&
      (lane.id === "instinct" || lane.external_history_verification !== "archive-aware-v1")) return false;
  const revision = lane.revision;
  if (revision !== undefined && (typeof revision !== "string" || !revisionToken.test(revision))) return false;
  const max = lane.max_attachments;
  if (max !== undefined && (typeof max !== "number" || !Number.isInteger(max) || max < 0 || max > 20)) return false;
  const kinds = lane.attachment_kinds;
  if (kinds !== undefined && (!Array.isArray(kinds) || kinds.some(kind => !attachmentKinds.has(kind)))) return false;
  if (["account_name", "account_email"].some(key => lane[key] !== undefined && typeof lane[key] !== "string")) return false;
  const scope = lane.transcript_scope;
  if (scope !== undefined && (!object(scope) || lane.id !== "instinct" || scope.lane !== "instinct" ||
        scope.revision !== revision || typeof revision !== "string" ||
        ["contract", "account", "conversation", "epoch", "pairingGeneration", "provenanceBinding"].some(key =>
          typeof scope[key] !== "string" || !scope[key].trim()))) return false;
  return true;
}

/** All-or-nothing: a partly malformed discovery cannot change identity or send capability. */
export function decodeLanes(raw: unknown): Lane[] {
  if (!object(raw) || !Array.isArray(raw.lanes)) throw new Error("Invalid destinations");
  const ids = new Set<string>();
  const lanes: Lane[] = [];
  for (const lane of raw.lanes) {
    if (!validLane(lane) || ids.has(lane.id)) throw new Error("Invalid destinations");
    ids.add(lane.id);
    lanes.push(lane);
  }
  return lanes;
}

export function decodeCompleteLanes(raw: unknown): Lane[] {
  if (object(raw) && "scope" in raw) throw new Error("Invalid complete destinations");
  return decodeLanes(raw);
}

/** Reject a legacy full roster, even if it happens to contain only Instinct. */
export function decodeInstinctBootstrap(raw: unknown): Lane {
  if (!object(raw) || raw.scope !== "instinct" || Object.keys(raw).length !== 2) {
    throw new Error("Invalid Instinct bootstrap");
  }
  const lanes = decodeLanes(raw);
  const lane = lanes[0];
  if (lanes.length !== 1 || lane.id !== "instinct" || lane.name !== "Instinct" || !lane.revision) {
    throw new Error("Invalid Instinct bootstrap");
  }
  // The initial composer has one verified route. Defer account, saved-history and
  // transcript-negotiation metadata to complete discovery and its existing fences.
  const { id, name, kind, online, revision, attachments, multiple_attachments, max_attachments, attachment_kinds } = lane;
  return { id, name, kind, online, revision, attachments, multiple_attachments, max_attachments, attachment_kinds };
}

/** Coalesce automatic and manual discovery while a request is in flight. */
export class LaneDiscoveryFlight {
  #active: AbortController | null = null;

  begin(): AbortController | null {
    if (this.#active) return null;
    const request = new AbortController();
    this.#active = request;
    return request;
  }

  owns(request: AbortController): boolean { return this.#active === request; }

  finish(request: AbortController): void {
    if (this.owns(request)) this.#active = null;
  }

  cancel(): void {
    const request = this.#active;
    this.#active = null;
    request?.abort();
  }
}

// The live proxy has taken 17s on a valid discovery. A send or a long-poll
// still uses its own existing deadline in api.ts.
export const LANE_DISCOVERY_DEADLINE_MS = 20_000;
export const INSTINCT_BOOTSTRAP_DEADLINE_MS = 6_000;
