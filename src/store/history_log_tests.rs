//! Lower-level history fault seams. Main publication alone decides workspace adoption.
use super::*;
use crate::store::{Op,Store};
use std::sync::atomic::{AtomicBool,AtomicU64,AtomicUsize,Ordering};
fn root()->tempfile::TempDir {
    let target=std::env::var_os("CARGO_TARGET_DIR").map(PathBuf::from)
        .unwrap_or_else(||Path::new(env!("CARGO_MANIFEST_DIR")).join("target")).join("tmp");
    std::fs::create_dir_all(&target).unwrap();tempfile::Builder::new().prefix("history-log-").tempdir_in(target).unwrap()
}
fn state(store:&Store)->Persisted {
    Persisted {rev:store.rev,next_txn:store.next_txn,entries:store.entries.as_ref().clone(),
        history:store.history.as_ref().clone(),recovery:None}
}
fn change(store:&mut Store,note:&str) {
    store.apply("fixture",Some(note.into()),vec![Op::Set {key:"doc/value".into(),value:serde_json::json!(note),expect:None}]).unwrap();
}
fn order()->super::super::persistence::WriterState {
    super::super::persistence::WriterState {published:0,confirmed:0,history:None,history_publisher:None}
}

#[test]
fn sidecar_publication_even_after_its_rename_is_a_clean_workspace_failure() {
    for renamed in [false,true] {
        let root=tempfile::tempdir().unwrap();let path=root.path().join("workspace.json");
        let mut store=Store::in_memory();change(&mut store,"candidate");let snapshot=state(&store);
        let calls=Arc::new(AtomicUsize::new(0));let count=calls.clone();
        let writer:DurableWriter=Arc::new(move |path,bytes|{count.fetch_add(1,Ordering::SeqCst);super::super::write_atomic(path,bytes)});
        let error=write_workspace_with(&path,&snapshot,&mut order(),&writer,None,|path,bytes|{
            if renamed {super::super::write_atomic(path,bytes)?;}
            let mut error:AtomicWriteError=invalid("history barrier fault").into();error.renamed=renamed;Err(error)
        },File::sync_all).unwrap_err();
        // Approved F2 commit point + core-protocol.md:749-761: sidecar rename is not
        // workspace rename; no accepted replacement or undo may escape a history failure.
        assert!(!error.renamed);assert_eq!(calls.load(Ordering::SeqCst),0);assert!(!path.exists());
        assert!(Store::open(path).unwrap().history(10).is_empty());
    }
}

#[test]
fn append_sync_failure_never_calls_main_writer_and_next_explicit_action_trims_only_provisional_tail() {
    let root=tempfile::tempdir().unwrap();let path=root.path().join("workspace.json");
    let mut original=Store::in_memory();change(&mut original,"committed");let mut lane=order();
    let calls=Arc::new(AtomicUsize::new(0));let count=calls.clone();
    let writer:DurableWriter=Arc::new(move |path,bytes|{count.fetch_add(1,Ordering::SeqCst);super::super::write_atomic(path,bytes)});
    write_workspace(&path,&state(&original),&mut lane,&writer,None).unwrap();
    let before=std::fs::read(&path).unwrap();let log=lane.history.as_ref().unwrap();let log_path=location(&path,&log.generation);
    let committed_prefix=std::fs::read(&log_path).unwrap();
    let mut failed=original.committed_copy();change(&mut failed,"failed provisional");
    let error=write_workspace_with(&path,&state(&failed),&mut lane,&writer,None,super::super::write_atomic,
        |_|Err(invalid("append sync fault"))).unwrap_err();
    // Approved F2 save order: failed append/sync cannot advance main or log watermark.
    assert!(!error.renamed);assert_eq!(calls.load(Ordering::SeqCst),1);
    assert_eq!(std::fs::read(&path).unwrap(),before);assert_eq!(lane.history.as_ref().unwrap().through,1);
    assert_eq!(Store::open(path.clone()).unwrap().history(10).len(),1);
    let mut next=original.committed_copy();change(&mut next,"next explicit action");
    write_workspace(&path,&state(&next),&mut lane,&writer,None).unwrap();
    let log_bytes=std::fs::read(&log_path).unwrap();assert!(log_bytes.starts_with(&committed_prefix));
    assert!(!String::from_utf8_lossy(&log_bytes).contains("failed provisional"));
    let loaded=Store::open(path).unwrap();assert_eq!(loaded.history(1)[0].id,2);
    assert_eq!(loaded.history(1)[0].note.as_deref(),Some("next explicit action"));
}

