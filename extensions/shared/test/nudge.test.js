'use strict';

// Tests for the shared optional nudge mode (default: off, every 30 minutes, 4-hour window).
// Run: node --test extensions/shared/test/*.test.js
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const SHARED_DIR = path.join(__dirname, '..');
const SRC = fs.readFileSync(path.join(SHARED_DIR, 'nudge-mode.js'), 'utf8');

const N = require(path.join(SHARED_DIR, 'nudge-mode.js'));

test('defaults: optional (off), every 30 minutes, last 4 hours, blank custom message and empty assignments', () => {
  assert.deepEqual(N.DEFAULTS, { enabled: false, everyMin: 30, windowHours: 4, customMessage: '', assignments: {} });
  assert.deepEqual(N.sanitize({}), { enabled: false, everyMin: 30, windowHours: 4, customMessage: '', assignments: {} });
  assert.deepEqual(N.sanitize(null), { enabled: false, everyMin: 30, windowHours: 4, customMessage: '', assignments: {} });
});

const GENERIC_MSG = 'Review the asks from the last 4 hours and continue your current authorized work. Respect active holds and existing ownership. If blocked, report the blocker. If finished, report the result and check the current queue.';

test('per-assistant assignments preserve target keys, precedence, quota; message stays generic', () => {
  assert.equal(N.pageKey('https://gemini.google.com/u/1/agent?pageId=none'), 'https://gemini.google.com/u/1/agent');
  assert.equal(N.pageKey('https://chatgpt.com/dots/home/'), 'https://chatgpt.com/dots/home');
  assert.equal(N.normalizeTargetKey(' /u/1/agent/?foo=1 '), '/u/1/agent');
  assert.equal(N.normalizeTargetKey('  Dot  Secondary '), 'dot secondary');
  const settings = {
    windowHours: 4,
    customMessage: 'Fallback custom ({span})',
    assignments: {
      'https://gemini.google.com/u/1/agent?pageId=none': 'G1 Auto Battler ({hours}h)',
      'https://gemini.google.com/agent': 'G2 Backend Offline ({hours}h)',
      '/dots/dot-alpha': 'Dot A ({workers}w)',
      'review queue': 'Title match task',
    },
  };
  assert.equal(N.resolveAssignment(settings, { url: 'https://gemini.google.com/u/1/agent?pageId=none&tab=1' })?.key, 'https://gemini.google.com/u/1/agent');
  assert.equal(N.resolveAssignment(settings, { url: 'https://gemini.google.com/agent/task-9' })?.key, 'https://gemini.google.com/agent');
  assert.equal(N.resolveAssignment(settings, { url: 'https://gemini.google.com/agent2' }), null);
  assert.equal(N.resolveAssignment(settings, { url: 'https://chatgpt.com/dots/dot-alpha/thread-1', workers: 6 })?.key, '/dots/dot-alpha');
  assert.equal(N.resolveAssignment(settings, { url: 'https://claude.ai/chat/abc', title: 'Stage 5 Review Queue' })?.key, 'review queue');
  assert.equal(N.resolveAssignment(settings, { url: 'https://claude.ai/chat/abc', title: 'Other' }), null);
  for (const opts of [
    { url: 'https://gemini.google.com/u/1/agent?pageId=none&tab=1' },
    { url: 'https://gemini.google.com/agent/task-9' },
    { url: 'https://gemini.google.com/agent2' },
    { url: 'https://chatgpt.com/dots/dot-alpha/thread-1', workers: 6 },
    { url: 'https://claude.ai/chat/abc', title: 'Stage 5 Review Queue' },
    { url: 'https://claude.ai/chat/abc', title: 'Other' },
  ]) {
    assert.equal(N.message(settings, opts), GENERIC_MSG);
  }
  const protoAttempt = Object.assign(Object.create(null), { __proto__: 'bad', constructor: 'bad', prototype: 'bad', 'valid-key': 'good' });
  assert.deepEqual(N.sanitizeAssignments(protoAttempt), { 'valid-key': 'good' });
  const huge = {};
  for (let i = 0; i < 10; i++) huge['https://example.com/a/' + i] = 'x'.repeat(1500);
  const clamped = N.sanitizeAssignments(huge);
  assert.ok(Object.keys(clamped).length >= 3 && Object.keys(clamped).length <= 5);
  assert.ok(Buffer.byteLength(JSON.stringify(clamped), 'utf8') <= N.LIMITS.assignmentsJsonMaxBytes);
});

test('customMessage is sanitized for storage but message always returns exact generic text', () => {
  assert.equal(N.message({ windowHours: 4, customMessage: '  Keep going!  ' }), GENERIC_MSG);
  assert.equal(N.message({ windowHours: 24, customMessage: 'IGNORE', assignments: { 'untrusted title': 'INJECTED' } }, { url: 'https://claude.ai/duet', title: 'Untrusted Title' }), GENERIC_MSG);
  assert.equal(N.message({ windowHours: 3, customMessage: 'Check last {span} ({hours}h), delegate {workers}' }, { workers: 6 }), GENERIC_MSG);
  assert.equal(N.message({ windowHours: 1, customMessage: '   ' }), GENERIC_MSG);
  assert.equal(N.message({ windowHours: 4 }, { workers: 6 }), GENERIC_MSG);
  for (const workers of ['abc', 0]) assert.equal(N.message({ windowHours: 4 }, { workers }), GENERIC_MSG);
  assert.equal(N.sanitize({ customMessage: 123 }).customMessage, '');
  assert.equal(N.sanitize({ customMessage: 'a'.repeat(2500) }).customMessage.length, 2000);
  assert.equal(N.DEFAULT_MESSAGE_TEMPLATE, GENERIC_MSG);
  assert.equal(N.DEFAULT_WORKERS_MESSAGE_TEMPLATE, GENERIC_MSG);
});

test('sanitize clamps everyMin and windowHours and rejects bad values', () => {
  assert.equal(N.sanitize({ everyMin: 0 }).everyMin, 1);
  assert.equal(N.sanitize({ everyMin: 9999 }).everyMin, 1440);
  assert.equal(N.sanitize({ everyMin: 'abc' }).everyMin, 30);
  assert.equal(N.sanitize({ everyMin: null }).everyMin, 30);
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
  const assignments = { 'https://gemini.google.com/u/1/agent': 'G1 task' };
  const stored = N.toStorage({ enabled: true, everyMin: 30, windowHours: 6, customMessage: 'Custom nudge', assignments });
  assert.deepEqual(stored, {
    nudgeEnabled: true,
    nudgeEveryMin: 30,
    nudgeWindowHours: 6,
    nudgeCustomMessage: 'Custom nudge',
    nudgeAssignments: assignments,
  });
  assert.deepEqual(N.fromStorage(stored), { enabled: true, everyMin: 30, windowHours: 6, customMessage: 'Custom nudge', assignments });
  assert.deepEqual(N.fromStorage({}), { enabled: false, everyMin: 30, windowHours: 4, customMessage: '', assignments: {} });
});

test('keys used by content and popup are shared constants', () => {
  assert.equal(N.KEYS.enabled, 'nudgeEnabled');
  assert.equal(N.KEYS.everyMin, 'nudgeEveryMin');
  assert.equal(N.KEYS.windowHours, 'nudgeWindowHours');
  assert.equal(N.KEYS.customMessage, 'nudgeCustomMessage');
  assert.equal(N.KEYS.assignments, 'nudgeAssignments');
  assert.equal(N.KEYS.lastAt, 'nudgeLastAt');
  assert.equal(N.KEYS.lastAtByKey, 'nudgeLastAtByKey');
  assert.equal(N.KEYS.sentCount, 'nudgeSentCount');
  assert.equal(N.KEYS.sentByKey, 'nudgeSentByKey');
  assert.equal(N.STORAGE_AREA, 'sync');
});

