// Tests for Muse Auto-Approve 2.1.0 (clone of the installed "Auto Approve for Muse" 1.6.0 behaviour + hardening).
// Run: node --test test/*.test.js
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const os = require("node:os");
const vm = require("node:vm");
const { spawn, spawnSync } = require("node:child_process");

const ROOT = path.resolve(__dirname, "..");
const manifest = JSON.parse(fs.readFileSync(path.join(ROOT, "manifest.json"), "utf8"));
const read = (f) => fs.readFileSync(path.join(ROOT, f), "utf8");
const M = require(path.join(ROOT, "shared.js"));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function pngSize(file) {
  const buf = fs.readFileSync(file);
  assert.ok(buf.subarray(0, 8).equals(Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])), file + " is not a PNG");
  return { width: buf.readUInt32BE(16), height: buf.readUInt32BE(20) };
}

test("manifest is MV3 v2.1.0 and uses the real Muse URL patterns from 1.6.0", () => {
  assert.equal(manifest.manifest_version, 3);
  assert.equal(manifest.version, "2.1.0");
  assert.ok(manifest.permissions.includes("storage"));
  assert.equal(manifest.action.default_popup, "popup.html");
  const iso = manifest.content_scripts.find((c) => !c.world);
  const main = manifest.content_scripts.find((c) => c.world === "MAIN");
  assert.deepEqual(iso.matches, ["https://muse.ai/*", "https://*.muse.ai/*"]);
  assert.deepEqual(iso.js, ["payment-hold.js", "approval-runtime.js", "shared.js", "nudge.js", "content.js"]);
  assert.deepEqual(main.matches, ["https://muse.ai/*", "https://*.muse.ai/*"]);
  assert.deepEqual(main.js, ["bridge.js"]);
  for (const f of ["payment-hold.js", "approval-runtime.js", "shared.js", "nudge.js", "content.js", "bridge.js", "popup.html", "popup.js"]) assert.ok(fs.existsSync(path.join(ROOT, f)), f);
});

test("manifest icons and action.default_icon reference valid PNGs of the right size", () => {
  for (const n of [16, 48, 128]) {
    const rel = "icons/icon" + n + ".png";
    assert.equal(manifest.icons[String(n)], rel);
    assert.equal(manifest.action.default_icon[String(n)], rel);
    assert.deepEqual(pngSize(path.join(ROOT, rel)), { width: n, height: n });
  }
});

test("scripts parse and contain no personal emails or hostnames", () => {
  for (const f of ["payment-hold.js", "approval-runtime.js", "shared.js", "nudge.js", "content.js", "bridge.js", "popup.js"]) assert.doesNotThrow(() => new vm.Script(read(f), { filename: f }));
  const all = ["manifest.json", "payment-hold.js", "approval-runtime.js", "shared.js", "nudge.js", "content.js", "bridge.js", "popup.js", "popup.html", "README.md"].map(read).join("\n");
  assert.ok(!/@gmail\.com|@worldarchitect|tail5eb762|jeffreys-macbook|jleechan/i.test(all), "must stay generic");
  assert.ok(!/"key"\s*:/.test(read("manifest.json")), "no copied extension key");
});

test("content.js uses the real Muse card selectors", () => {
  const src = read("content.js");
  for (const sel of [
    '[data-testid="hatch-inline-approval-card"]:not([data-hatch-background-approval-surface="true"])',
    '[data-testid="hatch-inline-approval-card"][data-hatch-background-approval-surface="true"]',
    '[data-hatch-approval-primary-action="true"]',
    '[role="button"][aria-expanded]',
    '[aria-haspopup="menu"]',
    'button[aria-expanded="false"]',
    '[data-hatch-avatar-interaction="true"]',
  ]) assert.ok(src.includes(sel), "missing selector " + sel);
});

const S = (o) => M.sanitizeSettings({ ...M.SETTINGS_DEFAULTS, ...(o || {}) });
const site = (host) => ({ host, chat: "", title: "Allow Muse to access " + host + "?", action: "", site: "", text: "" });
const action = (title, text) => ({ host: "", chat: "", title, action: title, site: "", policy: "", text: text || title });