#[test]
fn post_commit_compaction_failure_cannot_retroactively_reject_durable_workspace() {
    for renamed in [false,true] {
        let root=tempfile::tempdir().unwrap();let path=root.path().join("workspace.json");let mut lane=order();
        let mut store=Store::in_memory();change(&mut store,"committed");let writer:DurableWriter=Arc::new(super::super::write_atomic);
        write_workspace(&path,&state(&store),&mut lane,&writer,None).unwrap();
        // Force the existing compaction threshold; the physical file/committed prefix is real.
        lane.history.as_mut().unwrap().records=COMPACT_RECORDS;
        change(&mut store,"second committed");
        let result=write_workspace_with(&path,&state(&store),&mut lane,&writer,None,|path,bytes|{
            // Initial creation has already completed; this callback can only be maintenance.
            assert_eq!(Store::open(path.with_file_name("workspace.json")).unwrap().get("doc/value").unwrap().value,"second committed");
            if renamed {super::super::write_atomic(path,bytes)?;}
            let mut error:AtomicWriteError=invalid("compaction fault").into();error.renamed=renamed;Err(error)
        },File::sync_all);
        // Approved F2 compaction order: main already committed. Either complete log
        // remains usable; maintenance failure never changes the receipt or replays work.
        assert!(result.is_ok());let loaded=Store::open(path).unwrap();
        assert_eq!(loaded.get("doc/value").unwrap().value,"second committed");assert_eq!(loaded.history(10).len(),2);
        assert_eq!(lane.history.as_ref().unwrap().through,2);
    }
}

#[test]
fn bounded_history_read_keeps_entries_when_log_is_oversized() {
    let root=root();let path=root.path().join("workspace.json");let mut lane=order();
    let mut store=Store::in_memory();change(&mut store,"committed");let writer:DurableWriter=Arc::new(super::super::write_atomic);
    write_workspace(&path,&state(&store),&mut lane,&writer,None).unwrap();
    let log=location(&path,&lane.history.as_ref().unwrap().generation);
    let file=OpenOptions::new().write(true).open(&log).unwrap();file.set_len(MAX_LOG_BYTES+1).unwrap();drop(file);
    // Approved F2 bounded recovery: undo corruption/size must not block healthy entries.
    let loaded=load(&path).unwrap();assert!(loaded.state.history.txns.is_empty());assert!(loaded.notice.is_some());
    assert_eq!(loaded.state.entries["doc/value"].value,"committed");
}

#[test]
fn unsafe_log_preimage_is_disabled_and_its_raw_sidecar_survives_the_next_save() {
    let root=root();let path=root.path().join("workspace.json");let mut lane=order();
    let mut store=Store::in_memory();change(&mut store,"first");change(&mut store,"second");
    let writer:DurableWriter=Arc::new(super::super::write_atomic);
    write_workspace(&path,&state(&store),&mut lane,&writer,None).unwrap();
    let original=location(&path,&lane.history.as_ref().unwrap().generation);
    let mut lines=std::fs::read_to_string(&original).unwrap().lines().map(String::from).collect::<Vec<_>>();
    let mut txn:Value=serde_json::from_str(&lines[2]).unwrap();
    txn["changes"][0]["before"]["value"]=(0..100).fold(Value::Null,|value,_|serde_json::json!([value]));
    lines[2]=txn.to_string();let evidence=format!("{}\n",lines.join("\n"));std::fs::write(&original,&evidence).unwrap();
    // Existing depth quarantine applies to sidecar preimages too, but backup of MAIN
    // alone is not raw-log preservation: the repaired save must use another generation.
    let mut loaded=Store::open(path.clone()).unwrap();assert!(!loaded.history(1)[0].undoable);
    assert!(loaded.recovery_notice().is_some());change(&mut loaded,"repaired");
    assert_eq!(std::fs::read_to_string(original).unwrap(),evidence);
    assert_eq!(Store::open(path).unwrap().history(1)[0].note.as_deref(),Some("repaired"));
}

