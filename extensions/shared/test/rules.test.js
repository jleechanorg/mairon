'use strict';

// Tests for the shared semantic auto-approve rules factory.
// Run: node --test extensions/shared/test/*.test.js
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const SHARED_DIR = path.join(__dirname, '..');
const CORE_SRC = fs.readFileSync(path.join(SHARED_DIR, 'semantic-approver.js'), 'utf8');
const Dot = require(path.join(SHARED_DIR, '..', 'dot-auto-approve', 'shared.js'));
const Duet = require(path.join(SHARED_DIR, '..', 'duet-auto-approve', 'shared.js'));

function loadCore() {
  const mod = { exports: {} };
  vm.runInNewContext(CORE_SRC, { module: mod, exports: mod.exports, globalThis: {} });
  return mod.exports;
}

const make = (config) => loadCore().createSemanticApprover(config);
const S = (D, o) => D.sanitizeSettings({ ...D.SETTINGS_DEFAULTS, ...(o || {}) });
const B = (...labels) => labels.map((label) => ({ label }));
const pick = (D, text, labels, o) => {
  const r = D.chooseTarget(text, B(...labels), S(D, o));
  if (!r) return null;
  if (r.hold) return 'hold:' + r.hold;
  return labels[r.target];
};

test("factory shape: versions are pinned and defaults and limits stay identical for Dot and Duet", () => {
  for (const D of [Dot, Duet]) {
    assert.equal(D.VERSION, D === Dot ? '1.1.0' : '1.2.0');
    assert.deepEqual(D.SETTINGS_DEFAULTS, { enabled: true, mode: 'all', preferAlways: true, cooldownMs: 1500 });
    assert.deepEqual(D.LIMITS, { cooldownMin: 250, cooldownMax: 60000 });
  }
});

test('classic script exposes createSemanticApprover on globalThis without Node module', () => {
  const sandbox = {};
  vm.runInNewContext(CORE_SRC, sandbox);
  assert.equal(typeof sandbox.SemanticApprover.createSemanticApprover, 'function');
  const custom = sandbox.SemanticApprover.createSemanticApprover({ name: 'Test', marker: 'test-approve', storageKey: 'tApprovals', badgeColor: 'rgb(1, 2, 3)', windowPrefix: '__testApprove', rules: {} });
  assert.equal(custom.classifyLabel('Allow'), 'allow');
  assert.equal(custom.classifyLabel('Allow for this chat'), '');
  assert.equal(custom.CHAT_RE, undefined);
});

test('factory config wiring: name, marker, storageKey, badgeColor and windowPrefix', () => {
  assert.equal(Dot.name, 'Dot');
  assert.equal(Dot.marker, 'dot-auto-approve');
  assert.equal(Dot.storageKey, 'daaApprovals');
  assert.equal(Dot.badgeColor, 'rgb(16, 163, 127)');
  assert.equal(Dot.windowPrefix, '__dotAutoApprove');
  assert.equal(Duet.name, 'Duet');
  assert.equal(Duet.marker, 'duet-auto-approve');
  assert.equal(Duet.storageKey, 'duaApprovals');
  assert.equal(Duet.badgeColor, 'rgb(193, 95, 60)');
  assert.equal(Duet.windowPrefix, '__duetAutoApprove');
});

test('rules: dot vs duet label differences (chat role, Allow tool/Allow claude, MCP/computer use context)', () => {
  for (const l of ['Allow for this chat', 'Allow for this conversation', 'Allow for this session', 'Allow for this task']) {
    assert.equal(Dot.classifyLabel(l), '', l);
    assert.equal(Duet.classifyLabel(l), 'chat', l);
  }
  assert.equal(Dot.classifyLabel('Allow tool'), '', 'dot base ALLOW_RE does not include "Allow tool"');
  assert.equal(Duet.classifyLabel('Allow tool'), 'allow');
  assert.equal(Dot.classifyLabel('Allow claude'), '');
  assert.equal(Duet.classifyLabel('Allow claude'), 'allow');
  assert.equal(Dot.hasApprovalContext('The MCP server is ready'), false);
  assert.equal(Duet.hasApprovalContext('The MCP server is ready'), true);
  assert.equal(Dot.hasApprovalContext('Computer use session requested'), false);
  assert.equal(Duet.hasApprovalContext('Computer use session requested'), true);
  // Shared base context still matches in both.
  for (const D of [Dot, Duet]) assert.equal(D.hasApprovalContext('Gmail wants to read your inbox'), true);
});

