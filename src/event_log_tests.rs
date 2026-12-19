use super::*;
use serde_json::json;
use std::sync::mpsc;

const EPOCH: &str = "0123456789abcdef0123456789abcdef";
fn event() -> Event { Event::new(Kind::MessageAdmit).id(Id::Delivery,"delivery-private").id(Id::Trace,"vqro-send:trace-private") }
fn input() -> Value { json!({"kind":"message.admit","level":"info","source":"bridge","source_instance":EPOCH,"source_seq":7,"ts_unix_ms":42,"delivery":"delivery-private","trace":"vqro-send:trace-private","stage":"admitted","outcome":"accepted"}) }

#[test]
fn wire_validation_and_privacy_before_queue() {
    let event=Event::parse(&input()).unwrap();
    let record=Record::new(event,Epoch::parse(EPOCH).unwrap(),9,123,"client:4","owner");
    let line=record.line().unwrap();let value:Value=serde_json::from_slice(&line).unwrap();
    assert_eq!(value["event_id"],format!("{EPOCH}:9"));assert_eq!(value["ts_unix_ms"],42);
    assert_eq!(value["received_unix_ms"],123);assert_eq!(value["source_seq"],7);
    assert_eq!(value["writer"],digest("client:4").unwrap().text());
    assert_eq!(value["actor"],digest("owner").unwrap().text());
    assert_eq!(value["trace"],digest("vqro-send:trace-private").unwrap().text());
    for private in ["delivery-private","trace-private","client:4","owner"] {assert!(!String::from_utf8_lossy(&line).contains(private));}
    for field in ["message","text","prompt","response","report","content","args","argv","env","note","changes","key","value","path","label","title","token","proof","error","data","cause","writer","actor","core_epoch","event_id"] {
        let mut bad=input();bad[field]=json!("SECRET-MUST-NEVER-BE-HASHED");assert!(Event::parse(&bad).is_err(),"{field}");
    }
    for (key,value) in [("source_seq",json!(-1)),("duration_ms",json!(1.5)),("source_instance",json!("not-an-epoch")),("kind",json!("secret-kind")),("delivery",json!("x".repeat(257))),("delivery",json!("")),("txn",json!(1))] {
        let mut bad=input();bad[key]=value;assert!(Event::parse(&bad).is_err(),"{key}");
    }
    let mut prehashed=input();prehashed["trace"]=json!(format!("h:{}","a".repeat(64)));
    assert_eq!(Event::parse(&prehashed).unwrap().ids[Id::Trace as usize],digest(prehashed["trace"].as_str().unwrap()));
}

#[test]
fn encoded_cap_rejects_without_truncation() {
    let mut e=Event::new(Kind::SlowStep);
    for field in IDS {e=e.id(field,"id");}
    e.txn=Some(u64::MAX);e.reverts=Some(u64::MAX);e.changes=Some(u64::MAX);e.provider_generation=Some(u64::MAX);e.duration_ms=Some(u64::MAX);e.suppressed=Some(u64::MAX);e.dropped=Some(u64::MAX);
    e=e.stage("second_snapshot").outcome("previous_tail_may_be_incomplete").error("durability_unconfirmed");
    e.parent=Some(Parent::parse(&json!({"kind":"request","id":"parent","endpoint":"endpoint","epoch":"epoch","provenance":"asserted"}),true).unwrap());
    e.durations=[Some(u32::MAX);16];
    assert!(Record::new(e,Epoch::parse(EPOCH).unwrap(),u64::MAX,u64::MAX,"writer","actor").line().is_err());
    let line=Record::new(event(),Epoch::parse(EPOCH).unwrap(),1,1,"writer","actor").line().unwrap();
    assert!(line.len()<=MAX_LINE_BYTES);assert_eq!(line.last(),Some(&b'\n'));
    assert!(std::mem::size_of::<Record>()<=MAX_LINE_BYTES);
}

#[test]
fn blocked_writer_never_blocks_and_counts_losses_with_reserved_capacity() {
    let (entered,ready)=mpsc::channel();let (release,blocked)=mpsc::channel();let mut first=true;
    let log=Recorder::test_writer(EPOCH,move |_| {if first {first=false;let _=entered.send(());let _=blocked.recv();}Ok(())});
    assert!(log.offer_waiting(event(),"writer","actor"));ready.recv_timeout(Duration::from_secs(2)).unwrap();
    let begin=Instant::now();for _ in 0..1000 {log.offer(event(),"writer","actor");}
    assert!(begin.elapsed()<Duration::from_secs(1),"disk wait reached caller");
    let stats=log.stats();assert!(stats.dropped>0);assert!(stats.queued<=QUEUE_CAP-RESERVED);
    assert!(log.offer(Event::new(Kind::CoreStop),"core","system"));
    assert!(log.stats().queued<=QUEUE_CAP);
    drop(log);let _=release.send(()); // No shutdown drain/join.
}

#[test]
fn ingress_contention_drops_instead_of_waiting() {
    let log=Recorder::test_writer(EPOCH,|_|Ok(()));let _guard=log.inner.queue.lock().unwrap();
    let start=Instant::now();assert!(!log.offer(event(),"writer","actor"));
    assert!(start.elapsed()<Duration::from_secs(1));assert_eq!(log.stats().dropped,1);
}

