import test from "node:test";
import assert from "node:assert/strict";
import http from "node:http";
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import vm from "node:vm";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const PKG_DIR = path.resolve(HERE, "..");
const ACTIVITY_SRC = fs.readFileSync(path.join(PKG_DIR, "activity.js"), "utf8");
const INSTALL_SH = path.join(PKG_DIR, "install.sh");
const PLIST_TEMPLATE = path.join(PKG_DIR, "org.jleechan.gemini-activity.plist");

class FakeElement {
  constructor(tag, { attrs = {}, text = "", children = [], parent = null } = {}) {
    this.tagName = tag.toUpperCase();
    this.attrs = { ...attrs };
    this._ownText = text;
    this.children = [];
    this.parentElement = parent;
    this.offsetParent = {};
    this.open = true;
    for (const child of children) {
      this.appendChild(child);
    }
  }

  appendChild(child) {
    child.parentElement = this;
    this.children.push(child);
    return child;
  }

  get ariaLabel() {
    return this.attrs["aria-label"] ?? "";
  }

  getAttribute(name) {
    return Object.prototype.hasOwnProperty.call(this.attrs, name) ? this.attrs[name] : null;
  }

  get innerText() {
    if (this.children.length === 0) {
      return this._ownText;
    }
    const parts = [];
    if (this._ownText) parts.push(this._ownText);
    for (const child of this.children) {
      const t = child.innerText;
      if (t) parts.push(t);
    }
    return parts.join("\n");
  }

  matches(selector) {
    if (selector === "button") return this.tagName === "BUTTON";
    if (selector === "h3") return this.tagName === "H3";
    if (selector === "section") return this.tagName === "SECTION";
    if (selector === '[data-testid="vega-activity-panel-skeleton"]') return this.attrs["data-testid"] === "vega-activity-panel-skeleton";
    if (selector === '[aria-busy="true"]') return this.attrs["aria-busy"] === "true";
    if (selector === 'aside[aria-label="Activity"]') {
      return this.tagName === "ASIDE" && this.ariaLabel === "Activity";
    }
    if (
      selector === 'button[aria-label="Agent, open activity"]' ||
      selector === 'button[aria-label$=", open activity"]'
    ) {
      return this.tagName === "BUTTON" && this.ariaLabel.endsWith(", open activity");
    }
    if (selector === '[role=dialog],[role=alertdialog],dialog[open]') {
      return ["dialog", "alertdialog"].includes(this.attrs.role) || this.tagName === "DIALOG";
    }
    if (selector === 'button[aria-label^="Stop "]') {
      return this.tagName === "BUTTON" && this.ariaLabel.startsWith("Stop ");
    }
    if (selector === '[aria-label*="Google Account"]') {
      return this.ariaLabel.includes("Google Account");
    }
    if (selector === 'aside[aria-label="Activity"] button[aria-label="Close panel"]') {
      return (
        this.tagName === "BUTTON" &&
        this.ariaLabel === "Close panel" &&
        this._hasAncestor((el) => el.tagName === "ASIDE" && el.ariaLabel === "Activity")
      );
    }
    if (selector === '[contenteditable=true][aria-label="Ask Gemini"]') {
      return this.attrs.contenteditable === "true" && this.ariaLabel === "Ask Gemini";
    }
    if (selector === 'button[aria-label="Send message"]') {
      return this.tagName === "BUTTON" && this.ariaLabel === "Send message";
    }
    return false;
  }

  closest(selector) {
    let cur = this;
    while (cur) {
      if (cur.matches(selector)) return cur;
      cur = cur.parentElement;
    }
    return null;
  }

  _hasAncestor(pred) {
    let cur = this.parentElement;
    while (cur) {
      if (pred(cur)) return true;
      cur = cur.parentElement;
    }
    return false;
  }

  querySelectorAll(selector) {
    const out = [];
    const visit = (node) => {
      for (const child of node.children) {
        if (child.matches(selector)) out.push(child);
        visit(child);
      }
    };
    visit(this);
    return out;
  }

  querySelector(selector) {
    return this.querySelectorAll(selector)[0] ?? null;
  }

  compareDocumentPosition(other) {
    const order = [];
    let root = this;
    while (root.parentElement) root = root.parentElement;
    const walk = (n) => {
      order.push(n);
      for (const c of n.children) walk(c);
    };
    walk(root);
    const iSelf = order.indexOf(this);
    const iOther = order.indexOf(other);
    if (iSelf === -1 || iOther === -1) return 0;
    if (iSelf < iOther) return 4; // DOCUMENT_POSITION_FOLLOWING
    if (iSelf > iOther) return 2; // DOCUMENT_POSITION_PRECEDING
    return 0;
  }

  click() {
    this.clicked = (this.clicked || 0) + 1;
  }
}

function buildSyntheticDom({
  email,
  liveCards,
  earlierCards = [],
  includeCancelMismatch = false,
}) {
  const root = new FakeElement("body");
  root.appendChild(
    new FakeElement("button", {
      attrs: { "aria-label": `Google Account: Test (${email})` },
    })
  );

  const openBtn = new FakeElement("button", {
    attrs: { "aria-label": "Agent, open activity" },
  });
  root.appendChild(openBtn);
  root.appendChild(new FakeElement("div", {
    attrs: { contenteditable: "true", "aria-label": "Ask Gemini" },
  }));
  root.appendChild(new FakeElement("button", { attrs: { "aria-label": "Send message" } }));

  const aside = new FakeElement("aside", {
    attrs: { "aria-label": "Activity" },
    text: "Gemini",
  });
  aside.appendChild(new FakeElement("button", { attrs: { "aria-label": "Close panel" } }));

  liveCards.forEach((card, idx) => {
    const cardEl = new FakeElement("div", { text: card.title });
    cardEl.appendChild(
      new FakeElement("button", {
        attrs: { "aria-label": `Stop ${card.title}` },
      })
    );
    if (!includeCancelMismatch || idx !== 0) {
      cardEl.appendChild(new FakeElement("span", { text: "cancel" }));
    }
    if (card.needsApproval) {
      cardEl.appendChild(new FakeElement("button", { text: "Needs approval" }));
    }
    aside.appendChild(cardEl);
  });

  aside.appendChild(new FakeElement("h3", { text: "Earlier" }));

  for (const oldCard of earlierCards) {
    const oldEl = new FakeElement("div", { text: oldCard.title });
    oldEl.appendChild(
      new FakeElement("button", {
        attrs: { "aria-label": `Stop ${oldCard.title}` },
      })
    );
    if (oldCard.needsApproval) {
      oldEl.appendChild(new FakeElement("button", { text: "Needs approval" }));
    }
    aside.appendChild(oldEl);
  }

  // Activity panel appears after clicking the open button.
  let panelOpen = false;
  const document = {
    body: root,
    querySelector(selector) {
      if (selector === 'aside[aria-label="Activity"]' && !panelOpen) return null;
      return root.querySelector(selector);
    },
    querySelectorAll(selector) {
      return root.querySelectorAll(selector);
    },
  };

  return {
    document,
    openPanel() {
      if (!panelOpen) {
        panelOpen = true;
        root.appendChild(aside);
      }
    },
  };
}

