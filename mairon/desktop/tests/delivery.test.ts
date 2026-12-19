import { test } from "node:test";
import assert from "node:assert/strict";
import type { ChatTurn } from "../src/chatState.ts";
import { deliveryCause, failedDeliveryState, mergeTurn, shouldPollTurn, withoutTurn } from "../src/chatState.ts";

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

test("upgrade quarantines stored external Reply and media until an authoritative receipt", async () => {
  const { blockedExternalReplyTarget, externalTargetsAvailable, loadComposer, loadTurns, saveTurns } = await import("../src/chatState.ts");
  const old: ChatTurn = {
    id: "old", lane: "dot", text: "Original draft", reply: "Stored reply", state: "replied", createdAt: 1,
    messageId: "stale-message", replyId: "stale-reply", media: [{ id: "stale-file", kind: "file" }],
  };
  const quote = { lane: "dot", kind: "reply_id" as const, id: "stale-reply", text: "Old quote" };
  const keep = { lane: "mac", kind: "reply_id" as const, id: "stale-reply", text: "Other lane quote" };
  const data = new Map([
    ["mairon.desktop.chat.v1", JSON.stringify({ dot: [old], instinct: [{ ...old, lane: "instinct" }] })],
    ["mairon.desktop.composer.v1", JSON.stringify({ drafts: { dot: { text: "Keep draft", replyTo: quote } }, quotes: { dot: quote, mac: keep } })],
  ]);
  const saved = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  Object.defineProperty(globalThis, "localStorage", { configurable: true, value: {
    getItem: (key: string) => data.get(key) ?? null,
    setItem: (key: string, value: string) => data.set(key, value),
  } });
  try {
    const turns = loadTurns();
    const pending = turns.dot[0];
    assert.equal(pending.externalHistory, "unchecked");
    assert.equal(pending.reply, "Stored reply");
    assert.equal(shouldPollTurn(pending), false, "settled legacy turns must not enter indefinite polling");
    assert.equal(externalTargetsAvailable(pending), false);
    assert.equal(externalTargetsAvailable(turns.instinct[0]), true);
    assert.equal(blockedExternalReplyTarget(turns, quote), true);
    assert.equal(blockedExternalReplyTarget(turns, keep), false);
    assert.deepEqual(loadComposer(turns), { drafts: { dot: { text: "Keep draft", replyTo: null } }, quotes: { dot: null, mac: keep } });

    const archived = mergeTurn(pending, { state: "replied", archived: true, reply: "Archived reply" });
    const unavailable = mergeTurn(pending, { externalHistory: "unavailable" });
    const checked = mergeTurn(pending, {
      state: "replied", externalHistory: "verified", reply: "Authoritative reply",
      messageId: undefined, replyId: "fresh-reply", media: [],
    });
    assert.equal(archived.reply, "Archived reply");
    assert.equal(archived.replyId, undefined);
    assert.equal(archived.messageId, undefined);
    assert.equal(archived.media, undefined);
    assert.equal(unavailable.reply, pending.reply);
    assert.equal(externalTargetsAvailable(unavailable), false);
    assert.equal(checked.messageId, undefined);
    assert.equal(checked.replyId, "fresh-reply");
    assert.deepEqual(checked.media, []);
    assert.equal(checked.reply, "Authoritative reply");
    assert.equal(saveTurns({ dot: [unavailable, checked, archived] }), true);
    assert.deepEqual(loadTurns().dot.map((turn) => [turn.externalHistory, externalTargetsAvailable(turn)]),
      [["unavailable", false], ["verified", true], [undefined, false]]);
  } finally {
    if (saved) Object.defineProperty(globalThis, "localStorage", saved);
    else Reflect.deleteProperty(globalThis, "localStorage");
  }
});
