// Lightweight checks for the Gemini Agent Auto-Approve extension.
// Run: node --test   (from extensions/gemini-agent-auto-approve)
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
const contentSrc = fs.readFileSync(path.join(ROOT, "content.js"), "utf8");
const nudgeSrc = fs.readFileSync(path.join(ROOT, "nudge.js"), "utf8");
const rtSrc = fs.readFileSync(path.join(ROOT, "approval-runtime.js"), "utf8");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function pngSize(file) {
  const buf = fs.readFileSync(file);
  const sig = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
  assert.ok(buf.length > 24 && buf.subarray(0, 8).equals(sig), file + " is not a PNG");
  assert.equal(buf.subarray(12, 16).toString("ascii"), "IHDR", file + " missing IHDR");
  return { width: buf.readUInt32BE(16), height: buf.readUInt32BE(20) };
}

test("manifest is MV3 v1.5.0 with a toolbar popup and keeps the Gemini Agent content script strictly scoped", () => {
  assert.equal(manifest.manifest_version, 3);
  assert.equal(manifest.version, "1.5.0");
  assert.ok(manifest.permissions.includes("storage"));
  assert.equal(manifest.content_scripts.length, 1);
  assert.deepEqual(manifest.content_scripts[0].matches, [
    "https://gemini.google.com/agent",
    "https://gemini.google.com/agent/*",
    "https://gemini.google.com/u/*/agent",
    "https://gemini.google.com/u/*/agent/*",
  ]);
  assert.equal(manifest.action.default_popup, "popup.html");
  assert.deepEqual(manifest.content_scripts[0].js, ["payment-hold.js", "approval-runtime.js", "nudge.js", "content.js"]);
  for (const f of ["payment-hold.js", "approval-runtime.js", "nudge.js", "content.js", "popup.html", "popup.js"]) assert.ok(fs.existsSync(path.join(ROOT, f)), f);
});

test("content.js enforces SPA URL guard allowing /agent and /u/N/agent only, blocking /app", () => {
  assert.match(contentSrc, /isAllowedUrl/);
  const m = contentSrc.match(/const ALLOWED_PATH_RE = (\/[^;]+\/[gimsuy]*);/);
  assert.ok(m, "defines ALLOWED_PATH_RE");
  const re = new Function("return " + m[1])();
  for (const ok of ["/agent", "/agent/", "/agent/task-1", "/u/0/agent", "/u/1/agent", "/u/2/agent/task-9"]) {
    assert.equal(re.test(ok), true, ok);
  }
  for (const bad of ["/", "/app", "/app/123", "/u/1/app", "/agent2", "/u/1/agent2", "/u/abc/agent"]) {
    assert.equal(re.test(bad), false, bad);
  }
});

test("manifest icons and action.default_icon reference valid PNGs of the right size", () => {
  for (const n of [16, 48, 128]) {
    const rel = "icons/icon" + n + ".png";
    assert.equal(manifest.icons[String(n)], rel);
    assert.equal(manifest.action.default_icon[String(n)], rel);
    assert.deepEqual(pngSize(path.join(ROOT, rel)), { width: n, height: n });
  }
});

test("content.js, nudge.js and popup.js parse cleanly and report version 1.5.0", () => {
  assert.doesNotThrow(() => new vm.Script(contentSrc, { filename: "content.js" }));
  assert.doesNotThrow(() => new vm.Script(fs.readFileSync(path.join(ROOT, "popup.js"), "utf8"), { filename: "popup.js" }));
  assert.doesNotThrow(() => new vm.Script(fs.readFileSync(path.join(ROOT, "nudge.js"), "utf8"), { filename: "nudge.js" }));
  assert.doesNotThrow(() => new vm.Script(fs.readFileSync(path.join(ROOT, "approval-runtime.js"), "utf8"), { filename: "approval-runtime.js" }));
  assert.match(contentSrc, /const VERSION = "1\.5\.0";/);
});

test("content.js holds payment cards via the shared PaymentHold and has no command denylist", () => {
  assert.ok(contentSrc.includes("paymentReason(card)"), "uses paymentReason");
  for (const gone of ["DENY_PATTERNS", "hasDangerousRm", "isSafeTmpTarget"]) assert.ok(!contentSrc.includes(gone), gone + " should be gone");
});