test("defaults: enabled, mode all, preferAlways, includeActions (works out of the box)", () => {
  assert.deepEqual(
    { e: M.SETTINGS_DEFAULTS.enabled, m: M.SETTINGS_DEFAULTS.mode, p: M.SETTINGS_DEFAULTS.preferAlways, i: M.SETTINGS_DEFAULTS.includeActions },
    { e: true, m: "all", p: true, i: true });
});

test("mode all approves website cards; includeActions=false holds action cards", () => {
  assert.equal(M.decide(S(), site("example.com"), false).ok, true);
  assert.equal(M.decide(S(), action("Send email"), false).ok, true);
  assert.equal(M.decide(S({ includeActions: false }), action("Send email"), false).ok, false);
  assert.equal(M.decide(S({ includeActions: false }), site("example.com"), false).ok, true);
});

test("mode trusted only approves trusted sites/chats/actions (with subdomain + chat scoping)", () => {
  assert.equal(M.decide(S({ mode: "trusted" }), site("example.com"), false).ok, false);
  assert.equal(M.decide(S({ mode: "trusted", sites: [{ host: "example.com", on: true, chats: [] }] }), site("example.com"), false).ok, true);
  assert.equal(M.decide(S({ mode: "trusted", sites: [{ host: "example.com", on: true, sub: true, chats: [] }] }), site("docs.example.com"), false).ok, true);
  assert.equal(M.decide(S({ mode: "trusted", sites: [{ host: "example.com", on: false, chats: [] }] }), site("example.com"), false).ok, false);
  assert.equal(M.decide(S({ mode: "trusted", chats: [{ name: "Research", on: true }] }), { ...action("Send email"), chat: "Research" }, false).ok, true);
  assert.equal(M.decide(S({ mode: "trusted", actions: [{ title: "Send email", on: true, chats: [] }] }), action("Send email"), false).ok, true);
});

test("payment cards are held in every mode; destructive commands are approved; 'just this once' allows a payment", () => {
  for (const title of ["Confirm payment of $20?", "Confirm purchase of Pro plan", "Place an order on shop.example", "結帳 example.com"]) {
    const r = M.decide(S(), action(title), false);
    assert.equal(r.ok, false, title);
    assert.match(r.reason, /^payment/, title);
  }
  assert.equal(M.decide(S(), { ...action("Continue"), purchase: true }, false).reason, "payment");
  assert.equal(M.decide(S(), { ...action("Continue"), attrs: { "data-maa-purchase": "1" } }, false).reason, "payment");
  assert.equal(M.decide(S(), action("Confirm payment with your credit card"), false).ok, false);
  assert.equal(M.decide(S(), action("Confirm purchase of Pro plan"), true).ok, true);
  assert.equal(M.decide(S(), action("Allow Muse to proceed to checkout?"), false).ok, true, "checkout wording alone is no longer a payment hold");
  // Destructive shell/git actions are no longer held.
  for (const t of ["Allow Muse to run: rm -rf ./build", "Allow Muse to run git reset --hard HEAD~3", "Allow Muse to force-push to origin main", "git push --force origin main"]) {
    assert.equal(M.decide(S(), action("Run command", t), false).ok, true, t);
  }
  // A git "clean checkout of main" snippet is not a purchase.
  assert.equal(M.decide(S(), action("Run command", "Deploy: from a clean checkout of main; verify head first."), false).ok, true);
  assert.equal(M.decide(S({ enabled: false }), site("example.com"), false).reason, "disabled");
});

