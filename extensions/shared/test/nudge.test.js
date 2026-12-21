'use strict';

// Tests for the shared optional nudge mode (default: off, every 20 minutes, 4-hour window).
// Run: node --test extensions/shared/test/*.test.js
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const SHARED_DIR = path.join(__dirname, '..');
const SRC = fs.readFileSync(path.join(SHARED_DIR, 'nudge-mode.js'), 'utf8');

const N = require(path.join(SHARED_DIR, 'nudge-mode.js'));

test('defaults: optional (off), every 20 minutes, last 4 hours, blank custom message', () => {
  assert.deepEqual(N.DEFAULTS, { enabled: false, everyMin: 20, windowHours: 4, customMessage: '' });
  assert.deepEqual(N.sanitize({}), { enabled: false, everyMin: 20, windowHours: 4, customMessage: '' });
  assert.deepEqual(N.sanitize(null), { enabled: false, everyMin: 20, windowHours: 4, customMessage: '' });
});

test('customMessage overrides default, supports placeholders, trims and clamps', () => {
  assert.equal(N.message({ windowHours: 4, customMessage: '  Keep going!  ' }), 'Keep going!');
  assert.equal(
    N.message({ windowHours: 3, customMessage: 'Check last {span} ({hours}h), delegate {workers}' }, { workers: 6 }),
    'Check last 3 hours (3h), delegate 6',
  );
  assert.equal(N.message({ windowHours: 1, customMessage: '   ' }), N.message({ windowHours: 1 }));
  assert.equal(N.sanitize({ customMessage: 123 }).customMessage, '');
  assert.equal(N.sanitize({ customMessage: 'a'.repeat(2500) }).customMessage.length, 2000);
});

test('message names the configured window and the keep-working instruction', () => {
  assert.equal(N.message({ windowHours: 4 }), 'Look at your last 4 hours of asks and keep working until goals are truly complete. Use all internal workers; do not stop.');
  assert.equal(N.message({ windowHours: 1 }), 'Look at your last 1 hour of asks and keep working until goals are truly complete. Use all internal workers; do not stop.');
});

test('message with a workers count tells the main worker to delegate', () => {
  assert.equal(N.message({ windowHours: 4 }, { workers: 6 }), 'Look at your last 4 hours of asks and keep working until goals are truly complete. The main worker should not do work; delegate to 6 internal workers. Do not stop.');
  assert.equal(N.message({ windowHours: 4 }, { workers: 'abc' }), N.message({ windowHours: 4 }));
  assert.equal(N.message({ windowHours: 4 }, { workers: 0 }), N.message({ windowHours: 4 }));
});

test('sanitize clamps everyMin and windowHours and rejects bad values', () => {
  assert.equal(N.sanitize({ everyMin: 0 }).everyMin, 1);
  assert.equal(N.sanitize({ everyMin: 9999 }).everyMin, 1440);
  assert.equal(N.sanitize({ everyMin: 'abc' }).everyMin, 20);
  assert.equal(N.sanitize({ everyMin: null }).everyMin, 20);
  assert.equal(N.sanitize({ windowHours: 0 }).windowHours, 1);
  assert.equal(N.sanitize({ windowHours: 99 }).windowHours, 24);
  assert.equal(N.sanitize({ enabled: 'yes' }).enabled, false);
  assert.equal(N.sanitize({ enabled: true }).enabled, true);
});

test('due: disabled never fires; enabled fires after everyMin minutes since last nudge', () => {
  const t0 = 1_000_000;
  assert.equal(N.due({ enabled: false }, t0, t0 + 99 * 60000), false);
  assert.equal(N.due({ enabled: true, everyMin: 20 }, t0, t0 + 19 * 60000), false);
  assert.equal(N.due({ enabled: true, everyMin: 20 }, t0, t0 + 20 * 60000), true);
  assert.equal(N.due({ enabled: true, everyMin: 20 }, 0, t0 + 60 * 60000), false);
});

