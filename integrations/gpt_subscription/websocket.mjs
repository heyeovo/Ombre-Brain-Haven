// Connection-local, full-input transport. No retry, history retention or OAuth storage.
import { createHash, randomUUID } from 'node:crypto';
import { apiError, ChatGPTError } from './vendor/dist/errors.js';
import { cacheEvidence, quotaEvent, summaryStream } from './vendor/dist/responses.js';

const canonical = value => Array.isArray(value) ? `[${value.map(canonical).join(',')}]`
  : value && typeof value === 'object' ? `{${Object.keys(value).sort().map(k => `${JSON.stringify(k)}:${canonical(value[k])}`).join(',')}}`
    : JSON.stringify(value);
const digest = value => createHash('sha256').update(canonical(value)).digest('hex');
const fail = (code, message) => new ChatGPTError(code, message, false);
const validId = value => typeof value === 'string' && /^[A-Za-z0-9_-]{1,200}$/.test(value);

// UUIDv8 derived from a server-only window digest and the authenticated SIWC profile.
// Stable across access-token rotation, worker eviction and process restarts.
function sessionId(scope, profileId) {
  if (!/^[a-f0-9]{64}$/.test(scope ?? '') || typeof profileId !== 'string' || !profileId) {
    throw fail('invalid_profile', '缺少 GPT 连接的窗口或账号身份。');
  }
  const bytes = createHash('sha256').update(JSON.stringify(['haven-gpt-ws-v1', scope, profileId])).digest();
  bytes[6] = (bytes[6] & 0x0f) | 0x80;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = bytes.subarray(0, 16).toString('hex');
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-');
}

export class FullInputWebSocket {
  constructor({ socketFactory = (url, options) => new WebSocket(url, options), now = Date.now } = {}) {
    this.socketFactory = socketFactory;
    this.now = now;
    this.socket = null;
    this.active = null;
    this.connecting = false;
    this.busy = false;
  }

  close() {
    const socket = this.socket;
    this.socket = null;
    this.token = undefined;
    this.sessionId = undefined;
    if (this.active) this.active.reject(fail('transport_interrupted', 'GPT 连接中断；本次请求不会自动重发。'));
    try { socket?.close(); } catch { /* already closed */ }
  }

  async connect(token, signal, session) {
    if (this.socket?.readyState === 1 && this.token === token && this.sessionId === session && this.now() - this.openedAt < 55 * 60_000) return;
    this.close();
    signal.throwIfAborted();
    const socket = this.socketFactory('wss://api.openai.com/v1/responses', { headers: { Authorization: `Bearer ${token}`, 'session-id': session } });
    this.socket = socket;
    this.connecting = true;
    const invalidate = () => {
      if (this.socket !== socket) return;
      this.close();
    };
    socket.addEventListener('message', event => {
      if (this.socket !== socket) return;
      if (!this.active) { invalidate(); return; }
      try {
        if (typeof event.data !== 'string' || Buffer.byteLength(event.data) > 2 * 1024 * 1024) throw fail('invalid_stream', 'GPT 连接事件无效。');
        this.active.receive(JSON.parse(event.data));
      } catch (error) {
        this.active?.reject(error instanceof ChatGPTError ? error : fail('invalid_stream', 'GPT 连接事件无效。'));
      }
    });
    socket.addEventListener('close', invalidate);
    socket.addEventListener('error', invalidate);
    try {
      await new Promise((resolve, reject) => {
        const cleanup = () => {
          clearTimeout(timer);
          signal.removeEventListener('abort', aborted);
          socket.removeEventListener('open', opened);
          socket.removeEventListener('error', failed);
          socket.removeEventListener('close', failed);
        };
        const finish = error => { cleanup(); error ? reject(error) : resolve(); };
        const opened = () => finish();
        const failed = () => finish(fail('network_error', '无法建立 GPT WebSocket 连接；未自动改用 HTTP。'));
        const aborted = () => finish(fail('cancelled', '已停止回复。'));
        const timer = setTimeout(() => finish(fail('network_error', 'GPT WebSocket 建连超时。')), 20_000);
        socket.addEventListener('open', opened, { once: true });
        socket.addEventListener('error', failed, { once: true });
        socket.addEventListener('close', failed, { once: true });
        signal.addEventListener('abort', aborted, { once: true });
        if (signal.aborted) aborted();
      });
      if (this.socket !== socket || socket.readyState !== 1) throw fail('network_error', 'GPT WebSocket 连接已关闭。');
      this.token = token;
      this.openedAt = this.now();
      this.sessionId = session;
      this.socketId = randomUUID().replaceAll('-', '');
    } catch (error) { this.close(); throw error; }
    finally { this.connecting = false; }
  }