#[test]
fn coalesced_deferred_eviction_creates_new_generation_without_overwriting_old_committed_prefix() {
    let root=tempfile::tempdir().unwrap();let path=root.path().join("workspace.json");let mut lane=order();
    let mut store=Store::in_memory();change(&mut store,"old committed");let writer:DurableWriter=Arc::new(super::super::write_atomic);
    write_workspace(&path,&state(&store),&mut lane,&writer,None).unwrap();
    let old=location(&path,&lane.history.as_ref().unwrap().generation);let before=std::fs::read(&old).unwrap();
    for n in 0..=HISTORY {change(&mut store,&format!("deferred {n}"));}
    write_workspace(&path,&state(&store),&mut lane,&writer,None).unwrap();
    // Existing 500/8MiB horizon still applies: an unsaved evicted prefix cannot be
    // fabricated or appended as a gap; a distinct generation carries the known suffix.
    assert_ne!(location(&path,&lane.history.as_ref().unwrap().generation),old);
    assert_eq!(std::fs::read(old).unwrap(),before);
    assert_eq!(Store::open(path).unwrap().history(1000).len(),HISTORY);
}

#[derive(Default)]
struct MaintenanceFault {
    fail:AtomicBool,attempts:AtomicUsize,committed:AtomicU64,main_writes:AtomicUsize,
}
impl MaintenanceFault {
    fn writer(self:&Arc<Self>)->DurableWriter {
        let control=self.clone();Arc::new(move |path,bytes|{
            #[derive(Deserialize)] struct Watermark {history_log:Descriptor}
            let document:Watermark=serde_json::from_slice(bytes).unwrap();
            super::super::write_atomic(path,bytes)?;
            control.committed.store(document.history_log.committed_through,Ordering::SeqCst);
            control.main_writes.fetch_add(1,Ordering::SeqCst);Ok(())
        })
    }
    fn publish(&self,path:&Path,bytes:&[u8])->Result<(),AtomicWriteError> {
        let committed=self.committed.load(Ordering::SeqCst);
        if committed>0 {
            self.attempts.fetch_add(1,Ordering::SeqCst);
            #[derive(Deserialize)] struct Id {id:u64}
            let ids=bytes.split(|byte|*byte==b'\n').skip(1).filter(|line|!line.is_empty())
                .map(|line|serde_json::from_slice::<Id>(line).unwrap().id).collect::<Vec<_>>();
            // Maintenance, including a capacity retry BEFORE main publication, must
            // contain the old committed suffix, never a provisional transaction.
            assert_eq!(ids.last(),Some(&committed));
            assert!(ids.windows(2).all(|pair|pair[0]+1==pair[1]));
            if self.fail.load(Ordering::SeqCst) {return Err(invalid("maintenance unavailable").into());}
        }
        super::super::write_atomic(path,bytes)
    }
}
fn assert_committed_history(path:&Path,store:&Store) {
    let loaded=load(path).unwrap();
    assert_eq!(loaded.state.next_txn,store.next_txn);assert_eq!(loaded.state.rev,store.rev);
    assert_eq!(serde_json::to_value(&loaded.state.entries).unwrap(),serde_json::to_value(store.entries.as_ref()).unwrap());
    let actual=loaded.state.history.txns.iter().rev().map(|txn|(txn.id,txn.note.clone())).collect::<Vec<_>>();
    let expected=store.history(usize::MAX).iter().map(|txn|(txn.id,txn.note.clone())).collect::<Vec<_>>();
    assert_eq!(actual,expected);assert_eq!(actual.first().unwrap().0,store.next_txn-1);
    assert!(actual.windows(2).all(|pair|pair[0].0==pair[1].0+1));
}
fn assert_capacity_refusal(path:&Path,store:&Store,lane:&mut super::super::persistence::WriterState,
    control:&Arc<MaintenanceFault>,candidate:&Store) {
    let log=lane.history.as_ref().unwrap();let log_path=location(path,&log.generation);
    let offset=log.offset;let records=log.records;let watermark=log.through;
    let before=std::fs::read(path).unwrap();let writes=control.main_writes.load(Ordering::SeqCst);
    let error=write_workspace_with(path,&state(candidate),lane,&control.writer(),None,
        |path,bytes|control.publish(path,bytes),File::sync_all).unwrap_err();
    assert!(!error.renamed);assert_eq!(std::fs::read(path).unwrap(),before);
    assert_eq!(control.main_writes.load(Ordering::SeqCst),writes);
    let log=lane.history.as_ref().unwrap();assert_eq!((log.offset,log.records,log.through),(offset,records,watermark));
    // The refusal must not physically append even an uncommitted oversized frame.
    assert_eq!(std::fs::metadata(log_path).unwrap().len(),offset);assert!(offset<=MAX_LOG_BYTES);
    assert_committed_history(path,store); // A real restart read retains every committed undo.
}

