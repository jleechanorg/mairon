export type DeliveryState =
  | "queued"
  | "sending"
  | "not_sent"
  | "uncertain"
  | "pending"
  | "replied";

export type ReplyRef = {
  guid: string;
  excerpt: string | null;
};

export type ConversationEntry = {
  guid: string;
  ts: number;
  text: string | null;
  retracted: boolean;
  reply_to: ReplyRef | null;
};

export type ConversationDraft = {
  text: string;
  replyTo: string | null;
  sendingTurnId?: string;
};

export type OutboxTurn = {
  id: string;
  route: string;
  text: string;
  createdAt: number;
  state: DeliveryState;
  epoch?: string;
  reply?: string | null;
  error?: string;
  sendAttempts: number;
  pollCount: number;
  autoRetryAllowed: boolean;
};

export type RouteState = {
  route: string;
  epoch: string | null;
  cursor: string | null;
  stale: boolean;
  lastError: string | null;
  draft: ConversationDraft | null;
  outbox: Record<string, OutboxTurn>;
  entries: Record<string, ConversationEntry>;
  retractedGuids: string[];
};

export type ConversationState = {
  activeRoute: string;
  routes: Record<string, RouteState>;
};

export type ConversationAction =
  | { type: "select_route"; route: string }
  | {
      type: "set_draft";
      route: string;
      text: string;
      reply_to: string | null;
      sending_turn_id?: string;
    }
  | {
      type: "begin_send";
      route: string;
      turn_id: string;
      text: string;
      created_at: number;
      epoch?: string;
    }
  | {
      type: "update_turn";
      route: string;
      turn_id: string;
      state: DeliveryState;
      reply?: string | null;
      error?: string;
      epoch?: string;
    }
  | {
      type: "observe_turn";
      route: string;
      turn_id: string;
      state: DeliveryState;
      reply?: string | null;
      error?: string;
      epoch?: string;
    }
  | {
      type: "apply_page";
      route: string;
      epoch: string;
      cursor: string;
      entries: ConversationEntry[];
    }
  | { type: "scan_failed"; route: string; reason: string }
  | { type: "recover_after_restart" };

const STATE_RANK: Record<DeliveryState, number> = {
  queued: 0,
  sending: 1,
  not_sent: 2,
  uncertain: 3,
  pending: 4,
  replied: 5,
};

export function emptyRouteState(route: string): RouteState {
  return {
    route,
    epoch: null,
    cursor: null,
    stale: false,
    lastError: null,
    draft: null,
    outbox: {},
    entries: {},
    retractedGuids: [],
  };
}

export function emptyConversationState(activeRoute = "instinct"): ConversationState {
  return {
    activeRoute,
    routes: {
      [activeRoute]: emptyRouteState(activeRoute),
    },
  };
}

function getRoute(state: ConversationState, route: string): RouteState {
  return state.routes[route] ?? emptyRouteState(route);
}

function withRoute(state: ConversationState, routeState: RouteState): ConversationState {
  return {
    ...state,
    routes: {
      ...state.routes,
      [routeState.route]: routeState,
    },
  };
}

function redactRetiredQuotes(
  entries: Record<string, ConversationEntry>,
  retracted: Set<string>,
): Record<string, ConversationEntry> {
  const next: Record<string, ConversationEntry> = {};
  for (const [guid, entry] of Object.entries(entries)) {
    const replyTo = entry.reply_to;
    if (replyTo && replyTo.excerpt !== null && retracted.has(replyTo.guid)) {
      next[guid] = { ...entry, reply_to: { guid: replyTo.guid, excerpt: null } };
    } else {
      next[guid] = entry;
    }
  }
  return next;
}

function applyTurnTransition(
  existing: OutboxTurn,
  nextState: DeliveryState,
  opts: { reply?: string | null; error?: string; epoch?: string; isObservation: boolean },
): OutboxTurn {
  const pollCount = opts.isObservation ? existing.pollCount + 1 : existing.pollCount;
  if (STATE_RANK[nextState] < STATE_RANK[existing.state]) {
    return opts.isObservation ? { ...existing, pollCount } : existing;
  }
  if (existing.state === "replied") {
    return opts.isObservation ? { ...existing, pollCount } : existing;
  }
  const autoRetryAllowed = nextState === "not_sent";
  return {
    ...existing,
    state: nextState,
    pollCount,
    autoRetryAllowed,
    epoch: opts.epoch ?? existing.epoch,
    reply: nextState === "replied" ? (opts.reply ?? existing.reply ?? null) : existing.reply,
    error: opts.error ?? (nextState === "replied" ? undefined : existing.error),
  };
}

/**
 * Pure route-scoped conversation state machine for bd-ur1u contract verification.
 * Never mutates inputs, never triggers network calls, and never silently retries
 * uncertain deliveries or copies drafts/turns across routes.
 */
