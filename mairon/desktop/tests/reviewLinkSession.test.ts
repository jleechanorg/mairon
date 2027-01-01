import assert from "node:assert/strict";
import { test } from "node:test";
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { emptyThread, mergeThread, parseThreadPage, threadList } from "../src/chatState.ts";
import { reviewFacts } from "../src/model.ts";
import { ReviewLinkSession, prepareThreadPage, reviewCardFor } from "../src/reviewLinkSession.ts";

const scope = { lane: "instinct", account: "account", conversation: "conversation",
  epoch: "epoch", pairingGeneration: "pair", provenanceBinding: "b".repeat(64), revision: "a".repeat(64) } as const;
const row = {guid: "G1", ts: 1, from_me: false, text: "ordinary notification", origin: "external"};
const other = {...row, guid: "G2", text: "https://github.com/example/repo/pull/7"};
const identity = {repository: "example/repo", number: 7, head: "f".repeat(40), workflow: "review"};
const card = {...identity, title: "Review fixture", url: "https://github.com/example/repo/pull/7",
  decisions: false, needsDecision: false, evidence: ["receipt"], keyDetail: "Exact revision",
  prodLoc: {added: 0, deleted: 0}, blockers: [{kind: "hold", label: "First"}, {kind: "hold", label: "Second"}]};
const snapshot = {scope: {...scope, contract: "scope-receipts-v1"}, complete: true,
  links: [{row_guid: row.guid, ...identity}], cards: [card]};
function page(overrides: Record<string, unknown> = {}) {
  return {items: [row, other], epoch: scope.epoch, stale: false, reset: false, has_more: false,
    has_earlier: false, next_after: "cursor", prev_before: null, review_links: snapshot, ...overrides};
}
function start(raw = page()) {
  const session = new ReviewLinkSession();
  session.bind(scope);
  const parsed = parseThreadPage(raw);
  const state = mergeThread(emptyThread(), parsed, "newest");
  const rows = threadList(state);
  const bindings = session.accept(raw, parsed, rows, session.request())!;
  return {session, state, rows, bindings};
}

test("only a unique exact visible row gets read-only review facts; no URL/prose inference", () => {
  const {rows, bindings} = start();
  const actual = reviewCardFor(bindings, rows[0], scope, scope.epoch, [])!;
  assert.equal(actual.head, identity.head);
  assert.equal(actual.decisions, false);
  assert.equal(reviewFacts(actual).prodLoc, "+0 / −0");
  assert.deepEqual(reviewFacts(actual).blockers, card.blockers);
  assert.equal(reviewCardFor(bindings, rows[1], scope, scope.epoch, []), undefined);
  assert.equal(reviewCardFor(bindings, {...rows[0], text: "edited"}, scope, scope.epoch, []), undefined);
  assert.equal(reviewCardFor(bindings, {...rows[0], edited: true}, scope, scope.epoch, []), undefined);
  assert.equal(reviewCardFor(bindings, {...rows[0], retracted: true}, scope, scope.epoch, []), undefined);
  assert.equal(reviewCardFor(bindings, rows[0], scope, scope.epoch, [row.guid]), undefined);
  assert.equal(reviewCardFor(bindings, rows[0], {...scope, pairingGeneration: "other"}, scope.epoch, []), undefined);
  assert.equal(reviewCardFor(bindings, rows[0], scope, "other", []), undefined);
  const unknown = start(page({review_links: {...snapshot, cards: [{...card, prodLoc: null, keyDetail: null, blockers: null}]}}));
  assert.equal(reviewFacts(reviewCardFor(unknown.bindings, unknown.rows[0], scope, scope.epoch, [])!).prodLoc, "unknown");
});

