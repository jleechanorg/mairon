import test from "node:test";
import assert from "node:assert/strict";
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import vm from "node:vm";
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
  buildRepairScript,
} from "../tab-health.mjs";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const PKG_DIR = path.resolve(HERE, "..");

function expectedIdForPath(p) {
  let resolved = path.resolve(p);
  if (fs.existsSync(resolved)) resolved = fs.realpathSync(resolved);
  const hex = crypto.createHash("sha256").update(resolved, "utf8").digest("hex").slice(0, 32);
  return [...hex].map((ch) => String.fromCharCode(97 + parseInt(ch, 16))).join("");
}

// Faithful Aside REPL harness: ONLY real globals (listBrowserTabs, attachBrowserTab, openTab, closeTab).
// NO attachTab and NO popupTab.close().
function makeFaithfulAsideHarness({ tabsRef, popupMetaOverride = null, domState = {}, counters = {}, closeThrows = false }) {
  const readTabs = () => tabsRef.current;
  const writeTabs = (t) => { tabsRef.current = t; };
  counters.creates ??= 0;
  counters.reloads ??= 0;
  counters.popupOpens ??= 0;
  counters.popupCloses ??= 0;

  const makeHandle = (tab) => ({
    targetId: tab.targetId,
    active: tab.active,
    async evaluate(fn, arg) {
      if (tab.url.startsWith("chrome-extension://")) {
        const meta = popupMetaOverride || {
          runtimeId: domState.extId,
          name: DEFAULT_EXTENSION_NAME,
          tabActive: false,
        };
        const chrome = {
          runtime: { id: meta.runtimeId, getManifest: () => ({ name: meta.name }) },
          tabs: {
            getCurrent: async () => ({ id: 42, active: meta.tabActive }),
            create: async ({ url, active }) => {
              counters.creates++;
              const tabs = readTabs();
              tabs.push({ targetId: domState.nextTargetId || "aside-target-g9", url, active, focusedWindow: 1 });
              writeTabs(tabs);
              return { id: 777, url, active }; // Numeric tab id != Aside targetId
            },
          },
        };
        return vm.runInNewContext(`(${fn.toString()})(arg)`, { chrome, arg });
      }
      const st = domState.byTarget?.[tab.targetId] || domState;
      const composer = st.missingComposer
        ? null
        : {
            closest: (s) => (s === "form" ? { querySelector: () => (st.attachment ? {} : null) } : null),
            parentElement: null,
          };
      const qsa = (s) => {
        if (s.includes("Google Account")) {
          const label = st.accountLabel ?? `Google Account: ${st.email || "dyn@example.com"}`;
          return [{ ariaLabel: label }];
        }
        if (s === "textarea") return st.textarea ? [{ value: st.textarea, disabled: false, readOnly: false, offsetParent: {} }] : [];
        if (s === "[contenteditable]") return st.contenteditable ? [{ innerText: st.contenteditable, getAttribute: () => "true", disabled: false, readOnly: false, offsetParent: {} }] : [];
        if (s.includes('role="textbox"')) return st.input ? [{ value: st.input, disabled: false, readOnly: false, offsetParent: {} }] : [];
        return [];
      };
      const qs = (s) => {
        if (s.includes('aria-label="Ask Gemini"')) return composer;
        if (s === BADGE_SELECTOR) {
          if (st.badgeMissing) return null;
          return {
            textContent: "Gemini auto-approve: ON · 0",
            dataset: { version: "1.5.0" },
            getAttribute: (k) => (k === "data-sidebar-waiting" ? "0" : null),
          };
        }
        if (s === 'button[aria-label$=", open activity"]') return st.broken ? null : {};
        return null;
      };
      const u = new URL(tab.url);
      return vm.runInNewContext(`(${fn.toString()})(arg)`, {
        document: { querySelectorAll: qsa, querySelector: qs },
        location: { origin: u.origin, pathname: u.pathname },
        arg,
      });
    },
    async reload() {
      counters.reloads++;
      if (domState.onReload) domState.onReload(tab);
    },
  });

  return {
    ctx: (cfg) => ({
      cfg: { ...cfg, waitMs: 0, popupWaitMs: 0 },
      console,
      Set,
      sleep: async () => {},
      listBrowserTabs: async () => readTabs().map((t) => ({ ...t })),
      attachBrowserTab: async (id) => makeHandle(readTabs().find((t) => t.targetId === id)),
      openTab: async (url, opts) => {
        counters.popupOpens++;
        const nt = { targetId: "owned-popup-1", url, active: Boolean(opts && opts.active), focusedWindow: 1 };
        writeTabs([...readTabs(), nt]);
        return makeHandle(nt);
      },
      closeTab: async (tab) => {
        counters.popupCloses++;
        if (typeof tab !== "object" || tab === null || typeof tab.targetId !== "string") {
          throw new Error("closeTab_requires_handle_object");
        }
        if (closeThrows) throw new Error("close_failed");
        writeTabs(readTabs().filter((t) => t.targetId !== tab.targetId));
      },
    }),
  };
}

