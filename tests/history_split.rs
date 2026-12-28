//! Public-format controls runnable unchanged on the pre-split Store for RED evidence.
//! Workspace replacement alone commits history (D10/D15); rollback never guesses an orphan.
use std::{collections::BTreeMap,path::{Path,PathBuf},sync::{Arc,atomic::{AtomicBool,Ordering}}};
use serde::{Deserialize,Serialize};
use serde_json::{Value,json};
use vqro::{core::Core,store::{self,Op,Store}};
fn set(value:Value)->Vec<Op> {vec![Op::Set {key:"doc/value".into(),value,expect:None}]}
fn document(path:&Path)->Value {serde_json::from_slice(&std::fs::read(path).unwrap()).unwrap()}
fn log_path(path:&Path,document:&Value)->PathBuf {
    let generation=document["history_log"]["generation"].as_str().expect("split descriptor");
    path.with_file_name(format!("{}.history-{generation}.jsonl",path.file_name().unwrap().to_str().unwrap()))
}
fn has_notice(store:Store)->bool {
    Core::new(store,None,"unused".into(),false).unwrap().snapshot()["recovery_notice"].is_string()
}

#[test]
fn split_history_roundtrips_revert_and_appends_only_new_records() {
    let root=tempfile::tempdir().unwrap();let path=root.path().join("workspace.json");let mut store=Store::open(path.clone()).unwrap();
    store.apply("user",None,set(json!("x".repeat(256*1024)))).unwrap();
    let changed=store.apply("user",Some("history-only marker".into()),set(json!("new"))).unwrap();
    // D15/F2(b): exact entries/undo; old history ARRAY stays empty beside the descriptor.
    let main=document(&path);assert_eq!(main["history"],json!([]));
    assert_eq!(main["history_log"]["committed_through"],changed.id);
    assert!(std::fs::metadata(&path).unwrap().len()<4096,"undo bytes are not rewritten into entries");
    let log=log_path(&path,&main);let before=std::fs::read(&log).unwrap();
    assert!(String::from_utf8_lossy(&before).contains("history-only marker"));
    store.apply("user",None,vec![Op::Set {key:"doc/other".into(),value:json!(1),expect:Some(0)}]).unwrap();
    let after=std::fs::read(&log).unwrap();assert!(after.starts_with(&before),"append, not whole-history rewrite");
    assert!(after.len()-before.len()<1024);
    drop(store);let mut store=Store::open(path).unwrap();
    assert_eq!(store.history(3)[1].id,changed.id);store.revert("user",changed.id).unwrap();
    assert_eq!(store.get("doc/value").unwrap().value.as_str().unwrap().len(),256*1024);
}

#[derive(Serialize,Deserialize)]
struct OldFile {rev:u64,next_txn:u64,entries:BTreeMap<String,Value>,history:Vec<Value>}
#[test]
fn legacy_migration_and_old_shape_save_preserve_orphan_bytes_without_remerge() {
    let root=tempfile::tempdir().unwrap();let path=root.path().join("workspace.json");
    let legacy_bytes=serde_json::to_vec_pretty(&json!({"rev":1,"next_txn":2,"entries":{"doc/value":{"version":1,"value":"old"}},
        "history":[{"id":1,"author":"legacy","at_ms":1,"changes":[{"key":"doc/value","before":null,"after_version":1}]}]})).unwrap();
    std::fs::write(&path,&legacy_bytes).unwrap();let mut store=Store::open(path.clone()).unwrap();
    // Approved migration is read-only until save; preserve exact raw legacy evidence.
    assert_eq!(std::fs::read(&path).unwrap(),legacy_bytes);assert_eq!(store.history(10).len(),1);
    store.apply("user",None,set(json!("new"))).unwrap();drop(store);
    let main=document(&path);let orphan=log_path(&path,&main);let orphan_bytes=std::fs::read(&orphan).unwrap();
    let backups=std::fs::read_dir(root.path()).unwrap().filter_map(|entry|{
        let path=entry.unwrap().path();path.file_name().unwrap().to_string_lossy().starts_with("workspace.quarantine-").then_some(path)
    }).collect::<Vec<_>>();
    assert_eq!(backups.len(),1);assert_eq!(std::fs::read(&backups[0]).unwrap(),legacy_bytes);
    let old:OldFile=serde_json::from_slice(&std::fs::read(&path).unwrap()).unwrap();
    // Approved rollback: entries survive, but an older core starts with an empty undo list.
    assert!(old.history.is_empty());assert_eq!(old.entries["doc/value"]["value"],"new");
    std::fs::write(&path,serde_json::to_vec(&old).unwrap()).unwrap();
    assert!(document(&path).get("history_log").is_none());
    let mut store=Store::open(path.clone()).unwrap();assert!(store.history(10).is_empty());
    assert_eq!(store.apply("user",None,set(json!("after rollback"))).unwrap().id,old.next_txn);
    // Orphan rule: distinct filename; never delete/truncate/overwrite or remerge it.
    assert_ne!(log_path(&path,&document(&path)),orphan);
    assert_eq!(std::fs::read(&orphan).unwrap(),orphan_bytes);
    let recovered=Store::open(path).unwrap();assert_eq!(recovered.history(10).len(),1);
    assert_eq!(recovered.get("doc/value").unwrap().value,"after rollback");
}