async function runActivityScript({ cfg, dom, onSleep, onFill, check = async () => ({status:204}) }) {
  const tabs = [
    {
      targetId: "user-active-tab",
      active: true,
      focusedWindow: true,
      url: "https://example.com/work",
    },
  ];

  const pageUrl = new URL(cfg.url);
  const fakeLocation = {
    origin: pageUrl.origin,
    pathname: pageUrl.pathname,
  };

  const tab = {
    async evaluate(fn, ...args) {
      const script = new vm.Script(`(${fn.toString()})(...__args)`);
      const sandbox = {
        document: dom.document,
        location: fakeLocation,
        __args: args,
      };
      return script.runInNewContext(sandbox);
    },
    locator(selector) {
      return {
        async count() {
          return dom.document.querySelectorAll(selector).length;
        },
        async click() {
          const matches = dom.document.querySelectorAll(selector);
          assert.equal(matches.length, 1, `expected 1 match for ${selector}`);
          matches[0].click();
          if (selector === 'button[aria-label="Send message"]') {
            const box = dom.document.querySelector('[contenteditable=true][aria-label="Ask Gemini"]');
            dom.document.body.appendChild(new FakeElement("div", { text: box?._ownText || "" }));
            if (box) box._ownText = "";
          }
          if (
            selector === 'button[aria-label="Agent, open activity"]' ||
            selector === 'button[aria-label$=", open activity"]'
          ) {
            dom.openPanel();
          }
        },
        async innerText() {
          const el = dom.document.querySelector(selector);
          return el ? el.innerText : "";
        },
        async fill(text) {
          const el = dom.document.querySelector(selector);
          if (el) el._ownText = text;
          onFill?.();
        },
      };
    },
    async reload() {},
  };

  const listBrowserTabs = async () => tabs.map((t) => ({ ...t }));
  const openTab = async (url) => {
    tabs.push({
      targetId: "bg-agent-tab",
      active: false,
      focusedWindow: false,
      url,
    });
    return tab;
  };
  const sleep = async (ms = 0) => {
    if (onSleep) onSleep(ms);
  };

  const logs = [];
  const fakeConsole = {
    log(...parts) {
      logs.push(parts.join(" "));
    },
  };

  const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
  const runner = new AsyncFunction(
    "cfg",
    "listBrowserTabs",
    "openTab",
    "sleep",
    "console", "fetch",
    ACTIVITY_SRC
  );
  await runner(cfg, listBrowserTabs, openTab, sleep, fakeConsole, check);

  const line = logs.find((entry) => entry.startsWith("ACTIVITY_RECEIPT "));
  assert.ok(line, `expected ACTIVITY_RECEIPT log, got: ${JSON.stringify(logs)}`);
  return JSON.parse(line.slice("ACTIVITY_RECEIPT ".length));
}

function approvalFixtureCfg(alias = "G2", account = "two") {
  return { alias, email: `agent-${account}@example.com`, url: `https://gemini.google.com/u/${alias.slice(1)}/agent`,
    marker: `${alias}-REFILL-1`, fill: false, approve: true, approveDryRun: false,
    until: Math.floor(Date.now() / 1000) + 3600 };
}
function runG2ApprovalFixture(dom) {
  return runActivityScript({ dom, cfg: approvalFixtureCfg() });
}

test("11 Stop buttons + 4 Needs approval pills before Earlier => active=11, needsApproval=4, activeProgressing=7", async () => {
  const liveCards = Array.from({ length: 11 }, (_, i) => ({
    title: `Task ${i + 1}`,
    needsApproval: [1, 3, 6, 9].includes(i),
  }));
  const earlierCards = [
    { title: "Old Finished Task", needsApproval: true },
    { title: "Another Earlier Task", needsApproval: false },
  ];
  const dom = buildSyntheticDom({
    email: "agent-one@example.com",
    liveCards,
    earlierCards,
  });

  const receipt = await runActivityScript({
    cfg: {
      alias: "G1",
      email: "agent-one@example.com",
      url: "https://gemini.google.com/u/1/agent?hl=en",
      marker: "G1-REFILL-1",
      fill: false,
      approve: true,
      approveDryRun: true,
      until: Math.floor(Date.now() / 1000) + 3600,
    },
    dom,
  });

  assert.equal(receipt.agent, "G1");
  assert.equal(receipt.action, "observe");
  assert.equal(receipt.active, 11);
  assert.equal(receipt.needsApproval, 4);
  assert.equal(receipt.activeProgressing, 7);
  assert.equal(receipt.needsApprovalFound, 4);
  assert.equal(receipt.needsApprovalRemaining, 4);
  assert.equal(receipt.approvedCount, 0);
  assert.equal(receipt.approvalAction, "dry_run");
  assert.deepEqual(receipt.approvedTitles, ["Task 2", "Task 4", "Task 7", "Task 10"]);
  assert.equal(receipt.focusPreserved, true);
});

test("5 Stop buttons + 0 Needs approval pills => active=5, needsApproval=0, activeProgressing=5", async () => {
  const liveCards = Array.from({ length: 5 }, (_, i) => ({
    title: `Running ${i + 1}`,
    needsApproval: false,
  }));
  const dom = buildSyntheticDom({
    email: "agent-two@example.com",
    liveCards,
  });

  const receipt = await runActivityScript({
    cfg: {
      alias: "G2",
      email: "agent-two@example.com",
      url: "https://gemini.google.com/u/2/agent",
      marker: "G2-REFILL-1",
      fill: false,
      approve: true,
      approveDryRun: true,
      until: Math.floor(Date.now() / 1000) + 3600,
    },
    dom,
  });

  assert.equal(receipt.active, 5);
  assert.equal(receipt.needsApproval, 0);
  assert.equal(receipt.activeProgressing, 5);
  assert.equal(receipt.approvalAction, "none");
  assert.equal(receipt.focusPreserved, true);
});

