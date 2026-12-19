import assert from "node:assert/strict";
import test from "node:test";
import { decodeLanes, LaneDiscoveryFlight, LANE_DISCOVERY_DEADLINE_MS } from "../src/laneDiscovery.ts";

test("a manual refresh or timer tick does not supersede a late valid discovery", () => {
  const gate = new LaneDiscoveryFlight();
  const first = gate.begin()!;
  assert.ok(first);
  assert.ok(LANE_DISCOVERY_DEADLINE_MS > 15_000);
  assert.equal(gate.begin(), null);
  assert.equal(gate.begin(), null);
  assert.equal(gate.owns(first), true);
  gate.finish(first);
  assert.ok(gate.begin());
});

test("unmount aborts the request and ignores its late result without releasing newer ownership", () => {
  const gate = new LaneDiscoveryFlight();
  const first = gate.begin()!;
  gate.cancel();
  assert.equal(first.signal.aborted, true);
  assert.equal(gate.owns(first), false);
  const next = gate.begin()!;
  gate.finish(first);
  assert.equal(gate.owns(next), true);
  gate.finish(next);
  assert.equal(gate.owns(next), false);
});

const instinct = { id: "instinct", name: "Instinct", kind: "imessage", online: true, revision: "a".repeat(64) };

test("discovery rejects duplicate identities and malformed decision-driving fields before publication", () => {
  assert.deepEqual(decodeLanes({ lanes: [instinct] }), [instinct]);
  assert.deepEqual(decodeLanes({ lanes: [] }), []);
  assert.throws(() => decodeLanes({lanes: [instinct, {...instinct, name: "Another recipient"}]}), /Invalid destinations/);
  for (const malformed of [null, {...instinct, id: "bad/id"}, {...instinct, online: "true"},
    {...instinct, attachments: 1}, {...instinct, max_attachments: 21}, {...instinct, revision: 42},
    {...instinct, attachment_kinds: ["zip"]}, {...instinct, threaded_replies: "true"},
    {...instinct, app_history: []}, {...instinct, account_name: {name: "Different account"}},
    {...instinct, transcript_scope: {account: "looks valid"}}]) {
    assert.throws(() => decodeLanes({lanes: [malformed]}), /Invalid destinations/);
  }
});