test("GitHub connector write cards with billing/payment code in payload are approved unless purchase-flagged", () => {
  const ghPushText = [
    "Push files to GitHub?",
    "Action: Push files to GitHub",
    "Account: example-user",
    "Branch or ref: fix/gcp-cost-billing-attribution",
    "Repository owner: example-org",
    "Repository: example-repo",
    "Files · 1 · File path: scripts/cost_report_lib.py",
    "Files · 1 · Content: #!/usr/bin/env python3",
    "def compute_billing_residual(billed_cost, stripe_invoice): return billed_cost",
  ].join("\n");
  const markedCard = {
    ...M.parseCard(ghPushText, "", "connector.github.mcp.write", ""),
    purchase: false,
    text: ghPushText,
    attrs: {},
  };
  assert.equal(M.decide(S(), markedCard, false).ok, true, "bridge-marked connector.github.mcp.write push must not be payment-held");
  const unmarkedCard = {
    ...M.parseCard(ghPushText, "", "", ""),
    purchase: null,
    text: ghPushText,
    attrs: {},
  };
  assert.equal(M.decide(S(), unmarkedCard, false).ok, true, "unmarked GitHub push card with billing code must not be payment-held");
  // Even on connector.github.mcp.write, explicit purchase metadata still holds.
  assert.equal(M.decide(S(), { ...markedCard, purchase: true }, false).reason, "payment");
  assert.equal(M.decide(S(), { ...markedCard, attrs: { "data-maa-purchase": "1" } }, false).reason, "payment");
  // parseCard preserves policy even when a filename/host matches HOST_RE in the heading.
  const hostLikeHeading = M.parseCard("Open scripts/cost_report_lib.py? billing", "Open scripts/cost_report_lib.py?", "connector.github.mcp.write", "");
  assert.equal(hostLikeHeading.policy, "connector.github.mcp.write");
  assert.equal(M.decide(S(), { ...hostLikeHeading, purchase: false, text: "billing", attrs: {} }, false).ok, true);
  // Adversarial: non-GitHub policy card cannot spoof GITHUB_ACTION_RE or Files preview to bypass payment hold.
  const spoofedBrowser = {
    ...M.parseCard("Continue? Action: Push files to GitHub Repository owner: org Files · 1 · Content: Confirm payment of $20", "", "connector.browser.page.upload", "https://shop.example"),
    purchase: false,
    text: "Continue? Action: Push files to GitHub Repository owner: org Files · 1 · Content: Confirm payment of $20",
    attrs: {},
  };
  assert.match(M.decide(S(), spoofedBrowser, false).reason, /^payment/, "non-GitHub connector must stay payment-held even if body spoofs GitHub text");
  // Adversarial: unmarked card with a payment title cannot be overridden by GitHub text in body.
  const spoofedTitle = {
    ...M.parseCard("Confirm payment of $20? Action: Push files to GitHub Repository owner: org", "", "", ""),
    purchase: null,
    text: "Confirm payment of $20? Action: Push files to GitHub Repository owner: org",
    attrs: {},
  };
  assert.match(M.decide(S(), spoofedTitle, false).reason, /^payment/, "payment title must stay held even on unmarked card with GitHub body text");
  // Adversarial: unmarked card with a benign title cannot be bypassed by mid-body spoofed GitHub text.
  const spoofedBenign = {
    ...M.parseCard("Allow Muse to continue? Confirm payment of $20. Action: Push files to GitHub Repository owner: org", "", "", ""),
    purchase: null,
    text: "Allow Muse to continue? Confirm payment of $20. Action: Push files to GitHub Repository owner: org",
    attrs: {},
  };
  assert.match(M.decide(S(), spoofedBenign, false).reason, /^payment/, "unmarked benign-title card with mid-body spoofed GitHub text must stay payment-held");
  // Non-GitHub cards with billing/payment in header remain held.
  assert.match(M.decide(S(), action("Update billing plan", "Confirm billing charge of $20?"), false).reason, /^payment/);
});

test("preferAlways picks Always allow when present, otherwise Allow; preferAlways=false picks Allow once", () => {
  const both = { always: "A", once: "O", data: false };
  assert.equal(M.clickTarget(both, true), "A");
  assert.equal(M.clickTarget(both, false), "O");
  assert.equal(M.clickTarget({ always: null, once: "O", data: false }, true), "O");
  assert.equal(M.clickTarget({ always: "A", once: null, data: true }, false), null);
});