test("live send requires matching window identity, claim marker, and unpaused state", async () => {
  const dom = buildSyntheticDom({ email: "agent-two@example.com", liveCards: [] });
  const until = Math.floor(Date.now() / 1000) + 3600;
  const base = {
    alias: "G2", email: "agent-two@example.com", url: "https://gemini.google.com/u/2/agent",
    marker: "G2-LIVE-42", fill: true, live: true, instructions: "review task", pauseCheck: "http://127.0.0.1:7777/probe",
    approve: false, until, liveOwner: "cloud-sat-274", liveRevision: "r1", liveUntil: until,
    window: { owner: "cloud-sat-274", revision: "r1", until, claim: "G2-LIVE-42", paused: false },
  };
  assert.equal((await runActivityScript({ cfg: base, dom })).action, "sent");
  for (const check of [async()=>{throw Error("offline");},async()=>({status:503})]) {
    const blocked=buildSyntheticDom({email:base.email,liveCards:[]});
    assert.equal((await runActivityScript({cfg:base,dom:blocked,check})).action,"unverified");
    assert.equal(blocked.document.querySelector('button[aria-label="Send message"]').clicked||0,0);
  }
  for (const window of [
    { ...base.window, owner: "other" },
    { ...base.window, revision: "r0" },
    { ...base.window, until: until - 1 },
    { ...base.window, claim: "G2-LIVE-41" },
    { ...base.window, paused: true },
  ]) {
    const receipt = await runActivityScript({ cfg: { ...base, window }, dom: buildSyntheticDom({ email: "agent-two@example.com", liveCards: [] }) });
    assert.notEqual(receipt.action, "sent");
  }
});

test("host pause endpoint tracks the physical file and retires after the attempt", async () => {
  const dir=fs.mkdtempSync(path.join(process.env.OUTPUT_ROOT||os.tmpdir(),"pause-"));
  const source=fs.readFileSync(path.join(PKG_DIR,"check.sh"),"utf8").match(/const withPauseCheck=[\s\S]*?\n};/)[0];
  const guard=new Function("http","crypto","fs",source+";return withPauseCheck;")(http,crypto,{
    lstatSync:(file,opts)=>fs.lstatSync(path.join(dir,file),opts)
  });
  let endpoint;
  await guard({fill:true},async ({pauseCheck})=>{
    endpoint=pauseCheck;
    assert.equal((await fetch(endpoint)).status,204);
    fs.writeFileSync(path.join(dir,"paused"),"");
    assert.equal((await fetch(endpoint)).status,409);
  });
  await assert.rejects(fetch(endpoint));
});

test("pause after composer fill prevents the actual send click on every send path", async () => {
  for (const mode of ["live","refill","probe"]) {
    const email = "operator@example.com", until = Date.now()/1000 + 60;
    const dom = buildSyntheticDom({email,liveCards:[]});
    const cfg = {alias:"G2",email,url:"https://gemini.google.com/agent",marker:"G2-LIVE-42",
      fill:mode!=="probe",live:mode==="live",approve:false,until,instructions:"review",
      pauseCheck:"http://127.0.0.1:7777/probe",liveOwner:"sat",liveRevision:"r",liveUntil:until,
      window:{owner:"sat",revision:"r",until,claim:"G2-LIVE-42",paused:false}};
    if(mode==="probe")cfg.cliProbe={tag:"health",prompt:"health"};
    let paused=false;
    const r = await runActivityScript({cfg,dom,onFill:()=>{paused=true;},
      check:async()=>({status:paused?409:204})});
    assert.ok(paused,mode);
    assert.equal(dom.document.querySelector('button[aria-label="Send message"]').clicked||0,0,mode);
    assert.equal(mode==="probe"?r.cliProbeAction:r.action,"paused",mode);
  }
});

test("stop/cancel count mismatch marks receipt unverified with null active", async () => {
  const liveCards = Array.from({ length: 11 }, (_, i) => ({
    title: `Mismatch ${i + 1}`,
    needsApproval: false,
  }));
  const dom = buildSyntheticDom({
    email: "agent-one@example.com",
    liveCards,
    includeCancelMismatch: true,
  });

  const receipt = await runActivityScript({
    cfg: {
      alias: "G1",
      email: "agent-one@example.com",
      url: "https://gemini.google.com/u/1/agent",
      marker: "G1-REFILL-1",
      fill: false,
      approve: true,
      approveDryRun: true,
      until: Math.floor(Date.now() / 1000) + 3600,
    },
    dom,
  });

  assert.equal(receipt.active, null);
  assert.equal(receipt.action, "unverified");
  assert.equal(receipt.reason, "stop_cancel_mismatch_11_10");
});

test("plist template uses @HOME@ placeholders and contains no personal paths or secrets", () => {
  const plist = fs.readFileSync(PLIST_TEMPLATE, "utf8");
  assert.ok(plist.includes("@HOME@/.claude/skills/gemini-agent/scripts/check.sh"));
  assert.ok(!plist.includes("/Users/"));
});

test("install.sh idempotently symlinks scripts, backs up existing files, and renders plist without launchctl", () => {
  const tmpHome = fs.mkdtempSync(path.join(process.env.OUTPUT_ROOT || os.tmpdir(), "gemini-activity-install-"));
  try {
    const scriptsDir = path.join(tmpHome, ".claude", "skills", "gemini-agent", "scripts");
    fs.mkdirSync(scriptsDir, { recursive: true });
    fs.writeFileSync(path.join(scriptsDir, "activity.js"), "// old local copy\n", "utf8");

    const run1 = spawnSync("bash", [INSTALL_SH], {
      env: { ...process.env, HOME: tmpHome },
      encoding: "utf8",
    });
    assert.equal(run1.status, 0, run1.stderr);
    assert.match(run1.stdout, /launchctl bootstrap/);

    const linkedActivity = path.join(scriptsDir, "activity.js");
    const linkedCheck = path.join(scriptsDir, "check.sh");
    assert.equal(fs.lstatSync(linkedActivity).isSymbolicLink(), true);
    assert.equal(fs.lstatSync(linkedCheck).isSymbolicLink(), true);
    assert.equal(fs.readlinkSync(linkedActivity), path.join(PKG_DIR, "activity.js"));
    assert.equal(fs.readlinkSync(linkedCheck), path.join(PKG_DIR, "check.sh"));

    const stateDir = path.join(tmpHome, ".local", "state", "gemini-agent");
    const backups = fs.readdirSync(stateDir).filter((f) => f.startsWith("activity.js.backup-"));
    assert.equal(backups.length, 1);
    assert.equal(fs.readFileSync(path.join(stateDir, backups[0]), "utf8"), "// old local copy\n");

    const renderedPlist = path.join(
      tmpHome,
      "Library",
      "LaunchAgents",
      "org.jleechan.gemini-activity.plist"
    );
    const plistText = fs.readFileSync(renderedPlist, "utf8");
    assert.ok(!plistText.includes("@HOME@"));
    assert.ok(plistText.includes(`${tmpHome}/.claude/skills/gemini-agent/scripts/check.sh`));

    // Re-running must be idempotent (no duplicate backups).
    const run2 = spawnSync("bash", [INSTALL_SH], {
      env: { ...process.env, HOME: tmpHome },
      encoding: "utf8",
    });
    assert.equal(run2.status, 0, run2.stderr);
    const backupsAfter = fs.readdirSync(stateDir).filter((f) => f.startsWith("activity.js.backup-"));
    assert.equal(backupsAfter.length, 1);
  } finally {
    fs.rmSync(tmpHome, { recursive: true, force: true });
  }
});