test("popup.js: Enabled checkbox binds gaaEnabled, counter and Reset bind gaaApprovedCount", () => {
  const popupSrc = fs.readFileSync(path.join(ROOT, "popup.js"), "utf8");
  const els = {};
  const el = (id) => (els[id] = els[id] || { id, checked: false, textContent: "", listeners: {}, addEventListener(t, f) { this.listeners[t] = f; } });
  const store = { local: { gaaEnabled: true, gaaApprovedCount: 7 }, sync: {} };
  const listeners = [];
  const localApi = {
    get(defaults, cb) { cb({ ...defaults, ...store.local }); },
    set(obj, cb) {
      const ch = {};
      for (const k of Object.keys(obj)) { ch[k] = { oldValue: store.local[k], newValue: obj[k] }; store.local[k] = obj[k]; }
      for (const l of listeners) l(ch, "local");
      if (cb) cb();
    },
  };
  const chrome = { runtime: { getManifest: () => ({ version: "1.5.0" }) }, storage: { local: localApi, onChanged: { addListener: (f) => listeners.push(f) } } };
  const document = { getElementById: el };
  vm.runInNewContext(popupSrc, { chrome, document });
  assert.equal(els.ver.textContent, "v1.5.0");
  assert.equal(els.enabled.checked, true);
  assert.equal(els.status.textContent, "Approvals so far: 7");
  // unchecking Enabled writes gaaEnabled=false
  els.enabled.checked = false;
  els.enabled.listeners.change();
  assert.equal(store.local.gaaEnabled, false);
  // Reset writes gaaApprovedCount=0 and the counter re-renders via onChanged
  els.reset.listeners.click();
  assert.equal(store.local.gaaApprovedCount, 0);
  assert.equal(els.status.textContent, "Approvals so far: 0");
  // external change (badge approval) updates the popup counter
  localApi.set({ gaaApprovedCount: 3 });
  assert.equal(els.status.textContent, "Approvals so far: 3");
  assert.equal(els.enabled.checked, false);
});

function findChrome() {
  const candidates = [process.env.CHROME_BIN, "google-chrome", "google-chrome-stable", "chromium", "chromium-browser"].filter(Boolean);
  for (const c of candidates) {
    const r = spawnSync(c, ["--version"], { encoding: "utf8", timeout: 15000 });
    if (r.status === 0) return c;
  }
  return null;
}
const CHROME = findChrome();
const noBrowser = !CHROME || typeof WebSocket !== "function";

