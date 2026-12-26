import test from "node:test";
import assert from "node:assert/strict";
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

  const aside = new FakeElement("aside", {
    attrs: { "aria-label": "Activity" },
    text: "Gemini",
  });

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

async function runActivityScript({ cfg, dom, onSleep }) {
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
    "console",
    ACTIVITY_SRC
  );
  await runner(cfg, listBrowserTabs, openTab, sleep, fakeConsole);

  const line = logs.find((entry) => entry.startsWith("ACTIVITY_RECEIPT "));
  assert.ok(line, `expected ACTIVITY_RECEIPT log, got: ${JSON.stringify(logs)}`);
  return JSON.parse(line.slice("ACTIVITY_RECEIPT ".length));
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
  const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "gemini-activity-install-"));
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

  const receipt = await runActivityScript({
    cfg: {
      alias: "G2",
      email: "agent-two@example.com",
      url: "https://gemini.google.com/u/2/agent",
      marker: "G2-REFILL-1",
      fill: false,
      approve: true,
      approveDryRun: false,
      until: Math.floor(Date.now() / 1000) + 3600,
    },
    dom,
  });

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

  const receipt = await runActivityScript({
    cfg: {
      alias: "G2",
      email: "agent-two@example.com",
      url: "https://gemini.google.com/u/2/agent",
      marker: "G2-REFILL-1",
      fill: false,
      approve: true,
      approveDryRun: false,
      until: Math.floor(Date.now() / 1000) + 3600,
    },
    dom,
  });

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
    cfg: {
      alias: "G3",
      email: "agent-three@example.com",
      url: "https://gemini.google.com/u/3/agent",
      marker: "G3-REFILL-1",
      fill: false,
      approve: true,
      approveDryRun: false,
      until: Math.floor(Date.now() / 1000) + 3600,
    },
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
    cfg: {
      alias: "G2",
      email: "agent-two@example.com",
      url: "https://gemini.google.com/u/2/agent",
      marker: "G2-REFILL-1",
      fill: false,
      approve: true,
      approveDryRun: false,
      until: Math.floor(Date.now() / 1000) + 3600,
    },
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
    cfg: {
      alias: "G2",
      email: "agent-two@example.com",
      url: "https://gemini.google.com/u/2/agent",
      marker: "G2-REFILL-1",
      fill: false,
      approve: true,
      approveDryRun: false,
      until: Math.floor(Date.now() / 1000) + 3600,
    },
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
    cfg: {
      alias: "G3",
      email: "agent-three@example.com",
      url: "https://gemini.google.com/u/3/agent",
      marker: "G3-REFILL-1",
      fill: false,
      approve: true,
      approveDryRun: false,
      until: Math.floor(Date.now() / 1000) + 3600,
    },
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
    cfg: {
      alias: "G1",
      email: "agent-two@example.com",
      url: "https://gemini.google.com/u/1/agent",
      marker: "G1-REFILL-1",
      fill: false,
      approve: true,
      approveDryRun: false,
      until: Math.floor(Date.now() / 1000) + 3600,
    },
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
    cfg: {
      alias: "G1",
      email: "agent-two@example.com",
      url: "https://gemini.google.com/u/1/agent",
      marker: "G1-REFILL-1",
      fill: false,
      approve: true,
      approveDryRun: false,
      until: Math.floor(Date.now() / 1000) + 3600,
    },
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
    cfg: {
      alias: "G1",
      email: "agent-two@example.com",
      url: "https://gemini.google.com/u/1/agent",
      marker: "G1-REFILL-1",
      fill: false,
      approve: true,
      approveDryRun: false,
      until: Math.floor(Date.now() / 1000) + 3600,
    },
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