#[tokio::test]
async fn synced_history_does_not_commit_before_main_rename_or_leak_failed_provisional_ids() {
    for renamed in [false,true] {
        let root=tempfile::tempdir().unwrap();let state=root.path().join("st");let path=state.join("workspace.json");
        let mut store=Store::open(path.clone()).unwrap();store.apply("user",None,set(json!("before"))).unwrap();drop(store);
        let before=document(&path);let log=log_path(&path,&before);let old_bytes=std::fs::read(&log).unwrap();
        // Public seams: server.rs:120, core.rs:342-345, client.rs:24; never Core.store.
        let socket=root.path().join("s");
        let core=vqro::server::start(socket.clone(),state,false,vqro::server::Backend::Fake,None).unwrap();
        let once=AtomicBool::new(true);
        core.lock().unwrap().configure_workspace_writer(Arc::new(move |path,bytes| {
            if once.swap(false,Ordering::SeqCst) {
                let candidate:Value=serde_json::from_slice(bytes).unwrap();
                let sidecar=std::fs::read(log_path(path,&candidate)).unwrap();
                assert!(String::from_utf8_lossy(&sidecar).contains("failed provisional marker"),"history append precedes main publication");
                if renamed {store::write_atomic(path,bytes)?;}
                let mut error:store::AtomicWriteError=std::io::Error::other("main replacement fault").into();error.renamed=renamed;return Err(error);
            }
            store::write_atomic(path,bytes)
        })).unwrap();
        let (peer,_incoming,_)=vqro::client::connect(&socket,"history-fault").await.unwrap();
        let error=peer.call("workspace.apply",json!({"note":"failed provisional marker","ops":set(json!("candidate"))})).await.unwrap_err();
        // core-protocol.md:749-761/F2 commit point: MAIN rename decides adoption,
        // never an earlier history append/sync/sidecar replacement.
        assert_eq!(error.kind(),if renamed {"durability_unconfirmed"}else{"io"});
        let recovered=Store::open(path.clone()).unwrap();assert_eq!(recovered.history(10).len(),if renamed {2}else{1});
        assert_eq!(recovered.get("doc/value").unwrap().value,if renamed {"candidate"}else{"before"});
        let snapshot=peer.call("workspace.snapshot",json!({})).await.unwrap();
        assert_eq!(snapshot["entries"]["doc/value"]["value"],if renamed {"candidate"}else{"before"});
        assert!(std::fs::read(&log).unwrap().starts_with(&old_bytes));
        let next=peer.call("workspace.apply",json!({"note":"next explicit action","ops":set(json!("next"))})).await.unwrap();
        assert_eq!(next["txn"],if renamed {3}else{2});
        let reloaded=Store::open(path).unwrap();assert_eq!(reloaded.history(1)[0].note.as_deref(),Some("next explicit action"));
        if !renamed {assert!(!String::from_utf8_lossy(&std::fs::read(log).unwrap()).contains("failed provisional marker"));}
        peer.close();vqro::server::shutdown(&core).await;
    }
}