async function runRepair(cfg, harness) {
  const lines = [];
  const ctx = harness.ctx(cfg);
  ctx.console = { log: (s) => lines.push(s), error: () => {} };
  await vm.runInNewContext(`(async () => {\n${buildRepairScript()}\n})()`, ctx);
  const row = lines.find((l) => l.startsWith("TAB_HEALTH_RECEIPT "));
  assert.ok(row, "expected TAB_HEALTH_RECEIPT");
  return JSON.parse(row.slice("TAB_HEALTH_RECEIPT ".length));
}

test("P0-1/P1-8: uses attachBrowserTab + closeTab (zero attachTab, zero ensurePersistentTab, zero hardcoded emails/routes)", () => {
  const src = fs.readFileSync(path.join(PKG_DIR, "tab-health.mjs"), "utf8");
  assert.ok(!/attachTab\s*\(/.test(src), "must not call attachTab");
  assert.ok(!/popupTab\.close\s*\(/.test(src), "must use closeTab(popupTab)");
  assert.ok(!/\bensurePersistentTab\b/.test(src), "duplicate ensurePersistentTab removed");
  assert.ok(!/@(gmail|google|googlemail)\.com/i.test(src));
  assert.ok(!/CONFIGURED_ROUTES/.test(src));
  assert.equal(BADGE_SELECTOR, "#gemini-agent-auto-approve-badge");
});

test("P2-1/P2-2: realpathSync extension ID derivation, empty HOME default, trailing slash and exact path boundaries", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "mairon-rp-"));
  try {
    const realDir = path.join(tmp, "real-ext");
    const linkDir = path.join(tmp, "link-ext");
    fs.mkdirSync(realDir);
    fs.symlinkSync(realDir, linkDir);
    assert.equal(deriveUnpackedExtensionId(linkDir), deriveUnpackedExtensionId(realDir));
    assert.equal(deriveUnpackedExtensionId(linkDir), expectedIdForPath(realDir));

    const fakeHome = "/tmp/fake-home-r570f";
    assert.equal(
      resolveExtensionId({ extensionId: "", extensionPath: "", homeDir: fakeHome }),
      expectedIdForPath(path.join(fakeHome, "extensions", "gemini-agent-auto-approve")),
    );

    assert.equal(canonicalAgentUrl("https://gemini.google.com/u/1/agent/?pageId=none"), "https://gemini.google.com/u/1/agent");
    assert.equal(isEphemeralProbeUrl("https://gemini.google.com/agent-other?pageId=none"), false);

    const classified = classifyProfileTabs(
      [
        { targetId: "u1", url: "https://example.com" },
        { targetId: "g-slash", url: "https://gemini.google.com/agent/" },
        { targetId: "g-probe", url: "https://gemini.google.com/agent?pageId=none" },
        { targetId: "g-other", url: "https://gemini.google.com/agent-other?pageId=none" },
      ],
      "https://gemini.google.com/agent",
    );
    assert.equal(classified.canonicalTabs.length, 1);
    assert.equal(classified.probeTabs.length, 1);
    assert.equal(classified.agentTabCount, 2);

    const route = resolveAgentRoute(
      { alias: "G9", profile: "u5", url: "https://gemini.google.com/u/2/agent?pageId=none", email: "dyn@example.com" },
      { account: "acct-1", profile: "u1" },
    );
    assert.equal(route.canonicalUrl, "https://gemini.google.com/u/2/agent");
    assert.equal(route.isQueryProbe, true);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test("P0-3/P0-4/P1-7: real popupClosed tracking, missing_email fail-closed, bounded email regex, composer/attachment/draft guards, observeOnly", async () => {
  const extId = expectedIdForPath("/ext");
  const baseCfg = {
    alias: "G9",
    canonicalUrl: "https://gemini.google.com/u/2/agent",
    email: "dyn@example.com",
    extensionId: extId,
    extensionName: DEFAULT_EXTENSION_NAME,
    badgeSelector: BADGE_SELECTOR,
    ownedTargetIds: ["g9-owned"],
  };

  // P0-3: closeTab failure must report popupClosed === false (never hardcoded true).
  const failCloseTabs = { current: [{ targetId: "u1", url: "https://example.com", active: true, focusedWindow: 1 }] };
  const failCloseCounters = {};
  const failCloseH = makeFaithfulAsideHarness({ tabsRef: failCloseTabs, counters: failCloseCounters, domState: { extId }, closeThrows: true });
  const failCloseR = await runRepair(baseCfg, failCloseH);
  assert.equal(failCloseR.action, "restored");
  assert.equal(failCloseR.popupClosed, false);
  assert.equal(failCloseCounters.popupCloses, 1);

  // P0-4: missing email fails closed.
  const noEmailTabs = { current: [{ targetId: "u1", url: "https://example.com", active: true, focusedWindow: 1 }] };
  const noEmailR = await runRepair({ ...baseCfg, email: "" }, makeFaithfulAsideHarness({ tabsRef: noEmailTabs, domState: { extId } }));
  assert.equal(noEmailR.action, "restore_aborted");
  assert.equal(noEmailR.reason, "missing_email");

  // P0-4: bounded email regex rejects prefix/suffix spoof matches.
  for (const spoof of ["Google Account: xd-dyn@example.com", "Google Account: dyn@example.com.evil"]) {
    const spoofTabs = {
      current: [{ targetId: "g9-owned", url: "https://gemini.google.com/u/2/agent", active: false, focusedWindow: 1 }],
    };
    const r = await runRepair(
      { ...baseCfg, observeOnly: true },
      makeFaithfulAsideHarness({ tabsRef: spoofTabs, domState: { extId, accountLabel: spoof } }),
    );
    assert.equal(r.action, "observe_missing", spoof);
    assert.equal(r.reason, "email_mismatch", spoof);
  }

  // P1-7: missing composer, attachment/chip, and text drafts all refuse reload.
  for (const c of [
    { label: "missing_composer", state: { missingComposer: true }, reason: "unsafe_missing_composer" },
    { label: "attachment", state: { attachment: true }, reason: "attachment_present" },
    { label: "textarea", state: { textarea: "draft" }, reason: "draft_present" },
    { label: "contenteditable", state: { contenteditable: "draft" }, reason: "draft_present" },
    { label: "input", state: { input: "draft" }, reason: "draft_present" },
  ]) {
    const tabsRef = {
      current: [
        { targetId: "u1", url: "https://example.com", active: true, focusedWindow: 1 },
        { targetId: "g9-owned", url: "https://gemini.google.com/u/2/agent", active: false, focusedWindow: 1 },
      ],
    };
    const counters = {};
    const r = await runRepair(baseCfg, makeFaithfulAsideHarness({ tabsRef, counters, domState: { extId, broken: true, ...c.state } }));
    assert.equal(r.action, "reload_refused", c.label);
    assert.equal(r.refusedReason, c.reason, c.label);
    assert.equal(counters.reloads, 0, c.label);
  }

  // Popup verification failures abort and close ONLY owned popup.
  for (const c of [
    { name: "runtime_id", meta: { runtimeId: expectedIdForPath("/other"), name: DEFAULT_EXTENSION_NAME, tabActive: false }, reason: "popup_runtime_id_mismatch" },
    { name: "name", meta: { runtimeId: extId, name: "Other Ext", tabActive: false }, reason: "popup_name_mismatch" },
    { name: "tabActive", meta: { runtimeId: extId, name: DEFAULT_EXTENSION_NAME, tabActive: true }, reason: "popup_not_inactive" },
  ]) {
    const tabsRef = { current: [{ targetId: "u1", url: "https://example.com", active: true, focusedWindow: 1 }] };
    const counters = {};
    const r = await runRepair(baseCfg, makeFaithfulAsideHarness({ tabsRef, popupMetaOverride: c.meta, counters, domState: { extId } }));
    assert.equal(r.action, "restore_aborted", c.name);
    assert.equal(r.reason, c.reason, c.name);
    assert.equal(r.popupClosed, true, c.name);
    assert.equal(counters.creates, 0, c.name);
    assert.equal(counters.popupCloses, 1, c.name);
  }

  // observeOnly performs zero mutations.
  const obsTabs = { current: [{ targetId: "u1", url: "https://example.com", active: true, focusedWindow: 1 }] };
  const obsCounters = {};
  const obsR = await runRepair({ ...baseCfg, observeOnly: true }, makeFaithfulAsideHarness({ tabsRef: obsTabs, counters: obsCounters, domState: { extId } }));
  assert.equal(obsR.action, "observe_missing");
  assert.equal(obsR.mutated, false);
  assert.equal(obsCounters.creates, 0);
  assert.equal(obsCounters.reloads, 0);
  assert.equal(obsCounters.popupOpens, 0);
  assert.equal(obsCounters.popupCloses, 0);
});

test("P0-2/P1-5/P1-6: check.sh uses faithful Aside REPL, guards missing receipt, short-circuits on focus loss, restores via HOME default ID, and reloads next tick", () => {
  const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "mairon-th-r570f-"));
  try {
    const bin = path.join(tmpHome, ".local/bin");
    const state = path.join(tmpHome, ".local/state/gemini-agent");
    const skill = path.join(tmpHome, ".claude/skills/gemini-agent/scripts");
    const nodeBin = path.join(tmpHome, ".nvm/versions/node/v22.22.0/bin");
    for (const d of [bin, state, skill, nodeBin]) fs.mkdirSync(d, { recursive: true });
    fs.symlinkSync(process.execPath, path.join(nodeBin, "node"));
    for (const f of ["activity.js", "tab-health.mjs"]) fs.copyFileSync(path.join(PKG_DIR, f), path.join(skill, f));

    const expectedExtId = deriveUnpackedExtensionId(path.join(tmpHome, "extensions/gemini-agent-auto-approve"));
    const tabsFile = path.join(tmpHome, "tabs.json");
    const stFile = path.join(tmpHome, "st.json");
    fs.writeFileSync(tabsFile, JSON.stringify([{ targetId: "user-1", url: "https://example.com", active: true, focusedWindow: 1 }]));
    fs.writeFileSync(stFile, JSON.stringify({ mode: "normal", broken: false, reloads: 0, activityCalls: 0 }));

    const fakeAside = path.join(bin, "aside");
    fs.writeFileSync(
      fakeAside,
      `#!/usr/bin/env node
const fs = require('node:fs');
const vm = require('node:vm');
const script = process.argv.at(-1);
const tabsFile = ${JSON.stringify(tabsFile)};
const stFile = ${JSON.stringify(stFile)};
const expectedExtId = ${JSON.stringify(expectedExtId)};
const readTabs = () => JSON.parse(fs.readFileSync(tabsFile, 'utf8'));
const writeTabs = (t) => fs.writeFileSync(tabsFile, JSON.stringify(t));
const readSt = () => JSON.parse(fs.readFileSync(stFile, 'utf8'));
const writeSt = (s) => fs.writeFileSync(stFile, JSON.stringify(s));
if (!script.includes('TAB_HEALTH_RECEIPT')) {
  const st = readSt(); st.activityCalls++; writeSt(st);
  const m = script.match(/^var cfg=(\\{.*\\});var sel=/s);
  const cfg = m ? JSON.parse(m[1]) : {};
  console.log('ACTIVITY_RECEIPT ' + JSON.stringify({ agent: cfg.alias, active: 0, action: 'observe', focusPreserved: true }));
  process.exit(0);
}
const st = readSt();
if (st.mode === 'missing_receipt') { process.exit(0); }
if (st.mode === 'focus_lost') { console.log('TAB_HEALTH_RECEIPT ' + JSON.stringify({ agent: 'G9', action: 'restore_aborted', reason: 'focus_changed', focusPreserved: false })); process.exit(0); }
const makeHandle = (tab) => ({
  targetId: tab.targetId, active: tab.active,
  async evaluate(fn, arg) {
    if (tab.url.startsWith('chrome-extension://')) {
      const chrome = {
        runtime: { id: expectedExtId, getManifest: () => ({ name: 'Gemini Agent Auto-Approve' }) },
        tabs: {
          getCurrent: async () => ({ id: 42, active: false }),
          create: async ({ url, active }) => {
            const tabs = readTabs();
            tabs.push({ targetId: 'aside-target-g9', url, active, focusedWindow: 1 });
            writeTabs(tabs);
            return { id: 777, url, active };
          },
        },
      };
      return vm.runInNewContext('(' + fn.toString() + ')(arg)', { chrome, arg });
    }
    const cur = readSt();
    const composer = { closest: () => ({ querySelector: () => null }), parentElement: null };
    const document = {
      querySelectorAll: (s) => s.includes('Google Account') ? [{ ariaLabel: 'Google Account: dyn@example.com' }] : [],
      querySelector: (s) => {
        if (s.includes('aria-label="Ask Gemini"')) return composer;
        if (s === '#gemini-agent-auto-approve-badge') return { textContent: 'Gemini auto-approve: ON · 0', dataset: { version: '1.5.0' }, getAttribute: (k) => k === 'data-sidebar-waiting' ? '0' : null };
        if (s === 'button[aria-label$=", open activity"]') return cur.broken ? null : {};
        return null;
      },
    };
    const u = new URL(tab.url);
    return vm.runInNewContext('(' + fn.toString() + ')(arg)', { document, location: { origin: u.origin, pathname: u.pathname }, arg });
  },
  async reload() { const cur = readSt(); cur.broken = false; cur.reloads++; writeSt(cur); },
});
const ctx = {
  console, Set, sleep: async () => {},
  listBrowserTabs: async () => readTabs(),
  attachBrowserTab: async (id) => makeHandle(readTabs().find((t) => t.targetId === id)),
  openTab: async (url, opts) => {
    const nt = { targetId: 'owned-popup-1', url, active: Boolean(opts && opts.active), focusedWindow: 1 };
    writeTabs([...readTabs(), nt]);
    return makeHandle(nt);
  },
  closeTab: async (tab) => { writeTabs(readTabs().filter((t) => t.targetId !== tab.targetId)); },
};
vm.runInNewContext('(async () => {' + script.replace(/cfg\\.waitMs\\|\\|6900/g, '0').replace(/cfg\\.popupWaitMs\\|\\|500/g, '0') + '})()', ctx).catch((e) => { console.error(e); process.exit(1); });
`,
    );
    fs.chmodSync(fakeAside, 0o700);

    const now = Math.floor(Date.now() / 1000);
    fs.writeFileSync(
      path.join(state, "config.json"),
      JSON.stringify({
        account: "acct-dyn",
        profile: "u5",
        until: now + 3600,
        scope: "scope",
        agents: [{ alias: "G9", profile: "u5", email: "dyn@example.com", url: "https://gemini.google.com/u/2/agent?pageId=none", instructions: "observe", observe_only: false, until: now + 3600 }],
      }),
    );

    const checkSh = path.join(PKG_DIR, "check.sh");
    const env = { ...process.env, HOME: tmpHome, PATH: `${nodeBin}:${bin}:/usr/bin:/bin` };
    const receipts = () => fs.readFileSync(path.join(state, "receipts.jsonl"), "utf8").trim().split("\n").map((l) => JSON.parse(l));

    // P1-2: missing TAB_HEALTH_RECEIPT sets focusPreserved:null (not true/false), skips activity.js, and does not mislabel focus_lost.
    fs.writeFileSync(stFile, JSON.stringify({ mode: "missing_receipt", broken: false, reloads: 0, activityCalls: 0 }));
    assert.equal(spawnSync("/bin/bash", [checkSh, "--no-approve"], { encoding: "utf8", env, timeout: 15000 }).status, 0);
    assert.equal(receipts()[0].tabHealth.reason, "missing_tab_health_receipt");
    assert.equal(receipts()[0].focusPreserved, null);
    assert.equal(receipts()[0].action, "missing_tab_health_receipt");
    assert.equal(JSON.parse(fs.readFileSync(stFile, "utf8")).activityCalls, 0);

    // P1-5: focusPreserved === false short-circuits BEFORE running activity.js.
    fs.writeFileSync(stFile, JSON.stringify({ mode: "focus_lost", broken: false, reloads: 0, activityCalls: 0 }));
    assert.equal(spawnSync("/bin/bash", [checkSh, "--no-approve"], { encoding: "utf8", env, timeout: 15000 }).status, 0);
    assert.equal(receipts()[1].action, "focus_lost");
    assert.equal(receipts()[1].focusPreserved, false);
    assert.equal(JSON.parse(fs.readFileSync(stFile, "utf8")).activityCalls, 0);

    // P0-2/P1-6: restore missing tab, bind real Aside targetId, close popup via closeTab, persist owned target.
    fs.writeFileSync(stFile, JSON.stringify({ mode: "normal", broken: false, reloads: 0, activityCalls: 0 }));
    assert.equal(spawnSync("/bin/bash", [checkSh, "--no-approve"], { encoding: "utf8", env, timeout: 15000 }).status, 0);
    assert.equal(receipts()[2].tabHealth.action, "restored");
    assert.equal(receipts()[2].tabHealth.extensionId, expectedExtId);
    assert.equal(receipts()[2].tabHealth.targetId, "aside-target-g9");
    assert.equal(receipts()[2].tabHealth.chromeTabId, 777);
    assert.equal(receipts()[2].tabHealth.sameAccount, true);
    assert.equal(receipts()[2].tabHealth.popupClosed, true);
    const ownedAfterRestore = JSON.parse(fs.readFileSync(path.join(state, "tab-health-owned.json"), "utf8"));
    assert.deepEqual(ownedAfterRestore["u5|https://gemini.google.com/u/2/agent"], ["aside-target-g9"]);

    // Next tick: reload broken owned inactive draft-free tab.
    fs.writeFileSync(stFile, JSON.stringify({ mode: "normal", broken: true, reloads: 0, activityCalls: 0 }));
    assert.equal(spawnSync("/bin/bash", [checkSh, "--no-approve"], { encoding: "utf8", env, timeout: 15000 }).status, 0);
    assert.equal(receipts()[3].tabHealth.action, "reloaded");
    assert.equal(receipts()[3].tabHealth.targetId, "aside-target-g9");
    assert.equal(receipts()[3].tabHealth.recovered, true);
  } finally {
    fs.rmSync(tmpHome, { recursive: true, force: true });
  }
});