export function reduceConversation(
  state: ConversationState,
  action: ConversationAction,
): ConversationState {
  switch (action.type) {
    case "select_route": {
      const routeState = getRoute(state, action.route);
      return {
        ...withRoute(state, routeState),
        activeRoute: action.route,
      };
    }

    case "set_draft": {
      const routeState = getRoute(state, action.route);
      const draft: ConversationDraft = {
        text: action.text,
        replyTo: action.reply_to,
        ...(action.sending_turn_id ? { sendingTurnId: action.sending_turn_id } : {}),
      };
      return withRoute(state, { ...routeState, draft });
    }

    case "begin_send": {
      const routeState = getRoute(state, action.route);
      // Idempotent reservation: never duplicate an existing turn ID on the same route.
      if (routeState.outbox[action.turn_id]) {
        return state;
      }
      const turn: OutboxTurn = {
        id: action.turn_id,
        route: action.route,
        text: action.text,
        createdAt: action.created_at,
        state: "queued",
        ...(action.epoch ? { epoch: action.epoch } : {}),
        sendAttempts: 1,
        pollCount: 0,
        autoRetryAllowed: false,
      };
      const draft: ConversationDraft | null = routeState.draft
        ? { ...routeState.draft, sendingTurnId: action.turn_id }
        : null;
      return withRoute(state, {
        ...routeState,
        draft,
        outbox: {
          ...routeState.outbox,
          [turn.id]: turn,
        },
      });
    }

    case "update_turn":
    case "observe_turn": {
      const routeState = getRoute(state, action.route);
      const existing = routeState.outbox[action.turn_id];
      if (!existing) {
        return state;
      }
      const updated = applyTurnTransition(existing, action.state, {
        reply: action.reply,
        error: action.error,
        epoch: action.epoch,
        isObservation: action.type === "observe_turn",
      });
      return withRoute(state, {
        ...routeState,
        outbox: {
          ...routeState.outbox,
          [updated.id]: updated,
        },
      });
    }

    case "apply_page": {
      const routeState = getRoute(state, action.route);
      const epochChanged = routeState.epoch !== null && routeState.epoch !== action.epoch;
      const baseEntries = epochChanged ? {} : { ...routeState.entries };
      const retracted = new Set<string>(epochChanged ? [] : routeState.retractedGuids);
      for (const incoming of action.entries) {
        if (incoming.retracted) retracted.add(incoming.guid);
      }
      for (const incoming of action.entries) {
        if (!incoming.retracted && retracted.has(incoming.guid)) {
          continue;
        }
        baseEntries[incoming.guid] = incoming.retracted
          ? { ...incoming, text: null, retracted: true }
          : { ...incoming };
      }
      return withRoute(state, {
        ...routeState,
        epoch: action.epoch,
        cursor: action.cursor,
        stale: false,
        lastError: null,
        entries: redactRetiredQuotes(baseEntries, retracted),
        retractedGuids: [...retracted].sort(),
      });
    }

    case "scan_failed": {
      const routeState = getRoute(state, action.route);
      // Preserve cached history, cursor, and draft; mark route stale.
      return withRoute(state, {
        ...routeState,
        stale: true,
        lastError: action.reason,
      });
    }

    case "recover_after_restart": {
      const nextRoutes: Record<string, RouteState> = {};
      for (const [routeId, routeState] of Object.entries(state.routes)) {
        const nextOutbox: Record<string, OutboxTurn> = {};
        for (const [turnId, turn] of Object.entries(routeState.outbox)) {
          if (turn.state === "sending") {
            nextOutbox[turnId] = { ...turn, state: "uncertain", autoRetryAllowed: false };
          } else {
            nextOutbox[turnId] = { ...turn };
          }
        }
        // Only clear a draft when a same-route durable turn owns its sendingTurnId.
        const matchedDraft =
          routeState.draft?.sendingTurnId && nextOutbox[routeState.draft.sendingTurnId]
            ? null
            : routeState.draft;
        nextRoutes[routeId] = {
          ...routeState,
          draft: matchedDraft,
          outbox: nextOutbox,
        };
      }
      return {
        ...state,
        routes: nextRoutes,
      };
    }
  }
}

export function summarizeRoute(state: ConversationState, route = state.activeRoute) {
  const r = getRoute(state, route);
  const turnStates: Record<string, DeliveryState> = {};
  const sendAttempts: Record<string, number> = {};
  const pollCount: Record<string, number> = {};
  const autoRetryAllowed: Record<string, boolean> = {};
  for (const turn of Object.values(r.outbox)) {
    turnStates[turn.id] = turn.state;
    sendAttempts[turn.id] = turn.sendAttempts;
    pollCount[turn.id] = turn.pollCount;
    autoRetryAllowed[turn.id] = turn.autoRetryAllowed;
  }
  const entryText: Record<string, string | null> = {};
  const replyExcerpt: Record<string, string | null> = {};
  for (const entry of Object.values(r.entries)) {
    entryText[entry.guid] = entry.text;
    if (entry.reply_to) replyExcerpt[entry.guid] = entry.reply_to.excerpt;
  }
  return {
    active_route: state.activeRoute,
    epoch: r.epoch,
    cursor: r.cursor,
    stale: r.stale,
    last_error: r.lastError,
    draft_text: r.draft ? r.draft.text : null,
    draft_sending_turn_id: r.draft?.sendingTurnId ?? null,
    outbox_count: Object.keys(r.outbox).length,
    entry_count: Object.keys(r.entries).length,
    retracted_guids: r.retractedGuids,
    turn_states: turnStates,
    send_attempts: sendAttempts,
    poll_count: pollCount,
    auto_retry_allowed: autoRetryAllowed,
    entry_text: entryText,
    reply_excerpt: replyExcerpt,
  };
}
