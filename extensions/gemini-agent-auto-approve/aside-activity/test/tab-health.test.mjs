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
  const hex = crypto.createHash("sha256").update(path.resolve(p), "utf8").digest("hex").slice(0, 32);
  return [...hex].map((ch) => String.fromCharCode(97 + parseInt(ch, 16))).join("");
}

function makeFakeAsideHarness({ tabsRef, popupMetaOverride = null, domState = {}, counters = {} }) {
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
              // Real Chrome returns a numeric tab id, NOT an Aside targetId.
              return { id: 777, url, active };
            },
          },
        };
        return vm.runInNewContext(`(${fn.toString()})(arg)`, { chrome, arg });
      }
      const st = domState.byTarget?.[tab.targetId] || domState;
      const qsa = (s) => {
        if (s.includes("Google Account")) return [{ ariaLabel: `Google Account: ${st.email || "dyn@example.com"}` }];
        if (s === "textarea") return st.textarea ? [{ value: st.textarea, disabled: false, readOnly: false, offsetParent: {} }] : [];
        if (s === "[contenteditable]") return st.contenteditable ? [{ innerText: st.contenteditable, getAttribute: () => "true" }] : [];
        if (s.includes('role="textbox"')) return st.input ? [{ value: st.input, disabled: false, readOnly: false, offsetParent: {} }] : [];
        return [];
      };
      const qs = (s) => {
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
    async close() {
      counters.popupCloses++;
      writeTabs(readTabs().filter((t) => t.targetId !== tab.targetId));
    },
  });

  return {
    makeHandle,
    ctx: (cfg) => ({
      cfg: { ...cfg, waitMs: 0, popupWaitMs: 0 },
      console,
      Set,
      sleep: async () => {},
      listBrowserTabs: async () => readTabs().map((t) => ({ ...t })),
      attachTab: async (id) => makeHandle(readTabs().find((t) => t.targetId === id)),
      openTab: async (url, opts) => {
        counters.popupOpens++;
        const nt = { targetId: "owned-popup-1", url, active: Boolean(opts && opts.active), focusedWindow: 1 };
        writeTabs([...readTabs(), nt]);
        return makeHandle(nt);
      },
    }),
  };
}

async function runRepair(cfg, harness) {
  const lines = [];
  const ctx = harness.ctx(cfg);
  ctx.console = { log: (s) => lines.push(s) };
  await vm.runInNewContext(`(async () => {\n${buildRepairScript()}\n})()`, ctx);
  const row = lines.find((l) => l.startsWith("TAB_HEALTH_RECEIPT "));
  assert.ok(row, "expected TAB_HEALTH_RECEIPT");
  return JSON.parse(row.slice("TAB_HEALTH_RECEIPT ".length));
}

test("dynamic routes, zero hardcoded G1/G2/G3 or emails, and canonical URL stripping", () => {
  const src = fs.readFileSync(path.join(PKG_DIR, "tab-health.mjs"), "utf8");
  assert.ok(!/@(gmail|google|googlemail)\.com/i.test(src));
  assert.ok(!/CONFIGURED_ROUTES/.test(src));
  assert.ok(!/\bensurePersistentTab\b/.test(src), "duplicate ensurePersistentTab must be removed");
  assert.equal(BADGE_SELECTOR, "#gemini-agent-auto-approve-badge");

  assert.equal(canonicalAgentUrl("https://gemini.google.com/u/1/agent?pageId=none"), "https://gemini.google.com/u/1/agent");
  assert.equal(canonicalAgentUrl("https://gemini.google.com/agent/?a=1#h"), "https://gemini.google.com/agent");
  assert.equal(isEphemeralProbeUrl("https://gemini.google.com/u/1/agent?pageId=none"), true);
  assert.equal(isEphemeralProbeUrl("https://gemini.google.com/u/1/agent"), false);
  assert.throws(() => canonicalAgentUrl("https://gemini.google.com/app"), /invalid_agent_path/);

  const route = resolveAgentRoute(
    { alias: "G9", profile: "u5", url: "https://gemini.google.com/u/2/agent?pageId=none", email: "dyn@example.com" },
    { account: "acct-1", profile: "u1" },
  );
  assert.equal(route.canonicalUrl, "https://gemini.google.com/u/2/agent");
  assert.equal(route.isQueryProbe, true);
  assert.equal(route.profile, "u5");
});

