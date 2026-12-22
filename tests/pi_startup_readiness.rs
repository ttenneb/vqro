//! Real private pipe controls: readiness never owns the sole writer or an executable outbox.
#[path="support/python.rs"]mod test_python;
#[path="../src/bin/vqro-bridge-pi/native.rs"]mod native;
use std::{collections::HashMap,sync::Arc,time::Duration};
use serde_json::{json,Value};
const CHILD:&str=r#"
import json,pathlib,sys
ready=pathlib.Path(sys.argv[1]);ledger=pathlib.Path(sys.argv[2])
for line in sys.stdin:
    row=json.loads(line)
    with ledger.open('a') as f:f.write(json.dumps(row)+'\n')
    if row['type']=='get_state' and ready.exists():
        print(json.dumps({'type':'extension_ui_request','method':'setStatus','statusKey':'vqro.saved-session.v1','statusText':json.dumps({'v':1,'session':'startup-control','file':None,'state':'current'})}),flush=True)
    print(json.dumps({'type':'response','command':row['type'],'id':row['id'],'success':True,'data':{'sessionId':'startup-control','isStreaming':False}}),flush=True)
"#;
async fn fixture()->(tempfile::TempDir,native::Native,std::path::PathBuf,std::path::PathBuf){
    let root=tempfile::tempdir().unwrap();let ready=root.path().join("ready");let ledger=root.path().join("native.jsonl");
    std::fs::create_dir(root.path().join("home")).unwrap();
    let env=HashMap::from([("HOME".into(),root.path().join("home").to_string_lossy().into_owned()),("PATH".into(),"/usr/bin:/bin".into())]);
    let n=native::Native::spawn_guarded(&[test_python::python().into(),"-u".into(),"-c".into(),CHILD.into(),ready.to_string_lossy().into_owned(),ledger.to_string_lossy().into_owned()],root.path(),&env,Arc::new(|_|{}),true).await.unwrap();
    n.call("get_state",json!({}),Duration::from_secs(2)).await.unwrap();
    (root,n,ready,ledger)
}
async fn begin(n:&native::Native,message:&str)->tokio::task::JoinHandle<Result<native::Reply,native::Error>>{
    let (entered,started)=tokio::sync::oneshot::channel();let p=n.clone();let message=message.to_owned();
    let task=tokio::spawn(async move{let _=entered.send(());p.call("prompt",json!({"message":message}),Duration::from_secs(2)).await});
    started.await.unwrap();task
}
#[tokio::test]
async fn waiting_sends_keep_fifo_and_a_later_short_deadline_does_not_wait_for_the_head(){
    let (_root,n,ready,ledger)=fixture().await;
    let first=begin(&n,"first original").await;let second=begin(&n,"second original").await;
    let short=tokio::time::timeout(Duration::from_millis(200),n.call("prompt",json!({"message":"expired third"}),Duration::from_millis(40))).await;
    std::fs::write(&ready,b"ready").unwrap();let metadata=n.call("get_state",json!({}),Duration::from_millis(200)).await;
    let first=first.await;let second=second.await;
    n.stop();let exit=tokio::time::timeout(Duration::from_secs(2),n.exited()).await.unwrap();
    let rows:Vec<Value>=std::fs::read_to_string(&ledger).unwrap().lines().map(|line|serde_json::from_str(line).unwrap()).collect();
    assert!(exit.observed);assert!(metadata.is_ok_and(|r|r.success));
    assert!(first.unwrap().is_ok_and(|r|r.success));assert!(second.unwrap().is_ok_and(|r|r.success));
    assert_eq!(short.unwrap().unwrap_err().kind,"starting","own40ms deadline, not the head's one-second wait");
    assert_eq!(rows.iter().filter(|r|r["type"]=="prompt").map(|r|r["message"].as_str().unwrap()).collect::<Vec<_>>(),vec!["first original","second original"]);
}
#[tokio::test]
async fn readiness_waiters_are_bounded_and_dropping_them_frees_every_unsent_slot(){
    let (_root,n,ready,ledger)=fixture().await;let mut tasks=Vec::new();
    for _ in 0..32{tasks.push(begin(&n,"cancelled bounded waiter").await);}
    let over=tokio::time::timeout(Duration::from_millis(200),n.call("prompt",json!({"message":"over the bound"}),Duration::from_secs(2))).await;
    for task in tasks{task.abort();let _=task.await;}
    std::fs::write(&ready,b"ready").unwrap();let metadata=n.call("get_state",json!({}),Duration::from_millis(200)).await;
    let fresh=n.call("prompt",json!({"message":"explicit after cancellation"}),Duration::from_millis(200)).await;
    n.stop();let exit=tokio::time::timeout(Duration::from_secs(2),n.exited()).await.unwrap();
    let rows:Vec<Value>=std::fs::read_to_string(&ledger).unwrap().lines().map(|line|serde_json::from_str(line).unwrap()).collect();
    assert!(exit.observed);assert!(metadata.is_ok_and(|r|r.success));assert!(fresh.is_ok_and(|r|r.success));
    let error=over.unwrap().unwrap_err();assert_eq!(error.kind,"overloaded");assert!(!error.may_have_acted);assert!(error.message.contains("Not sent"));
    assert_eq!(rows.iter().filter(|r|r["type"]=="prompt").map(|r|r["message"].as_str().unwrap()).collect::<Vec<_>>(),vec!["explicit after cancellation"]);
}
#[tokio::test]
async fn readiness_wait_and_cancel_do_not_hold_abort_or_metadata_and_never_replay(){
 for cancel in [false,true]{
    let root=tempfile::tempdir().unwrap();let ready=root.path().join("ready");let ledger=root.path().join("native.jsonl");
    std::fs::create_dir(root.path().join("home")).unwrap();
    let env=HashMap::from([("HOME".into(),root.path().join("home").to_string_lossy().into_owned()),("PATH".into(),"/usr/bin:/bin".into())]);
    let n=native::Native::spawn_guarded(&[test_python::python().into(),"-u".into(),"-c".into(),CHILD.into(),ready.to_string_lossy().into_owned(),ledger.to_string_lossy().into_owned()],root.path(),&env,Arc::new(|_|{}),true).await.unwrap();
    n.call("get_state",json!({}),Duration::from_secs(2)).await.unwrap();
    let (entered,started)=tokio::sync::oneshot::channel();let p=n.clone();
    let mut prompt=tokio::spawn(async move{let _=entered.send(());p.call("prompt",json!({"message":"original pending input"}),Duration::from_secs(2)).await});
    started.await.unwrap(); // Current-thread task runs until its first pending await, not a sleep barrier.
    if cancel{prompt.abort();let _=(&mut prompt).await;}
    let (abort,metadata)=tokio::join!(n.call("abort",json!({}),Duration::from_millis(200)),n.call("get_state",json!({}),Duration::from_millis(200)));
    std::fs::write(&ready,b"positive status may now be reported").unwrap();
    let late=n.call("get_state",json!({}),Duration::from_millis(200)).await;
    if !cancel && tokio::time::timeout(Duration::from_millis(1200),&mut prompt).await.is_err(){prompt.abort();let _=prompt.await;}
    let explicit=n.call("prompt",json!({"message":"a distinct explicit new send"}),Duration::from_millis(200)).await;
    n.stop();let exit=tokio::time::timeout(Duration::from_secs(2),n.exited()).await.unwrap();
    let rows:Vec<Value>=std::fs::read_to_string(&ledger).unwrap().lines().map(|line|serde_json::from_str(line).unwrap()).collect();
    assert!(exit.observed,"own child reaped before assertions");
    assert!(abort.is_ok_and(|r|r.success),"cancel={cancel}: abort must reach native within200ms, not queue behind readiness");
    assert!(metadata.is_ok_and(|r|r.success),"cancel={cancel}: metadata must bypass readiness");
    assert!(late.is_ok_and(|r|r.success));assert!(explicit.is_ok_and(|r|r.success));
    assert_eq!(rows.iter().filter(|r|r["type"]=="prompt" && r["message"]=="original pending input").count(),usize::from(!cancel),"cancelled future cannot dispatch when late readiness arrives");
    assert_eq!(rows.iter().filter(|r|r["type"]=="prompt" && r["message"]=="a distinct explicit new send").count(),1,"one exact new input, never a replay");
 }
}