test('fromStorage/toStorage round-trip the sync keys', () => {
  const stored = N.toStorage({ enabled: true, everyMin: 30, windowHours: 6, customMessage: 'Custom nudge' });
  assert.deepEqual(stored, { nudgeEnabled: true, nudgeEveryMin: 30, nudgeWindowHours: 6, nudgeCustomMessage: 'Custom nudge' });
  assert.deepEqual(N.fromStorage(stored), { enabled: true, everyMin: 30, windowHours: 6, customMessage: 'Custom nudge' });
  assert.deepEqual(N.fromStorage({}), { enabled: false, everyMin: 20, windowHours: 4, customMessage: '' });
});

test('keys used by content and popup are shared constants', () => {
  assert.equal(N.KEYS.enabled, 'nudgeEnabled');
  assert.equal(N.KEYS.everyMin, 'nudgeEveryMin');
  assert.equal(N.KEYS.windowHours, 'nudgeWindowHours');
  assert.equal(N.KEYS.customMessage, 'nudgeCustomMessage');
  assert.equal(N.KEYS.lastAt, 'nudgeLastAt');
  assert.equal(N.STORAGE_AREA, 'sync');
});

test('all four extensions ship identical nudge.js in their content scripts and popup loaders', () => {
  const extDir = path.resolve(SHARED_DIR, '..');
  for (const ext of ['dot-auto-approve', 'duet-auto-approve', 'gemini-agent-auto-approve', 'muse-auto-approve']) {
    const nudge = fs.readFileSync(path.join(extDir, ext, 'nudge.js'), 'utf8');
    assert.equal(nudge, SRC, ext + '/nudge.js matches shared source');
    const manifest = JSON.parse(fs.readFileSync(path.join(extDir, ext, 'manifest.json'), 'utf8'));
    const scripts = manifest.content_scripts.flatMap((c) => c.js);
    assert.ok(scripts.includes('nudge.js'), ext + ' content script loads nudge.js');
    const popup = fs.readFileSync(path.join(extDir, ext, 'popup.html'), 'utf8');
    assert.ok(popup.includes('<script src="nudge.js"></script>'), ext + ' popup loads nudge.js');
    for (const id of ['nudgeEnabled', 'nudgeEveryMin', 'nudgeWindowHours', 'nudgeCustomMessage']) {
      assert.ok(popup.includes('id="' + id + '"'), ext + ' popup has #' + id);
    }
  }
});

