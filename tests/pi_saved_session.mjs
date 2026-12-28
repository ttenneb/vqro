// Synthetic metadata only: no native process, model, credentials or session writes.
import assert from 'node:assert/strict';
const {inspectSavedSession, createSavedSessionWatch, readSaved} = await import('../extensions/pi_accounts/session.mjs');
import {mkdtemp,writeFile,readFile,rm} from 'node:fs/promises';
import {join} from 'node:path';
import {tmpdir} from 'node:os';
const id='00000000-0000-4000-8000-000000000112';
const path='/synthetic/saved.jsonl';
const rows=Array.from({length:12},(_,i)=>({id:'r'+i,parentId:i?'r'+(i-1):null,type:'message'}));
function fixture({known=rows, membership=true, idle=true, pending=false}={}){
  const cache=new Map(known.map(row=>[row.id,row]));let lookups=0;const status=[];
  const ctx={mode:'rpc',isIdle:()=>idle,hasPendingMessages:()=>pending,
    sessionManager:{getSessionId:()=>id,getSessionFile:()=>path,getLeafId:()=>known.at(-1)?.id??null,
      ...(membership?{getEntry:key=>{lookups++;return cache.get(key)}}:{})},
    ui:{setStatus:(key,text)=>status.push([key,JSON.parse(text)]),notify:()=>{}}};
  return {ctx,status,get lookups(){return lookups}};
}
const snapshot=(generation='one',entries=rows)=>({generation,identity:'file-one',size:generation==='one'?100:120,session:id,entries});
const source=(value)=>({read:async()=>value,stamp:async()=>value.generation});
const own=fixture();
let result=await inspectSavedSession(own.ctx,{...source(snapshot()),previous:null});
assert.equal(result.state,'current');assert.ok(own.lookups<=8,'membership never scans a native tree');
const foreign=fixture({known:rows.slice(0,10)});
result=await inspectSavedSession(foreign.ctx,{...source(snapshot('two')),previous:snapshot()});
assert.equal(result.state,'stale');assert.equal(result.reason,'saved_records_not_loaded');
const cached=fixture();
result=await inspectSavedSession(cached.ctx,{...source(snapshot('two')),previous:snapshot()});
assert.equal(result.state,'current','known cached records/navigation are not another-writer evidence');
const noFacet=fixture({membership:false});
result=await inspectSavedSession(noFacet.ctx,{...source(snapshot('two')),previous:snapshot()});
assert.equal(result.state,'unconfirmed');assert.equal(result.reason,'membership_unavailable');
const busy=fixture({known:[],idle:false,pending:true});
result=await inspectSavedSession(busy.ctx,{...source(snapshot('two')),previous:snapshot()});
assert.equal(result.state,'unconfirmed','a busy/cache miss is not a stable-idle stale proof');
result=await inspectSavedSession(own.ctx,{...source({...snapshot('two'),session:'different'}),previous:snapshot()});
assert.equal(result.state,'unconfirmed');assert.equal(result.reason,'header_mismatch');
result=await inspectSavedSession(own.ctx,{...source({...snapshot('two'),identity:'replacement'}),previous:snapshot()});
assert.equal(result.state,'unconfirmed');assert.equal(result.reason,'file_replaced');
result=await inspectSavedSession(own.ctx,{read:async()=>snapshot('two'),stamp:async()=>'three',previous:snapshot()});
assert.equal(result.state,'pending','racing file observation is not attributed to an outside writer');
let observed=snapshot();const watchFixture=fixture();
const watch=createSavedSessionWatch({...source(observed),read:async()=>observed,stamp:async()=>observed.generation,interval:0});
assert.equal(await watch.check(watchFixture.ctx),true);
observed=snapshot('changed',[...rows,{id:'external',parentId:'r11',type:'message'}]);
assert.equal(await watch.check(watchFixture.ctx),false);
assert.equal(watch.status().state,'stale');assert.equal(watch.status().queued_before_change,null);
assert.equal(watch.status().pending_at_observation,false,'current zero never proves historical queue count');
observed=snapshot('known-again');
assert.equal(await watch.check(watchFixture.ctx),false,'a view Reload or later known tail never clears the native fence');
assert.equal(watch.status().state,'stale');
watchFixture.ctx.sessionManager.getSessionId=()=>id+'-replacement';
assert.equal(await watch.check(watchFixture.ctx),false);
assert.equal(watch.status().reason,'prior_binding_fence','a binding switch cannot clear earlier positive evidence');
watch.close();
for(const [reason,change] of [
  ['saved_file_missing',{missing:true}], ['header_mismatch',{...snapshot('two'),session:'other'}],
  ['file_replaced',{...snapshot('two'),identity:'other'}], ['file_truncated',{...snapshot('two'),size:99}],
  ['saved_file_rewritten',{...snapshot('two'),size:100}],
]){
  let value=snapshot();const selected=fixture();
  const positive=createSavedSessionWatch({interval:0,read:async()=>value,stamp:async()=>value.generation});
  assert.equal(await positive.check(selected.ctx),true);
  value=change;assert.equal(await positive.check(selected.ctx),false);
  assert.equal(positive.status().reason,reason);assert.equal(positive.status().state,'unconfirmed');
  value=snapshot();assert.equal(await positive.check(selected.ctx),false,'positive '+reason+' remains latched');
  positive.close();
}
const queued=fixture({known:[],pending:true});
const queuedWatch=createSavedSessionWatch({...source(snapshot()),interval:0});
assert.equal(await queuedWatch.check(queued.ctx),false);
assert.equal(queuedWatch.status().queued_before_change,null,'boolean pending is never invented as a count');
queuedWatch.close();
let resolveRead;const staleFixture=fixture();let currentId=id;
staleFixture.ctx.sessionManager.getSessionId=()=>currentId;
const staleWatch=createSavedSessionWatch({read:()=>new Promise(resolve=>{resolveRead=resolve}),stamp:async()=>'one',interval:0});
const waiting=staleWatch.check(staleFixture.ctx);currentId='new-session';resolveRead(snapshot());
assert.equal(await waiting,false);assert.notEqual(staleWatch.status()?.state,'stale','old binding callback cannot fence the replacement');staleWatch.close();
// Observation failures hold only this check, never a process-lifetime fence.
const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
let clock=0,calls=0,slow=true,releaseSlow;
const retryFixture=fixture();
const retryWatch=createSavedSessionWatch({interval:1,timeout:5,now:()=>clock,
  read:async()=>{calls++;if(slow)await new Promise(resolve=>{releaseSlow=resolve});return snapshot();},stamp:async()=>'one'});
