// Opt-in source qualification of each explicitly selected installed Pi SDK.
// Uses its genuine ExtensionRunner, SessionManager and lifecycle controller, not a model/CLI/login.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import net from 'node:net';
import path from 'node:path';
import os from 'node:os';
import {pathToFileURL} from 'node:url';
import {createHash} from 'node:crypto';
import {performance} from 'node:perf_hooks';

const [packageRoot, profileName] = process.argv.slice(2);
assert.ok(packageRoot && ['pi','pi1'].includes(profileName), 'explicit package root and profile pi/pi1 required');
const metadata=JSON.parse(fs.readFileSync(path.join(packageRoot,'package.json'),'utf8'));
assert.equal(metadata.version, profileName==='pi'?'0.87.0':'1.5.2');
const load=performance.now();
const {createObserver}=await import('../extensions/vqro-session.ts');
const observerLoadMs=performance.now()-load;
const native = async relative => import(pathToFileURL(path.join(packageRoot,'dist/core',relative)));
const {SessionManager}=await native('session-manager.js');
const {ExtensionRunner}=await native('extensions/runner.js');
const {createAgentSessionRuntime}=await native('agent-session-runtime.js');
const {AgentSession}=await native('agent-session.js');
const root=fs.mkdtempSync(path.join(os.tmpdir(),'vqn-'));
const endpoint=path.join(root,'s'),marker=path.join(root,'activation.json');
const profile={profile:profileName+'-qualification',profile_revision:1,activation_path:marker};
fs.writeFileSync(marker,JSON.stringify({v:1,id:profile.profile,revision:1,family:'pi',integration:'identity-only',enabled:true,
  installed_asset_revision:'fixture'}),{mode:0o600});
process.env.VQRO_SOCKET=endpoint;process.env.VQRO_OBSERVATION_CONTEXT='private-native-fixture';
for(const key of ['VQRO_AGENT','VQRO_TIER1_LAUNCH','VQRO_PRINCIPAL','VQRO_EXTENSION_TOKEN'])delete process.env[key];
let packets=[],nativeEvents=[],errors=[],sockets=new Set(),waiting;
const server=net.createServer(socket=>{
  sockets.add(socket);socket.on('close',()=>sockets.delete(socket));socket.on('error',()=>{});let buffer='';
  socket.on('data',chunk=>{buffer+=chunk;while(buffer.includes('\n')){
    const i=buffer.indexOf('\n'),row=JSON.parse(buffer.slice(0,i));buffer=buffer.slice(i+1);
    assert.ok(['hello','terminal.observe'].includes(row.method));
    if(row.method==='hello')socket.write(JSON.stringify({id:1,result:{provides:['ability/vqro.terminal-observation@1'],observation:{verified:true,resource:'r-native',provider:'fake',
      terminal_incarnation:'inc-1',context_id:'ctx-1',epoch:'e1'}}})+'\n');
    else{assert.equal(row.params.stream,'agent-session');packets.push(row.params.payload);socket.write(JSON.stringify({id:row.id,result:{outcome:'observed',seq:packets.length}})+'\n');waiting?.();}
  }});
});
await new Promise(resolve=>server.listen(endpoint,resolve));
async function expect(count, action){
  let timer;
  const promise=new Promise((resolve,reject)=>{
    waiting=()=>{if(packets.length>=count){clearTimeout(timer);resolve();}};
    timer=setTimeout(()=>reject(Error(`expected ${count} observations, saw ${packets.length}`)),1000);
  });
  try{await action();await promise;await new Promise(resolve=>setTimeout(resolve,15));}
  finally{clearTimeout(timer);waiting=undefined;}
}
function runnerFor(manager){
  const handlers=new Map();
  createObserver(profile)({on:(event,fn)=>{const list=handlers.get(event)??[];list.push(fn);handlers.set(event,list);}});
  for(const event of ['session_start','session_shutdown'])handlers.get(event).push((nativeEvent,ctx)=>{
    nativeEvents.push({event:nativeEvent.type,reason:nativeEvent.reason,id:ctx.sessionManager.getSessionId(),
      file:ctx.sessionManager.getSessionFile(),previous:nativeEvent.previousSessionFile});
  });
  const extension={path:'private-observer',resolvedPath:'private-observer',handlers,messageRenderers:new Map()};
  const runner=new ExtensionRunner([extension],{invalidate(){},flagValues:new Map(),getThinkingLevel:()=> 'off'},root,manager,{});
  runner.onError(error=>errors.push(error));
  return runner;
}
const assistant={role:'assistant',content:[{type:'text',text:'private synthetic saved fixture'}],api:'openai-completions',
  provider:'fixture',model:'fixture',usage:{input:0,output:0,cacheRead:0,cacheWrite:0,totalTokens:0,
  cost:{input:0,output:0,cacheRead:0,cacheWrite:0,total:0}},stopReason:'stop',timestamp:0};
