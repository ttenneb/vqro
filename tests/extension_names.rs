//! Public names route to stable declarations, never to another authenticated owner.
#![cfg(unix)]
use serde_json::{json,Value};
use vqro::{client,server::{self,Backend},rpc::{Peer,Incoming,IncomingReceiver}};
const INDEX:&str="doc/vqro/extension-names";
fn names()->Value {json!({"version":1,"entries":[{"id":"public-agent","backing":"old-agent","aliases":["old-agent"]}]})}
fn set(key:&str,value:Value)->Value {json!({"op":"set","key":key,"value":value})}
async fn connect(socket:&std::path::Path,canonical:bool)->(Peer,IncomingReceiver) {
    let(p,rx,_)=client::connect_with(socket,json!({"client":"names-test","features":if canonical {vec!["extension-names@1"]}else{vec![]}})).await.unwrap();(p,rx)
}
async fn notification(rx:&mut IncomingReceiver,method:&str)->Value {
    tokio::time::timeout(std::time::Duration::from_secs(3),async {
        loop {if let Some(Incoming::Notification{method:m,params})=rx.recv().await {if m==method {return params}}}
    }).await.unwrap()
}
#[tokio::test]
async fn legacy_canonical_get_cas_snapshots_events_dependencies_and_undo() {
    let root=tempfile::Builder::new().prefix("names").tempdir().unwrap();let socket=root.path().join("s");
    let ext=root.path().join("ext");std::fs::create_dir_all(ext.join("manifests")).unwrap();
    std::fs::write(ext.join("manifests/old-agent.json"),json!({"name":"old-agent","title":"old-agent","provides":["command/old.launch"]}).to_string()).unwrap();
    std::fs::write(ext.join("manifests/public-agent.json"),json!({"name":"public-agent","title":"public-agent","provides":["command/old.launch"]}).to_string()).unwrap();
    std::fs::write(ext.join("manifests/reader.json"),json!({"name":"reader","needs":[{"cap":"command/old.launch","suggest":"old-agent"}]}).to_string()).unwrap();
    let core=server::start(socket.clone(),root.path().join("st"),true,Backend::Extensions,Some(ext)).unwrap();
    let(old,mut old_rx)=connect(&socket,false).await;let(new,mut new_rx)=connect(&socket,true).await;
    old.call("workspace.apply",json!({"ops":[set("extension/old-agent",json!({"argv":["/never-run"],"enabled":false,"custom":"kept"})),set("extension/reader",json!({"argv":["/never-run"],"enabled":false})),set("doc/settings/old-agent",json!({"keep":"old-agent"})),set("binding/old",json!({"key":"prefix a","command":"old.launch"}))]})).await.unwrap();
    let before=old.call("workspace.snapshot",Value::Null).await.unwrap();
    for p in [&old,&new] {p.call("events.subscribe",json!({})).await.unwrap();}
    let applied=old.call("workspace.apply",json!({"ops":[set(INDEX,names()),set("doc/migration/names",json!({"version":1}))]})).await.unwrap();
    assert!(notification(&mut old_rx,"event").await["data"]["changes"].as_array().unwrap().iter().any(|c|c["key"]==INDEX));
    notification(&mut new_rx,"missed").await;
    let legacy=old.call("workspace.snapshot",Value::Null).await.unwrap();let canonical=new.call("workspace.snapshot",Value::Null).await.unwrap();
    assert_eq!(legacy["entries"]["extension/old-agent"],before["entries"]["extension/old-agent"]);
    assert_eq!(canonical["entries"]["extension/public-agent"],legacy["entries"]["extension/old-agent"]);
    assert!(canonical["entries"].get("extension/old-agent").is_none());
    assert!(legacy["extensions"].get("public-agent").is_none());
    let facts=new.call("extension.list",Value::Null).await.unwrap();assert_eq!(facts["extensions"]["public-agent"]["manifest"]["name"],"public-agent");
    assert_eq!(facts["extensions"]["reader"]["dependencies"]["needs"][0]["providers"][0]["name"],"public-agent");
    assert_eq!(facts["extensions"]["reader"]["dependencies"]["needs"][0]["suggest"],"public-agent");
    assert_eq!(old.call("extension.list",Value::Null).await.unwrap()["extensions"]["old-agent"]["manifest"]["name"],"old-agent");
    for p in [&old,&new] {assert_eq!(p.call("workspace.get",json!({"key":"extension/public-agent"})).await.unwrap(),p.call("workspace.get",json!({"key":"extension/old-agent"})).await.unwrap());}
    // Index-only undo restores every application value/presence and leaves the declaration version alone.
    old.call("workspace.revert",json!({"txn":applied["txn"]})).await.unwrap();
    let undone=old.call("workspace.snapshot",Value::Null).await.unwrap();assert_eq!(undone["entries"],before["entries"]);
    assert_eq!(old.call("extension.list",Value::Null).await.unwrap()["extensions"]["old-agent"]["manifest"]["name"],"old-agent");
    old.call("workspace.apply",json!({"ops":[set(INDEX,names())]})).await.unwrap();
    let entry=new.call("workspace.get",json!({"key":"extension/public-agent"})).await.unwrap();let mut value=entry["value"].clone();value["custom"]=json!("changed");
    let reply=new.call("workspace.apply",json!({"ops":[{"op":"set","key":"extension/public-agent","value":value,"expect":entry["version"]}]})).await.unwrap();
    assert_eq!(reply["changes"][0]["key"],"extension/public-agent");
    let event=notification(&mut new_rx,"event").await;assert_eq!(event["data"]["changes"][0]["key"],"extension/public-agent");
    let history=new.call("workspace.history",json!({"limit":1})).await.unwrap();assert_eq!(history["txns"][0]["changes"][0]["key"],"extension/public-agent");
    assert_eq!(old.call("workspace.history",json!({"limit":1})).await.unwrap()["txns"][0]["changes"][0]["key"],"extension/old-agent");
    assert!(old.call("workspace.apply",json!({"ops":[{"op":"delete","key":"extension/old-agent","expect":entry["version"]}]})).await.is_err());
    assert_eq!(new.call("workspace.get",json!({"key":"extension/old-agent"})).await.unwrap()["value"]["custom"],"changed");
    server::shutdown(&core).await;
}
#[tokio::test]
async fn invalid_index_and_duplicate_alias_writes_are_atomic_and_tombstones_never_install() {
    let root=tempfile::tempdir().unwrap();let socket=root.path().join("s");let ext=root.path().join("ext");std::fs::create_dir(&ext).unwrap();let core=server::start(socket.clone(),root.path().join("st"),true,Backend::Extensions,Some(ext)).unwrap();let(p,_)=connect(&socket,true).await;
    p.call("workspace.apply",json!({"ops":[set("extension/old-agent",json!({"argv":["/never-run"],"enabled":false})),set("extension/other",json!({"argv":["/never-run"],"enabled":false}))]})).await.unwrap();
    for index in [json!({"version":2,"entries":[]}),json!({"version":1,"entries":[{"id":"other","backing":"old-agent","aliases":[]}]}),json!({"version":1,"entries":[{"id":"other","backing":"old-agent","aliases":[]},{"id":"old-agent","backing":"other","aliases":[]}]}),json!({"version":1,"entries":[{"id":"public-agent","backing":"missing","aliases":[]}]}),json!({"version":1,"entries":[{"id":"public-agent","backing":"old-agent","aliases":vec!["a";17]}]})] {
        let before=core.lock().unwrap().snapshot();assert!(p.call("workspace.apply",json!({"ops":[set(INDEX,index)]})).await.is_err());assert_eq!(core.lock().unwrap().snapshot()["entries"],before["entries"]);
    }
    p.call("workspace.apply",json!({"ops":[set(INDEX,names())]})).await.unwrap();
    assert!(p.call("workspace.apply",json!({"ops":[{"op":"delete","key":"extension/old-agent"},{"op":"set","key":"extension/public-agent","value":{"argv":["/never-run"]}}]})).await.is_err());
    p.call("workspace.apply",json!({"ops":[{"op":"delete","key":"extension/public-agent"}]})).await.unwrap();
    assert_eq!(p.call("workspace.get",json!({"key":"extension/old-agent"})).await.unwrap(),Value::Null);
    assert_eq!(p.call("workspace.get",json!({"key":"extension/public-agent"})).await.unwrap(),Value::Null);
    assert!(p.call("command.invoke",json!({"name":"vqro.extension.restart","args":{"name":"public-agent"}})).await.is_err());
    assert!(!core.lock().unwrap().exts.contains_key("old-agent"));server::shutdown(&core).await;
}
#[tokio::test]
async fn no_write_preconditions_fence_migration_without_replacing_the_declaration() {
    let root=tempfile::tempdir().unwrap();let socket=root.path().join("s");let ext=root.path().join("ext");std::fs::create_dir(&ext).unwrap();let core=server::start(socket.clone(),root.path().join("st"),true,Backend::Extensions,Some(ext)).unwrap();let(p,_)=connect(&socket,false).await;
    p.call("workspace.apply",json!({"ops":[set("extension/old-agent",json!({"argv":["/never-run"],"enabled":false}))]})).await.unwrap();
    let entry=p.call("workspace.get",json!({"key":"extension/old-agent"})).await.unwrap();
    assert!(p.call("workspace.apply",json!({"preconditions":[{"key":"extension/old-agent","expect":0}],"ops":[set(INDEX,names())]})).await.is_err());
    let reply=p.call("workspace.apply",json!({"preconditions":[{"key":"extension/old-agent","expect":entry["version"]}],"ops":[set(INDEX,names())]})).await.unwrap();
    assert_eq!(reply["changes"].as_array().unwrap().len(),1);assert_eq!(p.call("workspace.get",json!({"key":"extension/old-agent"})).await.unwrap(),entry);
    server::shutdown(&core).await;
}
