// Private Unix-stream peer only. NOT a native Pi, real core, profile, model or authority qualification.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import {performance} from 'node:perf_hooks';
import {PiMetadataWire} from '../integrations/pi/vqro-plugin-metadata.ts';
const root=fs.mkdtempSync(path.join(os.tmpdir(),'vqp-')),endpoint=path.join(root,'s');
const context={endpoint,proof:'fixture-observation-proof'};
const base={v:1,profile:'pi-test',profile_revision:3,family:'pi',native_mode:'tui',native_version:'0.87.0',session:{id:'native-id'},root:'native-root'};
const identity=(event='start')=>({stream:'agent-session',payload:{...base,event,source:event==='end'?'quit':'startup',writer:{id:'identity',seq:event==='end'?2:1,ordering:'unreported'}}});
const state=()=>({stream:'agent-state',payload:{...base,event:'agent_start',state:'running',coverage:'partial',writer:{id:'state',seq:1,ordering:'unreported'}}});
const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function until(predicate,what) {const end=performance.now()+1200;while(!predicate()){if(performance.now()>end)throw Error('missing '+what);await delay(3);}}
const peers=new Set(),wires=new Set(),timers=new Set(),records=[];let connections=0,mode={};
const later=(fn,ms)=>{const timer=setTimeout(()=>{timers.delete(timer);fn();},ms);timer.unref();timers.add(timer);};
const server=net.createServer(socket=>{
 const id=++connections;peers.add(socket);socket.on('close',()=>peers.delete(socket));socket.on('error',()=>{});
 let buffer='';const behaviour={...mode};
 const reply=row=>{if(!socket.destroyed)socket.write(JSON.stringify(row)+'\n');};
 socket.on('data',chunk=>{
  buffer+=chunk.toString();let n;
  while((n=buffer.indexOf('\n'))>=0){
   const row=JSON.parse(buffer.slice(0,n));buffer=buffer.slice(n+1);records.push({id,row});
   if(row.method==='hello'){
    assert.deepEqual(Object.keys(row.params).sort(),['client','observation_context']);
    assert.equal(row.params.observation_context,context.proof);
    if(behaviour.hello==='silent')continue;
    if(behaviour.hello==='null'){socket.write('null\n');continue;}
    if(behaviour.hello==='oversized'){socket.write('x'.repeat(33000));continue;}
    const binding={verified:true,resource:'r-test',provider:'fake',terminal_incarnation:'inc-test',context_id:'ctx-test',epoch:'epoch-test'};
    const result=behaviour.hello==='old'?{}:behaviour.hello==='partial'?{provides:['ability/vqro.terminal-observation@1'],observation:{verified:true}}:
     {provides:['ability/vqro.terminal-observation@1'],observation:binding};
    const send=()=>reply({id:1,result});
    if(behaviour.helloDelay)later(send,behaviour.helloDelay);else send();
   }else if(row.method==='terminal.observe'){
    if(behaviour.noAck)continue;
    const result=behaviour.badAck?{outcome:'observed'}:{outcome:'observed',seq:1};
    const send=()=>reply({id:row.id,result});
    if(behaviour.ackDelay)later(send,behaviour.ackDelay);else send();
   }else assert.fail('unexpected authority-bearing RPC '+row.method);
  }
 });
});
await new Promise(resolve=>server.listen(endpoint,resolve));
const make=dependencies=>{const wire=new PiMetadataWire(dependencies);wires.add(wire);return wire;};
const count=(method,stream)=>records.filter(({row})=>row.method===method&&(!stream||row.params.stream===stream)).length;
try {
 // Invalid/inert inputs and already-expired work cause NO connector or timer effect.
 let calls=0;const inert=make({connect(){calls++;throw Error('unexpected connect');},now:()=>300});
 const oldTimer=globalThis.setTimeout;let timerCalls=0;
 globalThis.setTimeout=()=>{timerCalls++;throw Error('unexpected timer');};
 try {
  inert.publish([identity()],null,300);
  inert.publish([identity()],{endpoint:'',proof:'fixture'},300);
  inert.publish([identity()],context,0);
  inert.publish([{stream:'unknown',payload:{}}],context,300);
  inert.publish([{stream:'agent-state',payload:{loop:null}}],null,300);
 }finally{globalThis.setTimeout=oldTimer;}
 assert.equal(calls,0);assert.equal(timerCalls,0);

 // Positive full binding + publication ACK: identity FIRST, state uses only remaining original budget.
 mode={};const first=make(),begin=records.length;
 first.publish([state(),identity()],context,performance.now()); // ordering is defensive, not caller-dependent
 await until(()=>records.slice(begin).filter(({row})=>row.method==='terminal.observe').length===2,'two publications');
 await until(()=>first.retained!==undefined&&!first.state,'retained verified identity and finished state');
 assert.deepEqual(records.slice(begin).filter(({row})=>row.method==='terminal.observe').map(({row})=>row.params.stream),['agent-session','agent-state']);
 const helloBefore=count('hello'),connBefore=connections,timerBefore=globalThis.setTimeout;
 let shutdownTimers=0;globalThis.setTimeout=()=>{shutdownTimers++;throw Error('shutdown timer');};
 try{first.publish([identity('end')],context,performance.now(),true);}finally{globalThis.setTimeout=timerBefore;}
 await until(()=>records.some(({row})=>row.method==='terminal.observe'&&row.params.payload.event==='end'),'retained end');
 assert.equal(count('hello'),helloBefore);assert.equal(connections,connBefore);assert.equal(shutdownTimers,0);

 // Old/partial/malformed/oversized hello never gains a publication or fallback identity.
 for(const hello of ['old','partial','null','oversized']){
  mode={hello};const wire=make(),prior=count('terminal.observe');
  wire.publish([identity()],context,performance.now());
  await until(()=>!wire.identity,'hello refusal completion');
  assert.equal(count('terminal.observe'),prior);assert.equal(wire.retained,undefined);wire.close();
 }
 // Bad publication ACK cannot retain a shutdown channel or open a new one on shutdown.
 mode={badAck:true};const bad=make();bad.publish([identity()],context,performance.now());
 await until(()=>!bad.identity,'bad ACK completion');const badConnections=connections,badCount=count('terminal.observe');
 bad.publish([identity('end')],context,performance.now(),true);await delay(15);
 assert.equal(connections,badConnections);assert.equal(count('terminal.observe'),badCount);

 // State that arrives during an identity attempt cannot cancel it, nor create a state queue.
 mode={helloDelay:70};const busy=make(),busyBefore=count('terminal.observe');
 busy.publish([identity()],context,performance.now());
 busy.publish([state()],context,performance.now());
 await until(()=>busy.retained!==undefined,'busy identity ACK');
 assert.equal(count('terminal.observe'),busyBefore+1);assert.equal(busy.state,undefined);busy.close();

 // Pending state cancellation must preserve the SEPARATE retained identity socket/end path.
 mode={};const preempt=make();preempt.publish([identity()],context,performance.now());
 await until(()=>preempt.retained!==undefined,'preemption identity setup');
 const retainedSocket=preempt.retained.socket;
 mode={noAck:true};const statesBefore=count('terminal.observe','agent-state');
 preempt.publish([state()],context,performance.now());
 await until(()=>count('terminal.observe','agent-state')>statesBefore,'unACKed state');
 assert.ok(preempt.state);const endsBefore=records.filter(({row})=>row.method==='terminal.observe'&&row.params.payload.event==='end').length;
 preempt.publish([identity('end')],context,performance.now(),true);
 await until(()=>records.filter(({row})=>row.method==='terminal.observe'&&row.params.payload.event==='end').length>endsBefore,'preempted retained end');
 assert.equal(preempt.state,undefined);assert.equal(retainedSocket.writableEnded,true);

 // No state reconnect/retry after identity failure; no new 200ms budget for a late second packet.
 mode={hello:'silent'};const silent=make(),silentBefore=count('hello');
 silent.publish([identity(),state()],context,performance.now());
 await until(()=>!silent.identity,'silent bounded attempt');assert.equal(count('hello'),silentBefore+1);assert.equal(silent.state,undefined);
 mode={ackDelay:130};let fakeNow=0;const budget=make({now:()=>fakeNow}),budgetBefore=count('terminal.observe','agent-session');
 budget.publish([identity(),state()],context,0);
 await until(()=>count('terminal.observe','agent-session')>budgetBefore,'identity before late ACK');fakeNow=201;
 await until(()=>!budget.identity,'expired common deadline');assert.equal(budget.state,undefined);assert.equal(budget.retained,undefined);

 // Successful late identity ACK gives state TEN remaining milliseconds, never a fresh200ms timer.
 mode={ackDelay:30};let remainingNow=0;const times=[],realTimer=globalThis.setTimeout;
 const remaining=make({now:()=>remainingNow}),remainingBefore=count('terminal.observe','agent-session');
 globalThis.setTimeout=(fn,ms,...args)=>{const timer=realTimer(fn,ms,...args);if(ms===200||ms===10)times.push({ms,timer});return timer;};
 try {
  remaining.publish([identity(),state()],context,0);
  await until(()=>count('terminal.observe','agent-session')>remainingBefore,'late good identity');
  remainingNow=190;mode={hello:'silent'};
  await until(()=>remaining.retained!==undefined&&!remaining.state,'remaining-only state timeout');
 }finally{globalThis.setTimeout=realTimer;}
 assert.deepEqual(times.map(({ms})=>ms),[200,10]);
 assert.ok(times.every(({timer})=>!timer.hasRef()));assert.ok(remaining.retained);remaining.close();

 // A synchronous failed connector must clear the identity slot, not block later independent state.
 mode={};let attempts=0,unrefs=0;
 const broken=make({connect(selected){
  if(++attempts===1)throw Error('fixture synchronous failure');
  const socket=net.createConnection(selected),unref=socket.unref.bind(socket);
  socket.unref=()=>{unrefs++;return unref();};return socket;
 }});
 broken.publish([identity()],context,performance.now());assert.equal(broken.identity,undefined);
 const brokenBefore=count('terminal.observe','agent-state');broken.publish([state()],context,performance.now());
 await until(()=>count('terminal.observe','agent-state')>brokenBefore&&!broken.state,'state after sync failure');
 assert.equal(attempts,2);assert.equal(unrefs,1);broken.close();

 // A below-high-water pending write is discarded without emitting an end, even on retained channel.
 mode={};const pending=make();pending.publish([identity()],context,performance.now());
 await until(()=>pending.retained!==undefined,'pending write setup');
 const queuedSocket=pending.retained.socket,priorEnd=records.filter(({row})=>row.method==='terminal.observe'&&row.params.payload.event==='end').length;
 Object.defineProperty(queuedSocket,'writableLength',{get:()=>1,configurable:true});
 pending.publish([identity('end')],context,performance.now(),true);await delay(15);
 assert.ok(queuedSocket.destroyed);assert.equal(records.filter(({row})=>row.method==='terminal.observe'&&row.params.payload.event==='end').length,priorEnd);
 // A changed proof cannot reuse the retained channel or trigger a new shutdown hello.
 mode={};const changed=make();changed.publish([identity()],context,performance.now());
 await until(()=>changed.retained!==undefined,'context change setup');
 const changedConnections=connections,changedCount=count('terminal.observe');
 changed.publish([identity('end')],{...context,proof:'different-proof'},performance.now(),true);await delay(15);
 assert.equal(connections,changedConnections);assert.equal(count('terminal.observe'),changedCount);
 assert.equal(changed.retained,undefined);
 assert.ok(records.every(({row})=>['hello','terminal.observe'].includes(row.method)));
 console.log('PASS private Pi metadata wire controls (NOT native/core/runtime qualification)');
} finally {
 for(const wire of wires)wire.close();for(const timer of timers)clearTimeout(timer);
 for(const socket of peers)socket.destroy();await new Promise(resolve=>server.close(resolve));
 fs.rmSync(root,{recursive:true,force:true});
}