test("replenished queue at 5-card cap approves 10 confirmed cards across shifting titles", async () => {
  const queue = Array.from({ length: 15 }, (_, i) => ({
    title: `Queue Task ${i + 1}`,
    needsApproval: true,
  }));
  const dom = buildSyntheticDom({
    email: "agent-two@example.com",
    liveCards: queue.slice(0, 5),
  });
  const aside = dom.document.body.querySelectorAll("aside[aria-label=\"Activity\"]")[0] || null;
  let visible = queue.slice(0, 5);
  let cursor = 5;

  const allowBtn = new FakeElement("button", { text: "Allow" });
  const denyBtn = new FakeElement("button", { text: "Don't allow" });
  const cardWrapper = new FakeElement("div", {
    text: "Allow reading GitHub PR status?",
    children: [new FakeElement("div", { children: [allowBtn, denyBtn] })],
  });

  const renderAside = (targetAside) => {
    targetAside.children = [];
    for (const card of visible) {
      const cardEl = new FakeElement("div", { text: card.title });
      cardEl.appendChild(
        new FakeElement("button", {
          attrs: { "aria-label": `Stop ${card.title}` },
        })
      );
      cardEl.appendChild(new FakeElement("span", { text: "cancel" }));
      if (card.needsApproval) {
        cardEl.appendChild(new FakeElement("button", { text: "Needs approval" }));
      }
      targetAside.appendChild(cardEl);
    }
    targetAside.appendChild(new FakeElement("h3", { text: "Earlier" }));
  };

  let modalOpen = false;
  let activeAside = aside;
  const origOpenPanel = dom.openPanel.bind(dom);
  dom.openPanel = () => {
    origOpenPanel();
    activeAside = dom.document.querySelector('aside[aria-label="Activity"]');
    renderAside(activeAside);
    const origClick = dom.document.querySelectorAll.bind(dom.document);
    dom.document.querySelectorAll = (sel) => {
      const base = origClick(sel);
      if (sel === "button" && modalOpen) {
        return [...base, allowBtn, denyBtn];
      }
      return base;
    };
  };

  const origPillIntercept = dom.document.body.appendChild.bind(dom.document.body);
  void origPillIntercept;
  const origEval = vm.Script;
  void origEval;

  // Wire Needs approval pill click to open modal, and Allow click to pop/replenish.
  const origRender = renderAside;
  const wiredRender = (targetAside) => {
    origRender(targetAside);
    const firstPill = targetAside
      .querySelectorAll("button")
      .find((b) => b.innerText.trim() === "Needs approval");
    if (firstPill) {
      const origPillClick = firstPill.click.bind(firstPill);
      firstPill.click = () => {
        origPillClick();
        modalOpen = true;
      };
    }
  };
  dom.openPanel = () => {
    origOpenPanel();
    activeAside = dom.document.querySelector('aside[aria-label="Activity"]');
    wiredRender(activeAside);
    const origQueryAll = dom.document.querySelectorAll.bind(dom.document);
    dom.document.querySelectorAll = (sel) => {
      const base = origQueryAll(sel);
      if (sel === "button" && modalOpen) {
        return [...base, allowBtn, denyBtn];
      }
      return base;
    };
  };

  allowBtn.click = () => {
    allowBtn.clicked = (allowBtn.clicked || 0) + 1;
    modalOpen = false;
    if (cursor < queue.length) {
      visible = [...visible.slice(1), queue[cursor++]];
    } else {
      visible = visible.slice(1);
    }
    wiredRender(activeAside);
  };

  const receipt = await runActivityScript({
    cfg: {
      alias: "G2",
      email: "agent-two@example.com",
      url: "https://gemini.google.com/u/2/agent",
      marker: "G2-REFILL-1",
      fill: false,
      approve: true,
      approveDryRun: false,
      until: Math.floor(Date.now() / 1000) + 3600,
    },
    dom,
  });

  assert.equal(allowBtn.clicked, 10);
  assert.equal(receipt.approvedCount, 10);
  assert.equal(receipt.needsApprovalRemaining, 5);
  assert.equal(receipt.approvalAction, "partial");
  assert.equal(receipt.approvedTitles.length, 8);
  assert.equal(receipt.approvedTitles[0], "Queue Task 1");
  assert.equal(receipt.approvedTitles[7], "Queue Task 8");
  void cardWrapper;
});

