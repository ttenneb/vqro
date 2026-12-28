//! Group-only safety controls. Queue readiness is arranged before starting the actual worker;
//! notifications/condition variables hold its shared physical barrier, never timing sleeps.
use super::*;
use serde_json::{Value,json};
use std::sync::Condvar;
use std::time::Duration;

const DEADLINE:Duration=Duration::from_secs(5);
type Receipt=oneshot::Receiver<RpcResult>;

struct Barrier {
    entered:tokio::sync::Notify,
    open:Mutex<bool>,
    wake:Condvar,
    armed:AtomicBool,
}
impl Barrier {
    fn release(&self) { *self.open.lock().unwrap()=true;self.wake.notify_all(); }
}
struct Fixture {
    core:Shared,
    receiver:Option<Receiver>,
    owner:crate::ext::Owner,
    barrier:Arc<Barrier>,
    writes:Arc<Mutex<Vec<Value>>>,
    root:Arc<tempfile::TempDir>,
    base:u64,
}
impl Fixture {
    fn new(block:bool)->Self {
        let root=Arc::new(tempfile::tempdir().unwrap());
        let mut store=crate::store::Store::open_locked(root.path().join("workspace.json")).unwrap();
        store.apply("fixture",None,vec![Op::Set {key:"extension/group-owner".into(),
            value:json!({"enabled":false,"argv":["/not-launched"]}),expect:Some(0)}]).unwrap();
        let base=store.history(1)[0].id;
        let barrier=Arc::new(Barrier {entered:tokio::sync::Notify::new(),open:Mutex::new(false),
            wake:Condvar::new(),armed:AtomicBool::new(block)});
        let writes=Arc::new(Mutex::new(Vec::new()));
        let writer:crate::store::DurableWriter=Arc::new({
            let barrier=barrier.clone();let writes=writes.clone();let root=root.clone();
            move |path,bytes| {
                let _keep=&root;
                writes.lock().unwrap().push(serde_json::from_slice(bytes).unwrap());
                if barrier.armed.swap(false,Ordering::SeqCst) {
                    barrier.entered.notify_one();let mut open=barrier.open.lock().unwrap();
                    while !*open {open=barrier.wake.wait(open).unwrap();}
                }
                crate::store::write_atomic(path,bytes)
            }
        });
        store.set_writer(writer.clone());
        let core=Arc::new(Mutex::new(Core::new(store,Some(root.path().into()),root.path().join("s"),false).unwrap()));
        core.lock().unwrap().manifest_catalog.root=root.path().join("empty-manifests");
        crate::ext::reconcile(&core);
        let owner=crate::ext::activate_test_owner(&core,"group-owner");
        core.lock().unwrap().configure_operational_writer(writer).unwrap();
        let receiver={let c=core.lock().unwrap();let receiver=c.committer.start.lock().unwrap().take().unwrap();receiver};
        Self {core,receiver:Some(receiver),owner,barrier,writes,root,base}
    }
    fn enqueue(&self,bytes:usize,control:bool,operational:bool,groupable:bool,prepare:CandidatePrepare)->Receipt {
        self.core.lock().unwrap().committer.enqueue_context(&self.core,bytes,prepare,control,operational,
            Instant::now(),Context::submit(Identity::default()),false,groupable).unwrap()
    }
    fn apply(&self,key:&str,owner:Option<crate::principal::CallerLifetime>,hook:Option<fn(&Shared)>,durability:Durability)->Receipt {
        let key=key.to_owned();
        self.enqueue(512,false,false,durability==Durability::Durable,Box::new(move |c,_| {
            crate::principal::check_lifetime(c,owner.as_ref())?;
            Ok(Plan {owner,after_adopt:hook,action:Action::Apply {durability,author:key.clone(),
                attribution:Default::default(),on_behalf_of:None,note:None,
                ops:vec![Op::Set {key,value:json!(1),expect:Some(0)}]}})
        }))
    }
    fn start(&mut self)->tokio::task::JoinHandle<()> {
        let receiver=self.receiver.take().unwrap();
        let c=self.core.lock().unwrap();
        tokio::spawn(run(Arc::downgrade(&self.core),receiver,c.committer.control_receiver.clone(),
            c.committer.cancel_queued.clone(),c.committer.diagnostics.clone()))
    }
    async fn entered(&self) {
        tokio::time::timeout(DEADLINE,self.barrier.entered.notified()).await.expect("shared barrier was not reached");
    }
    async fn idle(&self) {
        let mut progress=self.core.lock().unwrap().committer.progress.subscribe();
        tokio::time::timeout(DEADLINE,async {
            loop {
                if self.core.lock().unwrap().committer.pending()==0 {break;}
                progress.changed().await.unwrap();
            }
        }).await.expect("group did not release admission");
    }
    fn disk(&self)->crate::store::Store {
        crate::store::Store::open(self.root.path().join("workspace.json")).unwrap()
    }
}
impl Drop for Fixture {fn drop(&mut self) {self.barrier.release();}}
async fn receive(receipt:Receipt)->RpcResult {
    tokio::time::timeout(DEADLINE,receipt).await.expect("receipt hang").expect("committer lost receipt")
}
fn hook(core:&Shared) {core.lock().unwrap().safe_mode=true;}

