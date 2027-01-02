import { test } from "node:test";
import assert from "node:assert/strict";
import type { ChatTurn } from "../src/chatState.ts";
import { deliveryCause, failedDeliveryState, mergeTurn, shouldPollTurn, turnDeliveryLabel, withoutTurn } from "../src/chatState.ts";

test("Instinct labels distinguish relay acceptance and reply without inferring delivery", () => {
  assert.equal(turnDeliveryLabel("instinct", "pending"), "Accepted · awaiting reply");
  assert.equal(turnDeliveryLabel("instinct", "replied"), "Replied");
  assert.equal(turnDeliveryLabel("instinct", "uncertain"), "Delivery unconfirmed");
  assert.equal(turnDeliveryLabel("instinct", "failed"), "Not sent");
  assert.equal(turnDeliveryLabel("instinct", "replied", true), "Archived");
  assert.equal(turnDeliveryLabel("mac", "pending"), "Sent");
  assert.equal(turnDeliveryLabel("mac", "replied"), "Sent");
});

test("a 409 on a submitted reply is not_sent only with a matching not_sent receipt", () => {
  assert.equal(failedDeliveryState(true, { status: 409 }), "uncertain");
  assert.equal(failedDeliveryState(true, { status: 409, notSent: true }), "not_sent");
  assert.equal(failedDeliveryState(true, { status: 502 }), "uncertain");
  assert.equal(failedDeliveryState(false, { status: 502 }), "not_sent");
  assert.equal(failedDeliveryState(true, { status: 422 }), "not_sent");
});

test("canceling a turn on a lane with no stored turns does not throw", () => {
  assert.deepEqual(withoutTurn({}, "dot", "a"), { dot: [] });
  const turn = { id: "a", lane: "dot" } as never;
  assert.deepEqual(withoutTurn({ dot: [turn] }, "dot", "a"), { dot: [] });
});


test("a confirmed adapter failure supersedes pending and retains its cause across stale receipts", () => {
  const sent: ChatTurn = { id: "a", lane: "instinct", text: "fixture", createdAt: 1, state: "pending" };
  const diagnostic = { kind: "chat_target", exit: 7, message: "private@example.invalid" };
  const error = deliveryCause(diagnostic);
  assert.equal(error, "Messages could not find the configured conversation. Exit 7.");
  const failed = mergeTurn(sent, { state: "failed", error });
  assert.equal(failed.state, "failed");
  assert.equal(mergeTurn(failed, { state: "pending", error: undefined }), failed);
  assert.equal(deliveryCause({ kind: "private@example.invalid" }), undefined);
});


test("archived external receipts stop polling and remove cached provider targets", () => {
  const old: ChatTurn = {
    id: "a", lane: "dot", text: "fixture", state: "pending", createdAt: 1,
    messageId: "old-message", replyId: "old-reply", revision: "old-revision",
    media: [{ id: "old-media", kind: "image" }],
  };
  assert.equal(shouldPollTurn(old), true);
  const archived = mergeTurn(old, { state: "uncertain", archived: true });
  assert.deepEqual(archived, {
    id: old.id, lane: old.lane, text: old.text, createdAt: old.createdAt,
    state: "uncertain", archived: true, reply: null,
  });
  assert.equal(shouldPollTurn(archived), false);
  assert.equal(mergeTurn(archived, { state: "replied", replyId: "unbound" }), archived);
  const replied = mergeTurn(old, { state: "replied", archived: true, reply: "archived fixture" });
  assert.equal(replied.reply, "archived fixture");
  assert.equal(replied.replyId, undefined);
});