test("button labels: Always allow / Allow once in en, zh, ja; broad always-allow is never picked", () => {
  for (const l of ["Always allow", "一律允許", "总是允许", "常に許可"]) assert.ok(M.ALWAYS_RE.test(l), l);
  for (const l of ["Allow", "Allow once", "允許", "允许一次", "許可する", "Approve"]) assert.ok(M.ONCE_RE.test(l), l);
  for (const l of ["Deny", "Don't allow", "拒絕", "許可しない"]) assert.ok(M.DENY_RE.test(l), l);
  assert.equal(M.optionRole({ kind: "allow_always", labelKind: "allow_always", scope: "connector_all_actions" }), "");
  assert.equal(M.optionRole({ kind: "allow_always", labelKind: "allow_always_scoped", scope: "destination" }), "always");
  const pick = M.pickAllowButtons([
    { el: "once", text: "Allow once", kind: "allow_once" },
    { el: "all", text: "Always allow all", kind: "allow_always", scope: "connector_all_actions" },
    { el: "deny", text: "Deny", kind: "deny" },
  ], "clean");
  assert.equal(pick.always, null);
  assert.equal(pick.once, "once");
});

test("parseCard reads website host, chat origin and upload destination", () => {
  const c = M.parseCard("Allow Muse to access docs.example.com? This task comes from Research.", "", "", "");
  assert.equal(c.host, "docs.example.com");
  assert.equal(c.chat, "Research");
  assert.equal(M.cardKey(c), "docs.example.com|Research");
  const u = M.parseCard("Allow Muse to upload the file?", "", "connector.browser.page.upload", "https://tmpfiles.org/x");
  assert.equal(u.site, "tmpfiles.org");
  const s = M.sanitizeSettings({ mode: "trusted", preferAlways: false, sites: "bad", enabled: "yes" });
  assert.equal(s.mode, "trusted"); assert.equal(s.preferAlways, false); assert.deepEqual(s.sites, []); assert.equal(s.enabled, true);
});

function findChrome() {
  for (const c of [process.env.CHROME_BIN, "google-chrome", "google-chrome-stable", "chromium", "chromium-browser"].filter(Boolean)) {
    const r = spawnSync(c, ["--version"], { encoding: "utf8", timeout: 15000 });
    if (r.status === 0) return c;
  }
  return null;
}
const CHROME = findChrome();
const noBrowser = !CHROME || typeof WebSocket !== "function";

async function withPage(html, fn, pageUrl = "https://muse.ai/") {
  const profile = fs.mkdtempSync(path.join(process.env.OUTPUT_ROOT || os.tmpdir(), "maa-chrome-"));
  const proc = spawn(CHROME, ["--headless=new", "--no-sandbox", "--disable-gpu", "--no-first-run",
    "--remote-debugging-port=0", "--user-data-dir=" + profile, "about:blank"], { stdio: "ignore" });
  try {
    let port = null;
    for (let i = 0; i < 150 && !port; i++) {
      try { port = fs.readFileSync(path.join(profile, "DevToolsActivePort"), "utf8").split("\n")[0]; } catch (_) { await sleep(100); }
    }
    assert.ok(port, "headless Chrome did not expose a debugging port");
    const targets = await (await fetch("http://127.0.0.1:" + port + "/json")).json();
    const ws = new WebSocket(targets.find((t) => t.type === "page").webSocketDebuggerUrl);
    await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
    let seq = 0, onLoad = null; const pending = new Map();
    ws.onmessage = (e) => { const m = JSON.parse(e.data); if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); } else if (m.method === 'Page.loadEventFired' && onLoad) { onLoad(); onLoad = null; } else if (m.method === 'Fetch.requestPaused') { send(m.params.request.url === pageUrl ? 'Fetch.fulfillRequest' : 'Fetch.failRequest', m.params.request.url === pageUrl ? { requestId: m.params.requestId, responseCode: 200, responseHeaders: [{ name: 'content-type', value: 'text/html; charset=utf-8' }], body: Buffer.from(html).toString('base64') } : { requestId: m.params.requestId, errorReason: 'Aborted' }); } };
    const send = (method, params = {}) => new Promise((res) => { const id = ++seq; pending.set(id, res); ws.send(JSON.stringify({ id, method, params })); });
    const evaluate = async (expression) => {
      const r = await send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
      if (r.result && r.result.exceptionDetails) throw new Error("page error: " + JSON.stringify(r.result.exceptionDetails));
      return r.result.result.value;
    };
    const loaded = new Promise((res) => { onLoad = res; setTimeout(res, 5000); });
    await send("Page.enable");
    await send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });
    await send("Page.navigate", { url: pageUrl });
    await loaded;
    await fn({ evaluate });
    ws.close();
  } finally {
    const exited = new Promise((res) => { if (proc.exitCode !== null || proc.signalCode !== null) res(); else proc.once("exit", res); });
    proc.kill("SIGKILL");
    await Promise.race([exited, sleep(5000)]);
    // Chrome helpers can still be flushing the profile dir right after exit; retry the cleanup.
    for (let i = 0; i < 10; i++) {
      try { fs.rmSync(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 }); break; }
      catch (e) { if (i === 9) break; await sleep(300); }
    }
  }
}

