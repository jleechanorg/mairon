// Tests for Duet dedicated credit contract (design §Pinned examples).
// Run: node --test extensions/duet-auto-approve/test/credit.test.mjs
'use strict';
import test from 'node:test';
import assert from 'node:assert/strict';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const Credit = require(path.join(ROOT, 'credit.js'));

const BASE = {
  enabled: true,
  held: false,
  automatic: true,
  sameAccount: true,
  ageSeconds: 0,
  spentCents: 50000,
  grantCents: 50000,
  capCents: 49500,
  planFallback: true,
};

const withPatch = (patch) => ({ ...BASE, ...patch });

test('pinned matrix: base exhausted fixture denies', () => {
  assert.deepEqual(Credit.evaluateCredit(BASE), { allow: false, reason: 'exhausted' });
});

test('pinned matrix: boundary and precedence cases', () => {
  const cases = [
    ['below cap allows', { spentCents: 49499, planFallback: false }, { allow: true, reason: 'available' }],
    ['at cap denies', { spentCents: 49500, planFallback: false }, { allow: false, reason: 'exhausted' }],
    ['planFallback with 0 spend denies', { spentCents: 0, planFallback: true }, { allow: false, reason: 'exhausted' }],
    ['spent equals lower grant denies', { spentCents: 1000, grantCents: 1000, planFallback: false }, { allow: false, reason: 'exhausted' }],
    ['spent equals lower cap denies', { spentCents: 3000, capCents: 3000, planFallback: false }, { allow: false, reason: 'exhausted' }],
    ['ageSeconds 60 is stale/unknown', { spentCents: 0, planFallback: false, ageSeconds: 60 }, { allow: false, reason: 'unknown' }],
    ['spentCents null is unknown', { spentCents: null, planFallback: false }, { allow: false, reason: 'unknown' }],
    ['sameAccount false is unknown', { sameAccount: false }, { allow: false, reason: 'unknown' }],
    ['held true overrides all', { held: true }, { allow: false, reason: 'held' }],
    ['enabled false pauses automatic', { enabled: false }, { allow: false, reason: 'paused' }],
    ['manual Send now bypasses automatic pause when credit available', { enabled: false, automatic: false, spentCents: 0, planFallback: false }, { allow: true, reason: 'available' }],
  ];
  for (const [name, patch, expected] of cases) {
    assert.deepEqual(Credit.evaluateCredit(withPatch(patch)), expected, name);
  }
});

test('invalid money, zero grant, spent > grant, future age fail closed', () => {
  const invalids = [
    ['grantCents 0', { spentCents: 0, grantCents: 0, planFallback: false }],
    ['grantCents negative', { spentCents: 0, grantCents: -100, planFallback: false }],
    ['spentCents negative', { spentCents: -1, planFallback: false }],
    ['spent > grant', { spentCents: 50001, grantCents: 50000, planFallback: false }],
    ['future ageSeconds', { spentCents: 0, planFallback: false, ageSeconds: -1 }],
    ['NaN ageSeconds', { spentCents: 0, planFallback: false, ageSeconds: Number.NaN }],
    ['Infinity ageSeconds', { spentCents: 0, planFallback: false, ageSeconds: Number.POSITIVE_INFINITY }],
    ['fractional spentCents', { spentCents: 100.5, planFallback: false }],
    ['string spentCents', { spentCents: '0', planFallback: false }],
    ['invalid capCents', { spentCents: 0, capCents: -1, planFallback: false }],
  ];
  for (const [name, patch] of invalids) {
    const res = Credit.evaluateCredit(withPatch(patch));
    assert.equal(res.allow, false, name + ' must deny');
    assert.equal(res.reason, 'unknown', name + ' must be unknown');
  }
});

test('precedence: hold > automatic pause > validity > exhaustion > available', () => {
  assert.deepEqual(
    Credit.evaluateCredit(withPatch({ held: true, enabled: false, sameAccount: false })),
    { allow: false, reason: 'held' },
  );
  assert.deepEqual(
    Credit.evaluateCredit(withPatch({ held: false, enabled: false, automatic: true, sameAccount: false })),
    { allow: false, reason: 'paused' },
  );
  assert.deepEqual(
    Credit.evaluateCredit(withPatch({ held: false, enabled: false, automatic: false, sameAccount: false, spentCents: 0, planFallback: false })),
    { allow: false, reason: 'unknown' },
  );
});

