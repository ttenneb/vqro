//! One workspace writer, shared by committed copies. Deferred snapshots are immutable and
//! bounded to one in flight plus the newest pending snapshot. No flush timer or retry loop.
use std::sync::{Arc,Condvar,Mutex,atomic::{AtomicBool,Ordering}};
use super::{Store,Entries,History,Recovery,DurableWriter,Persisted};
use crate::rpc::RpcError;

pub(super) struct WriterState {pub published:u64,pub confirmed:u64}
#[derive(Default)]
struct Pending {snapshot:Option<Snapshot>,running:bool}
pub(super) struct Persistence {
    pub writer:Mutex<WriterState>,
    pending:Mutex<Pending>,
    idle:Condvar,
    poisoned:AtomicBool,
}
impl Persistence {
    pub fn new(sequence:u64)->Arc<Self> {Arc::new(Self {writer:Mutex::new(WriterState {published:sequence,confirmed:sequence}),pending:Mutex::new(Pending::default()),idle:Condvar::new(),poisoned:AtomicBool::new(false)})}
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
    fn persist(&self,lane:&Persistence)->Result<(),RpcError> {
        lane.healthy()?;
        let mut order=lane.writer.lock().map_err(|_|RpcError::new("indeterminate","workspace writer panicked; restart required; do not replay"))?;
        let sequence=self.next_txn-1;
        // A durable commit can win the gate before this queued background snapshot. Never
        // replace it with an older snapshot, even if that newer write's final sync failed.
        if sequence<order.published || sequence<=order.confirmed {return Ok(());}
        if let Some(recovery)=&self.recovery {
            if recovery.preserve_source && recovery.backup.get().is_none() {
                let backup=super::backup_quarantine(&self.path).map_err(|e|RpcError::new("io",format!("quarantine backup failed; original workspace retained: {e}")))?;
                let _=recovery.backup.set(backup);
            }
        }
        let state=Persisted {rev:self.rev,next_txn:self.next_txn,entries:self.entries.as_ref().clone(),history:self.history.as_ref().clone(),recovery:self.recovery.as_ref().map(|r|r.persisted())};
        let bytes=serde_json::to_vec(&state).map_err(|e|RpcError::new("io",format!("could not serialize workspace: {e}")))?;
        match (self.writer)(&self.path,&bytes) {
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
    /// Called only after adoption/publication. The callback reports asynchronous failures;
    /// it cannot change an already acknowledged transaction's outcome.
    pub(crate) fn defer_flush(&self,on_error:impl Fn(RpcError)+Send+Sync+'static) {
        let Some(snapshot)=self.snapshot_to_flush() else{return;};
        let lane=self.persistence.clone();
        {
            let mut pending=lane.pending.lock().unwrap();pending.snapshot=Some(snapshot);
            if pending.running {return;}
            pending.running=true;
        }
        let worker_lane=lane.clone();
        let on_error=Arc::new(on_error);let report=on_error.clone();
        let spawned=std::thread::Builder::new().name("vqro-workspace-flush".into()).spawn(move || {
            loop {
                let snapshot={
                    let mut pending=worker_lane.pending.lock().unwrap();
                    match pending.snapshot.take() {
                        Some(snapshot)=>snapshot,
                        None=>{pending.running=false;worker_lane.idle.notify_all();return;},
                    }
                };
                let result=std::panic::catch_unwind(std::panic::AssertUnwindSafe(||snapshot.persist(&worker_lane)));
                match result {
                    Ok(Ok(()))=>{},
                    Ok(Err(error))=>report(error), // No retry: only a newer pending mutation can follow.
                    Err(_)=>{
                        worker_lane.poisoned.store(true,Ordering::Release);
                        report(RpcError::new("indeterminate","workspace background writer panicked; restart required; do not replay"));
                        let mut pending=worker_lane.pending.lock().unwrap();pending.snapshot=None;pending.running=false;worker_lane.idle.notify_all();return;
                    },
                }
            }
        });
        if let Err(error)=spawned {
            // Admission already succeeded. Preserve current memory; shutdown may explicitly
            // flush it. Thread creation failure is reported just like an IO failure.
            {let mut pending=lane.pending.lock().unwrap();pending.snapshot=None;pending.running=false;lane.idle.notify_all();}
            on_error(RpcError::new("io",format!("could not start deferred workspace writer: {error}")));
        }
    }
    /// Shutdown's explicit final barrier. This runs off the core lock; the snapshot and any
    /// background write retain the state fence even if the shutdown deadline expires.
    pub(crate) fn flush_deferred(&self)->Result<(),RpcError> {
        let Some(snapshot)=self.snapshot_to_flush() else{return Ok(());};
        let mut pending=self.persistence.pending.lock().unwrap();
        while pending.running {pending=self.persistence.idle.wait(pending).unwrap();}
        drop(pending);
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