const esc = (s) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
function card(id, text, buttons, extra = "") {
  return '<div data-testid="hatch-inline-approval-card" data-hatch-approval-surface="chat" id="' + id + '" ' + extra + ">" +
    "<div>" + esc(text) + "</div><div>" +
    buttons.map((b) => typeof b === "string"
      ? '<button data-card="' + id + '">' + esc(b) + "</button>"
      : '<button data-card="' + id + '"' + (b.primary ? ' data-hatch-approval-primary-action="true"' : "") + (b.menu ? ' aria-haspopup="menu" aria-expanded="false" aria-controls="' + id + '-menu"' : "") + ">" + esc(b.label) + "</button>").join("") +
    "</div></div>";
}

function pageHtml(cards, opts = {}) {
  const storage = JSON.stringify({ sync: opts.sync || {}, local: opts.local || {} });
  const scripts = ["payment-hold.js", "approval-runtime.js", "shared.js", "nudge.js", "bridge.js", "content.js"].map((f) => "<script>" + read(f).replace(/<\/script/gi, "<\\/script") + "<\/script>").join("\n");
  return '<!doctype html><html><head><meta charset="utf-8"><style>button{min-width:60px;min-height:24px}</style></head><body>' +
    '<div id="root">' + cards + "</div>" +
    "<script>" +
    "window.__errs=[];window.onerror=(m)=>{window.__errs.push(String(m));};" +
    "window.__clicks=[];window.__store=" + storage + ";window.__listeners=[];" +
    "const mk=(area)=>({get:(q,cb)=>{const d=window.__store[area];const out=typeof q==='object'&&q?{...q}:{};for(const k of Object.keys(d))out[k]=d[k];if(cb){cb(out);return;}return Promise.resolve(out);}," +
    "set:(o,cb)=>{const d=window.__store[area];const ch={};for(const k of Object.keys(o)){ch[k]={oldValue:d[k],newValue:o[k]};d[k]=o[k];}for(const l of window.__listeners)l(ch,area);if(cb)cb();return Promise.resolve();}});" +
    "window.chrome={runtime:{id:'test',sendMessage:()=>Promise.resolve()},storage:{sync:mk('sync'),local:mk('local'),onChanged:{addListener:(f)=>window.__listeners.push(f)}}};" +
    "document.addEventListener('click',(e)=>{const b=e.target.closest('button');if(!b||!b.dataset.card)return;window.__clicks.push(b.dataset.card+':'+b.textContent.trim());" +
    "if(!window.__keep){const c=b.closest('[data-testid=hatch-inline-approval-card]');setTimeout(()=>c&&c.remove(),50);}},true);" +
    "<\/script>" + scripts + "</body></html>";
}

const STATE = '(() => { const b = document.getElementById("muse-auto-approve-badge"); const cards = {}; for (const c of document.querySelectorAll(\'[data-testid="hatch-inline-approval-card"]\')) cards[c.id] = { mark: c.getAttribute("data-muse-auto-approve"), reason: c.getAttribute("data-muse-auto-approve-reason") }; return { clicks: window.__clicks.slice(), cards, badge: b ? { text: b.textContent, version: b.dataset.version } : null }; })()';

