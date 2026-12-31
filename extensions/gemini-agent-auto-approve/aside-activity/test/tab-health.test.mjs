import test from "node:test";
import assert from "node:assert/strict";
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

import {
  BADGE_SELECTOR,
  DEFAULT_EXTENSION_NAME,
  canonicalAgentUrl,
  isEphemeralProbeUrl,
  resolveAgentRoute,
  deriveUnpackedExtensionId,
  resolveExtensionId,
  classifyProfileTabs,
  evaluateBadgeHealth,
  ensurePersistentTab,
  buildRepairScript,
} from "../tab-health.mjs";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const PKG_DIR = path.resolve(HERE, "..");

function expectedIdForPath(p) {
  const hex = crypto.createHash("sha256").update(path.resolve(p), "utf8").digest("hex").slice(0, 32);
  return [...hex].map((ch) => String.fromCharCode(97 + parseInt(ch, 16))).join("");
}

test("tab-health.mjs resolves dynamic routes with zero hardcoded G1/G2/G3 or emails", () => {
  const src = fs.readFileSync(path.join(PKG_DIR, "tab-health.mjs"), "utf8");
  assert.ok(!/@(gmail|google|googlemail)\.com/i.test(src), "no hardcoded emails allowed");
  assert.ok(!/email\s*:\s*['"][^'"]+@[^'"]+['"]/i.test(src), "no hardcoded email literals");
  assert.ok(!/CONFIGURED_ROUTES/.test(src), "no hardcoded G1/G2/G3 route table");
  assert.equal(BADGE_SELECTOR, "#gemini-agent-auto-approve-badge");

  const dyn = resolveAgentRoute(
    { alias: "G9", profile: "u5", url: "https://gemini.google.com/u/2/agent?pageId=none", email: "dyn@example.com" },
    { account: "acct-1", profile: "u1" },
  );
  assert.deepEqual(dyn, {
    alias: "G9",
    account: "acct-1",
    profile: "u5",
    email: "dyn@example.com",
    canonicalUrl: "https://gemini.google.com/u/2/agent",
    probeUrl: "https://gemini.google.com/u/2/agent?pageId=none",
    isQueryProbe: true,
  });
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
    { targetId: "g9-persist", url: "https://gemini.google.com/u/2/agent", active: false, focusedWindow: 1 },
    { targetId: "g9-probe", url: "https://gemini.google.com/u/2/agent?pageId=none", active: false, focusedWindow: 1 },
  ];
  let popupOpens = 0;
  let reloads = 0;

  for (let tick = 0; tick < 3; tick++) {
    const res = await ensurePersistentTab({
      agent: "G9",
      canonicalUrl: "https://gemini.google.com/u/2/agent?pageId=none",
      extensionId: expectedIdForPath("/ext"),
      ownedTargetIds: new Set(["g9-persist"]),
      probeUrl: "https://gemini.google.com/u/2/agent?pageId=none",
      probeBadge: { present: false },
      listBrowserTabs: async () => tabs.map((t) => ({ ...t })),
      inspectTab: async (t) => ({
        sameAccount: t.targetId === "g9-persist",
        healthy: true,
        hasDraft: false,
        active: t.active,
        badge: { present: true, text: "Gemini auto-approve: ON · 2", version: "1.5.0", waitingCount: 2 },
      }),
      reloadTab: async () => { reloads++; },
      openPopup: async () => { popupOpens++; throw new Error("should not open popup"); },
    });
    assert.equal(res.action, "reused");
    assert.equal(res.targetId, "g9-persist");
    assert.equal(res.canonicalUrl, "https://gemini.google.com/u/2/agent");
    assert.equal(res.mutated, false);
    assert.equal(res.focusPreserved, true);
    assert.equal(res.duplicates, 0);
    assert.equal(res.profileTabCount, 3);
    assert.equal(res.agentTabCount, 2);
    assert.equal(res.probeTabCount, 1);
    assert.equal(res.badgeHealth.ok, true);
    assert.equal(res.badgeHealth.selector, "#gemini-agent-auto-approve-badge");
    assert.equal(res.badgeHealth.version, "1.5.0");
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
    agent: "G9",
    canonicalUrl: "https://gemini.google.com/u/2/agent?pageId=none",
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
          tabs.push({ targetId: "g9-new", url: arg.url, active: arg.active, focusedWindow: 1 });
          return { targetId: "g9-new" };
        },
        close: async () => { closedTargets.push("owned-popup"); },
      };
    },
  });

  assert.equal(openedPopupUrl, `chrome-extension://${extId}/popup.html`);
  assert.deepEqual(openedPopupOpts, { active: false });
  assert.deepEqual(createCalls, [{ url: "https://gemini.google.com/u/2/agent", active: false }]);
  assert.deepEqual(closedTargets, ["owned-popup"]);
  assert.equal(res.action, "restored");
  assert.equal(res.targetId, "g9-new");
  assert.equal(res.canonicalUrl, "https://gemini.google.com/u/2/agent");
  assert.equal(res.popupClosed, true);
  assert.equal(res.mutated, true);
  assert.equal(res.focusPreserved, true);
  assert.equal(res.profileTabCount, 2);
  assert.equal(res.agentTabCount, 1);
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
      agent: "G9",
      canonicalUrl: "https://gemini.google.com/u/2/agent",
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
    { targetId: "g9-tab", url: "https://gemini.google.com/u/2/agent", active: false, focusedWindow: 1 },
  ];

  let reloaded = 0;
  let healthyNow = false;
  const okRes = await ensurePersistentTab({
    agent: "G9",
    canonicalUrl: "https://gemini.google.com/u/2/agent",
    extensionId: expectedIdForPath("/ext"),
    ownedTargetIds: new Set(["g9-tab"]),
    listBrowserTabs: async () => baseTabs.map((t) => ({ ...t })),
    inspectTab: async () => ({ sameAccount: true, healthy: healthyNow, hasDraft: false, active: false, badge: { present: true } }),
    reloadTab: async () => { reloaded++; healthyNow = true; },
    openPopup: async () => { throw new Error("unexpected popup"); },
  });
  assert.equal(okRes.action, "reloaded");
  assert.equal(okRes.recovered, true);
  assert.equal(reloaded, 1);

  for (const scenario of [
    { name: "draft_present", owned: ["g9-tab"], active: false, hasDraft: true, expected: "draft_present" },
    { name: "unowned_tab", owned: [], active: false, hasDraft: false, expected: "unowned_tab" },
    { name: "active_tab", owned: ["g9-tab"], active: true, hasDraft: false, expected: "active_tab" },
  ]) {
    let n = 0;
    const tabs = [
      { targetId: "g9-tab", url: "https://gemini.google.com/u/2/agent", active: scenario.active, focusedWindow: 1 },
    ];
    const r = await ensurePersistentTab({
      agent: "G9",
      canonicalUrl: "https://gemini.google.com/u/2/agent",
      extensionId: expectedIdForPath("/ext"),
      ownedTargetIds: new Set(scenario.owned),
      listBrowserTabs: async () => tabs.map((t) => ({ ...t })),
      inspectTab: async () => ({ sameAccount: true, healthy: false, hasDraft: scenario.hasDraft, active: scenario.active }),
      reloadTab: async () => { n++; },
      openPopup: async () => { throw new Error("unexpected popup"); },
    });
    assert.equal(r.action, "reload_refused", scenario.name);
    assert.equal(r.refusedReason, scenario.expected, scenario.name);
    assert.equal(n, 0, scenario.name);
  }
});

