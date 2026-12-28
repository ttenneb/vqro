//! Deterministic owner controls: held real writer + pending snapshots + observed durable
//! admission. Every wait is a channel/condition-variable boundary, never a grouping sleep.
use super::*;
use std::{path::PathBuf,sync::mpsc,time::{Duration,Instant}};
const DEADLINE:Duration=Duration::from_secs(5);
#[derive(Clone,Copy)] enum Fault {None,Clean,Renamed}
struct Record {value:serde_json::Value,thread:std::thread::ThreadId}
struct Gate {open:Mutex<bool>,wake:Condvar}
impl Gate {fn release(&self) {*self.open.lock().unwrap()=true;self.wake.notify_all();}}
struct Fixture {
    store:Store,path:PathBuf,gate:Arc<Gate>,records:Arc<Mutex<Vec<Record>>>,
    entered:mpsc::Receiver<usize>,done:mpsc::Receiver<usize>,
    _root:Arc<tempfile::TempDir>,
}
fn set(value:i64)->Vec<super::super::Op> {vec![super::super::Op::Set {key:"doc/selection".into(),value:serde_json::json!(value),expect:None}]}
impl Fixture {
    fn new(fault:Fault)->Self {
        let root=Arc::new(tempfile::tempdir().unwrap());let path=root.path().join("workspace.json");
        let mut store=Store::open_locked(path.clone()).unwrap();
        let gate=Arc::new(Gate {open:Mutex::new(false),wake:Condvar::new()});
        let records=Arc::new(Mutex::new(Vec::new()));let (entered,entry)=mpsc::channel();let (done,completed)=mpsc::channel();
        store.set_writer(Arc::new({let root=root.clone();let records=records.clone();let gate=gate.clone();move |path,bytes| {
            let _keep=&root;
            let call={let mut records=records.lock().unwrap();let call=records.len();
                records.push(Record {value:serde_json::from_slice(bytes).unwrap(),thread:std::thread::current().id()});call};
            let _=entered.send(call);
            if call==0 {let mut open=gate.open.lock().unwrap();while !*open {open=gate.wake.wait(open).unwrap();}}
            let result=if call==1 && matches!(fault,Fault::Clean) {Err(std::io::Error::other("injected clean main refusal").into())}
                else {let written=super::super::write_atomic(path,bytes);
                    if written.is_ok() && call==1 && matches!(fault,Fault::Renamed) {
                        let mut error:super::super::AtomicWriteError=std::io::Error::other("injected final barrier failure").into();error.renamed=true;Err(error)
                    }else{written}};
            let _=done.send(call);result
        }}));
        Self {store,path,gate,records,entered:entry,done:completed,_root:root}
    }
    fn defer(&mut self,value:i64) {
        self.store.apply_deferred_context("fixture",None,Default::default(),None,set(value)).unwrap();
        self.store.defer_flush(|_|panic!("use defer_reported for queued observation"));
    }
    fn defer_reported(&mut self,value:i64,errors:&mpsc::Sender<RpcError>) {
        self.store.apply_deferred_context("fixture",None,Default::default(),None,set(value)).unwrap();
        let errors=errors.clone();self.store.defer_flush(move |error|{let _=errors.send(error);});
    }
    fn held(&self) {assert_eq!(self.entered.recv_timeout(DEADLINE).unwrap(),0);}
    fn durable(&self,value:i64)->std::thread::JoinHandle<(Store,Result<Arc<super::super::Txn>,RpcError>)> {
        let mut store=self.store.committed_copy();std::thread::spawn(move ||{let result=store.apply("fixture",None,set(value));(store,result)})
    }
    fn queued_durable(&self) {
        let lane=&self.store.persistence;let mut pending=lane.pending.lock().unwrap();let until=Instant::now()+DEADLINE;
        while pending.durable.is_none() {
            let remaining=until.saturating_duration_since(Instant::now());assert!(!remaining.is_zero(),"durable was not queued");
            let (next,timeout)=lane.idle.wait_timeout(pending,remaining).unwrap();pending=next;
            assert!(!timeout.timed_out() || pending.durable.is_some(),"durable admission hang");
        }
    }
    fn done(&self,count:usize) {for call in 0..count {assert_eq!(self.done.recv_timeout(DEADLINE).unwrap(),call);}}
    fn selection_writes(&self)->Vec<i64> {
        self.records.lock().unwrap().iter().filter_map(|record|record.value["entries"]["doc/selection"]["value"].as_i64()).collect()
    }
    fn one_owner(&self) {
        let records=self.records.lock().unwrap();assert!(records.iter().all(|record|record.thread==records[0].thread));
        assert_ne!(records[0].thread,std::thread::current().id());
    }
}
impl Drop for Fixture {fn drop(&mut self) {self.gate.release();}}

