// Opt-in real Pi/Pi1 RPC startup and lifecycle control. Private HOME/config/cwd; NO prompt/model/login.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import net from 'node:net';
import path from 'node:path';
import os from 'node:os';
import {spawn} from 'node:child_process';
import {fileURLToPath,pathToFileURL} from 'node:url';
import {performance} from 'node:perf_hooks';
import {createHash} from 'node:crypto';
const [packageRoot,profileName]=process.argv.slice(2);
assert.ok(packageRoot&&['pi','pi1'].includes(profileName));
const version=JSON.parse(fs.readFileSync(path.join(packageRoot,'package.json'),'utf8')).version;
assert.equal(version,profileName==='pi'?'0.87.0':'1.5.2');
const root=fs.mkdtempSync(path.join(os.tmpdir(),'vqc-'));
const home=path.join(root,'home'),cwd=path.join(root,'cwd'),config=path.join(home,'.pi',profileName==='pi'?'agent':'agent1');
fs.mkdirSync(path.join(config,'extensions'),{recursive:true});fs.mkdirSync(cwd);
const marker=path.join(root,'activation.json'),endpoint=path.join(root,'s');
const profile={profile:profileName+'-private-cli',profile_revision:1,activation_path:marker};
fs.writeFileSync(marker,JSON.stringify({v:1,id:profile.profile,revision:1,family:'pi',integration:'identity-only',
  installed_asset_revision:'fixture',enabled:true}),{mode:0o600});
const source=fileURLToPath(new URL('../extensions/vqro-session.ts',import.meta.url));
const template=fs.readFileSync(source,'utf8'),sentinel='/* VQRO_SESSION_PROFILE */ null';
assert.equal(template.split(sentinel).length,2);
fs.writeFileSync(path.join(config,'extensions','vqro-session.ts'),template.replace(sentinel,JSON.stringify(profile)),{mode:0o600});
let packets=[],sockets=new Set(),notify;
const server=net.createServer(socket=>{
  sockets.add(socket);socket.on('close',()=>sockets.delete(socket));socket.on('error',()=>{});let buffer='';
  socket.on('data',chunk=>{buffer+=chunk;while(buffer.includes('\n')){
    const i=buffer.indexOf('\n'),row=JSON.parse(buffer.slice(0,i));buffer=buffer.slice(i+1);
    if(row.method==='hello')socket.write(JSON.stringify({id:1,result:{provides:['ability/vqro.terminal-observation@1'],observation:{verified:true,resource:'r-cli',provider:'fake',
      terminal_incarnation:'inc-1',context_id:'ctx-1',epoch:'e1'}}})+'\n');
    else{assert.equal(row.method,'terminal.observe');assert.equal(row.params.stream,'agent-session');packets.push(row.params.payload);
      socket.write(JSON.stringify({id:row.id,result:{outcome:'observed',seq:packets.length}})+'\n');notify?.();}
  }});
});
await new Promise(resolve=>server.listen(endpoint,resolve));
const environment={HOME:home,PATH:process.env.PATH,NODE_NO_WARNINGS:'1',PI_OFFLINE:'1',PI_CODING_AGENT_DIR:config,
  VQRO_SOCKET:endpoint,VQRO_OBSERVATION_CONTEXT:'private-cli-fixture'};
const {SessionManager}=await import(pathToFileURL(path.join(packageRoot,'dist/core/session-manager.js')));
const fixture=SessionManager.create(cwd,path.join(root,'fixture-sessions'));
const forkEntry=fixture.appendMessage({role:'user',content:'private synthetic fork control',timestamp:0});
fixture.appendMessage({role:'assistant',content:[{type:'text',text:'private synthetic saved fixture'}],api:'openai-completions',
  provider:'fixture',model:'fixture',usage:{input:0,output:0,cacheRead:0,cacheWrite:0,totalTokens:0,
  cost:{input:0,output:0,cacheRead:0,cacheWrite:0,total:0}},stopReason:'stop',timestamp:0});
const fixtureFile=fixture.getSessionFile();
const audit=path.join(root,'unexpected-model-turn');
fs.writeFileSync(path.join(config,'extensions','qualification-control.ts'),
  'import fs from "node:fs"; export default function(pi) {'+
  'pi.on("before_agent_start",()=>{fs.writeFileSync('+JSON.stringify(audit)+',"unexpected");});'+
  'pi.registerCommand("vqro-qualification-reload",{description:"private native control",handler:async(_args,ctx)=>{await ctx.reload();}});}',{mode:0o600});
const began=performance.now();
const child=spawn(process.execPath,[path.join(packageRoot,'dist','bundle','cli.js'),'--mode','rpc','--offline','--no-tools','--session',fixtureFile],
  {cwd,env:environment,stdio:['pipe','pipe','pipe']});
