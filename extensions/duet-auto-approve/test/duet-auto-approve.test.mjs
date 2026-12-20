// Tests for Duet Auto-Approve 1.1.0.
// Run: node --test test/*.test.mjs
"use strict";
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import os from "node:os";
import vm from "node:vm";
import { spawn, spawnSync } from "node:child_process";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const manifest = JSON.parse(fs.readFileSync(path.join(ROOT, "manifest.json"), "utf8"));
const read = (f) => fs.readFileSync(path.join(ROOT, f), "utf8");
const D = require(path.join(ROOT, "shared.js"));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function pngSize(file) {
  const buf = fs.readFileSync(file);
  assert.ok(buf.subarray(0, 8).equals(Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])), file + " is not a PNG");
  return { width: buf.readUInt32BE(16), height: buf.readUInt32BE(20) };
}

test("manifest is MV3 v1.1.0 for claude.ai with storage + popup", () => {
  assert.equal(manifest.manifest_version, 3);
  assert.equal(manifest.version, "1.1.0");
  assert.ok(manifest.permissions.includes("storage"));
  assert.equal(manifest.action.default_popup, "popup.html");
  assert.equal(manifest.content_scripts.length, 1);
  assert.deepEqual(manifest.content_scripts[0].matches, ["https://claude.ai/*"]);
  assert.deepEqual(manifest.content_scripts[0].js, ["shared.js", "nudge.js", "content.js"]);
  for (const f of ["shared.js", "nudge.js", "content.js", "popup.html", "popup.js", "README.md"]) assert.ok(fs.existsSync(path.join(ROOT, f)), f);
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
  for (const f of ["shared.js", "nudge.js", "content.js", "popup.js"]) assert.doesNotThrow(() => new vm.Script(read(f), { filename: f }));
  const all = ["manifest.json", "shared.js", "nudge.js", "content.js", "popup.js", "popup.html", "README.md"].map(read).join("\n");
  assert.ok(!/@gmail\.com|@worldarchitect|tail5eb762|jeffreys-macbook|jleechan/i.test(all), "must stay generic");
  assert.ok(!/"key"\s*:/.test(read("manifest.json")), "no copied extension key");
});

test("popup.html loads shared.js and popup.js with valid closing script tags", () => {
  const html = read("popup.html");
  assert.ok(!html.includes("<\\/script>"), "popup.html must not contain escaped closing script tags");
  for (const src of ["shared.js", "nudge.js", "popup.js"]) assert.ok(html.includes('<script src="' + src + '"><\/script>'), "popup.html must load " + src);
  for (const id of ["enabled", "preferAlways", "cooldownMs", "status", "nudgeEnabled", "nudgeEveryMin", "nudgeWindowHours", "nudgeSendNow", "nudgeSendStatus"]) assert.ok(html.includes('id="' + id + '"'), id);
  assert.ok(/name="mode" value="all"/.test(html) && /name="mode" value="strict"/.test(html));
});

const S = (o) => D.sanitizeSettings({ ...D.SETTINGS_DEFAULTS, ...(o || {}) });
const B = (...labels) => labels.map((label) => ({ label }));
const pick = (text, labels, o) => {
  const r = D.chooseTarget(text, B(...labels), S(o));
  if (!r) return null;
  if (r.hold) return "hold:" + r.hold;
  return labels[r.target];
};

test("defaults: enabled, mode all, preferAlways, cooldown 1500", () => {
  assert.deepEqual(D.SETTINGS_DEFAULTS, { enabled: true, mode: "all", preferAlways: true, cooldownMs: 1500 });
  assert.equal(D.VERSION, "1.1.0");
});

test("button labels: Always allow / Allow once / Allow / Approve / Confirm / deny variants", () => {
  assert.equal(D.classifyLabel("Always allow"), "always");
  assert.equal(D.classifyLabel("Allow once"), "once");
  for (const l of ["Allow", "Approve", "Confirm", "Confirm ⏎", "Authorize", "Allow access"]) assert.equal(D.classifyLabel(l), "allow", l);
  for (const l of ["Continue", "Run", "Yes", "OK"]) assert.equal(D.classifyLabel(l), "weak", l);
  for (const l of ["Deny", "Decline", "Cancel", "Don't allow", "Don’t allow", "Not now", "Reject"]) assert.equal(D.classifyLabel(l), "deny", l);
  for (const l of ["Send", "Reply", "Copy code", "Download file.zip", "Scroll to bottom", "Add files and more", ""]) assert.equal(D.classifyLabel(l), "", l);
});