test("resolveExtensionId derives unpacked ID from HOME default when base and agent config are empty", () => {
  const fakeHome = "/tmp/fake-home-1137";
  const defaultPath = path.join(fakeHome, "extensions", "gemini-agent-auto-approve");
  assert.equal(resolveExtensionId({ extensionId: "", extensionPath: "", homeDir: fakeHome }), expectedIdForPath(defaultPath));
  assert.equal(resolveExtensionId({ homeDir: fakeHome }), expectedIdForPath(defaultPath));
  const overridePath = "/opt/custom/gemini-agent-auto-approve";
  assert.equal(resolveExtensionId({ extensionPath: overridePath, homeDir: fakeHome }), expectedIdForPath(overridePath));
  const overrideId = expectedIdForPath("/opt/id-only");
  assert.equal(resolveExtensionId({ extensionId: overrideId, extensionPath: overridePath, homeDir: fakeHome }), overrideId);
  assert.throws(() => resolveExtensionId({ extensionId: "bad" }), /invalid_extension_id/);
  assert.throws(() => resolveExtensionId({}), /missing_extension_id_or_path/);
});

test("buildRepairScript enforces popup runtime.id, name, chrome.tabs.getCurrent inactive, draft types, active/unowned, and observeOnly", async () => {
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

  // Popup verification failures abort and close ONLY owned popup with 0 creates.
  for (const c of [
    { name: "runtime_id", meta: { runtimeId: expectedIdForPath("/other"), name: DEFAULT_EXTENSION_NAME, tabActive: false }, reason: "popup_runtime_id_mismatch" },
    { name: "name", meta: { runtimeId: extId, name: "Other Ext", tabActive: false }, reason: "popup_name_mismatch" },
    { name: "tabActive", meta: { runtimeId: extId, name: DEFAULT_EXTENSION_NAME, tabActive: true }, reason: "popup_not_inactive" },
  ]) {
    const tabsRef = { current: [{ targetId: "u1", url: "https://example.com", active: true, focusedWindow: 1 }] };
    const counters = {};
    const h = makeFakeAsideHarness({ tabsRef, popupMetaOverride: c.meta, counters, domState: { extId } });
    const r = await runRepair(baseCfg, h);
    assert.equal(r.action, "restore_aborted", c.name);
    assert.equal(r.reason, c.reason, c.name);
    assert.equal(counters.creates, 0, c.name);
    assert.equal(counters.popupCloses, 1, c.name);
    assert.equal(tabsRef.current.length, 1, c.name);
  }

  // Draft protection for textarea, contenteditable, and active input.
  for (const draft of [
    { label: "textarea", textarea: "unsent prompt" },
    { label: "contenteditable", contenteditable: "draft reply" },
    { label: "input", input: "search draft" },
  ]) {
    const tabsRef = {
      current: [
        { targetId: "u1", url: "https://example.com", active: true, focusedWindow: 1 },
        { targetId: "g9-owned", url: "https://gemini.google.com/u/2/agent", active: false, focusedWindow: 1 },
      ],
    };
    const counters = {};
    const h = makeFakeAsideHarness({ tabsRef, counters, domState: { extId, broken: true, ...draft } });
    const r = await runRepair(baseCfg, h);
    assert.equal(r.action, "reload_refused", draft.label);
    assert.equal(r.refusedReason, "draft_present", draft.label);
    assert.equal(counters.reloads, 0, draft.label);
  }

  // Active & unowned broken tabs are never reloaded.
  for (const c of [
    { label: "active", active: true, owned: ["g9-owned"], reason: "active_tab" },
    { label: "unowned", active: false, owned: [], reason: "unowned_tab" },
  ]) {
    const tabsRef = {
      current: [{ targetId: "g9-owned", url: "https://gemini.google.com/u/2/agent", active: c.active, focusedWindow: 1 }],
    };
    const counters = {};
    const h = makeFakeAsideHarness({ tabsRef, counters, domState: { extId, broken: true } });
    const r = await runRepair({ ...baseCfg, ownedTargetIds: c.owned }, h);
    assert.equal(r.action, "reload_refused", c.label);
    assert.equal(r.refusedReason, c.reason, c.label);
    assert.equal(counters.reloads, 0, c.label);
  }

  // observeOnly on missing tab performs zero mutations (no create, no reload, no popup).
  const obsTabs = { current: [{ targetId: "u1", url: "https://example.com", active: true, focusedWindow: 1 }] };
  const obsCounters = {};
  const obsH = makeFakeAsideHarness({ tabsRef: obsTabs, counters: obsCounters, domState: { extId } });
  const obsR = await runRepair({ ...baseCfg, observeOnly: true }, obsH);
  assert.equal(obsR.action, "observe_missing");
  assert.equal(obsR.mutated, false);
  assert.equal(obsCounters.creates, 0);
  assert.equal(obsCounters.reloads, 0);
  assert.equal(obsCounters.popupOpens, 0);
  assert.equal(obsCounters.popupCloses, 0);
});