test("evaluateBadgeHealth separates canonical badge health from query-probe missing badge", () => {
  const ok = evaluateBadgeHealth({ canonicalBadge: { present: true, text: "ON", version: "1.5.0", waitingCount: 0 }, probeBadge: { present: false }, probeUrl: "https://gemini.google.com/u/2/agent?pageId=none" });
  assert.equal(ok.ok, true);
  assert.equal(ok.probeMissingExpected, true);
  const miss = evaluateBadgeHealth({ canonicalBadge: { present: false }, probeBadge: { present: false }, probeUrl: "https://gemini.google.com/agent?pageId=none" });
  assert.equal(miss.ok, false);
  assert.equal(miss.status, "missing_on_canonical");
});

test("P1-13: check.sh persists targetId ONLY when action==='restored' and sameAccount===true", () => {
  const src = fs.readFileSync(path.join(PKG_DIR, "check.sh"), "utf8");
  assert.ok(src.includes("tabHealth.action==='restored'&&tabHealth.sameAccount===true"));
  assert.ok(!src.includes("['restored','restore_unverified'].includes(tabHealth.action)"));
  assert.ok(src.includes("pathToFileURL"));
});

test("P1-1: 1-arg openTab(popupUrl) returning undefined is diff-bound via listBrowserTabs, attached via attachBrowserTab, closed via closeTab, and measures focusPreserved", async () => {
  const extId = expectedIdForPath("/ext");
  const tabsRef = { current: [{ targetId: "u1", url: "https://example.com", active: true, focusedWindow: 1 }] };
  const counters = {};
  const openCalls = [];
  const h = makeFaithfulAsideHarness({ tabsRef, counters, domState: { extId } });
  const cfg = {
    alias: "G9",
    canonicalUrl: "https://gemini.google.com/u/2/agent",
    email: "dyn@example.com",
    extensionId: extId,
    extensionName: DEFAULT_EXTENSION_NAME,
    badgeSelector: BADGE_SELECTOR,
    ownedTargetIds: [],
  };
  const lines = [];
  const ctx = h.ctx(cfg);
  ctx.console = { log: (l) => lines.push(l), error: () => {} };
  ctx.openTab = async (...args) => {
    openCalls.push(args);
    counters.popupOpens++;
    tabsRef.current = [...tabsRef.current, { targetId: "diff-popup-99", url: args[0], active: false, focusedWindow: 1 }];
    return undefined; // 1-arg openTab returning void/undefined
  };
  await vm.runInNewContext(`(async () => {\n${buildRepairScript()}\n})()`, ctx);
  const r = JSON.parse(lines.find((l) => l.startsWith("TAB_HEALTH_RECEIPT ")).slice("TAB_HEALTH_RECEIPT ".length));
  assert.equal(openCalls.length, 1);
  assert.equal(openCalls[0].length, 1, "must call 1-arg openTab(popupUrl)");
  assert.equal(r.action, "restored");
  assert.equal(r.targetId, "aside-target-g9");
  assert.equal(r.popupClosed, true, "attachBrowserTab returned a real handle object so closeTab closes and verifies removal");
  assert.equal(r.focusPreserved, true);
  assert.equal(counters.popupCloses, 1);
  assert.equal(tabsRef.current.some((t) => t.targetId === "diff-popup-99"), false, "popup must be removed from listBrowserTabs");
});