test("card matching: connector / tool approval cards are approved; unrelated buttons are not", () => {
  assert.equal(pick("Gmail wants to read your inbox", ["Deny", "Allow"]), "Allow");
  assert.equal(pick("Allow Google Drive to access your files?", ["Cancel", "Confirm"]), "Confirm");
  assert.equal(pick("GitHub is asking for permission to create an issue", ["Decline", "Approve"]), "Approve");
  assert.equal(pick("Are you sure you want to continue?", ["Cancel", "Continue"]), "Continue");
  // weak label without a deny button and without approval wording is not a card
  assert.equal(pick("Here is the summary of results", ["Continue"]), null);
  // no approve-type button at all
  assert.equal(pick("Allow access?", ["Deny", "Cancel"]), null);
  assert.equal(pick("Message actions", ["Reply", "Copy"]), null);
});

test("preferAlways picks Always allow; preferAlways=false picks Allow once and never Always allow", () => {
  const labels = ["Deny", "Allow once", "Always allow"];
  assert.equal(pick("Google Calendar wants to create an event", labels), "Always allow");
  assert.equal(pick("Google Calendar wants to create an event", labels, { preferAlways: false }), "Allow once");
  assert.equal(pick("Google Calendar wants to create an event", ["Deny", "Always allow"], { preferAlways: false }), "hold:no safe approve button");
});

test("strict denylist: purchase, delete, sign out, revoke, external send and destructive commands are held", () => {
  const cases = {
    purchase: "Confirm your purchase of 1,000 credits",
    checkout: "Proceed to checkout to finish payment",
    billing: "Approve billing change for your subscription",
    subscribe: "Confirm and subscribe to Plus",
    delete: "Confirm: delete this conversation?",
    remove: "Allow the connector to remove the file?",
    erase: "Approve erase of workspace data",
    reset: "Confirm reset of all settings",
    signout: "Confirm sign out of Claude?",
    logout: "Do you want to log out?",
    revoke: "Allow revoking the GitHub token?",
    disconnect: "Confirm disconnect Google Drive",
    send: "Gmail wants to send an email to alex@example.com",
    publish: "Allow publishing this page?",
    post: "X wants to post this tweet",
    dm: "Allow sending a direct message",
    rmrf: "Run command rm -rf ~/projects ?",
    forcepush: "Allow git push --force origin main?",
  };
  for (const [name, text] of Object.entries(cases)) {
    const r = pick(text, ["Cancel", "Confirm"]);
    assert.ok(r && String(r).startsWith("hold:"), name + " should be held, got " + r);
  }
  // button label itself can carry the danger
  assert.ok(String(pick("Review request", ["Cancel", "Allow"])).startsWith("hold:") === false);
  // "Delete and continue" is not an approve label, so there is nothing safe to click.
  assert.equal(pick("Review this request for approval", ["Cancel", "Delete and continue"]), null);
  assert.ok(String(pick("Delete and continue? Approve the request", ["Cancel", "Approve"])).startsWith("hold"));
});

test("enabled=false holds every card; strict mode needs explicit approval wording", () => {
  assert.equal(pick("Gmail wants to read your inbox", ["Deny", "Allow"], { enabled: false }), "hold:disabled");
  assert.equal(pick("Gmail wants to read your inbox", ["Deny", "Allow"], { mode: "strict" }), "Allow");
  assert.equal(pick("Continue with this step", ["Cancel", "Allow"], { mode: "strict" }), "hold:strict mode: no explicit approval wording");
});

test("settings sanitation clamps cooldown and ignores bad values", () => {
  assert.equal(S({ cooldownMs: 10 }).cooldownMs, 250);
  assert.equal(S({ cooldownMs: 999999 }).cooldownMs, 60000);
  assert.equal(S({ cooldownMs: "abc" }).cooldownMs, 1500);
  assert.equal(S({ mode: "weird" }).mode, "all");
  assert.equal(S({ enabled: "yes" }).enabled, true);
  assert.equal(D.cardKey("  Allow   Gmail?  "), "allow gmail?");
});