test("check.sh end-to-end: empty extension config derives ID from HOME, binds real Aside targetId from diff, reloads next tick when broken, and skips mutation under --observe-only", () => {
  const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "mairon-th-s3-"));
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
    const tabHealthStateFile = path.join(tmpHome, "tab-health-state.json");
    fs.writeFileSync(
      tabsFile,
      JSON.stringify([
        { targetId: "user-1", url: "https://example.com/work", active: true, focusedWindow: 1 },
        { targetId: "g9-probe", url: "https://gemini.google.com/u/2/agent?pageId=none", active: false, focusedWindow: 1 },
      ]),
    );
    fs.writeFileSync(tabHealthStateFile, JSON.stringify({ broken: false, reloads: 0, popupOpens: 0 }));

    const fakeAside = path.join(bin, "aside");
    fs.writeFileSync(
      fakeAside,
      `#!/usr/bin/env node
const fs = require('node:fs');
const vm = require('node:vm');
const script = process.argv.at(-1);
const tabsFile = ${JSON.stringify(tabsFile)};
const stFile = ${JSON.stringify(tabHealthStateFile)};
const expectedExtId = ${JSON.stringify(expectedExtId)};
const readTabs = () => JSON.parse(fs.readFileSync(tabsFile, 'utf8'));
const writeTabs = (t) => fs.writeFileSync(tabsFile, JSON.stringify(t));
const readSt = () => JSON.parse(fs.readFileSync(stFile, 'utf8'));
const writeSt = (s) => fs.writeFileSync(stFile, JSON.stringify(s));
if (!script.includes('TAB_HEALTH_RECEIPT')) {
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
        runtime: { id: expectedExtId, getManifest: () => ({ name: 'Gemini Agent Auto-Approve' }) },
        tabs: {
          getCurrent: async () => ({ id: 42, active: false }),
          create: async ({ url, active }) => {
            const tabs = readTabs();
            tabs.push({ targetId: 'aside-target-g9', url, active, focusedWindow: 1 });
            writeTabs(tabs);
            return { id: 777, url, active }; // numeric id != Aside targetId
          },
        },
      };
      return vm.runInNewContext('(' + fn.toString() + ')(arg)', { chrome, arg });
    }
    const st = readSt();
    const document = {
      querySelectorAll: (s) => s.includes('Google Account') ? [{ ariaLabel: 'Google Account: dyn@example.com' }] : [],
      querySelector: (s) => {
        if (s === '#gemini-agent-auto-approve-badge') return { textContent: 'Gemini auto-approve: ON · 0', dataset: { version: '1.5.0' }, getAttribute: (k) => k === 'data-sidebar-waiting' ? '0' : null };
        if (s === 'button[aria-label$=", open activity"]') return st.broken ? null : {};
        return null;
      },
    };
    const u = new URL(tab.url);
    return vm.runInNewContext('(' + fn.toString() + ')(arg)', { document, location: { origin: u.origin, pathname: u.pathname }, arg });
  },
  async reload() {
    const st = readSt();
    st.broken = false;
    st.reloads = (st.reloads || 0) + 1;
    writeSt(st);
  },
  async close() {
    writeTabs(readTabs().filter((t) => t.targetId !== tab.targetId));
  },
});
const ctx = {
  console, Set, sleep: async () => {},
  listBrowserTabs: async () => readTabs(),
  attachTab: async (id) => makeHandle(readTabs().find((t) => t.targetId === id)),
  openTab: async (url, opts) => {
    const st = readSt();
    st.popupOpens = (st.popupOpens || 0) + 1;
    writeSt(st);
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
    // Intentionally omit extensionId and extensionPath at both base and agent level!
    fs.writeFileSync(
      path.join(state, "config.json"),
      JSON.stringify({
        account: "acct-dyn",
        profile: "u5",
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
    const readReceipts = () => fs.readFileSync(path.join(state, "receipts.jsonl"), "utf8").trim().split("\n").map((l) => JSON.parse(l));

    // Tick 0 (--observe-only): zero mutations, no popup opened.
    const r0 = spawnSync("/bin/bash", [checkSh, "--observe-only", "--no-approve"], { encoding: "utf8", env, timeout: 15000 });
    assert.equal(r0.status, 0, r0.stderr + r0.stdout);
    assert.equal(readReceipts()[0].tabHealth.action, "observe_missing");
    assert.equal(JSON.parse(fs.readFileSync(tabHealthStateFile, "utf8")).popupOpens, 0);

    // Tick 1: derives unpacked extensionId from HOME, creates via popup, binds real Aside targetId 'aside-target-g9' (NOT numeric 777).
    const r1 = spawnSync("/bin/bash", [checkSh, "--no-approve"], { encoding: "utf8", env, timeout: 15000 });
    assert.equal(r1.status, 0, r1.stderr + r1.stdout);
    const th1 = readReceipts()[1].tabHealth;
    assert.equal(th1.action, "restored");
    assert.equal(th1.extensionId, expectedExtId);
    assert.equal(th1.targetId, "aside-target-g9");
    assert.equal(th1.chromeTabId, 777);
    assert.equal(th1.popupClosed, true);
    assert.equal(th1.badgeHealth.ok, true);
    const ownedMap = JSON.parse(fs.readFileSync(path.join(state, "tab-health-owned.json"), "utf8"));
    assert.deepEqual(ownedMap["u5|https://gemini.google.com/u/2/agent"], ["aside-target-g9"]);

    // Tick 2: broken owned inactive draft-free tab -> reloads 'aside-target-g9' and recovers with zero duplicates.
    fs.writeFileSync(tabHealthStateFile, JSON.stringify({ broken: true, reloads: 0, popupOpens: 1 }));
    const r2 = spawnSync("/bin/bash", [checkSh, "--no-approve"], { encoding: "utf8", env, timeout: 15000 });
    assert.equal(r2.status, 0, r2.stderr + r2.stdout);
    const th2 = readReceipts()[2].tabHealth;
    assert.equal(th2.action, "reloaded");
    assert.equal(th2.targetId, "aside-target-g9");
    assert.equal(th2.recovered, true);
    assert.equal(JSON.parse(fs.readFileSync(tabHealthStateFile, "utf8")).reloads, 1);
    assert.equal(JSON.parse(fs.readFileSync(tabsFile, "utf8")).filter((t) => t.url === "https://gemini.google.com/u/2/agent").length, 1);
  } finally {
    fs.rmSync(tmpHome, { recursive: true, force: true });
  }
});

test("evaluateBadgeHealth separates canonical badge health from query-probe missing badge", () => {
  const ok = evaluateBadgeHealth({
    canonicalBadge: { present: true, text: "ON", version: "1.5.0", waitingCount: 0 },
    probeBadge: { present: false },
    probeUrl: "https://gemini.google.com/u/2/agent?pageId=none",
  });
  assert.equal(ok.ok, true);
  assert.equal(ok.probeMissingExpected, true);
  const miss = evaluateBadgeHealth({ canonicalBadge: { present: false }, probeBadge: { present: false }, probeUrl: "https://gemini.google.com/agent?pageId=none" });
  assert.equal(miss.ok, false);
  assert.equal(miss.status, "missing_on_canonical");

  const classified = classifyProfileTabs(
    [
      { targetId: "u1", url: "https://example.com" },
      { targetId: "g9", url: "https://gemini.google.com/u/2/agent" },
      { targetId: "g9p", url: "https://gemini.google.com/u/2/agent?pageId=none" },
    ],
    "https://gemini.google.com/u/2/agent",
  );
  assert.equal(classified.profileTabCount, 3);
  assert.equal(classified.agentTabCount, 2);
  assert.equal(classified.canonicalTabs.length, 1);
  assert.equal(classified.probeTabs.length, 1);
});
