// Real end-to-end isolated Chromium MV3 test for Duet credit-aware nudging.
// Loads extensions/duet-auto-approve unpacked, intercepts only https://claude.ai/duet
// and https://claude.ai/settings/usage -> https://claude.ai/new#settings/usage on ALL targets,
// rejects all outbound requests, and verifies actual composer/click/keydown/storage behavior.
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

function duetHtml(identity, { initialDraft = '', delayedSendMs = 0 } = {}) {
  const escDraft = JSON.stringify(initialDraft);
  return '<!doctype html><html><head><meta charset="utf-8"></head><body>' +
    `<main data-account-id="${identity.account}" data-workspace-id="${identity.workspace}">` +
    '<textarea aria-label="Message Claude Duet"></textarea>' +
    `<button aria-label="Send"${delayedSendMs ? ' disabled' : ''}>Send</button>` +
    '<div id="history"></div>' +
    '</main>' +
    '<script>' +
    'window.__inputs=0;window.__clicks=0;window.__keys=0;window.__sent=[];' +
    'const ta=document.querySelector("textarea");const btn=document.querySelector("button");' +
    `ta.value=${escDraft};` +
    `const DELAY=${Number(delayedSendMs) || 0};` +
    'ta.addEventListener("input",()=>{window.__inputs++;if(DELAY&&btn.disabled){setTimeout(()=>{btn.disabled=false;},DELAY);}});' +
    'ta.addEventListener("keydown",(e)=>{window.__keys++;if(e.key==="Enter"&&!btn.disabled){window.__sent.push(ta.value);ta.value="";}},true);' +
    'btn.addEventListener("click",()=>{window.__clicks++;if(!btn.disabled&&ta.value.trim()){window.__sent.push(ta.value);ta.value="";}},true);' +
    '<\/script></body></html>';
}

function usageHtml(sectionLines, identity) {
  return '<!doctype html><html><head><meta charset="utf-8"></head><body>' +
    `<div data-account-id="${identity.account}" data-workspace-id="${identity.workspace}">` +
    `<section><h2>Claude Duet credit</h2>${sectionLines.map((l) => `<p>${l}</p>`).join('')}</section>` +
    '</div></body></html>';
}

