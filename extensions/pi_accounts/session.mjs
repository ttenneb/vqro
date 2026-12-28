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
export async function readSaved(file,previous,onSize) {
  let before;
  try {before=await stat(file,{bigint:true});}
  catch(error) {if(error.code==='ENOENT')return {missing:true};throw error;}
  if(!before.isFile() || before.size>BigInt(Number.MAX_SAFE_INTEGER)) throw Error('unsupported saved file');
  onSize?.(Number(before.size));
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

// These reasons contain positive file/cache change evidence even if its native
// cut or membership is uncertain. Inability to observe alone is never evidence.
const CHANGE_REASONS=new Set(['saved_file_missing','header_mismatch','file_replaced','file_truncated',
  'saved_file_rewritten','saved_records_not_loaded','native_cut_unconfirmed','membership_unavailable','prior_binding_fence']);
export function createSavedSessionWatch({read=readSaved,stamp:readStamp=stamp,interval=1000,timeout=750,now=Date.now}={}) {
  let previous=null,key=null,latched=null,last=null,running=null,timer,latest,closed=false,published='',nativeRevision=0;
  let misses=0,retryAt=0,bytes=0;
  function publish(ctx,value) {
    const text=JSON.stringify(value);
    if(text===published)return;
    try {ctx.ui.setStatus(STATUS_KEY,text);published=text;}catch{/* Publication failure never opens admission. */}
  }
  function fact(selected,value){return {v:1,session:selected?.session,file:selected?.file??null,state:value.state,reason:value.reason};}
  function pending(ctx,selected,reason) {
    last={state:'pending',reason};
    misses=Math.min(misses+1,5);
    retryAt=now()+Math.min(30000,interval*2**misses);
    publish(ctx,fact(selected,last));
  }
  function accept(ctx,selected,value) {
    last=value;
    const report=fact(selected,value);
    if(CHANGE_REASONS.has(value.reason)) {
      // Current pending state cannot prove the queue BEFORE the file change.
      report.queued_before_change=null;
      let queued;try {queued=ctx.hasPendingMessages();}catch{/* Unknown stays unknown. */}
      report.pending_at_observation=typeof queued==='boolean'?queued:null;
      latched=report; // Positive fences survive current reports and native binding changes.
    } else {
      previous=value.snapshot??null;misses=0;retryAt=0;
      // Private bridge validation data, never writer/owner authority.
      report.saved_sample=previous?.missing?{missing:true}:previous?.sample??null;
    }
    publish(ctx,report);
  }
  async function check(ctx) {
    if(closed)return false;
    if(ctx.mode!=='rpc')return true;
    latest=ctx;
    let selected;
    try {selected=binding(ctx);}catch {
      if(latched)publish(ctx,latched);
      else pending(ctx,key,'native_observation_unavailable');
      return false;
    }
    if(latched){
      if(!sameBinding(latched,selected))latched={...latched,session:selected.session,file:selected.file??null,
        state:'unconfirmed',reason:'prior_binding_fence',pending_at_observation:null};
      publish(ctx,latched);return false;
    }
    if(running)return sameBinding(running.selected,selected)?running.wait:false;
    if(!sameBinding(key??{},selected)){key=selected;previous=null;misses=0;retryAt=0;bytes=0;}
    if(now()<retryAt)return false;
    const flight={selected,expired:false,deadline:null,resolve:null,wait:null};
    flight.wait=new Promise(resolve=>{flight.resolve=resolve;});
    running=flight;
    const started=performance.now();
    const schedule=size=>{
      if(Number.isFinite(size) && size>=0)bytes=size;
      if(flight.expired || closed)return;
      clearTimeout(flight.deadline);
      const budget=Math.min(8000,(timeout+Math.ceil(bytes/(1024*1024))*50)*2**Math.min(misses,4));
      flight.deadline=setTimeout(()=>{
        flight.expired=true;pending(ctx,selected,'observation_budget');flight.resolve(false);
        // Keep the actual IO flight. Its late positive evidence still matters;
        // late current evidence cannot open admission without a fresh check.
      },Math.max(0,budget-(performance.now()-started)));
    };
    schedule(bytes);
    const observe=()=>inspectSavedSession(ctx,{previous,read:(file,prior)=>read(file,prior,schedule),
      stamp:readStamp,revision:()=>nativeRevision});
    void (async()=>{
      let value;
      try {
        value=await observe();
        if(value.reason==='file_racing')value=await observe(); // One read-only retry within the same budget.
      }catch {value={state:'pending',reason:'native_observation_unavailable'};}
      clearTimeout(flight.deadline);
      try {
        // An old callback has no authority over a replacement binding.
        if(closed)return;
        if(!sameBinding(selected,binding(ctx))){last={state:'pending',reason:'binding_changed'};return;}
        if(CHANGE_REASONS.has(value.reason))accept(ctx,selected,value);
        else if(!flight.expired){
          if(value.state==='current')accept(ctx,selected,value);
          else pending(ctx,selected,value.reason);
        }
      }catch {if(!closed && !latched)pending(ctx,selected,'native_observation_unavailable');}
      finally {running=null;flight.resolve(!closed && !latched && last?.state==='current');}
    })();
    return flight.wait;
  }
  return {check,activity(){nativeRevision++;},status:()=>latched??(last?{state:last.state,reason:last.reason}:null),
    start(ctx){nativeRevision++;if(ctx.mode!=='rpc')return;latest=ctx;void check(ctx).catch(()=>{});
      if(interval>0 && !timer){timer=setInterval(()=>{if(!running && !latched && latest && now()>=retryAt)void check(latest).catch(()=>{});},interval);timer.unref();}},
    close(){closed=true;clearInterval(timer);if(running){clearTimeout(running.deadline);running.resolve(false);}}};
}