function buildInlineConsentDom({ cardText, ancestorText, email = "agent-two@example.com" }) {
  const allowBtn = new FakeElement("button", { text: "Allow" });
  const denyBtn = new FakeElement("button", { text: "Don't allow" });
  const btnRow = new FakeElement("div", { children: [allowBtn, denyBtn] });
  const card = new FakeElement("div", { text: cardText, children: [btnRow] });
  const mid1 = new FakeElement("div", { children: [card] });
  const mid2 = new FakeElement("div", { text: ancestorText, children: [mid1] });

  const dom = buildSyntheticDom({
    email,
    liveCards: [{ title: "Review PR", needsApproval: true }],
  });
  let cardPresent = true;
  dom.document.body.appendChild(mid2);

  const origClick = allowBtn.click.bind(allowBtn);
  allowBtn.click = () => {
    origClick();
    cardPresent = false;
    // Also clear the "Needs approval" pill when the consent card is accepted.
    const pill = dom.document
      .querySelectorAll("button")
      .find((b) => b.innerText.trim() === "Needs approval");
    if (pill) pill._ownText = "Running";
  };

  const origQueryAll = dom.document.querySelectorAll.bind(dom.document);
  dom.document.querySelectorAll = (sel) =>
    origQueryAll(sel).filter((el) => cardPresent || (el !== allowBtn && el !== denyBtn));

  return { dom, allowBtn };
}

test("inline Allow clicks when payment keywords appear only in distant ancestor task text", async () => {
  const { dom, allowBtn } = buildInlineConsentDom({
    cardText: "Allow reading GitHub PR #13016 status?",
    ancestorText: "Payments lane prod deploy stripe billing context from earlier task",
  });

  const receipt = await runG2ApprovalFixture(dom);

  assert.equal(allowBtn.clicked, 1);
  assert.equal(receipt.approvedCount, 1);
  assert.equal(receipt.needsApprovalRemaining, 0);
  assert.equal(receipt.approvalAction, "approved");
});

test("inline Allow still holds on payment_hold when keyword is inside the consent card itself", async () => {
  const { dom, allowBtn } = buildInlineConsentDom({
    cardText: "Allow charging credit card payment via Stripe billing?",
    ancestorText: "Normal task wrapper",
  });

  const receipt = await runG2ApprovalFixture(dom);

  assert.equal(allowBtn.clicked || 0, 0);
  assert.equal(receipt.approvedCount, 0);
  assert.equal(receipt.needsApprovalRemaining, 1);
  assert.equal(receipt.approvalReason, "payment_hold");
});

test("approveCards polls for delayed inline consent button render (>1.5s)", async () => {
  const dom = buildSyntheticDom({
    email: "agent-three@example.com",
    liveCards: [{ title: "Delayed card", needsApproval: true }],
  });
  const allowBtn = new FakeElement("button", { text: "Allow" });
  const denyBtn = new FakeElement("button", { text: "Don't allow" });
  new FakeElement("div", {
    text: "Allow reading PR status?",
    children: [new FakeElement("div", { children: [allowBtn, denyBtn] })],
  });

  let pill = null;
  let elapsedAfterClick = 0;
  let pillClicked = false;
  let cardRendered = false;
  let cardDismissed = false;
  const origOpenPanel = dom.openPanel.bind(dom);
  dom.openPanel = () => {
    origOpenPanel();
    pill = dom.document
      .querySelectorAll("button")
      .find((b) => b.innerText.trim() === "Needs approval");
    const origPillClick = pill.click.bind(pill);
    pill.click = () => {
      origPillClick();
      pillClicked = true;
    };
  };
  const origAllowClick = allowBtn.click.bind(allowBtn);
  allowBtn.click = () => {
    origAllowClick();
    cardDismissed = true;
    pill._ownText = "Running";
  };

  const origQueryAll = dom.document.querySelectorAll.bind(dom.document);
  dom.document.querySelectorAll = (sel) => {
    if (cardRendered && !cardDismissed && sel === "button") {
      return [...origQueryAll(sel), allowBtn, denyBtn];
    }
    return origQueryAll(sel);
  };

  const receipt = await runActivityScript({
    cfg: approvalFixtureCfg("G3", "three"),
    dom,
    onSleep(ms) {
      if (pillClicked && !cardRendered) {
        elapsedAfterClick += ms;
        if (elapsedAfterClick >= 2250) {
          cardRendered = true;
        }
      }
    },
  });

  assert.equal(allowBtn.clicked, 1);
  assert.ok(elapsedAfterClick >= 2250);
  assert.equal(receipt.approvedCount, 1);
  assert.equal(receipt.needsApprovalRemaining, 0);
  assert.equal(receipt.approvalAction, "approved");
});

test("approveCards polls approveScan for delayed pill clear (>3.5s) and stops early", async () => {
  const { dom, allowBtn } = buildInlineConsentDom({
    cardText: "Allow reading GitHub PR status?",
    ancestorText: "Normal wrapper",
  });

  // Override allowBtn click so the pill clears only after 4.5s+ of polling.
  let confirmed = false;
  let elapsedAfterConfirm = 0;
  let pollSleeps = 0;
  allowBtn.click = () => {
    allowBtn.clicked = (allowBtn.clicked || 0) + 1;
    confirmed = true;
  };
  const origQueryAll = dom.document.querySelectorAll.bind(dom.document);
  dom.document.querySelectorAll = (sel) =>
    origQueryAll(sel).filter((el) => !confirmed || el !== allowBtn);

  const receipt = await runActivityScript({
    cfg: approvalFixtureCfg("G2", "two"),
    dom,
    onSleep(ms) {
      if (confirmed) {
        elapsedAfterConfirm += ms;
        pollSleeps += 1;
        if (elapsedAfterConfirm >= 4500) {
          const pill = dom.document
            .querySelectorAll("button")
            .find((b) => b.innerText.trim() === "Needs approval");
          if (pill) pill._ownText = "Running";
        }
      }
    },
  });

  assert.equal(allowBtn.clicked, 1);
  assert.equal(elapsedAfterConfirm, 4500);
  assert.equal(pollSleeps, 3);
  assert.equal(receipt.approvedCount, 1);
  assert.equal(receipt.needsApprovalRemaining, 0);
  assert.equal(receipt.approvalAction, "approved");
});

test("genuine stuck button after confirm reports button_not_cleared with approvedCount=0 and bounded polls", async () => {
  const { dom, allowBtn } = buildInlineConsentDom({
    cardText: "Allow reading GitHub PR status?",
    ancestorText: "Normal wrapper",
  });

  let confirmed = false;
  let elapsedAfterConfirm = 0;
  let pollSleeps = 0;
  allowBtn.click = () => {
    allowBtn.clicked = (allowBtn.clicked || 0) + 1;
    confirmed = true;
  };
  const origQueryAll = dom.document.querySelectorAll.bind(dom.document);
  dom.document.querySelectorAll = (sel) =>
    origQueryAll(sel).filter((el) => !confirmed || el !== allowBtn);

  const receipt = await runActivityScript({
    cfg: approvalFixtureCfg("G2", "two"),
    dom,
    onSleep(ms) {
      if (confirmed) {
        elapsedAfterConfirm += ms;
        pollSleeps += 1;
      }
    },
  });

  assert.equal(allowBtn.clicked, 1);
  assert.equal(pollSleeps, 10);
  assert.equal(elapsedAfterConfirm, 15000);
  assert.equal(receipt.approvedCount, 0);
  assert.equal(receipt.needsApprovalRemaining, 1);
  assert.equal(receipt.approvalAction, "partial");
  assert.equal(receipt.approvalReason, "button_not_cleared");
});

