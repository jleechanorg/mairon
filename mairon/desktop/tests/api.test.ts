import { test } from "node:test";
import assert from "node:assert/strict";
import { chat, work } from "../src/api.ts";

const ID = "12345678-1234-4234-8234-123456789abc";

function reply(status: number, body: object) {
  globalThis.fetch = async () =>
    new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

async function failure(call: Promise<unknown>) {
  try {
    await call;
  } catch (error) {
    return error as Error & { status: number; notSent: boolean };
  }
  assert.fail("expected the request to fail");
}

test("a bound Instinct offline refusal keeps the exact rubric wording without reflecting raw errors", async () => {
  const sent = { op: "send", id: ID, lane: "instinct", text: "fixture" };
  const receipt = { error: "destination is offline", not_sent: true, id: ID, lane: "instinct" };
  reply(503, receipt);
  const exact = await failure(chat(sent));
  assert.equal(exact.status, 503);
  assert.equal(exact.notSent, true);
  assert.equal(exact.message, "destination is offline");
  reply(503, { ...receipt, error: "synthetic private diagnostic" });
  assert.equal((await failure(chat(sent))).message, "Offline · not sent");
  reply(503, { ...receipt, id: "deadbeef-1234-4234-8234-123456789abc" });
  const unbound = await failure(chat(sent));
  assert.equal(unbound.notSent, false);
  assert.equal(unbound.message, "Could not confirm the response (503).");
  reply(503, { ...receipt, lane: "dot" });
  assert.equal((await failure(chat({ ...sent, lane: "dot" }))).message, "Offline · not sent");
});

test("a destination change refused before dispatch is not sent and says why", async () => {
  reply(409, { error: "Destination changed. Select it again.", not_sent: true, id: ID, lane: "dot" });
  const error = await failure(chat({ op: "send", id: ID, lane: "dot", text: "hi" }));
  assert.equal(error.status, 409);
  assert.equal(error.notSent, true);
  assert.equal(error.message, "Destination changed. Select it again.");
});

test("a 409 without a matching not_sent receipt stays unconfirmed", async () => {
  reply(409, { error: "This message ID already belongs to another payload" });
  const error = await failure(chat({ op: "send", id: ID, lane: "dot", text: "hi" }));
  assert.equal(error.notSent, false);
  reply(409, { error: "Destination changed. Select it again.", not_sent: true, id: ID, lane: "other" });
  assert.equal((await failure(chat({ op: "send", id: ID, lane: "dot", text: "hi" }))).notSent, false);
});

test("a work-API 409 keeps the review revision wording", async () => {
  reply(409, { error: "stale" });
  const error = await failure(work({ op: "decide" }));
  assert.equal(error.message, "The revision changed. Refresh to review the latest commit.");
});

test("chat requests outwait the desktop proxy; work requests keep their short bound", async () => {
  // server.py CHAT_UPSTREAM_TIMEOUT covers a Dot ping (45 s) then send (120 s).
  const original = AbortSignal.timeout;
  const seen: number[] = [];
  AbortSignal.timeout = (ms: number) => (seen.push(ms), original.call(AbortSignal, ms));
  try {
    reply(200, {});
    await chat({ op: "send", id: ID, lane: "dot", text: "hi" });
    await work({ op: "list" });
  } finally {
    AbortSignal.timeout = original;
  }
  assert.ok(seen[0] > 175_000, `chat timeout ${seen[0]} ms`);
  assert.equal(seen[1], 45_000);
});

test("a non-OK response whose body is JSON null still fails cleanly", async () => {
  reply(503, null as unknown as object);
  const error = await failure(chat({ op: "send", id: ID, lane: "dot", text: "hi" }));
  assert.equal(error.status, 503);
  assert.equal(error.notSent, false);
});

test("blank 409 not_sent error falls back to 'Not sent' and array error bodies normalize cleanly", async () => {
  for (const badError of ["", "   "]) {
    reply(409, { error: badError, not_sent: true, id: ID, lane: "dot" });
    const err = await failure(chat({ op: "send", id: ID, lane: "dot", text: "hi" }));
    assert.equal(err.status, 409);
    assert.equal(err.notSent, true);
    assert.equal(err.message, "Not sent");
  }
  reply(503, ["not-an-object"] as unknown as object);
  const arrErr = await failure(chat({ op: "send", id: ID, lane: "dot", text: "hi" }));
  assert.equal(arrErr.status, 503);
  assert.equal(arrErr.notSent, false);
  assert.deepEqual((arrErr as Error & { body: unknown }).body, {});
});