#[tokio::test]
async fn grouped_raw_backup_refusal_matches_singleton_error_kind_data_and_message() {
    let root=tempfile::tempdir().unwrap();let path=root.path().join("workspace.json");
    let original=json!({"rev":1,"next_txn":2,"entries":{"doc/value":{"version":1,"value":0}},"history":[]});
    std::fs::write(&path,original.to_string()).unwrap();
    let mut store=crate::store::Store::open(path.clone()).unwrap();
    store.set_writer(Arc::new(|_,_|panic!("writer reached before required raw backup")));
    // The raw source disappeared but its parent remains: File::open has the SAME
    // deterministic OS error for singleton and group, without random temp-name context.
    std::fs::remove_file(&path).unwrap();
    let singleton=store.apply("fixture",None,vec![Op::Set {key:"doc/singleton".into(),value:json!(1),expect:Some(0)}]).unwrap_err();
    let core=Arc::new(Mutex::new(Core::new(store,None,root.path().join("s"),false).unwrap()));
    let receiver={let c=core.lock().unwrap();let receiver=c.committer.start.lock().unwrap().take().unwrap();receiver};
    let mut receipts=Vec::new();
    for key in ["doc/group/a","doc/group/b"] {
        receipts.push(core.lock().unwrap().committer.enqueue_context(&core,512,Box::new(move |_,_|Ok(Plan {
            owner:None,after_adopt:None,action:Action::Apply {durability:Durability::Durable,author:"fixture".into(),
                attribution:Default::default(),on_behalf_of:None,note:None,
                ops:vec![Op::Set {key:key.into(),value:json!(1),expect:Some(0)}]},
        })),false,false,Instant::now(),Context::default(),false,true).unwrap());
    }
    let _worker={let c=core.lock().unwrap();tokio::spawn(run(Arc::downgrade(&core),receiver,
        c.committer.control_receiver.clone(),c.committer.cancel_queued.clone(),c.committer.diagnostics.clone()))};
    // D10 + core-protocol.md:776-782: grouping only shares a barrier, not rejection
    // semantics. Both members must receive exactly the singleton preflight error.
    assert_eq!(singleton.kind(),"io");assert_eq!(singleton.data.as_ref().unwrap()["outcome"],"rejected");
    for receipt in receipts {
        let grouped=receive(receipt).await.unwrap_err();
        assert_eq!(grouped.code,singleton.code);assert_eq!(grouped.kind(),singleton.kind());
        assert_eq!(grouped.data,singleton.data);assert_eq!(grouped.message,singleton.message);
    }
    let c=core.lock().unwrap();assert!(c.store.get("doc/group/a").is_none());
    assert!(c.store.get("doc/group/b").is_none());assert!(c.store.history(10).is_empty());assert!(!path.exists());
}

