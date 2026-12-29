//! One bounded, cancellation-independent workspace committer. The queue owns admitted effects;
//! callers own only a receipt. CAS/validation sees the preceding adopted commit, never a stale
//! snapshot captured at admission. Only this module mutates a running Core's workspace store.
use std::{sync::{Arc, Mutex, Weak, atomic::{AtomicBool,Ordering}}, time::Instant};
use tokio::sync::{oneshot, watch, OwnedSemaphorePermit, Semaphore};
use crate::{commit_timing::{Context,Identity,Stage}, core::{Core, Shared}, queue, rpc::{RpcError, RpcResult}, store::{Op,Durability}};

const REQUESTS: usize = 128;
const BYTES: usize = 8 * 1024 * 1024;
pub(crate) const CONTROL_REQUESTS:usize=16;
const CONTROL_BYTES:usize=1024*1024;
const OPERATIONAL_REQUESTS:usize=80;
const OPERATIONAL_BYTES:usize=4*1024*1024;
#[cfg(test)]
type Prepare = Box<dyn FnOnce(&Core) -> Result<Plan, RpcError> + Send>;
type CandidatePrepare = Box<dyn FnOnce(&Core,&crate::store::Store) -> Result<Plan,RpcError> + Send>;
#[path="commit/group.rs"]
mod group;

pub(crate) enum Action {
    Apply { durability:Durability, author:String, attribution:crate::principal::Attribution, on_behalf_of:Option<Arc<str>>, note:Option<String>, ops:Vec<Op> },
    Revert { author:String, attribution:crate::principal::Attribution, on_behalf_of:Option<Arc<str>>, txn:u64 },
    Operational {domain:Box<crate::operational::Domain>,author:String,attribution:crate::principal::Attribution,on_behalf_of:Option<Arc<str>>,note:Option<String>,ops:Option<Vec<Op>>,control:bool},
}
pub(crate) struct Plan {
    pub action: Action,
    pub owner:Option<crate::principal::CallerLifetime>,
    /// Policy stays with the caller; the worker owns adoption hooks so receipt cancellation
    /// cannot suppress necessary runtime reconciliation after a durable state change.
    pub after_adopt: Option<fn(&Shared)>,
}
struct Request { canonical:bool, groupable:bool, prepare:CandidatePrepare, receipt:oneshot::Sender<RpcResult>, _slot:Completion,op_charge:Option<queue::Charge>, started:Instant, context:Context }
struct Completion { slot:Option<OwnedSemaphorePermit>, _op_slot:Option<OwnedSemaphorePermit>, progress:watch::Sender<()> }
impl Drop for Completion {
    fn drop(&mut self) { drop(self.slot.take()); self.progress.send_replace(()); }
}
// The completion owner releases receipts, byte charges and slots before even a
// nonblocking diagnostic handoff. This also covers every early-return/panic path.
struct Attempt<'a> {
    receipt:Option<oneshot::Sender<RpcResult>>,
    completion:Option<Completion>,
    charge:Option<queue::Charge>,
    op_charge:Option<queue::Charge>,
    trace:crate::commit_timing::Trace<'a>,
}
impl Attempt<'_> {
    fn complete(&mut self,result:RpcResult) {
        let started=Instant::now();
        let previous=self.trace.times.receipt;
        self.trace.begin(Stage::Receipt);
        if let Some(receipt)=self.receipt.take() { let _=receipt.send(result); }
        self.trace.end(Stage::Receipt,previous.saturating_add(started.elapsed()));
    }
}
impl Drop for Attempt<'_> {
    fn drop(&mut self) {
        self.trace.abandon();
        drop(self.receipt.take());
        drop(self.charge.take());
        drop(self.op_charge.take());
        drop(self.completion.take());
        self.trace.finish();
    }
}
type Receiver=Arc<tokio::sync::Mutex<queue::Receiver<Request>>>;
pub(crate) struct Drain { pub completed:bool, pub rejected:usize, pub active:usize }