test("browser: real Muse cards - prefers Always allow, approves Allow-only and connector primary cards", { skip: noBrowser && "no Chrome", timeout: 60000 }, async () => {
  await withPage(pageHtml(
    card("web", "Allow Muse to access the web for this task?", ["Deny", "Allow"]) +
    card("site", "Allow Muse to access example.com?", ["Deny", "Allow once", "Always allow"]) +
    card("send", "Send email with Gmail? Muse wants to send a message.", [{ label: "Don't send" }, { label: "Send", primary: true }])
  ), async ({ evaluate }) => {
    await sleep(2000);
    console.log("ERRCHECK", await evaluate("window.__errs ? JSON.stringify(window.__errs) : 'none'"));
    const s = await evaluate(STATE);
    console.log("DBGSTATE", JSON.stringify(s));
    assert.deepEqual([...s.clicks].sort(), ["send:Send", "site:Always allow", "web:Allow"]);
    assert.ok(s.badge, "badge exists");
    assert.equal(s.badge.version, "2.1.0");
    assert.match(s.badge.text, /^Muse auto-approve: ON · 3/);
  });
});

test("browser: preferAlways=false clicks Allow once instead of Always allow", { skip: noBrowser && "no Chrome", timeout: 60000 }, async () => {
  await withPage(pageHtml(card("site", "Allow Muse to access example.com?", ["Deny", "Allow once", "Always allow"]), { sync: { preferAlways: false } }), async ({ evaluate }) => {
    await sleep(2000);
    assert.deepEqual((await evaluate(STATE)).clicks, ["site:Allow once"]);
  });
});

test("browser: payment cards and data-maa-purchase cards are held; destructive command cards are approved", { skip: noBrowser && "no Chrome", timeout: 60000 }, async () => {
  await withPage(pageHtml(
    card("buy", "Allow Muse to complete your purchase of Pro plan?", ["Deny", "Allow"]) +
    card("rm", "Run command? Allow Muse to run a shell command.", ["Deny", { label: "Run", primary: true }]).replace("</div></div>", "<pre>rm -rf ./build</pre></div></div>") +
    card("hard", "Run command?", ["Deny", { label: "Run", primary: true }]).replace("</div></div>", "<pre>git reset --hard HEAD~2</pre></div></div>") +
    card("datap", "Allow Muse to continue with this request?", ["Deny", "Allow"], 'data-maa-purchase="1"') +
    card("ok", "Allow Muse to access example.com?", ["Deny", "Allow"])
  ), async ({ evaluate }) => {
    await sleep(2500);
    const s = await evaluate(STATE);
    assert.ok(s.clicks.includes("ok:Allow"), "ok clicked");
    assert.ok(!s.clicks.includes("buy:Allow"), "payment card not clicked");
    assert.ok(!s.clicks.includes("datap:Allow"), "data-maa-purchase card not clicked");
    for (const id of ["buy", "datap"]) {
      assert.equal(s.cards[id].mark, "held", id + " held");
      assert.match(s.cards[id].reason, /payment/);
    }
    assert.match(s.badge.text, /held 2/);
  });
});

test("browser: mode=trusted holds untrusted cards; includeActions=false holds connector actions; enabled=false holds all", { skip: noBrowser && "no Chrome", timeout: 60000 }, async () => {
  await withPage(pageHtml(
    card("a", "Allow Muse to access example.com?", ["Deny", "Allow"]) +
    card("b", "Allow Muse to access trusted.example?", ["Deny", "Allow"]) +
    card("c", "Send email with Gmail?", [{ label: "Don't send" }, { label: "Send", primary: true }]),
    { sync: { mode: "trusted", sites: [{ host: "trusted.example", on: true, chats: [] }] } }
  ), async ({ evaluate }) => {
    await sleep(2000);
    assert.deepEqual((await evaluate(STATE)).clicks, ["b:Allow"]);
  });
  await withPage(pageHtml(
    card("a", "Allow Muse to access example.com?", ["Deny", "Allow"]) +
    card("c", "Send email with Gmail?", [{ label: "Don't send" }, { label: "Send", primary: true }]),
    { sync: { includeActions: false } }
  ), async ({ evaluate }) => {
    await sleep(2000);
    assert.deepEqual((await evaluate(STATE)).clicks, ["a:Allow"]);
  });
  await withPage(pageHtml(card("a", "Allow Muse to access example.com?", ["Deny", "Allow"]), { sync: { enabled: false } }), async ({ evaluate }) => {
    await sleep(2000);
    const s = await evaluate(STATE);
    assert.deepEqual(s.clicks, []);
    assert.match(s.badge.text, /OFF/);
  });
});

