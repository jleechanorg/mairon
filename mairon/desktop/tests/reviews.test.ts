import { test } from "node:test";
import assert from "node:assert/strict";
import { cardKey, decisionPayload, requiresHumanDecision, decodeCard, decodeSnapshot, reviewFacts, currentReviewCard } from "../src/model.ts";
test("approval retains the full displayed revision", () => {
  const card = {
    repository: "example/project",
    title: "Review",
    head: "a".repeat(40),
    number: 10,
    decisions: true,
    url: "",
    workflow: "review",
    evidence: [],
  };
  assert.equal(decisionPayload(card, "approve").workflow, card.workflow);
  assert.equal(decisionPayload(card, "approve").head, card.head);
  assert.notEqual(cardKey(card), cardKey({ ...card, head: "b".repeat(40) }));
  assert.throws(() =>
    decisionPayload({ ...card, head: "a".repeat(7) }, "approve"),
  );
  assert.throws(() =>
    decisionPayload({ ...card, decisions: false }, "approve"),
  );
});

test("Queue counts only current explicit human decisions that this repo enables", () => {
  const card = {
    repository: "example/project", title: "Review", head: "a".repeat(40),
    number: 10, decisions: true, url: "", workflow: "review", evidence: [],
  };
  assert.equal(requiresHumanDecision({ ...card, needsDecision: true }), true);
  assert.equal(requiresHumanDecision({ ...card, needsDecision: false }), false);
  assert.equal(requiresHumanDecision({ ...card, needsDecision: true, decisions: false }), false);
  assert.equal(requiresHumanDecision({ ...card, needsDecision: true, decision: "approved" }), false);
  assert.equal(requiresHumanDecision(card), false);
});

const legacy = {
  repository: "example/project", title: "Review", head: "a".repeat(40),
  number: 10, decisions: true, url: "", workflow: "review", evidence: [],
};

test("legacy and null wire metadata are unknown, not zero", () => {
  for (const raw of [legacy, { ...legacy, keyDetail: null, prodLoc: null, blockers: null }]) {
    const card = decodeSnapshot({ cards: [raw], history: [], errors: [] }).cards[0];
    assert.equal(card.prodLoc, undefined);
    assert.deepEqual(reviewFacts(card), { decision: "Read only", reportedVerdict: undefined, proof: "unknown", keyDetail: "unknown", prodLoc: "unknown", blockers: [] });
  }
});

test("full card preserves explicit delta, detail and every blocker", () => {
  const blockers = [
    { kind: "auth", label: "Permission required" },
    { kind: "hold", label: "Owner hold" },
    { kind: "ci", label: "Desktop build failed" },
    { kind: "conflict", label: "Base conflict" },
    { kind: "ci", label: "Simulator failed" },
  ];
  const raw = { ...legacy, needsDecision: true, evidence: ["receipt"], keyDetail: "Exact-head check", prodLoc: { added: 12, deleted: 3 }, blockers };
  const card = decodeCard(raw);
  assert.deepEqual(reviewFacts(card), { decision: "Decision requested", reportedVerdict: undefined, proof: "Evidence supplied · see review details", keyDetail: "Exact-head check", prodLoc: "+12 / −3", blockers });
  assert.equal(card.prodLoc?.added, 12);
  assert.equal(requiresHumanDecision(card), true);
  assert.equal(decisionPayload(card, "approve").head, raw.head);
});

test("explicit zero LOC stays zero and malformed metadata is rejected", () => {
  assert.equal(reviewFacts(decodeCard({ ...legacy, prodLoc: { added: 0, deleted: 0 } })).prodLoc, "+0 / −0");
  for (const bad of [{ prodLoc: { added: 0 } }, { prodLoc: { added: "0", deleted: 0 } }, { blockers: [{ kind: "ci" }] }, { keyDetail: 3 }]) {
    assert.throws(() => decodeSnapshot({ cards: [{ ...legacy, ...bad }], history: [], errors: [] }));
  }
});

test("supplied media counts as evidence without claiming verified proof", () => {
  const card = decodeCard({ ...legacy, media: [{ lane: "instinct", turnID: "synthetic", attachments: [{ kind: "image", id: "synthetic" }] }] });
  assert.equal(reviewFacts(card).proof, "Evidence supplied · see review details");
  assert.equal(reviewFacts(decodeCard({ ...legacy, media: null })).proof, "unknown");
});

test("decision is consistent with Swift, including whitespace and read-only requests", () => {
  assert.equal(reviewFacts(decodeCard({ ...legacy, decisions: false, needsDecision: true })).decision, "Read only");
  assert.equal(reviewFacts(decodeCard({ ...legacy, decision: "  ", needsDecision: true })).decision, "Decision requested");
  assert.equal(reviewFacts(decodeCard({ ...legacy, decision: " approved " })).decision, "approved");
});

test("same-head refreshed drawer uses current facts without switching revision or workflow", () => {
  const old = decodeCard({ ...legacy, needsDecision: true });
  const updated = decodeCard({ ...legacy, needsDecision: true, blockers: [{ kind: "ci", label: "New failure" }] });
  const otherRevision = { ...updated, head: "b".repeat(40) };
  const otherWorkflow = { ...updated, workflow: "different" };
  assert.equal(currentReviewCard([otherRevision, otherWorkflow], old), undefined);
  const current = currentReviewCard([otherRevision, otherWorkflow, updated], old)!;
  assert.deepEqual(reviewFacts(current).blockers, [{ kind: "ci", label: "New failure" }]);
  assert.deepEqual(decisionPayload(current, "approve"), decisionPayload(old, "approve"));
  assert.throws(() => decodeSnapshot({ cards: [], history: [null], errors: [] }));
});

test("reported verdict is backward compatible, bounded by Unicode code points, and never grants authority", () => {
  for (const raw of [legacy, {...legacy, verdict: null}, {...legacy, verdict: ""}, {...legacy, verdict: " \t\n"}]) {
    assert.equal(reviewFacts(decodeCard(raw)).reportedVerdict, undefined);
  }
  assert.equal(decodeCard({...legacy, verdict: null}).verdict, undefined);
  const limit = "🟢".repeat(120);
  assert.equal(decodeCard({...legacy, verdict: limit}).verdict, limit);
  for (const verdict of [5, false, {}, [], "x".repeat(121), "🟢".repeat(121)]) {
    assert.throws(() => decodeCard({...legacy, verdict}));
  }
  const readOnly = decodeCard({...legacy, decisions: false, needsDecision: true, verdict: " APPROVED "});
  assert.equal(reviewFacts(readOnly).reportedVerdict, "APPROVED");
  assert.equal(reviewFacts(readOnly).decision, "Read only");
  assert.equal(reviewFacts(readOnly).proof, "unknown");
  assert.equal(requiresHumanDecision(readOnly), false);
  assert.throws(() => decisionPayload(readOnly, "approve"));
  const recorded = decodeCard({...legacy, decision: "approved", verdict: "WITHHELD"});
  assert.equal(reviewFacts(recorded).decision, "approved");
  assert.equal(reviewFacts(recorded).reportedVerdict, "WITHHELD");
  assert.deepEqual(decisionPayload(recorded, "approve"), decisionPayload(decodeCard(legacy), "approve"));
  assert.equal("verdict" in decisionPayload(recorded, "approve"), false);
});
