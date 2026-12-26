'use strict';

// Passive inventory check for the payment safety guard, using inert fixture text.
// No generated extension code is loaded and no filesystem writes are permitted.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

test('read-only payment guard inventory includes every current consumer', () => {
  const sharedDir = path.resolve('synthetic-fixture', 'extensions', 'shared');
  const fixtureSource = '// inert payment guard fixture\n';
  const readCalls = [];
  const fixtureFs = {
    readFileSync(filename, encoding) {
      assert.equal(encoding, 'utf8');
      readCalls.push(filename);
      return fixtureSource;
    },
    existsSync() { assert.fail('inventory check must not inspect output files'); },
    writeFileSync() { assert.fail('inventory check must not write output files'); },
  };
  const script = fs.readFileSync(path.join(__dirname, '..', 'sync.js'), 'utf8');
  const module = { exports: {} };
  vm.runInNewContext(script, {
    __dirname: sharedDir,
    module,
    require(name) {
      if (name === 'node:fs') return fixtureFs;
      if (name === 'node:path') return path;
      assert.fail('unexpected import: ' + name);
    },
  }, { timeout: 1000 });

  const results = module.exports.syncPaymentHold({ write: false });
  assert.deepEqual(readCalls, [path.join(sharedDir, 'payment-hold.js')]);
  const expected = [
    'dot-auto-approve', 'duet-auto-approve', 'gemini-agent-auto-approve',
    'muse-auto-approve', 'telegram-nudger',
  ].map(extension => ({
    extension,
    outPath: path.resolve(sharedDir, '..', extension, 'payment-hold.js'),
    source: fixtureSource,
  }));
  assert.deepEqual(Array.from(results, r => ({
    extension: r.extension, outPath: r.outPath, source: r.source,
  })), expected);
});
