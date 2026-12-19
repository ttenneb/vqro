use super::*;
use crate::{core::Core,store::Store,event_log::Recorder};
use std::sync::{Mutex,mpsc};

fn fixture()->(Shared,mpsc::Receiver<Value>,mpsc::Sender<()>) {
    let (tx,rx)=mpsc::channel();let (release,start)=mpsc::channel();let mut core=Core::new(Store::in_memory(),None,"unused".into(),false).unwrap();
    core.recorder=Recorder::test_paused_writer(&core.epoch,start,move |line|{tx.send(serde_json::from_slice(line).unwrap()).unwrap();Ok(())});
    core.exts.insert("fixture".into(),ExtRuntime {status:"running".into(),pid:None,spec_version:1,generation:1,crashes:VecDeque::new(),crashes_total:0,last_exit:None,failure:None,last_exits:VecDeque::new(),running:true,startup_deadline:None,stop:None,token:"PRIVATE-TOKEN".into(),live:Arc::new(AtomicBool::new(true))});
    (Arc::new(Mutex::new(core)),rx,release)
}

#[test]
fn failed_child_wait_is_not_observed_exit_evidence() {
    let (core,records,release)=fixture();assert!(on_exit(&core,"fixture",1,"wait failed: PRIVATE-ERROR".into(),ExitEvidence::Unconfirmed));release.send(()).unwrap();
    let event=records.recv_timeout(Duration::from_secs(2)).unwrap();
    assert_eq!(event["kind"],"extension.exit");assert_eq!(event["outcome"],"unconfirmed");
    assert!(!event.to_string().contains("PRIVATE"));
    assert_eq!(core.lock().unwrap().exts["fixture"].status,"restarting","do not change existing supervisor retry policy");
}

#[test]
fn restart_request_is_not_silently_normalized_to_unknown() {
    let (core,records,release)=fixture();assert!(on_exit(&core,"fixture",1,"exited".into(),ExitEvidence::Observed));release.send(()).unwrap();
    let _=records.recv_timeout(Duration::from_secs(2)).unwrap();
    let event=records.recv_timeout(Duration::from_secs(2)).unwrap();
    assert_eq!(event["kind"],"extension.restart");assert_eq!(event["outcome"],"requested");
}
