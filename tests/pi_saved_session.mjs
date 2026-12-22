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
watch.close();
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
console.log('PASS bounded native saved-session membership, truthful uncertainty, latched admission, queued ownership and binding controls');