test("genuine stuck button without confirm card reports button_not_cleared with bounded polls", async () => {
  const dom = buildSyntheticDom({
    email: "agent-three@example.com",
    liveCards: [{ title: "No modal card", needsApproval: true }],
  });
  let pillClicked = false;
  let elapsedAfterClick = 0;
  let confirmPolls = 0;
  const origOpenPanel = dom.openPanel.bind(dom);
  dom.openPanel = () => {
    origOpenPanel();
    const pill = dom.document
      .querySelectorAll("button")
      .find((b) => b.innerText.trim() === "Needs approval");
    const origPillClick = pill.click.bind(pill);
    pill.click = () => {
      origPillClick();
      pillClicked = true;
    };
  };

  const receipt = await runActivityScript({
    cfg: approvalFixtureCfg("G3", "three"),
    dom,
    onSleep(ms) {
      if (pillClicked) {
        elapsedAfterClick += ms;
        confirmPolls += 1;
      }
    },
  });

  assert.equal(confirmPolls, 5);
  assert.equal(elapsedAfterClick, 4500);
  assert.equal(receipt.approvedCount, 0);
  assert.equal(receipt.needsApprovalRemaining, 1);
  assert.equal(receipt.approvalAction, "partial");
  assert.equal(receipt.approvalReason, "button_not_cleared");
});

function buildSectionConsentDom({ commandText, email = "agent-two@example.com" }) {
  const allowBtn = new FakeElement("button", { text: "Allow" });
  const scrollCalls = [];
  allowBtn.scrollIntoView = (opts) => {
    scrollCalls.push(opts ? { ...opts } : opts);
  };
  const denyBtn = new FakeElement("button", { text: "Don't allow" });
  const btnRow = new FakeElement("div", { children: [denyBtn, allowBtn] });
  const btnRowWrap = new FakeElement("div", { children: [btnRow] });
  const commandBlock = new FakeElement("div", { text: commandText });
  const section = new FakeElement("section", {
    text: "Agent wants to run a command",
    children: [commandBlock, btnRowWrap],
  });

  const dom = buildSyntheticDom({
    email,
    liveCards: [{ title: "Run command", needsApproval: true }],
  });
  let cardPresent = true;
  dom.document.body.appendChild(section);

  const origClick = allowBtn.click.bind(allowBtn);
  allowBtn.click = () => {
    origClick();
    cardPresent = false;
    const pill = dom.document
      .querySelectorAll("button")
      .find((b) => b.innerText.trim() === "Needs approval");
    if (pill) pill._ownText = "Running";
  };

  const origQueryAll = dom.document.querySelectorAll.bind(dom.document);
  dom.document.querySelectorAll = (sel) =>
    origQueryAll(sel).filter((el) => cardPresent || (el !== allowBtn && el !== denyBtn));

  return { dom, allowBtn, scrollCalls };
}

test("inline <section> consent card holds on payment_hold when keyword is in section command text", async () => {
  const { dom, allowBtn, scrollCalls } = buildSectionConsentDom({
    commandText: "stripe billing charge --credit-card payment " + "x".repeat(220),
  });

  const receipt = await runActivityScript({
    cfg: approvalFixtureCfg("G1", "two"),
    dom,
  });

  assert.equal(allowBtn.clicked || 0, 0);
  assert.equal(scrollCalls.length, 0);
  assert.equal(receipt.approvedCount, 0);
  assert.equal(receipt.needsApprovalRemaining, 1);
  assert.equal(receipt.approvalReason, "payment_hold");
});

test("inline <section> consent card approves routine command after scrolling Allow into view", async () => {
  const { dom, allowBtn, scrollCalls } = buildSectionConsentDom({
    commandText: "git status && gh pr view 13016",
  });

  const receipt = await runActivityScript({
    cfg: approvalFixtureCfg("G1", "two"),
    dom,
  });

  assert.equal(allowBtn.clicked, 1);
  assert.deepEqual(scrollCalls, [{ block: "center" }]);
  assert.equal(receipt.approvedCount, 1);
  assert.equal(receipt.needsApprovalRemaining, 0);
  assert.equal(receipt.approvalAction, "approved");
});

test("approveCards recovers from delayed badge clear at 10.5s (7 x 1500ms polls)", async () => {
  const { dom, allowBtn } = buildInlineConsentDom({
    cardText: "Allow reading GitHub PR status?",
    ancestorText: "Normal wrapper",
  });

  let confirmed = false;
  let elapsedAfterConfirm = 0;
  let pollSleeps = 0;
  allowBtn.click = () => {
    allowBtn.clicked = (allowBtn.clicked || 0) + 1;
    confirmed = true;
  };
  const origQueryAll = dom.document.querySelectorAll.bind(dom.document);
  dom.document.querySelectorAll = (sel) =>
    origQueryAll(sel).filter((el) => !confirmed || el !== allowBtn);

  const receipt = await runActivityScript({
    cfg: approvalFixtureCfg("G1", "two"),
    dom,
    onSleep(ms) {
      if (confirmed) {
        elapsedAfterConfirm += ms;
        pollSleeps += 1;
        if (elapsedAfterConfirm >= 10500) {
          const pill = dom.document
            .querySelectorAll("button")
            .find((b) => b.innerText.trim() === "Needs approval");
          if (pill) pill._ownText = "Running";
        }
      }
    },
  });

  assert.equal(allowBtn.clicked, 1);
  assert.equal(pollSleeps, 7);
  assert.equal(elapsedAfterConfirm, 10500);
  assert.equal(receipt.approvedCount, 1);
  assert.equal(receipt.needsApprovalRemaining, 0);
  assert.equal(receipt.approvalAction, "approved");
});