#[tokio::test]
async fn grouped_cancelled_receipt_keeps_barrier_charges_adoption_and_hook() {
    let mut f=Fixture::new(true);
    let mut a=f.apply("doc/group/a",None,None,Durability::Durable);
    let b=f.apply("doc/group/b",None,Some(hook),Durability::Durable);
    let _worker=f.start();f.entered().await;drop(b);
    // Contract: core-protocol.md:764-774,784-790. Active members retain count/bytes;
    // cancellation cannot publish a private candidate, release its budget or cancel its hook.
    {
        let c=f.core.lock().unwrap();
        assert_eq!(c.committer.pending(),2);
        assert_eq!(c.committer.sender.used_bytes(),512,"two expanded 256-byte floors stay charged");
        let error=c.committer.enqueue_context(&f.core,BYTES,Box::new(|_,_|unreachable!()),false,false,
            Instant::now(),Context::default(),false,true).unwrap_err();
        assert_eq!(error.kind(),"overloaded");assert_eq!(error.data.unwrap()["outcome"],"rejected");
        assert!(c.store.get("doc/group/a").is_none());assert!(!c.safe_mode);
    }
    assert!(matches!(a.try_recv(),Err(oneshot::error::TryRecvError::Empty)));
    assert_eq!(f.writes.lock().unwrap().len(),1,"the blocked write must contain the whole group");
    assert!(f.writes.lock().unwrap()[0]["entries"].get("doc/group/b").is_some());
    f.barrier.release();assert_eq!(receive(a).await.unwrap()["txn"],f.base+1);f.idle().await;
    // Contract: core-protocol.md:779-790. Exactly one barrier, two retained transactions,
    // and the cancelled member's adoption/hook still complete; no caller replay.
    assert_eq!(f.writes.lock().unwrap().len(),1);
    let c=f.core.lock().unwrap();assert!(c.safe_mode);
    assert_eq!(c.committer.sender.used_bytes(),0);
    assert!(c.store.get("doc/group/a").is_some());assert!(c.store.get("doc/group/b").is_some());
    drop(c);assert_eq!(f.disk().history(10).len(),f.base as usize+2);
}

#[tokio::test]
async fn grouped_retirement_after_dispatch_adopts_members_but_fences_queued_suffix() {
    let mut f=Fixture::new(true);
    let owner=crate::principal::CallerLifetime::Extension(f.owner.clone());
    let a=f.apply("doc/group/a",Some(owner.clone()),None,Durability::Durable);
    let b=f.apply("doc/group/b",Some(owner.clone()),None,Durability::Durable);
    let _worker=f.start();f.entered().await;
    // Contract: core-protocol.md:216-222. Retirement cannot recall the dispatched
    // shared write, but queued old-generation work must fail without mutation.
    crate::ext::stop_all(&f.core);assert!(!f.owner.is_live());
    let suffix=f.apply("doc/group/stale",Some(owner),None,Durability::Durable);
    assert_eq!(f.core.lock().unwrap().committer.pending(),3);
    assert!(f.core.lock().unwrap().store.get("doc/group/a").is_none());
    f.barrier.release();
    assert_eq!(receive(a).await.unwrap()["txn"],f.base+1);
    assert_eq!(receive(b).await.unwrap()["txn"],f.base+2);
    let error=receive(suffix).await.unwrap_err();
    assert_eq!(error.kind(),"stale_generation");assert_eq!(error.data.unwrap()["outcome"],"rejected");
    f.idle().await;assert_eq!(f.writes.lock().unwrap().len(),1);
    let disk=f.disk();assert!(disk.get("doc/group/a").is_some());assert!(disk.get("doc/group/b").is_some());
    assert!(disk.get("doc/group/stale").is_none());assert_eq!(disk.history(10).len(),f.base as usize+2);
}

