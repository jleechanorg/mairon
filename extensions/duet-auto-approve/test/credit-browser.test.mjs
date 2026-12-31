// Isolated Chromium MV3 test for Duet credit-aware nudging.
// Run: CHROME_BIN="$(command -v chromium)" node --test extensions/duet-auto-approve/test/credit-browser.test.mjs
'use strict';
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import { spawn, spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function findChrome() {
  if (process.env.CHROME_BIN) return process.env.CHROME_BIN;
  for (const bin of ['chromium', 'google-chrome', 'chromium-browser']) {
    const r = spawnSync('which', [bin], { encoding: 'utf8' });
    if (r.status === 0 && r.stdout.trim()) return r.stdout.trim();
  }
  return null;
}

const CHROME = findChrome();

function duetHtml(identity) {
  return '<!doctype html><html><head><meta charset="utf-8"></head><body>' +
    `<main data-account-id="${identity.account}" data-workspace-id="${identity.workspace}">` +
    '<textarea aria-label="Message Claude Duet"></textarea>' +
    '<button aria-label="Send">Send</button>' +
    '<div id="history"></div>' +
    '</main>' +
    '<script>' +
    'window.__inputs=0;window.__clicks=0;window.__keys=0;window.__sent=[];' +
    'const ta=document.querySelector("textarea");const btn=document.querySelector("button");' +
    'ta.addEventListener("input",()=>{window.__inputs++;});' +
    'ta.addEventListener("keydown",(e)=>{window.__keys++;if(e.key==="Enter"){window.__sent.push(ta.value);ta.value="";}},true);' +
    'btn.addEventListener("click",()=>{window.__clicks++;if(ta.value.trim()){window.__sent.push(ta.value);ta.value="";}},true);' +
    '<\/script></body></html>';
}

function usageHtml(sectionLines, identity) {
  return '<!doctype html><html><head><meta charset="utf-8"></head><body>' +
    `<div data-account-id="${identity.account}" data-workspace-id="${identity.workspace}">` +
    `<section><h2>Claude Duet credit</h2>${sectionLines.map((l) => `<p>${l}</p>`).join('')}</section>` +
    '</div></body></html>';
}

async function withExtensionBrowser(usageLines, usageIdentity, duetIdentity, fn) {
  assert.ok(CHROME, 'CHROME_BIN / chromium is required for credit-browser.test.mjs');
  assert.equal(typeof WebSocket, 'function', 'Node 22 WebSocket is required');
  const outRoot = process.env.OUTPUT_ROOT || os.tmpdir();
  const profile = fs.mkdtempSync(path.join(outRoot, 'dua-credit-mv3-'));
  const proc = spawn(CHROME, [
    '--headless=new',
    '--no-sandbox',
    '--disable-gpu',
    '--no-first-run',
    `--disable-extensions-except=${ROOT}`,
    `--load-extension=${ROOT}`,
    '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost',
    '--remote-debugging-port=0',
    `--user-data-dir=${profile}`,
    'about:blank',
  ], { stdio: 'ignore' });
  const networkEscapes = [];
  try {
    let port = null;
    for (let i = 0; i < 150 && !port; i++) {
      try { port = fs.readFileSync(path.join(profile, 'DevToolsActivePort'), 'utf8').split('\n')[0]; } catch (_) { await sleep(100); }
    }
    assert.ok(port, 'headless Chromium did not expose DevToolsActivePort');
    const version = await (await fetch(`http://127.0.0.1:${port}/json/version`)).json();
    const browserWs = new WebSocket(version.webSocketDebuggerUrl);
    await new Promise((res, rej) => { browserWs.onopen = res; browserWs.onerror = rej; });
    let seq = 0;
    const pending = new Map();
    const sessions = new Map();
    const send = (method, params = {}, sessionId = undefined) => new Promise((res) => {
      const id = ++seq;
      pending.set(id, res);
      const msg = { id, method, params };
      if (sessionId) msg.sessionId = sessionId;
      browserWs.send(JSON.stringify(msg));
    });
    const handleFetch = (m) => {
      const { requestId, request } = m.params;
      const u = request.url;
      if (u === 'https://claude.ai/duet' || u === 'https://claude.ai/duet/') {
        send('Fetch.fulfillRequest', {
          requestId,
          responseCode: 200,
          responseHeaders: [{ name: 'Content-Type', value: 'text/html; charset=utf-8' }],
          body: Buffer.from(duetHtml(duetIdentity)).toString('base64'),
        }, m.sessionId);
      } else if (u === 'https://claude.ai/settings/usage') {
        send('Fetch.fulfillRequest', {
          requestId,
          responseCode: 302,
          responseHeaders: [{ name: 'Location', value: 'https://claude.ai/new#settings/usage' }],
        }, m.sessionId);
      } else if (u === 'https://claude.ai/new' || u === 'https://claude.ai/new#settings/usage') {
        send('Fetch.fulfillRequest', {
          requestId,
          responseCode: 200,
          responseHeaders: [{ name: 'Content-Type', value: 'text/html; charset=utf-8' }],
          body: Buffer.from(usageHtml(usageLines, usageIdentity)).toString('base64'),
        }, m.sessionId);
      } else {
        if (/^https?:\/\//i.test(u) && !u.startsWith('http://127.0.0.1:')) networkEscapes.push(u);
        send('Fetch.failRequest', { requestId, errorReason: 'BlockedByClient' }, m.sessionId);
      }
    };
    browserWs.onmessage = (e) => {
      const m = JSON.parse(e.data);
      if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
      if (m.method === 'Target.attachedToTarget') {
        const { sessionId, targetInfo } = m.params;
        sessions.set(sessionId, targetInfo);
        send('Fetch.enable', { patterns: [{ urlPattern: 'https://*' }, { urlPattern: 'http://*' }] }, sessionId);
        send('Runtime.runIfWaitingForDebugger', {}, sessionId);
      }
      if (m.method === 'Fetch.requestPaused') handleFetch(m);
    };
    await send('Target.setAutoAttach', { autoAttach: true, waitForDebuggerOnStart: true, flatten: true });
    // Wait for MV3 service worker to register.
    let swTarget = null;
    for (let i = 0; i < 60 && !swTarget; i++) {
      const targets = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
      swTarget = targets.find((t) => t.type === 'service_worker' && /credit\.js/.test(t.url));
      if (!swTarget) await sleep(150);
    }
    assert.ok(swTarget, 'MV3 service worker (credit.js) did not register');
    const attached = await send('Target.attachToTarget', { targetId: swTarget.id, flatten: true });
    const swSessionId = attached.result.sessionId;
    const swEval = async (expression) => {
      const r = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true }, swSessionId);
      if (r.result && r.result.exceptionDetails) throw new Error('sw error: ' + JSON.stringify(r.result.exceptionDetails));
      return r.result.result.value;
    };
    let ready = false;
    for (let i = 0; i < 40 && !ready; i++) {
      ready = await swEval('typeof globalThis.DuetCredit === "object" && typeof globalThis.DuetCredit.evaluateCredit === "function"').catch(() => false);
      if (!ready) await sleep(100);
    }
    assert.ok(ready, 'DuetCredit did not initialize in MV3 service worker');
    await fn({ send, swEval, networkEscapes });
    browserWs.close();
  } finally {
    const exited = new Promise((res) => { if (proc.exitCode !== null || proc.signalCode !== null) res(); else proc.once('exit', res); });
    proc.kill('SIGKILL');
    await Promise.race([exited, sleep(5000)]);
    for (let i = 0; i < 10; i++) {
      try { fs.rmSync(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 }); break; }
      catch (_) { if (i === 9) break; await sleep(300); }
    }
  }
}