#[test]
fn failed_maintenance_recovers_at_record_capacity_without_restart_or_lost_committed_undo() {
    let root=root();let path=root.path().join("workspace.json");let mut lane=order();
    let mut store=Store::in_memory();for n in 1..=HISTORY {change(&mut store,&format!("committed {n}"));}
    let control=Arc::new(MaintenanceFault::default());let writer=control.writer();
    write_workspace_with(&path,&state(&store),&mut lane,&writer,None,|path,bytes|control.publish(path,bytes),File::sync_all).unwrap();
    control.fail.store(true,Ordering::SeqCst);
    for n in HISTORY+1..=MAX_LOG_RECORDS {
        let mut candidate=store.committed_copy();change(&mut candidate,&format!("committed {n}"));
        write_workspace_with(&path,&state(&candidate),&mut lane,&writer,None,|path,bytes|control.publish(path,bytes),File::sync_all).unwrap();
        store=candidate;
        let log=lane.history.as_ref().unwrap();assert_eq!(log.records,n);
        assert!(std::fs::metadata(location(&path,&log.generation)).unwrap().len()<=MAX_LOG_BYTES);
    }
    assert_eq!(control.attempts.load(Ordering::SeqCst),MAX_LOG_RECORDS-COMPACT_RECORDS+1);
    let mut refused=store.committed_copy();change(&mut refused,"capacity refusal must not append");
    assert_capacity_refusal(&path,&store,&mut lane,&control,&refused);
    control.fail.store(false,Ordering::SeqCst);
    // Successful capacity compaction followed by a clean MAIN failure must retain
    // all 500 old undos, not the 499 remaining in this candidate's retained history.
    let old_main=std::fs::read(&path).unwrap();
    let reject:DurableWriter=Arc::new(|_,_|Err(invalid("main publication unavailable").into()));
    let error=write_workspace_with(&path,&state(&refused),&mut lane,&reject,None,
        |path,bytes|control.publish(path,bytes),File::sync_all).unwrap_err();
    assert!(!error.renamed);assert_eq!(std::fs::read(&path).unwrap(),old_main);
    assert_eq!(lane.history.as_ref().unwrap().records,HISTORY);assert_committed_history(&path,&store);
    let mut fresh=store.committed_copy();change(&mut fresh,"fresh explicit action after recovery");
    write_workspace_with(&path,&state(&fresh),&mut lane,&writer,None,|path,bytes|control.publish(path,bytes),File::sync_all).unwrap();
    assert_eq!(lane.history.as_ref().unwrap().through,MAX_LOG_RECORDS as u64+1);
    assert_committed_history(&path,&fresh);
    let bytes=std::fs::read(location(&path,&lane.history.as_ref().unwrap().generation)).unwrap();
    assert!(!String::from_utf8_lossy(&bytes).contains("capacity refusal must not append"));
}