#[tokio::test]
async fn grouped_shutdown_rejects_unstarted_suffix_and_retains_late_writer_fence() {
    let mut f=Fixture::new(true);
    let mut a=f.apply("doc/group/a",None,None,Durability::Durable);
    let mut b=f.apply("doc/group/b",None,Some(hook),Durability::Durable);
    let _worker=f.start();f.entered().await;
    let suffix=f.apply("doc/group/unstarted",None,None,Durability::Durable);
    // Contract: core-protocol.md:224-237. ZERO forces the deadline without a sleep:
    // both dispatched members remain active, queued work rejects, new admission closes.
    let drain=shutdown(&f.core,Duration::ZERO).await;
    assert!(!drain.completed);assert_eq!(drain.rejected,1);assert_eq!(drain.active,2);
    let error=receive(suffix).await.unwrap_err();assert_eq!(error.data.unwrap()["outcome"],"rejected");
    assert!(matches!(a.try_recv(),Err(oneshot::error::TryRecvError::Empty)));
    assert!(matches!(b.try_recv(),Err(oneshot::error::TryRecvError::Empty)));
    {
        let mut c=f.core.lock().unwrap();
        assert_eq!(c.committer.enqueue_context(&f.core,256,Box::new(|_,_|unreachable!()),false,false,
            Instant::now(),Context::default(),false,true).unwrap_err().kind(),"unavailable");
        c.store.release_state();c.shutdown.finish();
    }
    assert!(crate::store::Store::open_locked_within(f.root.path().join("workspace.json"),Duration::ZERO).is_err(),
        "the dispatched shared writer still owns the process-held state fence");
    f.barrier.release();
    assert_eq!(receive(a).await.unwrap()["txn"],f.base+1);
    assert_eq!(receive(b).await.unwrap()["txn"],f.base+2);f.idle().await;
    assert!(f.core.lock().unwrap().safe_mode,"the late group still owns its final hook");
    let replacement=crate::store::Store::open_locked(f.root.path().join("workspace.json")).unwrap();
    assert_eq!(replacement.history(10).len(),f.base as usize+2);
    assert!(replacement.get("doc/group/unstarted").is_none());
    assert_eq!(f.writes.lock().unwrap().len(),1,"no queued work or replay after stop");
}

#[tokio::test]
async fn grouped_control_waits_for_active_shared_barrier_before_preparation() {
    let mut f=Fixture::new(true);
    let a=f.apply("doc/group/a",None,None,Durability::Durable);
    let b=f.apply("doc/group/b",None,None,Durability::Durable);
    let _worker=f.start();f.entered().await;
    let mut control=f.enqueue(512,true,false,false,Box::new(|c,_| {
        // Contract: core-protocol.md:767-770,784-788. A control can overtake queued
        // normal work, never the dispatched group or its publication.
        assert!(c.store.get("doc/group/a").is_some());assert!(c.store.get("doc/group/b").is_some());
        Ok(Plan {owner:None,after_adopt:None,action:Action::Apply {durability:Durability::Durable,
            author:"control".into(),attribution:Default::default(),on_behalf_of:None,note:None,
            ops:vec![Op::Set {key:"doc/group/control".into(),value:json!(1),expect:Some(0)}]}})
    }));
    assert!(matches!(control.try_recv(),Err(oneshot::error::TryRecvError::Empty)));
    assert_eq!(f.writes.lock().unwrap().len(),1);
    f.barrier.release();receive(a).await.unwrap();receive(b).await.unwrap();
    assert_eq!(receive(control).await.unwrap()["txn"],f.base+3);f.idle().await;
    assert_eq!(f.writes.lock().unwrap().len(),2,"one group then one control, never an overtaking write");
}

#[tokio::test]
async fn grouped_ready_controls_keep_four_control_fairness_and_normal_fifo() {
    let mut f=Fixture::new(false);let mut receipts=Vec::new();
    for n in 0..3 {receipts.push(f.apply(&format!("doc/n{n}"),None,None,Durability::Durable));}
    for n in 0..8 {
        let author=format!("c{n}");
        receipts.push(f.enqueue(512,true,false,false,Box::new(move |_,_|Ok(Plan {owner:None,after_adopt:None,
            action:Action::Apply {durability:Durability::Durable,author:author.clone(),attribution:Default::default(),
                on_behalf_of:None,note:None,ops:vec![Op::Set {key:format!("doc/{author}"),value:json!(1),expect:Some(0)}]}}))));
    }
    let _worker=f.start();for receipt in receipts {receive(receipt).await.unwrap();}f.idle().await;
    // Contract: core-protocol.md:764-780. Four ready controls, one normal, four controls,
    // then the two ready normals share a barrier. Controls never become group members.
    let c=f.core.lock().unwrap();let mut authors=c.store.history(11).iter().map(|txn|txn.author.clone()).collect::<Vec<_>>();authors.reverse();
    assert_eq!(authors,["c0","c1","c2","c3","doc/n0","c4","c5","c6","c7","doc/n1","doc/n2"]);
    assert_eq!(f.writes.lock().unwrap().len(),10,"8 control writes + 1 singleton normal + 1 two-member group");
    assert_eq!(c.committer.sender.used_bytes(),0);assert_eq!(c.committer.control_sender.used_bytes(),0);
}