  stream = async (token, options, callerSignal) => {
    if (this.busy) throw fail('connection_busy', '这个 GPT 连接正在处理另一条请求。');
    const signal = AbortSignal.any([callerSignal, AbortSignal.timeout(180_000)]);
    // Preserve the existing canonical model body hash. The wire envelope has its
    // own versioned digest below; these are deliberately different representations.
    const body = { model: options.model,
      input: options.input.map(item => item.type ? item : typeof item.content === 'string' ? { role: item.role, content: item.content } : item),
      ...(options.instructions !== undefined ? { instructions: options.instructions } : {}),
      ...(options.reasoning ? { reasoning: options.reasoning } : {}),
      ...(options.tools ? { tools: options.tools } : {}),
      ...(options.tool_choice ? { tool_choice: options.tool_choice } : {}),
      ...(options.include ? { include: options.include } : {}), store: false, stream: true };
    if (!options.expectedRequestHash || !options.onRequest || digest(body) !== options.expectedRequestHash) throw fail('audit_mismatch', 'GPT 请求与发送前审计不一致，尚未发送。');
    const { stream: omitted, ...full } = body;
    const wire = { type: 'response.create', ...full };
    this.busy = true;
    try {
      await this.connect(token, signal, sessionId(options.windowScope, options.expectedProfileId));
      await options.onRequest({ body_hash: digest(body), transportEvidence: {
        version: 1, mode: 'websocket_full', wire_hash: digest(wire), socket_id: this.socketId,
      } });
      signal.throwIfAborted();
      const socket = this.socket;
      if (!socket || socket.readyState !== 1) throw fail('transport_interrupted', 'GPT 连接在发送前关闭。');
      return await new Promise((resolve, reject) => {
        let text = '', responseId, settled = false;
        const summary = summaryStream(options);
        const quotas = new Map();
        const cleanup = () => { signal.removeEventListener('abort', aborted); this.active = null; };
        const finish = (error, value) => {
          if (settled) return;
          settled = true; cleanup();
          if (error) { this.close(); reject(error); } else resolve(value);
        };
        const aborted = () => finish(fail(callerSignal.aborted ? 'cancelled' : 'stream_interrupted', callerSignal.aborted ? '已停止回复。' : 'GPT 回复超时；本次请求不会自动重发。'));
        const receive = event => {
          if (!event || typeof event !== 'object') throw fail('invalid_stream', 'GPT 连接事件无效。');
          if (event.type === 'error' || event.type === 'response.failed') throw apiError(event.response || event);
          if (event.type === 'response.incomplete') throw fail('response_incomplete', 'GPT 回复未完成；已有内容会保留。');
          if (event.type === 'codex.rate_limits') {
            const quota = quotaEvent(event);
            if (quota && (quotas.has(quota.limit_id) || quotas.size < 8)) quotas.set(quota.limit_id, quota);
            return;
          }
          const id = event.response?.id || event.response_id;
          if (responseId && id && id !== responseId) throw fail('request_mismatch', 'GPT 响应标识不匹配。');
          if (!responseId && ['response.created', 'response.in_progress'].includes(event.type) && validId(id)) {
            responseId = id;
            options.onReceipt?.({});
          }
          if (event.type === 'response.output_text.delta' || event.type === 'response.completed' ||
              event.type === 'response.reasoning_summary_text.delta') {
            if (!responseId) throw fail('invalid_stream', 'GPT 缺少响应开始回执。');
          }
          summary(event);
          if (event.type === 'response.output_text.delta') {
            if (typeof event.delta !== 'string') throw fail('invalid_stream', 'GPT 文字事件无效。');
            text += event.delta;
            if (text.length > 16 * 1024 * 1024) throw fail('response_too_large', 'GPT 回复过大。');
            options.onDelta?.(event.delta);
          } else if (event.type === 'response.completed') {
            const response = event.response;
            if (!response || response.id !== responseId || response.status !== 'completed' || !Array.isArray(response.output)) throw fail('invalid_stream', 'GPT 完成事件无效。');
            if (response.output.some(item => item.type === 'function_call')) {
              if (!options.onToolContinuation || response.output.length > 32 || Buffer.byteLength(JSON.stringify(response.output)) > 128 * 1024) throw fail('tool_output_invalid', 'GPT 工具调用批次无效或过大。');
              options.onToolContinuation(response.output);
            }
            const raw = response.usage;
            const usage = {};
            for (const [key, value] of Object.entries({ input_tokens: raw?.input_tokens, output_tokens: raw?.output_tokens,
              total_tokens: raw?.total_tokens, cached_tokens: raw?.input_tokens_details?.cached_tokens,
              reasoning_tokens: raw?.output_tokens_details?.reasoning_tokens })) {
              if (Number.isSafeInteger(value) && value >= 0) usage[key] = value;
            }
            options.onCompleted?.({ responseId, usage: Object.keys(usage).length ? usage : null,
              quotaEvidence: { status: quotas.size ? 'observed' : 'unavailable', snapshots: [...quotas.values()] },
              cacheEvidence: cacheEvidence(response) });
            finish(null, { text });
          }
        };
        this.active = { receive, reject: error => finish(error) };
        signal.addEventListener('abort', aborted, { once: true });
        if (signal.aborted) { aborted(); return; }
        try { socket.send(JSON.stringify(wire)); }
        catch { finish(fail('transport_interrupted', 'GPT 请求发送状态未知；不会自动重发。')); }
      });
    } catch (error) {
      this.close();
      if (callerSignal.aborted) throw fail('cancelled', '已停止回复。');
      if (error instanceof ChatGPTError) throw error;
      throw fail('transport_interrupted', 'GPT WebSocket 请求中断；不会自动重发。');
    } finally { this.busy = false; }
  };
}