async function withExtensionBrowser(config, fn) {
  assert.ok(CHROME, 'CHROME_BIN / chromium is required for credit-browser.test.mjs');
  assert.equal(typeof WebSocket, 'function', 'Node 22 WebSocket is required');
  const outRoot = process.env.OUTPUT_ROOT || os.tmpdir();
  const profile = fs.mkdtempSync(path.join(outRoot, 'dua-credit-mv3-'));
  const proc = spawn(CHROME, [
    '--headless=new',
    '--no-sandbox',
    '--disable-gpu',
    '--no-first-run',
    '--use-mock-keychain',
    '--password-store=basic',
    `--disable-extensions-except=${ROOT}`,
    `--load-extension=${ROOT}`,
    '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost',
    '--remote-debugging-port=0',
    `--user-data-dir=${profile}`,
    'about:blank',
  ], { stdio: ['ignore', 'ignore', 'pipe'] });
  let stderrBuf = '';
  if (proc.stderr) proc.stderr.on('data', (chunk) => { if (stderrBuf.length < 8192) stderrBuf += chunk.toString(); });
  const networkEscapes = [];
  let usageLoads = 0;
  try {
    let port = null;
    for (let i = 0; i < 150 && !port; i++) {
      try { port = fs.readFileSync(path.join(profile, 'DevToolsActivePort'), 'utf8').split('\n')[0]; } catch (_) { await sleep(100); }
    }
    assert.ok(port, 'headless Chromium did not expose DevToolsActivePort' + (stderrBuf ? '\nstderr: ' + stderrBuf.trim() : ''));
    const version = await (await fetch(`http://127.0.0.1:${port}/json/version`)).json();
    const browserWs = new WebSocket(version.webSocketDebuggerUrl);
    await new Promise((res, rej) => { browserWs.onopen = res; browserWs.onerror = rej; });
    let seq = 0;
    const pending = new Map();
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
        const html = duetHtml(config.duetIdentity, config.duetOpts || {});
        send('Fetch.fulfillRequest', {
          requestId, responseCode: 200,
          responseHeaders: [{ name: 'Content-Type', value: 'text/html; charset=utf-8' }],
          body: Buffer.from(html).toString('base64'),
        }, m.sessionId);
      } else if (u === 'https://claude.ai/settings/usage') {
        usageLoads++;
        send('Fetch.fulfillRequest', {
          requestId, responseCode: 302,
          responseHeaders: [{ name: 'Location', value: 'https://claude.ai/new#settings/usage' }],
        }, m.sessionId);
      } else if (u === 'https://claude.ai/favicon.ico') {
        send('Fetch.fulfillRequest', { requestId, responseCode: 204, responseHeaders: [] }, m.sessionId);
      } else if (u === 'https://claude.ai/new' || u === 'https://claude.ai/new#settings/usage') {
        const lines = typeof config.usageLines === 'function' ? config.usageLines(usageLoads) : config.usageLines;
        const html = usageHtml(lines, config.usageIdentity);
        send('Fetch.fulfillRequest', {
          requestId, responseCode: 200,
          responseHeaders: [{ name: 'Content-Type', value: 'text/html; charset=utf-8' }],
          body: Buffer.from(html).toString('base64'),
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
        const { sessionId } = m.params;
        send('Fetch.enable', { patterns: [{ urlPattern: 'https://*' }, { urlPattern: 'http://*' }] }, sessionId)
          .then(() => send('Runtime.runIfWaitingForDebugger', {}, sessionId));
      }
      if (m.method === 'Fetch.requestPaused') handleFetch(m);
    };
    await send('Fetch.enable', { patterns: [{ urlPattern: 'https://*' }, { urlPattern: 'http://*' }] });
    await send('Target.setAutoAttach', { autoAttach: true, waitForDebuggerOnStart: true, flatten: true });
    let swTarget = null, lastTargets = [];
    for (let i = 0; i < 60 && !swTarget; i++) {
      lastTargets = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
      swTarget = lastTargets.find((t) => t.type === 'service_worker' && /credit\.js/.test(t.url));
      if (!swTarget) await sleep(150);
    }
    assert.ok(swTarget, `MV3 service worker (credit.js) did not register (chrome=${CHROME}, targets=${JSON.stringify(lastTargets.map((t) => ({ type: t.type, url: t.url })))}${stderrBuf ? `, stderr=${stderrBuf.trim()}` : ''})`);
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
    const openTab = async (url) => {
      const created = await send('Target.createTarget', { url: 'about:blank' });
      const att = await send('Target.attachToTarget', { targetId: created.result.targetId, flatten: true });
      const sid = att.result.sessionId;
      await send('Fetch.enable', { patterns: [{ urlPattern: 'https://*' }, { urlPattern: 'http://*' }] }, sid);
      await send('Page.enable', {}, sid);
      await send('Page.navigate', { url }, sid);
      const evalIn = async (expr) => {
        const r = await send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true }, sid);
        if (r.result && r.result.exceptionDetails) throw new Error('tab error: ' + JSON.stringify(r.result.exceptionDetails));
        return r.result.result.value;
      };
      return { targetId: created.result.targetId, sessionId: sid, evalIn };
    };
    await fn({ send, swEval, openTab, networkEscapes, getUsageLoads: () => usageLoads, port });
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

const ID = { account: 'acct-syn-1', workspace: 'ws-syn-1' };
const POS = ['$494.99 / $500 used'];
const EXH = ['Used up · Resets Mon 7:00 PM', 'Claude Duet is using your plan', '$500 / $500 used'];
const SEED_STALE_MS = 31 * 60 * 1000;

