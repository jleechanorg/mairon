import assert from "node:assert/strict";
import test from "node:test";
import { LaneDiscoveryFlight, LANE_DISCOVERY_DEADLINE_MS } from "../src/laneDiscovery.ts";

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
