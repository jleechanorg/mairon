import assert from "node:assert/strict";
import { test } from "node:test";
import {
  appRows,
  AppHistoryChanged,
  collectAppHistory,
  waitForAppReply,
  type AppEntry,
} from "../src/appHistory.ts";

const ID_1 = "00000000-0000-0000-0000-000000000001";
const ID_2 = "00000000-0000-0000-0000-000000000002";
const REV = "fixture-rev-1";

const makeEntry = (overrides: Partial<AppEntry> = {}): AppEntry => ({
  id: ID_1,
  accepted_at: 100,
  parent_id: null,
  parent_kind: null,
  state: "accepted",
  text: "hello",
  answer: null,
  ...overrides,
});

test("waitForAppReply reproduces default two-wait cutoff and supports bounded extended observation", async () => {
  const defaultWaits: number[] = [];
  const defaultDone = await waitForAppReply(
    ID_1,
    REV,
    async (ms) => {
      defaultWaits.push(ms);
      return { id: ID_1, revision: REV, state: defaultWaits.length < 3 ? "pending" : "replied" };
    },
    () => true,
  );
  assert.equal(defaultDone, false);
  assert.deepEqual(defaultWaits, [6000, 6000]);

  const extendedWaits: number[] = [];
  const extendedDone = await waitForAppReply(
    ID_1,
    REV,
    async (ms) => {
      extendedWaits.push(ms);
      return { id: ID_1, revision: REV, state: extendedWaits.length < 3 ? "pending" : "replied" };
    },
    () => true,
    { maxAttempts: 3, waitMs: 1500 },
  );
  assert.equal(extendedDone, true);
  assert.deepEqual(extendedWaits, [1500, 1500, 1500]);
});

test("waitForAppReply handles removed, mismatches, invalid states, cancellation, and invalid options", async () => {
  assert.equal(
    await waitForAppReply(ID_1, REV, async () => ({ id: ID_1, revision: REV, state: "removed" }), () => true),
    true,
  );
  assert.equal(
    await waitForAppReply(ID_1, REV, async () => ({ id: ID_2, revision: REV, state: "replied" }), () => true),
    false,
  );
  assert.equal(
    await waitForAppReply(ID_1, REV, async () => ({ id: ID_1, revision: REV, state: "unknown" }), () => true),
    false,
  );
  assert.equal(
    await waitForAppReply(ID_1, REV, async () => null, () => true),
    false,
  );

  let active = true;
  let calls = 0;
  assert.equal(
    await waitForAppReply(
      ID_1,
      REV,
      async () => {
        calls += 1;
        active = false;
        return { id: ID_1, revision: REV, state: "pending" };
      },
      () => active,
      { maxAttempts: 4 },
    ),
    false,
  );
  assert.equal(calls, 1);

  const fallbackWaits: number[] = [];
  await waitForAppReply(
    ID_1,
    REV,
    async (ms) => {
      fallbackWaits.push(ms);
      return { id: ID_1, revision: REV, state: "pending" };
    },
    () => true,
    { maxAttempts: 0, waitMs: -10 },
  );
  assert.deepEqual(fallbackWaits, [6000, 6000]);
});

test("collectAppHistory rejects duplicate IDs, cursor loops, empty next pages, bad parents, and stale reads", async () => {
  let called = false;
  await assert.rejects(
    collectAppHistory(REV, async () => {
      called = true;
      return {};
    }, () => false),
    AppHistoryChanged,
  );
  assert.equal(called, false);

  await assert.rejects(
    collectAppHistory(REV, async () => ({ revision: "wrong", snapshot: "s1", entries: [], next: null }), () => true),
    AppHistoryChanged,
  );

  const entry1 = makeEntry();
  await assert.rejects(
    collectAppHistory(
      REV,
      async (cursor) => ({
        revision: REV,
        snapshot: "s1",
        entries: [entry1],
        next: cursor ? null : "c-1",
      }),
      () => true,
    ),
    /Duplicate saved message/,
  );

  await assert.rejects(
    collectAppHistory(
      REV,
      async (cursor) => ({
        revision: REV,
        snapshot: "s1",
        entries: [makeEntry({ id: cursor ? ID_2 : ID_1 })],
        next: "c-loop",
      }),
      () => true,
    ),
    /Invalid saved conversation cursor/,
  );

  await assert.rejects(
    collectAppHistory(
      REV,
      async () => ({ revision: REV, snapshot: "s1", entries: [], next: "c-empty" }),
      () => true,
    ),
    /Invalid saved conversation cursor/,
  );

  await assert.rejects(
    collectAppHistory(
      REV,
      async () => ({ revision: REV, snapshot: "s1", entries: [entry1], next: "x".repeat(257) }),
      () => true,
    ),
    /Invalid saved conversation/,
  );

  await assert.rejects(
    collectAppHistory(
      REV,
      async () => ({
        revision: REV,
        snapshot: "s1",
        entries: [makeEntry({ parent_id: ID_2, parent_kind: null })],
        next: null,
      }),
      () => true,
    ),
    /Invalid saved reply/,
  );
});

test("appRows retains parent cycles and self-parents without dropping entries and tie-breaks by id", () => {
  const rows = appRows([
    makeEntry({ id: ID_2, accepted_at: 10, parent_id: ID_1, parent_kind: "reply_id" }),
    makeEntry({ id: ID_1, accepted_at: 10, parent_id: ID_2, parent_kind: "reply_id" }),
  ]);
  assert.deepEqual(rows.map((r) => r.entry.id), [ID_1, ID_2]);
  assert.equal(rows[0].unavailableParent, true);

  const selfParent = appRows([
    makeEntry({ id: ID_1, accepted_at: 5, parent_id: ID_1, parent_kind: "message_id" }),
  ]);
  assert.equal(selfParent.length, 1);
  assert.equal(selfParent[0].depth, 0);
  assert.equal(selfParent[0].unavailableParent, true);
});