test("P1-2: throws inside openTab / attachBrowserTab / chrome.tabs.create still emit TAB_HEALTH_RECEIPT with real popupClosed & focusPreserved", async () => {
  const extId = expectedIdForPath("/ext");
  const cfg = {
    alias: "G9",
    canonicalUrl: "https://gemini.google.com/u/2/agent",
    email: "dyn@example.com",
    extensionId: extId,
    extensionName: DEFAULT_EXTENSION_NAME,
    badgeSelector: BADGE_SELECTOR,
    ownedTargetIds: [],
  };
  for (const mode of ["open_throws", "attach_throws", "create_throws"]) {
    const tabsRef = { current: [{ targetId: "u1", url: "https://example.com", active: true, focusedWindow: 1 }] };
    const counters = {};
    const h = makeFaithfulAsideHarness({ tabsRef, counters, domState: { extId } });
    const lines = [];
    const ctx = h.ctx(cfg);
    ctx.console = { log: (l) => lines.push(l), error: () => {} };
    if (mode === "open_throws") {
      ctx.openTab = async () => { throw new Error("boom_open"); };
    } else if (mode === "attach_throws") {
      ctx.openTab = async (url) => {
        tabsRef.current = [...tabsRef.current, { targetId: "popup-att", url, active: false, focusedWindow: 1 }];
        return undefined;
      };
      ctx.attachBrowserTab = async () => { throw new Error("boom_attach"); };
    } else if (mode === "create_throws") {
      ctx.openTab = async (url) => {
        const nt = { targetId: "popup-crt", url, active: false, focusedWindow: 1 };
        tabsRef.current = [...tabsRef.current, nt];
        return {
          targetId: nt.targetId,
          active: false,
          evaluate: async (fn, arg) => {
            if (arg) throw new Error("boom_create");
            return { runtimeId: extId, name: DEFAULT_EXTENSION_NAME, tabActive: false };
          },
        };
      };
    }
    await vm.runInNewContext(`(async () => {\n${buildRepairScript()}\n})()`, ctx);
    const row = lines.find((l) => l.startsWith("TAB_HEALTH_RECEIPT "));
    assert.ok(row, mode);
    const r = JSON.parse(row.slice("TAB_HEALTH_RECEIPT ".length));
    assert.equal(r.action, "restore_aborted", mode);
    assert.equal(r.reason, "popup_error", mode);
    assert.equal(r.focusPreserved, true, mode);
    assert.equal(r.popupClosed, mode === "create_throws", mode);
  }
});

