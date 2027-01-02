import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { Attention } from '../src/attention.ts';

test('shared attention scenarios remain scoped and silent on replay', () => {
  let model = new Attention();
  const cases = JSON.parse(readFileSync(new URL('../../fixtures/attention.json', import.meta.url), 'utf8'));
  for (const step of cases) {
    if (step.restart) model = new Attention(JSON.parse(JSON.stringify(model.state)));
    assert.deepEqual(model.apply(step), { unread: step.unread, decisions: step.decisions, alerts: step.alerts });
  }
});

test('whitespace-only route, guid, and turn identifiers are ignored without phantom alerts', () => {
  const model = new Attention();
  assert.deepEqual(model.apply({ scope: 'pair-a', replies: [] }), { unread: 0, decisions: 0, alerts: 0 });
  const result = model.apply({
    scope: 'pair-a',
    replies: [
      { route: '', guid: 'g1' },
      { route: '   ', guid: 'g2' },
      { route: 'chat-a', guid: '   ' },
      { route: 'chat-a', turn: '   ' },
      { route: 'chat-a', guid: '   ', turn: '   ' },
    ],
  });
  assert.deepEqual(result, { unread: 0, decisions: 0, alerts: 0 });
});
