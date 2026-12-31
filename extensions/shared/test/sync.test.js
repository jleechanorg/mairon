'use strict';

// Tests for the shared build step and generated per-extension shared.js files.
// Run: node --test extensions/shared/test/*.test.js
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const { syncAll, syncNudge, syncApprovalRuntime } = require(path.join(__dirname, '..', 'sync.js'));

const EXTENSIONS_DIR = path.resolve(__dirname, '..', '..');

test('sync.js generates dot and duet shared.js from one core and their approver.config.js', () => {
  const results = syncAll({ write: false });
  assert.deepEqual(results.map((r) => r.extension), ['dot-auto-approve', 'duet-auto-approve']);
  for (const { extension, outPath, source } of results) {
    const onDisk = fs.readFileSync(outPath, 'utf8');
    assert.equal(onDisk, source, extension + '/shared.js is stale; run node extensions/shared/sync.js');
    assert.ok(source.includes('extensions/shared/semantic-approver.js'), extension + ' records shared source');
    assert.ok(source.includes('extensions/' + extension + '/approver.config.js'), extension + ' records its config');
    assert.ok(source.includes('const DAA = SemanticApprover.createSemanticApprover(APPROVER_CONFIG);'), extension + ' delegates to factory');
  }
});

test('generated shared.js files differ only by their per-extension configuration block', () => {
  const dot = fs.readFileSync(path.join(EXTENSIONS_DIR, 'dot-auto-approve', 'shared.js'), 'utf8');
  const duet = fs.readFileSync(path.join(EXTENSIONS_DIR, 'duet-auto-approve', 'shared.js'), 'utf8');
  const coreMarker = '// Per-extension configuration';
  const dotCore = dot.slice(0, dot.indexOf(coreMarker));
  const duetCore = duet.slice(0, duet.indexOf(coreMarker));
  const strip = (s) => s.split('\n').filter((l) => !l.startsWith('// Source: ') && !l.startsWith('// Shared semantic') && !l.startsWith('// Pure rules') && !l.startsWith('// Classic script')).join('\n');
  assert.equal(strip(dotCore), strip(duetCore), 'shared core is identical in both generated files');
  assert.notEqual(dot.slice(dot.indexOf(coreMarker)), duet.slice(duet.indexOf(coreMarker)));
});

test('per-extension config files declare the expected wiring and leave the shared core untouched', () => {
  const dotCfg = require(path.join(EXTENSIONS_DIR, 'dot-auto-approve', 'approver.config.js'));
  const duetCfg = require(path.join(EXTENSIONS_DIR, 'duet-auto-approve', 'approver.config.js'));
  assert.deepEqual(dotCfg, {
    version: '1.1.0',
    name: 'Dot',
    marker: 'dot-auto-approve',
    storageKey: 'daaApprovals',
    badgeColor: 'rgb(16, 163, 127)',
    windowPrefix: '__dotAutoApprove',
    rules: {},
    workers: 6,
    allowedOrigins: ['https://chatgpt.com', 'https://chat.openai.com'],
    allowedPathPattern: /^\/dots(?:\/|$)/i,
    requireNudgeAssignment: true,
  });
  assert.equal(duetCfg.version, '1.2.0');
  assert.equal(duetCfg.workers, undefined, 'Duet keeps the default nudge message');
  assert.equal(duetCfg.name, 'Duet');
  assert.equal(duetCfg.marker, 'duet-auto-approve');
  assert.equal(duetCfg.storageKey, 'duaApprovals');
  assert.equal(duetCfg.badgeColor, 'rgb(193, 95, 60)');
  assert.equal(duetCfg.windowPrefix, '__duetAutoApprove');
  assert.ok(duetCfg.rules.chat instanceof RegExp);
  assert.deepEqual(duetCfg.rules.allowExtra, ['allow tool', 'allow claude']);
  assert.deepEqual(duetCfg.rules.approvalContextExtra, ['\\bmcp\\b', 'computer use', 'use (this |the )?(tool|connector|integration)', 'permission to']);
});