test("complete empty poll retains loaded row and complete empty snapshot revokes", () => {
  const {session, rows, state} = start();
  const idle = page({items: []});
  const parsed = parseThreadPage(idle);
  const next = mergeThread(state, parsed, "after");
  const retained = session.accept(idle, parsed, threadList(next), session.request())!;
  assert.ok(reviewCardFor(retained, rows[0], scope, scope.epoch, []));
  assert.equal(JSON.stringify(next).includes("review_links"), false);
  const revoke = page({items: [], review_links: {...snapshot, links: [], cards: []}});
  const cleared = session.accept(revoke, parseThreadPage(revoke), threadList(next), session.request())!;
  assert.equal(cleared.rows.size, 0);
});

test("missing, malformed, partial, stale, reset and mismatched exact scope suppress metadata", () => {
  for (const raw of [
    page({review_links: undefined}), page({review_links: {}}),
    page({review_links: {...snapshot, complete: false}}),
    page({stale: undefined}), page({reset: undefined}), page({has_more: true}),
    page({stale: true}), page({reset: true}), page({epoch: "other"}),
    ...(["account", "conversation", "epoch", "pairingGeneration", "revision", "provenanceBinding"] as const)
      .map(k => page({review_links: {...snapshot, scope: {...snapshot.scope, [k]: "other"}}})),
    page({review_links: {...snapshot, scope: {...snapshot.scope, contract: "other"}}}),
  ]) {
    const {session, rows} = start();
    assert.equal(session.accept(raw, parseThreadPage(raw), rows, session.request())?.rows.size, 0);
  }
});

test("duplicate or conflicting bindings, card identities and invalid rows fail closed", () => {
  for (const links of [
    [snapshot.links[0], snapshot.links[0]], [{...snapshot.links[0], head: "a".repeat(40)}],
    [{...snapshot.links[0], workflow: "other"}], [{...snapshot.links[0], head: "fffffff"}],
    [{...snapshot.links[0], row_guid: "missing"}],
  ]) assert.equal(start(page({review_links: {...snapshot, links}})).bindings.rows.size, 0);
  for (const cards of [[card, card], [{...card, url: "https://elsewhere.test"}], [{...card, prodLoc: {added: -1, deleted: 0}}], [{...card, decisions: true}], [{...card, needsDecision: true}]]) {
    assert.equal(start(page({review_links: {...snapshot, cards}})).bindings.rows.size, 0);
  }
  for (const invalid of [{...row, from_me: true}, {...row, edited: true}, {...row, retracted: true}, {...row, truncated: true}]) {
    assert.equal(start(page({items: [invalid]})).bindings.rows.size, 0);
  }
  const {session, rows} = start();
  assert.equal(session.accept(page(), parseThreadPage(page()), [...rows, rows[0]], session.request())?.rows.size, 0);
});

test("malformed row flags cannot establish a verified binding or merge a foreground page", () => {
  const {session, state, rows, bindings} = start();
  assert.ok(reviewCardFor(bindings, rows[0], scope, scope.epoch, []));
  for (const flag of ["edited", "retracted", "truncated"] as const) {
    const malformed = page({items: [{...row, [flag]: "true"}]});
    assert.throws(() => start(malformed), /Invalid thread page/);
    const previous = structuredClone(state);
    const request = session.request();
    assert.throws(() => prepareThreadPage(malformed, state, "after", request, session, false), /Invalid thread page/);
    assert.deepEqual(state, previous);
    assert.equal(session.owns(request), true); // Chat's current-request error path revokes the bindings.
  }
  for (const value of [undefined, null, false]) {
    const valid = start(page({items: [{...row, edited: value, retracted: value, truncated: value}]}));
    assert.ok(reviewCardFor(valid.bindings, valid.rows[0], scope, scope.epoch, []));
  }
});

test("earlier pages can bind loaded rows but cannot supersede newer foreground or a changed scope", () => {
  const {session, rows} = start();
  const before = session.request(), foreground = session.request();
  const revoke = page({items: [], review_links: {...snapshot, links: [], cards: []}});
  const older = page({items: [row]});
  assert.equal(session.accept(older, parseThreadPage(older), rows, before, true)?.rows.size, 1);
  assert.equal(session.accept(revoke, parseThreadPage(revoke), rows, foreground)?.rows.size, 0);
  assert.equal(session.accept(older, parseThreadPage(older), rows, before, true), undefined);
  const prior = session.request();
  session.bind({...scope, pairingGeneration: "changed"});
  session.bind(scope);
  assert.equal(session.accept(older, parseThreadPage(older), rows, prior), undefined);
  const previous = session.request();
  session.clear();
  assert.equal(session.accept(older, parseThreadPage(older), rows, previous), undefined);
});

