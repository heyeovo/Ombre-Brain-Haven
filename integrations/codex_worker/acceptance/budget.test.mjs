import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { AcceptanceBudget } from './budget.mjs';

function fixture(run) {
  const root = mkdtempSync(join(tmpdir(), 'work-acceptance-budget-'));
  const path = join(root, 'new-batch.json');
  const budget = new AcceptanceBudget(path, text => Buffer.byteLength(text), 'synthetic-test-only');
  try { run(budget, path); } finally { budget.dispose(); rmSync(root, { recursive: true }); }
}
const usage = { input_tokens: 100, output_tokens: 20, cached_tokens: 40 };
test('reservation is durable before inference and completion replaces the valid ledger', () => fixture((b, path) => {
  const gate = {}; b.reserve(gate, { type: 'response.create' });
  assert.equal(JSON.parse(readFileSync(path)).pending.number, 1);
  assert.throws(() => b.reserve({}, {}), /pending/);
  b.complete(gate, usage);
  const saved = JSON.parse(readFileSync(path));
  assert.equal(saved.pending, null); assert.equal(saved.input, 100); assert.equal(saved.requests, 1);
  assert.equal(saved.evidence.length, 1);
}));
test('an existing batch can never be reset', () => fixture((b, path) => {
  assert.throws(() => new AcceptanceBudget(path, () => 1, 'another-batch'), /EEXIST/);
  assert.equal(JSON.parse(readFileSync(path)).requests, 0);
}));
test('prewarms count against all eight allowed upstream requests', () => fixture(b => {
  const gate = {};
  for (let i = 0; i < 8; i++) { b.reserve(gate, { generate: false }); b.complete(gate, usage); }
  assert.throws(() => b.reserve(gate, {}), /budget_stop/);
  assert.equal(b.state.requests, 8);
}));
test('input reservation refuses the request before crossing the approved estimate', () => fixture(b => {
  b.state.input = 96000;
  assert.throws(() => b.reserve({}, {}), /budget_stop/);
  assert.equal(b.state.requests, 0);
}));
test('the output threshold closes the batch before a follow-up request', () => fixture(b => {
  const gate = {}; b.reserve(gate, {}); b.complete(gate, { ...usage, output_tokens: 4000 });
  assert.throws(() => b.reserve(gate, {}), /closed/);
}));
test('unknown incremental history and unknown usage cannot silently continue', () => fixture(b => {
  assert.throws(() => b.reserve({}, { previous_response_id: 'unknown' }), /history_unknown/);
  const gate = {}; b.reserve(gate, {});
  assert.throws(() => b.complete(gate, { input_tokens: null }), /usage_unknown/);
  assert.throws(() => b.reserve(gate, {}), /closed/);
}));
test('incremental reservations include known prefix and generated output', () => fixture(b => {
  const gate = {}; b.reserve(gate, {}); b.complete(gate, usage);
  b.reserve(gate, { previous_response_id: 'known' });
  assert.ok(b.state.pending.reservation >= 4096 + usage.input_tokens + usage.output_tokens);
}));
test('explicit safe resume preserves all cumulative charges and evidence', () => fixture((b, path) => {
  const gate = {}; b.reserve(gate, {}); b.complete(gate, usage); b.close('supervisor_exit');
  const resumed = new AcceptanceBudget(path, () => 1, 'synthetic-test-only', true);
  try {
    assert.equal(resumed.state.requests, 1); assert.equal(resumed.state.input, 100);
    resumed.reserve({}, {}); assert.equal(resumed.state.requests, 2);
    assert.equal(resumed.state.evidence.length, 1);
  } finally { resumed.dispose(); }
}));
test('unknown pending request cannot resume even after supervisor exit', () => fixture((b, path) => {
  b.reserve({}, {}); b.close('supervisor_exit');
  assert.throws(() => new AcceptanceBudget(path, () => 1, 'synthetic-test-only', true), /cannot_resume/);
}));
test('cache stop can never be cleared by resuming', () => fixture((b, path) => {
  const gate = {}; b.reserve(gate, {}); b.complete(gate, { ...usage, cache_stop: true });
  assert.throws(() => new AcceptanceBudget(path, () => 1, 'synthetic-test-only', true), /cannot_resume/);
}));

test('probe compares full prefixes without retaining their content and caps new leases', () => fixture((_, path) => {
  const b = new AcceptanceBudget(path + '.probe', () => 100, 'synthetic', false, true)
  const first = {}, next = {}
  const frame = { instructions: 'private-text', tools: [], prompt_cache_key: 'private-key', input: [1, 2] }
  try {
    for (const [gate, body] of [[first, { generate: false }], [first, frame],
      [first, { previous_response_id: 'private-id' }],
      [next, { ...frame, prompt_cache_key: 'rotated', input: [1, 3, 4] }]]) {
      b.reserve(gate, body)
      b.complete(gate, usage)
    }
    const records = b.state.evidence.map(e => e.prefix)
    assert.deepEqual(records.map(p => p.phase), ['prewarm', 'first', 'same_lease', 'new_lease'])
    assert.equal(records[2].incremental, true)
    assert.equal(records[3].common_items, 1)
    assert.deepEqual(records[3].changed, ['prompt_cache_key'])
    assert.doesNotMatch(readFileSync(path + '.probe', 'utf8'), /private-|rotated/)
    assert.throws(() => b.reserve(next, frame), /budget_stop/)
    assert.throws(() => new AcceptanceBudget(path + '.probe', () => 1, 'synthetic', true), /cannot_resume/)
  } finally { b.dispose() }
}))