#[tokio::test]
async fn grouped_deferred_and_operational_boundaries_adopt_before_suffix_prepares() {
    for operational in [false,true] {
        let mut f=Fixture::new(true);
        let a=f.apply("doc/group/a",None,None,Durability::Durable);
        let b=f.apply("doc/group/b",None,None,Durability::Durable);
        let owner=crate::principal::CallerLifetime::Extension(f.owner.clone());
        let boundary=f.enqueue(512,false,operational,false,Box::new(move |c,_| {
            // Contract: core-protocol.md:776-788. A boundary prepares only after the
            // prefix is adopted, and before any suffix candidate becomes public.
            assert!(c.store.get("doc/group/a").is_some());assert!(c.store.get("doc/group/b").is_some());
            assert!(c.store.get("doc/group/c").is_none());
            let action=if operational {
                Action::Operational {domain:Box::new(c.operational.prepare("group","group-owner",None)?),
                    author:"boundary".into(),attribution:Default::default(),on_behalf_of:None,note:None,ops:None,control:false}
            }else{
                Action::Apply {durability:Durability::Deferred,author:"boundary".into(),attribution:Default::default(),
                    on_behalf_of:None,note:None,ops:vec![Op::Set {key:"doc/group/deferred".into(),value:json!(1),expect:Some(0)}]}
            };
            Ok(Plan {owner:Some(owner),after_adopt:None,action})
        }));
        let c=f.enqueue(512,false,false,true,Box::new(move |c,candidate| {
            // Contract: core-protocol.md:440-450,776-788,796-802. Deferred state and
            // the operational registry are adopted before the next workspace group.
            if operational {assert!(c.operational.get("group").unwrap().registered);}else{
                assert!(c.store.get("doc/group/deferred").is_some());
                assert!(candidate.get("doc/group/deferred").is_some());
            }
            assert!(c.store.get("doc/group/c").is_none());
            Ok(Plan {owner:None,after_adopt:None,action:Action::Apply {durability:Durability::Durable,
                author:"suffix".into(),attribution:Default::default(),on_behalf_of:None,note:None,
                ops:vec![Op::Set {key:"doc/group/c".into(),value:json!(1),expect:Some(0)}]}})
        }));
        let d=f.apply("doc/group/d",None,None,Durability::Durable);
        let _worker=f.start();f.entered().await;
        {
            let writes=f.writes.lock().unwrap();assert_eq!(writes.len(),1);
            assert!(writes[0]["entries"].get("doc/group/b").is_some());
            assert!(writes[0]["entries"].get("doc/group/c").is_none());
            assert!(writes[0]["entries"].get("doc/group/deferred").is_none());
        }
        f.barrier.release();
        receive(a).await.unwrap();receive(b).await.unwrap();receive(boundary).await.unwrap();
        receive(c).await.unwrap();receive(d).await.unwrap();f.idle().await;
        // Contract: core-protocol.md:440-450,779-782,796-802. The suffix has one
        // workspace barrier; an operational boundary has its own file, not workspace history.
        let store=f.core.lock().unwrap().store.committed_copy();
        tokio::task::spawn_blocking(move ||store.flush_deferred()).await.unwrap().unwrap();
        let writes=f.writes.lock().unwrap();
        assert_eq!(writes.iter().filter(|image|image["entries"].get("doc/group/d").is_some()).count(),1);
        if operational {
            assert_eq!(writes.len(),3);
            assert_eq!(writes[1]["domain"],"group");
            assert_eq!(f.disk().history(10).len(),f.base as usize+4);
        }else{
            let disk=f.disk();assert!(disk.get("doc/group/deferred").is_some());
            assert_eq!(disk.history(10).len(),f.base as usize+5);
        }
    }
}