pub(crate) struct Committer {
    sender: queue::Sender<Request>,
    start: Mutex<Option<Receiver>>,
    receiver:Receiver,
    slots: Arc<Semaphore>,
    control_sender:queue::Sender<Request>,control_receiver:Receiver,control_slots:Arc<Semaphore>,
    operational_slots:Arc<Semaphore>,operational_bytes:Arc<Semaphore>,
    progress:watch::Sender<()>,
    cancel_queued:Arc<AtomicBool>,
    diagnostics:crate::commit_timing::Sink,
}
impl Committer {
    pub fn new() -> Self {
        let (sender, receiver) = queue::channel(BYTES);
        let receiver=Arc::new(tokio::sync::Mutex::new(receiver));
        let (progress,_)=watch::channel(());
        let(control_sender,control_receiver)=queue::channel(CONTROL_BYTES);
        Self { sender,start:Mutex::new(Some(receiver.clone())),receiver,slots:Arc::new(Semaphore::new(REQUESTS)),control_sender,control_receiver:Arc::new(tokio::sync::Mutex::new(control_receiver)),control_slots:Arc::new(Semaphore::new(CONTROL_REQUESTS)),operational_slots:Arc::new(Semaphore::new(OPERATIONAL_REQUESTS)),operational_bytes:Arc::new(Semaphore::new(OPERATIONAL_BYTES)),progress,cancel_queued:Arc::new(AtomicBool::new(false)),diagnostics:crate::commit_timing::Sink::global() }
    }
    pub fn started(&self) -> bool { self.start.lock().unwrap().is_none() }
    pub fn pending(&self) -> usize { REQUESTS-self.slots.available_permits()+CONTROL_REQUESTS-self.control_slots.available_permits() }
    #[cfg(test)]
    fn enqueue(&self,core:&Shared,bytes:usize,prepare:Prepare)->Result<oneshot::Receiver<RpcResult>,RpcError> {self.enqueue_kind(core,bytes,prepare,false,false)}
    #[cfg(test)]
    fn enqueue_kind(&self, core:&Shared, bytes:usize, prepare:Prepare,control:bool,operational:bool) -> Result<oneshot::Receiver<RpcResult>,RpcError> {
        self.enqueue_since(core,bytes,prepare,control,operational,Instant::now())
    }
    #[cfg(test)]
    fn enqueue_since(&self, core:&Shared, bytes:usize, prepare:Prepare,control:bool,operational:bool,started:Instant) -> Result<oneshot::Receiver<RpcResult>,RpcError> {
        self.enqueue_context(core,bytes,Box::new(move|c,_store|prepare(c)),control,operational,started,Context::submit(Identity::default()),false,false)
    }
    fn enqueue_context(&self, core:&Shared, bytes:usize, prepare:CandidatePrepare,control:bool,operational:bool,started:Instant,context:Context,canonical:bool,groupable:bool) -> Result<oneshot::Receiver<RpcResult>,RpcError> {
        let slot=(if control {self.control_slots.clone()}else{self.slots.clone()}).try_acquire_owned().map_err(|e| match e {
            tokio::sync::TryAcquireError::Closed=>rejected("unavailable","commits are stopping; not admitted"),
            tokio::sync::TryAcquireError::NoPermits=>rejected("overloaded","commit lane request limit; not admitted"),
        })?;
        let(op_slot,op_charge)=if operational&&!control {
            let slot=self.operational_slots.clone().try_acquire_owned().map_err(|_|rejected("overloaded","operational normal request limit; workspace headroom retained"))?;
            let charge=queue::Charge::reserve(self.operational_bytes.clone(),OPERATIONAL_BYTES,bytes.max(256)).map_err(|e|rejected("overloaded",format!("operational normal byte limit; workspace headroom retained: {e}")))?;
            (Some(slot),Some(charge))
        }else{(None,None)};
        let (receipt, received) = oneshot::channel();
        // Core's owner and the idle worker have no strong-reference cycle. An active write
        // holds Core alive until adoption, even if its caller has disappeared.
        if let Some(receiver) = self.start.lock().unwrap().take() {
            tokio::spawn(run(Arc::downgrade(core),receiver,self.control_receiver.clone(),self.cancel_queued.clone(),self.diagnostics.clone()));
        }
        let sender=if control {&self.control_sender}else{&self.sender};
        sender.try_send(Request { canonical,groupable,prepare,receipt,op_charge,started,context,_slot:Completion { slot:Some(slot),_op_slot:op_slot,progress:self.progress.clone() } }, bytes.max(256))
            .map_err(|e| rejected(if e == queue::QueueError::Closed { "unavailable" } else { "overloaded" }, format!("workspace commit was not admitted: {e}")))?;
        Ok(received)
    }
}
fn rejected(kind:&str, message:impl Into<String>) -> RpcError {
    let mut err = RpcError::new(kind, message);
    err.data.as_mut().unwrap()["outcome"] = "rejected".into();
    err
}
fn indeterminate(message:impl Into<String>) -> RpcError {
    let mut err = RpcError::new("indeterminate", message);
    err.data.as_mut().unwrap()["outcome"] = "indeterminate".into();
    err
}
pub(crate) async fn submit(core:&Shared, bytes:usize, identity:Identity, prepare:impl FnOnce(&Core,&crate::store::Store)->Result<Plan,RpcError> + Send + 'static) -> RpcResult {
    submit_projected(core,bytes,identity,false,prepare).await
}
pub(crate) async fn submit_projected(core:&Shared, bytes:usize, identity:Identity, canonical:bool, prepare:impl FnOnce(&Core,&crate::store::Store)->Result<Plan,RpcError> + Send + 'static) -> RpcResult {
    submit_with_durability(core,bytes,identity,canonical,Durability::Durable,prepare).await
}
pub(crate) async fn submit_with_durability(core:&Shared, bytes:usize, identity:Identity, canonical:bool, durability:Durability, prepare:impl FnOnce(&Core,&crate::store::Store)->Result<Plan,RpcError> + Send + 'static) -> RpcResult {
    let started=Instant::now();
    let context=Context::submit(identity);
    let received={
        let c=core.lock().unwrap();
        if c.shutdown.is_requested() { return Err(rejected("unavailable","core is shutting down; commit not admitted")); }
        c.committer.enqueue_context(core,bytes,Box::new(prepare),false,false,started,context,canonical,durability==Durability::Durable)?
    };
    received.await.map_err(|_| indeterminate("workspace committer stopped after admission; inspect state before retrying"))?
}
pub(crate) async fn submit_operational(core:&Shared,bytes:usize,control:bool,identity:Identity,prepare:impl FnOnce(&Core)->Result<Plan,RpcError>+Send+'static)->RpcResult {
    let started=Instant::now();
    let context=Context::submit(identity);
    let received={let c=core.lock().unwrap();if c.shutdown.is_requested(){return Err(rejected("unavailable","core stopping; operational commit not admitted"));}c.committer.enqueue_context(core,bytes,Box::new(move|c,_store|prepare(c)),control,true,started,context,false,false)?};
    received.await.map_err(|_|indeterminate("operational committer stopped after admission; inspect, never replay"))?
}
/// Stop admission before waiting. At expiry, queued work is definitely not attempted;
/// a write already dispatched to the blocking pool remains indeterminate and is never replayed.
pub(crate) async fn shutdown(core:&Shared,grace:std::time::Duration) -> Drain {
    let (slots,control_slots,mut progress,receivers,cancel)={
        let c=core.lock().unwrap(); let committer=&c.committer;
        committer.slots.close();committer.control_slots.close();committer.operational_slots.close();
        (committer.slots.clone(),committer.control_slots.clone(),committer.progress.subscribe(),[committer.receiver.clone(),committer.control_receiver.clone()],committer.cancel_queued.clone())
    };
    let pending=||REQUESTS-slots.available_permits()+CONTROL_REQUESTS-control_slots.available_permits();
    let drained=tokio::time::timeout(grace,async {
        while pending()!=0 { if progress.changed().await.is_err() { break; } }
        let store=core.lock().unwrap().store.committed_copy();
        match tokio::task::spawn_blocking(move ||store.flush_deferred()).await {
            Ok(Ok(()))=>true,
            Ok(Err(error))=>{eprintln!("vqro: workspace shutdown flush unconfirmed: {error}; do not replay");false},
            Err(error)=>{eprintln!("vqro: workspace shutdown writer stopped: {error}; do not replay");false},
        }
    }).await.is_ok_and(|flushed|flushed) && pending()==0;
    if drained { return Drain { completed:true,rejected:0,active:0 }; }
    cancel.store(true,Ordering::Release);
    let mut rejected_count=0;
    for receiver in receivers {
        if let Ok(mut receiver)=tokio::time::timeout(std::time::Duration::from_millis(100),receiver.lock()).await {
            receiver.close();
            while let Ok(item)=receiver.try_recv() {
                let _=item.value.receipt.send(Err(rejected("unavailable","shutdown deadline before commit started; no effect")));
                rejected_count+=1;
            }
        }
    }
    Drain { completed:false,rejected:rejected_count,active:pending() }
}
enum Written {
    Workspace(crate::store::Store,Result<Arc<crate::store::Txn>,RpcError>),
    Operational(Box<crate::operational::Domain>,Result<Arc<crate::operational::Transaction>,RpcError>,bool),
}
async fn run(core:Weak<Mutex<Core>>, queue:Receiver,control_queue:Receiver,cancel:Arc<AtomicBool>,sink:crate::commit_timing::Sink) {
    let(mut normal_open,mut control_open,mut control_burst)=(true,true,0usize);
    let mut diagnostics=crate::commit_timing::Reporter::new(sink);
    let mut pending=std::collections::VecDeque::new();
    loop {
        let(item,control)=if let Some(item)=pending.pop_front(){
            let control=if control_burst<4 {control_queue.lock().await.try_recv().ok()}else{None};
            if let Some(control)=control{pending.push_front(item);(Some(control),true)}else{(Some(item),false)}
        }else if control_burst>=4 {
            tokio::select! {biased;
                item=async {queue.lock().await.recv().await},if normal_open=>(item,false),
                item=async {control_queue.lock().await.recv().await},if control_open=>(item,true),
                else=>break,
            }
        }else{
            tokio::select! {biased;
                item=async {control_queue.lock().await.recv().await},if control_open=>(item,true),
                item=async {queue.lock().await.recv().await},if normal_open=>(item,false),
                else=>break,
            }
        };
        let Some(item)=item else {if control {control_open=false;}else{normal_open=false;}continue;};
        if control {control_burst=control_burst.saturating_add(1);}else{control_burst=0;}
        let mut items=vec![item];
        if !control && items[0].value.groupable {
            while items.len()<REQUESTS && control_queue.lock().await.is_empty(){
                let next=if let Some(item)=pending.pop_front(){Some(item)}else{queue.lock().await.try_recv().ok()};
                let Some(next)=next else{break};
                if !next.value.groupable{pending.push_front(next);break;}
                items.push(next);
            }
        }
        if items.len()>1 {
            match group::run(&core,items,&cancel,&mut diagnostics).await{
                Ok(rest)=>{for item in rest.into_iter().rev(){pending.push_front(item);}},
                Err(())=>{for receiver in [&queue,&control_queue]{let mut receiver=receiver.lock().await;receiver.close();while receiver.try_recv().is_ok(){}}break;},
            }
            continue;
        }
        let item=items.pop().unwrap();
        // Keep both the byte charge and request slot through writing, adoption and hooks.
        let queue::Item {value:Request {canonical,groupable:_,prepare,receipt,_slot,op_charge,started,context},charge}=item;
        let mut attempt=Attempt {receipt:Some(receipt),completion:Some(_slot),charge:Some(charge),op_charge,
            trace:crate::commit_timing::Trace::new(started,context,&mut diagnostics)};
        if cancel.load(Ordering::Acquire) { attempt.complete(Err(rejected("unavailable","shutdown before commit started; no effect"))); continue; }
        let Some(core) = core.upgrade() else { attempt.complete(Err(rejected("unavailable", "core stopped before commit"))); continue; };
        let prepared = {
            let c = core.lock().unwrap();
            prepare(&c,&c.store).map(|plan| {let store=if matches!(&plan.action,Action::Operational{..}) {None}else{Some(c.store.committed_copy())};(store,plan)})
        };
        let (mut store, plan) = match prepared {
            Ok(work) => work,
            Err(err) => { attempt.complete(Err(err)); continue; }
        };
        let expanded_bytes=match &plan.action {
            Action::Apply {author,attribution,on_behalf_of,note,ops,..}=>crate::limits::encoded_bytes(ops).saturating_add(crate::limits::encoded_bytes(&(author,attribution,on_behalf_of.as_deref(),note))),
            Action::Revert {author,attribution,on_behalf_of,txn}=>store.as_ref().unwrap().revert_bytes(*txn).unwrap_or(0).saturating_add(crate::limits::encoded_bytes(&(author,attribution,on_behalf_of.as_deref(),format!("revert {txn}")))),
            Action::Operational {author,attribution,on_behalf_of,note,ops,..}=>crate::limits::encoded_bytes(ops).saturating_add(crate::limits::encoded_bytes(&(author,attribution,on_behalf_of.as_deref(),note))),
        };
        let resized=attempt.charge.as_mut().unwrap().try_resize(expanded_bytes.max(256));
        let resized=resized.and_then(|_|match &mut attempt.op_charge {Some(charge)=>charge.try_resize(expanded_bytes.max(256)),None=>Ok(())});
        if let Err(error)=resized {
            attempt.complete(Err(rejected(if error==queue::QueueError::Closed {"unavailable"} else {"overloaded"},format!("expanded workspace mutation ({expanded_bytes} bytes) was not dispatched: {error}"))));
            continue;
        }
        let after_adopt = plan.after_adopt;
        let durability=match &plan.action {Action::Apply {durability,..}=>Some(*durability),_=>None};
        // Candidate cloning, CAS/validation, size accounting, encoding and all filesystem
        // operations run on a blocking thread without the core mutex or an async worker.
        let persist_started=Instant::now();
        let writer = {
            let c=core.lock().unwrap();
            if let Action::Operational {domain,..}=&plan.action {
                if plan.owner.as_ref().and_then(|owner|owner.extension()).is_none_or(|owner|owner.name!=domain.owner) {attempt.complete(Err(rejected("forbidden","operational commit requires its verified extension owner")));continue;}
            }
            if let Err(error)=crate::principal::check_lifetime(&c,plan.owner.as_ref()) { attempt.complete(Err(error)); continue; }
            let epoch=c.epoch.clone();let generation=plan.owner.as_ref().and_then(|owner|owner.extension()).map(|owner|owner.generation).unwrap_or(0);
            // Irreversible writer admission and lifetime retirement share this mutex. After
            // this point the candidate MUST be adopted/reported normally, even if its owner exits.
            attempt.trace.begin(Stage::Persist);
            tokio::task::spawn_blocking(move || {
                let started=Instant::now();
                let (written,io)=crate::commit_timing::capture_io(|| match plan.action {
                    Action::Apply { durability, author, attribution, on_behalf_of, note, ops } => {
                        let mut store=store.take().unwrap();
                        let result=match durability {
                            Durability::Durable=>store.apply_context(&author,on_behalf_of.as_deref(),attribution,note,ops),
                            Durability::Deferred=>store.apply_deferred_context(&author,on_behalf_of.as_deref(),attribution,note,ops),
                        };
                        Written::Workspace(store,result)
                    },
                    Action::Revert { author, attribution, on_behalf_of, txn } => {let mut store=store.take().unwrap();let result=store.revert_context(&author,on_behalf_of.as_deref(),attribution,txn);Written::Workspace(store,result)},
                    Action::Operational {mut domain,author,attribution,on_behalf_of,note,ops,control}=>{
                        let registration=ops.is_none();
                        let attribution=crate::operational::Attribution {author,context:attribution.recorded(),on_behalf_of:on_behalf_of.as_deref().map(str::to_owned),epoch,generation};
                        let result=match ops {Some(ops)=>domain.apply(attribution,note,ops,control),None=>domain.register(attribution)};
                        Written::Operational(domain,result,registration)
                    },
                });
                (written,io,started.elapsed())
            })
        };
        let written=writer.await;
        attempt.trace.end(Stage::Persist,persist_started.elapsed());
        let written = match written {
            Ok((written,io,persist)) => { attempt.trace.times.io=io; attempt.trace.times.persist=persist; written },
            Err(err) => {
                // A panicking writer may already have renamed. Never roll back/replay or
                // continue from possibly stale memory; fail closed until core restart.
                attempt.complete(Err(indeterminate(format!("workspace writer stopped: {err}; restart required"))));
                for receiver in [&queue,&control_queue] {let mut receiver=receiver.lock().await;receiver.close();while let Ok(item)=receiver.try_recv(){drop(item);}}
                break;
            }
        };
        attempt.trace.begin(Stage::Adopt);
        let adopt_started=Instant::now();
        let mut deferred_flush=None;
        let (result,adopted)=match written {
            Written::Workspace(mut store,result)=>{
                let adopted=result.is_ok()||result.as_ref().is_err_and(|e|e.kind()=="durability_unconfirmed");
                // Capture the writer fence BEFORE releasing a stopped core's store. Even a
                // late deferred adoption must fence replacement startup until its flush ends.
                if adopted && durability==Some(Durability::Deferred) {deferred_flush=Some(store.committed_copy());}
                let(result,retired)={let mut c=core.lock().unwrap();if c.shutdown.is_stopped(){store.release_state();}
                    let retired=if adopted {Some(std::mem::replace(&mut c.store,store))}else{None};
                    let result=c.finish_txn(result).map(|txn|{let mut value=Core::txn_summary(&txn);c.extension_names.changes(&mut value,canonical);value});
                    (result,retired)};
                drop(retired);(result,adopted)
            },
            Written::Operational(mut domain,result,registration)=>{
                let adopted=result.is_ok()||result.as_ref().is_err_and(|e|e.kind()=="durability_unconfirmed");
                let(result,retired)={let mut c=core.lock().unwrap();if c.shutdown.is_stopped(){domain.release_state();}
                    c.finish_operational(*domain,result,registration)};
                drop(retired);(result,adopted)
            },
        };
        attempt.trace.end(Stage::Adopt,adopt_started.elapsed());
        attempt.trace.begin(Stage::Hook);
        let hook_started=Instant::now();
        if adopted { if let Some(hook) = after_adopt { hook(&core); } }
        attempt.trace.end(Stage::Hook,hook_started.elapsed());
        if let Some(store)=deferred_flush {
            let weak=Arc::downgrade(&core);
            store.defer_flush(move |error| {
                if let Some(core)=weak.upgrade() {
                    let mut c=core.lock().unwrap();
                    c.emit("persistence.error",serde_json::json!({"scope":"workspace","durability":"deferred","message":error.message,"error":error}));
                    c.emit("notify",serde_json::json!({"author":"vqro","style":"warn","text":format!("could not save view state: {}; a later change or shutdown can attempt saving it",error.message)}));
                }
            });
        }
        let result=result.map(|mut reply| {if let Some(durability)=durability {reply["durability"]=serde_json::json!(durability);}reply});
        attempt.complete(result);
    }
}