test("upgrade keeps a bounded cohort and never trusts external targets from storage", async () => {
  const { blockedExternalReplyTarget, externalTargetsAvailable, loadComposer, loadTurns, saveTurns } = await import("../src/chatState.ts");
  const old: ChatTurn = {
    id: "old", lane: "dot", text: "Original draft", reply: "Stored reply", state: "replied", createdAt: 100,
    messageId: "stale-message", replyId: "stale-reply", media: [{ id: "stale-file", kind: "file" }],
  };
  const quote = { lane: "dot", kind: "reply_id" as const, id: "stale-reply", text: "Old quote" };
  const keep = { lane: "mac", kind: "reply_id" as const, id: "stale-reply", text: "Other lane quote" };
  const cache = [...Array.from({ length: 19 }, (_, i) => ({ ...old, id: String(i), createdAt: i,
    messageId: `message-${i}`, replyId: `reply-${i}` })), old];
  const data = new Map([
    ["mairon.desktop.chat.v1", JSON.stringify({ dot: cache, instinct: [{ ...old, lane: "instinct" }] })],
    ["mairon.desktop.composer.v1", JSON.stringify({ drafts: { dot: { text: "Keep draft", replyTo: quote } }, quotes: { dot: quote, mac: keep } })],
  ]);
  const saved = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  Object.defineProperty(globalThis, "localStorage", { configurable: true, value: {
    getItem: (key: string) => data.get(key) ?? null,
    setItem: (key: string, value: string) => data.set(key, value),
  } });
  try {
    const turns = loadTurns();
    const pending = turns.dot.at(-1)!;
    assert.equal(pending.externalHistory, "unchecked");
    assert.equal(pending.externalHistoryCohort, true);
    assert.equal(pending.reply, "Stored reply");
    assert.equal(shouldPollTurn(pending), false, "settled legacy turns must not enter indefinite polling");
    assert.equal(externalTargetsAvailable(pending, "old-route"), false);
    assert.equal(externalTargetsAvailable(turns.instinct[0]), true);
    assert.equal(blockedExternalReplyTarget(turns, quote), true);
    assert.equal(blockedExternalReplyTarget(turns, keep), false);
    assert.deepEqual(loadComposer(turns), { drafts: { dot: { text: "Keep draft", replyTo: null, requiresNewSend: true } }, quotes: { dot: null, mac: keep } });
    assert.equal(turns.dot.filter((turn) => turn.externalHistoryCohort).length, 16);
    assert.equal(turns.dot.filter((turn) => turn.externalHistory === "outside-limit").length, 4);

    const archived = mergeTurn(pending, { state: "replied", archived: true, reply: "Archived reply" });
    const session = { ...old, id: "new", externalHistory: "session" as const, externalHistoryRevision: "route-A" };
    assert.equal(archived.reply, "Archived reply");
    assert.equal(archived.externalHistoryCohort, true);
    assert.equal(archived.replyId, undefined);
    assert.equal(archived.messageId, undefined);
    assert.equal(archived.media, undefined);
    assert.equal(externalTargetsAvailable(session, "route-A"), true);
    assert.equal(externalTargetsAvailable(session, "route-B"), false);
    assert.equal(saveTurns({ dot: [...turns.dot.slice(0, -1), archived, session] }), true);
    const restarted = loadTurns().dot;
    assert.equal(restarted.filter((turn) => turn.externalHistoryCohort).length, 16, "archived rows consume their original slots");
    assert.equal(restarted.filter((turn) => turn.externalHistory === "unchecked").length, 15);
    assert.equal(externalTargetsAvailable(restarted.at(-1)!, "route-A"), false, "saved route-only session is not fresh credential proof");
  } finally {
    if (saved) Object.defineProperty(globalThis, "localStorage", saved);
    else Reflect.deleteProperty(globalThis, "localStorage");
  }
});

test("loadComposer ignores array storage values for root, drafts, and quotes", async () => {
  const { loadComposer } = await import("../src/chatState.ts");
  const saved = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  const run = (raw: string) => {
    Object.defineProperty(globalThis, "localStorage", { configurable: true, value: {
      getItem: (key: string) => (key === "mairon.desktop.composer.v1" ? raw : null),
      setItem: () => {},
    } });
    return loadComposer({});
  };
  try {
    assert.deepEqual(run(JSON.stringify([{ text: "bad" }])), { drafts: {}, quotes: {} });
    assert.deepEqual(run(JSON.stringify({ drafts: [{ text: "bad" }], quotes: [{ text: "bad" }] })), { drafts: {}, quotes: {} });
  } finally {
    if (saved) Object.defineProperty(globalThis, "localStorage", saved);
    else Reflect.deleteProperty(globalThis, "localStorage");
  }
});