test("Claude labels: Allow for this chat is a session grant; Allow once / Allow / Approve / Confirm", () => {
  for (const l of ["Allow for this chat", "Allow for this conversation", "Allow for this session", "Allow for this task"]) assert.equal(D.classifyLabel(l), "chat", l);
  assert.equal(D.classifyLabel("Allow once"), "once");
  for (const l of ["Allow", "Approve", "Confirm"]) assert.equal(D.classifyLabel(l), "allow", l);
});

test("Claude preference: preferAlways picks Always allow, then Allow for this chat; preferAlways=false never grants persistent access", () => {
  const t = "Allow Claude to use GitHub: search_repositories?";
  assert.equal(pick(t, ["Deny", "Allow once", "Allow for this chat", "Always allow"]), "Always allow");
  assert.equal(pick(t, ["Deny", "Allow once", "Allow for this chat"]), "Allow for this chat");
  assert.equal(pick(t, ["Deny", "Allow once", "Allow for this chat", "Always allow"], { preferAlways: false }), "Allow once");
  assert.equal(pick(t, ["Deny", "Allow for this chat"], { preferAlways: false }), "hold:no safe approve button");
});

test("Claude tool / connector / MCP / computer-use prompts are approved; weak Continue only inside approval dialogs", () => {
  assert.equal(pick("Claude wants to use the tool create_event from Google Calendar", ["Deny", "Allow once", "Always allow"]), "Always allow");
  assert.equal(pick("Allow the Linear MCP server to run list_issues?", ["Cancel", "Allow"]), "Allow");
  assert.equal(pick("Computer use: Claude wants to click Continue on example.com", ["Deny", "Approve"]), "Approve");
  assert.equal(pick("Permission required to run this command", ["Cancel", "Continue"]), "Continue");
  assert.equal(pick("Your conversation continues below", ["Continue"]), null);
  assert.equal(pick("Upgrade your plan", ["Continue"]), null);
});

test("strict denylist also holds password / API key, DM, erase and reset prompts", () => {
  for (const text of ["Allow the connector to read your API key?", "Confirm change password", "Allow sending a DM to Sam", "Approve erase of project files", "Confirm reset of preferences"]) {
    const r = pick(text, ["Cancel", "Confirm"]);
    assert.ok(r && String(r).startsWith("hold:"), text + " -> " + r);
  }
  assert.ok(String(pick("Allow running sudo apt install?", ["Deny", "Allow"])).startsWith("hold:"));
});

// ---------------- headless Chrome fixture tests ----------------
function findChrome() {
  for (const c of [process.env.CHROME_BIN, "google-chrome", "google-chrome-stable", "chromium", "chromium-browser"].filter(Boolean)) {
    const r = spawnSync(c, ["--version"], { encoding: "utf8", timeout: 15000 });
    if (r.status === 0) return c;
  }
  return null;
}
const CHROME = findChrome();
const noBrowser = !CHROME || typeof WebSocket !== "function";

