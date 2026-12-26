// Test-supervisor guard only. Never imported by the deployed worker or proxy.
import { openSync, readFileSync, writeSync, ftruncateSync, fsyncSync, closeSync } from 'node:fs';
import { createHash } from 'node:crypto';

export class AcceptanceBudget {
  constructor(path, estimate, authorization, resume = false, probe = false) {
    if (!authorization) throw new Error('acceptance_authorization_required');
    this.estimate = estimate;
    this.history = new WeakMap();
    this.state = { authorization, max_requests: 8, max_input: 100000, output_stop: 4000,
      requests: 0, input: 0, output: 0, cached: 0, pending: null, closed: false, evidence: [] };
    if (probe) {
      if (resume) throw new Error('probe_requires_new_batch');
      Object.assign(this.state, { probe: true, max_requests: 4, max_input: 50000, output_stop: 1000 });
    }
    if (resume) {
      const previous = JSON.parse(readFileSync(path, 'utf8'));
      const legacyPrewarmOnly = !previous.close_reason && previous.evidence?.every(e => e.prewarm);
      if (previous.probe || previous.authorization !== authorization || !previous.closed || previous.pending
          || (!legacyPrewarmOnly && previous.close_reason !== 'supervisor_exit')
          || previous.requests >= 8 || previous.input >= 100000 || previous.output >= 4000) {
        throw new Error('acceptance_batch_cannot_resume');
      }
      this.state = { ...previous, closed: false, close_reason: null, resumes: (previous.resumes || 0) + 1 };
      this.fd = openSync(path, 'r+');
    } else {
      // A new batch can NEVER overwrite or reset an existing ledger.
      this.fd = openSync(path, 'wx', 0o600);
    }
    this.persist();
  }
  persist() {
    const bytes = Buffer.from(JSON.stringify(this.state, null, 2) + '\n');
    let offset = 0;
    while (offset < bytes.length) offset += writeSync(this.fd, bytes, offset, bytes.length - offset, offset);
    ftruncateSync(this.fd, bytes.length);
    fsyncSync(this.fd);
  }
  // Compare complete frames in memory only. Counts are item boundaries, never token hits.
  compare(gate, body) {
    if (body.generate === false) return { phase: 'prewarm' };
    const phase = !this.lastGate ? 'first' : this.lastGate === gate ? 'same_lease' : 'new_lease';
    this.lastGate = gate;
    if (body.previous_response_id) return { phase, incremental: true };
    const digest = value => createHash('sha256').update(JSON.stringify(value)).digest('hex');
    const fields = ['model', 'instructions', 'tools', 'prompt_cache_key', 'reasoning'];
    const current = Object.fromEntries(fields.map(k => [k, k in body ? digest(body[k]) : null]));
    const items = Array.isArray(body.input) ? body.input.map(digest) : null;
    if (!this.baseline) this.baseline = { current, items };
    const first = this.baseline;
    let common = null;
    if (items && first.items) {
      common = 0;
      while (common < items.length && items[common] === first.items[common]) common++;
    }
    return { phase, incremental: false, changed: fields.filter(k => first.current[k] !== current[k]),
      has_cache_key: Boolean(body.prompt_cache_key), common_items: common,
      first_items: first.items?.length ?? null, input_items: items?.length ?? null };
  }
  reserve(gate, body) {
    const s = this.state;
    if (s.closed || s.pending) throw new Error('acceptance_budget_closed_or_pending');
    const encoded = this.estimate(JSON.stringify(body));
    if (!Number.isSafeInteger(encoded) || encoded < 0) throw new Error('acceptance_estimate_unknown');
    const prior = body.previous_response_id ? this.history.get(gate) : 0;
    if (prior === undefined) throw new Error('acceptance_incremental_history_unknown');
    const bound = prior + encoded;
    const reservation = bound + 4096;
    if (s.requests >= s.max_requests || s.input + reservation > s.max_input || s.output >= s.output_stop) {
      s.closed = true; s.close_reason = 'budget_stop'; this.persist(); throw new Error('acceptance_budget_stop');
    }
    s.requests++;
    s.pending = { ...(s.probe ? { prefix: this.compare(gate, body) } : {}), number: s.requests, reservation, bound, prewarm: body.generate === false,
      hash: createHash('sha256').update(JSON.stringify(body)).digest('hex') };
    this.persist(); // Must complete BEFORE any upstream inference frame is sent.
  }
  complete(gate, evidence) {
    const s = this.state;
    if (!s.pending) throw new Error('acceptance_completion_without_reservation');
    if (![evidence.input_tokens, evidence.output_tokens, evidence.cached_tokens].every(n => Number.isSafeInteger(n) && n >= 0)) {
      this.close(); throw new Error('acceptance_usage_unknown');
    }
    const item = { ...s.pending, input: evidence.input_tokens, output: evidence.output_tokens, cached: evidence.cached_tokens };
    s.evidence.push(item);
    s.input += item.input; s.output += item.output; s.cached += item.cached;
    this.history.set(gate, Math.max(item.bound, item.input) + item.output);
    s.pending = null;
    if (s.input >= s.max_input || s.output >= s.output_stop || evidence.cache_stop) {
      s.closed = true; s.close_reason = evidence.cache_stop ? 'cache_stop' : 'budget_stop';
    }
    this.persist();
  }
  close(reason = 'failure') {
    if (!this.state.closed) { this.state.closed = true; this.state.close_reason = reason; }
    this.persist();
  }
  dispose() { closeSync(this.fd); }
}