#[cfg(test)]
#[path="commit/group_tests.rs"]
mod group_tests;

#[cfg(test)]
mod tests {
    use super::*;
    fn core() -> Shared {
        Arc::new(Mutex::new(Core::new(crate::store::Store::in_memory(), None, "unused".into(), false).unwrap()))
    }
    fn prepare() -> Prepare {
        Box::new(|_| Ok(Plan { owner:None, action:Action::Apply { durability:Durability::Durable, author:"test".into(), attribution:crate::principal::Attribution::default(), on_behalf_of:None, note:None, ops:Vec::new() }, after_adopt:None }))
    }
    fn observed_worker(core:&Shared)->(tokio::task::JoinHandle<()>,oneshot::Receiver<String>) {
        let (sent,line)=oneshot::channel();let mut sent=Some(sent);
        let sink=crate::commit_timing::Sink::test_writer(move |text| {
            if let Some(sent)=sent.take() {let _=sent.send(text.to_owned());} Ok(())
        });
        let (normal,control,cancel)={let c=core.lock().unwrap();
            let normal=c.committer.start.lock().unwrap().take().unwrap();
            (normal,c.committer.control_receiver.clone(),c.committer.cancel_queued.clone())};
        (tokio::spawn(run(Arc::downgrade(core),normal,control,cancel,sink)),line)
    }
    fn stage_plan(hook:Option<fn(&Shared)>)->Prepare {
        Box::new(move |_| Ok(Plan {owner:None,after_adopt:hook,action:Action::Apply {
            durability:Durability::Durable,author:"fixture".into(),attribution:crate::principal::Attribution::default(),on_behalf_of:None,note:None,
            ops:vec![Op::Set {key:"doc/active-stage".into(),value:serde_json::json!(1),expect:None}],
        }}))
    }

