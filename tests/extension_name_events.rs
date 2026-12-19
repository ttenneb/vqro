#![cfg(unix)]
use serde_json::{json,Value};
use vqro::{client,server::{self,Backend},rpc::{Incoming,IncomingReceiver}};
async fn note(rx:&mut IncomingReceiver,method:&str)->Value {tokio::time::timeout(std::time::Duration::from_secs(3),async{loop{if let Some(Incoming::Notification{method:m,params})=rx.recv().await{if m==method{return params}}}}).await.unwrap()}
#[tokio::test]
async fn transition_resync_ignores_filters_backlog_is_fenced_and_lifecycle_is_projected() {
    let root=tempfile::tempdir().unwrap();let socket=root.path().join("s");let ext=root.path().join("ext");std::fs::create_dir(&ext).unwrap();
    let core=server::start(socket.clone(),root.path().join("st"),true,Backend::Extensions,Some(ext)).unwrap();let(old,_,_)=client::connect(&socket,"old").await.unwrap();
    old.call("workspace.apply",json!({"ops":[{"op":"set","key":"extension/old-agent","value":{"argv":["/never-run"],"enabled":false}}]})).await.unwrap();
    let cut=old.call("workspace.snapshot",Value::Null).await.unwrap();
    let(new,mut rx,_)=client::connect_with(&socket,client::extension_names_hello(json!({"client":"new"}))).await.unwrap();new.call("events.subscribe",json!({"types":["extension"]})).await.unwrap();
    old.call("workspace.apply",json!({"ops":[{"op":"set","key":"doc/vqro/extension-names","value":{"version":1,"entries":[{"id":"public-agent","backing":"old-agent","aliases":["old-agent"]}]}}]})).await.unwrap();
    assert_eq!(note(&mut rx,"missed").await["reason"],"extension_names_changed");
    let(late,mut late_rx,_)=client::connect_with(&socket,client::extension_names_hello(json!({"client":"late"}))).await.unwrap();late.call("events.subscribe",json!({"from":cut["seq"],"epoch":cut["epoch"],"types":["extension"]})).await.unwrap();assert_eq!(note(&mut late_rx,"missed").await["reason"],"extension_names_changed");
    new.call("workspace.snapshot",Value::Null).await.unwrap();new.call("command.invoke",json!({"name":"vqro.extension.restart","args":{"name":"public-agent"}})).await.unwrap();
    assert_eq!(note(&mut rx,"event").await["data"]["name"],"public-agent");
    assert!(new.call("hello",json!({"client":"new"})).await.is_err());
    assert!(old.call("workspace.get",json!({"key":"extension/old-agent"})).await.unwrap().is_object());server::shutdown(&core).await;
}
#[tokio::test]
async fn empty_filters_cannot_hide_namespace_transitions_or_retired_names_live_or_replay() {
    for retired in [false,true] {
        let root=tempfile::tempdir().unwrap();let socket=root.path().join("s");let ext=root.path().join("ext");std::fs::create_dir(&ext).unwrap();
        let core=server::start(socket.clone(),root.path().join("st"),true,Backend::Extensions,Some(ext)).unwrap();
        let(writer,_,_)=client::connect(&socket,"fixture").await.unwrap();
        let backing=if retired {"other-agent"} else {"old-agent"};
        writer.call("workspace.apply",json!({"ops":[{"op":"set","key":format!("extension/{backing}"),"value":{"argv":["/never-run"],"enabled":false}}]})).await.unwrap();
        if retired {
            writer.call("workspace.apply",json!({"ops":[{"op":"set","key":"doc/vqro/extension-names","value":{"version":1,"entries":[{"id":"old-agent","backing":"other-agent","aliases":[]}]}}]})).await.unwrap();
        }
        let cut=writer.call("workspace.snapshot",Value::Null).await.unwrap();
        let(live,mut live_rx,_)=client::connect_with(&socket,client::extension_names_hello(json!({"client":"empty-live"}))).await.unwrap();
        live.call("events.subscribe",json!({"types":[]})).await.unwrap();
        if retired {
            // The old spelling is now somebody else's public name, not this retired backing.
            core.lock().unwrap().emit("extension",json!({"name":"old-agent","status":"removed"}));
        } else {
            writer.call("workspace.apply",json!({"ops":[{"op":"set","key":"doc/vqro/extension-names","value":{"version":1,"entries":[{"id":"public-agent","backing":"old-agent","aliases":[]}]}}]})).await.unwrap();
        }
        assert_eq!(note(&mut live_rx,"missed").await["reason"],"extension_names_changed","retired={retired}");
        let(late,mut late_rx,_)=client::connect_with(&socket,client::extension_names_hello(json!({"client":"empty-replay"}))).await.unwrap();
        late.call("events.subscribe",json!({"from":cut["seq"],"epoch":cut["epoch"],"types":[]})).await.unwrap();
        assert_eq!(note(&mut late_rx,"missed").await["reason"],"extension_names_changed","retired={retired}");
        server::shutdown(&core).await;
    }
}

#[tokio::test]
async fn unreadable_persisted_index_keeps_safe_recovery_on_backing_names() {
    let root=tempfile::tempdir().unwrap();let socket=root.path().join("s");let state=root.path().join("st");std::fs::create_dir(&state).unwrap();let ext=root.path().join("ext");std::fs::create_dir(&ext).unwrap();
    std::fs::write(state.join("workspace.json"),json!({"rev":2,"next_txn":1,"entries":{"doc/vqro/extension-names":{"version":1,"value":{"version":99,"entries":[]}},"extension/old-agent":{"version":2,"value":{"argv":["/never-run"],"enabled":false}}},"history":[]}).to_string()).unwrap();
    let core=server::start(socket.clone(),state,true,Backend::Extensions,Some(ext)).unwrap();let(p,_,_)=client::connect_with(&socket,client::extension_names_hello(json!({"client":"recovery"}))).await.unwrap();
    let snapshot=p.call("workspace.snapshot",Value::Null).await.unwrap();assert!(snapshot["extension_names_error"].is_string());assert!(snapshot["entries"]["extension/old-agent"].is_object());
    p.call("command.invoke",json!({"name":"vqro.extension.restart","args":{"name":"old-agent"}})).await.unwrap();p.call("workspace.apply",json!({"ops":[{"op":"delete","key":"doc/vqro/extension-names"}]})).await.unwrap();
    assert!(p.call("workspace.snapshot",Value::Null).await.unwrap()["extension_names_error"].is_null());server::shutdown(&core).await;
}