test('identity checks account and workspace independently', () => {
  assert.equal(Credit.sameIdentity({ account: 'acct-a', workspace: 'ws-1' }, { account: 'acct-a', workspace: 'ws-1' }), true);
  assert.equal(Credit.sameIdentity({ account: 'acct-a', workspace: 'ws-1' }, { account: 'acct-b', workspace: 'ws-1' }), false);
  assert.equal(Credit.sameIdentity({ account: 'acct-a', workspace: 'ws-1' }, { account: 'acct-a', workspace: 'ws-2' }), false);
  assert.equal(Credit.sameIdentity({ account: '', workspace: 'ws-1' }, { account: '', workspace: 'ws-1' }), false);
  assert.equal(Credit.sameIdentity({ account: 'acct-a', workspace: '' }, { account: 'acct-a', workspace: '' }), false);
  assert.equal(Credit.sameIdentity(null, { account: 'acct-a', workspace: 'ws-1' }), false);
});

test('parseUsageSection parses pinned exhausted and positive fixtures only', () => {
  const exhaustedText = [
    'Claude Duet credit',
    'Used up · Resets Mon 7:00 PM',
    'Claude Duet is using your plan',
    '$500 / $500 used',
  ].join('\n');
  assert.deepEqual(Credit.parseUsageSection(exhaustedText), {
    found: true,
    spentCents: 50000,
    grantCents: 50000,
    planFallback: true,
  });

  const positiveText = 'Claude Duet credit\n$494.99 / $500 used';
  assert.deepEqual(Credit.parseUsageSection(positiveText), {
    found: true,
    spentCents: 49499,
    grantCents: 50000,
    planFallback: false,
  });

  // General weekly 75% indicator without dedicated Duet section must NOT establish credit.
  const weeklyOnly = 'Weekly usage\n75% used\nResets Monday 7:00 PM';
  assert.equal(Credit.parseUsageSection(weeklyOnly).found, false);

  // Contradictory dollar rows must fail closed.
  const contradictory = 'Claude Duet credit\n$100 / $500 used\n$500 / $500 used';
  assert.equal(Credit.parseUsageSection(contradictory).found, false);
});

test('isAllowedUsageUrl accepts official usage URLs only', () => {
  assert.equal(Credit.isAllowedUsageUrl('https://claude.ai/settings/usage'), true);
  assert.equal(Credit.isAllowedUsageUrl('https://claude.ai/new#settings/usage'), true);
  assert.equal(Credit.isAllowedUsageUrl('https://claude.ai/duet'), false);
  assert.equal(Credit.isAllowedUsageUrl('https://claude.ai/code'), false);
  assert.equal(Credit.isAllowedUsageUrl('https://example.com/settings/usage'), false);
});

test('P1-4: parseUsageSection stops at next heading when Duet heading lacks money line', () => {
  const text = [
    'Claude Duet credit',
    'Loading balance...',
    'Weekly usage',
    '$100 / $500 used',
  ].join('\n');
  assert.equal(Credit.parseUsageSection(text).found, false);
});

test('P2-1: credit.js validates sender.tab.url is strict /duet route', () => {
  assert.equal(typeof Credit.isAllowedDuetSenderUrl, 'function');
  assert.equal(Credit.isAllowedDuetSenderUrl('https://claude.ai/duet'), true);
  assert.equal(Credit.isAllowedDuetSenderUrl('https://claude.ai/duet/'), true);
  assert.equal(Credit.isAllowedDuetSenderUrl('https://claude.ai/duet?task=abc'), true);
  assert.equal(Credit.isAllowedDuetSenderUrl('https://claude.ai/code'), false);
  assert.equal(Credit.isAllowedDuetSenderUrl('https://claude.ai/duet/chan_123'), false);
  assert.equal(Credit.isAllowedDuetSenderUrl('https://example.com/duet'), false);
});