    fn inject_persist_stage(store:&mut crate::store::Store,writer:crate::store::DurableWriter) {
        store.set_history_publisher(writer);
    }

    #[test]
    fn persist_stage_injection_targets_history_before_main() {
        let root=tempfile::tempdir().unwrap();let path=root.path().join("workspace.json");
        let mut store=crate::store::Store::open(path.clone()).unwrap();
        let calls=Arc::new(Mutex::new(Vec::new()));
        store.set_history_publisher(Arc::new(crate::store::write_atomic));
        store.set_writer(Arc::new({let calls=calls.clone();move |path,bytes| {
            calls.lock().unwrap().push("main");crate::store::write_atomic(path,bytes)
        }}));
        inject_persist_stage(&mut store,Arc::new({let calls=calls.clone();move |written,bytes| {
            calls.lock().unwrap().push(if written==path {"injected-main"}else{"injected-history"});
            crate::store::write_atomic(written,bytes)
        }}));
        store.apply("fixture",None,vec![Op::Set {key:"doc/active-stage".into(),value:serde_json::json!(1),expect:None}]).unwrap();
        assert_eq!(*calls.lock().unwrap(),vec!["injected-history","main"],
            "persist stage injection must target history before main publication");
    }

    #[tokio::test]
    async fn admitted_request_keeps_identity_and_submit_timestamp_without_payload() {
        let core=core();let (_worker,line)=observed_worker(&core);
        let context=Context::submit(Identity::rpc(42,&serde_json::json!(314)));
        let prepare:Prepare=Box::new(|_|Ok(Plan {owner:None,after_adopt:None,action:Action::Apply {
            durability:Durability::Durable,author:"private-author".into(),attribution:crate::principal::Attribution::default(),on_behalf_of:None,
            note:Some("private-note".into()),ops:vec![Op::Set {key:"doc/private-key".into(),value:serde_json::json!("private-value"),expect:None}],
        }}));
        let receipt=core.lock().unwrap().committer.enqueue_context(&core,256,Box::new(move|c,_store|prepare(c)),false,false,
            Instant::now()-std::time::Duration::from_secs(2),context,false,false).unwrap();
        assert!(receipt.await.unwrap().is_ok());
        let line=tokio::time::timeout(std::time::Duration::from_secs(2),line).await.unwrap().unwrap();
        assert!(line.contains("conn=42 req=314"),"{line}");
        let stamp=line.split_whitespace().find_map(|part|part.strip_prefix("ts_unix_ms=")).unwrap();
        assert!(stamp.parse::<u64>().unwrap()>0);
        for private in ["private-author","private-note","private-key","private-value"] {assert!(!line.contains(private),"{line}");}
        assert!(line.len()+1<=400);
    }

