import { test } from "node:test";
import assert from "node:assert/strict";
import { cardKey, decisionPayload, requiresHumanDecision, decodeCard, decodeSnapshot, reviewFacts, currentReviewCard, reviewDetailSelection } from "../src/model.ts";
test("approval retains the full displayed revision", () => {
  const card = {
    repository: "example/project",
    title: "Review",
    head: "a".repeat(40),
    number: 10,
    decisions: true,
    needsDecision: true,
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

test("decision payload independently requires an explicit pending human decision", () => {
  const invalid = [
    legacy,
    {...legacy, needsDecision: null},
    {...legacy, needsDecision: false, verdict: "APPROVED"},
    {...legacy, needsDecision: true, decisions: false},
    {...legacy, needsDecision: true, decision: "approve"},
    {...legacy, needsDecision: true, decision: "request changes"},
    {...legacy, needsDecision: true, decision: ""},
    {...legacy, needsDecision: true, decision: "  "},
  ];
  for (const action of ["approve", "request changes"] as const) {
    for (const raw of invalid) {
      assert.throws(() => decisionPayload(decodeCard(raw), action));
    }
    const pending = decodeCard({...legacy, needsDecision: true, decision: null});
    assert.equal(decisionPayload(pending, action).action, action);
  }
});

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

test("present blank decision is unavailable and never becomes a pending request", () => {
  assert.equal(reviewFacts(decodeCard({ ...legacy, decisions: false, needsDecision: true })).decision, "Read only");
  for (const decision of ["", "  ", "\t\n"]) {
    const card = decodeCard({ ...legacy, decision, needsDecision: true });
    assert.equal(card.decision, decision); // never normalize into absent authority
    assert.equal(reviewFacts(card).decision, "Decision unavailable");
    assert.equal(requiresHumanDecision(card), false);
    assert.throws(() => decisionPayload(card, "approve"), /Decision unavailable/);
    assert.equal(reviewFacts({ ...card, decisions: false }).decision, "Decision unavailable");
  }
  for (const decision of [undefined, null]) {
    const card = decodeCard({ ...legacy, decision, needsDecision: true });
    assert.equal(reviewFacts(card).decision, "Decision requested");
    assert.equal(requiresHumanDecision(card), true);
  }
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
  assert.throws(() => decisionPayload(recorded, "approve"));
  const pending = decodeCard({...legacy, needsDecision: true});
  const reported = decodeCard({...legacy, needsDecision: true, verdict: "WITHHELD"});
  assert.deepEqual(decisionPayload(reported, "approve"), decisionPayload(pending, "approve"));
  assert.equal("verdict" in decisionPayload(reported, "approve"), false);
});

test("historic drawer fallback cannot expose stale proof or decision authority", () => {
  const selected = decodeCard({...legacy, needsDecision: true, evidence: ["old receipt"],
    media: [{lane: "instinct", turnID: "synthetic", attachments: [{kind: "image", id: "old"}]}]});
  const updated = decodeCard({...selected, evidence: ["current receipt"]});
  const mismatches = [
    [],
    [{...updated, head: "b".repeat(40)}],
    [{...updated, workflow: "other"}],
  ];
  for (const cards of mismatches) {
    const detail = reviewDetailSelection(cards, selected, true);
    assert.equal(detail.card, selected);
    assert.equal(detail.current, false);
    assert.equal(reviewFacts(detail.card, detail.current).proof, "unknown");
    assert.equal(reviewFacts(detail.card, detail.current).decision, "Decision unavailable");
  }
  const staleExact = reviewDetailSelection([updated], selected, false);
  assert.equal(staleExact.card, updated);
  assert.equal(staleExact.current, false);
  assert.equal(reviewFacts(staleExact.card, staleExact.current).proof, "unknown");
  const fresh = reviewDetailSelection([updated], selected, true);
  assert.equal(fresh.card, updated);
  assert.equal(fresh.current, true);
  assert.equal(reviewFacts(fresh.card, fresh.current).proof, "Evidence supplied · see review details");
  assert.equal(reviewFacts(fresh.card, fresh.current).decision, "Decision requested");
});

test("negative production LOC counts are rejected by decodeCard and decodeSnapshot", () => {
  for (const badLoc of [
    { added: -1, deleted: 0 },
    { added: 0, deleted: -1 },
    { added: -5, deleted: -2 },
    { added: 1.5, deleted: 0 },
  ]) {
    assert.throws(() => decodeCard({ ...legacy, prodLoc: badLoc }), /Invalid production LOC/);
    assert.throws(
      () => decodeSnapshot({ cards: [{ ...legacy, prodLoc: badLoc }], history: [], errors: [] }),
      /Invalid production LOC/,
    );
  }
});
