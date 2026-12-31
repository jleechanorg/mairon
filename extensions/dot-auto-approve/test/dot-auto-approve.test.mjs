// Tests for Dot Auto-Approve 1.1.0.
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

test("manifest is MV3 v1.1.0 for chatgpt.com/dots and chat.openai.com/dots with storage + popup", () => {
  assert.equal(manifest.manifest_version, 3);
  assert.equal(manifest.version, "1.1.0");
  assert.ok(manifest.permissions.includes("storage"));
  assert.equal(manifest.action.default_popup, "popup.html");
  assert.equal(manifest.content_scripts.length, 1);
  assert.deepEqual(manifest.content_scripts[0].matches, [
    "https://chatgpt.com/dots",
    "https://chatgpt.com/dots/*",
    "https://chat.openai.com/dots",
    "https://chat.openai.com/dots/*",
  ]);
  assert.deepEqual(manifest.content_scripts[0].js, ["payment-hold.js", "approval-runtime.js", "shared.js", "nudge.js", "content.js"]);
  for (const f of ["payment-hold.js", "approval-runtime.js", "shared.js", "nudge.js", "content.js", "popup.html", "popup.js", "README.md"]) assert.ok(fs.existsSync(path.join(ROOT, f)), f);
});

test("runtime URL scope allows /dots and /dots/<id> only, blocking normal /c/ chats", () => {
  assert.equal(typeof D.isAllowedUrl, "function");
  for (const ok of [
    "https://chatgpt.com/dots",
    "https://chatgpt.com/dots/home",
    "https://chatgpt.com/dots/9b5e5c21-4532-4e6d-8d04-b2d0e61ba5f0~6abe7d57e1b4819db64de097b516f1c6",
    "https://chat.openai.com/dots/home?tab=1",
  ]) assert.equal(D.isAllowedUrl(ok), true, ok);
  for (const bad of [
    "https://chatgpt.com/",
    "https://chatgpt.com/c/6b2986fc-5c4c-83e8-bab1-b57b84c81378",
    "https://chatgpt.com/settings/billing",
    "https://chatgpt.com/dots2",
    "https://evil.example/dots/home",
  ]) assert.equal(D.isAllowedUrl(bad), false, bad);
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
  for (const f of ["payment-hold.js", "approval-runtime.js", "shared.js", "nudge.js", "content.js", "popup.js"]) assert.doesNotThrow(() => new vm.Script(read(f), { filename: f }));
  const all = ["manifest.json", "payment-hold.js", "approval-runtime.js", "shared.js", "nudge.js", "content.js", "popup.js", "popup.html", "README.md"].map(read).join("\n");
  assert.ok(!/@gmail\.com|@worldarchitect|tail5eb762|jeffreys-macbook|jleechan/i.test(all), "must stay generic");
  assert.ok(!/"key"\s*:/.test(read("manifest.json")), "no copied extension key");
});

