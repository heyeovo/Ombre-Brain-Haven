// Explicit subprocess-test preload only. Never imported by production code.
import { appendFile } from 'node:fs/promises';
if (!process.env.HAVEN_TEST_WS_CALLS) throw new Error('missing synthetic websocket fixture');
let serial = 0;
globalThis.WebSocket = class extends EventTarget {
  readyState = 0;
  constructor(url, options) {
    super();
    if (url !== 'wss://api.openai.com/v1/responses' || !options.headers.Authorization.startsWith('Bearer access-')) throw new Error('invalid synthetic connection');
    if (!/^[a-f0-9]{8}-[a-f0-9]{4}-8[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/.test(options.headers['session-id'])) throw new Error('missing session header');
    queueMicrotask(() => { if(this.readyState===0){this.readyState=1;this.dispatchEvent(new Event('open'));} });
  }
  send(raw) {
    const body=JSON.parse(raw);
    if(body.type!=='response.create'||body.store!==false||'stream' in body||'previous_response_id' in body) throw new Error('invalid synthetic payload');
    const id=`resp_ws_${++serial}`;
    void appendFile(process.env.HAVEN_TEST_WS_CALLS, JSON.stringify({input:body.input,id})+'\n').then(()=>{
      const emit=value=>this.dispatchEvent(new MessageEvent('message',{data:JSON.stringify(value)}));
      emit({type:'response.created',response:{id}});
      emit({type:'response.output_text.delta',response_id:id,delta:'synthetic reply'});
      emit({type:'response.completed',response:{id,status:'completed',output:[],model:'test-model',service_tier:'default',
        usage:{input_tokens:2100,input_tokens_details:{cached_tokens:serial>1?2048:0},output_tokens:3,total_tokens:2103}}});
    });
  }
  close() {if(this.readyState===3)return;this.readyState=3;this.dispatchEvent(new Event('close'));}
};
