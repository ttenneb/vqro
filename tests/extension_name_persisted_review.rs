//! Review R4: valid JSON can still be an invalid persisted namespace.
#![cfg(unix)]
use serde_json::{json,Value};
use vqro::{client,server::{self,Backend}};
#[tokio::test]
async fn persisted_alias_declaration_collision_falls_back_without_collapsing_records() {
    let root=tempfile::tempdir().unwrap();let state=root.path().join("st");std::fs::create_dir(&state).unwrap();let ext=root.path().join("ext");std::fs::create_dir(&ext).unwrap();let socket=root.path().join("s");
    std::fs::write(state.join("workspace.json"),json!({"rev":3,"next_txn":1,"history":[],"entries":{
        "extension/old-agent":{"version":1,"value":{"argv":["one"],"enabled":false}},
        "extension/public-agent":{"version":2,"value":{"argv":["two"],"enabled":false}},
        "doc/vqro/extension-names":{"version":3,"value":{"version":1,"entries":[{"id":"public-agent","backing":"old-agent","aliases":[]}]}}
    }}).to_string()).unwrap();
    let core=server::start(socket.clone(),state,true,Backend::Extensions,Some(ext)).unwrap();let(p,mut rx,_)=client::connect_with(&socket,client::extension_names_hello(json!({"client":"collision-recovery"}))).await.unwrap();
    let snapshot=p.call("workspace.snapshot",Value::Null).await.unwrap();assert!(snapshot["extension_names_error"].is_string());
    for name in ["old-agent","public-agent"] {assert_eq!(p.call("workspace.get",json!({"key":format!("extension/{name}")})).await.unwrap(),snapshot["entries"][format!("extension/{name}")]);}
    assert_eq!(snapshot["extensions"].as_object().unwrap().len(),2);
    p.call("workspace.apply",json!({"ops":[{"op":"set","key":"doc/recovery-note","value":"unrelated writes remain possible"}]})).await.unwrap();
    p.call("events.subscribe",json!({})).await.unwrap();
    p.call("workspace.apply",json!({"ops":[{"op":"delete","key":"extension/public-agent"}]})).await.unwrap();
    tokio::time::timeout(std::time::Duration::from_secs(3),async {loop {if let Some(vqro::rpc::Incoming::Notification{method,..})=rx.recv().await {if method=="missed"{break;}}}}).await.unwrap();
    let repaired=p.call("workspace.snapshot",Value::Null).await.unwrap();assert!(repaired["extension_names_error"].is_null());assert!(repaired["entries"].get("extension/old-agent").is_none());assert_eq!(repaired["entries"]["extension/public-agent"]["value"]["argv"],json!(["one"]));
    p.call("workspace.apply",json!({"ops":[{"op":"delete","key":"doc/vqro/extension-names"}]})).await.unwrap();server::shutdown(&core).await;
}