test("separate badge health reporting queries #gemini-agent-auto-approve-badge directly", () => {
  const healthy = evaluateBadgeHealth({
    canonicalBadge: { present: true, text: "Gemini auto-approve: ON · 1", version: "1.5.0", waitingCount: 0 },
    probeBadge: { present: false },
    probeUrl: "https://gemini.google.com/u/2/agent?pageId=none",
  });
  assert.equal(healthy.ok, true);
  assert.equal(healthy.status, "healthy");
  assert.equal(healthy.selector, "#gemini-agent-auto-approve-badge");
  assert.equal(healthy.text, "Gemini auto-approve: ON · 1");
  assert.equal(healthy.version, "1.5.0");
  assert.equal(healthy.probePresent, false);
  assert.equal(healthy.probeMissingExpected, true);

  const missingCanonical = evaluateBadgeHealth({
    canonicalBadge: { present: false },
    probeBadge: { present: false },
    probeUrl: "https://gemini.google.com/agent?pageId=none",
  });
  assert.equal(missingCanonical.ok, false);
  assert.equal(missingCanonical.status, "missing_on_canonical");
  assert.equal(missingCanonical.selector, "#gemini-agent-auto-approve-badge");
  assert.equal(missingCanonical.probeMissingExpected, true);

  const script = buildRepairScript();
  assert.ok(script.includes("#gemini-agent-auto-approve-badge"));
  assert.ok(script.includes("chrome.tabs.create({url,active:false})"));
  assert.ok(script.includes("TAB_HEALTH_RECEIPT "));
});