test("unchanged card at 5-card cap stops with button_not_cleared after title-change guard", async () => {
  // Updated from bd-gms9 characterization now that activity.js requires titles to change
  // before counting a replenished 5-card approval (caf935da).
  const fixedFive = Array.from({ length: 5 }, (_, i) => ({
    title: `Stuck Task ${i + 1}`,
    needsApproval: true,
  }));
  const dom = buildSyntheticDom({
    email: "agent-two@example.com",
    liveCards: fixedFive,
  });
  const allowBtn = new FakeElement("button", { text: "Allow" });
  const denyBtn = new FakeElement("button", { text: "Don't allow" });
  new FakeElement("div", {
    text: "Allow reading GitHub PR status?",
    children: [new FakeElement("div", { children: [allowBtn, denyBtn] })],
  });

  let modalOpen = false;
  const origOpenPanel = dom.openPanel.bind(dom);
  dom.openPanel = () => {
    origOpenPanel();
    const activeAside = dom.document.querySelector('aside[aria-label="Activity"]');
    const firstPill = activeAside
      .querySelectorAll("button")
      .find((b) => b.innerText.trim() === "Needs approval");
    const origPillClick = firstPill.click.bind(firstPill);
    firstPill.click = () => {
      origPillClick();
      modalOpen = true;
    };
    const origQueryAll = dom.document.querySelectorAll.bind(dom.document);
    dom.document.querySelectorAll = (sel) => {
      const base = origQueryAll(sel);
      if (sel === "button" && modalOpen) {
        return [...base, allowBtn, denyBtn];
      }
      return base;
    };
  };
  allowBtn.click = () => {
    allowBtn.clicked = (allowBtn.clicked || 0) + 1;
    modalOpen = false;
    // Card list and titles remain completely unchanged.
  };

  const receipt = await runActivityScript({
    cfg: {
      alias: "G2",
      email: "agent-two@example.com",
      url: "https://gemini.google.com/u/2/agent",
      marker: "G2-REFILL-1",
      fill: false,
      approve: true,
      approveDryRun: false,
      until: Math.floor(Date.now() / 1000) + 3600,
    },
    dom,
  });

  assert.equal(allowBtn.clicked, 1);
  assert.equal(receipt.approvedCount, 0);
  assert.equal(receipt.needsApprovalRemaining, 5);
  assert.equal(receipt.approvalAction, "partial");
  assert.equal(receipt.approvalReason, "button_not_cleared");
  assert.deepEqual(receipt.approvedTitles, []);
});

test("unchanged 5-card queue after confirm reports button_not_cleared without incrementing approved", async () => {
  const liveCards = Array.from({ length: 5 }, (_, i) => ({
    title: `Queue Task ${i + 1}`,
    needsApproval: true,
  }));
  const dom = buildSyntheticDom({
    email: "agent-five@example.com",
    liveCards,
  });
  const allowBtn = new FakeElement("button", { text: "Allow" });
  const denyBtn = new FakeElement("button", { text: "Don't allow" });
  const card = new FakeElement("div", {
    text: "Allow reading GitHub PR status?",
    children: [new FakeElement("div", { children: [allowBtn, denyBtn] })],
  });
  dom.document.body.appendChild(card);

  let confirmed = false;
  let pollSleeps = 0;
  allowBtn.click = () => {
    allowBtn.clicked = (allowBtn.clicked || 0) + 1;
    confirmed = true;
  };
  const origQueryAll = dom.document.querySelectorAll.bind(dom.document);
  dom.document.querySelectorAll = (sel) =>
    origQueryAll(sel).filter((el) => !confirmed || (el !== allowBtn && el !== denyBtn));

  const receipt = await runActivityScript({
    cfg: {
      alias: "G5",
      email: "agent-five@example.com",
      url: "https://gemini.google.com/u/5/agent",
      marker: "G5-REFILL-1",
      fill: false,
      approve: true,
      approveDryRun: false,
      until: Math.floor(Date.now() / 1000) + 3600,
    },
    dom,
    onSleep() {
      if (confirmed) pollSleeps += 1;
    },
  });

  assert.equal(allowBtn.clicked, 1);
  assert.equal(pollSleeps, 10);
  assert.equal(receipt.approvedCount, 0);
  assert.deepEqual(receipt.approvedTitles, []);
  assert.equal(receipt.needsApprovalRemaining, 5);
  assert.equal(receipt.approvalAction, "partial");
  assert.equal(receipt.approvalReason, "button_not_cleared");
});