test("check.sh retries aside repl read-only once on ETIMEDOUT with 150s per-attempt timeout", async () => {
  const checkSh = fs.readFileSync(path.join(PKG_DIR, "check.sh"), "utf8");
  const match = checkSh.match(/(const runAside=[\s\S]*?\n};)/);
  assert.ok(match, "expected runAside helper in check.sh");
  assert.match(checkSh, /const output=await runAside\(\['repl',/);
  assert.doesNotMatch(checkSh, /timeout:330000/);

  const makeRunAside = (run) =>
    new Function("execute","withPauseCheck", `${match[1]}\nreturn runAside;`)(async (...args)=>({stdout:run(...args)}),(cfg,invoke)=>invoke(cfg));

  // 1) Recovers when first attempt hits ETIMEDOUT and second succeeds.
  const calls1 = [];
  const runAside1 = makeRunAside((cmd, args, opts) => {
    calls1.push({ cmd, args, opts });
    if (calls1.length === 1) {
      const err = new Error("spawnSync aside ETIMEDOUT");
      err.code = "ETIMEDOUT";
      throw err;
    }
    return "ACTIVITY_RECEIPT {\"agent\":\"G1\",\"active\":3,\"action\":\"observe\"}\n";
  });
  const out = await runAside1(["repl"],{fill:true,approveDryRun:false,cliProbe:{tag:"ping"}},"code");
  assert.match(out, /ACTIVITY_RECEIPT/);
  assert.equal(calls1.length, 2);
  assert.match(calls1[0].args.at(-1), /"fill":true/);
  const retry = JSON.parse(calls1[1].args.at(-1).slice(8, -5));
  assert.deepEqual(retry, {fill:false,approveDryRun:true,cliProbe:null,recovery:true});
  assert.equal(calls1[0].cmd, "aside");
  assert.equal(calls1[0].opts.timeout, 150000);
  assert.equal(calls1[1].opts.timeout, 150000);

  // 2) Retries only once when both attempts hit ETIMEDOUT.
  let calls2 = 0;
  const runAside2 = makeRunAside(() => {
    calls2 += 1;
    const err = new Error("spawnSync aside ETIMEDOUT");
    err.code = "ETIMEDOUT";
    throw err;
  });
  await assert.rejects(() => runAside2(["repl", "code"]), /ETIMEDOUT/);
  assert.equal(calls2, 2);

  // 3) Does NOT retry on non-ETIMEDOUT errors.
  let calls3 = 0;
  const runAside3 = makeRunAside(() => {
    calls3 += 1;
    const err = new Error("Command failed");
    err.code = "ENOENT";
    throw err;
  });
  await assert.rejects(() => runAside3(["repl", "code"]), /Command failed/);
  assert.equal(calls3, 1);
});

function buildMultiCardConsentDom({ initialTitles, onConfirm }) {
  const dom = buildSyntheticDom({
    email: "agent-two@example.com",
    liveCards: initialTitles.map((title) => ({ title, needsApproval: true })),
  });
  let currentTitles = [...initialTitles];
  const allowBtn = new FakeElement("button", { text: "Allow" });
  const denyBtn = new FakeElement("button", { text: "Don't allow" });
  let dialogOpen = false;
  let confirmCalls = 0;

  const rebuildCards = () => {
    const aside = dom.document.querySelector('aside[aria-label="Activity"]');
    if (!aside) return;
    aside.children = [];
    for (const title of currentTitles) {
      const cardEl = new FakeElement("div", { text: title });
      cardEl.appendChild(new FakeElement("button", { attrs: { "aria-label": `Stop ${title}` } }));
      cardEl.appendChild(new FakeElement("span", { text: "cancel" }));
      const pill = new FakeElement("button", { text: "Needs approval" });
      pill.click = () => {
        dialogOpen = true;
      };
      cardEl.appendChild(pill);
      aside.appendChild(cardEl);
    }
    aside.appendChild(new FakeElement("h3", { text: "Earlier" }));
  };

  const origOpenPanel = dom.openPanel.bind(dom);
  dom.openPanel = () => {
    origOpenPanel();
    rebuildCards();
  };

  allowBtn.click = () => {
    allowBtn.clicked = (allowBtn.clicked || 0) + 1;
    confirmCalls += 1;
    dialogOpen = false;
    currentTitles = onConfirm(confirmCalls, currentTitles);
    rebuildCards();
  };

  const origQueryAll = dom.document.querySelectorAll.bind(dom.document);
  dom.document.querySelectorAll = (sel) => {
    if (dialogOpen && sel === "button") {
      return [...origQueryAll(sel), allowBtn, denyBtn];
    }
    return origQueryAll(sel);
  };

  return { dom, allowBtn };
}

test("replenished queue with identical count=5 counts confirmed click and title-verified clearance separately", async () => {
  const initialTitles = ["Card A", "Card B", "Card C", "Card D", "Card E"];
  const { dom, allowBtn } = buildMultiCardConsentDom({
    initialTitles,
    onConfirm(n, titles) {
      // First click clears Card A while Card F replenishes (count stays 5).
      if (n === 1) return ["Card B", "Card C", "Card D", "Card E", "Card F"];
      // Subsequent click leaves queue unchanged so loop exits deterministically.
      return titles;
    },
  });

  const receipt = await runG2ApprovalFixture(dom);

  assert.equal(allowBtn.clicked, 2);
  assert.equal(receipt.needsApprovalFound, 5);
  assert.equal(receipt.confirmedClicks, 2);
  assert.equal(receipt.clearedCount, 1);
  assert.equal(receipt.replenishedCount, 1);
  assert.equal(receipt.approvedCount, 1);
  assert.deepEqual(receipt.approvedTitles, ["Card A"]);
  assert.equal(receipt.needsApprovalRemaining, 5);
  assert.equal(receipt.approvalAction, "partial");
  assert.equal(receipt.approvalReason, "button_not_cleared");
});

test("unchanged card with identical count=5 records confirmedClick=1 but approvedCount=0 and clearedCount=0", async () => {
  const initialTitles = ["Card A", "Card B", "Card C", "Card D", "Card E"];
  const { dom, allowBtn } = buildMultiCardConsentDom({
    initialTitles,
    onConfirm(_n, titles) {
      return titles; // Card A never disappears despite confirmation click.
    },
  });

  const receipt = await runG2ApprovalFixture(dom);

  assert.equal(allowBtn.clicked, 1);
  assert.equal(receipt.needsApprovalFound, 5);
  assert.equal(receipt.confirmedClicks, 1);
  assert.equal(receipt.clearedCount, 0);
  assert.equal(receipt.replenishedCount, 0);
  assert.equal(receipt.approvedCount, 0);
  assert.deepEqual(receipt.approvedTitles, []);
  assert.equal(receipt.needsApprovalRemaining, 5);
  assert.equal(receipt.approvalAction, "partial");
  assert.equal(receipt.approvalReason, "button_not_cleared");
});

const scanFailures = [
  ["no_aside", "no_aside"], ["blank", "no_gemini_text"], ["replaced", "no_gemini_text"],
  ["skeleton", "activity_loading"], ["busy", "activity_loading"], ["root_skeleton", "activity_loading"], ["root_busy", "activity_loading"],
  ["stop", "no_earlier_hdr"], ["pill", "no_earlier_hdr"], ["no_standing_by", "no_earlier_hdr"],
  ["not_standing_by", "no_earlier_hdr"], ["reply_no_history", "reply_without_action"], ["reply_live_with_history", "reply_without_action"],
];
for (const [failure, reason] of scanFailures) {
for (const phase of ["initial", "before click", "after confirmation"]) {
  test(`approval scan failure ${failure} ${phase} reports unknown progress`, async () => {
    const afterConfirm = phase === "after confirmation";
    const { dom, allowBtn } = buildMultiCardConsentDom({
      initialTitles: ["Card A", "Card B"],
      onConfirm(_n, titles) { return titles; },
    });
    const original = dom.document.querySelector.bind(dom.document);
    let asideReads = 0;
    dom.document.querySelector = (selector) => {
      if (selector === 'aside[aria-label="Activity"]') {
        // The fixture rebuilds once, then reads activity, initial approval, and pre-click.
        asideReads += 1;
        if (afterConfirm ? allowBtn.clicked : asideReads === (phase === "initial" ? 3 : 4)) {
          if (failure === "no_aside") return null;
          const text = failure === "blank" ? "" : failure === "replaced" ? "Unrelated activity" : failure === "no_standing_by" ? "Gemini" :
            failure === "not_standing_by" ? "Gemini\nNot Standing by" : failure === "reply_no_history" ? "Gemini\nStanding by\nreply" :
            failure === "reply_live_with_history" ? "Gemini\nreply" : "Gemini\nStanding by";
          const attrs = failure === "root_skeleton" ? { "data-testid": "vega-activity-panel-skeleton" } : failure === "root_busy" ? { "aria-busy": "true" } : {};
          const panel = new FakeElement("aside", { text, attrs });
          if (failure === "skeleton" || failure === "busy") {
            const attrs = failure === "skeleton" ? { "data-testid": "vega-activity-panel-skeleton" } : { "aria-busy": "true" };
            panel.appendChild(new FakeElement("div", { attrs }));
            panel.appendChild(new FakeElement("h3", { text: "Earlier" }));
          } else if (failure === "stop" || failure === "pill") {
            panel.appendChild(new FakeElement("button", failure === "stop" ? { attrs: { "aria-label": "Stop Card A" } } : { text: "Needs approval" }));
          } else if (["replaced", "root_skeleton", "root_busy", "reply_live_with_history"].includes(failure)) {
            panel.appendChild(new FakeElement("h3", { text: "Earlier" }));
            if (failure === "reply_live_with_history") panel.appendChild(new FakeElement("button", { attrs: { "aria-label": "Stop Historical Card" } }));
          }
          return panel;
        }
      }
      return original(selector);
    };
    const receipt = await runG2ApprovalFixture(dom);
    assert.equal(allowBtn.clicked || 0, afterConfirm ? 1 : 0);
    assert.equal(receipt.needsApprovalFound, phase === "initial" ? 0 : 2);
    assert.equal(receipt.confirmedClicks, afterConfirm ? 1 : 0);
    assert.equal(receipt.clearedCount, 0);
    assert.equal(receipt.approvedCount, 0);
    assert.equal(receipt.approvalReason, reason);
    assert.equal(receipt.approvalAction, "unverified");
    assert.equal(receipt.needsApprovalRemaining, null);
    assert.equal(receipt.needsApproval, null);
    assert.equal(receipt.activeProgressing, null);
  });
}
}

for (const history of [false, true]) test(history ? "loaded Earlier with historical reply has a verified zero" : "loaded standing-by panel with no Earlier history has a verified zero", async () => {
  const dom = buildSyntheticDom({ email: "agent-two@example.com", liveCards: [] });
  const open = dom.openPanel.bind(dom);
  dom.openPanel = () => {
    open();
    const panel = dom.document.querySelector('aside[aria-label="Activity"]');
    if (history) panel.appendChild(new FakeElement("span", { text: "reply" }));
    else panel.children = panel.children.filter(el => el.tagName !== "H3");
    panel._ownText = "Gemini\n  Standing by  ";
  };
  const receipt = await runG2ApprovalFixture(dom);
  assert.equal(receipt.approvalAction, "none");
  assert.equal(receipt.active, 0);
  assert.equal(receipt.needsApprovalRemaining, 0);
  assert.equal(receipt.activeProgressing, 0);
});

test("live refill requires an open matching claim and clips the delivery deadline", () => {
  const shell = fs.readFileSync(path.join(PKG_DIR, "check.sh"), "utf8");
  const source = shell.match(/const openClaims=[\s\S]*?const liveRoute=[\s\S]*?\n};/);
  assert.ok(source);
  const route = new Function(source[0] + "\nreturn liveRoute;")();
  const claim = {seat:"G3",attempt:7,job:"audit",target:"repo@abc",owner:"coord"};
  const agent = {alias:"G3",instructions:"[REFILL-LIVE attempt=7 job=audit target=repo@abc expiry=200 owner=coord] review"};
  assert.deepEqual(route(agent,[claim],100,250),{marker:"G3-LIVE-7",until:200,claim});
  assert.equal(route(agent,[claim],100,150).until,150);
  const open = new Function(source[0] + "\nreturn openClaims;")();
  assert.equal(open({...agent,instructions:"generic"},[claim]).length,1);
  assert.equal(route(agent,[claim],200,250),null);
  assert.equal(route(agent,[claim,{finish:7}],100,250),null);
  assert.equal(route(agent,[{...claim,target:"other"}],100,250),null);
  assert.equal(route({...agent,instructions:"generic"},[claim],100,250),null);
  assert.equal(route({...agent,instructions:agent.instructions.repeat(2)},[claim],100,250),null);
});