async function seedStorage(swEval, { enabled = true, sentCount = 9, lastOffsetMs = SEED_STALE_MS } = {}) {
  const lastAt = Date.now() - lastOffsetMs;
  const check = await swEval(`new Promise((resolve, reject) => {
    chrome.storage.sync.set({
      nudgeEnabled: ${JSON.stringify(enabled)},
      nudgeEveryMin: 30,
      nudgeWindowHours: 4,
      nudgeCustomMessage: 'Synthetic nudge',
      nudgeAssignments: { 'https://claude.ai/duet': 'Synthetic duet check' }
    }, () => {
      if (chrome.runtime.lastError) return reject(new Error(chrome.runtime.lastError.message));
      chrome.storage.local.set({
        nudgeLastAt: ${lastAt},
        nudgeLastAtByKey: { 'https://claude.ai/duet': ${lastAt} },
        nudgeSentCount: ${sentCount},
        nudgePendingSend: {}
      }, () => {
        if (chrome.runtime.lastError) return reject(new Error(chrome.runtime.lastError.message));
        chrome.storage.local.get(['nudgeSentCount', 'nudgeLastAt'], resolve);
      });
    });
  })`);
  assert.equal(check.nudgeSentCount, sentCount, 'seedStorage must persist nudgeSentCount');
}

async function readLocalState(swEval) {
  return swEval(`chrome.storage.local.get(['nudgeSentCount', 'nudgePendingSend', 'nudgeLastAt'])`);
}

test('MV3 E2E: two simultaneous Duet tabs below cap produce exactly one send', { timeout: 60000 }, async () => {
  await withExtensionBrowser({ usageLines: POS, usageIdentity: ID, duetIdentity: ID }, async ({ swEval, openTab, networkEscapes, getUsageLoads }) => {
    await seedStorage(swEval, { enabled: true, sentCount: 9 });
    const [tab1, tab2] = await Promise.all([openTab('https://claude.ai/duet'), openTab('https://claude.ai/duet')]);
    await sleep(3500);
    const s1 = await tab1.evalIn('({ sent: window.__sent, clicks: window.__clicks, keys: window.__keys, val: document.querySelector("textarea").value })');
    const s2 = await tab2.evalIn('({ sent: window.__sent, clicks: window.__clicks, keys: window.__keys, val: document.querySelector("textarea").value })');
    const local = await readLocalState(swEval);
    assert.equal(s1.sent.length + s2.sent.length, 1, 'exactly one send across two simultaneous tabs');
    assert.equal(local.nudgeSentCount, 10, 'sent count incremented exactly once from 9 to 10');
    assert.deepEqual(local.nudgePendingSend, {});
    assert.ok(getUsageLoads() >= 2, 'entry check and final pre-send check each performed a fresh usage load');
    assert.deepEqual(networkEscapes, []);
  });
});

test('MV3 E2E: stale open positive usage tab cannot authorize send when fresh load is exhausted', { timeout: 60000 }, async () => {
  await withExtensionBrowser({ usageLines: EXH, usageIdentity: ID, duetIdentity: ID }, async ({ swEval, openTab, networkEscapes, getUsageLoads, port }) => {
    // Open a stale positive usage tab in the background BEFORE triggering the Duet tab.
    const stale = await openTab('https://claude.ai/new#settings/usage');
    await sleep(500);
    await stale.evalIn('document.querySelector("section").innerHTML = "<h2>Claude Duet credit</h2><p>$0.01 / $500 used</p>"');
    const loadsBefore = getUsageLoads();

    await seedStorage(swEval, { enabled: true, sentCount: 9 });
    const duet = await openTab('https://claude.ai/duet');
    await sleep(3000);

    const ds = await duet.evalIn('({ sent: window.__sent, clicks: window.__clicks, keys: window.__keys, val: document.querySelector("textarea").value })');
    const local = await readLocalState(swEval);
    assert.deepEqual(ds.sent, [], 'fresh exhausted read must block send despite stale open positive tab');
    assert.equal(ds.clicks, 0);
    assert.equal(ds.keys, 0);
    assert.equal(ds.val, '');
    assert.equal(local.nudgeSentCount, 9);
    assert.deepEqual(local.nudgePendingSend, {});
    assert.ok(getUsageLoads() > loadsBefore, 'must open and load a fresh usage tab instead of reusing stale DOM');
    const targetsAfter = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
    assert.ok(targetsAfter.some((t) => t.id === stale.targetId), 'pre-existing user tab must NOT be closed');
    assert.deepEqual(networkEscapes, []);
  });
});