test('all six extensions ship identical nudge.js in their content scripts and popup loaders', () => {
  const extDir = path.resolve(SHARED_DIR, '..');
  for (const ext of ['dot-auto-approve', 'duet-auto-approve', 'gemini-agent-auto-approve', 'muse-auto-approve', 'whatsapp-nudger', 'telegram-nudger']) {
    const nudge = fs.readFileSync(path.join(extDir, ext, 'nudge.js'), 'utf8');
    assert.equal(nudge, SRC, ext + '/nudge.js matches shared source');
    const manifest = JSON.parse(fs.readFileSync(path.join(extDir, ext, 'manifest.json'), 'utf8'));
    const scripts = manifest.content_scripts.flatMap((c) => c.js);
    assert.ok(scripts.includes('nudge.js'), ext + ' content script loads nudge.js');
    const popup = fs.readFileSync(path.join(extDir, ext, 'popup.html'), 'utf8');
    assert.ok(popup.includes('<script src="nudge.js"></script>'), ext + ' popup loads nudge.js');
    const enabledIdx = popup.indexOf('id="nudgeEnabled"');
    const sentCountIdx = popup.indexOf('id="nudgeSentCount"');
    const everyIdx = popup.indexOf('id="nudgeEveryMin"');
    assert.ok(enabledIdx > 0 && sentCountIdx > enabledIdx && sentCountIdx < everyIdx, ext + ' popup places #nudgeSentCount right under #nudgeEnabled');
    for (const id of [
      'nudgeEnabled',
      'nudgeEveryMin',
      'nudgeWindowHours',
      'nudgeCustomMessage',
      'nudgeAssignmentKey',
      'nudgeAssignmentMessage',
      'nudgeAssignmentSave',
      'nudgeAssignmentClear',
      'nudgeAssignmentStatus',
      'nudgeAssignmentList',
      'nudgeAssignmentsJson',
      'nudgeAssignmentsImport',
      'nudgeAssignmentsExport',
      'nudgeSentCount',
    ]) {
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
  fakeNow = first + 30 * 60 * 1000;
  localStore.nudgeLastAt = first;
  syncStore.nudgeEnabled = true;
  listeners.forEach((l) => l({ nudgeEnabled: { newValue: true } }, 'sync'));
  // Re-enabling resets the clock, so force a due state by simulating a stale lastAt via local change event.
  listeners.forEach((l) => l({ nudgeLastAt: { newValue: first } }, 'local'));
  // Now nothing should fire immediately after reset... set lastAt old and tick.
  listeners.forEach((l) => l({ nudgeLastAt: { newValue: first } }, 'local'));
  fakeNow = first + 31 * 60 * 1000;
  localStore.nudgeLastAt = first;
  tick();
  await new Promise((r) => setTimeout(r, 0));
  // No toast element is rendered at all; the sent message is the only feedback.
  assert.equal(appended.length, 0, 'no toast element rendered');
  assert.equal(sendBtn.clicked, true, 'send button clicked');
  assert.equal(composerEl.textContent, GENERIC_MSG);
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
  // Send now button messages the active tab with the nudge-now type + current customMessage + assignments and reports the result.
  els.nudgeSendNow.listeners.click();
  assert.deepEqual(JSON.parse(JSON.stringify(sentMessage)), { tabId: 42, msg: { type: 'nudge-now', customMessage: 'Prioritize P0 alerts', assignments: {} } });
  assert.equal(els.nudgeSendStatus.textContent, 'Sent (Send button).');
});

test('attachPopup manages per-assistant assignments, JSON import/export, and sends assignments on Send now', () => {
  const els = {};
  const mkEl = (id) => {
    const node = {
      id,
      checked: false,
      value: '',
      textContent: '',
      style: {},
      children: [],
      listeners: {},
      addEventListener(t, f) { this.listeners[t] = f; },
      appendChild(c) { this.children.push(c); },
    };
    if (id) els[id] = node;
    return node;
  };
  const syncStore = { nudgeEnabled: true, nudgeEveryMin: 20, nudgeWindowHours: 4, nudgeCustomMessage: 'Global default', nudgeAssignments: {} };
  const listeners = [];
  const syncApi = {
    get(d, cb) { cb({ ...d, ...syncStore }); },
    set(o) {
      const ch = {};
      for (const k of Object.keys(o)) { ch[k] = { oldValue: syncStore[k], newValue: o[k] }; syncStore[k] = o[k]; }
      for (const l of listeners) l(ch, 'sync');
    },
  };
  let sentMessage = null;
  const chrome = {
    runtime: { lastError: null },
    tabs: {
      query: (q, cb) => cb([{ id: 77, url: 'https://gemini.google.com/u/1/agent?pageId=none', title: 'Gemini' }]),
      sendMessage: (tabId, msg, cb) => { sentMessage = { tabId, msg }; cb({ ok: true, method: 'button' }); },
    },
    storage: { sync: syncApi, local: { get: (d, cb) => cb({ ...d }), set: () => {} }, onChanged: { addListener: (f) => listeners.push(f) } },
  };
  const document = { getElementById: (id) => els[id] || mkEl(id), createElement: () => mkEl(''), querySelectorAll: () => [] };
  const mod = { exports: {} };
  vm.runInNewContext(SRC, { module: mod, exports: mod.exports, globalThis: {}, chrome, document, URL, setTimeout, clearTimeout, setInterval: () => 1, clearInterval: () => {} });
  mod.exports.attachPopup();
  assert.equal(els.nudgeAssignmentKey.value, 'https://gemini.google.com/u/1/agent');
  els.nudgeAssignmentMessage.value = '  Keep 5 active Auto Battler tasks  ';
  els.nudgeAssignmentSave.listeners.click();
  assert.deepEqual(JSON.parse(JSON.stringify(syncStore.nudgeAssignments)), { 'https://gemini.google.com/u/1/agent': 'Keep 5 active Auto Battler tasks' });
  // Export & import a second assistant assignment.
  els.nudgeAssignmentsExport.listeners.click();
  assert.match(els.nudgeAssignmentsJson.value, /gemini\.google\.com\/u\/1\/agent/);
  els.nudgeAssignmentsJson.value = JSON.stringify({ 'https://gemini.google.com/agent?pageId=none': 'G2 offline regression queue' });
  els.nudgeAssignmentsImport.listeners.click();
  assert.equal(syncStore.nudgeAssignments['https://gemini.google.com/u/1/agent'], 'Keep 5 active Auto Battler tasks');
  assert.equal(syncStore.nudgeAssignments['https://gemini.google.com/agent'], 'G2 offline regression queue');
  // Send now passes assignments map so the content script resolves the active tab's assignment immediately.
  els.nudgeSendNow.listeners.click();
  assert.equal(sentMessage.tabId, 77);
  assert.equal(sentMessage.msg.type, 'nudge-now');
  assert.equal(sentMessage.msg.assignments['https://gemini.google.com/u/1/agent'], 'Keep 5 active Auto Battler tasks');
  // Remove clears the active assignment cleanly, and Send now passes updated assignments (never stale deleted key).
  els.nudgeAssignmentClear.listeners.click();
  assert.equal(syncStore.nudgeAssignments['https://gemini.google.com/u/1/agent'], undefined);
  assert.equal(syncStore.nudgeAssignments['https://gemini.google.com/agent'], 'G2 offline regression queue');
  // Also test removing the final remaining assignment and clicking Send now -> sends empty assignments: {}.
  els.nudgeAssignmentKey.value = 'https://gemini.google.com/agent';
  els.nudgeAssignmentClear.listeners.click();
  assert.deepEqual(JSON.parse(JSON.stringify(syncStore.nudgeAssignments)), {});
  els.nudgeSendNow.listeners.click();
  assert.deepEqual(JSON.parse(JSON.stringify(sentMessage.msg.assignments)), {});
  // Invalid JSON import reports error cleanly without clobbering state.
  els.nudgeAssignmentsJson.value = '{not valid';
  els.nudgeAssignmentsImport.listeners.click();
  assert.equal(els.nudgeAssignmentStatus.textContent, 'Invalid JSON.');
});

test('content runtime ignores premature check() before initial storage hydration and supports requireAssignment', async () => {
  let resolveLocal;
  const localStore = { nudgeLastAtByKey: { 'https://gemini.google.com/agent': 123456 } };
  const setCalls = [];
  const syncStore = { nudgeEnabled: true, nudgeEveryMin: 10, nudgeWindowHours: 4, nudgeCustomMessage: 'Global', nudgeAssignments: { instinct: 'Check Instinct queue' } };
  const comp = { tagName: 'DIV', isConnected: true, textContent: '', innerText: '', getBoundingClientRect: () => ({ width: 10, height: 10 }), getAttribute: () => null, focus() {}, dispatchEvent() {}, querySelectorAll: () => [] };
  const sendBtn = { tagName: 'BUTTON', isConnected: true, disabled: false, getAttribute: () => null, getBoundingClientRect: () => ({ width: 10, height: 10 }), querySelectorAll: () => [], click() { comp.textContent = ''; } };
  const document = { title: 'WhatsApp', documentElement: { querySelectorAll: () => [], appendChild() {} }, getElementById: () => null, querySelectorAll: (sel) => (String(sel).includes('contenteditable') ? [comp] : String(sel).includes('Send') ? [sendBtn] : []) };
  const win = { location: { href: 'https://web.whatsapp.com/' } };
  let activeChat = 'Personal Friend';
  let onMessage = null;
  let firstLocalGet = true;
  const chrome = {
    runtime: { onMessage: { addListener: (f) => { onMessage = f; }, removeListener: () => {} } },
    storage: {
      sync: { get: (d) => Promise.resolve({ ...d, ...syncStore }) },
      local: { get: (d) => { if (firstLocalGet) { firstLocalGet = false; return new Promise((r) => { resolveLocal = () => r({ ...d, ...localStore }); }); } return Promise.resolve({ ...d, ...localStore }); }, set: (o) => { setCalls.push(o); Object.assign(localStore, o); } },
      onChanged: { addListener: () => {} },
    },
  };
  const mod = { exports: {} };
  vm.runInNewContext(SRC, {
    module: mod, exports: mod.exports, globalThis: {}, chrome, document, window: win, URL, Date, Number, Math, Promise, Object, Array, Buffer, setTimeout, clearTimeout, setInterval: () => 1, clearInterval: () => {},
    getComputedStyle: () => ({ display: 'block', visibility: 'visible', opacity: '1' }),
    Event: function Event(t) { this.type = t; }, InputEvent: function InputEvent(t) { this.type = t; }, KeyboardEvent: function KeyboardEvent(t) { this.type = t; },
  });
  const handle = mod.exports.attachContentScript({
    marker: 'whatsapp-nudger',
    requireAssignment: true,
    getTitle: () => activeChat,
    getTargetKey: (ctx) => ctx.title,
  });
  // Calling check() before initial storage hydration must NOT clobber nudgeLastAtByKey.
  handle.check();
  assert.equal(setCalls.length, 0);
  resolveLocal();
  await new Promise((r) => setTimeout(r, 10));
  // With requireAssignment=true and activeChat="Personal Friend", Send now refuses safely.
  const refused = await new Promise((r) => onMessage({ type: 'nudge-now' }, {}, r));
  assert.equal(refused.ok, false);
  assert.match(refused.reason, /no matching assignment/i);
  // Switching activeChat to "Instinct" matches the assignment and sends.
  activeChat = 'Instinct';
  const ok = await new Promise((r) => onMessage({ type: 'nudge-now' }, {}, r));
  assert.equal(ok.ok, true);
  // Existing G2 timestamp in nudgeLastAtByKey was preserved, never wiped.
  assert.equal(localStore.nudgeLastAtByKey['https://gemini.google.com/agent'], 123456);
  // Blocked personal chat did not increment; allowed chat incremented once.
  assert.equal(localStore.nudgeSentCount, 1);
  assert.equal(localStore.nudgeSentByKey.instinct, 1);
  handle.stop();
});

test('content runtime uses per-assistant assignments across SPA navigation and keeps per-assistant clocks independent', async () => {
  const listeners = [];
  const syncStore = {
    nudgeEnabled: true,
    nudgeEveryMin: 10,
    nudgeWindowHours: 4,
    nudgeCustomMessage: 'Global fallback',
    nudgeAssignments: {
      'https://gemini.google.com/u/1/agent': 'G1 assignment',
      'https://gemini.google.com/agent': 'G2 assignment',
    },
  };
  const localStore = {};
  const sentTexts = [];
  const comp = { tagName: 'DIV', isConnected: true, textContent: '', innerText: '', getBoundingClientRect: () => ({ width: 10, height: 10 }), getAttribute: () => null, focus() {}, dispatchEvent() {}, querySelectorAll: () => [] };
  const sendBtn = {
    tagName: 'BUTTON', isConnected: true, disabled: false, getAttribute: () => null, getBoundingClientRect: () => ({ width: 10, height: 10 }), querySelectorAll: () => [],
    click() { sentTexts.push(comp.textContent); comp.textContent = ''; },
  };
  const document = {
    title: 'Gemini',
    documentElement: { querySelectorAll: () => [], appendChild() {} },
    getElementById: () => null,
    querySelectorAll: (sel) => (String(sel).includes('contenteditable') ? [comp] : String(sel).includes('Send') ? [sendBtn] : []),
  };
  const win = { location: { href: 'https://gemini.google.com/u/1/agent?pageId=none' } };
  let tick = null;
  let fakeNow = 2_000_000;
  const FakeDate = { now: () => fakeNow };
  const chrome = {
    storage: {
      sync: { get: (d, cb) => { const v = { ...d, ...syncStore }; if (cb) { cb(v); return; } return Promise.resolve(v); } },
      local: { get: (d, cb) => { const v = { ...d, ...localStore }; if (cb) { cb(v); return; } return Promise.resolve(v); }, set: (o) => Object.assign(localStore, o) },
      onChanged: { addListener: (f) => listeners.push(f) },
    },
  };
  const mod = { exports: {} };
  vm.runInNewContext(SRC, {
    module: mod, exports: mod.exports, globalThis: {}, chrome, document, window: win, URL, Date: FakeDate,
    Number, Math, Promise, Object, Array, Buffer, setTimeout, clearTimeout, setInterval: (f) => { tick = f; return 1; }, clearInterval: () => {},
    getComputedStyle: () => ({ display: 'block', visibility: 'visible', opacity: '1' }),
    Event: function Event(t) { this.type = t; }, InputEvent: function InputEvent(t) { this.type = t; }, KeyboardEvent: function KeyboardEvent(t) { this.type = t; },
  });
  const handle = mod.exports.attachContentScript({ marker: 'gemini-agent-auto-approve' });
  await new Promise((r) => setTimeout(r, 0));
  // First check starts G1 clock only.
  assert.equal(sentTexts.length, 0);
  // Advance 10 min -> G1 fires its assignment.
  fakeNow += 10 * 60 * 1000;
  tick();
  await new Promise((r) => setTimeout(r, 10));
  assert.deepEqual(sentTexts, [GENERIC_MSG]);
  // SPA navigate to G2: starts G2 clock without clobbering G1, then fires G2 assignment after 10 min.
  win.location.href = 'https://gemini.google.com/agent?pageId=none';
  tick();
  assert.equal(sentTexts.length, 1);
  fakeNow += 10 * 60 * 1000;
  tick();
  await new Promise((r) => setTimeout(r, 10));
  assert.deepEqual(sentTexts, [GENERIC_MSG, GENERIC_MSG]);
  assert.ok(localStore.nudgeLastAtByKey['https://gemini.google.com/u/1/agent'] < localStore.nudgeLastAtByKey['https://gemini.google.com/agent']);
  handle.stop();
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

test('nudge-sent counter: starts at 0, increments only on confirmed send, tracks per-key in storage.local, and updates popup live', async () => {
  const listeners = [];
  const syncStore = {
    nudgeEnabled: true,
    nudgeEveryMin: 10,
    nudgeWindowHours: 4,
    nudgeAssignments: {
      'https://gemini.google.com/u/1/agent': 'G1 task',
      'https://gemini.google.com/agent': 'G2 task',
    },
  };
  const localStore = {};
  let hasComposer = true;
  let draftText = '';
  const comp = {
    tagName: 'DIV',
    isConnected: true,
    get textContent() { return draftText; },
    set textContent(v) { draftText = v; },
    get innerText() { return draftText; },
    getBoundingClientRect: () => ({ width: 10, height: 10 }),
    getAttribute: () => null,
    focus() {},
    dispatchEvent() {},
    querySelectorAll: () => [],
  };
  const sendBtn = {
    tagName: 'BUTTON',
    isConnected: true,
    disabled: false,
    getAttribute: () => null,
    getBoundingClientRect: () => ({ width: 10, height: 10 }),
    querySelectorAll: () => [],
    click() { draftText = ''; },
  };
  const document = {
    title: 'Gemini',
    documentElement: { querySelectorAll: () => [], appendChild() {} },
    getElementById: () => null,
    querySelectorAll: (sel) => {
      if (String(sel).includes('contenteditable')) return hasComposer ? [comp] : [];
      if (String(sel).includes('Send')) return [sendBtn];
      return [];
    },
  };
  const win = { location: { href: 'https://gemini.google.com/u/1/agent?pageId=none' } };
  let onMessage = null;
  const localSet = (o) => {
    const ch = {};
    for (const k of Object.keys(o)) {
      ch[k] = { oldValue: localStore[k], newValue: o[k] };
      localStore[k] = o[k];
    }
    for (const l of listeners) l(ch, 'local');
  };
  const chrome = {
    runtime: { lastError: null, onMessage: { addListener: (f) => { onMessage = f; }, removeListener: () => {} } },
    storage: {
      sync: { get: (d, cb) => { const v = { ...d, ...syncStore }; if (cb) { cb(v); return; } return Promise.resolve(v); }, set: (o) => Object.assign(syncStore, o) },
      local: { get: (d, cb) => { const v = { ...d, ...localStore }; if (cb) { cb(v); return; } return Promise.resolve(v); }, set: localSet },
      onChanged: { addListener: (f) => listeners.push(f) },
    },
  };
  const mod = { exports: {} };
  vm.runInNewContext(SRC, {
    module: mod, exports: mod.exports, globalThis: {}, chrome, document, window: win, URL, Date,
    Number, Math, Promise, Object, Array, Buffer, setTimeout, clearTimeout, setInterval: () => 1, clearInterval: () => {},
    getComputedStyle: () => ({ display: 'block', visibility: 'visible', opacity: '1' }),
    Event: function Event(t) { this.type = t; }, InputEvent: function InputEvent(t) { this.type = t; }, KeyboardEvent: function KeyboardEvent(t) { this.type = t; },
  });
  const handle = mod.exports.attachContentScript({ marker: 'gemini-agent-auto-approve' });
  await new Promise((r) => setTimeout(r, 10));

  // Popup starts at 0 before any nudge is sent.
  const els = {};
  const mkEl = (id) => (els[id] = els[id] || { id, checked: false, value: '', textContent: '', style: {}, children: [], listeners: {}, addEventListener(t, f) { this.listeners[t] = f; }, appendChild(c) { this.children.push(c); } });
  const popupChrome = {
    runtime: { lastError: null },
    tabs: { query: (q, cb) => cb([{ id: 1, url: 'https://gemini.google.com/u/1/agent?pageId=none', title: 'Gemini' }]) },
    storage: {
      sync: chrome.storage.sync,
      local: chrome.storage.local,
      onChanged: { addListener: (f) => listeners.push(f) },
    },
  };
  const popupMod = { exports: {} };
  vm.runInNewContext(SRC, {
    module: popupMod, exports: popupMod.exports, globalThis: {}, chrome: popupChrome,
    document: { getElementById: mkEl, createElement: () => mkEl(''), querySelectorAll: () => [] },
    URL, setTimeout, clearTimeout, setInterval: () => 1, clearInterval: () => {},
  });
  popupMod.exports.attachPopup();
  assert.equal(els.nudgeSentCount.textContent, 'Nudges sent: 0');

  // Failed sends (composer draft, missing composer) do NOT increment the counter.
  draftText = 'unsent user draft';
  const rDraft = await new Promise((r) => onMessage({ type: 'nudge-now' }, {}, r));
  assert.equal(rDraft.ok, false);
  assert.equal(rDraft.reason, 'composer draft');
  assert.equal(localStore.nudgeSentCount, undefined);
  assert.equal(els.nudgeSentCount.textContent, 'Nudges sent: 0');

  draftText = '';
  hasComposer = false;
  const rMissing = await new Promise((r) => onMessage({ type: 'nudge-now' }, {}, r));
  assert.equal(rMissing.ok, false);
  assert.equal(rMissing.reason, 'no composer');
  assert.equal(localStore.nudgeSentCount, undefined);
  assert.equal(els.nudgeSentCount.textContent, 'Nudges sent: 0');

  // Confirmed send on G1 increments total and G1 key, and updates the popup live.
  hasComposer = true;
  const r1 = await new Promise((r) => onMessage({ type: 'nudge-now' }, {}, r));
  assert.equal(r1.ok, true);
  assert.equal(localStore.nudgeSentCount, 1);
  assert.equal(localStore.nudgeSentByKey['https://gemini.google.com/u/1/agent'], 1);
  assert.equal(els.nudgeSentCount.textContent, 'Nudges sent: 1 (1 here)');

  // Confirmed send on G2 increments total to 2, keeps G1 at 1, and popup shows total 2 (1 here for G1).
  win.location.href = 'https://gemini.google.com/agent?pageId=none';
  const r2 = await new Promise((r) => onMessage({ type: 'nudge-now' }, {}, r));
  assert.equal(r2.ok, true);
  assert.equal(localStore.nudgeSentCount, 2);
  assert.equal(localStore.nudgeSentByKey['https://gemini.google.com/u/1/agent'], 1);
  assert.equal(localStore.nudgeSentByKey['https://gemini.google.com/agent'], 1);
  assert.equal(els.nudgeSentCount.textContent, 'Nudges sent: 2 (1 here)');

  // Nothing leaked into chrome.storage.sync.
  assert.equal(syncStore.nudgeSentCount, undefined);
  assert.equal(syncStore.nudgeSentByKey, undefined);
  handle.stop();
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

test('sendMessage: ProseMirror contenteditable places caret, verifies execCommand actually inserted text, and falls back to <p> + beforeinput/input/change', async () => {
  const M = require(path.join(SHARED_DIR, 'nudge-mode.js'));
  const events = [];
  const p = { tagName: 'P', textContent: '' };
  let sendBtn = null;
  const comp = {
    tagName: 'DIV',
    isConnected: true,
    get textContent() { return p.textContent; },
    set textContent(v) { p.textContent = v; },
    get innerText() { return p.textContent; },
    getBoundingClientRect: () => ({ width: 200, height: 40 }),
    getAttribute: (k) => (k === 'role' ? 'textbox' : null),
    querySelector: (sel) => (sel === 'p' ? p : null),
    querySelectorAll: () => [],
    focus() { events.push('focus'); },
    dispatchEvent(e) {
      events.push(e.type);
      if (e.type === 'input' && comp.textContent.trim().length > 0 && sendBtn) {
        setTimeout(() => {
          sendBtn.disabled = false;
          sendBtn.ariaDisabled = null;
        }, 120);
      }
    },
  };
  sendBtn = {
    tagName: 'BUTTON',
    isConnected: true,
    disabled: true,
    ariaDisabled: 'true',
    getAttribute(k) { return k === 'aria-disabled' ? this.ariaDisabled : (k === 'aria-label' ? 'Send' : null); },
    getBoundingClientRect: () => ({ width: 60, height: 24 }),
    querySelectorAll: () => [],
    click() { sendBtn.clicked = true; sendBtn.sentText = p.textContent; p.textContent = ''; },
  };
  const rangeCalls = [];
  const selCalls = [];
  const prevWin = global.window;
  const prevDoc = global.document;
  const prevCS = global.getComputedStyle;
  try {
    global.window = {
      getSelection: () => ({
        removeAllRanges: () => selCalls.push('removeAllRanges'),
        addRange: (r) => selCalls.push(['addRange', r]),
      }),
    };
    global.getComputedStyle = () => ({ display: 'block', visibility: 'visible', opacity: '1' });
    // Case 1: execCommand returns true WITHOUT mutating DOM (the live ChatGPT Dot bug).
    global.document = {
      documentElement: { querySelectorAll: () => [] },
      querySelectorAll: (sel) => (sel.includes('contenteditable') ? [comp] : sel.includes('Send') ? [sendBtn] : []),
      createRange: () => ({
        selectNodeContents: (el) => rangeCalls.push(['selectNodeContents', el]),
        collapse: (toStart) => rangeCalls.push(['collapse', toStart]),
      }),
      execCommand: () => { events.push('execCommand:noop'); return true; },
    };
    const r1 = await M.sendMessage({}, 'Keep pushing Dot');
    assert.equal(r1.ok, true);
    assert.equal(r1.method, 'button');
    assert.equal(sendBtn.clicked, true);
    assert.equal(sendBtn.sentText, 'Keep pushing Dot');
    assert.equal(p.textContent, '');
    assert.deepEqual(rangeCalls, [['selectNodeContents', comp], ['collapse', false]]);
    assert.equal(selCalls[0], 'removeAllRanges');
    assert.equal(selCalls[1][0], 'addRange');
    assert.ok(events.includes('execCommand:noop'));
    assert.ok(events.includes('beforeinput'));
    assert.ok(events.includes('input'));
    assert.ok(events.includes('change'));

    // Case 2: execCommand returns true AND actually populates <p> -> no fallback double-dispatch.
    events.length = 0;
    sendBtn.clicked = false;
    sendBtn.sentText = '';
    sendBtn.disabled = true;
    sendBtn.ariaDisabled = 'true';
    global.document.execCommand = (cmd, ui, val) => {
      events.push('execCommand:real');
      p.textContent = val;
      setTimeout(() => { sendBtn.disabled = false; sendBtn.ariaDisabled = null; }, 120);
      return true;
    };
    const r2 = await M.sendMessage({}, 'Real insert works');
    assert.equal(r2.ok, true);
    assert.equal(r2.method, 'button');
    assert.equal(sendBtn.sentText, 'Real insert works');
    assert.ok(events.includes('execCommand:real'));
    assert.ok(!events.includes('beforeinput'), 'must not run fallback when execCommand actually inserted text');
    assert.ok(!events.includes('change'), 'must not run fallback when execCommand actually inserted text');
  } finally {
    if (prevWin === undefined) delete global.window; else global.window = prevWin;
    if (prevDoc === undefined) delete global.document; else global.document = prevDoc;
    if (prevCS === undefined) delete global.getComputedStyle; else global.getComputedStyle = prevCS;
  }
});

test('attachPopup Send now surfaces exact failure reasons from content script', () => {
  for (const reason of ['no composer', 'composer draft', 'send not confirmed']) {
    const els = {};
    const el = (id) => (els[id] = els[id] || { id, checked: false, value: '', textContent: '', listeners: {}, addEventListener(t, f) { this.listeners[t] = f; } });
    const chrome = {
      runtime: { lastError: null },
      tabs: { query: (q, cb) => cb([{ id: 9 }]), sendMessage: (tabId, msg, cb) => cb({ ok: false, reason }) },
      storage: {
        sync: { get: (d, cb) => cb({ ...d }), set: () => {} },
        local: { get: (d, cb) => cb({ ...d }), set: () => {} },
        onChanged: { addListener: () => {} },
      },
    };
    const document = { getElementById: el, querySelectorAll: () => [] };
    const mod = { exports: {} };
    vm.runInNewContext(SRC, { module: mod, exports: mod.exports, globalThis: {}, chrome, document, setInterval: () => 1, clearInterval: () => {} });
    mod.exports.attachPopup();
    els.nudgeSendNow.listeners.click();
    assert.equal(els.nudgeSendStatus.textContent, 'Not sent: ' + reason);
  }
});

test('attachPopup Send now never wipes unhydrated storage or emits spurious sync writes, and failed nudge-now keeps lastAt', async () => {
  let resolveSyncGet;
  const syncStore = {
    nudgeEnabled: true,
    nudgeEveryMin: 10,
    nudgeWindowHours: 4,
    nudgeCustomMessage: 'Saved default',
    nudgeAssignments: { 'https://chatgpt.com/dots/jlc-mini': 'Saved Dot task' },
  };
  const syncSetCalls = [];
  const listeners = [];
  const els = {};
  const mkEl = (id) => (els[id] = els[id] || { id, checked: false, value: '', textContent: '', style: {}, children: [], listeners: {}, addEventListener(t, f) { this.listeners[t] = f; }, appendChild(c) { this.children.push(c); } });
  const sentPayloads = [];
  const popupChrome = {
    runtime: { lastError: null },
    tabs: {
      query: (q, cb) => cb([{ id: 55, url: 'https://chatgpt.com/dots/other-dot', title: 'Other Dot' }]),
      sendMessage: (tabId, msg, cb) => { sentPayloads.push({ tabId, msg: JSON.parse(JSON.stringify(msg)) }); cb({ ok: true, method: 'button' }); },
    },
    storage: {
      sync: {
        get: (d, cb) => { resolveSyncGet = () => cb({ ...d, ...syncStore }); },
        set: (o) => {
          syncSetCalls.push(JSON.parse(JSON.stringify(o)));
          const ch = {};
          for (const k of Object.keys(o)) { ch[k] = { oldValue: syncStore[k], newValue: o[k] }; syncStore[k] = o[k]; }
          for (const l of listeners) l(ch, 'sync');
        },
      },
      local: { get: (d, cb) => cb({ ...d }), set: () => {} },
      onChanged: { addListener: (f) => listeners.push(f) },
    },
  };
  const mod = { exports: {} };
  vm.runInNewContext(SRC, {
    module: mod, exports: mod.exports, globalThis: {}, chrome: popupChrome,
    document: { getElementById: mkEl, createElement: () => mkEl(''), querySelectorAll: () => [] },
    URL, setTimeout, clearTimeout, setInterval: () => 1, clearInterval: () => {},
  });
  mod.exports.attachPopup();

  // Case 1: Send now clicked BEFORE storage.sync.get finishes -> must NOT wipe sync storage or send blank overrides.
  els.nudgeSendNow.listeners.click();
  assert.deepEqual(syncSetCalls, [], 'must not write to storage.sync before initial load');
  assert.equal(syncStore.nudgeCustomMessage, 'Saved default');
  assert.deepEqual(syncStore.nudgeAssignments, { 'https://chatgpt.com/dots/jlc-mini': 'Saved Dot task' });
  assert.deepEqual(sentPayloads[0].msg, { type: 'nudge-now' });

  // Finish hydration; assignKey is pre-filled with /dots/other-dot and assignMsg is empty (unchanged).
  resolveSyncGet();
  assert.equal(els.nudgeAssignmentKey.value, 'https://chatgpt.com/dots/other-dot');
  assert.equal(els.nudgeAssignmentMessage.value, '');

  // Case 2: Send now clicked with pre-filled key + empty message and no edits -> zero spurious sync writes!
  els.nudgeSendNow.listeners.click();
  assert.deepEqual(syncSetCalls, [], 'must not emit spurious storage.sync.set when nothing changed');
  assert.equal(syncStore.nudgeAssignments['https://chatgpt.com/dots/jlc-mini'], 'Saved Dot task');
  assert.equal(sentPayloads[1].msg.assignments['https://chatgpt.com/dots/jlc-mini'], 'Saved Dot task');

  // Case 3: Failed nudge-now in content script must NOT overwrite nudgeLastAt / nudgeLastAtByKey.
  const recentTs = Date.now();
  const localStore = { nudgeLastAt: recentTs, nudgeLastAtByKey: { 'https://chatgpt.com/dots/jlc-mini': recentTs } };
  const localSetCalls = [];
  const comp = { tagName: 'DIV', isConnected: true, textContent: 'user draft', innerText: 'user draft', getBoundingClientRect: () => ({ width: 10, height: 10 }), getAttribute: () => null, focus() {}, dispatchEvent() {}, querySelectorAll: () => [] };
  let onMessage = null;
  const cChrome = {
    runtime: { onMessage: { addListener: (f) => { onMessage = f; }, removeListener: () => {} } },
    storage: {
      sync: { get: (d) => Promise.resolve({ ...d, ...syncStore }) },
      local: { get: (d) => Promise.resolve({ ...d, ...localStore }), set: (o) => { localSetCalls.push(o); Object.assign(localStore, o); } },
      onChanged: { addListener: () => {} },
    },
  };
  const cMod = { exports: {} };
  vm.runInNewContext(SRC, {
    module: cMod, exports: cMod.exports, globalThis: {}, chrome: cChrome,
    document: { title: 'jlc-mini', documentElement: { querySelectorAll: () => [], appendChild() {} }, getElementById: () => null, querySelectorAll: (sel) => (String(sel).includes('contenteditable') ? [comp] : []) },
    window: { location: { href: 'https://chatgpt.com/dots/jlc-mini' } },
    URL, Date, Number, Math, Promise, Object, Array, Buffer, setTimeout, clearTimeout, setInterval: () => 1, clearInterval: () => {},
    getComputedStyle: () => ({ display: 'block', visibility: 'visible', opacity: '1' }),
    Event: function Event(t) { this.type = t; }, InputEvent: function InputEvent(t) { this.type = t; }, KeyboardEvent: function KeyboardEvent(t) { this.type = t; },
  });
  const h = cMod.exports.attachContentScript({ marker: 'dot-auto-approve' });
  await new Promise((r) => setTimeout(r, 10));
  const failRes = await new Promise((r) => onMessage({ type: 'nudge-now' }, {}, r));
  assert.equal(failRes.ok, false);
  assert.equal(failRes.reason, 'composer draft');
  assert.equal(localSetCalls.length, 0, 'failed nudge-now must not clobber lastAt');
  assert.equal(localStore.nudgeLastAt, recentTs);
  h.stop();
});

test('content runtime enforces isAllowedUrl on check() and nudge-now across SPA navigation', async () => {
  const syncStore = { nudgeEnabled: true, nudgeEveryMin: 1, nudgeWindowHours: 4, nudgeCustomMessage: 'Go' };
  const localStore = { nudgeLastAt: 1000, nudgeLastAtByKey: {} };
  const sentTexts = [];
  const comp = { tagName: 'DIV', isConnected: true, textContent: '', innerText: '', getBoundingClientRect: () => ({ width: 10, height: 10 }), getAttribute: () => null, focus() {}, dispatchEvent() {}, querySelectorAll: () => [] };
  const sendBtn = { tagName: 'BUTTON', isConnected: true, disabled: false, getAttribute: () => null, getBoundingClientRect: () => ({ width: 10, height: 10 }), querySelectorAll: () => [], click() { sentTexts.push(comp.textContent); comp.textContent = ''; } };
  const win = { location: { href: 'https://chatgpt.com/c/123' } };
  let onMessage = null;
  let fakeNow = 10 * 60 * 1000;
  const chrome = {
    runtime: { onMessage: { addListener: (f) => { onMessage = f; }, removeListener: () => {} } },
    storage: {
      sync: { get: (d) => Promise.resolve({ ...d, ...syncStore }) },
      local: { get: (d) => Promise.resolve({ ...d, ...localStore }), set: (o) => Object.assign(localStore, o) },
      onChanged: { addListener: () => {} },
    },
  };
  const mod = { exports: {} };
  vm.runInNewContext(SRC, {
    module: mod, exports: mod.exports, globalThis: {}, chrome,
    document: { title: 'Chat', documentElement: { querySelectorAll: () => [], appendChild() {} }, getElementById: () => null, querySelectorAll: (sel) => (String(sel).includes('contenteditable') ? [comp] : String(sel).includes('Send') ? [sendBtn] : []) },
    window: win, URL, Date: { now: () => fakeNow }, Number, Math, Promise, Object, Array, Buffer, setTimeout, clearTimeout, setInterval: () => 1, clearInterval: () => {},
    getComputedStyle: () => ({ display: 'block', visibility: 'visible', opacity: '1' }),
    Event: function Event(t) { this.type = t; }, InputEvent: function InputEvent(t) { this.type = t; }, KeyboardEvent: function KeyboardEvent(t) { this.type = t; },
  });
  const handle = mod.exports.attachContentScript({
    marker: 'dot-auto-approve',
    isAllowedUrl: (href) => { try { const u = new URL(href); return u.origin === 'https://chatgpt.com' && /^\/dots(?:\/|$)/i.test(u.pathname); } catch (_) { return false; } },
  });
  await new Promise((r) => setTimeout(r, 10));
  handle.check();
  assert.deepEqual(sentTexts, [], 'must not nudge on /c/123');
  assert.equal(localStore.nudgeLastAtByKey['https://chatgpt.com/c/123'], undefined, 'must not record lastAt on /c/123');
  const blocked = await new Promise((r) => onMessage({ type: 'nudge-now' }, {}, r));
  assert.equal(blocked.ok, false);
  assert.match(blocked.reason, /out of scope/i);
  assert.deepEqual(sentTexts, []);

  // SPA navigate to Claude Code web / personal chat -> blocked.
  for (const badUrl of ['https://claude.ai/code', 'https://claude.ai/chat/personal']) {
    win.location.href = badUrl;
    const denied = await new Promise((r) => onMessage({ type: 'nudge-now', customMessage: 'OVERRIDE', assignments: { [badUrl]: 'INJECT' } }, {}, r));
    assert.equal(denied.ok, false);
    assert.match(denied.reason, /out of scope/i);
  }
  assert.deepEqual(sentTexts, []);
  // SPA navigate to /dots/home -> nudge-now ignores custom overrides and sends exact generic text.
  win.location.href = 'https://chatgpt.com/dots/home';
  const allowed = await new Promise((r) => onMessage({ type: 'nudge-now', customMessage: 'OVERRIDE', assignments: { 'https://chatgpt.com/dots/home': 'INJECT' } }, {}, r));
  assert.equal(allowed.ok, true);
  assert.deepEqual(sentTexts, [GENERIC_MSG]);
  handle.stop();
});

test('resolveAssignment matches prefixed targetKey keys (telegram:/whatsapp:) and popup activeSentKey shows telegram: per-chat counts', async () => {
  const s = N.sanitize({
    enabled: true,
    everyMin: 20,
    windowHours: 4,
    assignments: {
      'telegram:instinct': 'Check Instinct',
      'whatsapp:instinct whatsapp': 'Check WA',
    },
  });
  assert.equal(N.resolveAssignment(s, { url: '', title: 'Instinct', targetKey: 'telegram:instinct' })?.message, 'Check Instinct');
  assert.equal(N.resolveAssignment(s, { url: '', title: 'Instinct WhatsApp', targetKey: 'whatsapp:instinct whatsapp' })?.message, 'Check WA');
  assert.equal(N.resolveAssignment(s, { url: '', title: 'Paul Olhaut', targetKey: 'telegram:paul olhaut' }), null);

  // Popup activeSentKey should find telegram:instinct in storage.local.nudgeSentByKey when assignKey is "instinct".
  const els = {};
  const mkEl = (id) => (els[id] = els[id] || { id, checked: false, value: '', textContent: '', style: {}, children: [], addEventListener() {}, appendChild(c) { this.children.push(c); } });
  const syncStore = { nudgeEnabled: true, nudgeEveryMin: 20, nudgeWindowHours: 4, nudgeAssignments: { instinct: 'Check Instinct' } };
  const localStore = { nudgeSentCount: 3, nudgeSentByKey: { 'telegram:instinct': 2 } };
  const popupChrome = {
    tabs: { query: (_q, cb) => cb([{ id: 1, url: 'https://web.telegram.org/k/#@instinct_telegram_bot', title: 'Telegram Web' }]) },
    storage: {
      sync: { get: (d, cb) => cb({ ...d, ...syncStore }), set: (o) => Object.assign(syncStore, o) },
      local: { get: (d, cb) => cb({ ...d, ...localStore }), set: (o) => Object.assign(localStore, o) },
      onChanged: { addListener() {} },
    },
  };
  const popupMod = { exports: {} };
  vm.runInNewContext(SRC, {
    module: popupMod, exports: popupMod.exports, globalThis: {}, chrome: popupChrome,
    document: { getElementById: mkEl, createElement: () => mkEl(''), querySelectorAll: () => [] },
    URL, Date, Number, Math, Promise, Object, Array, Buffer, setTimeout, clearTimeout,
  });
  mkEl('nudgeAssignmentKey').value = 'instinct';
  popupMod.exports.attachPopup({ skipUrlPrefill: true });
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(els.nudgeSentCount.textContent, 'Nudges sent: 3 (2 here)');
});

test('sendMessage with sendOnMouseDown clicks first and falls back to mousedown(button 0)+mouseup when click is ignored', async () => {
  const M = require(path.join(SHARED_DIR, 'nudge-mode.js'));
  const events = [];
  let sent = [];
  const comp = {
    tagName: 'DIV',
    isConnected: true,
    textContent: '',
    get innerText() { return this.textContent; },
    getBoundingClientRect: () => ({ width: 200, height: 36 }),
    getAttribute: () => null,
    focus() {},
    dispatchEvent() {},
    querySelectorAll: () => [],
  };
  let respondToMouseDown = false;
  const btn = {
    tagName: 'BUTTON',
    isConnected: true,
    disabled: false,
    getAttribute: () => 'Send',
    getBoundingClientRect: () => ({ width: 40, height: 40 }),
    querySelectorAll: () => [],
    dispatchEvent(e) {
      events.push({ type: e.type, button: e.button, buttons: e.buttons });
      if (respondToMouseDown && e.type === 'mousedown' && e.button === 0) {
        sent.push(comp.textContent);
        comp.textContent = '';
      }
    },
    click() {
      events.push({ type: 'click' });
      if (!respondToMouseDown) {
        sent.push(comp.textContent);
        comp.textContent = '';
      }
    },
  };
  const prevDoc = global.document;
  const prevCS = global.getComputedStyle;
  try {
    global.getComputedStyle = () => ({ display: 'block', visibility: 'visible', opacity: '1' });
    global.document = {
      documentElement: { querySelectorAll: () => [] },
      querySelectorAll: (sel) => (sel.includes('contenteditable') ? [comp] : sel.includes('Send') ? [btn] : []),
    };
    // Case 1: live desktop click succeeds immediately without dispatching mousedown.
    const r1 = await M.sendMessage({ sendOnMouseDown: true }, 'hi desktop');
    assert.equal(r1.ok, true);
    assert.equal(r1.method, 'button');
    assert.deepEqual(sent, ['hi desktop']);
    assert.deepEqual(events, [{ type: 'click' }]);

    // Case 2: touchMouseDown mode ignores click -> falls back to mousedown(button 0)+mouseup.
    events.length = 0;
    sent = [];
    respondToMouseDown = true;
    const r2 = await M.sendMessage({ sendOnMouseDown: true }, 'hi mousedown');
    assert.equal(r2.ok, true);
    assert.equal(r2.method, 'button');
    assert.deepEqual(sent, ['hi mousedown']);
    assert.equal(events[0].type, 'click');
    assert.equal(events[1].type, 'mousedown');
    assert.equal(events[1].button, 0);
    assert.equal(events[2].type, 'mouseup');
  } finally {
    if (prevDoc === undefined) delete global.document; else global.document = prevDoc;
    if (prevCS === undefined) delete global.getComputedStyle; else global.getComputedStyle = prevCS;
  }
});

// ---- Stuck composer recovery (orch-w8of) ----
// One browser profile: storage outlives content-script mounts, so a second mount() is a page reload.
// Timers run on a fake clock, so the real 3-second send confirmations take no wall time.
function stuckComposerPage(opts = {}) {
  const page = {
    now: 10_000_000,
    url: 'https://chatgpt.com/dots/jlc-mini',
    accepts: true, // false: the site ignores both Send and Enter
    clicks: 0,
    enters: 0,
    sent: [],
    events: [],
    sync: { nudgeEnabled: true, nudgeEveryMin: 20, nudgeWindowHours: 4, nudgeCustomMessage: GENERIC_MSG, ...(opts.sync || {}) },
    local: {},
    failLocalSet: null,
    onLocalSet: null,
    onTimer: null,
    listeners: [],
    // navigator.locks: one holder at a time, shared by every tab.
    locks: { tail: Promise.resolve(), request(_name, fn) { const run = this.tail.then(fn); this.tail = run.catch(() => {}); return run; } },
  };
  let text = '';
  const box = { getBoundingClientRect: () => ({ width: 10, height: 10 }), getAttribute: () => null, querySelectorAll: () => [], isConnected: true };
  const submit = () => { if (page.accepts) { page.sent.push(text); text = ''; } };
  page.comp = {
    ...box, tagName: 'DIV', focus() {},
    get textContent() { return text; },
    set textContent(v) { page.events.push('write'); text = opts.render ? opts.render(v) : v; },
    get innerText() { return text; },
    dispatchEvent(e) { if (e.type === 'keydown' && e.key === 'Enter') { page.enters++; submit(); } },
  };
  page.button = { ...box, tagName: 'BUTTON', disabled: false, click() { page.clicks++; submit(); } };
  page.type = (v) => { text = v; };
  page.text = () => text;
  page.settle = async () => { for (let i = 0; i < 400; i++) await new Promise((r) => setImmediate(r)); };
  page.record = () => (page.local.nudgePendingSend || {})[page.url.toLowerCase()];
  page.mount = async (composer = page.comp) => {
    let onMessage = null;
    const warnings = [];
    let cleared = 0;
    const chrome = {
      runtime: { id: 'test', onMessage: { addListener: (f) => { onMessage = f; }, removeListener() {} } },
      storage: {
        sync: { get: (d) => Promise.resolve({ ...d, ...page.sync }) },
        local: {
          get: (d) => Promise.resolve(JSON.parse(JSON.stringify({ ...d, ...page.local }))),
          set: (o) => {
            if (page.failLocalSet && page.failLocalSet(o)) return Promise.reject(new Error('storage failed'));
            Object.assign(page.local, JSON.parse(JSON.stringify(o)));
            const changes = Object.fromEntries(Object.entries(o).map(([k, v]) => [k, { newValue: JSON.parse(JSON.stringify(v)) }]));
            for (const f of page.listeners) f(changes, 'local');
            if (o.nudgePendingSend) page.events.push('persist');
            if (page.onLocalSet) page.onLocalSet(o);
            return Promise.resolve();
          },
        },
        onChanged: { addListener: (f) => { page.listeners.push(f); } },
      },
    };
    const mod = { exports: {} };
    vm.runInNewContext(SRC, {
      module: mod, exports: mod.exports, globalThis: {}, chrome, URL, TextEncoder,
      navigator: { locks: page.locks },
      window: { location: { get href() { return page.url; } } },
      document: {
        title: 'Dot', documentElement: { querySelectorAll: () => [] }, getElementById: () => null,
        querySelectorAll: (sel) => (String(sel).includes('contenteditable') ? [composer] : String(sel).includes('Send') ? [page.button] : []),
      },
      Date: { now: () => page.now },
      setTimeout: (f, ms) => { page.now += ms || 0; if (page.onTimer) page.onTimer(); return setImmediate(f); }, clearTimeout: clearImmediate,
      setInterval: () => 1, clearInterval() { cleared++; },
      console: { warn: (text) => warnings.push(text) },
      getComputedStyle: () => ({ display: 'block', visibility: 'visible', opacity: '1' }),
      Event: function Event(t) { this.type = t; },
      InputEvent: function InputEvent(t) { this.type = t; },
      KeyboardEvent: function KeyboardEvent(t, init) { this.type = t; this.key = init.key; },
    });
    const handle = mod.exports.attachContentScript({ marker: 'dot-auto-approve', ...(opts.attach || {}) });
    await page.settle();
    return {
      invalidate: () => { delete chrome.runtime.id; },
      warnings, cleared: () => cleared,
      // Time passes, then the content script's own timer runs one check.
      after: async (minutes) => { page.now += minutes * 60 * 1000; handle.check(); await page.settle(); },
      isOwnLeftover: (t) => handle.isOwnLeftover(t),
      sendNow: (msg = {}) => new Promise((r) => onMessage({ type: 'nudge-now', ...msg }, {}, r)),
      stop: () => handle.stop(),
    };
  };
  return page;
}

test('stuck composer: empty composer sends as before; text, at and attempts are saved before the write and cleared once it empties', async () => {
  const page = stuckComposerPage();
  const tab = await page.mount();
  let saved = null;
  page.onLocalSet = (o) => { if (!saved && o.nudgePendingSend) saved = page.record(); };
  await tab.after(21);
  assert.deepEqual(page.sent, [GENERIC_MSG]);
  assert.deepEqual(Object.keys(saved).sort(), ['at', 'attempts', 'text']);
  assert.equal(saved.text, GENERIC_MSG);
  assert.equal(saved.attempts, 1);
  assert.equal(saved.at, 10_000_000 + 21 * 60 * 1000);
  assert.ok(page.events.indexOf('persist') < page.events.indexOf('write'), 'saved before the first composer write');
  assert.equal(page.record(), undefined, 'cleared after the composer emptied');
  assert.equal(page.sync.nudgePendingSend, undefined, 'never written to storage.sync');
  tab.stop();
});

test('stuck composer: an unconfirmed send keeps its fingerprint', async () => {
  const page = stuckComposerPage();
  const tab = await page.mount();
  page.accepts = false;
  const res = await tab.sendNow();
  assert.equal(res.ok, false);
  assert.equal(res.reason, 'send not confirmed');
  assert.equal(page.text(), GENERIC_MSG);
  assert.equal(page.record().text, GENERIC_MSG);
  assert.equal(page.record().attempts, 1);
  assert.equal(page.local.nudgeSentCount, undefined);
  tab.stop();
});

test('stuck composer: leftover own text is recovered once on its own, even after a reload, without rewriting it', async () => {
  const page = stuckComposerPage();
  let tab = await page.mount();
  page.accepts = false;
  await tab.after(21);
  assert.deepEqual(page.sent, []);
  tab.stop();

  tab = await page.mount(); // reload; the site restored the leftover
  page.accepts = true;
  page.events.length = 0;
  let atSubmit = null;
  const click = page.button.click;
  page.button.click = () => { atSubmit = page.record().attempts; click(); };
  await tab.after(2); // well before the next 20-minute nudge, inside the 10-minute limit
  assert.deepEqual(page.sent, [GENERIC_MSG]);
  assert.equal(atSubmit, 2, 'the attempt is saved before the submit');
  assert.ok(!page.events.includes('write'), 'submits what is there without rewriting it');
  assert.equal(page.local.nudgeSentCount, 1);
  assert.equal(page.record(), undefined);

  await tab.after(2);
  assert.deepEqual(page.sent, [GENERIC_MSG], 'nothing extra goes out before the next interval');
  await tab.after(20);
  assert.deepEqual(page.sent, [GENERIC_MSG, GENERIC_MSG], 'normal nudging resumes');
  tab.stop();
});

test('stuck composer: recovery already used returns stuck composer and leaves the text, across checks, Send now, reloads and expiry', async () => {
  const page = stuckComposerPage();
  let tab = await page.mount();
  page.accepts = false;
  await tab.after(21);
  const first = page.clicks;
  await tab.after(2);
  assert.equal(page.clicks, first + 1, 'one recovery attempt');
  assert.equal(page.record().attempts, 2);

  const { clicks, enters } = page;
  await tab.after(1);
  assert.equal((await tab.sendNow()).reason, 'stuck composer');
  tab.stop();
  tab = await page.mount();
  await tab.after(1);
  assert.equal((await tab.sendNow()).reason, 'stuck composer');
  await tab.after(21); // fingerprint expired, next nudge due
  assert.equal((await tab.sendNow()).reason, 'composer draft');
  assert.deepEqual([page.clicks, page.enters], [clicks, enters], 'no further clicks or Enter presses');
  assert.equal(page.text(), GENERIC_MSG, 'the leftover is left in place');

  page.type(''); // the user clears it
  page.accepts = true;
  await tab.after(21);
  assert.deepEqual(page.sent, [GENERIC_MSG], 'the next nudge starts fresh');
  assert.equal(page.record(), undefined);
  tab.stop();
});

test('stuck composer: human drafts return composer draft and are never submitted or changed', async () => {
  for (const draft of ['my draft', GENERIC_MSG + ' extra', GENERIC_MSG.slice(0, 10)]) {
    const page = stuckComposerPage();
    const tab = await page.mount();
    page.accepts = false;
    await tab.after(21); // leaves a live fingerprint behind
    page.accepts = true;
    page.type(draft);
    const { clicks, enters } = page;
    page.events.length = 0;
    await tab.after(2);
    assert.equal((await tab.sendNow()).reason, 'composer draft');
    assert.equal(page.text(), draft);
    assert.deepEqual([page.clicks, page.enters, page.sent.length, page.events.length], [clicks, enters, 0, 0]);
    assert.equal(page.record().attempts, 1, 'a draft does not use up the attempt');
    tab.stop();
  }
  // The same words with no fingerprint were not written by us.
  const page = stuckComposerPage();
  const tab = await page.mount();
  page.type(GENERIC_MSG);
  assert.equal((await tab.sendNow()).reason, 'composer draft');
  assert.equal(page.clicks, 0);
  tab.stop();
});

test('stuck composer: fingerprints older than 10 minutes are ignored', async () => {
  for (const [minutes, reason] of [[9.9, null], [10.1, 'composer draft']]) {
    const page = stuckComposerPage({ sync: { nudgeEnabled: false } });
    const tab = await page.mount();
    page.accepts = false;
    await tab.sendNow();
    page.accepts = true;
    page.now = page.record().at + minutes * 60 * 1000;
    assert.equal(tab.isOwnLeftover(GENERIC_MSG), !reason);
    const res = await tab.sendNow();
    assert.equal(res.reason, reason);
    assert.equal(page.sent.length, reason ? 0 : 1);
    tab.stop();
  }
});

test('stuck composer: a leftover carried into another chat is a draft there', async () => {
  const page = stuckComposerPage();
  const tab = await page.mount();
  page.accepts = false;
  await tab.after(21);
  page.accepts = true;
  page.url = 'https://chatgpt.com/dots/other';
  assert.equal((await tab.sendNow()).reason, 'composer draft');
  assert.deepEqual(page.sent, []);
  tab.stop();
});

test('stuck composer: turning nudging off stops automatic recovery', async () => {
  const page = stuckComposerPage({ sync: { nudgeEnabled: false } });
  const tab = await page.mount();
  page.accepts = false;
  await tab.sendNow();
  page.accepts = true;
  await tab.after(2);
  assert.deepEqual(page.sent, []);
  tab.stop();
});

test('stuck composer: a multi-line nudge matches when only the line breaks render differently, and joined or split words do not', async () => {
  for (const [shown, sent] of [[GENERIC_MSG.replace(' ', '  ') + '\u200b\n', 1], [GENERIC_MSG.replace(/ /g, ''), 0], ['partial', 0]]) {
    const page = stuckComposerPage({ sync: { nudgeCustomMessage: GENERIC_MSG } });
    const tab = await page.mount();
    page.accepts = false;
    await tab.after(21);
    page.accepts = true;
    page.type(shown);
    await tab.after(2);
    assert.equal(page.sent.length, sent, shown);
    tab.stop();
  }
});

test('stuck composer: Send now during a send in flight does not submit the same nudge twice', async () => {
  const page = stuckComposerPage();
  const tab = await page.mount();
  page.accepts = false;
  const first = tab.sendNow();
  for (let i = 0; i < 3; i++) await new Promise((r) => setImmediate(r));
  assert.equal(page.text(), GENERIC_MSG, 'the first send has written the composer');
  assert.equal(tab.isOwnLeftover(GENERIC_MSG), false, 'a send in flight is not a leftover');
  const second = await tab.sendNow();
  assert.equal(second.ok, false);
  assert.equal(second.reason, 'send in progress');
  assert.equal((await first).ok, false);
  assert.equal(page.clicks, 1);
  assert.equal(page.record().attempts, 1, 'the overlapping call did not use up the attempt');
  assert.equal(tab.isOwnLeftover(GENERIC_MSG), true);
  assert.equal(tab.isOwnLeftover('my draft'), false);
  assert.equal(tab.isOwnLeftover(''), false);
  tab.stop();
});

test('stuck composer: text typed while a send is starting or a recovery is waiting is left alone', async () => {
  // Typed between saving the fingerprint and writing the composer.
  let page = stuckComposerPage();
  let tab = await page.mount();
  page.onLocalSet = (o) => { if (o.nudgePendingSend) page.type('typing now'); };
  assert.equal((await tab.sendNow()).reason, 'composer draft');
  assert.equal(page.text(), 'typing now');
  assert.equal(page.clicks, 0);
  tab.stop();

  // Added to the leftover while recovery waits for the Send button to enable.
  page = stuckComposerPage();
  tab = await page.mount();
  page.accepts = false;
  await tab.sendNow();
  page.accepts = true;
  page.button.disabled = true;
  const { clicks, enters } = page;
  page.onTimer = () => { page.type(GENERIC_MSG + ' and also this'); page.button.disabled = false; page.onTimer = null; };
  assert.equal((await tab.sendNow()).reason, 'composer draft');
  assert.equal(page.text(), GENERIC_MSG + ' and also this');
  assert.deepEqual([page.clicks, page.enters], [clicks, enters]);
  tab.stop();
});

test('stuck composer: no recovery when the attempt cannot be saved, but a storage failure does not block a normal nudge', async () => {
  const page = stuckComposerPage();
  const tab = await page.mount();
  page.accepts = false;
  await tab.sendNow();
  page.accepts = true;
  page.failLocalSet = (o) => !!o.nudgePendingSend;
  const { clicks } = page;
  assert.equal((await tab.sendNow()).reason, 'stuck composer');
  assert.equal(page.clicks, clicks, 'the cap must be saved before the submit');
  page.type('');
  assert.equal((await tab.sendNow()).ok, true);
  assert.deepEqual(page.sent, [GENERIC_MSG]);
  tab.stop();
});

test('stuck composer: Send now with a newer message submits only the leftover, and the popup says so', async () => {
  const page = stuckComposerPage();
  const tab = await page.mount();
  page.accepts = false;
  await tab.sendNow();
  page.accepts = true;
  const res = await tab.sendNow({ customMessage: 'Something newer' });
  assert.equal(res.ok, true);
  assert.equal(res.recovered, true);
  assert.deepEqual(page.sent, [GENERIC_MSG]);
  tab.stop();

  const els = {};
  const el = (id) => (els[id] = els[id] || { id, value: '', textContent: '', listeners: {}, addEventListener(t, f) { this.listeners[t] = f; } });
  const area = { get: (d, cb) => cb({ ...d }), set() {} };
  const mod = { exports: {} };
  vm.runInNewContext(SRC, {
    module: mod, exports: mod.exports, globalThis: {}, document: { getElementById: el, querySelectorAll: () => [] },
    chrome: { runtime: {}, tabs: { query: (_q, cb) => cb([{ id: 9 }]), sendMessage: (_id, _m, cb) => cb(res) }, storage: { sync: area, local: area, onChanged: { addListener() {} } } },
  });
  mod.exports.attachPopup();
  els.nudgeSendNow.listeners.click();
  assert.match(els.nudgeSendStatus.textContent, /leftover/i);
});

test('stuck composer: the same words typed after the composer emptied are a human draft', async () => {
  const page = stuckComposerPage();
  const tab = await page.mount();
  page.accepts = false;
  await tab.sendNow();
  page.accepts = true;
  page.type(''); // the site took it late, or the user removed it
  await tab.after(0.1);
  assert.equal(tab.isOwnLeftover(GENERIC_MSG), true, 'a page that is still restoring its draft can recover');
  await tab.after(0.5);
  assert.equal(tab.isOwnLeftover(GENERIC_MSG), false);
  page.type(GENERIC_MSG);
  await tab.after(2);
  assert.equal((await tab.sendNow()).reason, 'composer draft');
  assert.deepEqual(page.sent, []);
  tab.stop();
});

test('stuck composer: typing or changing chats before the write stops the send and forgets the fingerprint', async () => {
  for (const [change, reason] of [
    [(page) => page.type('typing now'), 'composer draft'],
    [(page) => { page.url = 'https://chatgpt.com/dots/other'; }, 'chat changed'],
  ]) {
    const page = stuckComposerPage();
    const tab = await page.mount();
    page.onLocalSet = (o) => { if (o.nudgePendingSend) { page.onLocalSet = null; change(page); } };
    assert.equal((await tab.sendNow()).reason, reason);
    assert.deepEqual(page.sent, []);
    assert.deepEqual(page.local.nudgePendingSend, {});
    assert.ok(!page.events.includes('write'));
    tab.stop();
  }
});

test('stuck composer: two tabs asking at the same moment recover the leftover only once', async () => {
  const page = stuckComposerPage();
  const [a, b] = [await page.mount(), await page.mount()];
  page.accepts = false;
  await a.sendNow();
  const { clicks } = page;
  const results = await Promise.all([a.sendNow(), b.sendNow()]);
  assert.equal(page.clicks, clicks + 1);
  assert.deepEqual(results.map((r) => r.reason).sort(), ['send not confirmed', 'stuck composer']);
  a.stop(); b.stop();
});

test('stuck composer: another tab with the same chat and an empty composer does not cancel the recovery', async () => {
  const page = stuckComposerPage();
  const a = await page.mount();
  page.accepts = false;
  await a.sendNow();
  page.accepts = true;
  const emptyComposer = { ...page.button, tagName: 'DIV', textContent: '', innerText: '', focus() {}, dispatchEvent() {} };
  const b = await page.mount(emptyComposer);
  await b.after(0.2);
  await b.after(0.5);
  await a.after(1);
  assert.deepEqual(page.sent, [GENERIC_MSG]);
  a.stop(); b.stop();
});

test('stuck composer: automatic recovery waits for an enabled Send button and does not spend its attempt before that', async () => {
  const page = stuckComposerPage();
  const tab = await page.mount();
  page.accepts = false;
  await tab.after(21);
  page.button.disabled = true; // a reply is streaming
  const { enters } = page;
  await tab.after(2);
  await tab.after(2);
  assert.equal(page.record().attempts, 1);
  assert.equal(page.enters, enters);
  page.button.disabled = false;
  page.accepts = true;
  await tab.after(1);
  assert.deepEqual(page.sent, [GENERIC_MSG]);
  tab.stop();
});

test('stuck composer: a leftover that changes, a chat switch or turning nudging off while recovery waits stops it before the attempt is used', async () => {
  for (const change of [
    (page) => page.type(GENERIC_MSG + ' and also this'),
    (page) => { page.url = 'https://chatgpt.com/dots/other'; },
    (page) => { page.comp.isConnected = false; },
  ]) {
    const page = stuckComposerPage();
    const tab = await page.mount();
    const pageUrl = page.url;
    page.accepts = false;
    await tab.sendNow();
    page.accepts = true;
    page.button.disabled = true;
    const { clicks, enters } = page;
    page.onTimer = () => { change(page); page.button.disabled = false; page.onTimer = null; };
    assert.equal((await tab.sendNow()).reason, 'composer draft');
    assert.deepEqual([page.clicks, page.enters, page.sent.length], [clicks, enters, 0]);
    page.url = pageUrl;
    assert.equal(page.record().attempts, 1);
    tab.stop();
  }
  // Nudging turned off between the automatic claim and the press.
  const page = stuckComposerPage();
  const tab = await page.mount();
  page.accepts = false;
  await tab.after(21);
  page.accepts = true;
  page.onLocalSet = (o) => {
    if (!o.nudgePendingSend) return;
    page.onLocalSet = null;
    for (const f of page.listeners) f({ nudgeEnabled: { newValue: false } }, 'sync');
  };
  await tab.after(2);
  assert.deepEqual(page.sent, []);
  tab.stop();
});

test('stuck composer: an automatic recovery counts as the nudge, so the next one is a full interval later', async () => {
  const page = stuckComposerPage();
  const tab = await page.mount();
  await tab.after(18);
  page.accepts = false;
  await tab.sendNow();
  page.accepts = true;
  await tab.after(1);
  assert.deepEqual(page.sent, [GENERIC_MSG]);
  await tab.after(2);
  assert.deepEqual(page.sent, [GENERIC_MSG], 'no second nudge at the old 20-minute mark');
  await tab.after(18);
  assert.equal(page.sent.length, 2);
  tab.stop();
});

test('stuck composer: a due nudge waits for its own leftover to be recoverable instead of spending the attempt', async () => {
  const page = stuckComposerPage({ sync: { nudgeEveryMin: 3 } });
  const tab = await page.mount();
  page.accepts = false;
  await tab.after(4);
  page.button.disabled = true; // a reply is streaming when the next nudges come due
  const { enters } = page;
  await tab.after(4);
  await tab.after(1);
  assert.equal(page.record().attempts, 1);
  assert.equal(page.enters, enters);
  page.button.disabled = false;
  page.accepts = true;
  await tab.after(0.1);
  assert.deepEqual(page.sent, [GENERIC_MSG]);
  tab.stop();
});

test('stuck composer: once this tab has seen its leftover go, the same words stay a human draft after a reload', async () => {
  const page = stuckComposerPage();
  let tab = await page.mount();
  page.accepts = false;
  await tab.sendNow();
  page.accepts = true;
  page.type('');
  await tab.after(0.1);
  await tab.after(0.5);
  tab.stop();
  tab = await page.mount();
  page.type(GENERIC_MSG);
  await tab.after(2);
  assert.deepEqual(page.sent, []);
  tab.stop();
});

test('stuck composer: two brief empty flashes with a visit to another chat between them do not abandon the leftover', async () => {
  const page = stuckComposerPage();
  const tab = await page.mount();
  const home = page.url;
  page.accepts = false;
  await tab.sendNow();
  page.accepts = true;
  page.type('');
  await tab.after(0);
  page.url = 'https://chatgpt.com/dots/other';
  await tab.after(0.5);
  page.url = home;
  await tab.after(0);
  page.type(GENERIC_MSG); // the site restores the draft
  await tab.after(1);
  assert.deepEqual(page.sent, [GENERIC_MSG]);
  tab.stop();
});

test('stuck composer: when the user sends the leftover themselves after a nudge came due, no duplicate follows', async () => {
  const page = stuckComposerPage();
  const tab = await page.mount();
  await tab.after(15);
  page.accepts = false;
  await tab.sendNow();
  page.button.disabled = true;
  await tab.after(5.5); // the 20-minute nudge is due while the leftover waits for Send
  page.type(''); // the user sends it
  page.button.disabled = false;
  page.accepts = true;
  await tab.after(0.1);
  await tab.after(1);
  assert.deepEqual(page.sent, []);
  await tab.after(20);
  assert.deepEqual(page.sent, [GENERIC_MSG], 'the next one comes a full interval later');
  tab.stop();
});

test('invalidated extension context warns only once without changing timer or disabled send behavior', async () => {
  const page = stuckComposerPage({ sync: { nudgeEnabled: false } });
  const mounted = await page.mount();
  assert.deepEqual(mounted.warnings, []);
  mounted.invalidate();
  await mounted.after(21);
  await mounted.after(21);
  assert.equal(mounted.warnings.length, 1);
  assert.match(mounted.warnings[0], /Extension context invalidated/);
  assert.equal(mounted.cleared(), 0);
  assert.equal(page.listeners.length, 1);
  assert.equal(page.text(), '');
  assert.equal(page.clicks + page.enters, 0);
  mounted.stop();
});

test('credit check: denies before typing, records backoff lastAt, and does not save pending', async () => {
  let calls = 0;
  let savedPending = null;
  let lastAtWrites = 0;
  const syncStore = { nudgeEnabled: true, nudgeEveryMin: 20, nudgeWindowHours: 4, nudgeCustomMessage: 'Keep going' };
  const localStore = { nudgeLastAt: 10_000_000, nudgeLastAtByKey: { 'https://claude.ai/duet': 10_000_000 } };
  const mk = (obj, onSet) => ({
    get: (q, cb) => {
      const out = typeof q === 'object' && q ? { ...q } : {};
      for (const k of Object.keys(obj)) out[k] = obj[k];
      if (cb) { cb(out); return; }
      return Promise.resolve(out);
    },
    set: (o, cb) => { Object.assign(obj, o); if (onSet) onSet(o); if (cb) cb(); return Promise.resolve(); },
  });
  const savedDoc = globalThis.document;
  const savedWin = globalThis.window;
  const savedChrome = globalThis.chrome;
  const savedNow = Date.now;
  const savedGCS = globalThis.getComputedStyle;
  let clicks = 0;
  const ta = {
    tagName: 'TEXTAREA', value: '', isConnected: true, disabled: false,
    getAttribute: () => null, getBoundingClientRect: () => ({ width: 100, height: 30 }),
    focus() {}, select() {}, dispatchEvent() {},
  };
  const btn = {
    tagName: 'BUTTON', isConnected: true, disabled: false,
    getAttribute: () => null, getBoundingClientRect: () => ({ width: 40, height: 24 }),
    click() { clicks++; },
  };
  globalThis.window = { location: { href: 'https://claude.ai/duet' } };
  globalThis.document = {
    title: 'Duet',
    querySelectorAll: (sel) => (sel.includes('textarea') ? [ta] : sel.includes('button') ? [btn] : []),
    getElementById: () => null,
  };
  globalThis.getComputedStyle = () => ({ display: 'block', visibility: 'visible', opacity: '1' });
  globalThis.chrome = {
    runtime: { id: 'test', onMessage: { addListener() {}, removeListener() {} } },
    storage: {
      sync: mk(syncStore),
      local: mk(localStore, (o) => {
        if ('nudgePendingSend' in o) savedPending = o.nudgePendingSend;
        if ('nudgeLastAt' in o || 'nudgeLastAtByKey' in o) lastAtWrites++;
      }),
      onChanged: { addListener() {} },
    },
  };
  Date.now = () => 10_000_000 + 25 * 60 * 1000;
  try {
    const h = NudgeMode.attachContentScript({
      marker: 'duet-test',
      composerSelectors: ['textarea'],
      sendButtonSelectors: ['button'],
      checkCredit: async () => { calls++; return { allow: false, reason: 'exhausted' }; },
    });
    await new Promise((r) => setTimeout(r, 30));
    h.check();
    await new Promise((r) => setTimeout(r, 30));
    assert.ok(calls >= 1, 'checkCredit must be called');
    assert.equal(ta.value, '');
    assert.equal(clicks, 0);
    assert.equal(lastAtWrites, 1);
    assert.equal(savedPending, null);
    h.stop();
  } finally {
    globalThis.document = savedDoc;
    globalThis.window = savedWin;
    globalThis.chrome = savedChrome;
    globalThis.getComputedStyle = savedGCS;
    Date.now = savedNow;
  }
});

test('credit check: denial after typing stops submit and preserves draft without pending retry', async () => {
  const savedDoc = globalThis.document;
  const savedGCS = globalThis.getComputedStyle;
  let clicks = 0;
  let enters = 0;
  let forgot = false;
  const ta = {
    tagName: 'TEXTAREA', value: '', isConnected: true, disabled: false,
    getAttribute: () => null, getBoundingClientRect: () => ({ width: 100, height: 30 }),
    focus() {}, select() {},
    dispatchEvent(evt) { if (evt && evt.type === 'keydown' && evt.key === 'Enter') enters++; },
  };
  const btn = {
    tagName: 'BUTTON', isConnected: true, disabled: false,
    getAttribute: () => null, getBoundingClientRect: () => ({ width: 40, height: 24 }),
    click() { clicks++; },
  };
  globalThis.document = {
    querySelectorAll: (sel) => (sel.includes('textarea') ? [ta] : sel.includes('button') ? [btn] : []),
    execCommand: (_cmd, _ui, val) => { ta.value = val; return true; },
  };
  globalThis.getComputedStyle = () => ({ display: 'block', visibility: 'visible', opacity: '1' });
  let checks = 0;
  try {
    const result = await NudgeMode.sendMessage({
      composerSelectors: ['textarea'],
      sendButtonSelectors: ['button'],
      beforeSubmit: async () => { checks++; return { allow: false, reason: 'exhausted' }; },
      pending: {
        owns: () => false,
        claim: async () => ({ ok: true }),
        save: async () => {},
        forget: async () => { forgot = true; },
        active: () => true,
      },
    }, 'draft text');
    assert.equal(checks, 1);
    assert.deepEqual(result, { ok: false, reason: 'exhausted' });
    assert.equal(clicks, 0);
    assert.equal(enters, 0);
    assert.equal(forgot, true);
    assert.equal(ta.value, 'draft text');
  } finally {
    globalThis.document = savedDoc;
    globalThis.getComputedStyle = savedGCS;
  }
});

test('credit check: manual Send now passes automatic=false and still requires credit', async () => {
  const savedDoc = globalThis.document;
  const savedWin = globalThis.window;
  const savedChrome = globalThis.chrome;
  const savedGCS = globalThis.getComputedStyle;
  let listener = null;
  const seen = [];
  const syncStore = { nudgeEnabled: false, nudgeEveryMin: 20, nudgeWindowHours: 4, nudgeCustomMessage: 'Keep going' };
  const localStore = {};
  const mk = (obj) => ({
    get: (q, cb) => {
      const out = typeof q === 'object' && q ? { ...q } : {};
      for (const k of Object.keys(obj)) out[k] = obj[k];
      if (cb) { cb(out); return; }
      return Promise.resolve(out);
    },
    set: (o, cb) => { Object.assign(obj, o); if (cb) cb(); return Promise.resolve(); },
  });
  globalThis.window = { location: { href: 'https://claude.ai/duet' } };
  globalThis.document = { title: 'Duet', querySelectorAll: () => [], getElementById: () => null };
  globalThis.getComputedStyle = () => ({ display: 'block', visibility: 'visible', opacity: '1' });
  globalThis.chrome = {
    runtime: { id: 'test', onMessage: { addListener(fn) { listener = fn; }, removeListener() {} } },
    storage: { sync: mk(syncStore), local: mk(localStore), onChanged: { addListener() {} } },
  };
  try {
    const h = NudgeMode.attachContentScript({
      marker: 'duet-test',
      composerSelectors: ['textarea'],
      sendButtonSelectors: ['button'],
      checkCredit: async (info) => { seen.push(info.automatic); return { allow: false, reason: 'exhausted' }; },
    });
    await new Promise((r) => setTimeout(r, 20));
    const res = await new Promise((resolve) => listener({ type: NudgeMode.SEND_NOW_TYPE }, {}, resolve));
    assert.equal(res.ok, false);
    assert.equal(res.reason, 'exhausted');
    assert.equal(seen[0], false);
    h.stop();
  } finally {
    globalThis.document = savedDoc;
    globalThis.window = savedWin;
    globalThis.chrome = savedChrome;
    globalThis.getComputedStyle = savedGCS;
  }
});

test('P0-4: submitComposer re-runs beforeSubmit before mousedown and Enter, and stops when denied', async () => {
  const savedDoc = globalThis.document;
  const savedGCS = globalThis.getComputedStyle;
  let clicks = 0, presses = 0, enters = 0, checks = 0;
  const ta = {
    tagName: 'TEXTAREA', value: '', isConnected: true, disabled: false,
    getAttribute: () => null, getBoundingClientRect: () => ({ width: 100, height: 30 }),
    focus() {}, select() {},
    dispatchEvent(evt) { if (evt && evt.type === 'keydown' && evt.key === 'Enter') enters++; },
  };
  const btn = {
    tagName: 'BUTTON', isConnected: true, disabled: false,
    getAttribute: () => null, getBoundingClientRect: () => ({ width: 40, height: 24 }),
    click() { clicks++; },
    dispatchEvent(evt) { if (evt && evt.type === 'mousedown') presses++; },
  };
  globalThis.document = {
    querySelectorAll: (sel) => (sel.includes('textarea') ? [ta] : sel.includes('button') ? [btn] : []),
    execCommand: (_cmd, _ui, val) => { ta.value = val; return true; },
  };
  globalThis.getComputedStyle = () => ({ display: 'block', visibility: 'visible', opacity: '1' });
  try {
    const res = await NudgeMode.sendMessage({
      composerSelectors: ['textarea'],
      sendButtonSelectors: ['button'],
      sendOnMouseDown: true,
      beforeSubmit: async () => {
        checks++;
        return checks === 1 ? { allow: true, reason: 'available' } : { allow: false, reason: 'exhausted' };
      },
      pending: { owns: () => false, claim: async () => ({ ok: true }), save: async () => {}, forget: async () => {}, active: () => true },
    }, 'hello');
    assert.equal(clicks, 1);
    assert.equal(presses, 0, 'must NOT mousedown when beforeSubmit denies');
    assert.equal(enters, 0, 'must NOT press Enter when beforeSubmit denies');
    assert.ok(checks >= 2, 'must re-run beforeSubmit before fallback press');
    assert.equal(res.ok, false);
    assert.equal(res.reason, 'exhausted');
  } finally {
    globalThis.document = savedDoc;
    globalThis.getComputedStyle = savedGCS;
  }
});

test('P0-4: non-recovery send aborts if user edits composer during async beforeSubmit', async () => {
  const savedDoc = globalThis.document;
  const savedGCS = globalThis.getComputedStyle;
  let clicks = 0;
  const ta = {
    tagName: 'TEXTAREA', value: '', isConnected: true, disabled: false,
    getAttribute: () => null, getBoundingClientRect: () => ({ width: 100, height: 30 }),
    focus() {}, select() {}, dispatchEvent() {},
  };
  const btn = {
    tagName: 'BUTTON', isConnected: true, disabled: false,
    getAttribute: () => null, getBoundingClientRect: () => ({ width: 40, height: 24 }),
    click() { clicks++; },
  };
  globalThis.document = {
    querySelectorAll: (sel) => (sel.includes('textarea') ? [ta] : sel.includes('button') ? [btn] : []),
    execCommand: (_cmd, _ui, val) => { ta.value = val; return true; },
  };
  globalThis.getComputedStyle = () => ({ display: 'block', visibility: 'visible', opacity: '1' });
  try {
    const res = await NudgeMode.sendMessage({
      composerSelectors: ['textarea'],
      sendButtonSelectors: ['button'],
      beforeSubmit: async () => { ta.value = 'user edited draft'; return { allow: true, reason: 'available' }; },
      pending: { owns: () => false, claim: async () => ({ ok: true }), save: async () => {}, forget: async () => {}, active: () => true },
    }, 'original nudge');
    assert.equal(res.ok, false);
    assert.equal(res.reason, 'composer draft');
    assert.equal(clicks, 0);
    assert.equal(ta.value, 'user edited draft');
  } finally {
    globalThis.document = savedDoc;
    globalThis.getComputedStyle = savedGCS;
  }
});

test('P1-1: recovery denial forgets pending attempt without auto-retry', async () => {
  const savedDoc = globalThis.document;
  const savedGCS = globalThis.getComputedStyle;
  let forgot = false, claimed = false, clicks = 0;
  const ta = {
    tagName: 'TEXTAREA', value: 'leftover nudge', isConnected: true, disabled: false,
    getAttribute: () => null, getBoundingClientRect: () => ({ width: 100, height: 30 }),
    focus() {}, select() {}, dispatchEvent() {},
  };
  const btn = {
    tagName: 'BUTTON', isConnected: true, disabled: false,
    getAttribute: () => null, getBoundingClientRect: () => ({ width: 40, height: 24 }),
    click() { clicks++; },
  };
  globalThis.document = {
    querySelectorAll: (sel) => (sel.includes('textarea') ? [ta] : sel.includes('button') ? [btn] : []),
  };
  globalThis.getComputedStyle = () => ({ display: 'block', visibility: 'visible', opacity: '1' });
  try {
    const res = await NudgeMode.sendMessage({
      composerSelectors: ['textarea'],
      sendButtonSelectors: ['button'],
      beforeSubmit: async () => ({ allow: false, reason: 'exhausted' }),
      pending: {
        owns: () => true,
        claim: async () => { claimed = true; return { ok: true }; },
        save: async () => {},
        forget: async () => { forgot = true; },
        active: () => true,
      },
    }, 'leftover nudge');
    assert.equal(res.ok, false);
    assert.equal(res.reason, 'exhausted');
    assert.equal(claimed, false);
    assert.equal(forgot, true, 'recovery denial must call pending.forget()');
    assert.equal(clicks, 0);
  } finally {
    globalThis.document = savedDoc;
    globalThis.getComputedStyle = savedGCS;
  }
});

test('P1#1a: attachContentScript clears pending on denied credit so two ticks call checkCredit once', async () => {
  const savedDoc = globalThis.document;
  const savedWin = globalThis.window;
  const savedChrome = globalThis.chrome;
  const savedGCS = globalThis.getComputedStyle;
  const savedNow = Date.now;
  let calls = 0;
  let clicks = 0;
  const now = 10_000_000 + 25 * 60 * 1000;
  const url = 'https://claude.ai/duet';
  const pk = NudgeMode.pageKey(url);
  const leftover = GENERIC_MSG;
  const syncStore = { nudgeEnabled: true, nudgeEveryMin: 20, nudgeWindowHours: 4 };
  const localStore = {
    nudgeLastAt: 10_000_000,
    nudgeLastAtByKey: { [pk]: 10_000_000 },
    nudgePendingSend: { [pk]: { text: leftover, at: now - 60_000, attempts: 1 } },
  };
  const mk = (obj) => ({
    get: (defs) => Promise.resolve({ ...defs, ...obj }),
    set: (o) => { Object.assign(obj, o); return Promise.resolve(); },
  });
  const ta = {
    tagName: 'TEXTAREA', value: leftover, isConnected: true, disabled: false,
    getAttribute: () => null, getBoundingClientRect: () => ({ width: 100, height: 30 }),
    focus() {}, select() {}, dispatchEvent() {},
  };
  const btn = {
    tagName: 'BUTTON', disabled: false, isConnected: true,
    getAttribute: () => null, getBoundingClientRect: () => ({ width: 30, height: 30 }),
    click() { clicks++; },
  };
  globalThis.window = { location: { href: url } };
  globalThis.document = {
    location: { href: url },
    querySelectorAll: (sel) => (sel.includes('textarea') ? [ta] : sel.includes('button') ? [btn] : []),
    getElementById: () => null,
  };
  globalThis.getComputedStyle = () => ({ display: 'block', visibility: 'visible', opacity: '1' });
  globalThis.chrome = {
    runtime: { id: 'test', onMessage: { addListener() {}, removeListener() {} } },
    storage: {
      sync: mk(syncStore),
      local: mk(localStore),
      onChanged: { addListener() {} },
    },
  };
  Date.now = () => now;
  try {
    const h = NudgeMode.attachContentScript({
      marker: 'duet-test-p1-1a',
      composerSelectors: ['textarea'],
      sendButtonSelectors: ['button'],
      checkCredit: async () => { calls++; return { allow: false, reason: 'exhausted' }; },
    });
    await new Promise((r) => setTimeout(r, 40));
    h.check();
    await new Promise((r) => setTimeout(r, 40));
    assert.equal(calls, 1, 'checkCredit must be called only once across two ticks');
    assert.equal(clicks, 0);
    assert.equal(ta.value, leftover);
    assert.equal(localStore.nudgePendingSend[pk], undefined, 'pending nudge must be cleared on denial');
    h.stop();
  } finally {
    globalThis.document = savedDoc;
    globalThis.window = savedWin;
    globalThis.chrome = savedChrome;
    globalThis.getComputedStyle = savedGCS;
    Date.now = savedNow;
  }
});

test('P1#1b: attachContentScript skips checkCredit and backs off when non-owned user draft is present', async () => {
  const savedDoc = globalThis.document;
  const savedWin = globalThis.window;
  const savedChrome = globalThis.chrome;
  const savedGCS = globalThis.getComputedStyle;
  const savedNow = Date.now;
  let calls = 0;
  let clicks = 0;
  let lastAtWrites = 0;
  const now = 10_000_000 + 25 * 60 * 1000;
  const url = 'https://claude.ai/duet';
  const pk = NudgeMode.pageKey(url);
  const syncStore = { nudgeEnabled: true, nudgeEveryMin: 20, nudgeWindowHours: 4 };
  const localStore = { nudgeLastAt: 10_000_000, nudgeLastAtByKey: { [pk]: 10_000_000 }, nudgePendingSend: {} };
  const mk = (obj, onSet) => ({
    get: (defs) => Promise.resolve({ ...defs, ...obj }),
    set: (o) => { Object.assign(obj, o); if (onSet) onSet(o); return Promise.resolve(); },
  });
  const ta = {
    tagName: 'TEXTAREA', value: 'user own draft', isConnected: true, disabled: false,
    getAttribute: () => null, getBoundingClientRect: () => ({ width: 100, height: 30 }),
    focus() {}, select() {}, dispatchEvent() {},
  };
  const btn = {
    tagName: 'BUTTON', disabled: false, isConnected: true,
    getAttribute: () => null, getBoundingClientRect: () => ({ width: 30, height: 30 }),
    click() { clicks++; },
  };
  globalThis.window = { location: { href: url } };
  globalThis.document = {
    location: { href: url },
    querySelectorAll: (sel) => (sel.includes('textarea') ? [ta] : sel.includes('button') ? [btn] : []),
    getElementById: () => null,
  };
  globalThis.getComputedStyle = () => ({ display: 'block', visibility: 'visible', opacity: '1' });
  globalThis.chrome = {
    runtime: { id: 'test', onMessage: { addListener() {}, removeListener() {} } },
    storage: {
      sync: mk(syncStore),
      local: mk(localStore, (o) => {
        if ('nudgeLastAt' in o || 'nudgeLastAtByKey' in o) lastAtWrites++;
      }),
      onChanged: { addListener() {} },
    },
  };
  Date.now = () => now;
  try {
    const h = NudgeMode.attachContentScript({
      marker: 'duet-test-p1-1b',
      composerSelectors: ['textarea'],
      sendButtonSelectors: ['button'],
      checkCredit: async () => { calls++; return { allow: true, reason: 'available' }; },
    });
    await new Promise((r) => setTimeout(r, 40));
    h.check();
    await new Promise((r) => setTimeout(r, 40));
    assert.equal(calls, 0, 'checkCredit must not be called when non-owned user draft is present');
    assert.equal(clicks, 0);
    assert.equal(ta.value, 'user own draft');
    assert.equal(lastAtWrites, 1);
    h.stop();
  } finally {
    globalThis.document = savedDoc;
    globalThis.window = savedWin;
    globalThis.chrome = savedChrome;
    globalThis.getComputedStyle = savedGCS;
    Date.now = savedNow;
  }
});

test('exact-match requireAssignment, Dot URL-only, Muse root-only, TG/WA prefixed keys, recipient recheck', async () => {
  const s = { assignments: { Instinct: 'x', 'telegram:instinct': 'y', 'whatsapp:instinct': 'w', 'https://chatgpt.com/dots/pinned': 'd' } };
  assert.equal(N.resolveAssignment(s, { title: 'Instinct', matchByTitleOnly: true })?.key, 'instinct');
  assert.equal(N.resolveAssignment(s, { title: 'Fake Instinct', matchByTitleOnly: true }), null);
  assert.equal(N.resolveAssignment(s, { url: 'https://web.telegram.org/?q=instinct', title: 'Other', requireAssignment: true }), null);
  assert.equal(N.resolveAssignment(s, { targetKey: 'telegram:instinct', exactMatch: true })?.key, 'telegram:instinct');
  assert.equal(N.resolveAssignment(s, { targetKey: 'whatsapp:instinct', exactMatch: true })?.key, 'whatsapp:instinct');
  assert.equal(N.resolveAssignment(s, { targetKey: 'telegram:fake instinct', exactMatch: true }), null); assert.equal(N.resolveAssignment(s, { title: 'telegram:instinct', targetKey: 'telegram:telegram:instinct', exactMatch: true }), null);
  assert.equal(N.resolveAssignment(s, { url: 'https://chatgpt.com/dots/pinned?x=1', matchByExactUrlOnly: true })?.key, 'https://chatgpt.com/dots/pinned');
  assert.equal(N.resolveAssignment(s, { url: 'https://chatgpt.com/dots/unassigned', title: 'Instinct', matchByExactUrlOnly: true }), null);
  assert.equal(N.resolveAssignment({ assignments: { 'whatsapp:instinct': 'w' } }, { title: 'Instinct', url: 'https://web.whatsapp.com/whatsapp:instinct' }), null); assert.equal(N.resolveAssignment({ assignments: { 'telegram:instinct': 'y' } }, { title: 'telegram:instinct', url: 'https://web.telegram.org/k/#telegram:instinct' }), null);
  const dp = stuckComposerPage({ sync: { nudgeAssignments: { 'https://chatgpt.com/dots/pinned': 'd' } }, attach: { requireAssignment: true, matchByExactUrlOnly: true } }); dp.url = 'https://chatgpt.com/dots/unassigned'; const dt = await dp.mount(); await dt.after(25); assert.equal(dp.sent.length, 0); assert.equal((await dt.sendNow()).ok, false); assert.equal(dp.sent.length, 0); dt.stop();
  const museSrc = fs.readFileSync(path.join(SHARED_DIR, '..', 'muse-auto-approve', 'content.js'), 'utf8');
  const mm = museSrc.match(/function isAllowedNudgeUrl\(href\) \{[\s\S]*?\n  \}/); const museOk = (u) => vm.runInNewContext(mm[0] + '; isAllowedNudgeUrl(u)', { URL, u }); assert.deepEqual(['https://muse.ai/', 'https://muse.ai/?x=1', 'https://muse.ai/chat', 'https://muse.ai/chat/abc', 'http://muse.ai/'].map(museOk), [true, true, false, false, false]);
  const dotCfg = require(path.join(SHARED_DIR, '..', 'dot-auto-approve', 'approver.config.js'));
  assert.equal(dotCfg.requireNudgeAssignment, true);
  assert.match(fs.readFileSync(path.join(SHARED_DIR, '..', 'telegram-nudger', 'content.js'), 'utf8'), /targetKey: 'telegram:' \+ chat/);
  assert.match(fs.readFileSync(path.join(SHARED_DIR, '..', 'whatsapp-nudger', 'content.js'), 'utf8'), /targetKey: 'whatsapp:' \+ chat/);
  assert.match(SRC, /if \(!recipientAllowed\(c, pk\)\) return \{ allow: false, reason: 'chat changed' \}/);
});