test("check.sh admits only a matching isolated window claim", () => {
  const outputRoot = process.env.OUTPUT_ROOT || os.tmpdir();
  const home = fs.mkdtempSync(path.join(outputRoot, "shell-home-"));
  const bin = path.join(home, ".local/bin");
  const state = path.join(home, ".local/state/gemini-agent");
  const orch = path.join(home, ".local/state/mairon-orch");
  const skill = path.join(home, ".claude/skills/gemini-agent/scripts");
  const nodeBin = path.join(home, ".nvm/versions/node/v22.22.0/bin");
  for (const dir of [bin,state,orch,skill,nodeBin]) fs.mkdirSync(dir,{recursive:true});
  fs.symlinkSync(process.execPath,path.join(nodeBin,"node"));
  fs.copyFileSync(path.join(PKG_DIR,"activity.js"),path.join(skill,"activity.js"));
  const aside = path.join(bin,"aside");
  const python=spawnSync("python3",["-c","import sys; print(sys.executable)"],{encoding:"utf8"}).stdout.trim();
  const pause=`
import sys, time, json
from pathlib import Path
sys.path.insert(0, ${JSON.stringify(path.resolve(PKG_DIR,"../../../scripts"))})
import mairon_fleet as fleet
root=Path.cwd().parent/"mairon-orch"
Path("paused").touch()
req=root/"request.json"
now=int(time.time())
req.write_text(json.dumps(dict(fleet.window(root),paused_at=now,active=True)))
fleet.time.time=lambda:now
sys.exit(fleet.cli(root,["--pause",str(req)],None))`;
  fs.writeFileSync(aside, `#!/usr/bin/env node
const js=process.argv.at(-1);
const cfg=JSON.parse(js.slice(8,js.indexOf(';var sel=')));
require('node:fs').writeFileSync(process.env.HOME+'/aside-args.log',js);
(async()=>{
  if((await fetch(cfg.pauseCheck)).status!==204)throw Error("not admitted");
  if(cfg.live){
    // Hold the admitted click while coord requests pause. It must not ACK yet.
    const result=require('node:child_process').spawnSync(${JSON.stringify(python)},["-B","-c",${JSON.stringify(pause)}],{encoding:"utf8"});
    if(result.status!==2||!result.stderr.includes("pause pending"))throw Error(result.stderr);
  }
  const ok=cfg.fill&&(!cfg.live||cfg.liveOwner==="cloud-sat-274"&&cfg.liveRevision==="r1"&&!cfg.window.paused);
  console.log('ACTIVITY_RECEIPT '+JSON.stringify({agent:'G2',action:ok?'sent':'unverified',focusPreserved:true,markerVerified:ok}));
})();\n`);
  fs.chmodSync(aside,0o700);
  const now = Math.floor(Date.now()/1000);
  const until = now + 3600;
  const deadline = new Date(until*1000).toISOString();
  const expiry = Date.parse(deadline)/1000;
  const window = {owner:"cloud-sat-274",revision:"r1",until:expiry};
  const key = crypto.createHash("sha256").update(JSON.stringify([window.owner,window.revision,window.until])).digest("hex");
  const pass = path.join(orch,"passes",key);
  fs.mkdirSync(pass,{recursive:true});
  fs.writeFileSync(path.join(orch,"refill-live-window.json"),JSON.stringify({...window,until:deadline}));
  const anchor = {...window,anchor:now-60,seats:["G2"]};
  fs.writeFileSync(path.join(orch,"cloud-sat-anchor.json"),JSON.stringify(anchor));
  fs.writeFileSync(path.join(pass,"anchor.json"),JSON.stringify(anchor));
  const claim = {attempt:42,seat:"G2",job:"audit-1",target:"repo#1@abc",owner:"coord"};
  fs.writeFileSync(path.join(pass,"claim-42.json"),JSON.stringify({...window,attempt:42,job:"audit-1",seat:"G2",target:"repo#1@abc"}));
  fs.writeFileSync(path.join(orch,"refill-live.jsonl"),JSON.stringify(claim)+"\n");
  const agent = {alias:"G2",account:"fixture",profile:"fixture",instructions:"review [REFILL-LIVE attempt=42 job=audit-1 target=repo#1@abc expiry="+expiry+" owner=coord]",until};
  fs.writeFileSync(path.join(state,"config.json"),JSON.stringify({account:"fixture",profile:"fixture",until,agents:[agent],scope:"scope"}));
  const check = path.join(PKG_DIR,"check.sh");
  const invoke = ({owner=window.owner,revision=window.revision,paused=false,closed=false,legacy=false}={})=>{
    fs.rmSync(path.join(state,"G2.sent"),{force:true});
    if(legacy) fs.rmSync(path.join(orch,"refill-live-window.json"),{force:true});
    else fs.writeFileSync(path.join(orch,"refill-live-window.json"),JSON.stringify({...window,owner,revision,until:deadline}));
    if(paused)fs.writeFileSync(path.join(state,"paused"),"");else fs.rmSync(path.join(state,"paused"),{force:true});
    if(closed)fs.writeFileSync(path.join(pass,"cutoff.json"),"{}");else fs.rmSync(path.join(pass,"cutoff.json"),{force:true});
    return spawnSync("/bin/bash",[check,"--fill","--only=G2"],{encoding:"utf8",env:{...process.env,HOME:home,PATH:`${nodeBin}:${bin}:/usr/bin:/bin`},timeout:15000});
  };
  for(const opts of [{paused:true},{owner:"other"},{revision:"old"},{closed:true}]){
    const blocked=invoke(opts);
    assert.equal(blocked.status,0,blocked.stderr);
    assert.doesNotMatch(blocked.stdout,/"action":"sent"/);
    assert.equal(fs.existsSync(path.join(state,"G2-LIVE-42.intent")),false);
  }
  const accepted=invoke();
  assert.equal(accepted.status,0,accepted.stderr);
  assert.match(accepted.stdout,/"action":"sent"/,()=>fs.existsSync(path.join(home,"aside-args.log"))?fs.readFileSync(path.join(home,"aside-args.log"),"utf8"):accepted.stderr);
  assert.match(accepted.stdout,/"markerVerified":true/);
  assert.ok(fs.existsSync(path.join(state,"paused")));
  assert.ok(!fs.existsSync(path.join(pass,"pause.json")));
  const ack=spawnSync(python,["-B","-c",pause],{cwd:state,encoding:"utf8"});
  assert.equal(ack.status,0,ack.stderr);
  assert.equal(JSON.parse(fs.readFileSync(path.join(pass,"pause.json"))).active,true);
  // Before an owner handoff is installed, ordinary legacy fills remain available.
  fs.writeFileSync(path.join(state,"config.json"),JSON.stringify({account:"fixture",profile:"fixture",until,agents:[{...agent,instructions:"generic work"}],scope:"scope"}));
  fs.rmSync(path.join(orch,"refill-live-window.json"));
  fs.rmSync(path.join(orch,"cloud-sat-anchor.json"));
  const legacyResult=invoke({legacy:true});
  assert.equal(legacyResult.status,0,legacyResult.stderr);
  assert.match(legacyResult.stdout,/"action":"sent"/);
  fs.rmSync(home,{recursive:true,force:true});
});

