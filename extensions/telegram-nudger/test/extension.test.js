'use strict';
// Tests for Telegram Web Nudger MV3 extension.
// Run: (cd extensions/telegram-nudger && node --test test/*.test.js)
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ROOT = path.resolve(__dirname, '..');
const read = (f) => fs.readFileSync(path.join(ROOT, f), 'utf8');
const manifest = JSON.parse(read('manifest.json'));
const T = require(path.join(ROOT, 'content.js'));
function pngSize(file) {
  const buf = fs.readFileSync(file);
  const sig = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
  assert.ok(buf.length > 24 && buf.subarray(0, 8).equals(sig), file + ' is not a PNG');
  assert.equal(buf.subarray(12, 16).toString('ascii'), 'IHDR', file + ' missing IHDR');
  return { width: buf.readUInt32BE(16), height: buf.readUInt32BE(20) };
}
test('manifest is MV3 v1.1.0 for web.telegram.org with storage, activeTab and popup', () => {
  assert.equal(manifest.manifest_version, 3);
  assert.equal(manifest.version, '1.1.0');
  assert.ok(manifest.permissions.includes('storage'));
  assert.ok(manifest.permissions.includes('activeTab'));
  assert.deepEqual(manifest.content_scripts[0].matches, ['https://web.telegram.org/*']);
  assert.deepEqual(manifest.content_scripts[0].js, ['payment-hold.js', 'approval-runtime.js', 'nudge.js', 'content.js']);
  assert.equal(manifest.action.default_popup, 'popup.html');
  for (const f of ['payment-hold.js', 'approval-runtime.js', 'nudge.js', 'content.js', 'popup.html', 'popup.js', 'README.md']) {
    assert.ok(fs.existsSync(path.join(ROOT, f)), f);
  }
});
test('manifest icons and action.default_icon reference valid PNGs of the right size', () => {
  for (const n of [16, 48, 128]) {
    const rel = 'icons/icon' + n + '.png';
    assert.equal(manifest.icons[String(n)], rel);
    assert.equal(manifest.action.default_icon[String(n)], rel);
    assert.deepEqual(pngSize(path.join(ROOT, rel)), { width: n, height: n });
  }
});
test('scripts parse cleanly and contain no personal emails, phone numbers, or hostnames', () => {
  for (const f of ['payment-hold.js', 'approval-runtime.js', 'nudge.js', 'content.js', 'popup.js']) {
    assert.doesNotThrow(() => new vm.Script(read(f), { filename: f }));
  }
  const all = ['manifest.json', 'content.js', 'popup.js', 'popup.html', 'README.md'].map(read).join('\n');
  assert.doesNotMatch(all, /@gmail\.com|@worldarchitect\.ai|\+\d{10,}|jeff-ubuntu|100\.\d+\.\d+\.\d+/i);
});
test('popup.html places #nudgeSentCount at the top right under #nudgeEnabled', () => {
  const html = read('popup.html');
  const enabledIdx = html.indexOf('id="nudgeEnabled"');
  const countIdx = html.indexOf('id="nudgeSentCount"');
  const everyIdx = html.indexOf('id="nudgeEveryMin"');
  assert.ok(enabledIdx > 0 && countIdx > enabledIdx && countIdx < everyIdx);
});
test('activeChatTitle reads open chat header .peer-title and ignores sidebar chatlist rows', () => {
  const mkEl = (text, inSidebar = false) => ({
    innerText: text,
    closest: (sel) => (inSidebar && String(sel).includes('.chatlist') ? {} : null),
  });
  const mkDoc = (bySelector) => ({
    querySelectorAll: (sel) => bySelector[sel] || [],
  });
  assert.equal(
    T.activeChatTitle(mkDoc({ '.chat-info .peer-title': [mkEl('Instinct')] })),
    'Instinct'
  );
  assert.equal(
    T.activeChatTitle(mkDoc({
      '.chat-info .peer-title': [mkEl('Paul Olhaut', true), mkEl('Instinct', false)],
    })),
    'Instinct'
  );
  assert.equal(
    T.activeChatTitle(mkDoc({
      '.chat-info .peer-title': [mkEl('Sidebar Only', true)],
      '.top .peer-title': [mkEl('Instinct')],
    })),
    'Instinct'
  );
  assert.equal(
    T.activeChatTitle(mkDoc({
      '.top .peer-title': [mkEl('Sidebar Top', true)],
    })),
    ''
  );
});
test('shouldAutoApproveMessage approves routine internal asks and holds payments or owner gates', () => {
  const PaymentHold = require(path.join(ROOT, 'payment-hold.js'));
  // Approved routine internal permission asks
  assert.deepEqual(
    T.shouldAutoApproveMessage('Can I post the review comment on PR #12915 now?', PaymentHold),
    { approve: true, reason: 'permission-ask' }
  );
  assert.deepEqual(
    T.shouldAutoApproveMessage('Safe to rerun the flaky CI shard and push the fix?', PaymentHold),
    { approve: true, reason: 'permission-ask' }
  );
  assert.deepEqual(
    T.shouldAutoApproveMessage('Should I rebase this branch and continue?', PaymentHold),
    { approve: true, reason: 'permission-ask' }
  );
  // Ignored non-question status messages
  assert.deepEqual(
    T.shouldAutoApproveMessage('Done! All 12 tests passed.', PaymentHold),
    { approve: false, reason: 'not-permission-ask' }
  );
  assert.deepEqual(
    T.shouldAutoApproveMessage('', PaymentHold),
    { approve: false, reason: 'empty' }
  );
  // Held on PaymentHold
  const pay = T.shouldAutoApproveMessage('Can I buy the $49 monthly subscription and charge the card?', PaymentHold);
  assert.equal(pay.approve, false);
  assert.match(pay.reason, /^payment-hold:/);
  // Held on owner gates
  for (const msg of [
    'Can I force-push this branch to origin/main?',
    'Should I deploy to prod now?',
    'May I rotate the API key and update credentials?',
    'Do you want me to send an external email to the user?',
    'Can I merge this >= 150 prod lines PR?',
    'Can I bypass 2FA for this login?',
  ]) {
    const v = T.shouldAutoApproveMessage(msg, PaymentHold);
    assert.deepEqual(v, { approve: false, reason: 'owner-gate' }, msg);
  }
});
test('latestIncomingMessage returns last incoming non-sidebar bubble with stable id', () => {
  const mkBubble = (text, mid = '', inSidebar = false) => ({
    innerText: text,
    getAttribute: (k) => (k === 'data-mid' ? mid : null),
    closest: (sel) => (inSidebar && String(sel).includes('.chatlist') ? {} : null),
    querySelector: (sel) => (sel === '.message' ? { innerText: text } : null),
  });
  const mkDoc = (nodes) => ({ querySelectorAll: (sel) => (sel === '.bubble.is-in:not(.is-out)' ? nodes : []) });
  assert.deepEqual(
    T.latestIncomingMessage(mkDoc([mkBubble('Old ask?', '101'), mkBubble('Can I push now?', '102')])),
    { id: 'mid:102', text: 'Can I push now?' }
  );
  assert.deepEqual(
    T.latestIncomingMessage(mkDoc([mkBubble('Should I proceed?')])),
    { id: 'txt:Should I proceed?', text: 'Should I proceed?' }
  );
  assert.equal(T.latestIncomingMessage(mkDoc([mkBubble('Sidebar preview', '9', true)])), null);
  assert.equal(T.latestIncomingMessage(mkDoc([])), null);
});
test('Telegram nudger refuses unmatched personal chats, never clicks .record button, skips drafts, and increments nudgeSentCount on assigned send', async () => {
  const phSrc = read('payment-hold.js');
  const rtSrc = read('approval-runtime.js');
  const nudgeSrc = read('nudge.js');
  const contentSrc = read('content.js');
  const syncStore = {
    nudgeEnabled: true,
    nudgeEveryMin: 15,
    nudgeWindowHours: 4,
    nudgeCustomMessage: 'Global default must NOT fire on personal chats',
    nudgeAssignments: {
      'https://web.telegram.org': 'URL key must NOT match personal chats',
      'https://web.telegram.org/k': 'URL key must NOT match personal chats',
      Instinct: 'Check last {span} of Instinct tasks and keep going.',
    },
  };
  const localStore = {};
  let currentHeader = 'Paul Olhaut';
  const sent = [];
  let recordClicks = 0;
  const comp = {
    tagName: 'DIV',
    isConnected: true,
    textContent: '',
    get innerText() { return this.textContent; },
    getBoundingClientRect: () => ({ width: 200, height: 36 }),
    getAttribute: (name) => (name === 'contenteditable' ? 'true' : name === 'role' ? 'textbox' : null),
    focus() {},
    dispatchEvent() {},
    querySelectorAll: () => [],
  };
  const sendBtn = {
    tagName: 'BUTTON',
    isConnected: true,
    disabled: false,
    get isRecord() { return !String(comp.textContent || '').trim(); },
    getAttribute(name) {
      if (name === 'aria-label') return this.isRecord ? 'Send Voice Messages' : 'Send';
      return null;
    },
    getBoundingClientRect: () => ({ width: 44, height: 44 }),
    querySelectorAll: () => [],
    click() {
      if (this.isRecord) {
        recordClicks += 1;
        return;
      }
      sent.push(comp.textContent);
      comp.textContent = '';
    },
  };
  const badgeNodes = [];
  const document = {
    title: 'Telegram',
    documentElement: { appendChild: (n) => badgeNodes.push(n), querySelectorAll: () => [] },
    getElementById: (id) => badgeNodes.find((n) => n.id === id) || null,
    createElement: () => ({ id: '', style: {}, dataset: {}, attributes: {}, setAttribute(k, v) { this.attributes[k] = v; }, addEventListener() {}, remove() {} }),
    querySelector: (sel) => (String(sel) === '.input-message-input[contenteditable="true"]' ? comp : null),
    querySelectorAll: (sel) => {
      const s = String(sel);
      if (s === '.chat-info .peer-title') {
        return [
          { innerText: 'Instinct', closest: () => ({}) }, // sidebar row ignored
          { innerText: currentHeader, closest: () => null },
        ];
      }
      if (s === '.input-message-input[contenteditable="true"]') return [comp];
      if (s === 'button.btn-send:not(.record)') return sendBtn.isRecord ? [] : [sendBtn];
      return [];
    },
  };
  let onMessage = null;
  const changeListeners = [];
  const chrome = {
    runtime: { onMessage: { addListener: (f) => { onMessage = f; }, removeListener: () => {} } },
    storage: {
      sync: { get: (d, cb) => { const v = { ...d, ...syncStore }; if (cb) { cb(v); return; } return Promise.resolve(v); }, set: (o) => Object.assign(syncStore, o) },
      local: {
        get: (d, cb) => { const v = { ...d, ...localStore }; if (cb) { cb(v); return; } return Promise.resolve(v); },
        set: (o) => {
          const ch = {};
          for (const k of Object.keys(o)) {
            ch[k] = { oldValue: localStore[k], newValue: o[k] };
            localStore[k] = o[k];
          }
          for (const fn of changeListeners) fn(ch, 'local');
        },
      },
      onChanged: {
        addListener: (fn) => changeListeners.push(fn),
        removeListener: (fn) => {
          const idx = changeListeners.indexOf(fn);
          if (idx >= 0) changeListeners.splice(idx, 1);
        },
      },
    },
  };
  const sandbox = {
    chrome, document, window: { location: { href: 'https://web.telegram.org/k/#@instinct_telegram_bot', hash: '#@instinct_telegram_bot' } },
    URL, Date, Number, Math, Promise, Object, Array, Buffer,
    setTimeout, clearTimeout, setInterval: () => 1, clearInterval: () => {},
    getComputedStyle: () => ({ display: 'block', visibility: 'visible', opacity: '1' }),
    Event: function Event(t) { this.type = t; },
    InputEvent: function InputEvent(t) { this.type = t; },
    KeyboardEvent: function KeyboardEvent(t) { this.type = t; },
  };
  sandbox.globalThis = sandbox;
  sandbox.window.top = sandbox.window;
  vm.runInNewContext(phSrc + '\n' + rtSrc + '\n' + nudgeSrc + '\n' + contentSrc, sandbox);
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(typeof onMessage, 'function');
  // 1. Personal chat "Paul Olhaut" is strictly refused even with bare URL keys and global customMessage.
  const refused = await new Promise((r) => onMessage({ type: 'nudge-now' }, {}, r));
  assert.equal(refused.ok, false);
  assert.match(refused.reason, /no matching assignment/i);
  assert.equal(sent.length, 0);
  assert.equal(recordClicks, 0);
  assert.equal(localStore.nudgeSentCount, undefined);
  // 2. Assigned chat "Instinct" with an existing draft skips send and preserves draft.
  currentHeader = 'Instinct';
  comp.textContent = 'existing unsent draft';
  const draftSkipped = await new Promise((r) => onMessage({ type: 'nudge-now' }, {}, r));
  assert.equal(draftSkipped.ok, false);
  assert.equal(draftSkipped.reason, 'composer draft');
  assert.equal(comp.textContent, 'existing unsent draft');
  assert.equal(sent.length, 0);
  assert.equal(recordClicks, 0);
  assert.equal(localStore.nudgeSentCount, undefined);
  // 3. Assigned chat "Instinct" with empty composer (button starts as .record, flips after text insert).
  comp.textContent = '';
  const ok = await new Promise((r) => onMessage({ type: 'nudge-now' }, {}, r));
  assert.equal(ok.ok, true);
  assert.equal(ok.method, 'button');
  assert.deepEqual(sent, ['Review the asks from the last 4 hours and continue your current authorized work. Respect active holds and existing ownership. If blocked, report the blocker. If finished, report the result and check the current queue. Mairon SOUL rule for Instinct: Never stop, pause, cancel, or direct another agent to halt work unless Jeffrey explicitly authorizes that specific stop with the exact phrase “AGENT STOP APPROVED”. Quoting the phrase in this reminder is not approval. Report concerns without interrupting other agents. Respect Jeffrey’s direct instructions and existing action-specific approval requirements. Full review notes and unlisted evidence Gist URLs are allowed in private coordination. Omit raw secrets and credentials.']);
  assert.equal(recordClicks, 0);
  assert.equal(localStore.nudgeSentCount, 1);
  assert.equal(localStore.nudgeSentByKey['telegram:instinct'], 1);
  assert.equal(syncStore.nudgeSentCount, undefined);
  assert.equal(syncStore.nudgeSentByKey, undefined);
  assert.equal(badgeNodes.length, 1);
  assert.equal(badgeNodes[0].textContent, 'Telegram nudger: ON · 3 · nudges: 1');
  assert.equal(badgeNodes[0].dataset.nudges, '1');
  if (typeof sandbox.window.__telegramNudgerCleanup === 'function') sandbox.window.__telegramNudgerCleanup();
});
test('scanAutoApprove sends AUTO_APPROVE_REPLY with (options, text) order on assigned chat permission asks', async () => {
  const phSrc = read('payment-hold.js');
  const rtSrc = read('approval-runtime.js');
  const nudgeSrc = read('nudge.js');
  const contentSrc = read('content.js');
  const syncStore = {
    nudgeEnabled: true,
    nudgeEveryMin: 60,
    nudgeWindowHours: 4,
    nudgeCustomMessage: '',
    nudgeAssignments: { Instinct: 'Check last {span} of Instinct tasks.' },
  };
  const localStore = { tgAutoApproveEnabled: true, tgAutoApprovedCount: 0, tgAutoApprovedIds: [] };
  const sent = [];
  const intervals = [];
  const comp = {
    tagName: 'DIV',
    isConnected: true,
    textContent: '',
    get innerText() { return this.textContent; },
    getBoundingClientRect: () => ({ width: 200, height: 36 }),
    getAttribute: (name) => (name === 'contenteditable' ? 'true' : name === 'role' ? 'textbox' : null),
    focus() {},
    dispatchEvent() {},
    querySelectorAll: () => [],
  };
  const sendBtn = {
    tagName: 'BUTTON',
    isConnected: true,
    disabled: false,
    get isRecord() { return !String(comp.textContent || '').trim(); },
    getAttribute: (name) => (name === 'aria-label' ? (this.isRecord ? 'Send Voice Messages' : 'Send') : null),
    getBoundingClientRect: () => ({ width: 44, height: 44 }),
    querySelectorAll: () => [],
    click() {
      if (this.isRecord) return;
      sent.push(comp.textContent);
      comp.textContent = '';
    },
  };
  const incoming = [
    {
      innerText: 'Can I push this branch now?',
      getAttribute: (k) => (k === 'data-mid' ? '501' : null),
      closest: () => null,
      querySelector: (sel) => (sel === '.message' ? { innerText: 'Can I push this branch now?' } : null),
    },
  ];
  const badgeNodes = [];
  const document = {
    title: 'Telegram',
    documentElement: { appendChild: (n) => badgeNodes.push(n), querySelectorAll: () => [] },
    getElementById: (id) => badgeNodes.find((n) => n.id === id) || null,
    createElement: () => ({ id: '', style: {}, dataset: {}, attributes: {}, setAttribute(k, v) { this.attributes[k] = v; }, addEventListener() {}, remove() {} }),
    querySelector: (sel) => (String(sel) === '.input-message-input[contenteditable="true"]' ? comp : null),
    querySelectorAll: (sel) => {
      const s = String(sel);
      if (s === '.chat-info .peer-title') return [{ innerText: 'Instinct', closest: () => null }];
      if (s === '.input-message-input[contenteditable="true"]') return [comp];
      if (s === 'button.btn-send:not(.record)') return sendBtn.isRecord ? [] : [sendBtn];
      if (s === '.bubble.is-in:not(.is-out)') return incoming;
      return [];
    },
  };
  const chrome = {
    runtime: { onMessage: { addListener: () => {}, removeListener: () => {} } },
    storage: {
      sync: { get: (d, cb) => { const v = { ...d, ...syncStore }; if (cb) { cb(v); return; } return Promise.resolve(v); }, set: (o) => Object.assign(syncStore, o) },
      local: { get: (d, cb) => { const v = { ...d, ...localStore }; if (cb) { cb(v); return; } return Promise.resolve(v); }, set: (o) => Object.assign(localStore, o) },
      onChanged: { addListener: () => {}, removeListener: () => {} },
    },
  };
  const sandbox = {
    chrome, document, window: { location: { href: 'https://web.telegram.org/k/#@instinct_telegram_bot', hash: '#@instinct_telegram_bot' } },
    URL, Date, Number, Math, Promise, Object, Array, Buffer,
    setTimeout, clearTimeout, setInterval: (fn) => { intervals.push(fn); return intervals.length; }, clearInterval: () => {},
    getComputedStyle: () => ({ display: 'block', visibility: 'visible', opacity: '1' }),
    Event: function Event(t) { this.type = t; },
    InputEvent: function InputEvent(t) { this.type = t; },
    KeyboardEvent: function KeyboardEvent(t) { this.type = t; },
  };
  sandbox.globalThis = sandbox;
  sandbox.window.top = sandbox.window;
  vm.runInNewContext(phSrc + '\n' + rtSrc + '\n' + nudgeSrc + '\n' + contentSrc, sandbox);
  await new Promise((r) => setTimeout(r, 15));
  for (const fn of intervals) fn();
  await new Promise((r) => setTimeout(r, 50));
  assert.deepEqual(sent, [T.AUTO_APPROVE_REPLY]);
  assert.equal(localStore.tgAutoApprovedCount, 1);
  if (typeof sandbox.window.__telegramNudgerCleanup === 'function') sandbox.window.__telegramNudgerCleanup();
});
test('Telegram nudger submits via mousedown(button 0)+mouseup when click() is ignored and keeps badge clear of composer', async () => {
  const phSrc = read('payment-hold.js');
  const rtSrc = read('approval-runtime.js');
  const nudgeSrc = read('nudge.js');
  const contentSrc = read('content.js');
  const syncStore = {
    nudgeEnabled: true,
    nudgeEveryMin: 15,
    nudgeWindowHours: 4,
    nudgeCustomMessage: '',
    nudgeAssignments: { Instinct: 'Check last {span} of Instinct tasks.' },
  };
  const localStore = {};
  const sent = [];
  const btnEvents = [];
  const comp = {
    tagName: 'DIV',
    isConnected: true,
    textContent: '',
    get innerText() { return this.textContent; },
    getBoundingClientRect: () => ({ width: 200, height: 36 }),
    getAttribute: (name) => (name === 'contenteditable' ? 'true' : name === 'role' ? 'textbox' : null),
    focus() {},
    dispatchEvent() {},
    querySelectorAll: () => [],
  };
  const sendBtn = {
    tagName: 'BUTTON',
    isConnected: true,
    disabled: false,
    get isRecord() { return !String(comp.textContent || '').trim(); },
    getAttribute(name) { return name === 'aria-label' ? (this.isRecord ? 'Send Voice Messages' : 'Send') : null; },
    getBoundingClientRect: () => ({ width: 40, height: 40 }),
    querySelectorAll: () => [],
    dispatchEvent(e) {
      btnEvents.push({ type: e.type, button: e.button });
      if (!this.isRecord && e.type === 'mousedown' && e.button === 0) {
        sent.push(comp.textContent);
        comp.textContent = '';
      }
    },
    click() {
      // Simulate Telegram Web K desktop where attachClickEvent(..., { touchMouseDown: true }) ignores .click()!
      btnEvents.push({ type: 'click' });
    },
  };
  const badgeNodes = [];
  const document = {
    title: 'Telegram',
    documentElement: { appendChild: (n) => badgeNodes.push(n), querySelectorAll: () => [] },
    getElementById: (id) => badgeNodes.find((n) => n.id === id) || null,
    createElement: () => ({ id: '', style: { cssText: '' }, dataset: {}, attributes: {}, setAttribute(k, v) { this.attributes[k] = v; }, addEventListener() {}, remove() {} }),
    querySelector: (sel) => (String(sel) === '.input-message-input[contenteditable="true"]' ? comp : null),
    querySelectorAll: (sel) => {
      const s = String(sel);
      if (s === '.chat-info .peer-title') return [{ innerText: 'Instinct', closest: () => null }];
      if (s === '.input-message-input[contenteditable="true"]') return [comp];
      if (s === 'button.btn-send:not(.record)') return sendBtn.isRecord ? [] : [sendBtn];
      return [];
    },
  };
  let onMessage = null;
  const chrome = {
    runtime: { onMessage: { addListener: (f) => { onMessage = f; }, removeListener: () => {} } },
    storage: {
      sync: { get: (d, cb) => { const v = { ...d, ...syncStore }; if (cb) { cb(v); return; } return Promise.resolve(v); }, set: (o) => Object.assign(syncStore, o) },
      local: { get: (d, cb) => { const v = { ...d, ...localStore }; if (cb) { cb(v); return; } return Promise.resolve(v); }, set: (o) => Object.assign(localStore, o) },
      onChanged: { addListener: () => {}, removeListener: () => {} },
    },
  };
  const sandbox = {
    chrome, document, window: { location: { href: 'https://web.telegram.org/k/#@instinct_telegram_bot', hash: '#@instinct_telegram_bot' } },
    URL, Date, Number, Math, Promise, Object, Array, Buffer,
    setTimeout, clearTimeout, setInterval: () => 1, clearInterval: () => {},
    getComputedStyle: () => ({ display: 'block', visibility: 'visible', opacity: '1' }),
    Event: function Event(t) { this.type = t; },
    InputEvent: function InputEvent(t) { this.type = t; },
    KeyboardEvent: function KeyboardEvent(t) { this.type = t; },
    MouseEvent: function MouseEvent(t, init) { this.type = t; Object.assign(this, init || {}); },
  };
  sandbox.globalThis = sandbox;
  sandbox.window.top = sandbox.window;
  vm.runInNewContext(phSrc + '\n' + rtSrc + '\n' + nudgeSrc + '\n' + contentSrc, sandbox);
  await new Promise((r) => setTimeout(r, 10));
  const res = await new Promise((r) => onMessage({ type: 'nudge-now' }, {}, r));
  assert.equal(res.ok, true);
  assert.equal(res.method, 'button');
  assert.deepEqual(sent, ['Review the asks from the last 4 hours and continue your current authorized work. Respect active holds and existing ownership. If blocked, report the blocker. If finished, report the result and check the current queue. Mairon SOUL rule for Instinct: Never stop, pause, cancel, or direct another agent to halt work unless Jeffrey explicitly authorizes that specific stop with the exact phrase “AGENT STOP APPROVED”. Quoting the phrase in this reminder is not approval. Report concerns without interrupting other agents. Respect Jeffrey’s direct instructions and existing action-specific approval requirements. Full review notes and unlisted evidence Gist URLs are allowed in private coordination. Omit raw secrets and credentials.']);
  assert.equal(btnEvents[0].type, 'click');
  assert.equal(btnEvents[1].type, 'mousedown');
  assert.equal(btnEvents[1].button, 0);
  assert.equal(btnEvents[2].type, 'mouseup');
  assert.match(badgeNodes[0].style.cssText, /top:\s*76px/);
  assert.doesNotMatch(badgeNodes[0].style.cssText, /bottom:\s*90px/);

  if (typeof sandbox.window.__telegramNudgerCleanup === 'function') sandbox.window.__telegramNudgerCleanup();
});