    #[tokio::test]
    async fn abandoned_persist_names_the_active_stage_without_waiting_for_writer() {
        let scratch=std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join(".run");
        std::fs::create_dir_all(&scratch).unwrap();
        let directory=tempfile::Builder::new().prefix("stage-").tempdir_in(scratch).unwrap().keep();
        let mut store=crate::store::Store::open(directory.join("workspace.json")).unwrap();
        let gate=Arc::new((Mutex::new(false),std::sync::Condvar::new()));
        struct Release(Arc<(Mutex<bool>,std::sync::Condvar)>);
        impl Drop for Release {fn drop(&mut self){*self.0.0.lock().unwrap()=true;self.0.1.notify_all();}}
        let _release=Release(gate.clone());
        let entered=Arc::new(tokio::sync::Notify::new());
        inject_persist_stage(&mut store,Arc::new({let gate=gate.clone();let entered=entered.clone();move |_,_| {
            entered.notify_one();let mut released=gate.0.lock().unwrap();
            while !*released {released=gate.1.wait(released).unwrap();} Ok(())
        }}));
        let core=Arc::new(Mutex::new(Core::new(store,None,"unused".into(),false).unwrap()));
        let (worker,line)=observed_worker(&core);
        let receipt=core.lock().unwrap().committer.enqueue_since(&core,256,stage_plan(None),false,false,
            Instant::now()-std::time::Duration::from_secs(2)).unwrap();
        tokio::time::timeout(std::time::Duration::from_secs(2),entered.notified()).await.unwrap();
        worker.abort();assert!(worker.await.unwrap_err().is_cancelled());
        assert!(receipt.await.is_err());
        let line=tokio::time::timeout(std::time::Duration::from_secs(2),line).await.unwrap().unwrap();
        assert!(line.contains("slow=persist"),"{line}");
        assert!(line.contains("active=persist"),"{line}");
        assert!(line.len()+1<=400);
    }

    #[tokio::test]
    async fn abandoned_hook_names_the_active_stage_without_changing_unwind() {
        fn fail(_: &Shared) {panic!("injected hook abandonment");}
        let core=core();let (worker,line)=observed_worker(&core);
        let receipt=core.lock().unwrap().committer.enqueue_since(&core,256,stage_plan(Some(fail)),false,false,
            Instant::now()-std::time::Duration::from_secs(2)).unwrap();
        assert!(worker.await.unwrap_err().is_panic());
        assert!(receipt.await.is_err());
        let line=tokio::time::timeout(std::time::Duration::from_secs(2),line).await.unwrap().unwrap();
        assert!(line.contains("slow=hook"),"{line}");
        assert!(line.contains("active=hook"),"{line}");
        assert_eq!(core.lock().unwrap().store.entries()["doc/active-stage"].value,serde_json::json!(1));
    }

    #[tokio::test]
    async fn blocked_diagnostics_cannot_hold_receipts_permits_next_commit_or_shutdown() {
        fn change(value:u64)->Prepare {
            Box::new(move |_| Ok(Plan {owner:None,after_adopt:None,action:Action::Apply {
                durability:Durability::Durable,author:"fixture".into(),attribution:crate::principal::Attribution::default(),on_behalf_of:None,note:None,
                ops:vec![Op::Set {key:"doc/blocked-log".into(),value:serde_json::json!(value),expect:None}],
            }}))
        }
        let core=core();
        let (entered,waiting)=oneshot::channel();
        let mut entered=Some(entered);
        let (release,blocked)=std::sync::mpsc::channel();
        let writing=Arc::new(AtomicBool::new(false));
        let flag=writing.clone();
        core.lock().unwrap().committer.diagnostics=crate::commit_timing::Sink::test_writer(move |_| {
            flag.store(true,Ordering::Release);
            if let Some(entered)=entered.take() {let _=entered.send(());}
            let _=blocked.recv(); // Never released during any progress/shutdown assertion.
            flag.store(false,Ordering::Release);
            Ok(())
        });
        let first=core.lock().unwrap().committer.enqueue_since(&core,256,change(0),false,false,
            Instant::now()-std::time::Duration::from_secs(2)).unwrap();
        assert!(first.await.unwrap().is_ok());
        tokio::time::timeout(std::time::Duration::from_secs(2),waiting).await.unwrap().unwrap();
        {let c=core.lock().unwrap();assert_eq!(c.committer.pending(),0);assert_eq!(c.committer.sender.used_bytes(),0);}
        tokio::time::timeout(std::time::Duration::from_secs(2),async {
            for value in 1..=8 {
                let receipt=core.lock().unwrap().committer.enqueue(&core,256,change(value)).unwrap();
                assert!(receipt.await.unwrap().is_ok());
            }
            assert!(writing.load(Ordering::Acquire));
            let drain=shutdown(&core,std::time::Duration::from_millis(100)).await;
            assert!(drain.completed);assert_eq!(drain.active,0);
        }).await.expect("blocked sink stalled committer or shutdown");
        assert!(writing.load(Ordering::Acquire));
        let _=release.send(()); // Cleanup only, not a prerequisite for the tested progress.
    }

    #[tokio::test]
    async fn slow_persist_still_adopts_and_completes_the_same_receipt() {
        let directory=tempfile::tempdir().unwrap();
        let path=directory.path().join("workspace.json");
        let mut store=crate::store::Store::open(path.clone()).unwrap();
        store.set_writer(Arc::new(|path,bytes| {
            std::thread::sleep(std::time::Duration::from_millis(1010));
            crate::store::write_atomic(path,bytes)
        }));
        let core=Arc::new(Mutex::new(Core::new(store,None,"unused".into(),false).unwrap()));
        let result=submit(&core,256,Identity::default(),move |_,_| Ok(Plan {
            owner:None, after_adopt:None,
            action:Action::Apply {durability:Durability::Durable,author:"fixture".into(),attribution:crate::principal::Attribution::default(),
                on_behalf_of:None,note:None,ops:vec![Op::Set {key:"doc/timing".into(),value:serde_json::json!(1),expect:None}]},
        })).await;
        assert!(result.is_ok(),"{result:?}");
        assert_eq!(core.lock().unwrap().store.entries()["doc/timing"].value,serde_json::json!(1));
        assert_eq!(crate::store::Store::open(path).unwrap().entries()["doc/timing"].value,serde_json::json!(1));
    }