async function withPage(html, fn) {
  const profile = fs.mkdtempSync(path.join(process.env.OUTPUT_ROOT || os.tmpdir(), "dua-chrome-"));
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
    let seq = 0; const pending = new Map();
    ws.onmessage = (e) => { const m = JSON.parse(e.data); if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); } };
    const send = (method, params = {}) => new Promise((res) => { const id = ++seq; pending.set(id, res); ws.send(JSON.stringify({ id, method, params })); });
    const evaluate = async (expression) => {
      const r = await send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
      if (r.result && r.result.exceptionDetails) throw new Error("page error: " + JSON.stringify(r.result.exceptionDetails));
      return r.result.result.value;
    };
    const ft = await send("Page.getFrameTree");
    await send("Page.setDocumentContent", { frameId: ft.result.frameTree.frame.id, html });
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
function card(id, text, buttons, attrs = 'role="dialog" aria-modal="false"') {
  return '<div class="card" id="' + id + '" ' + attrs + "><div>" + esc(text) + '</div><div class="actions">' +
    buttons.map((b) => '<button data-card="' + id + '">' + esc(b) + "</button>").join("") + "</div></div>";
}
function pageHtml(cards, opts = {}) {
  const storage = JSON.stringify({ sync: opts.sync || {}, local: opts.local || {} });
  const scripts = ["shared.js", "nudge.js", "content.js"].map((f) => "<script>" + read(f).replace(/<\/script/gi, "<\\/script") + "<\/script>").join("\n");
  return '<!doctype html><html><head><meta charset="utf-8"><style>button{min-width:60px;min-height:24px}.card{border:1px solid #ccc;padding:8px;margin:8px}</style></head><body>' +
    '<main><div id="root">' + cards + "</div></main>" +
    "<script>" +
    "window.__clicks=[];window.__keep=" + (opts.keep ? "true" : "false") + ";window.__store=" + storage + ";window.__listeners=[];" +
    "const mk=(area)=>({get:(q,cb)=>{const d=window.__store[area];const out=typeof q==='object'&&q?{...q}:{};for(const k of Object.keys(d))out[k]=d[k];if(cb){cb(out);return;}return Promise.resolve(out);}," +
    "set:(o,cb)=>{const d=window.__store[area];const ch={};for(const k of Object.keys(o)){ch[k]={oldValue:d[k],newValue:o[k]};d[k]=o[k];}for(const l of window.__listeners)l(ch,area);if(cb)cb();return Promise.resolve();}});" +
    "window.chrome={runtime:{id:'test'},storage:{sync:mk('sync'),local:mk('local'),onChanged:{addListener:(f)=>window.__listeners.push(f)}}};" +
    "document.addEventListener('click',(e)=>{const b=e.target.closest('button');if(!b||!b.dataset.card)return;window.__clicks.push(b.dataset.card+':'+b.textContent.trim());" +
    "if(!window.__keep){const c=b.closest('.card');setTimeout(()=>c&&c.remove(),50);}},true);" +
    "<\/script>" + scripts + "</body></html>";
}
const STATE = '(() => { const b = document.getElementById("duet-auto-approve-badge"); const cards = {}; for (const c of document.querySelectorAll(".card")) cards[c.id] = { mark: c.getAttribute("data-duet-auto-approve"), reason: c.getAttribute("data-duet-auto-approve-reason") }; return { clicks: window.__clicks.slice(), cards, badge: b ? { text: b.textContent, bg: b.style.backgroundColor } : null, approvals: window.__store.local.duaApprovals }; })()';

test("browser: approves connector/tool cards and prefers Always allow", { skip: noBrowser && "no Chrome", timeout: 60000 }, async () => {
  const html = card("a", "Gmail wants to search your mail", ["Deny", "Allow"]) +
    card("b", "Google Drive wants to read a file", ["Deny", "Allow once", "Always allow"]) +
    card("c", "GitHub is asking for permission to read issues", ["Cancel", "Confirm"], "");
  await withPage(pageHtml(html), async ({ evaluate }) => {
    await sleep(7000);
    const s = await evaluate(STATE);
    assert.deepEqual(s.clicks.slice().sort(), ["a:Allow", "b:Always allow", "c:Confirm"]);
    assert.match(s.badge.text, /^Duet auto-approve: ON · 3$/);
    assert.equal(s.approvals, 3);
  });
});

test("browser: preferAlways=false clicks Allow once", { skip: noBrowser && "no Chrome", timeout: 60000 }, async () => {
  await withPage(pageHtml(card("b", "Google Drive wants to read a file", ["Deny", "Allow once", "Always allow"]), { sync: { preferAlways: false } }), async ({ evaluate }) => {
    await sleep(2500);
    assert.deepEqual((await evaluate(STATE)).clicks, ["b:Allow once"]);
  });
});

test("browser: denylist cards are held and never clicked; normal page buttons untouched", { skip: noBrowser && "no Chrome", timeout: 60000 }, async () => {
  const html = card("pay", "Confirm your purchase of credits", ["Cancel", "Confirm"]) +
    card("del", "Delete this chat permanently?", ["Cancel", "Confirm"]) +
    card("out", "Are you sure you want to sign out?", ["Cancel", "Confirm"]) +
    card("send", "Gmail wants to send an email to the team", ["Deny", "Allow"]) +
    card("rev", "Disconnect Google Drive?", ["Cancel", "Confirm"]) +
    '<div class="composer"><button data-card="page">Send</button><button data-card="page">Continue</button></div>';
  await withPage(pageHtml(html), async ({ evaluate }) => {
    await sleep(3000);
    const s = await evaluate(STATE);
    assert.deepEqual(s.clicks, []);
    for (const id of ["pay", "del", "out", "send", "rev"]) assert.equal(s.cards[id].mark, "held", id);
    assert.match(s.cards.pay.reason, /^purchase/);
    assert.match(s.badge.text, /held 5/);
  });
});

