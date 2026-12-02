// Public native API fakes + a private wire peer. No Pi/model/profile/login process.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import {performance} from 'node:perf_hooks';
import {createObserver, nativePayload} from '../extensions/vqro-session.ts';

const root = fs.mkdtempSync(path.join(os.tmpdir(), 'vqo-'));
const endpoint = path.join(root, 's');
const marker = path.join(root, 'activation.json');
const profile = {profile:'pi-test', profile_revision:3, activation_path:marker};
const activation = {v:1,id:profile.profile,revision:3,family:'pi',enabled:true,integration:'identity-only',installed_asset_revision:'fixture'};
const context = (id='native-1', file='/native/session-1.jsonl') => ({mode:'tui',cwd:'/native/project',
  sessionManager:{getSessionId:()=>id,getSessionFile:()=>file},
  prompt:'NEVER REPORT PROMPT', messages:['NEVER REPORT TRANSCRIPT']});
const writeMarker = value => {fs.writeFileSync(marker,JSON.stringify(value),{mode:0o600});fs.chmodSync(marker,0o600);};
const handlers = (selected=profile) => {const map=new Map();createObserver(selected)({on:(event,fn)=>map.set(event,fn)});return map;};
const delay = ms => new Promise(resolve=>setTimeout(resolve,ms));
const env = () => {
  for (const key of ['VQRO_AGENT','VQRO_TIER1_LAUNCH','VQRO_TIER1_ARTIFACTS','VQRO_PRINCIPAL','VQRO_EXTENSION_TOKEN']) delete process.env[key];
  process.env.VQRO_SOCKET=endpoint;process.env.VQRO_OBSERVATION_CONTEXT='opaque-test-proof';
};
let mode='bound', calls=[], sockets=new Set(), arrivals=[];
const server=net.createServer(socket=>{
  sockets.add(socket);socket.on('close',()=>sockets.delete(socket));socket.on('error',()=>{});
  let buffer='';
  socket.on('data',chunk=>{
    buffer+=chunk;
    while(buffer.includes('\n')){
      const i=buffer.indexOf('\n'),request=JSON.parse(buffer.slice(0,i));buffer=buffer.slice(i+1);calls.push(request);
      if(request.method==='hello'){
        if(mode==='silent')continue;
        if(mode==='oversized'){socket.write('x'.repeat(40000));continue;}
        if(mode==='refuse'){socket.write(JSON.stringify({id:1,error:{message:'refused'}})+'\n');continue;}
        const binding={verified:true,resource:'r-observer',provider:'fake',terminal_incarnation:'inc-1',context_id:'ctx-1',epoch:'e1'};
        const provides=['ability/vqro.terminal-observation@1'];
        const result=mode==='old'?{}:mode==='partial'?{provides,observation:{verified:true}}:
          {provides:mode==='no-ability'?[]:provides,observation:{...binding,...(mode==='unverified'?{verified:false}:{})}};
        socket.write(JSON.stringify({id:1,result})+'\n');
      }else if(request.method==='terminal.observe'){
        const waiter=arrivals.shift();waiter?.(request.params.payload);
        socket.write(JSON.stringify({id:request.id,result:mode==='bad-pub-ack'?{outcome:'observed'}:{outcome:'observed',seq:1}})+'\n');
      }else throw Error('unexpected authority-bearing RPC: '+request.method);
    }
  });
});
await new Promise(resolve=>server.listen(endpoint,resolve));
const next = () => new Promise((resolve,reject)=>{
  const timer=setTimeout(()=>reject(Error('missing observation')),1000);
  arrivals.push(payload=>{clearTimeout(timer);resolve(payload);});
});
try{
  // Inertness is checked before marker IO, context access, timers and networking.
  const originalOpen=fs.open,originalTimeout=globalThis.setTimeout,originalConnect=net.createConnection;
  let extra=0;
  fs.open=()=>{extra++;throw Error('unexpected marker read');};
  globalThis.setTimeout=()=>{extra++;throw Error('unexpected timer');};
  net.createConnection=()=>{extra++;throw Error('unexpected network');};
  const poison=new Proxy({}, {get(){throw Error('unexpected native/context access');}});
  try{
    for(const missing of ['VQRO_SOCKET','VQRO_OBSERVATION_CONTEXT']){
      env();delete process.env[missing];const h=handlers();h.get('session_start')({},poison);h.get('session_shutdown')({},poison);
    }
    for(const full of ['VQRO_AGENT','VQRO_TIER1_LAUNCH']){
      env();process.env[full]='full-launch';handlers().get('session_start')({},poison);
    }
    assert.equal(extra,0);
  }finally{fs.open=originalOpen;globalThis.setTimeout=originalTimeout;net.createConnection=originalConnect;}

  env();writeMarker({...activation,installed_asset_revision:'a'.repeat(192)});
  process.env.VQRO_PRINCIPAL='NEVER INHERIT IDENTITY';process.env.VQRO_EXTENSION_TOKEN='NEVER INHERIT TOKEN';
  const h=handlers();let received=next();const started=performance.now();
  assert.equal(h.get('session_start')({reason:'startup',prompt:'NEVER'},context()),undefined);
  assert.ok(performance.now()-started<25,'native callback does not await marker/network');
  let payload=await received;await delay(15); // let the start publication ACK establish the idle verified socket
  assert.deepEqual(payload.session,{id:'native-1',cwd:'/native/project',file:'/native/session-1.jsonl'});
  assert.equal(payload.profile,'pi-test');assert.equal(payload.profile_revision,3);assert.equal(payload.family,'pi');
  assert.equal(payload.event,'start');assert.equal(payload.source,'startup');assert.equal(payload.root,'native-root');
  assert.equal(payload.native_mode,'tui');
  assert.deepEqual(Object.keys(payload).sort(),['event','family','native_mode','profile','profile_revision','root','session','source','v','writer'].sort());
  assert.deepEqual(calls[0].params,{client:'vqro-session-pi',observation_context:'opaque-test-proof'});
  assert.equal(calls[1].method,'terminal.observe');assert.equal(calls[1].params.v,1);assert.equal(calls[1].params.stream,'agent-session');
  const writer=payload.writer.id;assert.equal(payload.writer.seq,1);
  writeMarker({...activation,installed_asset_revision:'a'.repeat(192)}); // frozen ABI permits up to256 bytes
  const beforeShutdown=calls.length;
  const savedTimeout=globalThis.setTimeout;
  globalThis.setTimeout=()=>{throw Error('shutdown must not create a timer');};
  received=undefined;
  let shutdownPacket;
  try{
    arrivals.push(value=>{shutdownPacket=value;});
    assert.equal(h.get('session_shutdown')({reason:'reload',targetSessionFile:'/native/next'},context()),undefined);
  }finally{globalThis.setTimeout=savedTimeout;}
  await delay(20);payload=shutdownPacket;
  assert.ok(payload);assert.equal(calls.length,beforeShutdown+1,'shutdown reuses verified socket, no hello/retry');
  assert.equal(payload.event,'transition');assert.equal(payload.source,'reload');assert.equal(payload.writer.id,writer);assert.equal(payload.writer.seq,2);
  received=next();h.get('session_start')({reason:'resume',previousSessionFile:'/native/session-1.jsonl'},context('native-2','/native/session-2.jsonl'));
  payload=await received;await delay(15);assert.deepEqual(payload.previous,{file:'/native/session-1.jsonl'});assert.equal(payload.session.id,'native-2');
  received=next();h.get('session_shutdown')({reason:'quit'},context('native-2','/native/session-2.jsonl'));payload=await received;
  assert.equal(payload.event,'end');assert.equal(payload.source,'quit');
  assert.ok(!JSON.stringify(calls).includes('NEVER'),'no prompt, transcript or inherited credential leaked');
  writeMarker(activation);

  // ALL activation/revocation authority is consumer-side. No marker/file work even on start.
  fs.unlinkSync(marker);
  const originals=new Map();let fileCalls=0;
  const noFiles=handlers({...profile,get activation_path(){throw Error('legacy marker path must not be read');}});
  received=next();
  for(const [name,method] of Object.entries(fs))if(typeof method==='function'){
    originals.set(name,method);fs[name]=()=>{fileCalls++;throw Error('observer filesystem operation');};
  }
  try{
    noFiles.get('session_start')({reason:'startup'},context());await received;await delay(15);
    noFiles.get('session_shutdown')({reason:'quit'},context());await delay(15);
  }finally{for(const [name,method] of originals)fs[name]=method;}
  assert.equal(fileCalls,0,'no sync or async filesystem operation at ANY callback');
  writeMarker(activation);

  for(const response of ['old','partial','unverified','no-ability','refuse','oversized','silent']){
    mode=response;calls=[];const cb=handlers().get('session_start');cb({reason:'startup'},context());await delay(260);
    assert.deepEqual(calls.map(c=>c.method),['hello'],'no unverified publication or reconnect after '+response);
    assert.equal(sockets.size,0,'bounded attempt/socket cleanup: '+response);
  }
  mode='bad-pub-ack';calls=[];
  const partial=handlers();received=next();partial.get('session_start')({reason:'startup'},context());await received;await delay(20);
  const partialCount=calls.length;partial.get('session_shutdown')({reason:'quit'},context());await delay(25);
  assert.equal(calls.length,partialCount,'partial publication ACK cannot supply a retained shutdown socket');
  assert.equal(sockets.size,0);
  mode='bound';calls=[];
  // Shutdown may only use a healthy, already verified socket. Never reconnect/queue/retry.
  for(const failure of ['dead','backpressure','write-false','write-pending','revoked','no-fs']){
    const connect=net.createConnection;let client;let connections=0;
    net.createConnection=(...args)=>{connections++;client=connect(...args);return client;};
    try{
      writeMarker(activation);const candidate=handlers();received=next();
      candidate.get('session_start')({reason:'startup'},context());await received;await delay(15);
      if(failure==='dead'){client.destroy();await delay(10);}
      if(failure==='backpressure')Object.defineProperty(client,'writableLength',{get:()=>1});
      let attempted=0;
      let ends=0;
      if(failure==='write-false'||failure==='write-pending'){
        const write=client.write.bind(client);
        client.end=()=>{ends++;return client;};
        client.write=(data,...args)=>{
          if(JSON.parse(data).id===3){
            attempted++;
            if(failure==='write-pending')Object.defineProperty(client,'writableLength',{get:()=>1});
            return failure==='write-pending';
          }
          return write(data,...args);
        };
      }
      if(failure==='revoked')writeMarker({...activation,enabled:false});
      const prior=calls.length,originalFs=new Map();let fsCalls=0;
      if(failure==='no-fs')for(const [name,method] of Object.entries(fs))if(typeof method==='function'){
        originalFs.set(name,method);fs[name]=()=>{fsCalls++;throw Error('shutdown filesystem operation');};
      }
      try{candidate.get('session_shutdown')({reason:'quit'},context());}
      finally{for(const [name,method] of originalFs)fs[name]=method;}
      await delay(30);
      assert.equal(fsCalls,0,'no sync OR async filesystem operation on shutdown');
      assert.equal(connections,1,'shutdown cannot reconnect for '+failure);
      assert.equal(calls.length,prior+(['revoked','no-fs'].includes(failure)?1:0),
        'unavailable socket is a gap; revocation is enforced by consumer records, not shutdown IO');
      if(failure==='write-false'||failure==='write-pending'){
        assert.equal(attempted,1,'one best-effort write, no retry');assert.equal(ends,0,'never wait on pending write');
      }
    }finally{net.createConnection=connect;client?.destroy();}
  }
  writeMarker(activation);mode='silent';calls=[];
  const pending=handlers();pending.get('session_start')({reason:'startup'},context());await delay(25);
  pending.get('session_shutdown')({reason:'quit'},context());await delay(230);
  assert.deepEqual(calls.map(c=>c.method),['hello'],'shutdown cancels pending unverified start, no new attempt');
  assert.equal(sockets.size,0);
  mode='bound';calls=[];
  const one=handlers(),two=handlers();received=next();one.get('session_start')({reason:'startup'},context('root-a','/native/a'));const a=await received;await delay(15);
  received=next();two.get('session_start')({reason:'startup'},context('root-b','/native/b'));const b=await received;await delay(15);
  assert.notEqual(a.writer.id,b.writer.id,'independent/nested native runtimes never overwrite emitter identity');
  assert.equal(a.session.id,'root-a');assert.equal(b.session.id,'root-b');

  const native=profile;
  for(const mode of ['tui','rpc','print']){
    assert.equal(nativePayload(native,'start',{reason:'startup'},{...context(),mode},{id:'w',seq:1}).native_mode,mode);
  }
  for(const mode of [undefined,null,'foreground','NEVER ECHO MODE']){
    const ctx={...context(),mode,hasUI:true,argv:['--mode','rpc']};
    const fact=nativePayload(native,'start',{reason:'startup'},ctx,{id:'w',seq:1});
    assert.equal(fact.native_mode,'unknown','never infer mode from hasUI, profile or argv');
    assert.ok(!JSON.stringify(fact).includes('NEVER'));
  }
  const badMode={...context(),get mode(){throw Error('NEVER ECHO MODE ERROR');}};
  assert.equal(nativePayload(native,'start',{reason:'startup'},badMode,{id:'w',seq:1}).native_mode,'unknown');
  assert.equal(nativePayload(native,'start',{reason:'unsupported'},{...context(),mode:'rpc'},{id:'w',seq:1}).native_mode,'rpc');
  const ephemeral={cwd:'/native/project',sessionManager:{getSessionId:()=> 'ephemeral',getSessionFile:()=>undefined}};
  assert.equal(nativePayload(native,'start',{reason:'new',previousSessionFile:'/previous'},ephemeral,{id:'w',seq:1}).session.file,undefined);
  assert.equal(nativePayload(native,'shutdown',{reason:'unsupported'},context(),{id:'w',seq:2}).event,'unknown');
  assert.equal(nativePayload(native,'start',{reason:'reload',previousSessionFile:'/not-continuity'},context(),{id:'w',seq:3}).previous,undefined);
  assert.equal(nativePayload(native,'start',{},context(''),{id:'w',seq:4}).session,null);
  assert.equal(nativePayload(native,'start',{reason:'startup'},context(''),{id:'w',seq:5}).event,'unknown');
  for(const invalid of ['\u0085','\ud800'])assert.equal(nativePayload(native,'start',{reason:'startup'},context(invalid),{id:'w',seq:5}).event,'unknown');
  const broken={sessionManager:{getSessionId(){throw Error('NEVER REPORT ERROR');}}};
  assert.equal(nativePayload(native,'start',{reason:'startup'},broken,{id:'w',seq:6}).source,'invalid_native_payload');
  received=next();one.get('session_start')({reason:'startup'},broken);const bad=await received;
  assert.equal(bad.event,'unknown');assert.equal(bad.session,null);assert.equal(bad.root,'unknown');
  assert.equal(bad.source,'invalid_native_payload');assert.ok(!JSON.stringify(bad).includes('NEVER'));
  assert.equal(nativePayload(native,'start',{reason:'resume',previousSessionFile:'x'.repeat(4096)},
    {cwd:'x'.repeat(4096),sessionManager:{getSessionId:()=> 'x'.repeat(256),getSessionFile:()=> 'x'.repeat(4096)}},{id:'w',seq:1})?.session.id.length,256);
  assert.equal(nativePayload(native,'start',{reason:'resume',previousSessionFile:'\\'.repeat(4096)},
    {cwd:'\\'.repeat(4096),sessionManager:{getSessionId:()=> 'id',getSessionFile:()=> '\\'.repeat(4096)}},{id:'w',seq:1}).event,'unknown');
  console.log('PASS Pi identity observer: inertness, lifecycle, activation, verified-only transport, deadline and no authority/content');
}finally{
  for(const socket of sockets)socket.destroy();await new Promise(resolve=>server.close(resolve));fs.rmSync(root,{recursive:true});
}