test('headless-style mock: content mount sends only after the interval, never renders a toast, and starts the clock on enable', async () => {
  // Minimal DOM/chrome mock for attachContentScript.
  const appended = [];
  const listeners = [];
  const syncStore = {};
  const localStore = {};
  const el = () => {
    const node = { children: [], style: {}, attributes: {}, listeners: {}, textContent: '', id: '', querySelectorAll: () => [], setAttribute(k, v) { this.attributes[k] = v; }, appendChild(c) { this.children.push(c); }, addEventListener(t, f) { this.listeners[t] = f; }, remove() { const i = appended.indexOf(this); if (i >= 0) appended.splice(i, 1); } };
    return node;
  };
  const sendBtn = { tagName: 'BUTTON', isConnected: true, disabled: false, getAttribute: () => null, getBoundingClientRect: () => ({ width: 10, height: 10 }), querySelectorAll: () => [], click() { sendBtn.clicked = true; comp.textContent = ''; } };
  const composerEl = { tagName: 'DIV', isConnected: true, textContent: '', innerText: '', getBoundingClientRect: () => ({ width: 10, height: 10 }), getAttribute: () => null, focus() {}, dispatchEvent() {}, querySelectorAll: () => [] };
  const document = {
    documentElement: { appendChild: (n) => appended.push(n), querySelectorAll: () => [] },
    getElementById: (id) => appended.find((n) => n.id === id) || null,
    createElement: () => el(),
    querySelectorAll: (sel) => (String(sel).includes('contenteditable') ? [composerEl] : String(sel).includes('Send') ? [sendBtn] : []),
  };
  const chrome = {
    storage: {
      sync: { get: (d, cb) => { const v = { ...d, ...syncStore }; if (cb) { cb(v); return; } return Promise.resolve(v); }, set: (o) => Object.assign(syncStore, o) },
      local: { get: (d, cb) => { const v = { ...d, ...localStore }; if (cb) { cb(v); return; } return Promise.resolve(v); }, set: (o) => Object.assign(localStore, o) },
      onChanged: { addListener: (f) => listeners.push(f) },
    },
  };
  // Attach in a sandbox where setInterval is captured so we can tick manually.
  let tick = null;
  let fakeNow = 1_000_000;
  const FakeDate = { now: () => fakeNow };
  const sandbox = { chrome, document, setInterval: (f) => { tick = f; return 1; }, clearInterval: () => {}, window: {}, Date: FakeDate, Number, Math, Promise, Object, Array, getComputedStyle: () => ({ display: 'block', visibility: 'visible', opacity: '1' }), Event: function Event(t) { this.type = t; }, InputEvent: function InputEvent(t) { this.type = t; }, KeyboardEvent: function KeyboardEvent(t) { this.type = t; } };
  vm.runInNewContext(SRC, sandbox);
  const N2 = sandbox.NudgeMode || (() => { throw new Error('NudgeMode global missing'); })();
  const handle = N2.attachContentScript({ marker: 'test-approve' });
  assert.ok(handle, 'returns handle when chrome storage exists');
  await new Promise((r) => setTimeout(r, 0));
  // Clock starts on first run; nothing sent or rendered yet.
  assert.equal(appended.length, 0);
  assert.equal(sendBtn.clicked, undefined);
  assert.equal(typeof localStore.nudgeLastAt, 'number');
  const first = localStore.nudgeLastAt;
  // Advance time and enable -> toast appears once when due.
  fakeNow = first + 20 * 60 * 1000;
  localStore.nudgeLastAt = first;
  syncStore.nudgeEnabled = true;
  listeners.forEach((l) => l({ nudgeEnabled: { newValue: true } }, 'sync'));
  // Re-enabling resets the clock, so force a due state by simulating a stale lastAt via local change event.
  listeners.forEach((l) => l({ nudgeLastAt: { newValue: first } }, 'local'));
  // Now nothing should fire immediately after reset... set lastAt old and tick.
  listeners.forEach((l) => l({ nudgeLastAt: { newValue: first } }, 'local'));
  fakeNow = first + 21 * 60 * 1000;
  localStore.nudgeLastAt = first;
  tick();
  await new Promise((r) => setTimeout(r, 0));
  // No toast element is rendered at all; the sent message is the only feedback.
  assert.equal(appended.length, 0, 'no toast element rendered');
  assert.equal(sendBtn.clicked, true, 'send button clicked');
  assert.match(composerEl.textContent, /last 4 hours of asks/);
  handle.stop();
});


