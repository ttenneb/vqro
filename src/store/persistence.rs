//! One physical persistence owner, shared by workspace copies and operational domains.
//! Deferred state retains only the newest pending snapshot; durable jobs run ahead of it.
use std::sync::{Arc,Condvar,Mutex,atomic::{AtomicBool,Ordering}};
use super::{Store,Entries,History,Recovery,DurableWriter,Persisted};
use crate::rpc::RpcError;
#[path="persistence/owner.rs"]
mod owner;
#[cfg(test)]
#[path="persistence/owner_tests.rs"]
mod ownership_tests;

pub(super) struct WriterState {
    pub published:u64,pub confirmed:u64,pub history:Option<super::history_log::Log>,
    #[cfg(test)] pub history_publisher:Option<DurableWriter>,
}
type Finish=Box<dyn FnOnce()+Send>;
type Report=Arc<dyn Fn(RpcError)+Send+Sync>;
struct Job {work:Box<dyn FnOnce(&mut WriterState)->Finish+Send>,on_panic:Option<Report>}
struct Deferred {snapshot:Snapshot,on_error:Report}
#[derive(Default)]
struct Pending {durable:Option<Job>,snapshot:Option<Deferred>,running:bool}
pub(crate) struct Persistence {
    pub(super) writer:Mutex<WriterState>,
    pending:Mutex<Pending>,
    idle:Condvar,
    poisoned:AtomicBool,
}
impl Persistence {
    pub fn new(sequence:u64)->Arc<Self> {Arc::new(Self {writer:Mutex::new(WriterState {published:sequence,confirmed:sequence,history:None,#[cfg(test)] history_publisher:None}),pending:Mutex::new(Pending::default()),idle:Condvar::new(),poisoned:AtomicBool::new(false)})}
    pub fn healthy(&self)->Result<(),RpcError> {
        if self.poisoned.load(Ordering::Acquire) {Err(RpcError::new("indeterminate","workspace background writer stopped unexpectedly; restart required; do not replay"))}else{Ok(())}
    }
}
struct Snapshot {
    rev:u64,next_txn:u64,entries:Arc<Entries>,history:Arc<History>,
    path:std::path::PathBuf,writer:DurableWriter,
    _lifetime:Option<Arc<std::fs::File>>,recovery:Option<Arc<Recovery>>,
}
impl Snapshot {
    fn persist(self,lane:&Arc<Persistence>)->Result<(),RpcError> {
        lane.execute(move |order|{let result=self.persist_on_owner(order);drop(self);result})?
    }
    fn persist_on_owner(&self,order:&mut WriterState)->Result<(),RpcError> {
        let sequence=self.next_txn-1;
        if sequence<order.published || sequence<=order.confirmed {return Ok(());}
        let state=Persisted {rev:self.rev,next_txn:self.next_txn,entries:self.entries.as_ref().clone(),history:self.history.as_ref().clone(),recovery:self.recovery.as_ref().map(|r|r.persisted())};
        match super::history_log::write_workspace(&self.path,&state,order,&self.writer,self.recovery.as_ref()) {
            Ok(())=>{order.published=sequence;order.confirmed=sequence;Ok(())},
            Err(error)=>{
                if error.renamed {order.published=sequence;}
                Err(RpcError::new(if error.renamed {"durability_unconfirmed"}else{"io"},format!("could not persist deferred workspace state: {error}")))
            },
        }
    }
}
impl Store {
    fn snapshot_to_flush(&self)->Option<Snapshot> {
        Some(Snapshot {rev:self.rev,next_txn:self.next_txn,entries:self.entries.clone(),history:self.history.clone(),path:self.path.clone()?,writer:self.writer.clone(),_lifetime:self.lifetime.clone(),recovery:self.recovery.clone()})
    }
    /// Adoption/ACK stay independent of an active physical write. No flush timer or retry.
    pub(crate) fn defer_flush(&self,on_error:impl Fn(RpcError)+Send+Sync+'static) {
        let Some(snapshot)=self.snapshot_to_flush() else{return;};
        let lane=self.persistence.clone();let on_error:Report=Arc::new(on_error);
        if let Err(error)=lane.healthy() {on_error(error);return;}
        let mut pending=lane.pending.lock().unwrap();
        if let Err(error)=lane.healthy() {drop(pending);on_error(error);return;}
        let retired=pending.snapshot.replace(Deferred {snapshot,on_error:on_error.clone()});
        if let Err(error)=lane.start(&mut pending) {
            let failed=pending.snapshot.take();let durable=pending.durable.take();lane.idle.notify_all();
            drop(pending);drop(retired);drop(failed);drop(durable);
            on_error(RpcError::new("io",format!("could not start deferred workspace writer: {error}")));return;
        }
        drop(pending);drop(retired);
    }
    /// The final barrier uses the same priority/ownership path. Covered pending snapshots
    /// and job-held state leases are released before its receipt, even after core shutdown.
    pub(crate) fn flush_deferred(&self)->Result<(),RpcError> {
        let Some(snapshot)=self.snapshot_to_flush() else{return Ok(());};
        snapshot.persist(&self.persistence)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::AtomicUsize;
    fn set(value:i64)->Vec<super::super::Op> {vec![super::super::Op::Set {key:"doc/selection".into(),value:serde_json::json!(value),expect:None}]}
    fn defer(store:&mut Store,value:i64) {store.apply_deferred_context("fixture",None,Default::default(),None,set(value)).unwrap();}

    #[test]
    fn an_older_queued_snapshot_cannot_overwrite_a_newer_durable_commit() {
        let root=tempfile::tempdir().unwrap();let path=root.path().join("workspace.json");let mut store=Store::open(path.clone()).unwrap();
        defer(&mut store,1);let stale=store.snapshot_to_flush().unwrap();
        store.apply("fixture",None,set(2)).unwrap();
        stale.persist(&store.persistence).unwrap();
        assert_eq!(Store::open(path).unwrap().entries()["doc/selection"].value,2);
    }

    #[cfg(unix)]
    #[test]
    fn a_background_post_rename_failure_fences_older_snapshots_without_claiming_confirmation() {
        let root=tempfile::tempdir().unwrap();let path=root.path().join("workspace.json");let mut store=Store::open(path.clone()).unwrap();
        store.apply("fixture",None,set(1)).unwrap();let older=store.snapshot_to_flush().unwrap();
        store.set_writer(Arc::new(|path,bytes|super::super::write_atomic_with_sync(path,bytes,|_|Err(std::io::Error::other("injected final directory sync failure")))));
        defer(&mut store,2);
        assert_eq!(store.snapshot_to_flush().unwrap().persist(&store.persistence).unwrap_err().kind(),"durability_unconfirmed");
        {let order=store.persistence.writer.lock().unwrap();assert_eq!(order.published,2);assert_eq!(order.confirmed,1);}
        older.persist(&store.persistence).unwrap();
        assert_eq!(Store::open(path).unwrap().entries()["doc/selection"].value,2,"an uncertain newer replacement must not be overwritten by an older snapshot");
    }

    #[test]
    fn coalesces_in_flight_mutations_and_retains_the_state_fence_until_idle() {
        let root=tempfile::tempdir().unwrap();let path=root.path().join("workspace.json");let mut store=Store::open_locked(path.clone()).unwrap();
        let gate=Arc::new((Mutex::new(false),Condvar::new()));
        struct Release(Arc<(Mutex<bool>,Condvar)>);impl Drop for Release {fn drop(&mut self) {*self.0.0.lock().unwrap()=true;self.0.1.notify_all();}}
        let _release=Release(gate.clone());let writes=Arc::new(AtomicUsize::new(0));let (entered,wait)=std::sync::mpsc::channel();
        store.set_writer(Arc::new({let gate=gate.clone();let writes=writes.clone();move|path,bytes| {
            if writes.fetch_add(1,Ordering::SeqCst)==0 {
                entered.send(()).unwrap();let mut open=gate.0.lock().unwrap();while !*open {open=gate.1.wait(open).unwrap();}
            }
            super::super::write_atomic(path,bytes)
        }}));
        let(errors,reported)=std::sync::mpsc::channel();
        defer(&mut store,1);store.defer_flush({let errors=errors.clone();move|e|{let _=errors.send(e);}});
        wait.recv_timeout(std::time::Duration::from_secs(3)).unwrap();
        for value in 2..=4 {defer(&mut store,value);store.defer_flush({let errors=errors.clone();move|e|{let _=errors.send(e);}});}
        store.release_state();assert!(Store::open_locked_within(path.clone(),std::time::Duration::ZERO).is_err());
        *gate.0.lock().unwrap()=true;gate.1.notify_all();store.flush_deferred().unwrap();
        assert_eq!(writes.load(Ordering::SeqCst),2,"one in-flight write plus only the newest pending snapshot");
        assert!(reported.try_recv().is_err());
        let reloaded=Store::open_locked(path).expect("idle background writer released its fence");
        assert_eq!(reloaded.entries()["doc/selection"].value,4);assert_eq!(reloaded.history(10).len(),4);
    }

    #[test]
    fn a_background_panic_is_reported_and_fails_closed_without_hanging_shutdown() {
        let root=tempfile::tempdir().unwrap();let mut store=Store::open(root.path().join("workspace.json")).unwrap();
        store.set_writer(Arc::new(|_,_|panic!("injected background failure")));
        let(sent,received)=std::sync::mpsc::channel();defer(&mut store,1);store.defer_flush(move|e|{let _=sent.send(e);});
        assert_eq!(received.recv_timeout(std::time::Duration::from_secs(3)).unwrap().kind(),"indeterminate");
        assert_eq!(store.flush_deferred().unwrap_err().kind(),"indeterminate");
        assert_eq!(store.apply_deferred_context("fixture",None,Default::default(),None,set(2)).unwrap_err().kind(),"indeterminate");
    }
}
