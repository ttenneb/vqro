//! Opportunistic durable workspace groups. Each member keeps its own admission, validation,
//! history/publication and receipt; only the final physical replacement is shared.
use super::*;
use crate::{extension_names::Index, store::{Store,Txn}};
use serde_json::{Value,json};
use std::collections::VecDeque;

type Item=queue::Item<Request>;
struct Publication {
    txn:Arc<Txn>, changes:Vec<Value>, names:Arc<Index>, hook:Option<fn(&Shared)>,
}
struct Member {
    canonical:bool, receipt:Option<oneshot::Sender<RpcResult>>, slot:Option<Completion>,
    charge:Option<queue::Charge>,op_charge:Option<queue::Charge>,started:Instant,context:Context,
    times:crate::commit_timing::Times,dispatched:Option<Instant>,store_attempted:bool,result:Option<Result<Publication,RpcError>>,
}
struct Batch {
    candidate:Store, members:Vec<Member>,rest:Vec<Item>,written:Option<Result<(),RpcError>>,poisoned:bool,
}

fn prepare(core:&Shared,candidate:&mut Store,names:&mut Arc<Index>,prepare:CandidatePrepare,member:&mut Member)->Result<Publication,RpcError>{
    let plan={let c=core.lock().unwrap();prepare(&c,candidate)?};
    let expanded=match &plan.action {
        Action::Apply{durability:Durability::Durable,author,attribution,on_behalf_of,note,ops}=>
            crate::limits::encoded_bytes(ops).saturating_add(crate::limits::encoded_bytes(&(author,attribution,on_behalf_of.as_deref(),note))),
        Action::Revert{author,attribution,on_behalf_of,txn}=>candidate.revert_bytes(*txn).unwrap_or(0)
            .saturating_add(crate::limits::encoded_bytes(&(author,attribution,on_behalf_of.as_deref(),format!("revert {txn}")))),
        _=>return Err(rejected("invalid","non-durable workspace action reached durable grouping")),
    };
    let resized=member.charge.as_mut().unwrap().try_resize(expanded.max(256));
    let resized=resized.and_then(|_|match &mut member.op_charge{Some(charge)=>charge.try_resize(expanded.max(256)),None=>Ok(())});
    resized.map_err(|error|rejected(if error==queue::QueueError::Closed{"unavailable"}else{"overloaded"},format!("expanded workspace mutation ({expanded} bytes) was not dispatched: {error}")))?;
    // Same per-member irreversible cut as singleton dispatch. Retirement before this guard
    // rejects; afterwards this writer owns the candidate even if its caller disappears.
    {let c=core.lock().unwrap();crate::principal::check_lifetime(&c,plan.owner.as_ref())?;member.dispatched=Some(Instant::now());}
    let checkpoint=candidate.committed_copy();member.store_attempted=true;
    let result=match plan.action {
        Action::Apply{author,attribution,on_behalf_of,note,ops,..}=>candidate.apply_context(&author,on_behalf_of.as_deref(),attribution,note,ops),
        Action::Revert{author,attribution,on_behalf_of,txn}=>candidate.revert_context(&author,on_behalf_of.as_deref(),attribution,txn),
        Action::Operational{..}=>unreachable!("checked group action"),
    };
    let txn=match result{Ok(txn)=>txn,Err(error)=>{*candidate=checkpoint;return Err(error)}};
    let current=Index::read(candidate.entries()).unwrap_or_default();
    if names.as_ref()!=&current{*names=Arc::new(current);}
    let changes=txn.changes.iter().map(|change|json!({"key":change.key,"version":change.after_version,"value":candidate.get(&change.key).map(|entry|entry.value.clone())})).collect();
    Ok(Publication{txn,changes,names:names.clone(),hook:plan.after_adopt})
}

