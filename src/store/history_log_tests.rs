//! Lower-level history fault seams. Main publication alone decides workspace adoption.
use super::*;
use crate::store::{Op,Store};
use std::sync::atomic::{AtomicUsize,Ordering};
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
    super::super::persistence::WriterState {published:0,confirmed:0,history:None}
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