test("P1-2/P2: check.sh does not synthesize focusPreserved:true on missing receipt; skips restore on all email_mismatch", async () => {
  const checkSrc = fs.readFileSync(path.join(PKG_DIR, "check.sh"), "utf8");
  assert.ok(checkSrc.includes("reason:'missing_tab_health_receipt',focusPreserved:null"));
  assert.ok(checkSrc.includes("reason:'invalid_tab_health_receipt',focusPreserved:null"));
  assert.ok(checkSrc.includes("  const cfg={...agent,marker,fill,cliProbe"));

  const extId = expectedIdForPath("/ext");
  const mismatchTabs = { current: [{ targetId: "other-acct", url: "https://gemini.google.com/u/2/agent", active: false, focusedWindow: 1 }] };
  const counters = {};
  const r = await runRepair(
    { alias: "G9", canonicalUrl: "https://gemini.google.com/u/2/agent", email: "dyn@example.com", extensionId: extId, extensionName: DEFAULT_EXTENSION_NAME, badgeSelector: BADGE_SELECTOR, ownedTargetIds: [] },
    makeFaithfulAsideHarness({ tabsRef: mismatchTabs, counters, domState: { extId, accountLabel: "Google Account: other@example.com" } }),
  );
  assert.equal(r.action, "restore_aborted");
  assert.equal(r.reason, "email_mismatch");
  assert.equal(counters.popupOpens, 0);
});