test('attachPopup binds #nudgeEnabled, #nudgeEveryMin, #nudgeWindowHours to sync storage', () => {
  const els = {};
  const el = (id) => (els[id] = els[id] || { id, checked: false, value: '', textContent: '', listeners: {}, addEventListener(t, f) { this.listeners[t] = f; } });
  const syncStore = { nudgeEnabled: true, nudgeEveryMin: 30, nudgeWindowHours: 6 };
  const listeners = [];
  const syncApi = {
    get(d, cb) { cb({ ...d, ...syncStore }); },
    set(o) { const ch = {}; for (const k of Object.keys(o)) { ch[k] = { oldValue: syncStore[k], newValue: o[k] }; syncStore[k] = o[k]; } for (const l of listeners) l(ch, 'sync'); },
  };
  let sentMessage = null;
  const chrome = {
    runtime: { lastError: null },
    tabs: { query: (q, cb) => cb([{ id: 42 }]), sendMessage: (tabId, msg, cb) => { sentMessage = { tabId, msg }; cb({ ok: true, method: 'button' }); } },
    storage: { sync: syncApi, local: { get: (d, cb) => cb({ ...d }), set: () => {} }, onChanged: { addListener: (f) => listeners.push(f) } },
  };
  const document = { getElementById: el, querySelectorAll: () => [] };
  const mod = { exports: {} };
  const vm2 = require('node:vm');
  vm2.runInNewContext(SRC, { module: mod, exports: mod.exports, globalThis: {}, chrome, document, setInterval: () => 1, clearInterval: () => {} });
  const N2 = mod.exports;
  N2.attachPopup();
  assert.equal(els.nudgeEnabled.checked, true);
  assert.equal(els.nudgeEveryMin.value, '30');
  assert.equal(els.nudgeWindowHours.value, '6');
  els.nudgeEnabled.checked = false; els.nudgeEnabled.listeners.change();
  assert.equal(syncStore.nudgeEnabled, false);
  els.nudgeEveryMin.value = '9999'; els.nudgeEveryMin.listeners.change();
  assert.equal(syncStore.nudgeEveryMin, 1440);
  assert.equal(els.nudgeEveryMin.value, '1440');
  els.nudgeWindowHours.value = '0'; els.nudgeWindowHours.listeners.change();
  assert.equal(syncStore.nudgeWindowHours, 1);
  assert.equal(els.nudgeWindowHours.value, '1');
  els.nudgeCustomMessage.value = '  Prioritize P0 alerts  '; els.nudgeCustomMessage.listeners.change();
  assert.equal(syncStore.nudgeCustomMessage, 'Prioritize P0 alerts');
  assert.equal(els.nudgeCustomMessage.value, 'Prioritize P0 alerts');
  // Send now button messages the active tab with the nudge-now type + current customMessage and reports the result.
  els.nudgeSendNow.listeners.click();
  assert.deepEqual(JSON.parse(JSON.stringify(sentMessage)), { tabId: 42, msg: { type: 'nudge-now', customMessage: 'Prioritize P0 alerts' } });
  assert.equal(els.nudgeSendStatus.textContent, 'Sent (Send button).');
});

test('content runtime answers the nudge-now message by sending and replying with the result', async () => {
  const listeners = [];
  const syncStore = { nudgeEnabled: true, nudgeEveryMin: 20, nudgeWindowHours: 4 };
  const localStore = {};
  const comp = { tagName: 'DIV', isConnected: true, textContent: '', innerText: '', getBoundingClientRect: () => ({ width: 10, height: 10 }), getAttribute: () => null, focus() {}, dispatchEvent() {}, querySelectorAll: () => [] };
  const sendBtn = { tagName: 'BUTTON', isConnected: true, disabled: false, getAttribute: () => null, getBoundingClientRect: () => ({ width: 10, height: 10 }), querySelectorAll: () => [], click() { sendBtn.clicked = true; comp.textContent = ''; } };
  const makeNode = () => ({ id: '', style: {}, attributes: {}, children: [], textContent: '', setAttribute(k, v) { this.attributes[k] = v; }, appendChild(c) { this.children.push(c); }, addEventListener() {}, remove() {} });
  const document = {
    documentElement: { querySelectorAll: () => [], appendChild() {} },
    getElementById: () => null,
    createElement: () => makeNode(),
    querySelectorAll: (sel) => (String(sel).includes('contenteditable') ? [comp] : String(sel).includes('Send') ? [sendBtn] : []),
  };
  let onMessage = null;
  const chrome = {
    runtime: { onMessage: { addListener: (f) => { onMessage = f; }, removeListener: () => {} } },
    storage: {
      sync: { get: (d, cb) => { const v = { ...d, ...syncStore }; if (cb) { cb(v); return; } return Promise.resolve(v); } },
      local: { get: (d, cb) => { const v = { ...d, ...localStore }; if (cb) { cb(v); return; } return Promise.resolve(v); }, set: (o) => Object.assign(localStore, o) },
      onChanged: { addListener: (f) => listeners.push(f) },
    },
  };
  const mod = { exports: {} };
  const vm2 = require('node:vm');
  vm2.runInNewContext(SRC, { module: mod, exports: mod.exports, globalThis: {}, chrome, document, setInterval: () => 1, clearInterval: () => {}, getComputedStyle: () => ({ display: 'block', visibility: 'visible', opacity: '1' }), window: {}, Date, Number, Math, Promise, Object, Array, Event: function Event(t) { this.type = t; }, InputEvent: function InputEvent(t) { this.type = t; }, KeyboardEvent: function KeyboardEvent(t) { this.type = t; } });
  const N3 = mod.exports;
  N3.attachContentScript({ marker: 'test-approve' });
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(typeof onMessage, 'function', 'runtime message listener registered');
  const reply = await new Promise((resolve) => {
    const keepAlive = onMessage({ type: 'nudge-now', customMessage: 'Immediate override' }, {}, resolve);
    assert.equal(keepAlive, true, 'sendResponse is async');
  });
  assert.equal(reply.ok, true);
  assert.equal(reply.method, 'button');
  assert.equal(sendBtn.clicked, true);
  // Composer was cleared by the mock send, proving the submit was confirmed.
  assert.equal(comp.textContent, '');
});