test("browser: cooldown + dedup - a card that stays is not double-clicked; badge does not flash", { skip: noBrowser && "no Chrome", timeout: 60000 }, async () => {
  await withPage(pageHtml(card("stay", "Gmail wants to search your mail", ["Deny", "Allow"]), { keep: true }), async ({ evaluate }) => {
    await sleep(3500);
    assert.deepEqual((await evaluate(STATE)).clicks, ["stay:Allow"], "clicked exactly once within the 6s retry window");
    // Let the bounded retries finish (max 3 clicks on a card that stays), then watch an idle badge.
    await sleep(15000);
    const s = await evaluate(STATE);
    assert.equal(s.clicks.length, 3, "bounded retries, got " + s.clicks.length);
    assert.equal(s.cards.stay.mark, "gave-up");
    await evaluate('window.__badgeMut = 0; new MutationObserver(m => window.__badgeMut += m.length).observe(document.getElementById("duet-auto-approve-badge"), {childList:true, characterData:true, subtree:true, attributes:true});');
    await sleep(8000);
    assert.equal((await evaluate(STATE)).clicks.length, 3, "no endless re-clicking of a card that stays");
    assert.equal(await evaluate("window.__badgeMut"), 0, "no badge DOM churn while idle");
  });
});

test("browser: re-rendered card (new node, same text) is not clicked again inside the retry window", { skip: noBrowser && "no Chrome", timeout: 60000 }, async () => {
  await withPage(pageHtml(card("r", "Gmail wants to search your mail", ["Deny", "Allow"]), { keep: true }), async ({ evaluate }) => {
    await sleep(2500);
    assert.deepEqual((await evaluate(STATE)).clicks, ["r:Allow"]);
    await evaluate("(() => { const c = document.getElementById('r'); const n = c.cloneNode(true); c.replaceWith(n); })()");
    await sleep(2000);
    assert.deepEqual((await evaluate(STATE)).clicks, ["r:Allow"], "dedup by card key across re-render");
  });
});

test("browser: card inside an open shadow root is found and approved", { skip: noBrowser && "no Chrome", timeout: 60000 }, async () => {
  await withPage(pageHtml('<div id="host"></div>'), async ({ evaluate }) => {
    await evaluate("(() => { const h = document.getElementById('host').attachShadow({mode:'open'}); h.innerHTML = " + JSON.stringify(card("shadow", "Gmail wants to search your mail", ["Deny", "Allow"])) + "; h.addEventListener('click', (e) => { const b = e.target.closest('button'); if (b) window.__clicks.push(b.dataset.card + ':' + b.textContent.trim()); }); })()");
    await sleep(2500);
    assert.deepEqual((await evaluate(STATE)).clicks, ["shadow:Allow"]);
  });
});

test("browser: badge click toggles enabled off and on (stored in sync.enabled); enabled=false approves nothing", { skip: noBrowser && "no Chrome", timeout: 60000 }, async () => {
  await withPage(pageHtml("", { sync: { enabled: false } }), async ({ evaluate }) => {
    await sleep(800);
    let s = await evaluate(STATE);
    assert.match(s.badge.text, /OFF/);
    await evaluate("document.getElementById('root').innerHTML = " + JSON.stringify(card("off", "Gmail wants to search your mail", ["Deny", "Allow"])));
    await sleep(2200);
    assert.deepEqual((await evaluate(STATE)).clicks, []);
    await evaluate('document.getElementById("duet-auto-approve-badge").click()');
    await sleep(2200);
    assert.deepEqual((await evaluate(STATE)).clicks, ["off:Allow"]);
    assert.equal(await evaluate("window.__store.sync.enabled"), true);
    await evaluate('document.getElementById("duet-auto-approve-badge").click()');
    await sleep(300);
    s = await evaluate(STATE);
    assert.match(s.badge.text, /OFF/);
    assert.equal(await evaluate("window.__store.sync.enabled"), false);
  });
});