test('MV3 E2E: edited user draft is preserved untouched even when credit is available', { timeout: 60000 }, async () => {
  await withExtensionBrowser({ usageLines: POS, usageIdentity: ID, duetIdentity: ID, duetOpts: { initialDraft: 'my unsent draft' } }, async ({ swEval, openTab, networkEscapes }) => {
    await seedStorage(swEval, { enabled: true, sentCount: 9 });
    const duet = await openTab('https://claude.ai/duet');
    await sleep(2500);
    const ds = await duet.evalIn('({ sent: window.__sent, clicks: window.__clicks, keys: window.__keys, val: document.querySelector("textarea").value })');
    const local = await readLocalState(swEval);
    assert.deepEqual(ds.sent, []);
    assert.equal(ds.clicks, 0);
    assert.equal(ds.keys, 0);
    assert.equal(ds.val, 'my unsent draft');
    assert.equal(local.nudgeSentCount, 9);
    assert.deepEqual(networkEscapes, []);
  });
});

test('MV3 E2E: exhaustion during Send-button wait blocks final submit and leaves draft intact', { timeout: 60000 }, async () => {
  // First usage load returns POS (entry check passes); second load (final pre-send check) returns EXH.
  const usageLines = (n) => (n <= 1 ? POS : EXH);
  await withExtensionBrowser({ usageLines, usageIdentity: ID, duetIdentity: ID, duetOpts: { delayedSendMs: 400 } }, async ({ swEval, openTab, networkEscapes, getUsageLoads }) => {
    await seedStorage(swEval, { enabled: true, sentCount: 9 });
    const duet = await openTab('https://claude.ai/duet');
    await sleep(3500);
    const ds = await duet.evalIn('({ sent: window.__sent, clicks: window.__clicks, keys: window.__keys, val: document.querySelector("textarea").value })');
    const local = await readLocalState(swEval);
    assert.ok(getUsageLoads() >= 2, 'must perform independent second read after Send button wait');
    assert.deepEqual(ds.sent, [], 'must NOT submit once second read is exhausted');
    assert.equal(ds.clicks, 0);
    assert.equal(ds.keys, 0);
    assert.equal(ds.val, 'Review the asks from the last 4 hours and continue your current authorized work. Respect active holds and existing ownership. If blocked, report the blocker. If finished, report the result and check the current queue.', 'must NOT clear composer when final check denies');
    assert.equal(local.nudgeSentCount, 9);
    assert.deepEqual(local.nudgePendingSend, {}, 'no pending auto-retry saved after denial');
    assert.deepEqual(networkEscapes, []);
  });
});

test('MV3 E2E: automatic pause (nudgeEnabled=false) produces zero automatic sends even below cap', { timeout: 60000 }, async () => {
  await withExtensionBrowser({ usageLines: POS, usageIdentity: ID, duetIdentity: ID }, async ({ swEval, openTab, networkEscapes }) => {
    await seedStorage(swEval, { enabled: false, sentCount: 9 });
    const duet = await openTab('https://claude.ai/duet');
    await sleep(2500);
    const ds = await duet.evalIn('({ sent: window.__sent, clicks: window.__clicks, keys: window.__keys, val: document.querySelector("textarea").value })');
    const local = await readLocalState(swEval);
    assert.deepEqual(ds.sent, []);
    assert.equal(ds.val, '');
    assert.equal(local.nudgeSentCount, 9);
    assert.deepEqual(networkEscapes, []);
  });
});
