// Read-only saved-session observations on Pi's execution host. Never a writer lease,
// context reload, history merge, input replay or authority over already-native work.
import {open, stat} from 'node:fs/promises';
import {constants} from 'node:fs';
import {createHash} from 'node:crypto';
export const STATUS_KEY = 'vqro.saved-session.v1';
export const TAIL_BYTES = 512 * 1024;
const HEADER_BYTES = 4096;
const MAX_ENTRIES = 4096;
const MAX_MEMBERS = 8;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const generation = s => [s.dev,s.ino,s.size,s.mtimeNs,s.ctimeNs].join(':');
const identity = s => [s.dev,s.ino].join(':');
const binding = ctx => {
  const manager=ctx.sessionManager;
  return {session:manager.getSessionId(),file:manager.getSessionFile(),leaf:manager.getLeafId?.()};
};
const sameBinding = (a,b) => a.session===b.session && a.file===b.file;
const quiet = ctx => ctx.isIdle()===true && ctx.hasPendingMessages()===false;
const validText = (value,limit) => typeof value==='string' && value.length>0 && Buffer.byteLength(value)<=limit;
async function stamp(file) {
  const value=await stat(file,{bigint:true});
  if (!value.isFile()) throw Error('not a regular saved file');
  return generation(value);
}
async function readBytes(file,length,position) {
  const buffer=Buffer.alloc(length);let offset=0;
  while(offset<length) {
    const {bytesRead}=await file.read(buffer,offset,length-offset,position+offset);
    if(!bytesRead) throw Error('short saved-file observation');
    offset+=bytesRead;
  }
  return buffer;
}
export async function readSaved(file,previous) {
  let before;
  try {before=await stat(file,{bigint:true});}
  catch(error) {if(error.code==='ENOENT')return {missing:true};throw error;}
  if(!before.isFile() || before.size>BigInt(Number.MAX_SAFE_INTEGER)) throw Error('unsupported saved file');
  const observed=generation(before);
  if(previous?.generation===observed) return {...previous,unchanged:true};
  // O_NONBLOCK avoids a replaced FIFO blocking open on platforms exposing the flag.
  const handle=await open(file,constants.O_RDONLY | (constants.O_NONBLOCK??0));
  try {
    const first=await handle.stat({bigint:true});
    if(!first.isFile() || generation(first)!==observed) return {racing:true};
    const size=Number(first.size);
    const header=await readBytes(handle,Math.min(size,HEADER_BYTES),0);
    const end=header.indexOf(10);
    if(end<0) throw Error('incomplete saved header');
    const meta=JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(header.subarray(0,end)));
    if(meta.type!=='session' || meta.version!==3 || !validText(meta.id,256) || !UUID.test(meta.id)) throw Error('unsupported saved header');
    const start=Math.max(0,size-TAIL_BYTES);
    let tail=await readBytes(handle,size-start,start);
    const digest=createHash('sha256').update(String(size)+'\n').update(header).update(tail).digest('hex');
    if(start) {const newline=tail.indexOf(10);if(newline<0)throw Error('tail record exceeds bound');tail=tail.subarray(newline+1);}
    if(tail.length && tail.at(-1)!==10) return {racing:true};
    const entries=[];const ids=new Set();let headerSeen=start>0;
    for(const line of new TextDecoder('utf-8',{fatal:true}).decode(tail).split('\n')) {
      if(!line)continue;
      const row=JSON.parse(line);
      if(row.type==='session'){
        if(headerSeen || row.id!==meta.id || entries.length)throw Error('unexpected saved header');
        headerSeen=true;continue;
      }
      if(entries.length===MAX_ENTRIES || !validText(row.id,256) || ids.has(row.id)
          || !(row.parentId===null || validText(row.parentId,256)) || !validText(row.type,64)) throw Error('invalid/bounded saved records');
      ids.add(row.id);entries.push({id:row.id,parentId:row.parentId,type:row.type});
    }
    if(start && !entries.length) throw Error('no complete bounded records');
    if(generation(await handle.stat({bigint:true}))!==observed || await stamp(file)!==observed) return {racing:true};
    return {generation:observed,identity:identity(first),size,session:meta.id,entries,sample:{bytes:size,digest}};
  } finally {await handle.close();}
}