let stdout='',stderr='',responses=new Map(),responseNotify;
child.stdout.on('data',chunk=>{stdout+=chunk;while(stdout.includes('\n')){
  const i=stdout.indexOf('\n'),line=stdout.slice(0,i);stdout=stdout.slice(i+1);
  try{const row=JSON.parse(line);if(row.type==='response'){responses.set(row.id,row);responseNotify?.();}}catch{}
}});
child.stderr.on('data',chunk=>{stderr+=chunk;});
const exit=new Promise((resolve,reject)=>{child.once('error',reject);child.once('exit',(code,signal)=>resolve({code,signal}));});
async function until(predicate, subscribe){
  if(predicate())return;
  let timer;
  const promise=new Promise((resolve,reject)=>{
    subscribe(()=>{if(predicate()){clearTimeout(timer);resolve();}});
    timer=setTimeout(()=>reject(Error('private native CLI control timeout: '+stderr)),10000);
  });
  try{await promise;}finally{clearTimeout(timer);subscribe(undefined);}
}
async function command(id,type,args={}){
  await new Promise(resolve=>setTimeout(resolve,20)); // healthy idle/ACKed socket, not a runtime shutdown wait
  child.stdin.write(JSON.stringify({id,type,...args})+'\n');
  await until(()=>responses.has(id),fn=>{responseNotify=fn;});
  const response=responses.get(id);assert.equal(response.success,true,JSON.stringify(response));return response.data;
}
try{
  await until(()=>packets.some(p=>p.event==='start'&&p.source==='startup'),fn=>{notify=fn;});
  const startupMs=performance.now()-began;
  const first=packets.find(p=>p.event==='start'&&p.source==='startup');
  const state=await command('state','get_state');assert.equal(state.isStreaming,false);
  assert.equal(first.profile,profile.profile);assert.equal(first.session.cwd,cwd);assert.equal(first.session.id,state.sessionId);
  await command('new','new_session');
  await until(()=>packets.some(p=>p.event==='start'&&p.source==='new'),fn=>{notify=fn;});
  const next=packets.find(p=>p.event==='start'&&p.source==='new');assert.notEqual(next.session.id,first.session.id);
  assert.equal(next.previous.file,first.session.file);
  const after=await command('after','get_state');assert.equal(after.isStreaming,false);
  await command('resume','switch_session',{sessionPath:fixtureFile});
  await until(()=>packets.some(p=>p.event==='start'&&p.source==='resume'),fn=>{notify=fn;});
  const resumed=packets.find(p=>p.event==='start'&&p.source==='resume');assert.equal(resumed.session.id,first.session.id);
  await command('fork','fork',{entryId:forkEntry});
  await until(()=>packets.some(p=>p.event==='start'&&p.source==='fork'),fn=>{notify=fn;});
  const forked=packets.find(p=>p.event==='start'&&p.source==='fork');assert.notEqual(forked.session.id,first.session.id);
  // Native extension command transport only; before_agent_start audit must remain absent.
  await command('reload','prompt',{message:'/vqro-qualification-reload'});
  await until(()=>packets.some(p=>p.event==='start'&&p.source==='reload'),fn=>{notify=fn;});
  const reloaded=packets.find(p=>p.event==='start'&&p.source==='reload');assert.equal(reloaded.session.id,forked.session.id);
  const finalState=await command('final-state','get_state');assert.equal(finalState.isStreaming,false);
  assert.ok(!fs.existsSync(audit),'native reload control must not enter a model turn');
  await new Promise(resolve=>setTimeout(resolve,20));
  child.stdin.end();
  let exitTimer;
  let ended;
  try{ended=await Promise.race([exit,new Promise((_,reject)=>{exitTimer=setTimeout(()=>reject(Error('native quit timeout')),5000);})]);}
  finally{clearTimeout(exitTimer);}
  assert.equal(ended.code,0,stderr);
  await new Promise(resolve=>setTimeout(resolve,25));
  const quit=packets.some(p=>p.event==='end'&&p.source==='quit'&&p.session?.id===reloaded.session.id);
  const transitions=['new','resume','fork','reload'].every(reason=>packets.some(p=>p.event==='transition'&&p.source===reason));
  for(const [reason,identity] of [['new',first.session.id],['resume',next.session.id],['fork',resumed.session.id],['reload',forked.session.id]]){
    assert.equal(packets.find(p=>p.event==='transition'&&p.source===reason)?.session.id,identity);
  }
  assert.equal(resumed.previous.file,next.session.file);assert.equal(forked.previous.file,resumed.session.file);
  assert.equal(reloaded.previous,undefined,'reload alone is not continuity evidence');
  assert.ok(!JSON.stringify(packets).includes('private synthetic'),'observer must never publish fixture conversation content');
  assert.ok(packets.every(packet=>packet.native_mode==='rpc'),'actual RPC callback mode, not expected profile mode');
  const observerSha=createHash('sha256').update(template).digest('hex');
  const platform=process.platform==='darwin'?'macos':process.platform;
  const lifecycleQualified=['linux','macos'].includes(platform)&&quit&&transitions;
  console.log(JSON.stringify({profile:profileName,version,platform,native_mode:'rpc',lifecycle_qualified:lifecycleQualified,
    native_execution:'private-native',observer_sha256:observerSha,real_cli:true,private_config:true,idle_without_model_turn:true,
    native_reload_control:true,startup_ms:startupMs,autoload_and_new_passed:true,exact_resume_and_fork_passed:true,
    all_transitions_delivered:transitions,quit_end_delivered:quit,qualified:lifecycleQualified,
    gap:quit&&transitions?null:'native lifecycle publication missing; start-only/end not qualified',
    packets:packets.map(p=>({event:p.event,source:p.source,profile:p.profile,root:p.root,native_mode:p.native_mode}))}));
}finally{
  if(child.exitCode===null&&!child.killed)child.kill('SIGKILL');
  for(const socket of sockets)socket.destroy();await new Promise(resolve=>server.close(resolve));
  fs.rmSync(root,{recursive:true});
}
