// Launch ONLY the acceptance proxy with: node --import ./acceptance/preload.mjs work-transport.mjs
// Paths are supplied by the trusted test supervisor, never by the worker or browser.
import { createRequire } from 'node:module';
import { CacheGate } from '../../gpt_subscription/work-transport.mjs';
import { AcceptanceBudget } from './budget.mjs';

const { WORK_ACCEPTANCE_LEDGER: path, WORK_ACCEPTANCE_AUTHORIZATION: authorization,
  WORK_ACCEPTANCE_TOKENIZER: tokenizer } = process.env;
if (!path || !authorization || !tokenizer) throw new Error('acceptance_configuration_required');
const require = createRequire(import.meta.url);
const { getEncoding } = require(tokenizer);
const encoders = [getEncoding('o200k_base'), getEncoding('cl100k_base')];
const budget = new AcceptanceBudget(path, text => Math.max(...encoders.map(e => e.encode(text, [], []).length)), authorization,
  process.env.WORK_ACCEPTANCE_RESUME === '1', process.env.WORK_ACCEPTANCE_PROBE === '1');
const admit = CacheGate.prototype.admit;
const observe = CacheGate.prototype.observe;
CacheGate.prototype.admit = function(body) {
  const pending = admit.call(this, body);
  budget.reserve(this, body);
  return pending;
};
CacheGate.prototype.observe = function(event) {
  try {
    const result = observe.call(this, event);
    if (result) budget.complete(this, result);
    return result;
  } catch (error) {
    if (this.failedEvidence) budget.complete(this, this.failedEvidence);
    budget.close();
    throw error;
  }
};
process.once('exit', () => { budget.close('supervisor_exit'); budget.dispose(); });