export async function inspectSavedSession(ctx,{previous=null,read=readSaved,stamp:readStamp=stamp,revision=()=>0}={}) {
  const before=binding(ctx);const wasQuiet=quiet(ctx);const cut=revision();
  if(!validText(before.session,256) || before.file!==undefined && !validText(before.file,4096))
    return {state:'unconfirmed',reason:'native_identity_unavailable'};
  if(before.file===undefined) return {state:'current',reason:'not_saved',snapshot:null};
  let snapshot;
  try {snapshot=await read(before.file,previous);}
  catch {return {state:'unconfirmed',reason:'saved_observation_unavailable'};}
  if(!sameBinding(before,binding(ctx))) return {state:'pending',reason:'binding_changed'};
  if(snapshot.racing) return {state:'pending',reason:'file_racing'};
  if(snapshot.missing) return previous && !previous.missing
    ? {state:'unconfirmed',reason:'saved_file_missing'} : {state:'current',reason:'not_persisted',snapshot};
  if(snapshot.session!==before.session) return {state:'unconfirmed',reason:'header_mismatch'};
  if(previous?.identity && snapshot.identity!==previous.identity) return {state:'unconfirmed',reason:'file_replaced'};
  if(previous?.size!==undefined && snapshot.size<previous.size) return {state:'unconfirmed',reason:'file_truncated'};
  if(snapshot.unchanged) return {state:'current',reason:'unchanged',snapshot};
  const manager=ctx.sessionManager;let absent=false;
  const membership=typeof manager.getEntry==='function';
  if(membership) {
    // The bounded tail is a sample, not a scan of the native tree or proof of writer identity.
    for(const row of snapshot.entries.slice(-MAX_MEMBERS)) {
      const cached=manager.getEntry(row.id);
      if(!cached || cached.id!==row.id || cached.parentId!==row.parentId || cached.type!==row.type) absent=true;
    }
  }
  let finalStamp;
  try {finalStamp=await readStamp(before.file);}catch{return {state:'unconfirmed',reason:'saved_observation_unavailable'};}
  const after=binding(ctx);
  if(!sameBinding(before,after)) return {state:'pending',reason:'binding_changed'};
  if(finalStamp!==snapshot.generation) return {state:'pending',reason:'file_racing'};
  const stable=wasQuiet && quiet(ctx) && before.leaf===after.leaf && cut===revision();
  if(absent) return {state:stable?'stale':'unconfirmed',
    reason:stable?'saved_records_not_loaded':'native_cut_unconfirmed',snapshot};
  if(previous?.generation && previous.generation!==snapshot.generation && snapshot.size<=previous.size)
    return {state:'unconfirmed',reason:'saved_file_rewritten',snapshot};
  if(!membership && previous?.generation && previous.generation!==snapshot.generation)
    return {state:'unconfirmed',reason:'membership_unavailable',snapshot};
  return {state:'current',reason:membership?'sample_loaded':'baseline_only',snapshot};
}

export function createSavedSessionWatch({read=readSaved,stamp:readStamp=stamp,interval=1000,timeout=750}={}) {
  let previous=null,key=null,latched=null,last=null,running=null,timer,latest,closed=false,published='',nativeRevision=0;
  function publish(ctx,value) {
    const text=JSON.stringify(value);
    if(text===published)return;
    try {ctx.ui.setStatus(STATUS_KEY,text);published=text;}catch{/* Publication failure never opens admission. */}
  }
  async function check(ctx) {
    if(closed)return false;
    if(ctx.mode!=='rpc')return true;
    latest=ctx;
    let selected;
    try {selected=binding(ctx);}catch {
      latched={v:1,state:'unconfirmed',reason:'native_observation_unavailable',queued_before_change:null};
      publish(ctx,latched);return false;
    }
    if(latched){
      if(!sameBinding(latched,selected))latched={...latched,session:selected.session,file:selected.file??null,
        state:'unconfirmed',reason:'prior_binding_fence',pending_at_observation:null};
      publish(ctx,latched);return false;
    }
    if(running) {await running;return !latched && last?.state==='current' && sameBinding(selected,binding(ctx));}
    if(!sameBinding(key??{},selected)){key=selected;previous=null;}
    running=(async()=>{
      let deadline;
      const observe=()=>inspectSavedSession(ctx,{previous,read,stamp:readStamp,revision:()=>nativeRevision})
        .catch(()=>({state:'unconfirmed',reason:'native_observation_unavailable'}));
      const observation=observe();
      let value=await Promise.race([observation,new Promise(resolve=>{
        deadline=setTimeout(()=>resolve({state:'unconfirmed',reason:'observation_budget'}),timeout);
      })]);
      clearTimeout(deadline);
      // Never publish an old callback as a fact about a replacement binding.
      if(closed || !sameBinding(selected,binding(ctx))){last={state:'pending',reason:'binding_changed'};return;}
      if(value.state==='pending' && value.reason==='file_racing') {
        // One read-only retry, never an input or file repair. A second race remains unconfirmed.
        value=await Promise.race([observe(),
          new Promise(resolve=>{deadline=setTimeout(()=>resolve({state:'unconfirmed',reason:'observation_budget'}),timeout);})]);
        clearTimeout(deadline);
        if(closed || !sameBinding(selected,binding(ctx))){last={state:'pending',reason:'binding_changed'};return;}
        if(value.state==='pending')value={state:'unconfirmed',reason:'file_racing'};
      }
      last=value;
      const fact={v:1,session:selected.session,file:selected.file??null,state:value.state,reason:value.reason};
      if(['stale','unconfirmed'].includes(value.state)) {
        // A current pending boolean cannot establish the queue BEFORE an
        // earlier file change. Preserve that historical count as unknown.
        fact.queued_before_change=null;
        const pending=ctx.hasPendingMessages();
        fact.pending_at_observation=typeof pending==='boolean'?pending:null;
        latched=fact; // Process lifetime latch: even a different native session cannot silently release it.
      } else if(value.state==='current'){
        previous=value.snapshot??null;
        // Private native-to-bridge validation data, not a writer/owner proof.
        // The bridge does not republish this content fingerprint in resource facts.
        fact.saved_sample=previous?.missing?{missing:true}:previous?.sample??null;
      }
      publish(ctx,fact);
    })().catch(()=>{
      if(closed)return;
      latched={v:1,session:selected.session,file:selected.file??null,state:'unconfirmed',
        reason:'native_observation_unavailable',queued_before_change:null};
      last=latched;publish(ctx,latched);
    });
    try {await running;}finally{running=null;}
    return !latched && last?.state==='current';
  }
  return {check,activity(){nativeRevision++;},status:()=>latched??(last?{state:last.state,reason:last.reason}:null),
    start(ctx){nativeRevision++;if(ctx.mode!=='rpc')return;latest=ctx;void check(ctx).catch(()=>{});
      if(interval>0 && !timer){timer=setInterval(()=>{if(!running && !latched && latest)void check(latest).catch(()=>{});},interval);timer.unref();}},
    close(){closed=true;clearInterval(timer);}};
}