test("a delayed live fill never opens a composer after expiry or on a newly busy seat", async () => {
  for (const busy of [false, true]) {
    const email = "operator@example.com";
    const dom = buildSyntheticDom({ email, liveCards: busy ? [{title:"New work"}] : [], earlierCards: [] });
    const receipt = await runActivityScript({dom, cfg:{
      alias:"G3", email, url:"https://gemini.google.com/u/1/agent?hl=en",
      marker:"G3-LIVE-7", live:true, fill:true, approve:false, until:busy ? Date.now()/1000+60 : 1
    }});
    assert.equal(receipt.action,busy ? "busy" : "expired");
  }
});

test("a later reservation cannot race a standalone probe during board operation", async () => {
  const email = "operator@example.com";
  const dom = buildSyntheticDom({email, liveCards:[], earlierCards:[]});
  // The browser has a stale probe in hand and still sees an empty Activity panel.
  const receipt = await runActivityScript({dom, cfg:{
    alias:"G1",email,url:"https://gemini.google.com/u/1/agent?hl=en",boardWindow:true,
    cliProbe:{tag:"pending-health",prompt:"probe"},fill:false,approve:false,until:Date.now()/1000+60
  }});
  assert.equal(receipt.action,"observe");
  assert.equal(receipt.cliProbeAction,undefined);
});