assert.equal(await retryWatch.check(retryFixture.ctx),false);
assert.equal(retryWatch.status().state,'pending','budget miss is checking, not a latched fence');
assert.equal(retryWatch.status().reason,'observation_budget');
assert.equal(await retryWatch.check(retryFixture.ctx),false);
assert.equal(calls,1,'a timed-out observer keeps its single flight until IO finishes');
slow=false;releaseSlow();await sleep(0);
assert.equal(await retryWatch.check(retryFixture.ctx),false,'bounded backoff holds a fresh retry');
clock=100;
assert.equal(await retryWatch.check(retryFixture.ctx),true,'a fresh fast observation restores admission');
retryWatch.close();
// Late positive evidence must still fence; only late current observations are discarded.
let releaseLate;
const lateWatch=createSavedSessionWatch({interval:0,timeout:5,
  read:()=>new Promise(resolve=>{releaseLate=resolve}),stamp:async()=>'two'});
assert.equal(await lateWatch.check(fixture({known:[]}).ctx),false);
releaseLate(snapshot('two'));await sleep(0);
assert.equal(lateWatch.status().state,'stale','a deadline cannot discard positive change evidence');
lateWatch.close();
for(const reason of ['throw','race','identity']){
  let broken=true;
  const transientFixture=fixture();
  const getId=transientFixture.ctx.sessionManager.getSessionId;
  if(reason==='identity')transientFixture.ctx.sessionManager.getSessionId=()=>broken?undefined:getId();
  const transientWatch=createSavedSessionWatch({interval:0,read:async()=>{
    if(broken && reason==='throw')throw Error('temporarily unavailable');
    return broken && reason==='race'?{racing:true}:snapshot();},stamp:async()=>'one'});
  assert.equal(await transientWatch.check(transientFixture.ctx),false);
  assert.equal(transientWatch.status().state,'pending',reason+' is not positive change evidence');
  broken=false;
  assert.equal(await transientWatch.check(transientFixture.ctx),true);
  transientWatch.close();
}
// Repeated slow observations increase bounded retry delays; no new overlapping reads.
clock=0;calls=0;
const backoffWatch=createSavedSessionWatch({interval:1000,timeout:2,now:()=>clock,
  read:async()=>{calls++;await sleep(120);return snapshot();},stamp:async()=>'one'});
for(let miss=0;miss<7;miss++){
  const began=clock;
  assert.equal(await backoffWatch.check(own.ctx),false);
  await sleep(125);
  const count=calls;
  const delay=Math.min(30000,1000*2**Math.min(miss+1,5));
  clock=began+delay-1;
  assert.equal(await backoffWatch.check(own.ctx),false);
  assert.equal(calls,count,'retry delays increase exponentially and cap at thirty seconds');
  clock=began+delay;
}
assert.equal(calls,7,'each bounded retry really ran, without a permanent latch');
backoffWatch.close();
// File size extends the budget, but not beyond a bounded maximum.
const largeWatch=createSavedSessionWatch({interval:0,timeout:5,read:async(_file,_previous,size)=>{
  size?.(12*1024*1024);await sleep(20);return snapshot();},stamp:async()=>'one'});
assert.equal(await largeWatch.check(own.ctx),true,'a large file gets a larger observation budget');largeWatch.close();
// Real filesystem controls use only this owned synthetic root. The reader must
// leave bytes identical, discard bodies, reject duplicate ids and partial rows.
const root=await mkdtemp(join(tmpdir(),'vqro-saved-read-'));
try {
  const file=join(root,'saved.jsonl');
  const header={type:'session',version:3,id};
  const data=JSON.stringify(header)+'\n'+rows.map(row=>JSON.stringify({...row,message:{role:'user',content:'private synthetic body'}})).join('\n')+'\n';
  await writeFile(file,data);
  const observed=await readSaved(file,null);
  assert.equal(observed.session,id);assert.equal(observed.entries.length,12);
  assert.ok(observed.entries.every(row=>Object.keys(row).sort().join(',')==='id,parentId,type'));
  assert.equal(await readFile(file,'utf8'),data);
  assert.equal((await readSaved(file,observed)).unchanged,true);
  await writeFile(file,data+JSON.stringify(rows[0])+'\n');
  await assert.rejects(readSaved(file,null));
  await writeFile(file,data+'{"type":"message"');
  assert.equal((await readSaved(file,null)).racing,true);
  await writeFile(file,JSON.stringify({...header,id:'not-a-native-uuid'})+'\n');
  await assert.rejects(readSaved(file,null));
}finally {await rm(root,{recursive:true,force:true});}
console.log('PASS saved-session timeout recovery, bounded backoff/single flight/size budget, late-positive latch and queued/binding controls');