test('generated Duet keeps its documented approval preference order', () => {
  const Duet = require(path.join(EXTENSIONS_DIR, 'duet-auto-approve', 'shared.js'));
  const choose = (labels, settings = {}) => {
    const buttons = labels.map((label) => ({ label }));
    const result = Duet.chooseTarget('Claude requests approval to use a tool', buttons, settings);
    return result && result.target !== undefined ? labels[result.target] : result;
  };
  assert.equal(choose(['Deny', 'Allow once', 'Allow', 'Allow for this chat', 'Always allow']), 'Always allow');
  assert.equal(choose(['Deny', 'Allow once', 'Allow', 'Allow for this chat']), 'Allow for this chat');
  assert.equal(choose(['Deny', 'Allow once', 'Allow']), 'Allow');
  assert.equal(choose(['Deny', 'Allow once', 'Allow', 'Allow for this chat', 'Always allow'], { preferAlways: false }), 'Allow once');
});

test('dot and duet content.js and popup.js are thin wiring that gate on SemanticApprover and DAA', () => {
  for (const ext of ['dot-auto-approve', 'duet-auto-approve']) {
    const content = fs.readFileSync(path.join(EXTENSIONS_DIR, ext, 'content.js'), 'utf8');
    const popup = fs.readFileSync(path.join(EXTENSIONS_DIR, ext, 'popup.js'), 'utf8');
    assert.ok(fs.existsSync(path.join(EXTENSIONS_DIR, ext, 'nudge.js')), ext + ' ships nudge.js');
    assert.ok(content.includes('API.mountContentScript(D);'), ext + ' content.js mounts the shared runtime');
    assert.ok(content.includes("typeof SemanticApprover !== 'undefined'"), ext + ' content.js loads shared.js first');
    assert.ok(popup.includes('API.initPopup(D);'), ext + ' popup.js mounts the shared popup');
    assert.ok(popup.includes("typeof SemanticApprover !== 'undefined'"), ext + ' popup.js loads shared.js first');
    assert.ok(!content.includes('__dotAutoApproveGen') && !content.includes('__duetAutoApproveGen'), ext + ' content.js has no duplicated runtime');
  }
});

test('sync.js is idempotent (second run produces identical bytes)', () => {
  const first = syncAll({ write: false });
  const second = syncAll({ write: false });
  for (let i = 0; i < first.length; i++) assert.equal(second[i].source, first[i].source);
});

test('syncNudge copies nudge-mode.js to all six extensions byte-identically', () => {
  const core = fs.readFileSync(path.join(__dirname, '..', 'nudge-mode.js'), 'utf8');
  const results = syncNudge({ write: false });
  assert.deepEqual(results.map((r) => r.extension), ['dot-auto-approve', 'duet-auto-approve', 'gemini-agent-auto-approve', 'muse-auto-approve', 'whatsapp-nudger', 'telegram-nudger']);
  for (const { extension, outPath, source } of results) {
    assert.equal(source, core, extension + ' source is the shared nudge module');
    assert.equal(fs.readFileSync(outPath, 'utf8'), source, extension + '/nudge.js is stale; run node extensions/shared/sync.js');
  }
});

test('syncApprovalRuntime copies approval-runtime.js to all six extensions byte-identically', () => {
  const core = fs.readFileSync(path.join(__dirname, '..', 'approval-runtime.js'), 'utf8');
  const results = syncApprovalRuntime({ write: false });
  assert.deepEqual(results.map((r) => r.extension), ['dot-auto-approve', 'duet-auto-approve', 'gemini-agent-auto-approve', 'muse-auto-approve', 'whatsapp-nudger', 'telegram-nudger']);
  for (const { extension, outPath, source } of results) {
    assert.equal(source, core, extension + ' source is the shared approval runtime');
    assert.equal(fs.readFileSync(outPath, 'utf8'), source, extension + '/approval-runtime.js is stale; run node extensions/shared/sync.js');
  }
});