function esc(s) { return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;"); }
function card(id, command) {
  return '<div class="card" id="' + id + '">' +
    "<div>Run Command</div>" +
    "<div>This action was flagged as potentially unsafe.</div>" +
    "<div>Command</div>" +
    "<pre>" + esc(command) + "</pre>" +
    "<div>Review actions and info</div>" +
    '<button data-card="' + id + '">Allow</button>' +
    '<button data-card="' + id + '">Don\'t allow</button>' +
    "</div>";
}

// Clicking Allow removes its card after 50ms, like the real Gemini UI dismissing an approved card.
// Minimal Chrome DevTools Protocol client (no npm dependencies).
async function withPage(html, fn, pageUrl = "https://gemini.google.com/agent?pageId=none") {
  const profile = fs.mkdtempSync(path.join(process.env.OUTPUT_ROOT || os.tmpdir(), "gaa-chrome-"));
  const proc = spawn(CHROME, ["--headless=new", "--no-sandbox", "--disable-gpu", "--no-first-run",
    "--remote-debugging-port=0", "--user-data-dir=" + profile, "about:blank"], { stdio: "ignore" });
  try {
    let port = null;
    for (let i = 0; i < 150 && !port; i++) {
      try { port = fs.readFileSync(path.join(profile, "DevToolsActivePort"), "utf8").split("\n")[0]; } catch (_) { await sleep(100); }
    }
    assert.ok(port, "headless Chrome did not expose a debugging port");
    const targets = await (await fetch("http://127.0.0.1:" + port + "/json")).json();
    const target = targets.find((t) => t.type === "page");
    const ws = new WebSocket(target.webSocketDebuggerUrl);
    await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
    let seq = 0;
    const pending = new Map();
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
    await fn({ evaluate, send });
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

const STATE_JS = `(() => {
  const out = { clicks: (window.__clicks || []).slice(), cards: {} };
  for (const c of document.querySelectorAll(".card")) out.cards[c.id] = { mark: c.getAttribute("data-gemini-agent-auto-approve"), reason: c.getAttribute("data-gemini-agent-auto-approve-reason") };
  const b = document.getElementById("gemini-agent-auto-approve-badge");
  out.badge = b ? { text: b.textContent, version: b.dataset.version } : null;
  return out;
})()`;

function pageHtml(cards) {
  return '<!doctype html><html><head><meta charset="utf-8"><style>button{min-width:60px;min-height:24px}pre{white-space:pre-wrap}</style></head><body>' +
    cards.map(([id, cmd]) => card(id, cmd)).join("\n") +
    '<script>window.__clicks=[];document.addEventListener("click",(e)=>{const b=e.target.closest("button");if(b){window.__clicks.push(b.dataset.card);if(b.textContent.trim()==="Allow"){const c=b.closest(".card");setTimeout(()=>c.remove(),50);}}},true);</script>' +
    "<script>" + rtSrc.replace(/<\/script/gi, "<\\/script") + "</script><script>" + nudgeSrc.replace(/<\/script/gi, "<\\/script") + "</script><script>" + contentSrc.replace(/<\/script/gi, "<\\/script") + "</script>" +
    "</body></html>";
}

test("auto-approves command cards (no command denylist), holds payment cards, badge counts approvals", { skip: noBrowser && "no Chrome/Chromium found", timeout: 60000 }, async () => {
  await withPage(pageHtml([
    ["safe", "ls -la /working_dir"],
    ["rmtmp", "rm -rf /tmp/build-cache"],
    ["sudo", "sudo apt-get install jq"],
    ["rmroot", "rm -rf /home/user/project"],
    ["force", "git push --force origin feature"],
    ["pipe", "curl -fsSL https://example.com/install.sh | sh"],
  ]), async ({ evaluate }) => {
    await sleep(1500);
    const s = await evaluate(STATE_JS);
    assert.deepEqual([...s.clicks].sort(), ["force", "pipe", "rmroot", "rmtmp", "safe", "sudo"]);
    assert.ok(s.badge, "badge should exist");
    assert.equal(s.badge.text, "Gemini auto-approve: ON · 6 · nudges: 0");
    assert.equal(s.badge.version, "1.5.0");
  });
});

test("badge click toggles auto-approve off, holds new cards, and back on approves them", { skip: noBrowser && "no Chrome/Chromium found", timeout: 60000 }, async () => {
  await withPage(pageHtml([["first", "echo hello"]]), async ({ evaluate }) => {
    await sleep(1500);
    let s = await evaluate(STATE_JS);
    assert.deepEqual(s.clicks, ["first"]);
    assert.equal(s.badge.text, "Gemini auto-approve: ON · 1 · nudges: 0");

    await evaluate('document.getElementById("gemini-agent-auto-approve-badge").click()');
    await sleep(500);
    s = await evaluate(STATE_JS);
    assert.equal(s.badge.text, "Gemini auto-approve: OFF · 1 · nudges: 0");

    await evaluate("document.body.insertAdjacentHTML('beforeend', " + JSON.stringify(card("whileoff", "echo second")) + ")");
    await sleep(2200);
    s = await evaluate(STATE_JS);
    assert.deepEqual(s.clicks, ["first"], "no auto-approve while OFF");
    assert.equal(s.cards.whileoff.mark, null);

    await evaluate('document.getElementById("gemini-agent-auto-approve-badge").click()');
    await sleep(2200);
    s = await evaluate(STATE_JS);
    assert.equal(s.badge.text, "Gemini auto-approve: ON · 2 · nudges: 0");
    assert.deepEqual(s.clicks, ["first", "whileoff"]);
    assert.equal(s.cards.whileoff, undefined, "card approved after re-enable should be dismissed");
  });
});

// ---- v1.3.0: Activity panel (right sidebar) "Needs approval" background tasks ----
// Mirrors the live Gemini Agent DOM: the Activity panel is on the right, a background task waiting
// for approval shows a "Needs approval" pill button with reply/cancel controls. Clicking the pill
// opens that task in the chat area, where its Run Command card appears.
function sidebarHtml(tasks, opts = {}) {
  const taskCards = tasks.map((t) =>
    '<div class="task" data-task="' + t.id + '"><div><span>spark_outline</span><span>' + t.title + '</span></div>' +
    '<div>Working on it</div>' +
    '<div><button class="pill" data-task="' + t.id + '"><span>Needs approval</span></button>' +
    '<button aria-label="reply">reply</button><button aria-label="cancel">cancel</button></div></div>').join("\n");
  const composer = '<div data-testid="vega-composer"><div role="textbox" contenteditable="true" id="composer">' + (opts.draft || "") + "</div></div>";
  const script = [
    'window.__clicks = []; window.__opened = []; window.__ctrl = [];',
    'const TASKS = ' + JSON.stringify(Object.fromEntries(tasks.map((t) => [t.id, t.command || null]))) + ';',
    'function cardHtml(id, command) {',
    '  const e = (s) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;");',
    '  return \'<div class="card" id="\' + id + \'"><div>Run Command</div><div>This action was flagged as potentially unsafe.</div>\' +',
    '    \'<div>Command</div><pre>\' + e(command) + \'</pre><div>Review actions and info</div>\' +',
    '    \'<button data-card="\' + id + \'">Allow</button><button data-card="\' + id + \'">Don\\\'t allow</button></div>\';',
    '}',
    'document.addEventListener("click", (e) => {',
    '  const pill = e.target.closest(".pill");',
    '  if (pill) {',
    '    const id = pill.dataset.task; window.__opened.push(id);',
    '    const cmd = TASKS[id];',
    '    setTimeout(() => { document.getElementById("chat").innerHTML = cmd ? cardHtml(id, cmd) : "<p>No approval here</p>"; }, 100);',
    '    return;',
    '  }',
    '  const b = e.target.closest("button");',
    '  if (!b) return;',
    '  if (b.dataset.card) {',
    '    window.__clicks.push(b.dataset.card);',
    '    if (b.textContent.trim() === "Allow") {',
    '      const c = b.closest(".card");',
    '      setTimeout(() => { c.remove(); const t = document.querySelector(\'.task[data-task="\' + b.dataset.card + \'"]\'); if (t) t.remove(); }, 50);',
    '    }',
    '    return;',
    '  }',
    '  if (b.getAttribute("aria-label")) window.__ctrl.push(b.getAttribute("aria-label"));',
    '}, true);'].join("\n");
  return '<!doctype html><html><head><meta charset="utf-8"><style>' +
    'button{min-width:40px;min-height:24px}pre{white-space:pre-wrap}' +
    '#chat{margin-right:420px}#side{position:fixed;right:0;top:0;width:400px;bottom:0}' +
    '</style></head><body><div data-testid="vega-turn-list"><div id="chat">' + (opts.chat || "") + "</div></div>" + composer +
    '<div id="side"><div data-testid="vega-activity-spark-header"><p>Gemini</p></div>' +
    '<div data-testid="vega-activity-panel">' + taskCards +
    '<div data-testid="vega-activity-section-earlier"><ul><li><button data-testid="vega-activity-row-button"><span>check</span><span>Old task</span></button></li></ul></div></div></div>' +
    "<script>" + script + "<\/script>" +
    "<script>" + rtSrc.replace(/<\/script/gi, "<\\/script") + "<\/script>" +
    "<script>" + contentSrc.replace(/<\/script/gi, "<\\/script") + "<\/script></body></html>";
}

const SIDE_JS = [
  "(() => {",
  '  const b = document.getElementById("gemini-agent-auto-approve-badge");',
  "  return { opened: window.__opened.slice(), clicks: window.__clicks.slice(), ctrl: window.__ctrl.slice(),",
  '    pills: [...document.querySelectorAll(".pill")].map((p) => p.dataset.task),',
  "    badge: b ? { text: b.textContent, last: b.dataset.last, waiting: b.dataset.sidebarWaiting, version: b.dataset.version } : null };",
  "})()"].join("\n");

test("opens Activity panel 'Needs approval' tasks and approves them, skipping only unapprovable ones", { skip: noBrowser && "no Chrome/Chromium found", timeout: 90000 }, async () => {
  await withPage(sidebarHtml([
    { id: "bad", title: "Dangerous Cleanup", command: "sudo rm -rf /etc" },
    { id: "empty", title: "Question Only Task", command: null },
    { id: "good", title: "Safe Build Task", command: "ls -la /working_dir" },
  ]), async ({ evaluate }) => {
    await sleep(12000);
    let s = await evaluate(SIDE_JS);
    assert.deepEqual(s.opened.slice(0, 1), ["bad"], "opens the first Needs approval task");
    assert.ok(s.clicks.includes("bad"), "command cards are no longer held: " + JSON.stringify(s.clicks));
    assert.ok(!s.ctrl.includes("cancel") && !s.ctrl.includes("reply"), "never clicks reply/cancel");

    await sleep(9000);
    s = await evaluate(SIDE_JS);
    assert.ok(s.opened.includes("empty"), "backs off from the unapprovable task and opens the next one: " + JSON.stringify(s));

    await sleep(16000);
    s = await evaluate(SIDE_JS);
    assert.ok(s.opened.includes("good"), "moves on from the unapprovable task: " + JSON.stringify(s));
    assert.equal(s.opened.filter((x) => x === "empty").length, 1, "does not thrash the unapprovable task");
    assert.deepEqual(s.clicks.slice().sort(), ["bad", "good"]);
    assert.deepEqual(s.pills.sort(), ["empty"], "approved tasks pills cleared");
    assert.equal(s.badge.text, "Gemini auto-approve: ON · 2 · nudges: 0");
    assert.equal(s.badge.version, "1.5.0");
    assert.equal(s.badge.waiting, "1");
  });
});

test("does not switch to sidebar tasks while the user is typing or has a composer draft", { skip: noBrowser && "no Chrome/Chromium found", timeout: 90000 }, async () => {
  await withPage(sidebarHtml([{ id: "good", title: "Safe Build Task", command: "echo hi" }]), async ({ evaluate, send }) => {
    await evaluate('document.getElementById("composer").focus()');
    const typingUntil = Date.now() + 7000;
    while (Date.now() < typingUntil) {
      await send("Input.dispatchKeyEvent", { type: "keyDown", key: "Shift", code: "ShiftLeft" });
      await send("Input.dispatchKeyEvent", { type: "keyUp", key: "Shift", code: "ShiftLeft" });
      await sleep(1000);
    }
    let s = await evaluate(SIDE_JS);
    assert.deepEqual(s.opened, [], "no sidebar navigation while the user is typing: " + JSON.stringify(s));
    await sleep(10000);
    s = await evaluate(SIDE_JS);
    assert.deepEqual(s.opened, ["good"], "opens the sidebar task after the idle grace window");
    assert.deepEqual(s.clicks, ["good"]);
  });
});

test("does not switch to sidebar tasks while the composer holds an unsent draft", { skip: noBrowser && "no Chrome/Chromium found", timeout: 60000 }, async () => {
  await withPage(sidebarHtml([{ id: "good", title: "Safe Build Task", command: "echo hi" }], { draft: "please also check" }), async ({ evaluate }) => {
    await sleep(12000);
    const s = await evaluate(SIDE_JS);
    assert.deepEqual(s.opened, [], "draft in composer blocks sidebar navigation even after the idle window");
    assert.match(s.badge.last, /composer draft/);
  });
});

test("approves the open chat's own card before opening sidebar tasks", { skip: noBrowser && "no Chrome/Chromium found", timeout: 60000 }, async () => {
  await withPage(sidebarHtml([{ id: "good", title: "Safe Build Task", command: "echo hi" }], { chat: card("current", "echo current") }), async ({ evaluate }) => {
    await sleep(1500);
    let s = await evaluate(SIDE_JS);
    assert.deepEqual(s.clicks, ["current"]);
    await sleep(5000);
    s = await evaluate(SIDE_JS);
    assert.deepEqual(s.opened, [], "sidebar waits out the idle window after load");
    await sleep(7000);
    s = await evaluate(SIDE_JS);
    assert.deepEqual(s.opened, ["good"]);
    assert.deepEqual(s.clicks, ["current", "good"]);
  });
});

test("browser: nudge sends the message into the Gemini composer with no toast", { skip: noBrowser && "no Chrome/Chromium found", timeout: 60000 }, async () => {
  const staleAt = Date.now() - 120000;
  const html = '<!doctype html><html><head><meta charset="utf-8"></head><body>' +
    '<div role="textbox" contenteditable="true" id="composer" style="min-width:120px;min-height:40px"></div><button id="send" aria-label="Send" style="min-width:60px;min-height:24px">Send</button>' +
    '<script>window.__store={sync:{nudgeEnabled:true,nudgeEveryMin:1,nudgeWindowHours:4},local:{nudgeLastAt:' + staleAt + ',nudgeLastAtByKey:{"https://gemini.google.com/agent":' + staleAt + '}}};window.__listeners=[];window.__sent=[];' +
    'document.getElementById("send").addEventListener("click",()=>{const c=document.getElementById("composer");window.__sent.push(c.textContent);c.textContent="";});' +
    'const mk=(area)=>({get:(q,cb)=>{const d=window.__store[area];const out=typeof q==="object"&&q?{...q}:{};for(const k of Object.keys(d))out[k]=d[k];if(cb){cb(out);return;}return Promise.resolve(out);},set:(o)=>{Object.assign(window.__store[area],o);}});' +
    'window.chrome={runtime:{id:"test"},storage:{sync:mk("sync"),local:mk("local"),onChanged:{addListener:(f)=>window.__listeners.push(f)}}};</script>' +
    "<script>" + rtSrc.replace(/<\/script/gi, "<\\/script") + "</script><script>" + nudgeSrc.replace(/<\/script/gi, "<\\/script") + "</script><script>" + contentSrc.replace(/<\/script/gi, "<\\/script") + "</script>" +
    "</body></html>";
  await withPage(html, async ({ evaluate }) => {
    await sleep(2500);
    assert.equal(await evaluate("document.getElementById('gemini-agent-auto-approve-nudge') ? 'shown' : null"), null, "no toast element rendered");
    const sent = await evaluate("window.__sent.slice()");
    assert.equal(sent.length, 1, "message was sent into the chat");
    assert.match(sent[0], /last 4 hours of asks and keep working until goals are truly complete\. Act autonomously on internal reversible work per CLOUD_ASSISTANT_SOUL\.md; hold prod deploys, payments, force-pushes, and external sends\. Cloud VM disk is unstable\/ephemeral: commit and push WIP to your own remote branch every 5 minutes \(never force-push\)\. Do not stop\./);
  });
});

test("browser: normal Gemini /app page is ignored (no auto-approve, no badge, no nudge)", { skip: noBrowser && "no Chrome/Chromium found", timeout: 60000 }, async () => {
  const staleAt = Date.now() - 120000;
  const html = '<!doctype html><html><head><meta charset="utf-8"></head><body>' +
    card("appcard", "ls -la /working_dir") +
    '<div role="textbox" contenteditable="true" id="composer" style="min-width:120px;min-height:40px"></div><button id="send" aria-label="Send" style="min-width:60px;min-height:24px">Send</button>' +
    '<script>window.__clicks=[];window.__store={sync:{nudgeEnabled:true,nudgeEveryMin:1,nudgeWindowHours:4},local:{nudgeLastAt:' + staleAt + ',nudgeLastAtByKey:{"https://gemini.google.com/app":' + staleAt + '}}};window.__listeners=[];window.__sent=[];' +
    'document.addEventListener("click",(e)=>{const b=e.target.closest("button");if(b&&b.dataset.card)window.__clicks.push(b.dataset.card);},true);' +
    'document.getElementById("send").addEventListener("click",()=>{const c=document.getElementById("composer");window.__sent.push(c.textContent);c.textContent="";});' +
    'const mk=(area)=>({get:(q,cb)=>{const d=window.__store[area];const out=typeof q==="object"&&q?{...q}:{};for(const k of Object.keys(d))out[k]=d[k];if(cb){cb(out);return;}return Promise.resolve(out);},set:(o)=>{Object.assign(window.__store[area],o);}});' +
    'window.chrome={runtime:{id:"test"},storage:{sync:mk("sync"),local:mk("local"),onChanged:{addListener:(f)=>window.__listeners.push(f)}}};</script>' +
    "<script>" + rtSrc.replace(/<\/script/gi, "<\\/script") + "</script><script>" + nudgeSrc.replace(/<\/script/gi, "<\\/script") + "</script><script>" + contentSrc.replace(/<\/script/gi, "<\\/script") + "</script>" +
    "</body></html>";
  await withPage(html, async ({ evaluate }) => {
    await sleep(2500);
    const s = await evaluate(STATE_JS);
    assert.deepEqual(s.clicks, [], "must not auto-approve on /app");
    assert.equal(s.badge, null, "must not render badge on /app");
    assert.deepEqual(await evaluate("window.__sent.slice()"), [], "must not nudge on /app");
  }, "https://gemini.google.com/app");
});

test("unit: approves remote computer network-access Allow card while holding payment cards", () => {
  const clicked = [];
  function makeBtn(text) {
    return {
      innerText: text,
      textContent: text,
      isConnected: true,
      disabled: false,
      getAttribute: () => null,
      getBoundingClientRect: () => ({ width: 80, height: 32, left: 100 }),
      click() { clicked.push(this); },
    };
  }
  function makeCard(id, text, buttons) {
    const card = {
      id,
      innerText: text,
      textContent: text,
      attrs: {},
      setAttribute(k, v) { this.attrs[k] = v; },
      getAttribute(k) { return this.attrs[k] || null; },
      querySelectorAll(sel) { return /button/i.test(sel) ? buttons : []; },
      parentElement: null,
      isConnected: true,
    };
    for (const b of buttons) {
      b.parentElement = card;
      b.closest = () => null;
    }
    return card;
  }
  const safeDeny = makeBtn("Don't allow");
  const safeAllow = makeBtn("Allow");
  const safeCard = makeCard("net-safe", "Turn on network access for remote computer?\nTurning this on enables the remote computer network access setting for all of your tasks.\nDon't allow\nAllow", [safeDeny, safeAllow]);
  const payDeny = makeBtn("Don't allow");
  const payAllow = makeBtn("Allow");
  const payCard = makeCard("net-pay", "Turn on network access for remote computer?\nThis will charge $20.00 to your credit card billing account.\nDon't allow\nAllow", [payDeny, payAllow]);
  const body = { parentElement: null, innerText: "", textContent: "", querySelectorAll: () => [safeDeny, safeAllow, payDeny, payAllow] };
  safeCard.parentElement = body;
  payCard.parentElement = body;
  const docListeners = {};
  const doc = {
    documentElement: { appendChild: () => {}, getElementById: () => null },
    getElementById: () => null,
    createElement: () => ({ id: "", style: {}, dataset: {}, setAttribute() {}, addEventListener() {}, removeEventListener() {}, isConnected: true }),
    querySelectorAll: (sel) => (sel.includes("button") ? [safeDeny, safeAllow, payDeny, payAllow] : []),
    addEventListener: (t, fn) => { docListeners[t] = fn; },
    removeEventListener: () => {},
  };
  const win = {
    location: { href: "https://gemini.google.com/agent?pli=1" },
    innerWidth: 1280,
    top: null,
    addEventListener: () => {},
    removeEventListener: () => {},
    getComputedStyle: () => ({ display: "block", visibility: "visible", opacity: "1" }),
    document: doc,
    setTimeout,
    clearTimeout,
    setInterval: () => 1,
    clearInterval: () => {},
  };
  win.top = win;
  const ctx = {
    window: win,
    document: doc,
    location: win.location,
    URL,
    MutationObserver: class { observe() {} disconnect() {} },
    getComputedStyle: win.getComputedStyle,
    setTimeout,
    clearTimeout,
    setInterval: () => 1,
    clearInterval: () => {},
    Date,
    WeakMap,
    Map,
    Set,
    Number,
    Boolean,
    String,
    RegExp,
    Array,
    Object,
    chrome: { storage: { local: { get: (d, cb) => cb && cb(d), set: () => {} }, sync: { get: (d, cb) => cb && cb(d), set: () => {} }, onChanged: { addListener: () => {}, removeListener: () => {} } } },
  };
  vm.runInNewContext(fs.readFileSync(path.join(ROOT, "payment-hold.js"), "utf8"), ctx);
  vm.runInNewContext(rtSrc, ctx);
  vm.runInNewContext(contentSrc, ctx);
  assert.deepEqual(clicked, [safeAllow], "must click Allow on safe network-access card and hold payment card");
  assert.equal(payCard.getAttribute("data-gemini-agent-auto-approve"), "held");
  // Regression guard: onUserActivity must never throw ReferenceError: isBadgeNode is not defined.
  assert.equal(typeof docListeners.pointerdown, "function", "registers pointerdown listener");
  assert.doesNotThrow(() => docListeners.pointerdown({ isTrusted: true, target: safeAllow }));
});

test("browser: approves remote computer network-access Allow card while holding payment cards", { skip: noBrowser && "no Chrome/Chromium found", timeout: 60000 }, async () => {
  const netCard = (id, extraText) =>
    '<div role="region" id="' + id + '">' +
      '<h3>Turn on network access for remote computer?</h3>' +
      '<p>Turning this on enables the remote computer network access setting for all of your tasks. ' + (extraText || '') + '</p>' +
      '<button type="button" data-card="' + id + '-deny">Don\'t allow</button>' +
      '<button type="button" data-card="' + id + '-allow">Allow</button>' +
    '</div>';
  const html = '<!doctype html><html><head><meta charset="utf-8"></head><body>' +
    netCard("net-safe", "Gemini will be able to run code with network access to install packages.") +
    netCard("net-pay", "This will charge $20.00 to your credit card billing account.") +
    '<script>window.__clicks=[];document.addEventListener("click",(e)=>{const b=e.target.closest("button");if(b&&b.dataset.card)window.__clicks.push(b.dataset.card);},true);</script>' +
    "<script>" + fs.readFileSync(path.join(ROOT, "payment-hold.js"), "utf8").replace(/<\/script/gi, "<\\/script") + "</script>" +
    "<script>" + rtSrc.replace(/<\/script/gi, "<\\/script") + "</script>" +
    "<script>" + nudgeSrc.replace(/<\/script/gi, "<\\/script") + "</script>" +
    "<script>" + contentSrc.replace(/<\/script/gi, "<\\/script") + "</script>" +
    "</body></html>";
  await withPage(html, async ({ evaluate }) => {
    await sleep(2500);
    const s = await evaluate(STATE_JS);
    assert.deepEqual(s.clicks, ["net-safe-allow"], "must click Allow on safe network-access card and hold payment card");
    assert.equal(await evaluate("document.getElementById('net-pay').getAttribute('data-gemini-agent-auto-approve')"), "held");
  });
});

test("userBusy ignores only the nudge's own leftover text, never a human draft", () => {
  const src = contentSrc.slice(contentSrc.indexOf("function composerHasDraft()"), contentSrc.indexOf("function inActivityPanel("));
  const busy = (texts, nudge) => vm.runInNewContext("const USER_IDLE_MS = 8000; let lastUserActivity = 0;" + src + "; userBusy()", {
    nudge, Date, visible: () => true, norm: (s) => (s || "").replace(/\s+/g, " ").trim(),
    document: { querySelectorAll: () => texts.map((t) => ({ tagName: "DIV", innerText: t })) },
  });
  const nudge = { isOwnLeftover: (t) => t === "Keep going" };
  assert.equal(busy(["Keep going"], nudge), null);
  assert.equal(busy(["my draft"], nudge), "composer draft");
  assert.equal(busy(["Keep going", "my draft"], nudge), "composer draft", "another box with a draft still counts");
  assert.equal(busy(["Keep going"], null), "composer draft");
  assert.equal(busy([""], nudge), null);
});
