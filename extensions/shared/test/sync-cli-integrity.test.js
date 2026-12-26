'use strict';

// Isolated CLI integrity tests. The fixture modules are data-only; no generated
// browser or runtime code is loaded.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');

function fixture(t) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'mairon-sync-cli-'));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const extensions = path.join(root, 'extensions');
  const shared = path.join(extensions, 'shared');
  fs.mkdirSync(shared, { recursive: true });
  const runner = path.join(shared, 'sync.js');
  fs.copyFileSync(path.join(__dirname, '..', 'sync.js'), runner);
  for (const name of ['semantic-approver.js', 'nudge-mode.js', 'payment-hold.js', 'approval-runtime.js']) {
    fs.writeFileSync(path.join(shared, name), '// fixture ' + name + '\n');
  }
  for (const name of ['dot-auto-approve', 'duet-auto-approve', 'gemini-agent-auto-approve', 'muse-auto-approve', 'whatsapp-nudger', 'telegram-nudger', 'fixture']) {
    fs.mkdirSync(path.join(extensions, name));
  }
  const config = path.join(extensions, 'fixture', 'approver.config.js');
  fs.writeFileSync(config, 'module.exports = { label: "fixture" };\n');
  const generated = path.join(extensions, 'fixture', 'shared.js');
  const run = (...args) => {
    const result = spawnSync(process.execPath, [runner, ...args], { cwd: root, encoding: 'utf8' });
    assert.ifError(result.error);
    assert.equal(result.signal, null);
    return result;
  };
  function snapshot(dir = root) {
    return fs.readdirSync(dir, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name)).flatMap((entry) => {
      const full = path.join(dir, entry.name);
      return entry.isDirectory() ? snapshot(full) : [[path.relative(root, full), fs.readFileSync(full)]];
    });
  }
  return { run, generated, snapshot };
}

test('CLI --check detects stale and missing generated files without repairing them', (t) => {
  const { run, generated, snapshot } = fixture(t);
  assert.equal(run().status, 0);
  const clean = snapshot();
  assert.equal(run('--check').status, 0);
  assert.deepEqual(snapshot(), clean);

  fs.writeFileSync(generated, '// stale synthetic fixture\n');
  const stale = snapshot();
  const staleResult = run('--check');
  assert.equal(staleResult.status, 1);
  assert.match(staleResult.stderr, /Stale extensions[\\/]fixture[\\/]shared\.js/);
  assert.deepEqual(snapshot(), stale);

  fs.unlinkSync(generated);
  const missing = snapshot();
  const missingResult = run('--check');
  assert.equal(missingResult.status, 1);
  assert.match(missingResult.stderr, /Stale extensions[\\/]fixture[\\/]shared\.js/);
  assert.deepEqual(snapshot(), missing);
});

test('CLI invalid arguments fail with usage and do not write generated files', (t) => {
  const { run, snapshot } = fixture(t);
  const before = snapshot();
  const result = run('--check', '--unexpected');
  assert.equal(result.status, 2);
  assert.match(result.stderr, /Usage:/);
  assert.deepEqual(snapshot(), before);
});