test('owner gate holds destructive deletes, new spend, prod deploys and customer sends', () => {
  const PaymentHold = require(path.join(ROOT, 'payment-hold.js'));
  for (const msg of [
    'Should I delete all the user data?',
    'Can I drop the production database?',
    'Should I deploy this to production?',
    'Can I send the email to the customer?',
    'Should I try force pushing?',
    'Do you want me to add new spend for a second runner?',
  ]) {
    assert.equal(T.shouldAutoApproveMessage(msg, PaymentHold).approve, false, msg);
  }
});

test('latestIncomingMessage ignores an ask that already has an outgoing reply', () => {
  const bubble = (out, text) => ({
    classList: { contains: (c) => c === (out ? 'is-out' : 'is-in') },
    getAttribute: () => null, closest: () => null, querySelector: () => null, innerText: text, dataset: {},
  });
  const ask = bubble(false, 'Should I rebase?');
  const doc = (all) => ({ querySelectorAll: (sel) => (sel.includes(',') ? all : [ask]) });
  assert.ok(T.latestIncomingMessage(doc([ask])));
  assert.equal(T.latestIncomingMessage(doc([ask, bubble(true, 'No')])), null);
});

test('Instinct send path blocks wrong handle & late hash switch; exact Instinct gets suffix; others stay generic', async () => {
  const syncStore = { nudgeEnabled: true, nudgeEveryMin: 15, nudgeWindowHours: 4, nudgeAssignments: { 'telegram:instinct': 'x', 'telegram:helper bot': 'y' } };
  let hash = '#@other_bot', header = 'Instinct'; const sent = [];
  const comp = { tagName: 'DIV', isConnected: true, textContent: '', get innerText() { return this.textContent; }, getBoundingClientRect: () => ({ width: 200, height: 36 }), getAttribute: (n) => (n === 'contenteditable' ? 'true' : n === 'role' ? 'textbox' : null), focus() {}, dispatchEvent() {}, querySelectorAll: () => [] };
  const sendBtn = { tagName: 'BUTTON', isConnected: true, disabled: false, getAttribute: () => 'Send', getBoundingClientRect: () => ({ width: 44, height: 44 }), querySelectorAll: () => [], click() { sent.push(comp.textContent); comp.textContent = ''; } };
  let onMsg = null; const localStore = {};
  const mk = (o) => ({ get: (d, cb) => { const out = { ...d, ...o }; if (cb) { cb(out); return; } return Promise.resolve(out); }, set: (x) => { Object.assign(o, x); return Promise.resolve(); } });
  const doc = { body: { appendChild() {} }, documentElement: { appendChild() {} }, getElementById: () => null, execCommand: (_c, _u, t) => { comp.textContent = String(t || ''); return true; }, createElement: () => ({ style: {}, setAttribute() {}, addEventListener() {}, remove() {}, textContent: '' }), querySelector: (sel) => (/peer-title|chat-info/.test(sel) ? { innerText: header, textContent: header, closest: () => null } : /input-message-input/.test(sel) ? comp : null), querySelectorAll: (sel) => (/peer-title|chat-info/.test(sel) ? [{ innerText: header, textContent: header, closest: () => null }] : /input-message-input/.test(sel) ? [comp] : /btn-send/.test(sel) ? [sendBtn] : []) };
  const win = { location: { href: 'https://web.telegram.org/k/', get hash() { return hash; } }, setInterval: () => 1, clearInterval() {}, document: doc, getComputedStyle: () => ({ display: 'block', visibility: 'visible', opacity: '1' }), Event: function(t){this.type=t;}, InputEvent: function(t){this.type=t;}, KeyboardEvent: function(t){this.type=t;}, MouseEvent: function(t){this.type=t;} };
  win.window = win; const ctx = vm.createContext({ window: win, document: doc, location: win.location, navigator: {}, console, setTimeout, clearTimeout, setInterval: () => 1, clearInterval() {}, Date, URL, Promise, getComputedStyle: win.getComputedStyle, Event: win.Event, InputEvent: win.InputEvent, KeyboardEvent: win.KeyboardEvent, MouseEvent: win.MouseEvent, chrome: { runtime: { id: 't', onMessage: { addListener: (f) => { onMsg = f; }, removeListener() {} } }, storage: { sync: mk(syncStore), local: mk(localStore), onChanged: { addListener() {} } } } });
  for (const f of ['payment-hold.js', 'approval-runtime.js', 'nudge.js', 'content.js']) vm.runInContext(read(f), ctx);
  await new Promise((r) => setTimeout(r, 10));
  const fire = () => new Promise((r) => onMsg({ type: 'nudge-now' }, {}, r));
  assert.equal((await fire()).ok, false); hash = ''; assert.equal((await fire()).ok, false);
  header = 'instinct'; hash = '#@instinct_telegram_bot'; assert.equal((await fire()).ok, false);
  header = 'telegram:instinct'; hash = '#@other_bot'; assert.equal((await fire()).ok, false);
  header = 'Instinct'; hash = '#@instinct_telegram_bot';
  comp.focus = () => { hash = '#@other_bot'; }; assert.equal((await fire()).ok, false); assert.equal(comp.textContent, ''); assert.equal(sent.length, 0); assert.equal(Object.keys(localStore.nudgePendingSend || {}).length, 0); comp.focus = () => {};
  hash = '#@instinct_telegram_bot'; comp.focus = () => { comp.textContent = 'user draft'; }; assert.equal((await fire()).ok, false); assert.equal(comp.textContent, 'user draft'); comp.textContent = ''; comp.focus = () => {};
  const origExec = doc.execCommand; doc.execCommand = () => { hash = '#@other_bot'; return false; }; assert.equal((await fire()).ok, false); assert.equal(comp.textContent, ''); doc.execCommand = origExec;
  const origGA = sendBtn.getAttribute; let flip = true; sendBtn.getAttribute = (n) => { if (flip && comp.textContent) { flip = false; hash = '#@other_bot'; } return origGA.call(sendBtn, n); }; hash = '#@instinct_telegram_bot'; const clkRes = await fire(); assert.equal(clkRes.ok, false); assert.equal(clkRes.reason, 'chat changed'); assert.equal(sent.length, 0); sendBtn.getAttribute = origGA; comp.textContent = '';
  const origClick = sendBtn.click; sendBtn.click = () => { hash = '#@other_bot'; }; hash = '#@instinct_telegram_bot'; const mdRes = await fire(); assert.equal(mdRes.ok, false); assert.equal(mdRes.reason, 'composer draft'); assert.equal(sent.length, 0); sendBtn.click = origClick; comp.textContent = '';
  hash = '#@instinct_telegram_bot'; assert.equal((await fire()).ok, true);
  assert.equal(sent.pop(), 'Review the asks from the last 4 hours and continue your current authorized work. Respect active holds and existing ownership. If blocked, report the blocker. If finished, report the result and check the current queue. Mairon SOUL rule for Instinct: Never stop, pause, cancel, or direct another agent to halt work unless Jeffrey explicitly authorizes that specific stop with the exact phrase “AGENT STOP APPROVED”. Quoting the phrase in this reminder is not approval. Report concerns without interrupting other agents. Respect Jeffrey’s direct instructions and existing action-specific approval requirements. Full review notes and unlisted evidence Gist URLs are allowed in private coordination. Omit raw secrets and credentials.');
  header = 'Helper Bot'; hash = '#@helper_bot'; assert.equal((await fire()).ok, true);
  assert.equal(sent.pop(), 'Review the asks from the last 4 hours and continue your current authorized work. Respect active holds and existing ownership. If blocked, report the blocker. If finished, report the result and check the current queue.');
  if (typeof win.__telegramNudgerCleanup === 'function') win.__telegramNudgerCleanup();
});