fn large_change(store:&mut Store,n:u64) {
    store.apply("fixture",Some(format!("byte horizon {n}")),vec![Op::Set {key:"doc/blob".into(),
        value:serde_json::json!({"sequence":n,"payload":"x".repeat(900*1024)}),expect:None}]).unwrap();
}
#[test]
fn failed_maintenance_recovers_at_byte_capacity_without_oversize_or_restart_undo_loss() {
    let root=root();let path=root.path().join("workspace.json");let mut lane=order();let mut store=Store::in_memory();
    large_change(&mut store,1);let control=Arc::new(MaintenanceFault::default());let writer=control.writer();
    write_workspace_with(&path,&state(&store),&mut lane,&writer,None,|path,bytes|control.publish(path,bytes),File::sync_all).unwrap();
    control.fail.store(true,Ordering::SeqCst);
    loop {
        let mut candidate=store.committed_copy();large_change(&mut candidate,store.next_txn);
        let log=lane.history.as_ref().unwrap();
        let append=candidate.history.txns.iter().filter(|txn|txn.id>log.through)
            .map(|txn|serde_json::to_vec(txn).unwrap().len() as u64+1).sum::<u64>();
        if log.offset+append>MAX_LOG_BYTES {break;}
        write_workspace_with(&path,&state(&candidate),&mut lane,&writer,None,|path,bytes|control.publish(path,bytes),File::sync_all).unwrap();
        store=candidate;
        let log=lane.history.as_ref().unwrap();assert!(log.records<COMPACT_RECORDS);
        assert!(std::fs::metadata(location(&path,&log.generation)).unwrap().len()<=MAX_LOG_BYTES);
    }
    assert!(control.attempts.load(Ordering::SeqCst)>0);
    assert!(lane.history.as_ref().unwrap().offset>=COMPACT_BYTES);
    let mut refused=store.committed_copy();large_change(&mut refused,store.next_txn);
    for _ in 0..2 {assert_capacity_refusal(&path,&store,&mut lane,&control,&refused);}
    control.fail.store(false,Ordering::SeqCst);
    let mut fresh=store.committed_copy();large_change(&mut fresh,store.next_txn+100);
    write_workspace_with(&path,&state(&fresh),&mut lane,&writer,None,|path,bytes|control.publish(path,bytes),File::sync_all).unwrap();
    assert_committed_history(&path,&fresh);
    let mut restarted=Store::open(path).unwrap();restarted.revert("fixture",fresh.next_txn-1).unwrap();
    assert_eq!(restarted.get("doc/blob").unwrap().value["sequence"],store.next_txn-1);
}

#[test]
fn capacity_compaction_rename_error_is_clean_and_next_explicit_save_uses_the_new_offset() {
    let root=root();let path=root.path().join("workspace.json");let mut lane=order();let mut store=Store::in_memory();
    let mut all=Vec::new();
    for n in 1..=MAX_LOG_RECORDS {change(&mut store,&format!("committed {n}"));all.push(store.history(1)[0].clone());}
    let control=Arc::new(MaintenanceFault::default());let writer=control.writer();
    write_workspace_with(&path,&state(&store),&mut lane,&writer,None,|path,bytes|control.publish(path,bytes),File::sync_all).unwrap();
    // Seed a real valid 1,500-record prefix in one fixture write (the first control
    // above exercises the actual failed-maintenance sequence instead of seeding it).
    let log=lane.history.as_mut().unwrap();let (bytes,records)=encode(&log.generation,all.iter()).unwrap();
    let log_path=location(&path,&log.generation);super::super::write_atomic(&log_path,&bytes).unwrap();
    log.offset=bytes.len() as u64;log.records=records;let before=std::fs::read(&path).unwrap();
    let mut refused=store.committed_copy();change(&mut refused,"unadopted candidate");
    let error=write_workspace_with(&path,&state(&refused),&mut lane,&writer,None,|path,bytes|{
        control.publish(path,bytes)?;
        let mut error:AtomicWriteError=invalid("capacity compaction final sync fault").into();error.renamed=true;Err(error)
    },File::sync_all).unwrap_err();
    assert!(!error.renamed);assert_eq!(std::fs::read(&path).unwrap(),before);
    let log=lane.history.as_ref().unwrap();assert_eq!(log.through,MAX_LOG_RECORDS as u64);
    assert_eq!(log.records,HISTORY);assert_eq!(std::fs::metadata(log_path).unwrap().len(),log.offset);
    assert_committed_history(&path,&store);assert_eq!(control.main_writes.load(Ordering::SeqCst),1);
    let mut fresh=store.committed_copy();change(&mut fresh,"fresh after uncertain maintenance");
    write_workspace_with(&path,&state(&fresh),&mut lane,&writer,None,|path,bytes|control.publish(path,bytes),File::sync_all).unwrap();
    assert_committed_history(&path,&fresh);assert_eq!(control.main_writes.load(Ordering::SeqCst),2);
}