#[test]
fn durable_supersedes_pending_deferred_after_exactly_one_active_write() {
    let mut f=Fixture::new(Fault::None);f.defer(1);f.held();f.defer(2);f.defer(3);
    // core-protocol.md:440-450: deferred adoption remains responsive while W is held;
    // c's approved bound allows only active W, never queued A/B before durable D.
    assert_eq!(f.store.get("doc/selection").unwrap().value,3);
    assert_eq!(f.selection_writes(),[1]);
    assert_eq!(f.store.persistence.pending.lock().unwrap().snapshot.as_ref().unwrap().snapshot.next_txn-1,3);
    let durable=f.durable(4);f.queued_durable();assert_eq!(f.selection_writes(),[1]);
    f.gate.release();let (store,result)=durable.join().unwrap();assert_eq!(result.unwrap().id,4);f.done(2);
    assert_eq!(f.selection_writes(),[1,4]);f.one_owner();
    assert!(store.persistence.pending.lock().unwrap().snapshot.is_none(),"covered pending snapshots drop before durable receipt");
    assert_eq!(Store::open(f.path.clone()).unwrap().history(10).len(),4);
    assert_eq!(Store::open(f.path.clone()).unwrap().get("doc/selection").unwrap().value,4);
    store.flush_deferred().unwrap();assert_eq!(f.selection_writes(),[1,4],"no stale flush or automatic replay");
}

#[test]
fn unconfirmed_main_publication_still_supersedes_older_pending_snapshots() {
    let mut f=Fixture::new(Fault::Renamed);f.defer(1);f.held();f.defer(2);f.defer(3);
    let durable=f.durable(4);f.queued_durable();f.gate.release();
    let (store,result)=durable.join().unwrap();let error=result.unwrap_err();
    // core-protocol.md:749-761: main rename adopts, even when its final barrier is uncertain.
    assert_eq!(error.kind(),"durability_unconfirmed");assert_eq!(error.data.unwrap()["txn"],4);
    assert_eq!(store.get("doc/selection").unwrap().value,4);f.done(2);
    {let order=store.persistence.writer.lock().unwrap();assert_eq!(order.published,4);assert_eq!(order.confirmed,1);}
    f.store.flush_deferred().unwrap(); // Older snapshot must skip, not overwrite uncertain D.
    assert_eq!(f.selection_writes(),[1,4]);f.one_owner();
    assert!(store.persistence.pending.lock().unwrap().snapshot.is_none());
    assert_eq!(Store::open(f.path.clone()).unwrap().get("doc/selection").unwrap().value,4);
}

#[test]
fn clean_durable_refusal_preserves_the_uncovered_adopted_deferred_snapshot() {
    let mut f=Fixture::new(Fault::Clean);let (errors,reported)=mpsc::channel();
    f.defer_reported(1,&errors);f.held();f.defer_reported(2,&errors);f.defer_reported(3,&errors);
    let durable=f.durable(4);f.queued_durable();f.gate.release();
    let (store,result)=durable.join().unwrap();assert_eq!(result.unwrap_err().kind(),"io");
    assert_eq!(store.get("doc/selection").unwrap().value,3);
    // D10 + c's actual-watermark cut: failed D cannot cover a deferred ACK. Wait for
    // its already-queued snapshot, without another mutation/flush that could mask a lost job.
    f.done(3);assert_eq!(f.selection_writes(),[1,4,3]);f.one_owner();
    assert_eq!(Store::open(f.path.clone()).unwrap().get("doc/selection").unwrap().value,3);
    assert_eq!(Store::open(f.path.clone()).unwrap().history(10).len(),3);
    assert!(reported.try_recv().is_err());
}

#[test]
fn operational_job_shares_the_owner_but_never_covers_pending_workspace_state() {
    let mut f=Fixture::new(Fault::None);f.defer(1);f.held();f.defer(2);
    let registry=crate::operational::Registry::open(Some(f._root.path()),&f.store);
    let mut domain=registry.prepare("state","owner",None).unwrap();
    let operation=std::thread::spawn(move || {
        let result=domain.register(crate::operational::Attribution {author:"ext:owner".into(),on_behalf_of:None,
            context:Default::default(),epoch:"fixture".into(),generation:1});(domain,result)
    });
    f.queued_durable();f.gate.release();let (_,result)=operation.join().unwrap();assert_eq!(result.unwrap().id,0);f.done(3);
    // core-protocol.md:796-837: same physical writer, distinct domain files/revisions;
    // an operational receipt cannot supersede an unrelated workspace sequence.
    assert_eq!(f.selection_writes(),[1,2]);f.one_owner();
    let records=f.records.lock().unwrap();assert_eq!(records.len(),3);assert_eq!(records[1].value["domain"],"state");
    assert_eq!(records[1].value["format"],1);assert!(records[1].value.get("history_log").is_none());drop(records);
    assert_eq!(Store::open(f.path.clone()).unwrap().get("doc/selection").unwrap().value,2);
}

#[test]
fn physical_owner_returns_fixed_size_io_spans_to_the_waiting_capture_scope() {
    let lane=Persistence::new(0);
    let (thread,times)=crate::commit_timing::capture_io(||lane.external(|| {
        // Deterministic timing-transport injection, not a filesystem performance measurement.
        crate::commit_timing::merge_io(crate::commit_timing::IoTimes {temp_sync:Duration::from_millis(3),
            rename:Duration::from_millis(1),dir_sync:Duration::from_millis(2)});
        std::thread::current().id()
    }).unwrap());
    assert_ne!(thread,std::thread::current().id());
    assert_eq!(times.temp_sync,Duration::from_millis(3));assert_eq!(times.rename,Duration::from_millis(1));
    assert_eq!(times.dir_sync,Duration::from_millis(2));
}
