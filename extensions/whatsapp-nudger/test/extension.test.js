'use strict';

// Tests for WhatsApp Web Nudger MV3 extension.
// Run: (cd extensions/whatsapp-nudger && node --test test/*.test.js)
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '..');
const read = (f) => fs.readFileSync(path.join(ROOT, f), 'utf8');
const manifest = JSON.parse(read('manifest.json'));
const W = require(path.join(ROOT, 'content.js'));

function pngSize(file) {
  const buf = fs.readFileSync(file);
  const sig = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
  assert.ok(buf.length > 24 && buf.subarray(0, 8).equals(sig), file + ' is not a PNG');
  assert.equal(buf.subarray(12, 16).toString('ascii'), 'IHDR', file + ' missing IHDR');
  return { width: buf.readUInt32BE(16), height: buf.readUInt32BE(20) };
}

test('manifest is MV3 v1.0.0 for web.whatsapp.com with storage, activeTab and popup', () => {
  assert.equal(manifest.manifest_version, 3);
  assert.equal(manifest.version, '1.0.0');
  assert.ok(manifest.permissions.includes('storage'));
  assert.ok(manifest.permissions.includes('activeTab'));
  assert.deepEqual(manifest.content_scripts[0].matches, ['https://web.whatsapp.com/*']);
  assert.deepEqual(manifest.content_scripts[0].js, ['approval-runtime.js', 'nudge.js', 'content.js']);
  assert.equal(manifest.action.default_popup, 'popup.html');
  for (const f of ['approval-runtime.js', 'nudge.js', 'content.js', 'popup.html', 'popup.js', 'README.md']) {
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
  for (const f of ['approval-runtime.js', 'nudge.js', 'content.js', 'popup.js']) {
    assert.doesNotThrow(() => new vm.Script(read(f), { filename: f }));
  }
  const all = ['manifest.json', 'content.js', 'popup.js', 'popup.html', 'README.md'].map(read).join('\n');
  assert.doesNotMatch(all, /@gmail\.com|@worldarchitect\.ai|\+\d{10,}|jeff-ubuntu|100\.\d+\.\d+\.\d+/i);
});

test('activeChatTitle reads conversation-info-header and ignores Business Account badge', () => {
  const mkDoc = (headerText, fallbackTexts = []) => ({
    querySelector: (sel) => (sel === '[data-testid="conversation-info-header"]' && headerText != null ? { innerText: headerText } : null),
    querySelectorAll: () => fallbackTexts.map((t) => ({ innerText: t })),
  });
  assert.equal(W.activeChatTitle(mkDoc('Instinct WhatsApp\nBusiness Account\nonline')), 'Instinct WhatsApp');
  assert.equal(W.activeChatTitle(mkDoc('Business Account\nInstinct')), 'Instinct');
  assert.equal(W.activeChatTitle(mkDoc(null, ['Business Account', 'Instinct WhatsApp'])), 'Instinct WhatsApp');
  assert.equal(W.activeChatTitle(mkDoc(null, ['online'])), '');
});

test('WhatsApp nudger refuses personal chats and URL-only keys; nudges only explicitly assigned assistant chats', async () => {
  const rtSrc = read('approval-runtime.js');
  const nudgeSrc = read('nudge.js');
  const contentSrc = read('content.js');
  const syncStore = {
    nudgeEnabled: true,
    nudgeEveryMin: 15,
    nudgeWindowHours: 4,
    nudgeCustomMessage: 'Global default must NOT fire on personal chats',
    nudgeAssignments: {
      'https://web.whatsapp.com': 'URL key must NOT match personal chats',
      'Instinct WhatsApp': 'Check last {span} of Instinct tasks and keep going.',
    },
  };
  const localStore = {};
  let currentHeader = 'Mom';
  const sent = [];
  const comp = {
    tagName: 'DIV',
    isConnected: true,
    textContent: '',
    get innerText() { return this.textContent; },
    getBoundingClientRect: () => ({ width: 100, height: 30 }),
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
    getBoundingClientRect: () => ({ width: 24, height: 24 }),
    querySelectorAll: () => [],
    click() { sent.push(comp.textContent); comp.textContent = ''; },
  };
  const badgeNodes = [];
  const document = {
    title: 'WhatsApp',
    documentElement: { appendChild: (n) => badgeNodes.push(n), querySelectorAll: () => [] },
    getElementById: (id) => badgeNodes.find((n) => n.id === id) || null,
    createElement: () => ({ id: '', style: {}, dataset: {}, attributes: {}, setAttribute(k, v) { this.attributes[k] = v; }, addEventListener() {}, remove() {} }),
    querySelector: (sel) => (sel === '[data-testid="conversation-info-header"]' ? { innerText: currentHeader } : null),
    querySelectorAll: (sel) => (String(sel).includes('conversation-compose-box-input') ? [comp] : String(sel).includes('Send') ? [sendBtn] : []),
  };
  let onMessage = null;
  const chrome = {
    runtime: { onMessage: { addListener: (f) => { onMessage = f; }, removeListener: () => {} } },
    storage: {
      sync: { get: (d, cb) => { const v = { ...d, ...syncStore }; if (cb) { cb(v); return; } return Promise.resolve(v); }, set: (o) => Object.assign(syncStore, o) },
      local: { get: (d, cb) => { const v = { ...d, ...localStore }; if (cb) { cb(v); return; } return Promise.resolve(v); }, set: (o) => Object.assign(localStore, o) },
      onChanged: { addListener: () => {} },
    },
  };
  const sandbox = {
    chrome, document, window: { location: { href: 'https://web.whatsapp.com/' } },
    URL, Date, Number, Math, Promise, Object, Array, Buffer,
    setTimeout, clearTimeout, setInterval: () => 1, clearInterval: () => {},
    getComputedStyle: () => ({ display: 'block', visibility: 'visible', opacity: '1' }),
    Event: function Event(t) { this.type = t; },
    InputEvent: function InputEvent(t) { this.type = t; },
    KeyboardEvent: function KeyboardEvent(t) { this.type = t; },
  };
  sandbox.globalThis = sandbox;
  sandbox.window.top = sandbox.window;
  vm.runInNewContext(rtSrc + '\n' + nudgeSrc + '\n' + contentSrc, sandbox);
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(typeof onMessage, 'function');
  // Personal chat "Mom" is refused even though a bare URL key and global customMessage exist.
  const refused = await new Promise((r) => onMessage({ type: 'nudge-now' }, {}, r));
  assert.equal(refused.ok, false);
  assert.match(refused.reason, /no matching assignment/i);
  assert.equal(sent.length, 0);
  assert.equal(localStore.nudgeSentCount, undefined);
  // Open "Instinct WhatsApp" -> matches assignment and sends.
  currentHeader = 'Instinct WhatsApp\nBusiness Account';
  const ok = await new Promise((r) => onMessage({ type: 'nudge-now' }, {}, r));
  assert.equal(ok.ok, true);
  assert.deepEqual(sent, ['Review the asks from the last 4 hours and continue your current authorized work. Respect active holds and existing ownership. If blocked, report the blocker. If finished, report the result and check the current queue.']);
  assert.equal(localStore.nudgeSentCount, 1);
  assert.equal(localStore.nudgeSentByKey['whatsapp:instinct whatsapp'], 1);
  if (typeof sandbox.window.__whatsappNudgerCleanup === 'function') sandbox.window.__whatsappNudgerCleanup();
});
