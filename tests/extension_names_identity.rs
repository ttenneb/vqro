//! A rename cannot transfer custody, replay claims, duplicate a process or revive an old generation.
#![cfg(unix)]
#[path="support/managed.rs"] mod managed;
use serde_json::{json,Value};
use vqro::{client,server::{self,Backend},extension_names::{Index,Event}};
fn mapping(public:&str)->Value {json!({"version":1,"entries":[{"id":public,"backing":"old-agent","aliases":["old-agent"]}]})}
#[tokio::test]
async fn authentication_generation_claims_and_commands_keep_the_backing_identity() {
    let root=tempfile::tempdir().unwrap();let socket=root.path().join("s");let state=root.path().join("st");let token_path=root.path().join("token");
    let ext=root.path().join("ext");std::fs::create_dir(&ext).unwrap();
    let core=server::start(socket.clone(),state.clone(),false,Backend::Extensions,Some(ext)).unwrap();
    let(control,_,_)=client::connect(&socket,"names-control").await.unwrap();
    control.call("workspace.apply",json!({"ops":[{"op":"set","key":"extension/old-agent","value":managed::spec(&token_path)}]})).await.unwrap();
    let token=managed::token(&token_path).await;
    let(owner,_,hello)=client::connect_with(&socket,json!({"extension":"old-agent","extension_token":token})).await.unwrap();assert_eq!(hello["you"],"ext:old-agent");
    owner.call("operational.register",json!({"name":"custody"})).await.unwrap();
    owner.call("operational.apply",json!({"domain":"custody","ops":[{"op":"set","key":"operational/custody/claim","value":{"phase":"claimed","no_replay":true},"expect":0}]})).await.unwrap();
    owner.call("command.register",json!({"name":"old.launch"})).await.unwrap();
    let bytes=std::fs::read(state.join("operational/custody.json")).unwrap();
    let version=control.call("workspace.get",json!({"key":"extension/old-agent"})).await.unwrap()["version"].clone();let generation=core.lock().unwrap().exts["old-agent"].generation;
    let txn=control.call("workspace.apply",json!({"ops":[{"op":"set","key":"doc/vqro/extension-names","value":mapping("public-agent")}]})).await.unwrap();
    assert_eq!(core.lock().unwrap().exts.len(),1);assert_eq!(core.lock().unwrap().exts["old-agent"].generation,generation);
    let(new,_,_)=client::connect_with(&socket,client::extension_names_hello(json!({"client":"canonical"}))).await.unwrap();
    assert_eq!(new.call("workspace.get",json!({"key":"extension/public-agent"})).await.unwrap()["version"],version);
    assert!(client::connect_with(&socket,json!({"extension":"public-agent","extension_token":token})).await.is_err());
    owner.call("command.register",json!({"name":"old.still-owned"})).await.unwrap();assert_eq!(core.lock().unwrap().commands["old.launch"].owner,"ext:old-agent");
    assert_eq!(std::fs::read(state.join("operational/custody.json")).unwrap(),bytes);
    control.call("workspace.revert",json!({"txn":txn["txn"]})).await.unwrap();assert_eq!(std::fs::read(state.join("operational/custody.json")).unwrap(),bytes);
    assert_eq!(core.lock().unwrap().exts["old-agent"].generation,generation);
    control.call("command.invoke",json!({"name":"vqro.extension.disable","args":{"name":"old-agent"}})).await.unwrap();
    assert_eq!(owner.call("operational.register",json!({"name":"custody"})).await.unwrap_err().kind(),"stale_generation");
    server::shutdown(&core).await;
}
#[test]
fn event_fences_do_not_rewrite_old_events_or_opaque_payloads() {
    let old=std::sync::Arc::new(Index::parse(&mapping("public-agent")).unwrap());let newer=Index::parse(&mapping("next-agent")).unwrap();
    let raw=json!({"seq":7,"type":"entries","data":{"author":"ext:old-agent","changes":[{"key":"extension/old-agent","value":{"owner":"old-agent","argv":["old-agent"]}},{"key":"doc/settings/old-agent","value":"old-agent"}]}});
    let event=Event{raw:raw.clone(),index:old,transition:false};
    let projected=event.project(true).unwrap();assert_eq!(projected["data"]["changes"][0]["key"],"extension/public-agent");
    assert_eq!(projected["data"]["changes"][0]["value"],raw["data"]["changes"][0]["value"]);assert_eq!(projected["data"]["author"],"ext:old-agent");
    assert_eq!(projected["data"]["changes"][1],raw["data"]["changes"][1]);assert_eq!(event.project(false).unwrap(),raw);
    assert_eq!(newer.public("old-agent"),"next-agent");assert_eq!(event.project(true).unwrap(),projected);
    assert!(Event{transition:true,..event}.project(true).is_none());
}
#[test]
fn bounds_alias_collisions_and_unknown_schemas_reject() {
    let mut document=mapping("public-agent");document["future"]=json!(true);assert!(Index::parse(&document).is_err());
    document=mapping("Bad_Name");assert!(Index::parse(&document).is_err());
    document=mapping("public-agent");document["entries"][0]["aliases"]=json!(["x".repeat(129)]);assert!(Index::parse(&document).is_err());
    document=mapping("public-agent");document["entries"]=json!(vec![document["entries"][0].clone();257]);assert!(Index::parse(&document).is_err());
    document=mapping("public-agent");document["entries"][0]["aliases"]=json!(["x","x"]);assert!(Index::parse(&document).is_err());
}
