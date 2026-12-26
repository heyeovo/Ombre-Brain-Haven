import { test } from 'node:test';
import assert from 'node:assert/strict';
import { CacheGate, startTransport } from '../work-transport.mjs';
import { WebSocket, WebSocketServer } from 'ws';
import { once } from 'node:events';

const complete = (input, cached) => ({ type: 'response.completed', response: { id: 'synthetic', status: 'completed', usage: { input_tokens: input, output_tokens: 3, input_tokens_details: { cached_tokens: cached } } } });
test('cold request allowed, warm zero cache stopped, usage never invented', () => {
  const gate = new CacheGate();
  gate.admit({ type: 'response.create' }); assert.equal(gate.observe(complete(2000, 0)).cached_tokens, 0);
  gate.admit({ type: 'response.create' }); assert.throws(() => gate.observe(complete(2100, 0)), /cache_miss_stop/);
  const unknown = new CacheGate(); unknown.admit({ type: 'response.create' });
  assert.throws(() => unknown.observe({ type: 'response.completed', response: { status: 'completed' } }), /usage_unknown/);
});
test('reconnect retains warm expectation and forbids overlapping inference', () => {
  const gate = new CacheGate(1); gate.admit({ type: 'response.create' });
  assert.throws(() => gate.admit({ type: 'response.create' }), /inference_overlap/);
  assert.throws(() => gate.observe(complete(2048, 0)), /cache_miss_stop/);
});
test('prewarm does not count as reusable real prefix', () => {
  const gate = new CacheGate(); gate.admit({ type: 'response.create', generate: false }); gate.observe(complete(2, 0));
  gate.admit({ type: 'response.create' }); gate.observe(complete(2048, 0)); assert.equal(gate.completed, 1);
});
test('HTTP inference fallback is rejected without any upstream connection', async () => {
  const events = [];
  const transport = startTransport({ emit: e => events.push(e), root: '/unused', keyFile: '/unused', host: '127.0.0.1', port: 0 });
  await new Promise(resolve => setTimeout(resolve, 10));
  const lease = 'a'.repeat(64);
  transport.bind({ lease, profile: 'synthetic', model: 'synthetic', connection: 'synthetic' });
  try {
    const response = await fetch(`http://127.0.0.1:${transport.address().port}/v1/responses`, { method: 'POST', headers: { authorization: `Bearer ${lease}` }, body: '{}' });
    assert.equal(response.status, 503);
    assert.equal(events[0].code, 'http_fallback_blocked');
  } finally { transport.close(); }
});

async function fixture(cached = 2048, responseModel) {
  const upstream = new WebSocketServer({ host: '127.0.0.1', port: 0 });
  await once(upstream, 'listening');
  const headers = [], events = [], requests = [];
  upstream.on('connection', (socket, request) => {
    headers.push(request.headers.authorization);
    socket.on('message', data => {
      requests.push(JSON.parse(data));
      const event = complete(2304, cached);
      if (responseModel) event.response.model = responseModel;
      socket.send(JSON.stringify(event));
    });
  });
  let token = 'synthetic-first';
  const transport = startTransport({ emit: e => events.push(e), root: '/unused', keyFile: '/unused', host: '127.0.0.1', port: 0,
    upstream: `ws://127.0.0.1:${upstream.address().port}`,
    connect: async () => {
      // Ensure the first native frame arrives BEFORE authorization has finished opening.
      await new Promise(resolve => setTimeout(resolve, 25));
      return { client: { streamResponse: async options => options.responseTransport(token, options, new AbortController().signal) } };
    } });
  await new Promise(resolve => setTimeout(resolve, 10));
  const clients = [];
  return { headers, events, requests, token: value => { token = value; }, transport,
    async client(lease, prior = 0) {
      transport.bind({ lease, prior, profile: 'synthetic', model: 'fixture', connection: 'synthetic' });
      const socket = new WebSocket(`ws://127.0.0.1:${transport.address().port}/v1/responses`, { headers: { authorization: `Bearer ${lease}` } });
      clients.push(socket); await once(socket, 'open'); return socket;
    },
    async close() { for (const socket of clients) socket.terminate(); transport.close(); for (const socket of upstream.clients) socket.terminate(); await new Promise(resolve => upstream.close(resolve)); },
  };
}
test('real local WebSocket buffers early frames and rotates synthetic authorization between leases', async () => {
  const f = await fixture();
  try {
    const first = await f.client('1'.repeat(64));
    const received = once(first, 'message'); first.send(JSON.stringify({ type: 'response.create', model: 'fixture' }));
    assert.equal(JSON.parse((await received)[0]).type, 'response.completed');
    f.transport.revoke('1'.repeat(64));
    f.token('synthetic-rotated');
    const second = await f.client('2'.repeat(64), 1);
    const next = once(second, 'message'); second.send(JSON.stringify({ type: 'response.create', model: 'fixture' })); await next;
    assert.deepEqual(f.headers, ['Bearer synthetic-first', 'Bearer synthetic-rotated']);
    assert.equal(f.requests.length, 2);
    assert.equal(f.events.filter(e => e.event === 'inference_completed').length, 2);
    assert.equal(f.events.some(e => e.code === 'lease_revoked'), false);
  } finally { await f.close(); }
});
test('warm zero-cache completion stops the actual socket before forwarding and keeps evidence', async () => {
  const f = await fixture(0);
  try {
    const client = await f.client('3'.repeat(64), 1); let forwarded = 0;
    client.on('message', () => forwarded++);
    const closed = once(client, 'close'); client.send(JSON.stringify({ type: 'response.create', model: 'fixture' })); await closed;
    assert.equal(forwarded, 0);
    assert.equal(f.events.some(e => e.code === 'cache_miss_stop'), true);
    assert.equal(f.events.find(e => e.event === 'inference_completed').cached_tokens, 0);
  } finally { await f.close(); }
});
test('a model mismatch is blocked before sending any upstream inference frame', async () => {
  const f = await fixture();
  try {
    const client = await f.client('4'.repeat(64));
    const closed = once(client, 'close'); client.send(JSON.stringify({ type: 'response.create', model: 'other' })); await closed;
    assert.equal(f.requests.length, 0);
    assert.equal(f.events.some(e => e.code === 'model_mismatch'), true);
  } finally { await f.close(); }
});

test('a mismatched upstream model cannot be forwarded as successful work', async () => {
  const f = await fixture(2048, 'other');
  try {
    const client = await f.client('5'.repeat(64)); let forwarded = 0;
    client.on('message', () => forwarded++);
    const closed = once(client, 'close'); client.send(JSON.stringify({ type: 'response.create', model: 'fixture' })); await closed;
    assert.equal(forwarded, 0);
    assert.equal(f.events.some(e => e.code === 'model_mismatch'), true);
    assert.equal(f.events.some(e => e.event === 'inference_completed'), false);
  } finally { await f.close(); }
});