test('MV3 credit-browser: real service worker allows below-cap same-identity and denies exhausted/mismatched', { timeout: 60000 }, async () => {
  const id = { account: 'acct-syn-1', workspace: 'ws-syn-1' };
  const other = { account: 'acct-syn-2', workspace: 'ws-syn-1' };

  await withExtensionBrowser(['$494.99 / $500 used'], id, id, async ({ swEval, networkEscapes }) => {
    assert.equal(await swEval('typeof DuetCredit.evaluateCredit'), 'function');
    const res = await swEval(
      `DuetCredit.evaluateCredit({ enabled: true, held: false, automatic: true, sameAccount: true, ageSeconds: 0, spentCents: 49499, grantCents: 50000, capCents: 49500, planFallback: false })`
    );
    assert.deepEqual(res, { allow: true, reason: 'available' });
    const parsed = await swEval(`DuetCredit.parseUsageSection("Claude Duet credit\\n$494.99 / $500 used")`);
    assert.deepEqual(parsed, { found: true, spentCents: 49499, grantCents: 50000, planFallback: false });
    assert.deepEqual(networkEscapes, []);
  });

  await withExtensionBrowser(['Used up · Resets Mon 7:00 PM', 'Claude Duet is using your plan', '$500 / $500 used'], other, id, async ({ swEval }) => {
    const mismatch = await swEval(`DuetCredit.sameIdentity(${JSON.stringify(id)}, ${JSON.stringify(other)})`);
    assert.equal(mismatch, false);
    const parsed = await swEval(`DuetCredit.parseUsageSection("Claude Duet credit\\nUsed up · Resets Mon 7:00 PM\\nClaude Duet is using your plan\\n$500 / $500 used")`);
    assert.deepEqual(parsed, { found: true, spentCents: 50000, grantCents: 50000, planFallback: true });
    const denied = await swEval(
      `DuetCredit.evaluateCredit({ enabled: true, held: false, automatic: true, sameAccount: true, ageSeconds: 0, spentCents: 50000, grantCents: 50000, capCents: 49500, planFallback: true })`
    );
    assert.deepEqual(denied, { allow: false, reason: 'exhausted' });
  });
});
