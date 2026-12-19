use super::*;
use crate::{event_log::{Event,Kind,Id,Recorder}};
use std::{sync::mpsc,time::Duration};
use serde_json::json;

#[tokio::test]
async fn logs_emit_is_notification_only_attributed_and_does_not_publish_workspace_events() {
    let root=tempfile::tempdir().unwrap();
    let core=start(crate::transport::test_endpoint(root.path()),root.path().join("state"),true,Backend::Extensions,None).unwrap();
    let (tx,rx)=mpsc::channel();let (release,start)=mpsc::channel();let epoch=core.lock().unwrap().epoch.clone();
    core.lock().unwrap().recorder=Recorder::test_paused_writer(&epoch,start,move |line|{tx.send(serde_json::from_slice::<Value>(line).unwrap()).unwrap();Ok(())});
    let socket=core.lock().unwrap().socket.clone();
    let (peer,_incoming,hello)=crate::client::connect_as(&socket,"private","principal-private").await.unwrap();
    assert!(hello["provides"].as_array().unwrap().iter().any(|v|v==crate::event_log::ABILITY));
    peer.notify("logs.emit",json!({"kind":"message.send","level":"info","source":"bridge","source_instance":epoch,"source_seq":1,"ts_unix_ms":2,"trace":"trace-private","stage":"admitted","outcome":"accepted"}));
    peer.notify("logs.emit",json!({"kind":"message.send","level":"info","source":"bridge","source_instance":epoch,"source_seq":2,"ts_unix_ms":2,"text":"SECRET","writer":"spoof"}));
    peer.call("workspace.snapshot",json!({})).await.unwrap();
    release.send(()).unwrap();
    let record=rx.recv_timeout(Duration::from_secs(2)).unwrap();
    assert_eq!(record["writer"],crate::event_log::digest(hello["actual_author"].as_str().unwrap()).unwrap().text());
    assert_eq!(record["actor"],crate::event_log::digest("principal-private").unwrap().text());
    assert_eq!(record["trace"],crate::event_log::digest("trace-private").unwrap().text());
    assert!(!record.to_string().contains("trace-private"));
    assert_eq!(core.lock().unwrap().recorder.stats().dropped,1);
    peer.close();shutdown(&core).await;
}

#[tokio::test]
async fn stalled_disk_cannot_delay_a_workspace_commit() {
    let root=tempfile::tempdir().unwrap();
    let core=start(crate::transport::test_endpoint(root.path()),root.path().join("state"),true,Backend::Extensions,None).unwrap();
    let epoch=core.lock().unwrap().epoch.clone();let (entered,ready)=mpsc::channel();let(release,blocked)=mpsc::channel();let mut first=true;
    core.lock().unwrap().recorder=Recorder::test_writer(&epoch,move |_|{if first {first=false;let _=entered.send(());let _=blocked.recv();}Ok(())});
    assert!(core.lock().unwrap().recorder.offer_waiting(Event::new(Kind::SlowStep).id(Id::Trace,"trace"),"core","system"));ready.recv_timeout(Duration::from_secs(2)).unwrap();
    let socket=core.lock().unwrap().socket.clone();
    let (peer,_incoming,_)=crate::client::connect(&socket,"fixture").await.unwrap();
    for _ in 0..150 {core.lock().unwrap().recorder.offer(Event::new(Kind::SlowStep),"core","system");}
    let result=tokio::time::timeout(Duration::from_secs(2),peer.call("workspace.apply",json!({"ops":[{"op":"set","key":"doc/private","value":"SECRET-CONTENT"}],"note":"SECRET-NOTE"}))).await;
    let _=release.send(());
    assert!(result.unwrap().is_ok(),"recorder storage must not be a commit dependency");
    peer.close();shutdown(&core).await;
}