test("P1-1: closeTab no-op leaves popup in listBrowserTabs so popupClosed is false", async () => {
  const extId = expectedIdForPath("/ext");
  const tabsRef = { current: [{ targetId: "u1", url: "https://example.com", active: true, focusedWindow: 1 }] };
  const h = makeFaithfulAsideHarness({ tabsRef, domState: { extId } });
  const cfg = {
    alias: "G9",
    canonicalUrl: "https://gemini.google.com/u/2/agent",
    email: "dyn@example.com",
    extensionId: extId,
    extensionName: DEFAULT_EXTENSION_NAME,
    badgeSelector: BADGE_SELECTOR,
    ownedTargetIds: [],
  };
  const lines = [];
  const ctx = h.ctx(cfg);
  ctx.console = { log: (l) => lines.push(l), error: () => {} };
  ctx.closeTab = async () => {}; // no-op: tab remains in listBrowserTabs
  await vm.runInNewContext(`(async () => {\n${buildRepairScript()}\n})()`, ctx);
  const r = JSON.parse(lines.find((l) => l.startsWith("TAB_HEALTH_RECEIPT ")).slice("TAB_HEALTH_RECEIPT ".length));
  assert.equal(r.action, "restored");
  assert.equal(r.popupClosed, false);
});

test("P1-2: outer try/catch guarantees TAB_HEALTH_RECEIPT on throws in sel, listBrowserTabs, attachBrowserTab, inspectExistingTab, and reload", async () => {
  const extId = expectedIdForPath("/ext");
  const cfg = {
    alias: "G9",
    canonicalUrl: "https://gemini.google.com/u/2/agent",
    email: "dyn@example.com",
    extensionId: extId,
    extensionName: DEFAULT_EXTENSION_NAME,
    badgeSelector: BADGE_SELECTOR,
    ownedTargetIds: ["g9-owned"],
  };
  for (const mode of ["sel_throws", "list_throws", "pre_attach_throws", "inspect_throws", "reload_throws"]) {
    const tabsRef = {
      current: [
        { targetId: "u1", url: "https://example.com", active: true, focusedWindow: 1 },
        { targetId: "g9-owned", url: "https://gemini.google.com/u/2/agent", active: false, focusedWindow: 1 },
      ],
    };
    const h = makeFaithfulAsideHarness({ tabsRef, domState: { extId, broken: true } });
    const lines = [];
    const ctx = h.ctx(cfg);
    ctx.console = { log: (l) => lines.push(l), error: () => {} };
    if (mode === "sel_throws") {
      ctx.listBrowserTabs = async () => { throw new Error("boom_sel"); };
    } else if (mode === "list_throws") {
      let calls = 0;
      const orig = ctx.listBrowserTabs;
      ctx.listBrowserTabs = async () => { calls++; if (calls === 2) throw new Error("boom_list"); return orig(); };
    } else if (mode === "pre_attach_throws") {
      ctx.attachBrowserTab = async () => { throw new Error("boom_pre_attach"); };
    } else if (mode === "inspect_throws") {
      ctx.attachBrowserTab = async () => ({ evaluate: async () => { throw new Error("boom_inspect"); }, reload: async () => {} });
    } else if (mode === "reload_throws") {
      const origAttach = ctx.attachBrowserTab;
      ctx.attachBrowserTab = async (id) => {
        const handle = await origAttach(id);
        return { ...handle, reload: async () => { throw new Error("boom_reload"); } };
      };
    }
    await vm.runInNewContext(`(async () => {\n${buildRepairScript()}\n})()`, ctx);
    const row = lines.find((l) => l.startsWith("TAB_HEALTH_RECEIPT "));
    assert.ok(row, mode);
    const r = JSON.parse(row.slice("TAB_HEALTH_RECEIPT ".length));
    if (mode === "sel_throws") {
      assert.equal(r.focusPreserved, null, mode);
      assert.equal(r.reason, "focus_check_failed", mode);
    } else {
      assert.equal(r.action, "unverified", mode);
      assert.equal(r.reason, "repair_error", mode);
      assert.equal(r.focusPreserved, true, mode);
    }
  }
});

test("P1: buildRepairScript double-escapes email regex metacharacters and rejects spoofed emails", () => {
  const script = buildRepairScript();
  const expectedLine = "const escaped=email.replace(/[.*+?^${}()|[\\]\\\\]/g,'\\\\$&');";
  assert.ok(script.includes(expectedLine), `rendered script missing expected regex line: ${expectedLine}`);
  const match = script.match(/const escaped=email\.replace\([^;]+;/);
  assert.ok(match, "escaped assignment must exist in rendered script");
  const testEmail = new Function("email", "label", `
    ${match[0]}
    const re=new RegExp('(^|[^A-Za-z0-9._%+-])'+escaped+'($|[^A-Za-z0-9.-])','i');
    return re.test(String(label||''));
  `);
  assert.equal(testEmail("a.b+tag@example.com", "Google Account: User (a.b+tag@example.com)"), true);
  assert.equal(testEmail("a.b+tag@example.com", "Google Account: User (aXb+tag@example.com)"), false);
  assert.equal(testEmail("a.b+tag@example.com", "Google Account: User (a.b+tag@exampleXcom)"), false);
  assert.equal(testEmail("dyn@example.com", "Google Account: User (dyn@exampleXcom)"), false);
});
