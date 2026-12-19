const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const ROOT = path.join(__dirname, "..");
const maa = require(path.join(ROOT, "content.js"));

function pngSize(file) {
  const b = fs.readFileSync(file);
  assert.equal(b.slice(0, 8).toString("hex"), "89504e470d0a1a0a", file + " is not a PNG");
  return { w: b.readUInt32BE(16), h: b.readUInt32BE(20) };
}

test("manifest is MV3 v1.0.0, matches Muse, references existing icons", () => {
  const m = JSON.parse(fs.readFileSync(path.join(ROOT, "manifest.json"), "utf8"));
  assert.equal(m.manifest_version, 3);
  assert.equal(m.version, "1.0.0");
  assert.ok(m.content_scripts[0].matches.some((x) => /muse\.ai/.test(x)));
  assert.deepEqual(m.content_scripts[0].js, ["content.js"]);
  for (const n of [16, 48, 128]) {
    assert.equal(m.icons[String(n)], "icons/icon" + n + ".png");
    const s = pngSize(path.join(ROOT, "icons", "icon" + n + ".png"));
    assert.deepEqual(s, { w: n, h: n });
  }
  const all = JSON.stringify(m) + fs.readFileSync(path.join(ROOT, "content.js"), "utf8");
  assert.ok(!/@gmail\.com|@worldarchitect/i.test(all), "no personal emails");
});

const card = (text, buttons, attrs) => ({
  key: text,
  text,
  attrs: attrs || {},
  buttons: (buttons || ["Deny", "Allow"]).map((l) => ({ label: l, disabled: false }))
});

test("(1) task-wide web access card is auto-approved", () => {
  const d = maa.decide(card("Allow Muse to access the web for this task?", ["Deny", "Allow"]));
  assert.equal(d.action, "approve");
  assert.equal(d.buttonIndex, 1);
});

test("(2) standard site/tool approval card is auto-approved, preferring Always allow", () => {
  const d = maa.decide(card("Muse wants to use the GitHub connector to push a commit to your repository.", ["Allow once", "Always allow", "Deny"]));
  assert.equal(d.action, "approve");
  assert.equal(d.buttonIndex, 1);
  const e = maa.decide(card("Allow Muse to open example.com?", ["Deny", "Allow"]));
  assert.equal(e.action, "approve");
});

test("(3) purchase/checkout/payment cards are blocked", () => {
  for (const t of [
    "Allow Muse to proceed to checkout and complete your purchase?",
    "Muse wants to confirm payment with your credit card",
    "Allow Muse to update billing for your subscription?"
  ]) {
    const d = maa.decide(card(t));
    assert.equal(d.action, "hold", t);
  }
  const attr = maa.decide(card("Allow Muse to continue?", ["Deny", "Allow"], { "data-maa-purchase": "true" }));
  assert.equal(attr.action, "hold");
});

test("(4) destructive rm -rf / git checkout -f cards are blocked", () => {
  for (const t of [
    "Allow Muse to run: rm -rf ./build",
    "Allow Muse to run git checkout -f main",
    "Allow Muse to run git reset --hard HEAD~3",
    "Allow Muse to force-push to origin main",
    "Allow Muse to delete the repository"
  ]) {
    assert.equal(maa.decide(card(t)).action, "hold", t);
  }
});

test("configurable denylist from storage overrides defaults", () => {
  const d = maa.decide(card("Allow Muse to open example.com?"), { denyPatterns: ["example\\.com"] });
  assert.equal(d.action, "hold");
});

test("disabled via storage setting skips cards", () => {
  assert.equal(maa.decide(card("Allow Muse to access the web for this task?"), { enabled: false }).action, "skip");
});

test("click deduplication: a card key already clicked is not clicked again", () => {
  const state = new Set();
  const c = card("Allow Muse to access the web for this task?");
  const first = maa.decide(c, {}, state);
  assert.equal(first.action, "approve");
  state.add(c.key);
  const second = maa.decide(c, {}, state);
  assert.equal(second.action, "skip");
  assert.equal(second.reason, "already clicked");
});