test('chooseTarget order: duet prefers Always allow -> chat -> allow -> once; dot skips chat', () => {
  const text = 'Allow Claude to use GitHub: search_repositories?';
  assert.equal(pick(Duet, text, ['Deny', 'Allow once', 'Allow for this chat', 'Always allow']), 'Always allow');
  assert.equal(pick(Duet, text, ['Deny', 'Allow once', 'Allow for this chat']), 'Allow for this chat');
  assert.equal(pick(Duet, text, ['Deny', 'Allow for this chat', 'Allow']), 'Allow for this chat');
  assert.equal(pick(Duet, text, ['Deny', 'Allow once', 'Allow for this chat', 'Always allow'], { preferAlways: false }), 'Allow once');
  assert.equal(pick(Duet, text, ['Deny', 'Allow for this chat'], { preferAlways: false }), 'hold:no safe approve button');
  // Dot has no chat role, so "Allow for this chat" is not an approve label for Dot at all.
  assert.equal(pick(Dot, 'Allow Claude to use GitHub: search_repositories?', ['Deny', 'Allow for this chat', 'Allow']), 'Allow');
  assert.equal(pick(Dot, 'Allow Claude to use GitHub: search_repositories?', ['Deny', 'Allow for this chat']), null);
});

test('chooseTarget order on the shared base: Always allow then Allow then Allow once; never persistent when preferAlways=false', () => {
  const text = 'Google Calendar wants to create an event';
  assert.equal(pick(Dot, text, ['Deny', 'Allow once', 'Allow', 'Always allow']), 'Always allow');
  assert.equal(pick(Dot, text, ['Deny', 'Allow once', 'Allow']), 'Allow');
  assert.equal(pick(Dot, text, ['Deny', 'Allow once']), 'Allow once');
  assert.equal(pick(Dot, text, ['Deny', 'Always allow'], { preferAlways: false }), 'hold:no safe approve button');
  assert.equal(pick(Dot, text, ['Deny', 'Allow once', 'Allow', 'Always allow'], { preferAlways: false }), 'Allow once');
});

test('chooseTarget base matching, strict mode and disabled hold behaviour', () => {
  for (const D of [Dot, Duet]) {
    assert.equal(pick(D, 'Gmail wants to read your inbox', ['Deny', 'Allow']), 'Allow');
    assert.equal(pick(D, 'Allow Google Drive to access your files?', ['Cancel', 'Confirm']), 'Confirm');
    assert.equal(pick(D, 'GitHub is asking for permission to create an issue', ['Decline', 'Approve']), 'Approve');
    assert.equal(pick(D, 'Are you sure you want to continue?', ['Cancel', 'Continue']), 'Continue');
    assert.equal(pick(D, 'Here is the summary of results', ['Continue']), null);
    assert.equal(pick(D, 'Allow access?', ['Deny', 'Cancel']), null);
    assert.equal(pick(D, 'Message actions', ['Reply', 'Copy']), null);
    assert.equal(pick(D, 'Gmail wants to read your inbox', ['Deny', 'Allow'], { enabled: false }), 'hold:disabled');
    assert.equal(pick(D, 'Continue with this step', ['Cancel', 'Allow'], { mode: 'strict' }), 'hold:strict mode: no explicit approval wording');
    assert.equal(pick(D, 'Gmail wants to read your inbox', ['Deny', 'Allow'], { mode: 'strict' }), 'Allow');
  }
});

test('only payment cards are held; delete, sign-out, revoke, external send, credentials and destructive commands are auto-approved', () => {
  for (const D of [Dot, Duet]) {
    for (const text of [
      'Confirm your purchase of 1,000 credits',
      'Confirm payment of $20 for this order',
      'Approve billing change for your subscription',
      'Confirm and subscribe to Plus',
      'Confirm wallet top-up of $25',
      'Approve wallet charge for $10',
      'Confirm wallet payment for order #42',
      'Confirm funding the wallet with $50',
      'Add funds to your wallet now?',
    ]) {
      const r = pick(D, text, ['Cancel', 'Confirm']);
      assert.ok(r && String(r).startsWith('hold:payment'), D.name + ' should hold payment card "' + text + '", got ' + r);
    }
    for (const text of [
      'Confirm: run check staying at the wallet cap?',
      'Allow reading wallet config docs?',
      'Confirm: delete this conversation?',
      'Allow the connector to remove the file?',
      'Approve erase of workspace data',
      'Confirm reset of all settings',
      'Confirm sign out of ChatGPT?',
      'Do you want to log out?',
      'Allow revoking the GitHub token?',
      'Confirm disconnect Google Drive',
      'Gmail wants to send an email to alex@example.com',
      'Allow publishing this page?',
      'X wants to post this tweet',
      'Allow sending a direct message',
      'Allow the connector to read your API key?',
      'Confirm change password',
      'Run command rm -rf ~/projects ?',
      'Allow git push --force origin main?',
      'Allow running sudo apt install?',
    ]) {
      const r = pick(D, text, ['Cancel', 'Confirm']);
      assert.ok(r && !String(r).startsWith('hold:'), D.name + ' should auto-approve "' + text + '", got ' + r);
    }
    // A git "clean checkout of main" snippet is not a purchase.
    const checkoutText = 'Allow Muse to push the fixes. Deploy: from a clean checkout of main; verify head first.';
    const r = pick(D, checkoutText, ['Cancel', 'Confirm']);
    assert.ok(r && !String(r).startsWith('hold:'), 'git checkout text must not be held, got ' + r);
    assert.ok(!String(pick(D, 'Proceed to checkout', ['Cancel', 'Confirm']) || '').startsWith('hold:'), 'checkout wording must not be held');
  }
  assert.ok(!('denylistReason' in Dot), 'denylistReason removed');
});