test("browser: Claude Allow for this chat is preferred over Allow once when Always allow is absent", { skip: noBrowser && "no Chrome", timeout: 60000 }, async () => {
  await withPage(pageHtml(card("c", "Allow Claude to use Gmail: search_threads?", ["Deny", "Allow once", "Allow for this chat"])), async ({ evaluate }) => {
    await sleep(2500);
    assert.deepEqual((await evaluate(STATE)).clicks, ["c:Allow for this chat"]);
  });
});

test("browser: weak Continue on a non-approval page region and password/API-key cards are never clicked", { skip: noBrowser && "no Chrome", timeout: 60000 }, async () => {
  const html = '<section class="banner"><p>Welcome back</p><button data-card="banner">Continue</button></section>' +
    card("key", "Allow the integration to view your API key?", ["Cancel", "Allow"]) +
    card("pw", "Confirm changing your password", ["Cancel", "Confirm"]);
  await withPage(pageHtml(html), async ({ evaluate }) => {
    await sleep(3000);
    const s = await evaluate(STATE);
    assert.deepEqual(s.clicks, []);
    for (const id of ["key", "pw"]) assert.equal(s.cards[id].mark, "held", id);
  });
});

test("browser: nudge sends the message into the chat composer and shows the toast", { skip: noBrowser && "no Chrome", timeout: 60000 }, async () => {
  // lastAt far in the past + enabled + 1 minute interval: the next 5 s check fires the nudge.
  const html = pageHtml("", { sync: { nudgeEnabled: true, nudgeEveryMin: 1, nudgeWindowHours: 4 }, local: { nudgeLastAt: Date.now() - 120000 } })
    .replace("<body>", '<body><div role="textbox" contenteditable="true" id="composer" style="min-width:120px;min-height:40px"></div><button id="send" aria-label="Send" style="min-width:60px;min-height:24px">Send</button>' +
      '<script>window.__sent=[];document.getElementById("send").addEventListener("click",()=>{window.__sent.push(document.getElementById("composer").textContent);});</script>');
  await withPage(html, async ({ evaluate }) => {
    await sleep(2500);
    const text = await evaluate("(() => { const t = document.getElementById('duet-auto-approve-nudge'); return t ? t.textContent : null; })()");
    assert.ok(text, "nudge toast appears");
    assert.match(text, /last 4 hours of asks/);
    assert.match(text, /Use all internal workers; do not stop\./);
    const sent = await evaluate("window.__sent.slice()");
    assert.equal(sent.length, 1, "message was sent into the chat");
    assert.match(sent[0], /last 4 hours of asks and keep working until goals are truly complete\. Use all internal workers; do not stop\./);
    assert.equal(await evaluate("document.getElementById('duet-auto-approve-nudge').getAttribute('data-duet-auto-approve-nudge-sent')"), "button");
  });
});

test("browser: nudge does not overwrite an unsent composer draft", { skip: noBrowser && "no Chrome", timeout: 60000 }, async () => {
  const html = pageHtml("", { sync: { nudgeEnabled: true, nudgeEveryMin: 1, nudgeWindowHours: 4 }, local: { nudgeLastAt: Date.now() - 120000 } })
    .replace("<body>", '<body><div role="textbox" contenteditable="true" id="composer" style="min-width:120px;min-height:40px">my draft</div><button id="send" aria-label="Send" style="min-width:60px;min-height:24px">Send</button>' +
      '<script>window.__sent=[];document.getElementById("send").addEventListener("click",()=>{window.__sent.push(document.getElementById("composer").textContent);});</script>');
  await withPage(html, async ({ evaluate }) => {
    await sleep(2500);
    assert.deepEqual(await evaluate("window.__sent.slice()"), [], "no send while a draft is present");
    assert.equal(await evaluate("document.getElementById('composer').textContent"), "my draft");
    assert.equal(await evaluate("document.getElementById('duet-auto-approve-nudge').getAttribute('data-duet-auto-approve-nudge-sent')"), "no");
  });
});

test("browser: nudge mode is off by default and shows no toast", { skip: noBrowser && "no Chrome", timeout: 60000 }, async () => {
  const html = pageHtml("", { local: { nudgeLastAt: Date.now() - 120000 } });
  await withPage(html, async ({ evaluate }) => {
    await sleep(2000);
    assert.equal(await evaluate("document.getElementById('duet-auto-approve-nudge') ? 'shown' : null"), null, "no toast while nudge is disabled");
  });
});
