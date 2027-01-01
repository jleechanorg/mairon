import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import {
  emptyConversationState,
  reduceConversation,
  summarizeRoute,
  type ConversationAction,
  type ConversationState,
} from "../src/conversationReducer.ts";

type FixtureExpect = {
  active_route?: string;
  epoch?: string | null;
  cursor?: string | null;
  stale?: boolean;
  last_error?: string | null;
  draft_text?: string | null;
  draft_sending_turn_id?: string | null;
  outbox_count?: number;
  entry_count?: number;
  retracted_guids?: string[];
  turn_states?: Record<string, string>;
  send_attempts?: Record<string, number>;
  poll_count?: Record<string, number>;
  auto_retry_allowed?: Record<string, boolean>;
  entry_text?: Record<string, string | null>;
  reply_excerpt?: Record<string, string | null>;
};

type FixtureFile = {
  schema_version: number;
  scenarios: {
    name: string;
    initial_route: string;
    steps: { action: ConversationAction; expect?: FixtureExpect }[];
  }[];
};

const fixture: FixtureFile = JSON.parse(
  readFileSync(new URL("../../fixtures/conversation-contract.json", import.meta.url), "utf8"),
);

test("shared bd-ur1u conversation contract fixture schema v1", () => {
  assert.equal(fixture.schema_version, 1);
  assert.ok(fixture.scenarios.length >= 8);

  for (const scenario of fixture.scenarios) {
    let state: ConversationState = emptyConversationState(scenario.initial_route);
    for (const [idx, step] of scenario.steps.entries()) {
      const snapshotBefore = JSON.stringify(state);
      const next = reduceConversation(state, step.action);
      // Pure reducer: input state must never be mutated.
      assert.equal(JSON.stringify(state), snapshotBefore, `${scenario.name} step ${idx} mutated input`);
      state = next;

      if (!step.expect) continue;
      const summary = summarizeRoute(state);
      for (const [key, expected] of Object.entries(step.expect)) {
        if (
          key === "turn_states" ||
          key === "send_attempts" ||
          key === "poll_count" ||
          key === "auto_retry_allowed" ||
          key === "entry_text" ||
          key === "reply_excerpt"
        ) {
          const actualMap = summary[key] as Record<string, unknown>;
          for (const [id, value] of Object.entries(expected as Record<string, unknown>)) {
            assert.equal(actualMap[id], value, `${scenario.name} step ${idx} ${key}[${id}]`);
          }
        } else {
          assert.deepEqual(
            summary[key as keyof typeof summary],
            expected,
            `${scenario.name} step ${idx} ${key}`,
          );
        }
      }
    }
  }
});

test("restart roundtrip converts in-flight sending turn to uncertain without auto-retry", () => {
  let state = emptyConversationState("instinct");
  state = reduceConversation(state, {
    type: "begin_send",
    route: "instinct",
    turn_id: "t-inflight",
    text: "hello",
    created_at: 10,
  });
  state = reduceConversation(state, {
    type: "update_turn",
    route: "instinct",
    turn_id: "t-inflight",
    state: "sending",
  });
  const roundtripped: ConversationState = JSON.parse(JSON.stringify(state));
  const recovered = reduceConversation(roundtripped, { type: "recover_after_restart" });
  const summary = summarizeRoute(recovered);
  assert.equal(summary.turn_states["t-inflight"], "uncertain");
  assert.equal(summary.auto_retry_allowed["t-inflight"], false);
});

test("duplicate begin_send with same turn_id is idempotent", () => {
  let state = emptyConversationState("instinct");
  state = reduceConversation(state, {
    type: "begin_send",
    route: "instinct",
    turn_id: "t-dup",
    text: "once",
    created_at: 1,
  });
  const again = reduceConversation(state, {
    type: "begin_send",
    route: "instinct",
    turn_id: "t-dup",
    text: "once",
    created_at: 2,
  });
  assert.equal(again, state);
  assert.equal(summarizeRoute(again).send_attempts["t-dup"], 1);
});

test("explicit not_sent permits retry while uncertain forbids it", () => {
  let state = emptyConversationState("instinct");
  state = reduceConversation(state, {
    type: "begin_send",
    route: "instinct",
    turn_id: "t-notsent",
    text: "retry me",
    created_at: 1,
  });
  state = reduceConversation(state, {
    type: "update_turn",
    route: "instinct",
    turn_id: "t-notsent",
    state: "not_sent",
    error: "chat_target",
  });
  assert.equal(summarizeRoute(state).auto_retry_allowed["t-notsent"], true);
});