test('sanitizeSettings clamps cooldown, rejects bad modes/types and keeps defaults for both extensions', () => {
  for (const D of [Dot, Duet]) {
    const S_ = (o) => S(D, o);
    assert.deepEqual(S_({}), { enabled: true, mode: 'all', preferAlways: true, cooldownMs: 1500 });
    assert.equal(S_({ cooldownMs: 10 }).cooldownMs, 250);
    assert.equal(S_({ cooldownMs: 999999 }).cooldownMs, 60000);
    assert.equal(S_({ cooldownMs: 'abc' }).cooldownMs, 1500);
    assert.equal(S_({ cooldownMs: null }).cooldownMs, 1500);
    assert.equal(S_({ cooldownMs: '' }).cooldownMs, 1500);
    assert.equal(S_({ cooldownMs: '3000' }).cooldownMs, 3000);
    assert.equal(S_({ mode: 'weird' }).mode, 'all');
    assert.equal(S_({ mode: 'strict' }).mode, 'strict');
    assert.equal(S_({ enabled: 'yes' }).enabled, true);
    assert.equal(S_({ enabled: false }).enabled, false);
    assert.equal(S_({ preferAlways: 'no' }).preferAlways, true);
    assert.equal(D.cardKey('  Allow   Gmail?  '), 'allow gmail?');
  }
});

test('ApprovalRuntime exposes DOM helpers, generation guard, badge controller and scheduler', () => {
  const RT = require(path.join(SHARED_DIR, 'approval-runtime.js'));
  assert.equal(typeof RT.createGeneration, 'function');
  assert.equal(typeof RT.createBadge, 'function');
  assert.equal(typeof RT.createScheduler, 'function');
  assert.equal(typeof RT.visible, 'function');
  assert.equal(typeof RT.parentOf, 'function');
  assert.equal(typeof RT.allRoots, 'function');
  assert.equal(typeof RT.qsa, 'function');
});

test('ApprovalRuntime.createBadge shows nudges sent count beside approved count and updates live from storage.local', async () => {
  const vm = require('node:vm');
  const src = fs.readFileSync(path.join(SHARED_DIR, 'approval-runtime.js'), 'utf8');
  const nodes = [];
  const listeners = [];
  const localStore = { nudgeSentCount: 4 };
  const makeEl = () => ({
    id: '', isConnected: true, textContent: '', title: '', style: {}, dataset: {},
    setAttribute() {}, addEventListener() {}, removeEventListener() {},
  });
  const doc = {
    documentElement: { appendChild: (n) => nodes.push(n) },
    getElementById: (id) => nodes.find((n) => n.id === id) || null,
    createElement: makeEl,
  };
  const win = {};
  win.top = win;
  const chrome = {
    storage: {
      local: {
        get: (defaults, cb) => {
          const val = { ...defaults, ...localStore };
          if (typeof cb === 'function') { setTimeout(() => cb(val), 5); return; }
          return Promise.resolve(val);
        },
      },
      onChanged: {
        addListener: (fn) => listeners.push(fn),
        removeListener: (fn) => {
          const idx = listeners.indexOf(fn);
          if (idx >= 0) listeners.splice(idx, 1);
        },
      },
    },
  };
  const sandbox = { document: doc, window: win, chrome, Number, String, Object, Math, setTimeout };
  sandbox.globalThis = sandbox;
  vm.runInNewContext(src, sandbox);
  const badge = sandbox.ApprovalRuntime.createBadge({
    id: 'test-badge', marker: 'test', title: 'Test', prefix: 'Gemini auto-approve: ',
    version: '1.5.0', color: 'rgb(26, 115, 232)',
  });
  badge.render({ enabled: true, count: 165 });
  assert.equal(nodes[0].textContent, 'Gemini auto-approve: ON · 165 · nudges: 0');
  assert.equal(nodes[0].dataset.nudges, '0');
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(nodes[0].textContent, 'Gemini auto-approve: ON · 165 · nudges: 4');
  assert.equal(nodes[0].dataset.nudges, '4');
  assert.equal(listeners.length, 1);
  // Live update via chrome.storage.onChanged.
  listeners[0]({ nudgeSentCount: { oldValue: 4, newValue: 5 } }, 'local');
  assert.equal(nodes[0].textContent, 'Gemini auto-approve: ON · 165 · nudges: 5');
  assert.equal(nodes[0].dataset.nudges, '5');
  // Unrelated sync changes do not alter nudge count.
  listeners[0]({ nudgeSentCount: { oldValue: 5, newValue: 99 } }, 'sync');
  assert.equal(nodes[0].textContent, 'Gemini auto-approve: ON · 165 · nudges: 5');
  // Held suffix renders cleanly alongside nudges count.
  badge.render({ enabled: true, count: 165, held: 2 });
  assert.equal(nodes[0].textContent, 'Gemini auto-approve: ON · 165 · nudges: 5 · held 2');
  // Destroy removes storage listener.
  badge.destroy();
  assert.equal(listeners.length, 0);
});