#[test]
fn corrupt_or_missing_history_keeps_entries_and_never_exposes_undo_across_an_unknown_gap() {
    for damage in ["missing","torn","generation","gap","descriptor"] {
        let root=tempfile::tempdir().unwrap();let path=root.path().join("workspace.json");let mut store=Store::open(path.clone()).unwrap();
        for n in 0..3 {store.apply("user",None,set(json!(n))).unwrap();}drop(store);
        let mut main=document(&path);let log=log_path(&path,&main);let original=std::fs::read(&log).unwrap();
        match damage {
            "missing"=>std::fs::remove_file(&log).unwrap(),
            "torn"=>std::fs::write(&log,&original[..original.len()-3]).unwrap(),
            "generation"=>{
                let mut lines=String::from_utf8(original.clone()).unwrap().lines().map(String::from).collect::<Vec<_>>();
                let mut header:Value=serde_json::from_str(&lines[0]).unwrap();
                let mut generation=header["generation"].as_str().unwrap().to_owned();
                generation.replace_range(..1,if generation.starts_with('0') {"1"}else{"0"});
                header["generation"]=json!(generation);lines[0]=header.to_string();
                std::fs::write(&log,format!("{}\n",lines.join("\n"))).unwrap();
            },
            "gap"=>{
                let lines=String::from_utf8(original.clone()).unwrap().lines().enumerate().filter(|(index,_)|*index!=2).map(|(_,line)|line.to_owned()).collect::<Vec<_>>();
                std::fs::write(&log,format!("{}\n",lines.join("\n"))).unwrap();
            },
            "descriptor"=>{main["history_log"]=Value::Null;std::fs::write(&path,main.to_string()).unwrap();},
            _=>unreachable!(),
        }
        let evidence=std::fs::read(&log).ok();let mut store=Store::open(path.clone()).unwrap();
        // Approved recovery: entries load independently with an explicit notice;
        // never choose older default undo across a missing committed suffix.
        assert_eq!(store.get("doc/value").unwrap().value,2,"{damage}");assert!(store.history(10).is_empty(),"{damage}");
        assert!(has_notice(Store::open(path.clone()).unwrap()),"{damage}");
        assert_eq!(store.apply("user",None,set(json!(3))).unwrap().id,4);
        assert_ne!(log_path(&path,&document(&path)),log);
        assert_eq!(std::fs::read(&log).ok(),evidence,"corrupt/orphan bytes stay untouched");
        assert_eq!(Store::open(path).unwrap().history(10).len(),1);
    }
}

#[test]
fn committed_watermark_ignores_torn_tail_and_descriptor_wins_over_embedded_history() {
    for conflicting in [false,true] {
        let root=tempfile::tempdir().unwrap();let path=root.path().join("workspace.json");let mut store=Store::open(path.clone()).unwrap();
        store.apply("user",None,set(json!(1))).unwrap();drop(store);
        let mut main=document(&path);let log=log_path(&path,&main);
        let mut bytes=std::fs::read(&log).unwrap();bytes.extend_from_slice(b"{\"id\":2,\"torn\":");std::fs::write(&log,&bytes).unwrap();
        if conflicting {main["history"]=json!([{"invalid":"descriptor wins"}]);std::fs::write(&path,main.to_string()).unwrap();}
        let mut store=Store::open(path.clone()).unwrap();
        // Approved watermark/precedence: retain the valid committed suffix;
        // uncommitted bytes and conflicting embedded data never become undo.
        assert_eq!(store.history(10).len(),1);assert_eq!(store.history(1)[0].id,1);
        assert!(has_notice(Store::open(path.clone()).unwrap()));store.apply("user",None,set(json!(2))).unwrap();
        assert_eq!(std::fs::read(&log).unwrap(),bytes);assert_ne!(log_path(&path,&document(&path)),log);
        assert_eq!(Store::open(path).unwrap().history(10).len(),2);
    }
}

#[test]
fn history_compacts_at_a_multiple_of_the_existing_count_horizon_and_undo_survives() {
    let root=tempfile::tempdir().unwrap();let path=root.path().join("workspace.json");let mut store=Store::open(path.clone()).unwrap();
    for n in 0..1005 {store.apply("user",None,set(json!(n))).unwrap();}
    // core-protocol.md:845-858: retain 500/8MiB, not a larger memory horizon.
    // Approved compaction is periodic, not a whole-log rewrite at each eviction.
    let main=document(&path);let bytes=std::fs::read(log_path(&path,&main)).unwrap();
    assert_eq!(main["history"],json!([]));assert_eq!(bytes.iter().filter(|byte|**byte==b'\n').count(),506);
    assert_eq!(store.history(1000).len(),500);assert_eq!(store.history(1000).last().unwrap().id,506);
    drop(store);let mut store=Store::open(path).unwrap();assert_eq!(store.history(1000).len(),500);
    store.revert("user",1005).unwrap();assert_eq!(store.get("doc/value").unwrap().value,1003);
}