test("check.sh runs real Aside repair path across two separate processes for dynamic alias G9 without duplicates", () => {
  const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "mairon-th-e2e-"));
  try {
    const bin = path.join(tmpHome, ".local/bin");
    const state = path.join(tmpHome, ".local/state/gemini-agent");
    const skill = path.join(tmpHome, ".claude/skills/gemini-agent/scripts");
    const nodeBin = path.join(tmpHome, ".nvm/versions/node/v22.22.0/bin");
    for (const d of [bin, state, skill, nodeBin]) fs.mkdirSync(d, { recursive: true });
    fs.symlinkSync(process.execPath, path.join(nodeBin, "node"));
    for (const f of ["activity.js", "tab-health.mjs"]) {
      fs.copyFileSync(path.join(PKG_DIR, f), path.join(skill, f));
    }

    const extDir = path.join(tmpHome, "ext/gemini-agent-auto-approve");
    const extId = deriveUnpackedExtensionId(extDir);
    const tabsFile = path.join(tmpHome, "browser-tabs.json");
    const logFile = path.join(tmpHome, "aside-calls.jsonl");
    fs.writeFileSync(
      tabsFile,
      JSON.stringify([
        { targetId: "user-1", url: "https://example.com/work", active: true, focusedWindow: 1 },
        { targetId: "g9-probe", url: "https://gemini.google.com/u/2/agent?pageId=none", active: false, focusedWindow: 1 },
      ]),
    );

    const fakeAside = path.join(bin, "aside");
    fs.writeFileSync(
      fakeAside,
      `#!/usr/bin/env node
const fs = require('node:fs');
const vm = require('node:vm');
const script = process.argv.at(-1);
const tabsFile = ${JSON.stringify(tabsFile)};
const logFile = ${JSON.stringify(logFile)};
const extId = ${JSON.stringify(extId)};
const readTabs = () => JSON.parse(fs.readFileSync(tabsFile, 'utf8'));
const writeTabs = (t) => fs.writeFileSync(tabsFile, JSON.stringify(t));
const isRepair = script.includes('TAB_HEALTH_RECEIPT');
fs.appendFileSync(logFile, JSON.stringify({ isRepair, profile: process.argv[process.argv.indexOf('--profile') + 1] }) + '\\n');
if (!isRepair) {
  const m = script.match(/^var cfg=(\\{.*\\});var sel=/s);
  const cfg = m ? JSON.parse(m[1]) : {};
  console.log('ACTIVITY_RECEIPT ' + JSON.stringify({
    agent: cfg.alias, active: 0, action: 'observe', focusPreserved: true,
    badgeHealth: { selector: '#gemini-agent-auto-approve-badge', present: false, text: null, version: null, waitingCount: null, route: 'query_probe', probeMissingExpected: true }
  }));
  process.exit(0);
}
const makeHandle = (tab) => ({
  targetId: tab.targetId,
  active: tab.active,
  async evaluate(fn, arg) {
    if (tab.url.startsWith('chrome-extension://')) {
      const chrome = {
        runtime: { id: extId, getManifest: () => ({ name: 'Gemini Agent Auto-Approve' }) },
        tabs: {
          create: async ({ url, active }) => {
            const tabs = readTabs();
            const nt = { targetId: 'g9-restored-1', url, active, focusedWindow: 1 };
            tabs.push(nt);
            writeTabs(tabs);
            return nt;
          },
        },
      };
      return vm.runInNewContext('(' + fn.toString() + ')(arg)', { chrome, arg });
    }
    const document = {
      querySelectorAll: (s) => s.includes('Google Account') ? [{ ariaLabel: 'Google Account: dyn@example.com' }] : [],
      querySelector: (s) => {
        if (s === '#gemini-agent-auto-approve-badge') return { textContent: 'Gemini auto-approve: ON · 0', dataset: { version: '1.5.0' }, getAttribute: (k) => k === 'data-sidebar-waiting' ? '0' : null };
        if (s === 'button[aria-label$=", open activity"]') return {};
        return null;
      },
    };
    const u = new URL(tab.url);
    return vm.runInNewContext('(' + fn.toString() + ')(arg)', {
      document,
      location: { origin: u.origin, pathname: u.pathname },
      arg,
    });
  },
  async reload() {},
  async close() {
    const tabs = readTabs().filter((t) => t.targetId !== tab.targetId);
    writeTabs(tabs);
  },
});
const ctx = {
  console,
  Set,
  sleep: async () => {},
  listBrowserTabs: async () => readTabs(),
  attachTab: async (id) => makeHandle(readTabs().find((t) => t.targetId === id)),
  openTab: async (url, opts) => {
    const tabs = readTabs();
    const nt = { targetId: 'owned-popup-1', url, active: Boolean(opts && opts.active), focusedWindow: 1 };
    tabs.push(nt);
    writeTabs(tabs);
    return makeHandle(nt);
  },
};
vm.runInNewContext('(async () => {' + script.replace(/cfg\\.waitMs\\|\\|6900/g, '0').replace(/cfg\\.popupWaitMs\\|\\|500/g, '0') + '})()', ctx).catch((e) => {
  console.error(e);
  process.exit(1);
});
`,
    );
    fs.chmodSync(fakeAside, 0o700);

    const now = Math.floor(Date.now() / 1000);
    fs.writeFileSync(
      path.join(state, "config.json"),
      JSON.stringify({
        account: "acct-dyn",
        profile: "u5",
        extensionPath: extDir,
        until: now + 3600,
        scope: "scope",
        agents: [
          {
            alias: "G9",
            profile: "u5",
            email: "dyn@example.com",
            url: "https://gemini.google.com/u/2/agent?pageId=none",
            instructions: "observe",
            observe_only: false,
            until: now + 3600,
          },
        ],
      }),
    );

    const checkSh = path.join(PKG_DIR, "check.sh");
    const env = { ...process.env, HOME: tmpHome, PATH: `${nodeBin}:${bin}:/usr/bin:/bin` };

    // Process 1: missing canonical tab -> restored via popup chrome.tabs.create({url, active:false}), popup closed
    const run1 = spawnSync("/bin/bash", [checkSh, "--no-approve"], { encoding: "utf8", env, timeout: 15000 });
    assert.equal(run1.status, 0, run1.stderr + run1.stdout);
    const receipts1 = fs.readFileSync(path.join(state, "receipts.jsonl"), "utf8").trim().split("\n").map((l) => JSON.parse(l));
    assert.equal(receipts1.length, 1);
    assert.equal(receipts1[0].agent, "G9");
    assert.equal(receipts1[0].tabHealth.action, "restored");
    assert.equal(receipts1[0].tabHealth.canonicalUrl, "https://gemini.google.com/u/2/agent");
    assert.equal(receipts1[0].tabHealth.popupClosed, true);
    assert.equal(receipts1[0].tabHealth.focusPreserved, true);
    assert.equal(receipts1[0].badgeHealth.selector, "#gemini-agent-auto-approve-badge");
    assert.equal(receipts1[0].badgeHealth.probeMissingExpected, true);

    const ownedMap = JSON.parse(fs.readFileSync(path.join(state, "tab-health-owned.json"), "utf8"));
    assert.deepEqual(ownedMap["u5|https://gemini.google.com/u/2/agent"], ["g9-restored-1"]);

    const tabsAfter1 = JSON.parse(fs.readFileSync(tabsFile, "utf8"));
    assert.equal(tabsAfter1.filter((t) => t.url.startsWith("chrome-extension://")).length, 0, "owned popup must be closed");
    assert.equal(tabsAfter1.filter((t) => t.url === "https://gemini.google.com/u/2/agent").length, 1);
    assert.equal(tabsAfter1.find((t) => t.targetId === "user-1").active, true, "user active focus preserved");

    // Process 2 (separate OS process): restored tab persists, reused with zero duplicates, badge verified
    const run2 = spawnSync("/bin/bash", [checkSh, "--no-approve"], { encoding: "utf8", env, timeout: 15000 });
    assert.equal(run2.status, 0, run2.stderr + run2.stdout);
    const receipts2 = fs.readFileSync(path.join(state, "receipts.jsonl"), "utf8").trim().split("\n").map((l) => JSON.parse(l));
    assert.equal(receipts2.length, 2);
    assert.equal(receipts2[1].agent, "G9");
    assert.equal(receipts2[1].tabHealth.action, "reused");
    assert.equal(receipts2[1].tabHealth.targetId, "g9-restored-1");
    assert.equal(receipts2[1].tabHealth.duplicates, 0);
    assert.equal(receipts2[1].tabHealth.focusPreserved, true);
    assert.equal(receipts2[1].tabHealth.badgeHealth.ok, true);
    assert.equal(receipts2[1].tabHealth.badgeHealth.selector, "#gemini-agent-auto-approve-badge");
    assert.equal(receipts2[1].tabHealth.badgeHealth.version, "1.5.0");

    const tabsAfter2 = JSON.parse(fs.readFileSync(tabsFile, "utf8"));
    assert.equal(tabsAfter2.filter((t) => t.url === "https://gemini.google.com/u/2/agent").length, 1);
    assert.equal(tabsAfter2.find((t) => t.targetId === "user-1").active, true);
  } finally {
    fs.rmSync(tmpHome, { recursive: true, force: true });
  }
});

test("observeOnly and paused modes never mutate browser tabs or popups", async () => {
  const pausedRes = await ensurePersistentTab({
    agent: "G9",
    canonicalUrl: "https://gemini.google.com/u/2/agent",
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
    agent: "G9",
    canonicalUrl: "https://gemini.google.com/u/2/agent",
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
      { targetId: "g9", url: "https://gemini.google.com/u/2/agent" },
      { targetId: "g9p", url: "https://gemini.google.com/u/2/agent?pageId=none" },
      { targetId: "other", url: "https://gemini.google.com/agent" },
    ],
    "https://gemini.google.com/u/2/agent",
  );
  assert.equal(classified.profileTabCount, 4);
  assert.equal(classified.agentTabCount, 3);
  assert.equal(classified.canonicalTabs.length, 1);
  assert.equal(classified.probeTabs.length, 1);
});