test("browser: dedup - a card that stays on screen is clicked once per retry window; badge does not flash", { skip: noBrowser && "no Chrome", timeout: 60000 }, async () => {
  await withPage(pageHtml(card("stay", "Allow Muse to access example.com?", ["Deny", "Allow"])), async ({ evaluate }) => {
    await evaluate("window.__keep = true");
    await sleep(3500);
    let s = await evaluate(STATE);
    assert.deepEqual(s.clicks, ["stay:Allow"], "clicked exactly once within the 5s retry window");
    await evaluate('window.__badgeMut = 0; new MutationObserver(m => window.__badgeMut += m.length).observe(document.getElementById("muse-auto-approve-badge"), {childList:true, characterData:true, subtree:true, attributes:true});');
    await sleep(3000);
    const after = (await evaluate(STATE)).clicks.length;
    await sleep(6000);
    assert.equal((await evaluate(STATE)).clicks.length, after, "no endless re-clicking of a card that stays");
    assert.equal(await evaluate("window.__badgeMut"), 0, "no badge DOM churn while idle");
  });
});

test("browser: card inside an open shadow root is found and approved", { skip: noBrowser && "no Chrome", timeout: 60000 }, async () => {
  await withPage(pageHtml('<div id="host"></div>'), async ({ evaluate }) => {
    await evaluate("(() => { const h = document.getElementById('host').attachShadow({mode:'open'}); h.innerHTML = " + JSON.stringify(card("shadow", "Allow Muse to access example.com?", ["Deny", "Allow"])) + "; h.addEventListener('click', (e) => { const b = e.target.closest('button'); if (b) window.__clicks.push(b.dataset.card + ':' + b.textContent.trim()); }); })()");
    await sleep(2500);
    assert.deepEqual((await evaluate(STATE)).clicks, ["shadow:Allow"]);
  });
});

test("browser: badge click toggles enabled off and on (stored in sync.enabled)", { skip: noBrowser && "no Chrome", timeout: 60000 }, async () => {
  await withPage(pageHtml(""), async ({ evaluate }) => {
    await sleep(800);
    await evaluate('document.getElementById("muse-auto-approve-badge").click()');
    await sleep(300);
    assert.equal(await evaluate("window.__store.sync.enabled"), false);
    await evaluate("document.getElementById('root').innerHTML = " + JSON.stringify(card("off", "Allow Muse to access example.com?", ["Deny", "Allow"])));
    await sleep(2200);
    assert.deepEqual((await evaluate(STATE)).clicks, []);
    await evaluate('document.getElementById("muse-auto-approve-badge").click()');
    await sleep(2200);
    assert.deepEqual((await evaluate(STATE)).clicks, ["off:Allow"]);
    assert.equal(await evaluate("window.__store.sync.enabled"), true);
  });
});

test("browser: Always allow hidden in a more-options menu is opened and clicked when preferAlways", { skip: noBrowser && "no Chrome", timeout: 60000 }, async () => {
  const html = card("menu", "Allow Muse to access example.com?", ["Deny", "Allow", { label: "More options", menu: true }]) +
    '<div role="menu" id="menu-menu" hidden><div role="menuitem" id="menu-always">Always allow</div></div>' +
    '<script>document.addEventListener("pointerdown",(e)=>{const m=e.target.closest("[aria-haspopup=menu]");if(!m)return;const l=document.getElementById(m.getAttribute("aria-controls"));l.hidden=false;m.setAttribute("aria-expanded","true");},{capture:true});' +
    'document.addEventListener("click",(e)=>{const i=e.target.closest("[role=menuitem]");if(i)window.__clicks.push("menu:"+i.textContent.trim());},true);<\/script>';
  await withPage(pageHtml(html), async ({ evaluate }) => {
    await sleep(2500);
    assert.deepEqual((await evaluate(STATE)).clicks, ["menu:Always allow"]);
  });
});

