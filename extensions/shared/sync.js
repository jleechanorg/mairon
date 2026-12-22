#!/usr/bin/env node
'use strict';

// Regenerates extensions/<ext>/shared.js from extensions/shared/semantic-approver.js
// and each extension's approver.config.js. Run after changing either source:
//   node extensions/shared/sync.js
const fs = require('node:fs');
const path = require('node:path');

const SHARED_DIR = __dirname;
const EXTENSIONS_DIR = path.resolve(SHARED_DIR, '..');
const CORE_PATH = path.join(SHARED_DIR, 'semantic-approver.js');
const NUDGE_PATH = path.join(SHARED_DIR, 'nudge-mode.js');
const CONFIG_NAME = 'approver.config.js';
const OUTPUT_NAME = 'shared.js';
const NUDGE_OUTPUT = 'nudge.js';
const PAYMENT_PATH = path.join(SHARED_DIR, 'payment-hold.js');
const RUNTIME_PATH = path.join(SHARED_DIR, 'approval-runtime.js');
const PAYMENT_OUTPUT = 'payment-hold.js';
const RUNTIME_OUTPUT = 'approval-runtime.js';
const ALL_EXTENSIONS = ['dot-auto-approve', 'duet-auto-approve', 'gemini-agent-auto-approve', 'muse-auto-approve'];
const NUDGE_EXTENSIONS = [...ALL_EXTENSIONS, 'whatsapp-nudger', 'telegram-nudger'];

function serialize(value, indent = 0) {
  const pad = ' '.repeat(indent);
  const padIn = ' '.repeat(indent + 2);
  if (value instanceof RegExp) return 'new RegExp(' + JSON.stringify(value.source) + ', ' + JSON.stringify(value.flags) + ')';
  if (Array.isArray(value)) {
    if (!value.length) return '[]';
    return '[\n' + value.map((v) => padIn + serialize(v, indent + 2)).join(',\n') + '\n' + pad + ']';
  }
  if (value && typeof value === 'object') {
    const keys = Object.keys(value);
    if (!keys.length) return '{}';
    return '{\n' + keys.map((k) => {
      const key = /^[A-Za-z_$][\w$]*$/.test(k) ? k : JSON.stringify(k);
      return padIn + key + ': ' + serialize(value[k], indent + 2);
    }).join(',\n') + '\n' + pad + '}';
  }
  return JSON.stringify(value);
}

function buildSharedSource(coreSource, configRelativePath, config) {
  const coreBody = coreSource.replace(/^'use strict';\s*/, '').replace(/\s+$/, '');
  return [
    "'use strict';",
    '',
    '// GENERATED FILE - do not edit by hand.',
    '// Source: extensions/shared/semantic-approver.js + ' + configRelativePath,
    '// Regenerate with: node extensions/shared/sync.js',
    '',
    coreBody,
    '',
    '// Per-extension configuration (' + configRelativePath + ').',
    'const APPROVER_CONFIG = ' + serialize(config) + ';',
    'const DAA = SemanticApprover.createSemanticApprover(APPROVER_CONFIG);',
    "if (typeof module !== 'undefined' && module.exports) module.exports = DAA;",
    '',
  ].join('\n');
}

function syncFile(sourcePath, outputName, { write = true, extensions = ALL_EXTENSIONS } = {}) {
  const source = fs.readFileSync(sourcePath, 'utf8');
  const results = [];
  for (const ext of extensions) {
    const outPath = path.join(EXTENSIONS_DIR, ext, outputName);
    results.push({ extension: ext, outPath, source });
    if (write && (!fs.existsSync(outPath) || fs.readFileSync(outPath, 'utf8') !== source)) {
      fs.writeFileSync(outPath, source);
    }
  }
  return results;
}

function syncNudge(options = {}) {
  return syncFile(NUDGE_PATH, NUDGE_OUTPUT, { ...options, extensions: NUDGE_EXTENSIONS });
}

function syncPaymentHold(options = {}) {
  return syncFile(PAYMENT_PATH, PAYMENT_OUTPUT, { ...options, extensions: [...ALL_EXTENSIONS, 'telegram-nudger'] });
}

function syncApprovalRuntime(options = {}) {
  return syncFile(RUNTIME_PATH, RUNTIME_OUTPUT, { ...options, extensions: NUDGE_EXTENSIONS });
}

function syncAll({ write = true } = {}) {
  const coreSource = fs.readFileSync(CORE_PATH, 'utf8');
  const results = [];
  for (const entry of fs.readdirSync(EXTENSIONS_DIR, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name))) {
    if (!entry.isDirectory()) continue;
    const configPath = path.join(EXTENSIONS_DIR, entry.name, CONFIG_NAME);
    if (!fs.existsSync(configPath)) continue;
    delete require.cache[require.resolve(configPath)];
    const config = require(configPath);
    const configRelativePath = 'extensions/' + entry.name + '/' + CONFIG_NAME;
    const source = buildSharedSource(coreSource, configRelativePath, config);
    const outPath = path.join(EXTENSIONS_DIR, entry.name, OUTPUT_NAME);
    results.push({ extension: entry.name, outPath, source });
    if (write && (!fs.existsSync(outPath) || fs.readFileSync(outPath, 'utf8') !== source)) {
      fs.writeFileSync(outPath, source);
    }
  }
  return results;
}

if (require.main === module) {
  const args = process.argv.slice(2);
  const check = args.length === 1 && args[0] === '--check';
  if (args.length > 0 && !check) {
    console.error('Usage: node extensions/shared/sync.js [--check]');
    process.exitCode = 2;
  } else {
    for (const result of syncAll({ write: !check }).concat(syncNudge({ write: !check })).concat(syncPaymentHold({ write: !check })).concat(syncApprovalRuntime({ write: !check }))) {
      if (check) {
        const current = fs.existsSync(result.outPath) && fs.readFileSync(result.outPath, 'utf8') === result.source;
        if (!current) {
          console.error('Stale ' + path.relative(process.cwd(), result.outPath));
          process.exitCode = 1;
        } else {
          console.log('Verified ' + path.relative(process.cwd(), result.outPath));
        }
      } else {
        console.log('Synced ' + path.relative(process.cwd(), result.outPath));
      }
    }
  }
}

module.exports = { syncAll, syncNudge, syncPaymentHold, syncApprovalRuntime, buildSharedSource, serialize };