async function factory(options){
  const manager=options.sessionManager;
  if(!fs.existsSync(manager.getSessionFile()))manager.appendMessage(assistant);
  const runner=runnerFor(manager);
  const session={sessionManager:manager,extensionRunner:runner,get sessionFile(){return manager.getSessionFile();},
    abort:async()=>{},dispose(){this.extensionRunner.invalidate();}};
  await runner.emit(options.sessionStartEvent??{type:'session_start',reason:'startup'});
  return{session,services:{cwd:root,agentDir:path.join(root,profileName+'-config'),
    modelRuntime:{settleCredentialWrites:async()=>{}}},diagnostics:[]};
}
try{
  let runtime;
  const manager=SessionManager.create(root,path.join(root,'sessions'));
  const originalId=manager.getSessionId(),originalFile=manager.getSessionFile();
  await expect(1,async()=>{runtime=await createAgentSessionRuntime(factory,{cwd:root,sessionManager:manager});});
  assert.equal(packets[0].session.id,originalId);assert.equal(packets[0].session.file,originalFile);
  await expect(3,()=>runtime.newSession());
  assert.notEqual(runtime.session.sessionManager.getSessionId(),originalId);
  assert.equal(packets.find(p=>p.event==='start'&&p.source==='new').previous.file,originalFile);
  await expect(5,()=>runtime.switchSession(originalFile));
  assert.equal(runtime.session.sessionManager.getSessionId(),originalId,'native exact resume retains its id');
  const forkEntry=runtime.session.sessionManager.appendMessage({role:'user',content:'private synthetic fork',timestamp:0});
  await expect(7,()=>runtime.fork(forkEntry));
  assert.notEqual(runtime.session.sessionManager.getSessionId(),originalId);
  const current=runtime.session;
  const fake={_extensionRunner:current.extensionRunner,_extensionUIContext:{},_pendingToolNames:new Set(),_usesDefaultTools:false,
    settingsManager:{reload:async()=>{}},syncQueueModesFromSettings(){},_resourceLoader:{reload:async()=>{}},
    getActiveToolNames:()=>[],extendResourcesFromExtensions:async()=>{},
    _buildRuntime(){current.extensionRunner=runnerFor(current.sessionManager);this._extensionRunner=current.extensionRunner;
      // MCP discovery itself is unrelated to this lifecycle qualification.
      this._extensionRunner.reportUnhandledMcpServers=()=>{};}};
  await expect(9,()=>AgentSession.prototype.reload.call(fake));
  await expect(10,()=>runtime.dispose());
  assert.equal(errors.length,0,JSON.stringify(errors));
  assert.deepEqual(nativeEvents.map(e=>[e.event,e.reason]),[
    ['session_start','startup'],['session_shutdown','new'],['session_start','new'],
    ['session_shutdown','resume'],['session_start','resume'],['session_shutdown','fork'],['session_start','fork'],
    ['session_shutdown','reload'],['session_start','reload'],['session_shutdown','quit']]);
  for(const event of nativeEvents){
    const packet=packets.find(p=>p.session?.id===event.id&&p.source===event.reason&&
      p.event===(event.event==='session_start'?'start':event.reason==='quit'?'end':'transition'));
    assert.ok(packet,JSON.stringify(event));assert.equal(packet.session.cwd,root);assert.equal(packet.profile,profile.profile);
    assert.equal(packet.root,'native-root');assert.equal(packet.native_mode,'print','actual native runner default, not profile inference');if(event.previous)assert.equal(packet.previous.file,event.previous);
  }
  const sources=['dist/core/extensions/types.d.ts','dist/core/extensions/runner.js','dist/core/agent-session-runtime.js','dist/core/agent-session.js'];
  const hashes=Object.fromEntries(sources.map(name=>[name,createHash('sha256').update(fs.readFileSync(path.join(packageRoot,name))).digest('hex')]));
  const observerSha=createHash('sha256').update(fs.readFileSync(new URL('../extensions/vqro-session.ts',import.meta.url))).digest('hex');
  const platform=process.platform==='darwin'?'macos':process.platform;
  console.log(JSON.stringify({profile:profileName,version:metadata.version,platform,passed:true,lifecycle_qualified:false,
    native_execution:'fixture-only',observer_sha256:observerSha,observer_load_ms:observerLoadMs,
    qualification:'native SDK lifecycle/ExtensionRunner with private SessionManager and inert model factory; not CLI/model/login',
    events:nativeEvents.map(e=>[e.event,e.reason]),packets:packets.length,sources:hashes}));
}finally{
  for(const socket of sockets)socket.destroy();await new Promise(resolve=>server.close(resolve));fs.rmSync(root,{recursive:true});
}