#[test]
fn rotation_never_exceeds_four_capped_files_and_expiry_uses_receive_time() {
    let dir=tempfile::tempdir().unwrap();let mut disk=Disk::open(dir.path(),1024,1000).unwrap();
    let make=|n,time|Record::new(event(),Epoch::parse(EPOCH).unwrap(),n,time,"writer","actor").line().unwrap();
    for n in 0..30 {disk.append(&make(n,1000),1000).unwrap();}
    let files=(0..GENERATIONS).filter_map(|n|std::fs::metadata(disk.path(n)).ok()).collect::<Vec<_>>();
    assert_eq!(files.len(),4);assert!(files.iter().all(|m|m.len()<=1024));
    disk.maintain(1000+RETENTION_MS+1).unwrap();
    assert!((0..GENERATIONS).all(|n|!disk.path(n).exists()));
    disk.append(&make(31,999),999).unwrap(); // Clock rollback is navigational, never record order.
    assert!(disk.path(0).exists());
}

#[test]
fn crash_tail_is_not_concatenated_and_duplicate_recorder_is_refused() {
    let dir=tempfile::tempdir().unwrap();std::fs::write(dir.path().join("events.jsonl"),b"{\"v\":1").unwrap();
    let mut disk=Disk::open(dir.path(),1024,1000).unwrap();
    assert!(Disk::open(dir.path(),1024,1000).is_err());
    let line=Record::new(event(),Epoch::parse(EPOCH).unwrap(),1,1000,"writer","actor").line().unwrap();
    disk.append(&line,1000).unwrap();
    for bytes in std::fs::read(disk.path(0)).unwrap().split(|b|*b==b'\n').filter(|s|!s.is_empty()) {assert!(serde_json::from_slice::<Value>(bytes).is_ok());}
    #[cfg(unix)] {use std::os::unix::fs::PermissionsExt;assert_eq!(std::fs::metadata(disk.path(0)).unwrap().permissions().mode()&0o777,0o600);}
}

#[test]
fn loss_summary_is_coalesced_after_a_stalled_writer_recovers() {
    let (tx,rx)=mpsc::channel();let (entered,ready)=mpsc::channel();let (release,blocked)=mpsc::channel();let mut first=true;
    let log=Recorder::test_writer(EPOCH,move |line|{tx.send(line.to_vec()).unwrap();if first {first=false;entered.send(()).unwrap();blocked.recv().unwrap();}Ok(())});
    assert!(log.offer_waiting(event(),"writer","actor"));ready.recv_timeout(Duration::from_secs(2)).unwrap();
    for _ in 0..300 {log.offer(Event::new(Kind::SlowStep),"writer","actor");}
    assert!(log.stats().dropped>0);release.send(()).unwrap();
    let mut summaries=0;for _ in 0..QUEUE_CAP+4 {let line=rx.recv_timeout(Duration::from_secs(2)).unwrap();let v:Value=serde_json::from_slice(&line).unwrap();if v["kind"]=="recorder.loss" {summaries+=1;assert!(v["dropped"].as_u64().unwrap()>0);break;}}
    assert_eq!(summaries,1);
}

#[test]
fn encoded_admission_bound_dominates_formatted_records() {
    for kind in [Kind::CoreStart,Kind::ExtensionExit,Kind::TransactionCommit,Kind::MessageAdmit,Kind::SlowStep] {
        let mut e=Event::new(kind).outcome("previous_tail_may_be_incomplete").error("durability_unconfirmed").stage("second_snapshot");
        for id in [Id::Workspace,Id::Resource,Id::Trace,Id::Author,Id::Principal] {e=e.id(id,"x");}
        e.txn=Some(u64::MAX);e.changes=Some(u64::MAX);
        let r=Record::new(e,Epoch::parse(EPOCH).unwrap(),u64::MAX,u64::MAX,"writer","actor");
        if let Ok(line)=r.line() {assert!(line.len()<=r.encoded_bound());}
    }
}

#[test]
fn rate_bounds_refill_monotonically_and_connection_budget_is_twenty() {
    let now=Instant::now();let mut rate=Rate::new(20,now);
    for _ in 0..20 {assert!(rate.take(now,1));}assert!(!rate.take(now,1));
    assert!(!rate.take(now.checked_sub(Duration::from_secs(1)).unwrap(),1));
    assert!(rate.take(now+Duration::from_millis(50),1));
}

#[test]
fn loss_summary_is_coalesced_and_storage_failure_disables_without_retry() {
    let (tx,rx)=mpsc::channel();let log=Recorder::test_writer(EPOCH,move |line|{tx.send(line.to_vec()).unwrap();Err(std::io::Error::other("private failure"))});
    // Not an ingress-contention test: admit without try_lock, then wait for the failed write.
    assert!(log.offer_waiting(event(),"writer","actor"));rx.recv_timeout(Duration::from_secs(10)).unwrap();
    log.wait_handled(1);
    assert!(log.stats().disabled);assert!(!log.offer(event(),"writer","actor"));assert!(log.stats().dropped>0);
    assert!(rx.recv_timeout(Duration::from_millis(20)).is_err());
}