test("popup.html loads shared.js and popup.js with valid closing script tags", () => {
  const html = read("popup.html");
  assert.ok(!html.includes("<\\/script>"), "popup.html must not contain escaped closing script tags");
  for (const src of ["payment-hold.js", "approval-runtime.js", "shared.js", "nudge.js", "popup.js"]) assert.ok(html.includes('<script src="' + src + '"><\/script>'), "popup.html must load " + src);
  for (const id of ["enabled", "preferAlways", "cooldownMs", "status", "nudgeEnabled", "nudgeEveryMin", "nudgeWindowHours", "nudgeSendNow", "nudgeSendStatus", "nudgeSentCount"]) assert.ok(html.includes('id="' + id + '"'), id);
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

test("only payment cards are held; delete, sign out, revoke, external send and destructive commands are approved", () => {
  for (const [name, text] of Object.entries({
    purchase: "Confirm your purchase of 1,000 credits",
    payment: "Confirm payment of $20 for this order",
    billing: "Approve billing change for your subscription",
    subscribe: "Confirm and subscribe to Plus",
  })) {
    const r = pick(text, ["Cancel", "Confirm"]);
    assert.ok(r && String(r).startsWith("hold:payment"), name + " should be held as payment, got " + r);
  }
  for (const [name, text] of Object.entries({
    delete: "Confirm: delete this conversation?",
    remove: "Allow the connector to remove the file?",
    erase: "Approve erase of workspace data",
    reset: "Confirm reset of all settings",
    signout: "Confirm sign out of ChatGPT?",
    logout: "Do you want to log out?",
    revoke: "Allow revoking the GitHub token?",
    disconnect: "Confirm disconnect Google Drive",
    send: "Gmail wants to send an email to alex@example.com",
    publish: "Allow publishing this page?",
    post: "X wants to post this tweet",
    dm: "Allow sending a direct message",
    rmrf: "Run command rm -rf ~/projects ?",
    forcepush: "Allow git push --force origin main?",
  })) {
    const r = pick(text, ["Cancel", "Confirm"]);
    assert.ok(r && !String(r).startsWith("hold:"), name + " should now be approved, got " + r);
  }
  // A git "clean checkout of main" snippet is not a purchase, and a bare "proceed to checkout" is no longer held either.
  const snippet = "Allow Muse to push the fixes. Deploy: from a clean checkout of main; verify head first.";
  assert.equal(pick(snippet, ["Cancel", "Confirm"]), "Confirm");
  assert.equal(pick("Proceed to checkout", ["Cancel", "Confirm"]), "Confirm");
  assert.equal(pick("Review this request for approval", ["Cancel", "Delete and continue"]), null);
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

async function withPage(html, fn, pageUrl = "https://chatgpt.com/dots/home") {
  const profile = fs.mkdtempSync(path.join(process.env.OUTPUT_ROOT || os.tmpdir(), "daa-chrome-"));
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
    const send = (method, params = {}) => new Promise((res) => { const id = ++seq; pending.set(id, res); ws.send(JSON.stringify({ id, method, params })); });
    let loaded = null;
    ws.onmessage = (e) => {
      const m = JSON.parse(e.data);
      if (m.method === "Fetch.requestPaused") {
        const reqId = m.params.requestId;
        if (m.params.request.url === pageUrl) {
          send("Fetch.fulfillRequest", {
            requestId: reqId,
            responseCode: 200,
            responseHeaders: [{ name: "Content-Type", value: "text/html; charset=utf-8" }],
            body: Buffer.from(html, "utf8").toString("base64"),
          });
        } else {
          send("Fetch.failRequest", { requestId: reqId, errorReason: "BlockedByClient" });
        }
        return;
      }
      if (m.method === "Page.loadEventFired" && loaded) { loaded(); loaded = null; return; }
      if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
    };
    const evaluate = async (expression) => {
      const r = await send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
      if (r.result && r.result.exceptionDetails) throw new Error("page error: " + JSON.stringify(r.result.exceptionDetails));
      return r.result.result.value;
    };
    await send("Page.enable");
    await send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });
    const loadPromise = new Promise((res) => { loaded = res; });
    await send("Page.navigate", { url: pageUrl });
    await Promise.race([loadPromise, sleep(5000)]);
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
  const scripts = ["payment-hold.js", "approval-runtime.js", "shared.js", "nudge.js", "content.js"].map((f) => "<script>" + read(f).replace(/<\/script/gi, "<\\/script") + "<\/script>").join("\n");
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
const STATE = '(() => { const b = document.getElementById("dot-auto-approve-badge"); const cards = {}; for (const c of document.querySelectorAll(".card")) cards[c.id] = { mark: c.getAttribute("data-dot-auto-approve"), reason: c.getAttribute("data-dot-auto-approve-reason") }; return { clicks: window.__clicks.slice(), cards, badge: b ? { text: b.textContent, bg: b.style.backgroundColor } : null, approvals: window.__store.local.daaApprovals }; })()';

test("browser: approves connector/tool cards and prefers Always allow", { skip: noBrowser && "no Chrome", timeout: 60000 }, async () => {
  const html = card("a", "Gmail wants to search your mail", ["Deny", "Allow"]) +
    card("b", "Google Drive wants to read a file", ["Deny", "Allow once", "Always allow"]) +
    card("c", "GitHub is asking for permission to read issues", ["Cancel", "Confirm"], "");
  await withPage(pageHtml(html), async ({ evaluate }) => {
    await sleep(7000);
    const s = await evaluate(STATE);
    assert.deepEqual(s.clicks.slice().sort(), ["a:Allow", "b:Always allow", "c:Confirm"]);
    assert.match(s.badge.text, /^Dot auto-approve: ON · 3 · nudges: 0$/);
    assert.equal(s.approvals, 3);
  });
});

test("browser: preferAlways=false clicks Allow once", { skip: noBrowser && "no Chrome", timeout: 60000 }, async () => {
  await withPage(pageHtml(card("b", "Google Drive wants to read a file", ["Deny", "Allow once", "Always allow"]), { sync: { preferAlways: false } }), async ({ evaluate }) => {
    await sleep(2500);
    assert.deepEqual((await evaluate(STATE)).clicks, ["b:Allow once"]);
  });
});

test("browser: only payment cards are held; other cards are clicked; normal page buttons untouched", { skip: noBrowser && "no Chrome", timeout: 60000 }, async () => {
  const html = card("pay", "Confirm your purchase of credits", ["Cancel", "Confirm"]) +
    card("del", "Delete this chat permanently?", ["Cancel", "Confirm"]) +
    card("out", "Are you sure you want to sign out?", ["Cancel", "Confirm"]) +
    card("send", "Gmail wants to send an email to the team", ["Deny", "Allow"]) +
    card("rev", "Disconnect Google Drive?", ["Cancel", "Confirm"]) +
    '<div class="composer"><button data-card="page">Send</button><button data-card="page">Continue</button></div>';
  await withPage(pageHtml(html), async ({ evaluate }) => {
    await sleep(8000);
    const s = await evaluate(STATE);
    assert.equal(s.cards.pay.mark, "held");
    assert.match(s.cards.pay.reason, /^payment/);
    assert.deepEqual(s.clicks.slice().sort(), ["del:Confirm", "out:Confirm", "rev:Confirm", "send:Allow"]);
    assert.match(s.badge.text, /held 2/);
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
    await evaluate('window.__badgeMut = 0; new MutationObserver(m => window.__badgeMut += m.length).observe(document.getElementById("dot-auto-approve-badge"), {childList:true, characterData:true, subtree:true, attributes:true});');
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
    await evaluate('document.getElementById("dot-auto-approve-badge").click()');
    await sleep(2200);
    assert.deepEqual((await evaluate(STATE)).clicks, ["off:Allow"]);
    assert.equal(await evaluate("window.__store.sync.enabled"), true);
    await evaluate('document.getElementById("dot-auto-approve-badge").click()');
    await sleep(300);
    s = await evaluate(STATE);
    assert.match(s.badge.text, /OFF/);
    assert.equal(await evaluate("window.__store.sync.enabled"), false);
  });
});

test("browser: nudge sends the message into the chat composer with no toast", { skip: noBrowser && "no Chrome", timeout: 60000 }, async () => {
  // lastAt far in the past + enabled + 1 minute interval: the next 5 s check fires the nudge.
  const staleAt = Date.now() - 120000;
  const html = pageHtml("", { sync: { nudgeEnabled: true, nudgeEveryMin: 1, nudgeWindowHours: 4, nudgeAssignments: { "https://chatgpt.com/dots/home": "Pinned" } }, local: { nudgeLastAt: staleAt, nudgeLastAtByKey: { "https://chatgpt.com/dots/home": staleAt } } })
    .replace("<body>", '<body><div role="textbox" contenteditable="true" id="composer" style="min-width:120px;min-height:40px"></div><button id="send" aria-label="Send" style="min-width:60px;min-height:24px">Send</button>' +
      '<script>window.__sent=[];document.getElementById("send").addEventListener("click",()=>{const c=document.getElementById("composer");window.__sent.push(c.textContent);c.textContent="";});</script>');
  await withPage(html, async ({ evaluate }) => {
    await sleep(2500);
    const toast = await evaluate("document.getElementById('dot-auto-approve-nudge') ? 'shown' : null");
    assert.equal(toast, null, "no toast element rendered");
    const sent = await evaluate("window.__sent.slice()");
    assert.equal(sent.length, 1, "message was sent into the chat");
    assert.equal(sent[0], "Review the asks from the last 4 hours and continue your current authorized work. Respect active holds and existing ownership. If blocked, report the blocker. If finished, report the result and check the current queue.");
    assert.equal(await evaluate("window.__store.local.nudgeSentCount"), 1, "sent counter incremented");

  });
});

test("browser: nudge does not overwrite an unsent composer draft", { skip: noBrowser && "no Chrome", timeout: 60000 }, async () => {
  const html = pageHtml("", { sync: { nudgeEnabled: true, nudgeEveryMin: 1, nudgeWindowHours: 4, nudgeAssignments: { "https://chatgpt.com/dots/home": "Pinned" } }, local: { nudgeLastAt: Date.now() - 120000 } })
    .replace("<body>", '<body><div role="textbox" contenteditable="true" id="composer" style="min-width:120px;min-height:40px">my draft</div><button id="send" aria-label="Send" style="min-width:60px;min-height:24px">Send</button>' +
      '<script>window.__sent=[];document.getElementById("send").addEventListener("click",()=>{const c=document.getElementById("composer");window.__sent.push(c.textContent);c.textContent="";});</script>');
  await withPage(html, async ({ evaluate }) => {
    await sleep(2500);
    assert.deepEqual(await evaluate("window.__sent.slice()"), [], "no send while a draft is present");
    assert.equal(await evaluate("document.getElementById('composer').textContent"), "my draft");
    assert.equal(await evaluate("window.__store.local.nudgeSentCount || 0"), 0, "counter stays 0 when skipped due to draft");

  });
});

test("browser: nudge mode is off by default and sends nothing", { skip: noBrowser && "no Chrome", timeout: 60000 }, async () => {
  const html = pageHtml("", { local: { nudgeLastAt: Date.now() - 120000 } });
  await withPage(html, async ({ evaluate }) => {
    await sleep(2000);
    assert.equal(await evaluate("document.getElementById('dot-auto-approve-nudge') ? 'shown' : null"), null, "no nudge element while disabled");
    assert.deepEqual(await evaluate("window.__sent ? window.__sent.slice() : []"), []);
  });
});

test("browser: nudge inserts into ProseMirror composer and clicks Send once enabled after input", { skip: noBrowser && "no Chrome", timeout: 60000 }, async () => {
  const staleAt = Date.now() - 120000;
  const html = pageHtml("", { sync: { nudgeEnabled: true, nudgeEveryMin: 1, nudgeWindowHours: 4, nudgeAssignments: { "https://chatgpt.com/dots/home": "Pinned" } }, local: { nudgeLastAt: staleAt, nudgeLastAtByKey: { "https://chatgpt.com/dots/home": staleAt } } })
    .replace("<body>", '<body><div class="ProseMirror" role="textbox" contenteditable="true" id="composer" style="min-width:120px;min-height:40px"><p><br class="ProseMirror-trailingBreak"></p></div><button id="send" type="button" aria-label="Send" aria-disabled="true" disabled style="min-width:60px;min-height:24px">Send</button>' +
      '<script>window.__sent=[];window.__events=[];' +
      'const __c=document.getElementById("composer"),__b=document.getElementById("send");' +
      'for(const t of ["beforeinput","input","change"])__c.addEventListener(t,()=>{window.__events.push(t);if(t==="input"&&(__c.innerText||__c.textContent).trim().length>0){setTimeout(()=>{__b.disabled=false;__b.removeAttribute("aria-disabled");},150);}});' +
      '__b.addEventListener("click",()=>{window.__sent.push((__c.innerText||__c.textContent).trim());__c.innerHTML="<p><br class=\\"ProseMirror-trailingBreak\\"></p>";__b.disabled=true;__b.setAttribute("aria-disabled","true");});' +
      '</script>');
  await withPage(html, async ({ evaluate }) => {
    await sleep(3000);
    const sent = await evaluate("window.__sent.slice()");
    assert.equal(sent.length, 1, "message sent into ProseMirror composer");
    assert.equal(sent[0], "Review the asks from the last 4 hours and continue your current authorized work. Respect active holds and existing ownership. If blocked, report the blocker. If finished, report the result and check the current queue.");
    assert.equal(await evaluate("window.__store.local.nudgeSentCount"), 1, "sent counter incremented");
    assert.equal(await evaluate("(document.getElementById('composer').innerText || '').trim()"), "", "composer cleared after send");
  });
});

test("browser: nudge falls back when execCommand returns true without populating ProseMirror", { skip: noBrowser && "no Chrome", timeout: 60000 }, async () => {
  const staleAt = Date.now() - 120000;
  const html = pageHtml("", { sync: { nudgeEnabled: true, nudgeEveryMin: 1, nudgeWindowHours: 4, nudgeAssignments: { "https://chatgpt.com/dots/home": "Pinned" } }, local: { nudgeLastAt: staleAt, nudgeLastAtByKey: { "https://chatgpt.com/dots/home": staleAt } } })
    .replace("<body>", '<body><div class="ProseMirror" role="textbox" contenteditable="true" id="composer" style="min-width:120px;min-height:40px"><p><br class="ProseMirror-trailingBreak"></p></div><button id="send" type="button" aria-label="Send" aria-disabled="true" disabled style="min-width:60px;min-height:24px">Send</button>' +
      '<script>window.__sent=[];window.__events=[];window.__execCalls=0;' +
      'document.execCommand=()=>{window.__execCalls++;return true;};' +
      'const __c=document.getElementById("composer"),__b=document.getElementById("send");' +
      'for(const t of ["beforeinput","input","change"])__c.addEventListener(t,()=>{window.__events.push(t);if(t==="input"&&(__c.innerText||__c.textContent).trim().length>0){setTimeout(()=>{__b.disabled=false;__b.removeAttribute("aria-disabled");},150);}});' +
      '__b.addEventListener("click",()=>{window.__sent.push((__c.innerText||__c.textContent).trim());__c.innerHTML="<p><br class=\\"ProseMirror-trailingBreak\\"></p>";__b.disabled=true;__b.setAttribute("aria-disabled","true");});' +
      '</script>');
  await withPage(html, async ({ evaluate }) => {
    await sleep(3000);
    const s = await evaluate("({ sent: window.__sent.slice(), events: window.__events.slice(), execCalls: window.__execCalls, count: window.__store.local.nudgeSentCount })");
    assert.ok(s.execCalls >= 1, "execCommand attempted");
    assert.ok(s.events.includes("beforeinput") && s.events.includes("input") && s.events.includes("change"), "fallback dispatched beforeinput, input, change: " + JSON.stringify(s.events));
    assert.equal(s.sent.length, 1, "message sent via ProseMirror fallback");
    assert.equal(s.sent[0], "Review the asks from the last 4 hours and continue your current authorized work. Respect active holds and existing ownership. If blocked, report the blocker. If finished, report the result and check the current queue.");
    assert.equal(s.count, 1, "sent counter incremented");
  });
});

test("browser: normal /c/123 ChatGPT page is ignored (no auto-approve, no badge, no nudge)", { skip: noBrowser && "no Chrome", timeout: 60000 }, async () => {
  const staleAt = Date.now() - 120000;
  const html = pageHtml(card("c1", "Gmail wants to search your mail", ["Deny", "Allow"]), { sync: { nudgeEnabled: true, nudgeEveryMin: 1, nudgeWindowHours: 4, nudgeAssignments: { "https://chatgpt.com/dots/home": "Pinned" } }, local: { nudgeLastAt: staleAt, nudgeLastAtByKey: { "https://chatgpt.com/c/123": staleAt } } })
    .replace("<body>", '<body><div role="textbox" contenteditable="true" id="composer" style="min-width:120px;min-height:40px"></div><button id="send" aria-label="Send" style="min-width:60px;min-height:24px">Send</button>' +
      '<script>window.__sent=[];document.getElementById("send").addEventListener("click",()=>{const c=document.getElementById("composer");window.__sent.push(c.textContent);c.textContent="";});</script>');
  await withPage(html, async ({ evaluate }) => {
    await sleep(2500);
    const s = await evaluate(STATE);
    assert.deepEqual(s.clicks, [], "must not auto-approve on /c/123");
    assert.equal(s.badge, null, "must not render badge on /c/123");
    assert.deepEqual(await evaluate("window.__sent.slice()"), [], "must not nudge on /c/123");
  }, "https://chatgpt.com/c/123");
});