test('sendMessage: writes the composer, clicks the send button, and never overwrites a draft', async () => {
  const M = require(path.join(SHARED_DIR, 'nudge-mode.js'));
  const mkDoc = (composerVal, hasButton) => {
    const comp = { tagName: 'DIV', isConnected: true, textContent: composerVal || '', get innerText() { return this.textContent; }, getBoundingClientRect: () => ({ width: 10, height: 10 }), getAttribute: () => null, focus() {}, dispatchEvent(e) { (this.events = this.events || []).push(e.type); if (e && e.type === 'keydown' && e.key === 'Enter') this.textContent = ''; }, querySelectorAll: () => [] };
    const btn = hasButton ? { tagName: 'BUTTON', isConnected: true, disabled: false, getAttribute: () => null, getBoundingClientRect: () => ({ width: 10, height: 10 }), querySelectorAll: () => [], click() { btn.clicked = true; comp.textContent = ''; } } : null;
    return {
      documentElement: { querySelectorAll: () => [] },
      querySelectorAll: (sel) => (sel.includes('contenteditable') ? [comp] : sel.includes('Send') ? (btn ? [btn] : []) : []),
      _comp: comp, _btn: btn,
    };
  };
  global.getComputedStyle = () => ({ display: 'block', visibility: 'visible', opacity: '1' });
  let d = mkDoc('', true); global.document = d;
  let r = await M.sendMessage({}, 'hello');
  assert.equal(r.ok, true); assert.equal(r.method, 'button');
  // The mock site clears the composer on send, so confirmation passes and the text is gone.
  assert.equal(d._comp.textContent, ''); assert.equal(d._btn.clicked, true);
  d = mkDoc('draft in progress', true); global.document = d;
  r = await M.sendMessage({}, 'hello');
  assert.equal(r.ok, false); assert.equal(r.reason, 'composer draft');
  assert.equal(d._comp.textContent, 'draft in progress');
  d = mkDoc('', false); global.document = d;
  r = await M.sendMessage({ sendButtonSelectors: ['button.never'] }, 'hello');
  assert.equal(r.ok, true); assert.equal(r.method, 'enter');
  assert.ok(d._comp.events.includes('keydown'));
  // A send button that is disabled at first and enables a bit later is clicked once enabled.
  const comp2 = { tagName: 'DIV', isConnected: true, textContent: '', get innerText() { return this.textContent; }, getBoundingClientRect: () => ({ width: 10, height: 10 }), getAttribute: () => null, focus() {}, dispatchEvent() {}, querySelectorAll: () => [] };
  const btn2 = { tagName: 'BUTTON', isConnected: true, disabled: true, getAttribute: () => null, getBoundingClientRect: () => ({ width: 10, height: 10 }), querySelectorAll: () => [], click() { btn2.clicked = true; comp2.textContent = ''; } };
  global.document = { documentElement: { querySelectorAll: () => [] }, querySelectorAll: (sel) => (sel.includes('contenteditable') ? [comp2] : sel.includes('Send') ? [btn2] : []), getElementById: () => null, createElement: () => ({}) };
  setTimeout(() => { btn2.disabled = false; }, 150);
  r = await M.sendMessage({}, 'delayed');
  assert.equal(r.ok, true); assert.equal(r.method, 'button'); assert.equal(btn2.clicked, true);
  delete global.document; delete global.getComputedStyle;
});
