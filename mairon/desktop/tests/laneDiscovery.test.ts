import assert from "node:assert/strict";
import test from "node:test";
import { decodeCompleteLanes, decodeInstinctBootstrap, decodeLanes, LaneDiscoveryFlight,
  INSTINCT_BOOTSTRAP_DEADLINE_MS, LANE_DISCOVERY_DEADLINE_MS } from "../src/laneDiscovery.ts";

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

test("cold bootstrap requires an explicit narrow receipt and retains truthful offline status", () => {
  const scope = { scope: "instinct", lanes: [instinct] };
  assert.equal(decodeInstinctBootstrap(scope).revision, instinct.revision);
  assert.equal(decodeInstinctBootstrap({ ...scope, lanes: [{ ...instinct, online: false }] }).online, false);
  assert.ok(INSTINCT_BOOTSTRAP_DEADLINE_MS < LANE_DISCOVERY_DEADLINE_MS);
  assert.throws(() => decodeCompleteLanes(scope));
  assert.deepEqual(decodeCompleteLanes({ lanes: [instinct] }), [instinct]);
  for (const malformed of [{ lanes: [instinct] }, { ...scope, scope: "other" }, { ...scope, extra: true },
    { ...scope, lanes: [] }, { ...scope, lanes: [{ ...instinct, revision: undefined }] },
    { ...scope, lanes: [{ ...instinct, name: "Corrupt lane" }] },
    { ...scope, lanes: [instinct, { ...instinct, id: "other", kind: "https" }] }]) {
    assert.throws(() => decodeInstinctBootstrap(malformed));
  }
  const safe = decodeInstinctBootstrap({ ...scope, lanes: [{ ...instinct, app_history: true,
    threaded_replies: true, account_name: "Fixture", transcript_scope: { lane: "instinct", contract: "v1",
      account: "a", conversation: "c", epoch: "e", pairingGeneration: "p", provenanceBinding: "b", revision: instinct.revision } }] });
  for (const key of ["app_history", "threaded_replies", "account_name", "transcript_scope"]) assert.ok(!(key in safe));
});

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
