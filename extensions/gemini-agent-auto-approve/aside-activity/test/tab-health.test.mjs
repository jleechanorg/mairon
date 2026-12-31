import test from "node:test";
import assert from "node:assert/strict";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import {
  CONFIGURED_ROUTES,
  DEFAULT_EXTENSION_NAME,
  canonicalAgentUrl,
  isEphemeralProbeUrl,
  deriveUnpackedExtensionId,
  resolveExtensionId,
  classifyProfileTabs,
  evaluateBadgeHealth,
  ensurePersistentTab,
} from "../tab-health.mjs";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const PKG_DIR = path.resolve(HERE, "..");

function expectedIdForPath(p) {
  const hex = crypto.createHash("sha256").update(path.resolve(p), "utf8").digest("hex").slice(0, 32);
  return [...hex].map((ch) => String.fromCharCode(97 + parseInt(ch, 16))).join("");
}

test("configured routes match G1/G2/G3 with zero hardcoded emails", () => {
  assert.deepEqual(CONFIGURED_ROUTES.G1, {
    profile: "u2",
    path: "/u/1/agent",
    canonicalUrl: "https://gemini.google.com/u/1/agent",
  });
  assert.deepEqual(CONFIGURED_ROUTES.G2, {
    profile: "u2",
    path: "/agent",
    canonicalUrl: "https://gemini.google.com/agent",
  });
  assert.deepEqual(CONFIGURED_ROUTES.G3, {
    profile: "u4",
    path: "/agent",
    canonicalUrl: "https://gemini.google.com/agent",
  });

  const src = fs.readFileSync(path.join(PKG_DIR, "tab-health.mjs"), "utf8");
  assert.ok(!/@(gmail|google|googlemail)\.com/i.test(src), "no hardcoded emails allowed");
  assert.ok(!/email\s*:\s*['"][^'"]+@[^'"]+['"]/i.test(src), "no hardcoded email literals");
});

test("canonicalAgentUrl strips query strings, hashes, and trailing slashes", () => {
  assert.equal(
    canonicalAgentUrl("https://gemini.google.com/u/1/agent?pageId=none"),
    "https://gemini.google.com/u/1/agent",
  );
  assert.equal(
    canonicalAgentUrl("https://gemini.google.com/agent/?pageId=none&foo=bar#frag"),
    "https://gemini.google.com/agent",
  );
  assert.equal(
    canonicalAgentUrl("https://gemini.google.com/agent/"),
    "https://gemini.google.com/agent",
  );
  assert.equal(isEphemeralProbeUrl("https://gemini.google.com/agent?pageId=none"), true);
  assert.equal(isEphemeralProbeUrl("https://gemini.google.com/u/1/agent"), false);
  assert.throws(() => canonicalAgentUrl("https://gemini.google.com/app"), /invalid_agent_path/);
  assert.throws(() => canonicalAgentUrl("https://example.com/agent"), /invalid_agent_origin/);
});

test("deriveUnpackedExtensionId uses SHA-256 hex mapped to a-p", () => {
  const dir = "/Users/example/mairon/extensions/gemini-agent-auto-approve";
  const id = deriveUnpackedExtensionId(dir);
  assert.equal(id, expectedIdForPath(dir));
  assert.match(id, /^[a-p]{32}$/);
  assert.equal(resolveExtensionId({ extensionPath: dir }), id);
  assert.equal(resolveExtensionId({ extensionId: id }), id);
  assert.throws(() => resolveExtensionId({ extensionId: "not-valid" }), /invalid_extension_id/);
  assert.throws(() => resolveExtensionId({}), /missing_extension_id_or_path/);
});

test("reuses healthy existing persistent same-account tab with zero duplicates across repeated ticks", async () => {
  const tabs = [
    { targetId: "user-1", url: "https://example.com", active: true, focusedWindow: 1 },
    { targetId: "g1-persist", url: "https://gemini.google.com/u/1/agent", active: false, focusedWindow: 1 },
    { targetId: "g1-probe", url: "https://gemini.google.com/u/1/agent?pageId=none", active: false, focusedWindow: 1 },
  ];
  let popupOpens = 0;
  let reloads = 0;

  for (let tick = 0; tick < 3; tick++) {
    const res = await ensurePersistentTab({
      agent: "G1",
      canonicalUrl: "https://gemini.google.com/u/1/agent?pageId=none",
      extensionId: expectedIdForPath("/ext"),
      ownedTargetIds: new Set(["g1-persist"]),
      probeUrl: "https://gemini.google.com/u/1/agent?pageId=none",
      probeBadge: { present: false },
      listBrowserTabs: async () => tabs.map((t) => ({ ...t })),
      inspectTab: async (t) => ({
        sameAccount: t.targetId === "g1-persist",
        healthy: true,
        hasDraft: false,
        active: t.active,
        badge: { present: true, waitingCount: 2 },
      }),
      reloadTab: async () => { reloads++; },
      openPopup: async () => { popupOpens++; throw new Error("should not open popup"); },
    });
    assert.equal(res.action, "reused");
    assert.equal(res.targetId, "g1-persist");
    assert.equal(res.canonicalUrl, "https://gemini.google.com/u/1/agent");
    assert.equal(res.mutated, false);
    assert.equal(res.focusPreserved, true);
    assert.equal(res.duplicates, 0);
    assert.equal(res.profileTabCount, 3);
    assert.equal(res.agentTabCount, 2);
    assert.equal(res.probeTabCount, 1);
    assert.equal(res.badgeHealth.ok, true);
    assert.equal(res.badgeHealth.probeMissingExpected, true);
  }
  assert.equal(popupOpens, 0);
  assert.equal(reloads, 0);
});

test("missing tab restoration opens inactive popup, verifies runtime.id/name/inactive, creates canonical tab active:false, closes only owned popup", async () => {
  const extDir = "/opt/ext/gemini-agent-auto-approve";
  const extId = deriveUnpackedExtensionId(extDir);
  const tabs = [
    { targetId: "user-1", url: "https://docs.example.com", active: true, focusedWindow: 1 },
  ];
  const closedTargets = [];
  const createCalls = [];
  let openedPopupUrl = null;
  let openedPopupOpts = null;

  const res = await ensurePersistentTab({
    agent: "G3",
    canonicalUrl: "https://gemini.google.com/agent?pageId=none",
    extensionPath: extDir,
    listBrowserTabs: async () => tabs.map((t) => ({ ...t })),
    inspectTab: async () => ({}),
    reloadTab: async () => { throw new Error("unexpected reload"); },
    openPopup: async (url, opts) => {
      openedPopupUrl = url;
      openedPopupOpts = opts;
      return {
        verify: async () => ({ runtimeId: extId, name: DEFAULT_EXTENSION_NAME, active: false }),
        createTab: async (arg) => {
          createCalls.push(arg);
          tabs.push({ targetId: "g3-new", url: arg.url, active: arg.active, focusedWindow: 1 });
          return { targetId: "g3-new" };
        },
        close: async () => { closedTargets.push("owned-popup"); },
      };
    },
  });

  assert.equal(openedPopupUrl, `chrome-extension://${extId}/popup.html`);
  assert.deepEqual(openedPopupOpts, { active: false });
  assert.deepEqual(createCalls, [{ url: "https://gemini.google.com/agent", active: false }]);
  assert.deepEqual(closedTargets, ["owned-popup"]);
  assert.equal(res.action, "restored");
  assert.equal(res.targetId, "g3-new");
  assert.equal(res.canonicalUrl, "https://gemini.google.com/agent");
  assert.equal(res.popupClosed, true);
  assert.equal(res.mutated, true);
  assert.equal(res.focusPreserved, true);
  assert.equal(res.profileTabCount, 2);
  assert.equal(res.agentTabCount, 1);

  // Subsequent tick reuses the restored tab with zero duplicates.
  const tick2 = await ensurePersistentTab({
    agent: "G3",
    canonicalUrl: "https://gemini.google.com/agent?pageId=none",
    extensionPath: extDir,
    listBrowserTabs: async () => tabs.map((t) => ({ ...t })),
    inspectTab: async () => ({ sameAccount: true, healthy: true, hasDraft: false, active: false, badge: { present: true } }),
    reloadTab: async () => {},
    openPopup: async () => { throw new Error("should not open popup on tick 2"); },
  });
  assert.equal(tick2.action, "reused");
  assert.equal(tick2.targetId, "g3-new");
  assert.equal(tick2.duplicates, 0);
});

test("restore aborts and closes only owned popup when runtime.id, name, or inactive check fails", async () => {
  const extId = expectedIdForPath("/ext");
  const cases = [
    { name: "runtime_id", meta: { runtimeId: expectedIdForPath("/other"), name: DEFAULT_EXTENSION_NAME, active: false }, reason: "popup_runtime_id_mismatch" },
    { name: "name", meta: { runtimeId: extId, name: "Wrong Extension", active: false }, reason: "popup_name_mismatch" },
    { name: "active", meta: { runtimeId: extId, name: DEFAULT_EXTENSION_NAME, active: true }, reason: "popup_not_inactive" },
  ];

  for (const c of cases) {
    let created = 0;
    let closed = 0;
    const res = await ensurePersistentTab({
      agent: "G2",
      canonicalUrl: "https://gemini.google.com/agent",
      extensionId: extId,
      listBrowserTabs: async () => [{ targetId: "u1", url: "https://example.com", active: true, focusedWindow: 1 }],
      inspectTab: async () => ({}),
      reloadTab: async () => {},
      openPopup: async () => ({
        verify: async () => c.meta,
        createTab: async () => { created++; return {}; },
        close: async () => { closed++; },
      }),
    });
    assert.equal(res.action, "restore_aborted", c.name);
    assert.equal(res.reason, c.reason, c.name);
    assert.equal(res.mutated, false, c.name);
    assert.equal(created, 0, c.name);
    assert.equal(closed, 1, c.name);
  }
});

test("broken tab reloads ONLY when owned, inactive, same-account, and draft-free", async () => {
  const baseTabs = [
    { targetId: "u1", url: "https://example.com", active: true, focusedWindow: 1 },
    { targetId: "g2-tab", url: "https://gemini.google.com/agent", active: false, focusedWindow: 1 },
  ];

  // Eligible: owned + inactive + same-account + no draft -> reload!
  let reloaded = 0;
  let healthyNow = false;
  const okRes = await ensurePersistentTab({
    agent: "G2",
    canonicalUrl: "https://gemini.google.com/agent",
    extensionId: expectedIdForPath("/ext"),
    ownedTargetIds: new Set(["g2-tab"]),
    listBrowserTabs: async () => baseTabs.map((t) => ({ ...t })),
    inspectTab: async () => ({ sameAccount: true, healthy: healthyNow, hasDraft: false, active: false, badge: { present: true } }),
    reloadTab: async () => { reloaded++; healthyNow = true; },
    openPopup: async () => { throw new Error("unexpected popup"); },
  });
  assert.equal(okRes.action, "reloaded");
  assert.equal(okRes.recovered, true);
  assert.equal(okRes.mutated, true);
  assert.equal(reloaded, 1);

  // Refused: draft present
  let draftReloads = 0;
  const draftRes = await ensurePersistentTab({
    agent: "G2",
    canonicalUrl: "https://gemini.google.com/agent",
    extensionId: expectedIdForPath("/ext"),
    ownedTargetIds: new Set(["g2-tab"]),
    listBrowserTabs: async () => baseTabs.map((t) => ({ ...t })),
    inspectTab: async () => ({ sameAccount: true, healthy: false, hasDraft: true, active: false }),
    reloadTab: async () => { draftReloads++; },
    openPopup: async () => { throw new Error("unexpected popup"); },
  });
  assert.equal(draftRes.action, "reload_refused");
  assert.equal(draftRes.refusedReason, "draft_present");
  assert.equal(draftReloads, 0);

  // Refused: unowned
  let unownedReloads = 0;
  const unownedRes = await ensurePersistentTab({
    agent: "G2",
    canonicalUrl: "https://gemini.google.com/agent",
    extensionId: expectedIdForPath("/ext"),
    ownedTargetIds: new Set(),
    listBrowserTabs: async () => baseTabs.map((t) => ({ ...t })),
    inspectTab: async () => ({ sameAccount: true, healthy: false, hasDraft: false, active: false }),
    reloadTab: async () => { unownedReloads++; },
    openPopup: async () => { throw new Error("unexpected popup"); },
  });
  assert.equal(unownedRes.action, "reload_refused");
  assert.equal(unownedRes.refusedReason, "unowned_tab");
  assert.equal(unownedReloads, 0);

  // Refused: active/focused tab
  const activeTabs = [
    { targetId: "g2-tab", url: "https://gemini.google.com/agent", active: true, focusedWindow: 1 },
  ];
  let activeReloads = 0;
  const activeRes = await ensurePersistentTab({
    agent: "G2",
    canonicalUrl: "https://gemini.google.com/agent",
    extensionId: expectedIdForPath("/ext"),
    ownedTargetIds: new Set(["g2-tab"]),
    listBrowserTabs: async () => activeTabs.map((t) => ({ ...t })),
    inspectTab: async () => ({ sameAccount: true, healthy: false, hasDraft: false, active: true }),
    reloadTab: async () => { activeReloads++; },
    openPopup: async () => { throw new Error("unexpected popup"); },
  });
  assert.equal(activeRes.action, "reload_refused");
  assert.equal(activeRes.refusedReason, "active_tab");
  assert.equal(activeReloads, 0);

  // Wrong account tab is never reloaded (observe-only check reports wrong_account_tab_present)
  let wrongReloads = 0;
  const wrongRes = await ensurePersistentTab({
    agent: "G2",
    canonicalUrl: "https://gemini.google.com/agent",
    extensionId: expectedIdForPath("/ext"),
    ownedTargetIds: new Set(["g2-tab"]),
    observeOnly: true,
    listBrowserTabs: async () => baseTabs.map((t) => ({ ...t })),
    inspectTab: async () => ({ sameAccount: false, healthy: false, hasDraft: false, active: false }),
    reloadTab: async () => { wrongReloads++; },
    openPopup: async () => { throw new Error("unexpected popup"); },
  });
  assert.equal(wrongRes.action, "observe_missing");
  assert.equal(wrongRes.reason, "wrong_account_tab_present");
  assert.equal(wrongReloads, 0);
});

test("separate badge health reporting does not falsely mark canonical tab broken when ?pageId=none lacks badge", () => {
  const healthy = evaluateBadgeHealth({
    canonicalBadge: { present: true, waitingCount: 0 },
    probeBadge: { present: false },
    probeUrl: "https://gemini.google.com/u/1/agent?pageId=none",
  });
  assert.equal(healthy.ok, true);
  assert.equal(healthy.status, "healthy");
  assert.equal(healthy.canonicalPresent, true);
  assert.equal(healthy.probePresent, false);
  assert.equal(healthy.probeMissingExpected, true);

  const missingCanonical = evaluateBadgeHealth({
    canonicalBadge: { present: false },
    probeBadge: { present: false },
    probeUrl: "https://gemini.google.com/agent?pageId=none",
  });
  assert.equal(missingCanonical.ok, false);
  assert.equal(missingCanonical.status, "missing_on_canonical");
  assert.equal(missingCanonical.probeMissingExpected, true);
});

test("observeOnly and paused modes never mutate browser tabs or popups", async () => {
  const pausedRes = await ensurePersistentTab({
    agent: "G1",
    canonicalUrl: "https://gemini.google.com/u/1/agent",
    extensionId: expectedIdForPath("/ext"),
    paused: true,
    listBrowserTabs: async () => [{ targetId: "u1", url: "https://example.com", active: true, focusedWindow: 1 }],
    inspectTab: async () => { throw new Error("should not inspect when paused"); },
    reloadTab: async () => { throw new Error("should not reload when paused"); },
    openPopup: async () => { throw new Error("should not open popup when paused"); },
  });
  assert.equal(pausedRes.action, "paused");
  assert.equal(pausedRes.mutated, false);

  const obsMissing = await ensurePersistentTab({
    agent: "G1",
    canonicalUrl: "https://gemini.google.com/u/1/agent",
    extensionId: expectedIdForPath("/ext"),
    observeOnly: true,
    listBrowserTabs: async () => [{ targetId: "u1", url: "https://example.com", active: true, focusedWindow: 1 }],
    inspectTab: async () => ({}),
    reloadTab: async () => { throw new Error("should not reload in observeOnly"); },
    openPopup: async () => { throw new Error("should not open popup in observeOnly"); },
  });
  assert.equal(obsMissing.action, "observe_missing");
  assert.equal(obsMissing.mutated, false);

  const classified = classifyProfileTabs(
    [
      { targetId: "u1", url: "https://example.com" },
      { targetId: "g1", url: "https://gemini.google.com/u/1/agent" },
      { targetId: "g1p", url: "https://gemini.google.com/u/1/agent?pageId=none" },
      { targetId: "g2", url: "https://gemini.google.com/agent" },
    ],
    "https://gemini.google.com/u/1/agent",
  );
  assert.equal(classified.profileTabCount, 4);
  assert.equal(classified.agentTabCount, 3);
  assert.equal(classified.canonicalTabs.length, 1);
  assert.equal(classified.probeTabs.length, 1);
});
