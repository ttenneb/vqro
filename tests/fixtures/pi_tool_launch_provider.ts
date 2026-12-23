// Private real-Pi fixture: deterministic local provider, actual built-in bash, no network/model spend.
import {appendFileSync, readFileSync} from 'node:fs';
import {join} from 'node:path';
import {createHash} from 'node:crypto';
import {createAssistantMessageEventStream} from '@earendil-works/pi-ai';

export default function(pi: any) {
  const root = process.env.PI_TOOL_LAUNCH_TEST_ROOT;
  const role = process.env.PI_TOOL_LAUNCH_TEST_ROLE;
  if (!root || !['parent','child'].includes(role ?? '')) throw new Error('private tool-launch fixture context required');
  const trace = (row: any) => appendFileSync(join(root, 'native-events.jsonl'), JSON.stringify({role, pid:process.pid, ...row})+'\n');
  const prompt = (value: unknown) => {
    const text = typeof value === 'string' ? value : '';
    const lower = text.toLowerCase();
    const markers = ['setup-testing','vqro-testing','current authoritative testing policy'].filter(word => lower.includes(word));
    return {system_prompt_bytes:Buffer.byteLength(text), system_prompt_sha256:createHash('sha256').update(text).digest('hex'),
      setup_testing_markers:markers, setup_testing_free:text.length > 0 && markers.length === 0};
  };
  pi.on('before_agent_start', (event: any) => trace({kind:'before_agent_start', ...prompt(event.systemPrompt)}));
  pi.on('tool_execution_start', (event: any) => trace({kind:'tool_execution_start', tool:event.toolName}));
  for (const kind of ['agent_start','agent_end','agent_settled']) pi.on(kind, () => trace({kind}));
  let calls = 0;
  pi.registerProvider('tool-launch-local', {
    api:'tool-launch-local', baseUrl:'http://127.0.0.1:1/never-used', apiKey:'fixture-not-a-credential',
    models:['parent','child'].map(id => ({id, name:'Private '+id, reasoning:false, input:['text'],
      cost:{input:0,output:0,cacheRead:0,cacheWrite:0}, contextWindow:200000, maxTokens:4096})),
    streamSimple(model: any, context: any) {
      calls++;
      if (calls > (role === 'parent' ? 3 : 1)) throw new Error('unexpected additional native model call');
      let child = '';
      try { child = JSON.parse(readFileSync(join(root, 'child-launch.stdout'),'utf8')).agent ?? ''; } catch { /* not launched yet */ }
      const contentText = JSON.stringify(context.messages ?? []);
      trace({kind:'local_model', call:calls, model:model.id, ...prompt(context.systemPrompt),
        child, finish_notice_seen:!!child && contentText.includes('agent-notices: '+child+' settled after')});
      const tool = role === 'parent' && calls === 1;
      const content: any[] = [{type:'text', text:tool ? 'Launch fixture child using native bash.' : 'Private fixture turn complete.'}];
      if (tool) content.push({type:'toolCall', id:'native-bash-launch', name:'bash',
        arguments:{command:readFileSync(join(root,'launch-command.sh'),'utf8'), timeout:45}});
      const output: any = {role:'assistant', content, api:model.api, provider:model.provider, model:model.id,
        timestamp:Date.now(), stopReason:tool ? 'toolUse' : 'stop', usage:{input:0,output:0,cacheRead:0,cacheWrite:0,totalTokens:0,
          cost:{input:0,output:0,cacheRead:0,cacheWrite:0,total:0}}};
      const stream = createAssistantMessageEventStream();
      queueMicrotask(() => {stream.push({type:'start',partial:output});stream.push({type:'done',reason:output.stopReason,message:output});stream.end();});
      return stream;
    },
  });
  trace({kind:'loaded'});
}