test("replenished 5-card queue with changed titles after confirm increments approved", async () => {
  const liveCards = Array.from({ length: 5 }, (_, i) => ({
    title: `Queue Task ${i + 1}`,
    needsApproval: true,
  }));
  const dom = buildSyntheticDom({
    email: "agent-five@example.com",
    liveCards,
  });
  const allowBtn = new FakeElement("button", { text: "Allow" });
  const denyBtn = new FakeElement("button", { text: "Don't allow" });
  const card = new FakeElement("div", {
    text: "Allow reading GitHub PR status?",
    children: [new FakeElement("div", { children: [allowBtn, denyBtn] })],
  });
  dom.document.body.appendChild(card);

  let confirmCount = 0;
  let cardVisible = false;
  let pollSleepsAfterFirst = 0;
  const origOpenPanel = dom.openPanel.bind(dom);
  dom.openPanel = () => {
    origOpenPanel();
    const bindPills = () => {
      for (const pill of dom.document
        .querySelectorAll("button")
        .filter((b) => b.innerText.trim() === "Needs approval")) {
        if (pill._bound) continue;
        pill._bound = true;
        const origClick = pill.click.bind(pill);
        pill.click = () => {
          origClick();
          cardVisible = true;
        };
      }
    };
    bindPills();
  };

  allowBtn.click = () => {
    allowBtn.clicked = (allowBtn.clicked || 0) + 1;
    confirmCount += 1;
    cardVisible = false;
    if (confirmCount === 1) {
      // Shift Queue Task 1 out and append Queue Task 6 so n remains 5 with changed titles.
      const aside = dom.document.querySelector('aside[aria-label="Activity"]');
      const earlierHdr = aside.querySelector("h3");
      const firstCard = aside.children.find((el) => el.tagName === "DIV");
      aside.children = aside.children.filter((el) => el !== firstCard);
      const newCard = new FakeElement("div", { text: "Queue Task 6" });
      newCard.appendChild(
        new FakeElement("button", { attrs: { "aria-label": "Stop Queue Task 6" } })
      );
      newCard.appendChild(new FakeElement("span", { text: "cancel" }));
      const newPill = new FakeElement("button", { text: "Needs approval" });
      newPill.click = () => {
        newPill.clicked = (newPill.clicked || 0) + 1;
        cardVisible = true;
      };
      newCard.appendChild(newPill);
      const hdrIdx = aside.children.indexOf(earlierHdr);
      newCard.parentElement = aside;
      aside.children.splice(hdrIdx, 0, newCard);
    }
    // On second confirm, leave queue unchanged so loop exits cleanly with button_not_cleared.
  };

  const origQueryAll = dom.document.querySelectorAll.bind(dom.document);
  dom.document.querySelectorAll = (sel) =>
    origQueryAll(sel).filter((el) => cardVisible || (el !== allowBtn && el !== denyBtn));

  const receipt = await runActivityScript({
    cfg: {
      alias: "G5",
      email: "agent-five@example.com",
      url: "https://gemini.google.com/u/5/agent",
      marker: "G5-REFILL-2",
      fill: false,
      approve: true,
      approveDryRun: false,
      until: Math.floor(Date.now() / 1000) + 3600,
    },
    dom,
    onSleep(ms) {
      if (confirmCount === 1 && !cardVisible && ms === 1500) {
        pollSleepsAfterFirst += 1;
      }
    },
  });

  assert.equal(allowBtn.clicked, 2);
  assert.equal(pollSleepsAfterFirst, 1);
  assert.equal(receipt.approvedCount, 1);
  assert.deepEqual(receipt.approvedTitles, ["Queue Task 1"]);
  assert.equal(receipt.needsApprovalRemaining, 5);
  assert.equal(receipt.approvalAction, "partial");
  assert.equal(receipt.approvalReason, "button_not_cleared");
});
