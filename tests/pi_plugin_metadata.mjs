// Pure in-process metadata planning; virtual public contexts only, no runtime/model/core/profile.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import net from 'node:net';
import childProcess from 'node:child_process';
import {PiMetadataScopes, boundedBatch} from '../integrations/pi/vqro-plugin-metadata.ts';
import {nativePayload} from '../extensions/vqro-session.ts';
const binding={v:1,kind:'package',profile:'pi-test',profile_revision:3,package_id:'vqro.pi',asset_revision:'fixture',selection:'installed'};
const both={identity_restore:true,state:true};
const scopes=()=>new PiMetadataScopes(binding,'identity-producer','state-producer');
const ctx=(id='native-id',idle=true)=>({mode:'tui',cwd:'/native/project',sessionManager:{getSessionId:()=>id,getSessionFile:()=>'/native/exact.jsonl'},isIdle:()=>idle});
const start={reason:'startup',prompt:'SECRET_PROMPT',messages:['SECRET_TRANSCRIPT']};
const poison=new Proxy({}, {get(){throw Error('SECRET_CONTEXT_GETTER');}});
const original=[];let effects=0;
for(const [object,key] of [[fs,'readFileSync'],[fs,'openSync'],[fs,'writeFileSync'],[fs,'appendFileSync'],
  [net,'createConnection'],[childProcess,'spawn'],[globalThis,'setTimeout']]) {
 const value=object[key];original.push(()=>object[key]=value);object[key]=()=>{effects++;throw Error('unexpected effect');};
}
try {
 assert.throws(()=>new PiMetadataScopes(binding,'same','same'),/invalid_metadata_scope/);
 assert.throws(()=>new PiMetadataScopes(binding,'bad\nSECRET','state'),/invalid_metadata_scope/);
 assert.throws(()=>new PiMetadataScopes(binding,'identity','x'.repeat(129)),/invalid_metadata_scope/);
 for(const actual of ['0.87.0','1.5.2']) {
  const versioned=new PiMetadataScopes(binding,'identity-producer','state-producer',actual);
  const plan=versioned.plan('session_start',start,ctx(),both);
  for(const row of plan)assert.equal(row.payload.native_version,actual); // exact native API value, not binding/version inference
 }
 for(const missing of [undefined,null,'','0.0.0','SECRET_VERSION\n',()=>{throw Error('must not probe');},'x'.repeat(129)]) {
  const unreported=new PiMetadataScopes({...binding,native_version:'SECRET_INSTALLED_VERSION'},'identity-producer','state-producer',missing);
  const plan=unreported.plan('session_start',start,ctx(),both);
  for(const row of plan)assert.equal(row.payload.native_version,null);
  assert.ok(!JSON.stringify(plan).includes('SECRET'));
 }
 const producer=scopes();
 for(let seq=1;seq<=20;seq++) {
  const plan=producer.plan('agent_start',poison,ctx(),both);
  assert.equal(plan.length,1);assert.equal(plan[0].stream,'agent-state');assert.equal(plan[0].payload.writer.seq,seq);
 }
 const first=producer.plan('session_start',start,ctx(),both);
 assert.deepEqual(first.map(row=>row.stream),['agent-session','agent-state']);
 assert.equal(first[0].payload.writer.seq,1);assert.equal(first[1].payload.writer.seq,21);
 assert.notEqual(first[0].payload.writer.id,first[1].payload.writer.id);
 for(const row of first)assert.equal(row.payload.writer.ordering,'unreported');
 assert.equal(first[0].payload.event,'start');assert.equal(first[1].payload.state,'idle');
 assert.equal(first[1].payload.coverage,'partial');
 const budget=boundedBatch(first,10);
 assert.equal(budget.deadline,210);
 assert.equal(budget.next(10).stream,'agent-session');
 assert.equal(budget.next(210),undefined); // identity consumed time; state gets NO fresh 200ms window
 assert.equal(budget.next(100),undefined); // expired work cannot become eligible again
 const timely=boundedBatch(first,10);
 assert.equal(timely.next(11).stream,'agent-session');assert.equal(timely.next(209).stream,'agent-state');
 assert.equal(timely.next(209),undefined);
 const source=first.slice(),isolated=boundedBatch(source,10);source.length=0;
 assert.equal(isolated.next(11).stream,'agent-session'); // a later state coalescer cannot cancel this identity
 const alreadyLate=boundedBatch(scopes().plan('session_start',start,ctx(),both),0);
 assert.equal(alreadyLate.next(201),undefined);
 assert.throws(()=>boundedBatch([],NaN),/invalid_metadata_batch/);
 assert.throws(()=>boundedBatch([{}, {}, {}],0),/invalid_metadata_batch/);
 assert.ok(!JSON.stringify(first).includes('SECRET'));
 assert.deepEqual(first[1].payload.session,{id:'native-id'}); // state never copies file/transcript fields
 const before=scopes();
 assert.deepEqual(before.plan('agent_end',poison,poison,both),[]); // NotApplicable, no native read/identity withdrawal
 assert.deepEqual(before.plan('session_start',poison,poison,{identity_restore:false,state:false}),[]);
 const after=before.plan('session_start',start,ctx(),both);
 assert.equal(after[0].payload.writer.seq,1);assert.equal(after[1].payload.writer.seq,1);
 const stateOnly=scopes();
 const statePlan=stateOnly.plan('session_start',poison,ctx(),{identity_restore:false,state:true});
 assert.equal(statePlan.length,1);assert.equal(statePlan[0].stream,'agent-state');
 const identityLater=stateOnly.plan('session_start',start,ctx(),{identity_restore:true,state:false});
 assert.equal(identityLater[0].payload.writer.seq,1);
 for(const reason of ['quit','new','resume','fork','reload']) {
  const end=scopes().plan('session_shutdown',{reason},ctx(),both);
  assert.equal(end.length,1);assert.equal(end[0].stream,'agent-session');
  assert.equal(end[0].payload.event,reason==='quit'?'end':'transition');
 }
 const transition=scopes().plan('session_start',{reason:'resume',previousSessionFile:'/native/old.jsonl'},ctx(),both);
 assert.equal(transition[0].payload.source,'resume');assert.deepEqual(transition[0].payload.previous,{file:'/native/old.jsonl'});
 let modeReads=0;const sample=ctx();Object.defineProperty(sample,'mode',{get(){modeReads++;return'tui';}});
 const sampled=scopes().plan('session_start',start,sample,both);
 assert.equal(modeReads,1);assert.equal(sampled[0].payload.native_mode,sampled[1].payload.native_mode);
 for(const [idle,state] of [[true,'idle'],[false,'running']]) {
  const result=scopes().plan('ui_prompt_end',poison,ctx('native-id',idle),both);
  assert.equal(result[0].payload.state,state);assert.equal(result[0].stream,'agent-state');
 }
 const failedState=ctx();failedState.isIdle=()=>{throw Error('SECRET_IDLE_ERROR');};
 const independent=scopes().plan('session_start',start,failedState,both);
 assert.equal(independent[0].payload.event,'start');assert.equal(independent[1].payload.state,'unknown');
 const missing=scopes().plan('session_start',start,ctx('bad\nSECRET'),both);
 assert.equal(missing[0].payload.event,'unknown');assert.equal(missing[1].payload.state,'unknown');
 assert.equal(missing[1].payload.session,null);assert.equal(missing[1].payload.root,'unknown');
 assert.ok(!JSON.stringify(missing).includes('SECRET'));
 const exhausted=scopes(); // TS-private fields are visible only to this JS implementation control.
 exhausted.identity.seq=Number.MAX_SAFE_INTEGER;exhausted.state.seq=Number.MAX_SAFE_INTEGER;
 assert.deepEqual(exhausted.plan('session_start',start,ctx(),both),[]); // no wrap or unsafe numeric sequence
 const big=ctx();big.cwd='\\'.repeat(4096);big.sessionManager.getSessionFile=()=>'\\'.repeat(4096);
 const bounded=scopes().plan('session_start',start,big,both);
 assert.equal(bounded[0].payload.event,'unknown');assert.equal(bounded[1].payload.state,'idle');
 for(const row of bounded)assert.ok(Buffer.byteLength(JSON.stringify(row.payload))<=16384);
 // The old encoder's near-bound packet must be bounded AGAIN after the new native version field.
 const near=ctx();near.cwd='\\'.repeat(4096);near.sessionManager.getSessionFile=()=>'a';
 const profile={profile:'pi-test',profile_revision:3,activation_path:''};
 const stamp={id:'identity-producer',seq:1,ordering:'unreported'};
 const base=Buffer.byteLength(JSON.stringify(nativePayload(profile,'start',start,near,stamp)));
 const count=Math.floor((16384-64-base+1)/2);assert.ok(count>0&&count<=4096);
 near.sessionManager.getSessionFile=()=>'\\'.repeat(count);
 assert.equal(nativePayload(profile,'start',start,near,stamp).event,'start');
 const augmented=new PiMetadataScopes(binding,'identity-producer','state-producer','v'.repeat(128)).plan('session_start',start,near,both);
 assert.equal(augmented[0].payload.event,'unknown');assert.equal(augmented[0].payload.source,'native_payload_too_large');
 for(const row of augmented)assert.ok(Buffer.byteLength(JSON.stringify(row.payload))<=16384);
 const unknownMode=ctx();Object.defineProperty(unknownMode,'mode',{get(){throw Error('SECRET_MODE');}});
 const unknown=scopes().plan('session_start',start,unknownMode,both);
 for(const row of unknown)assert.equal(row.payload.native_mode,'unknown');
 assert.ok(!JSON.stringify(unknown).includes('SECRET'));
 // Literal shared-wire shape agrees with C cb61a9f7; values are fixture facts, never native qualification.
 assert.deepEqual(scopes().plan('agent_start',poison,ctx(),both)[0],{stream:'agent-state',payload:{
  v:1,profile:'pi-test',profile_revision:3,family:'pi',writer:{id:'state-producer',seq:1,ordering:'unreported'},
  native_mode:'tui',native_version:null,event:'agent_start',state:'running',coverage:'partial',session:{id:'native-id'},root:'native-root'}});
 assert.equal(effects,0);
} finally {for(const restore of original.reverse())restore();}
console.log('PASS pure Pi stream-scoped metadata planning (no connector/native qualification)');