test("timeline gate ignores old pair or legacy route completions before merging and saving", () => {
  const {session, state} = start();
  const old = session.request();
  session.bind({...scope, pairingGeneration: "new"}, "new route");
  const currentState = emptyThread(), staleRows = page({items: [{...row, text: "old pairing"}]});
  assert.equal(prepareThreadPage(staleRows, currentState, "newest", old, session, true).kind, "ignored");
  assert.deepEqual(currentState, emptyThread());
  const wrongEpoch = page({epoch: "wrong"});
  assert.equal(prepareThreadPage(wrongEpoch, currentState, "newest", session.request(), session, true).kind, "invalid");
  session.bind(null, "legacy-old");
  const oldLegacy = session.request();
  session.bind(null, "legacy-new");
  assert.equal(prepareThreadPage(staleRows, state, "after", oldLegacy, session, false).kind, "ignored");
  assert.equal(prepareThreadPage(page(), state, "after", session.request(), session, false).kind, "applied");
});

test("late earlier stale, reset, malformed and network failures cannot revoke foreground", () => {
  const {session, state, rows} = start();
  const earlier = session.request(), foreground = session.request();
  const fresh = page({items: []});
  const applied = prepareThreadPage(fresh, state, "after", foreground, session, false);
  assert.equal(applied.kind, "applied");
  const accepted = session.accept(fresh, parseThreadPage(fresh), rows, foreground)!;
  assert.ok(reviewCardFor(accepted, rows[0], scope, scope.epoch, []));
  for (const raw of [page({stale: true}), page({reset: true}), page({epoch: "different"}), null]) {
    assert.equal(prepareThreadPage(raw, state, "before", earlier, session, false).kind, "ignored");
  }
  assert.equal(session.owns(earlier), false); // Chat's network-error gate shares this check.
  assert.equal(prepareThreadPage(page(), state, "before", earlier, session, false).kind, "applied");
  assert.equal(session.accept(page(), parseThreadPage(page()), rows, earlier, true), undefined);
});

test("actual Python relay fixture bytes retain and revoke inline facts without account-wide review authority", () => {
  const program = `
import base64, json, sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / "tests"))
from test_mairon_thread_provenance import ReviewLinkWireTests
fixture = ReviewLinkWireTests("test_exact_wire_and_complete_empty_poll_and_explicit_revocation")
try:
    fixture.setUp()
    def read(**kwargs):
        status, raw = fixture.post({"op": "thread", "lane": "instinct", **kwargs}, raw=True)
        assert status == 200
        return raw
    first = read(**fixture.protocol)
    idle = read(after=json.loads(first)["next_after"], **fixture.protocol)
    fixture.source.observed_reviews = fixture.Snapshot(fixture.route, (), (), True)
    revoked = read(after=json.loads(idle)["next_after"], **fixture.protocol)
    legacy = read()
    assert "send" not in fixture.runner.calls
    print(json.dumps({"scope": vars(fixture.route), "guid": fixture.guid,
                      "pages": [base64.b64encode(raw).decode("ascii") for raw in [first, idle, revoked, legacy]]}))
finally:
    fixture.doCleanups()
`;
  const emitted = JSON.parse(execFileSync("python3", ["-c", program], {
    cwd: fileURLToPath(new URL("../../..", import.meta.url)), encoding: "utf8", timeout: 20000,
  }));
  const raw = emitted.pages.map((bytes: string) => JSON.parse(Buffer.from(bytes, "base64").toString("utf8")));
  const session = new ReviewLinkSession();
  session.bind(emitted.scope);
  let state = emptyThread();
  for (let i = 0; i < raw.length; i++) {
    const parsed = parseThreadPage(raw[i]);
    state = mergeThread(state, parsed, i ? "after" : "newest");
    const rows = threadList(state), candidate = rows.find(r => r.guid === emitted.guid)!;
    const bindings = session.accept(raw[i], parsed, rows, session.request())!;
    const actual = reviewCardFor(bindings, candidate, emitted.scope, emitted.scope.epoch, []);
    if (i < 2) {
      assert.equal(actual?.keyDetail, "Preserves reply target");
      assert.deepEqual(actual?.prodLoc, {added: 0, deleted: 0});
      assert.equal(actual?.blockers?.length, 2);
      assert.equal(actual?.decisions, false);
    } else assert.equal(actual, undefined);
  }
  assert.deepEqual(raw[1].items, []);
  assert.equal(raw[2].review_links.complete, true);
  assert.equal(raw[3].review_links, undefined);
});

