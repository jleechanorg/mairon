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