    #[test]
    fn operational_normal_leaves_workspace_and_control_count_and_byte_headroom() {
        let core=core();let c=core.lock().unwrap();let receiver=c.committer.start.lock().unwrap().take().unwrap();let mut receiver=receiver.try_lock().unwrap();let mut controls=c.committer.control_receiver.try_lock().unwrap();
        for _ in 0..OPERATIONAL_REQUESTS {drop(c.committer.enqueue_kind(&core,256,prepare(),false,true).unwrap());}
        assert_eq!(c.committer.enqueue_kind(&core,256,prepare(),false,true).unwrap_err().kind(),"overloaded");
        for _ in OPERATIONAL_REQUESTS..REQUESTS {drop(c.committer.enqueue(&core,256,prepare()).unwrap());}
        for _ in 0..CONTROL_REQUESTS {drop(c.committer.enqueue_kind(&core,256,prepare(),true,true).unwrap());}
        assert_eq!(c.committer.pending(),REQUESTS+CONTROL_REQUESTS);
        receiver.close();controls.close();while let Ok(item)=receiver.try_recv(){drop(item);}while let Ok(item)=controls.try_recv(){drop(item);}assert_eq!(c.committer.pending(),0);
        let core=super::tests::core();let c=core.lock().unwrap();let receiver=c.committer.start.lock().unwrap().take().unwrap();let mut receiver=receiver.try_lock().unwrap();let mut controls=c.committer.control_receiver.try_lock().unwrap();
        drop(c.committer.enqueue_kind(&core,OPERATIONAL_BYTES,prepare(),false,true).unwrap());
        assert!(c.committer.enqueue_kind(&core,256,prepare(),false,true).is_err());
        drop(c.committer.enqueue(&core,BYTES-OPERATIONAL_BYTES,prepare()).unwrap());
        drop(c.committer.enqueue_kind(&core,CONTROL_BYTES,prepare(),true,true).unwrap());
        assert_eq!(c.committer.sender.used_bytes(),BYTES);assert_eq!(c.committer.control_sender.used_bytes(),CONTROL_BYTES);
        receiver.close();controls.close();while let Ok(item)=receiver.try_recv(){drop(item);}while let Ok(item)=controls.try_recv(){drop(item);}
    }
    #[tokio::test]
    async fn ready_control_priority_is_bounded_and_normal_fifo_still_progresses() {
        let core=core();let mut receipts=Vec::new();
        {let c=core.lock().unwrap();
            for (control,count,label) in [(false,2,"n"),(true,8,"c")] {for n in 0..count {
                let author=format!("{label}{n}");let key=format!("doc/{author}");
                let prepare=Box::new(move|_:&Core|Ok(Plan {owner:None,action:Action::Apply {durability:Durability::Durable,author,attribution:crate::principal::Attribution::default(),on_behalf_of:None,note:None,ops:vec![Op::Set {key,value:serde_json::json!(1),expect:None}]},after_adopt:None}));
                receipts.push(c.committer.enqueue_kind(&core,512,prepare,control,false).unwrap());
            }}
        }
        for receipt in receipts {receipt.await.unwrap().unwrap();}
        let c=core.lock().unwrap();let mut authors=c.store.history(20).iter().map(|txn|txn.author.clone()).collect::<Vec<_>>();authors.reverse();
        assert_eq!(authors,["c0","c1","c2","c3","n0","c4","c5","c6","c7","n1"]);
    }
    #[tokio::test]
    async fn operational_owner_retires_at_the_existing_writer_dispatch_linearization() {
        for dispatched in [false,true] {
            let root=Arc::new(tempfile::tempdir().unwrap());let token_path=root.path().join("owner.token");
            let mut store=crate::store::Store::open_locked(root.path().join("workspace.json")).unwrap();
            let (python, leading)=crate::program::python().expect("owner fixture requires the configured Python 3 interpreter");
            let mut argv=vec![serde_json::json!(python)];
            argv.extend(leading.into_iter().map(|arg|serde_json::json!(arg)));
            argv.extend([serde_json::json!(std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/managed_identity.py")),serde_json::json!(&token_path)]);
            store.apply("fixture",None,vec![Op::Set {key:"extension/owner".into(),value:serde_json::json!({"enabled":true,"argv":argv}),expect:None}]).unwrap();
            let core=Arc::new(Mutex::new(Core::new(store,Some(root.path().into()),root.path().join("p"),false).unwrap()));
            let gate=Arc::new((Mutex::new(false),std::sync::Condvar::new()));
            struct Release(Arc<(Mutex<bool>,std::sync::Condvar)>);impl Drop for Release{fn drop(&mut self){*self.0.0.lock().unwrap()=true;self.0.1.notify_all();}}
            let _release=Release(gate.clone());let entered=Arc::new(tokio::sync::Notify::new());
            let writer:crate::store::DurableWriter=Arc::new({let gate=gate.clone();let entered=entered.clone();let root=root.clone();move|path,bytes| {
                let _keep=&root;let value:serde_json::Value=serde_json::from_slice(bytes).unwrap();
                let block=if dispatched {value["last"]["note"]=="claim"}else{value["entries"].get("doc/block").is_some()};
                if block {entered.notify_one();let mut open=gate.0.lock().unwrap();while !*open {open=gate.1.wait(open).unwrap();}}
                crate::store::write_atomic(path,bytes)
            }});
            if dispatched {core.lock().unwrap().configure_operational_writer(writer).unwrap();}else{core.lock().unwrap().configure_workspace_writer(writer).unwrap();}
            core.lock().unwrap().manifest_catalog.root=root.path().join("empty");crate::ext::reconcile(&core);
            let until=std::time::Instant::now()+std::time::Duration::from_secs(5);
            let owner=loop {if let Ok(token)=std::fs::read_to_string(&token_path) {if let Some(owner)=crate::ext::authenticate(&core.lock().unwrap(),"owner",&token){break owner;}}assert!(std::time::Instant::now()<until,"owner fixture did not export a token; supervisor state: {}",core.lock().unwrap().exts["owner"].to_json());tokio::time::sleep(std::time::Duration::from_millis(5)).await;};
            let registration_owner=owner.clone();submit_operational(&core,256,true,Identity::default(),move|c|Ok(Plan {owner:Some(crate::principal::CallerLifetime::Extension(registration_owner.clone())),action:Action::Operational {domain:Box::new(c.operational.prepare("state",&registration_owner.name,None)?),author:"ext:owner".into(),attribution:crate::principal::Attribution::default(),on_behalf_of:None,note:None,ops:None,control:true},after_adopt:None})).await.unwrap();
            let blocker=if !dispatched {let c=core.lock().unwrap();Some(c.committer.enqueue(&core,512,Box::new(|_|Ok(Plan {owner:None,action:Action::Apply {durability:Durability::Durable,author:"fixture".into(),attribution:crate::principal::Attribution::default(),on_behalf_of:None,note:None,ops:vec![Op::Set {key:"doc/block".into(),value:serde_json::json!(1),expect:None}]},after_adopt:None}))).unwrap())}else{None};
            if !dispatched {tokio::time::timeout(std::time::Duration::from_secs(2),entered.notified()).await.unwrap();}
            let c=core.clone();let owner2=owner.clone();let request=tokio::spawn(async move {submit_operational(&c,512,true,Identity::default(),move|c|Ok(Plan {owner:Some(crate::principal::CallerLifetime::Extension(owner2.clone())),action:Action::Operational {domain:Box::new(c.operational.prepare("state",&owner2.name,None)?),author:"ext:owner".into(),attribution:crate::principal::Attribution::default(),on_behalf_of:None,note:Some("claim".into()),ops:Some(vec![Op::Set {key:"operational/state/a".into(),value:serde_json::json!({"phase":"claimed"}),expect:Some(0)}]),control:true},after_adopt:None})).await});
            if dispatched {tokio::time::timeout(std::time::Duration::from_secs(2),entered.notified()).await.unwrap();}else{let until=std::time::Instant::now()+std::time::Duration::from_secs(2);while core.lock().unwrap().committer.pending()<2 {assert!(std::time::Instant::now()<until,"operational request not queued");tokio::task::yield_now().await;}}
            crate::ext::stop_all(&core);assert!(!owner.is_live());*gate.0.lock().unwrap()=true;gate.1.notify_all();
            if let Some(blocker)=blocker {blocker.await.unwrap().unwrap();}
            let result=request.await.unwrap();if dispatched {result.unwrap();}else{assert_eq!(result.unwrap_err().kind(),"stale_generation");}
            assert_eq!(core.lock().unwrap().operational.get("state").unwrap().entries.contains_key("operational/state/a"),dispatched);
            crate::ext::shutdown(&core).await;
        }
    }
    #[test]
    fn cancelled_receipts_and_dequeued_work_keep_the_byte_budget_until_completion() {
        let core = core(); let c = core.lock().unwrap();
        // Hold the receiver manually: test admission bookkeeping without performing effects.
        let receiver=c.committer.start.lock().unwrap().take().unwrap();
        let mut receiver=receiver.try_lock().unwrap();
        drop(c.committer.enqueue(&core, BYTES, prepare()).unwrap());
        assert_eq!(c.committer.sender.used_bytes(), BYTES);
        assert_eq!(c.committer.pending(), 1);
        let item = receiver.try_recv().unwrap();
        let err = c.committer.enqueue(&core, 256, prepare()).unwrap_err();
        assert_eq!(err.kind(), "overloaded");
        assert_eq!(err.data.unwrap()["outcome"], "rejected");
        assert_eq!(c.committer.pending(), 1);
        drop(item);
        assert_eq!(c.committer.pending(), 0);
        assert_eq!(c.committer.sender.used_bytes(), 0);
        drop(c.committer.enqueue(&core, BYTES, prepare()).unwrap());
        receiver.close();
        while let Ok(item)=receiver.try_recv() { drop(item); }
        assert_eq!(c.committer.pending(), 0);
        assert_eq!(c.committer.enqueue(&core, 256, prepare()).unwrap_err().kind(), "unavailable");
        assert!(c.store.entries().is_empty());
    }
    #[tokio::test]
    async fn shutdown_deadline_rejects_queued_work_but_never_claims_active_write_failed() {
        let root=Arc::new(tempfile::Builder::new().prefix("pcq").tempdir().unwrap());
        assert_eq!(root.path().parent(), Some(std::env::temp_dir().as_path()), "fixture must respect the platform temp directory");
        let store=crate::store::Store::open_locked(root.path().join("workspace.json")).unwrap();
        let core=Arc::new(Mutex::new(Core::new(store,None,root.path().join("s"),false).unwrap()));
        let gate=Arc::new((Mutex::new(false),std::sync::Condvar::new()));
        struct Release(Arc<(Mutex<bool>,std::sync::Condvar)>);
        impl Drop for Release { fn drop(&mut self) { *self.0.0.lock().unwrap()=true; self.0.1.notify_all(); } }
        let _release=Release(gate.clone());
        let entered=Arc::new(tokio::sync::Notify::new());
        core.lock().unwrap().configure_workspace_writer(Arc::new({let gate=gate.clone();let entered=entered.clone();let root=root.clone();move|path,bytes| {
            let _keep=&root;entered.notify_one();let mut open=gate.0.lock().unwrap();while !*open {open=gate.1.wait(open).unwrap();}crate::store::write_atomic(path,bytes)
        }})).unwrap();
        fn hook(core:&Shared) { core.lock().unwrap().safe_mode=true; }
        let plan=||Box::new(|_:&Core|Ok(Plan { owner:None, action:Action::Apply { durability:Durability::Durable,author:"test".into(),attribution:crate::principal::Attribution::default(),on_behalf_of:None,note:None,ops:vec![Op::Set {key:"doc/queued".into(),value:serde_json::json!(1),expect:None}] },after_adopt:Some(hook) })) as Prepare;
        let first=core.lock().unwrap().committer.enqueue(&core,256,plan()).unwrap();
        tokio::time::timeout(std::time::Duration::from_secs(2),entered.notified()).await.unwrap();
        let second=core.lock().unwrap().committer.enqueue(&core,256,plan()).unwrap();
        let drained=shutdown(&core,std::time::Duration::from_millis(20)).await;
        assert!(!drained.completed);assert_eq!(drained.rejected,1);assert_eq!(drained.active,1);
        let error=second.await.unwrap().unwrap_err();assert_eq!(error.data.unwrap()["outcome"],"rejected");
        assert_eq!(core.lock().unwrap().committer.enqueue(&core,256,plan()).unwrap_err().kind(),"unavailable");
        { let mut c=core.lock().unwrap();c.store.release_state();c.shutdown.finish(); }
        assert!(crate::store::Store::open_locked_within(root.path().join("workspace.json"),std::time::Duration::ZERO).is_err(),"late writer still owns the fence after endpoint shutdown");
        *gate.0.lock().unwrap()=true;gate.1.notify_all();
        first.await.unwrap().unwrap();
        assert!(core.lock().unwrap().safe_mode,"late active completion must still run adoption hook");
        let replacement=crate::store::Store::open_locked(root.path().join("workspace.json"));
        assert!(replacement.is_ok(),"late adoption must not re-pin the stopped core's fence: {:?}",replacement.as_ref().err());
        assert_eq!(crate::store::Store::open(root.path().join("workspace.json")).unwrap().history(10).len(),1,"queued work must never be replayed");
    }
    #[tokio::test]
    async fn shutdown_waits_for_deferred_io_even_with_zero_pending_requests() {
        let root=tempfile::tempdir().unwrap();let path=root.path().join("workspace.json");
        let mut store=crate::store::Store::open(path.clone()).unwrap();
        let gate=Arc::new((Mutex::new(false),std::sync::Condvar::new()));let entered=Arc::new(tokio::sync::Notify::new());
        struct Release(Arc<(Mutex<bool>,std::sync::Condvar)>);impl Drop for Release {fn drop(&mut self) {*self.0.0.lock().unwrap()=true;self.0.1.notify_all();}}
        let _release=Release(gate.clone());
        store.set_writer(Arc::new({let gate=gate.clone();let entered=entered.clone();move|path,bytes| {
            entered.notify_one();let mut open=gate.0.lock().unwrap();while !*open {open=gate.1.wait(open).unwrap();}
            crate::store::write_atomic(path,bytes)
        }}));
        let core=Arc::new(Mutex::new(Core::new(store,None,"unused".into(),false).unwrap()));
        submit(&core,256,Identity::default(),|_,_|Ok(Plan {owner:None,after_adopt:None,action:Action::Apply {
            durability:Durability::Deferred,author:"fixture".into(),attribution:Default::default(),on_behalf_of:None,note:None,
            ops:vec![Op::Set {key:"doc/flush".into(),value:serde_json::json!(1),expect:None}],
        }})).await.unwrap();
        tokio::time::timeout(std::time::Duration::from_secs(3),entered.notified()).await.unwrap();
        assert_eq!(core.lock().unwrap().committer.pending(),0);
        // Await the shutdown future itself, not a spawned task that might never be scheduled.
        // With no admitted requests left, only the deferred persistence barrier can time out.
        assert!(!shutdown(&core,std::time::Duration::from_millis(20)).await.completed);
        *gate.0.lock().unwrap()=true;gate.1.notify_all();
        assert!(shutdown(&core,std::time::Duration::from_secs(3)).await.completed);
        assert_eq!(crate::store::Store::open(path).unwrap().entries()["doc/flush"].value,serde_json::json!(1));
    }

    #[tokio::test(flavor="multi_thread",worker_threads=2)]
    async fn late_deferred_flush_keeps_its_fence_after_shutdown_deadline() {
        static HOOK:std::sync::OnceLock<(tokio::sync::Notify,Mutex<bool>,std::sync::Condvar)>=std::sync::OnceLock::new();
        fn hook(_: &Shared) {
            let gate=HOOK.get().unwrap();gate.0.notify_one();let mut open=gate.1.lock().unwrap();
            while !*open {open=gate.2.wait(open).unwrap();}
        }
        let gate=HOOK.get_or_init(||(tokio::sync::Notify::new(),Mutex::new(false),std::sync::Condvar::new()));
        let io=Arc::new((tokio::sync::Notify::new(),Mutex::new(false),std::sync::Condvar::new()));
        struct Release(Arc<(tokio::sync::Notify,Mutex<bool>,std::sync::Condvar)>);
        impl Drop for Release {fn drop(&mut self) {
            let gate=HOOK.get().unwrap();*gate.1.lock().unwrap()=true;gate.2.notify_all();
            *self.0.1.lock().unwrap()=true;self.0.2.notify_all();
        }}
        let _release=Release(io.clone());let root=tempfile::tempdir().unwrap();let path=root.path().join("workspace.json");
        let mut store=crate::store::Store::open_locked(path.clone()).unwrap();
        let fence=Arc::downgrade(store.durable_context().1.as_ref().unwrap());
        store.set_writer(Arc::new({let io=io.clone();move|path,bytes| {
            io.0.notify_one();let mut open=io.1.lock().unwrap();while !*open {open=io.2.wait(open).unwrap();}
            crate::store::write_atomic(path,bytes)
        }}));
        let core=Arc::new(Mutex::new(Core::new(store,None,"unused".into(),false).unwrap()));
        let receipt=core.lock().unwrap().committer.enqueue(&core,256,Box::new(|_|Ok(Plan {owner:None,after_adopt:Some(hook),action:Action::Apply {
            durability:Durability::Deferred,author:"fixture".into(),attribution:Default::default(),on_behalf_of:None,note:None,
            ops:vec![Op::Set {key:"doc/late".into(),value:serde_json::json!(1),expect:None}],
        }}))).unwrap();
        tokio::time::timeout(std::time::Duration::from_secs(3),gate.0.notified()).await.unwrap();
        assert!(!shutdown(&core,std::time::Duration::from_millis(20)).await.completed);
        {let mut c=core.lock().unwrap();c.store.release_state();c.shutdown.finish();}
        assert!(crate::store::Store::open_locked_within(path.clone(),std::time::Duration::ZERO).is_err(),"late deferred adoption must retain its original state fence");
        *gate.1.lock().unwrap()=true;gate.2.notify_all();receipt.await.unwrap().unwrap();
        tokio::time::timeout(std::time::Duration::from_secs(3),io.0.notified()).await.unwrap();
        assert!(crate::store::Store::open_locked_within(path.clone(),std::time::Duration::ZERO).is_err());
        *io.1.lock().unwrap()=true;io.2.notify_all();let store=core.lock().unwrap().store.committed_copy();
        tokio::task::spawn_blocking(move||store.flush_deferred()).await.unwrap().unwrap();
        assert!(fence.upgrade().is_none(),"flush barrier returned before writer fence release");
        // Other tests can fork while the fence is open, sharing its OS lock until exec
        // without retaining this Arc. Use startup's existing wait, not a zero-wait probe.
        assert_eq!(crate::store::Store::open_locked(path).unwrap().entries()["doc/late"].value,serde_json::json!(1));
    }

    #[test]
    fn metadata_admission_is_globally_count_bounded_too() {
        let core = core(); let c = core.lock().unwrap();
        let receiver=c.committer.start.lock().unwrap().take().unwrap();
        let mut receiver=receiver.try_lock().unwrap();
        for _ in 0..REQUESTS { drop(c.committer.enqueue(&core, 0, prepare()).unwrap()); }
        assert_eq!(c.committer.pending(), REQUESTS);
        assert_eq!(c.committer.enqueue(&core, 0, prepare()).unwrap_err().kind(), "overloaded");
        let item = receiver.try_recv().unwrap();
        assert_eq!(c.committer.pending(), REQUESTS);
        drop(item);
        drop(c.committer.enqueue(&core, 0, prepare()).unwrap());
        assert_eq!(c.committer.pending(), REQUESTS);
        receiver.close();
        while let Ok(item)=receiver.try_recv() { drop(item); }
        assert_eq!(c.committer.pending(), 0);
    }
}
