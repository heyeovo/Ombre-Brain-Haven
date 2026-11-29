import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { FullInputWebSocket } from '../websocket.mjs';

const canonical = x => Array.isArray(x) ? `[${x.map(canonical).join(',')}]` : x && typeof x === 'object'
  ? `{${Object.keys(x).sort().map(k=>`${JSON.stringify(k)}:${canonical(x[k])}`).join(',')}}` : JSON.stringify(x);
const hash = x=>createHash('sha256').update(canonical(x)).digest('hex');
class Socket extends EventTarget {
  readyState=0; sent=[];
  constructor(respond) { super(); this.respond=respond; queueMicrotask(()=>{this.readyState=1;this.dispatchEvent(new Event('open'));}); }
  send(data) { const wire=JSON.parse(data);this.sent.push(wire);queueMicrotask(()=>this.respond?.(this,wire)); }
  event(event) { this.dispatchEvent(new MessageEvent('message',{data:JSON.stringify(event)})); }
  close() { if(this.readyState===3)return;this.readyState=3;this.dispatchEvent(new Event('close')); }
}
function finish(socket, id='resp_test', output=[]) {
  socket.event({type:'response.created',response:{id}});
  socket.event({type:'response.output_text.delta',response_id:id,delta:'answer'});
  socket.event({type:'response.completed',response:{id,status:'completed',output,model:'gpt-test',service_tier:'default',
    usage:{input_tokens:2048,input_tokens_details:{cached_tokens:1920},output_tokens:7,total_tokens:2055}}});
}
function fixture(respond=(socket)=>finish(socket)) {
  const sockets=[];const headers=[];
  const transport=new FullInputWebSocket({socketFactory:(url,options)=>{
    assert.equal(url,'wss://api.openai.com/v1/responses');headers.push(options.headers);
    const socket=new Socket(respond);sockets.push(socket);return socket;
  }});
  const deltas=[], requests=[], receipts=[], completed=[];
  const options=(input=[{role:'user',content:'original'}])=>{
    const body={model:'gpt-test',input,instructions:'fixed',store:false,stream:true};
    return {...body,expectedRequestHash:hash(body),onRequest:async value=>requests.push(value),
      onReceipt:value=>receipts.push(value),onDelta:value=>deltas.push(value),onCompleted:value=>completed.push(value)};
  };
  return {transport,sockets,headers,options,deltas,requests,receipts,completed};
}
const signal=()=>new AbortController().signal;
test('successive full inputs reuse one authenticated socket, with distinct wire audit',async()=>{
  const f=fixture();
  await f.transport.stream('token',f.options(),signal());
  await f.transport.stream('token',f.options([{role:'user',content:'original'},{role:'assistant',content:'answer'},{role:'user',content:'next'}]),signal());
  assert.equal(f.sockets.length,1); assert.equal(f.sockets[0].sent[1].input.length,3);
  assert.equal(f.requests[0].transportEvidence.socket_id,f.requests[1].transportEvidence.socket_id);
  for(const wire of f.sockets[0].sent){assert.equal(wire.type,'response.create');assert.equal(wire.store,false);assert.ok(!('stream' in wire));assert.ok(!('previous_response_id' in wire));}
  assert.equal(f.requests[0].transportEvidence.wire_hash,hash(f.sockets[0].sent[0]));
  assert.notEqual(f.requests[0].body_hash,f.requests[0].transportEvidence.wire_hash);
  assert.equal(f.completed[1].usage.cached_tokens,1920); assert.equal(f.receipts.length,2);
  f.transport.close();
});
test('nothing is sent until durable audit acknowledgement; concurrent use rejected',async()=>{
  const f=fixture();let ack;let entered;
  const waiting=new Promise(resolve=>entered=resolve);
  const options={...f.options(),onRequest:()=>{entered();return new Promise(resolve=>ack=resolve);}};
  const response=f.transport.stream('token',options,signal());await waiting;
  assert.equal(f.sockets[0].sent.length,0);
  await assert.rejects(f.transport.stream('token',f.options(),signal()),{code:'connection_busy'});
  ack();await response;assert.equal(f.sockets[0].sent.length,1);f.transport.close();
});
test('mismatched model digest sends nothing and does not connect',async()=>{
  const f=fixture();await assert.rejects(f.transport.stream('token',{...f.options(),expectedRequestHash:'bad'},signal()),{code:'audit_mismatch'});
  assert.equal(f.sockets.length,0);
});
test('disconnect after send and partial output never retries',async()=>{
  const f=fixture(socket=>{socket.event({type:'response.created',response:{id:'resp_partial'}});socket.event({type:'response.output_text.delta',delta:'partial'});socket.close();});
  await assert.rejects(f.transport.stream('token',f.options(),signal()),{code:'transport_interrupted'});
  assert.deepEqual(f.deltas,['partial']);assert.equal(f.sockets.length,1);assert.equal(f.sockets[0].sent.length,1);assert.equal(f.completed.length,0);
});
test('no-first-byte disconnect is also not retried',async()=>{
  const f=fixture(socket=>socket.close());await assert.rejects(f.transport.stream('token',f.options(),signal()),{code:'transport_interrupted'});
  assert.equal(f.sockets.length,1);assert.equal(f.sockets[0].sent.length,1);
});
test('abort during audit does not send and invalidates socket',async()=>{
  const f=fixture();const controller=new AbortController();
  await assert.rejects(f.transport.stream('token',{...f.options(),onRequest:async()=>controller.abort()},controller.signal),{code:'cancelled'});
  assert.equal(f.sockets[0].sent.length,0);assert.equal(f.sockets[0].readyState,3);
});
test('native tool output is forwarded once; next step remains full input',async()=>{
  const tool={type:'function_call',call_id:'call_a',name:'check',arguments:'{}'};
  const f=fixture((socket)=>finish(socket,'resp_tools',[tool]));const continuation=[];
  const opt={...f.options(),onToolContinuation:items=>continuation.push(items)};
  await f.transport.stream('token',opt,signal());assert.deepEqual(continuation,[[tool]]);
  const input=[{role:'user',content:'original'},tool,{type:'function_call_output',call_id:'call_a',output:'done'}];
  await f.transport.stream('token',{...f.options(input),onToolContinuation:()=>{}},signal());
  assert.deepEqual(f.sockets[0].sent[1].input,input);f.transport.close();
});
test('wrong response id invalidates connection',async()=>{
  const f=fixture(socket=>{socket.event({type:'response.created',response:{id:'resp_a'}});socket.event({type:'response.output_text.delta',response_id:'resp_b',delta:'wrong'});});
  await assert.rejects(f.transport.stream('token',f.options(),signal()),{code:'request_mismatch'});assert.deepEqual(f.deltas,[]);
});
test('normal token rotation rebuilds the socket before the next request',async()=>{
  const f=fixture();await f.transport.stream('old',f.options(),signal());await f.transport.stream('new',f.options(),signal());
  assert.equal(f.sockets.length,2);assert.equal(f.sockets[0].readyState,3);assert.equal(f.headers[1].Authorization,'Bearer new');
  assert.notEqual(f.requests[0].transportEvidence.socket_id,f.requests[1].transportEvidence.socket_id);f.transport.close();
});
test('connection maximum age rebuilds only for the next request',async()=>{
  const f=fixture();let now=0;f.transport.now=()=>now;
  await f.transport.stream('token',f.options(),signal());now=56*60_000;
  await f.transport.stream('token',f.options(),signal());assert.equal(f.sockets.length,2);f.transport.close();
});
test('abort after partial output preserves delta and never completes or retries',async()=>{
  const controller=new AbortController();
  const f=fixture(socket=>{socket.event({type:'response.created',response:{id:'resp_cancel'}});socket.event({type:'response.output_text.delta',delta:'partial'});controller.abort();});
  await assert.rejects(f.transport.stream('token',f.options(),controller.signal),{code:'cancelled'});
  assert.deepEqual(f.deltas,['partial']);assert.equal(f.completed.length,0);assert.equal(f.sockets.length,1);assert.equal(f.sockets[0].readyState,3);
});
test('missing usage remains unknown and a missing start receipt cannot complete',async()=>{
  const f=fixture(socket=>{socket.event({type:'response.created',response:{id:'resp_unknown'}});socket.event({type:'response.completed',response:{id:'resp_unknown',status:'completed',output:[]}});});
  await f.transport.stream('token',f.options(),signal());assert.equal(f.completed[0].usage,null);f.transport.close();
  const bad=fixture(socket=>socket.event({type:'response.completed',response:{id:'resp_bad',status:'completed',output:[]}}));
  await assert.rejects(bad.transport.stream('token',bad.options(),signal()),{code:'invalid_stream'});assert.equal(bad.completed.length,0);
});