test("reported verdict belongs only to the verified row and is withdrawn with its binding", () => {
  const raw = page({review_links: {...snapshot, cards: [{...card, evidence: [], verdict: "WITHHELD"}]}});
  const {session, rows, bindings, state} = start(raw);
  const linked = reviewCardFor(bindings, rows[0], scope, scope.epoch, [])!;
  assert.equal(reviewFacts(linked).reportedVerdict, "WITHHELD");
  assert.equal(reviewFacts(linked).decision, "Read only");
  assert.equal(reviewFacts(linked).proof, "unknown");
  assert.equal(reviewCardFor(bindings, rows[1], scope, scope.epoch, []), undefined);
  assert.equal(reviewCardFor(bindings, {...rows[0], edited: true}, scope, scope.epoch, []), undefined);
  assert.equal(reviewCardFor(bindings, rows[0], {...scope, account: "other"}, scope.epoch, []), undefined);
  for (const verdict of [42, {}, "🟢".repeat(121)]) {
    assert.equal(start(page({review_links: {...snapshot, cards: [{...card, verdict}]}})).bindings.rows.size, 0);
  }
  const revoked = page({items: [], review_links: {...snapshot, cards: [], links: []}});
  const parsed = parseThreadPage(revoked);
  const next = mergeThread(state, parsed, "after");
  const cleared = session.accept(revoked, parsed, threadList(next), session.request())!;
  assert.equal(reviewCardFor(cleared, rows[0], scope, scope.epoch, []), undefined);
});

test("validScope rejects whitespace-only bindings and decodeBindings fails closed on traversal/oversize/reserved guids", () => {
  for (const field of ["account", "conversation", "epoch", "pairingGeneration"] as const) {
    const session = new ReviewLinkSession();
    session.bind({ ...scope, [field]: "   " });
    assert.equal(session.request().scope, null, `expected whitespace ${field} to be rejected by bind`);
    const bad = page({ review_links: { ...snapshot, scope: { ...snapshot.scope, [field]: "   " } } });
    const started = start();
    assert.equal(started.session.accept(bad, parseThreadPage(bad), started.rows, started.session.request())?.rows.size, 0);
  }
  for (const badRepo of ["../repo", "org/..", "org/."]) {
    const badCard = { ...card, repository: badRepo, url: `https://github.com/${badRepo}/pull/${card.number}` };
    const badLink = { ...snapshot.links[0], repository: badRepo };
    assert.equal(start(page({ review_links: { ...snapshot, links: [badLink], cards: [badCard] } })).bindings.rows.size, 0);
  }
  for (const reservedGuid of ["turn:t1", "placeholder:p1"]) {
    const badItem = { ...row, guid: reservedGuid };
    const badLink = { ...snapshot.links[0], row_guid: reservedGuid };
    assert.equal(start(page({ items: [badItem], review_links: { ...snapshot, links: [badLink] } })).bindings.rows.size, 0);
  }
  const tooManyLinks = Array.from({ length: 101 }, (_, i) => ({ ...snapshot.links[0], row_guid: `G${i}` }));
  assert.equal(start(page({ review_links: { ...snapshot, links: tooManyLinks } })).bindings.rows.size, 0);
});
