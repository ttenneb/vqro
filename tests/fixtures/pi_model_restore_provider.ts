// Public offline provider for actual native model/config/session persistence; zero network calls.
import {appendFileSync} from 'node:fs';
import {join} from 'node:path';
import {createAssistantMessageEventStream} from '@earendil-works/pi-ai';

export default function(pi: any) {
  const root = process.env.PI_MODEL_RESTORE_ROOT;
  if (!root) throw new Error('private model restore root required');
  const trace = (row: any) => appendFileSync(join(root,'native-model-events.jsonl'),JSON.stringify({pid:process.pid,...row})+'\n');
  for (const kind of ['agent_start','agent_end','agent_settled']) pi.on(kind,()=>trace({kind}));
  pi.registerProvider('model-restore-local',{
    api:'model-restore-local',baseUrl:'http://127.0.0.1:1/never-used',apiKey:'fixture-not-a-credential',
    models:['model-a','model-b'].map(id=>({id,name:id==='model-a'?'Offline A':'Offline B',reasoning:true,input:['text'],
      cost:{input:0,output:0,cacheRead:0,cacheWrite:0},contextWindow:200000,maxTokens:4096})),
    streamSimple(model: any) {
      trace({kind:'local_model',model:model.id});
      const output: any={role:'assistant',content:[{type:'text',text:'Private durable native seed complete.'}],api:model.api,
        provider:model.provider,model:model.id,timestamp:Date.now(),stopReason:'stop',
        usage:{input:0,output:0,cacheRead:0,cacheWrite:0,totalTokens:0,cost:{input:0,output:0,cacheRead:0,cacheWrite:0,total:0}}};
      const stream=createAssistantMessageEventStream();
      queueMicrotask(()=>{stream.push({type:'start',partial:output});stream.push({type:'done',reason:'stop',message:output});stream.end();});
      return stream;
    },
  });
  trace({kind:'loaded'});
}