fn write(core:Shared,items:Vec<Item>,cancel:Arc<AtomicBool>)->Batch{
    let(base,mut names)={let c=core.lock().unwrap();(c.store.committed_copy(),c.extension_names.clone())};
    let mut candidate=base.staged_copy();let mut items=VecDeque::from(items);let mut members=Vec::new();
    while let Some(item)=items.pop_front(){
        let queue::Item{value:Request{canonical,groupable:_,prepare:action,receipt,_slot,op_charge,started,context},charge}=item;
        let mut member=Member{canonical,receipt:Some(receipt),slot:Some(_slot),charge:Some(charge),op_charge,started,context,
            times:crate::commit_timing::Times{queue:started.elapsed(),..Default::default()},dispatched:None,store_attempted:false,result:None};
        let result=if cancel.load(Ordering::Acquire){Err(rejected("unavailable","shutdown before commit started; no effect"))}else{prepare(&core,&mut candidate,&mut names,action,&mut member)};
        if let Some(dispatched)=member.dispatched{member.times.persist=dispatched.elapsed();}
        // A runtime reconciliation hook terminates this group. No later request prepares
        // against old runtime lifetimes after a declaration/name-index mutation.
        let boundary=result.as_ref().is_ok_and(|publication|publication.hook.is_some());
        member.result=Some(result);members.push(member);if boundary{break;}
    }
    let accepted=members.iter().filter(|member|member.result.as_ref().unwrap().is_ok()).count();
    let mut poisoned=false;
    let written=if accepted==0{None}else{
        let written=std::panic::catch_unwind(std::panic::AssertUnwindSafe(||crate::commit_timing::capture_io(||candidate.persist_staged(&base))));
        let (result,io)=match written {
            Ok(result)=>result,
            Err(_)=>{poisoned=true;(Err(indeterminate("workspace group writer stopped; restart required, inspect state, never replay")),Default::default())},
        };
        for member in &mut members {
            member.times.group=accepted as u32;
            if member.result.as_ref().unwrap().is_ok(){
                member.times.persist=member.dispatched.unwrap().elapsed();member.times.io=io;
                if poisoned{member.times.active=Some(Stage::Persist);}
            }
        }
        Some(result)
    };
    Batch{candidate,members,rest:items.into_iter().collect(),written,poisoned}
}

pub(super) async fn run(core:&Weak<Mutex<Core>>,items:Vec<Item>,cancel:&Arc<AtomicBool>,diagnostics:&mut crate::commit_timing::Reporter)->Result<Vec<Item>,()>{
    let Some(core)=core.upgrade()else{
        for item in items{let _=item.value.receipt.send(Err(rejected("unavailable","core stopped before commit")));}return Ok(Vec::new());
    };
    let worker_core=core.clone();let cancel=cancel.clone();
    let batch=tokio::task::spawn_blocking(move||write(worker_core,items,cancel)).await.map_err(|_|())?;
    let Batch{mut candidate,mut members,rest,written,poisoned}=batch;
    let adopted=!poisoned && written.as_ref().is_some_and(|result|result.is_ok()||result.as_ref().is_err_and(|error|error.kind()=="durability_unconfirmed"));
    let adopt_started=Instant::now();let mut hooks=Vec::new();
    let mut discarded=Vec::new();let mut published_transactions=Vec::new();
    let(results,retired)={
        let mut c=core.lock().unwrap();
        let retired=if adopted{if c.shutdown.is_stopped(){candidate.release_state();}Some(std::mem::replace(&mut c.store,candidate))}else{None};
        let mut results=Vec::with_capacity(members.len());
        for member in &mut members {
            let result=match member.result.take().unwrap(){
                Err(error)=>if member.store_attempted{c.finish_txn(Err(error)).map(|_|Value::Null)}else{Err(error)},
                Ok(publication) if adopted=>{
                    if let Some(hook)=publication.hook{hooks.push(hook);}
                    let uncertain=written.as_ref().and_then(|result|result.as_ref().err());
                    // A later member may evict this record from bounded history. Its final
                    // large before-image release must not happen under the Core mutex.
                    published_transactions.push(publication.txn.clone());
                    c.finish_group_member(publication.txn,publication.changes,publication.names,uncertain,member.canonical)
                },
                Ok(publication)=>{
                    discarded.push(publication);
                    let error=written.as_ref().unwrap().as_ref().unwrap_err().clone();
                    if poisoned{Err(error)}else{c.finish_txn(Err(error)).map(|_|Value::Null)}
                },
            };
            results.push(result);
        }
        if adopted{c.refresh_workspace_after_group();}
        (results,retired)
    };
    drop(retired);drop(discarded);drop(published_transactions);
    let adopt=adopt_started.elapsed();let hook_started=Instant::now();
    for hook in hooks{hook(&core);}
    let hook=hook_started.elapsed();
    for(mut member,result)in members.into_iter().zip(results){
        member.times.adopt=adopt;member.times.hook=hook;
        let receipt=Instant::now();if let Some(sender)=member.receipt.take(){let _=sender.send(result);}member.times.receipt=receipt.elapsed();
        // Diagnostics never own admission or progress, matching the singleton Attempt contract.
        drop(member.charge.take());drop(member.op_charge.take());drop(member.slot.take());
        diagnostics.completed(member.started,member.context,member.times);
    }
    if poisoned{Err(())}else{Ok(rest)}
}