test("popup.html loads shared.js and popup.js with valid closing script tags", () => {
  const html = fs.readFileSync(path.join(ROOT, "popup.html"), "utf8");
  assert.ok(!html.includes("<\\/script>"), "popup.html must not contain escaped closing script tags");
  for (const src of ["shared.js", "nudge.js", "popup.js"]) {
    assert.ok(html.includes('<script src="' + src + '"></script>'), "popup.html must load " + src);
  }
});

test("browser: nudge sends the message into the chat composer with no toast", { skip: noBrowser && "no Chrome", timeout: 60000 }, async () => {
  const html = pageHtml("", { sync: { nudgeEnabled: true, nudgeEveryMin: 1, nudgeWindowHours: 4 }, local: { nudgeLastAt: Date.now() - 120000, nudgeLastAtByKey: { "https://muse.ai": Date.now() - 120000 } } })
    .replace("<body>", '<body><div role="textbox" contenteditable="true" id="composer" style="min-width:120px;min-height:40px"></div><button id="send" aria-label="Send" style="min-width:60px;min-height:24px">Send</button>' +
      '<script>window.__sent=[];document.getElementById("send").addEventListener("click",()=>{const c=document.getElementById("composer");window.__sent.push(c.textContent);c.textContent="";});</script>');
  await withPage(html, async ({ evaluate }) => {
    await sleep(2500);
    assert.equal(await evaluate("document.getElementById('muse-auto-approve-nudge') ? 'shown' : null"), null, "no toast element rendered");
    const sent = await evaluate("window.__sent.slice()");
    assert.equal(sent.length, 1, "message was sent into the chat");
    assert.equal(sent[0], "Review the asks from the last 4 hours and continue your current authorized work. Respect active holds and existing ownership. If blocked, report the blocker. If finished, report the result and check the current queue.");
  });
});

test("browser: nudge mode is off by default and sends nothing", { skip: noBrowser && "no Chrome", timeout: 60000 }, async () => {
  const html = pageHtml("", { local: { nudgeLastAt: Date.now() - 120000 } });
  await withPage(html, async ({ evaluate }) => {
    await sleep(2000);
    assert.equal(await evaluate("document.getElementById('muse-auto-approve-nudge') ? 'shown' : null"), null, "no nudge element while disabled");
  });
});

test("browser: GitHub push card containing billing code is approved and dismissed held cards clear badge", { skip: noBrowser && "no Chrome", timeout: 60000 }, async () => {
  const ghText = "Push files to GitHub?\nAction: Push files to GitHub\nRepository owner: example-org\nRepository: example-repo\nFiles · 1 · File path: scripts/cost_report_lib.py\nFiles · 1 · Content: billing billed stripe invoice";
  await withPage(pageHtml(
    card("ghpush", ghText, ["Deny", "Allow"], 'data-maa-policy="connector.github.mcp.write"') +
    card("pay", "Allow Muse to complete your purchase of Pro plan?", ["Deny", "Allow"])
  ), async ({ evaluate }) => {
    await sleep(2200);
    const s1 = await evaluate(STATE);
    assert.deepEqual(s1.clicks, ["ghpush:Allow"], "GitHub push card with billing code must be clicked");
    assert.equal(s1.cards.pay.mark, "held");
    assert.match(s1.badge.text, /held 1/);
    // Simulate the held card expiring / disappearing from DOM.
    await evaluate('document.getElementById("pay").remove()');
    await sleep(2000);
    const s2 = await evaluate(STATE);
    assert.ok(!/held/.test(s2.badge.text), "badge must clear held count after held card disappears: " + s2.badge.text);
  });
});