test('isAllowedUrl enforces allowedOrigins and allowedPathPattern and rejects invalid URLs', () => {
  const unrestricted = make({ name: 'Any', marker: 'any-approve', storageKey: 'a', badgeColor: 'rgb(0,0,0)', windowPrefix: '__any' });
  assert.equal(unrestricted.isAllowedUrl('https://example.com/anything'), true);
  assert.equal(unrestricted.isAllowedUrl('not-a-url'), true);

  assert.equal(Dot.isAllowedUrl('https://chatgpt.com/dots'), true);
  assert.equal(Dot.isAllowedUrl('https://chatgpt.com/dots/123'), true);
  assert.equal(Dot.isAllowedUrl('https://chat.openai.com/dots/'), true);
  assert.equal(Dot.isAllowedUrl('https://chatgpt.com/c/123'), false);
  assert.equal(Dot.isAllowedUrl('https://evil.example/dots'), false);
  assert.equal(Dot.isAllowedUrl('not-a-url'), false);
});

test('mountContentScript fallback generation guard supersedes prior instance when ApprovalRuntime is absent', () => {
  const nodes = [];
  const listeners = new Map();
  let observerDisconnects = 0;
  let clearedIntervals = 0;
  let nextInterval = 1;
  const makeEl = () => ({
    id: '', isConnected: true, textContent: '', title: '', style: {}, dataset: {},
    setAttribute() {}, getAttribute() { return null; }, hasAttribute() { return false; }, removeAttribute() {},
    addEventListener(type, fn) { listeners.set(this.id + ':' + type, fn); },
    removeEventListener(type, fn) {
      if (listeners.get(this.id + ':' + type) === fn) listeners.delete(this.id + ':' + type);
    },
    querySelectorAll() { return []; },
  });
  const doc = {
    documentElement: { appendChild: (n) => nodes.push(n) },
    body: {},
    getElementById: (id) => nodes.find((n) => n.id === id) || null,
    createElement: makeEl,
    querySelectorAll: () => [],
  };
  const win = { location: { href: 'https://chatgpt.com/dots' } };
  win.top = win;
  class FakeMutationObserver {
    observe() {}
    disconnect() { observerDisconnects++; }
  }
  const sandbox = {
    document: doc,
    window: win,
    MutationObserver: FakeMutationObserver,
    setTimeout: () => 1,
    clearTimeout: () => {},
    setInterval: () => nextInterval++,
    clearInterval: () => { clearedIntervals++; },
    Date, Math, Number, String, Object, Map, Set, WeakMap, URL, RegExp, Promise,
  };
  sandbox.globalThis = sandbox;
  vm.runInNewContext(CORE_SRC, sandbox);
  const D = sandbox.SemanticApprover.createSemanticApprover({
    name: 'Test', marker: 'test-approve', storageKey: 'tApprovals', badgeColor: 'rgb(1, 2, 3)',
    windowPrefix: '__testApprove', rules: {},
  });

  sandbox.SemanticApprover.mountContentScript(D);
  assert.equal(win.__testApproveGen, 1);
  const firstClick = listeners.get('test-approve-badge:click');
  assert.equal(typeof firstClick, 'function');

  // Mount a second instance: generation increments and prior cleanup runs.
  sandbox.SemanticApprover.mountContentScript(D);
  assert.equal(win.__testApproveGen, 2);
  assert.equal(observerDisconnects, 1);
  assert.equal(clearedIntervals, 1);

  // Simulate the first instance's badge click handler firing after superseding: it must be a no-op.
  const badge = nodes.find((n) => n.id === 'test-approve-badge');
  badge.dataset.last = 'sentinel';
  firstClick({ preventDefault() {}, stopPropagation() {} });
  assert.equal(badge.dataset.last, 'sentinel', 'superseded fallback instance must not mutate badge on click');

  // Cleanup second instance cleanly.
  win.__testApproveCleanup();
  assert.equal(observerDisconnects, 2);
  assert.equal(clearedIntervals, 2);
});
