//! Connection-owned commands cannot outlive their owner or exhaust snapshot metadata.
use std::time::Duration;
use vqro::{client,server::{self,Backend}};
use serde_json::json;

#[tokio::test]
async fn command_input_hint_is_bounded_and_carried_by_registration_list_snapshot_and_events(){
    let root=tempfile::Builder::new().prefix("pcmd").tempdir_in("/tmp").unwrap();let socket=root.path().join("s");
    let core=server::start(socket.clone(),root.path().join("st"),false,Backend::Fake,None).unwrap();
    let(peer,_rx,_)=client::connect(&socket,"command-owner").await.unwrap();
    let mut events=core.lock().unwrap().events.subscribe();
    // Cross-kind background events may precede the registration event.
    core.lock().unwrap().emit("fixture.unrelated",json!({}));
    let registered=peer.call("command.register",json!({"name":"hinted","title":"Needs text","input":"Folder path"})).await.unwrap();
    assert_eq!(registered["input"],"Folder path");
    let event=loop{
        let(_,event)=events.recv().await.unwrap();
        if event["type"]=="command"&&event["data"]["name"]=="hinted"{break event;}
    };
    assert_eq!(event["data"]["input"],"Folder path");
    for method in ["command.list","workspace.snapshot"] {
        let rows=peer.call(method,json!({})).await.unwrap();
        assert_eq!(rows["commands"].as_array().unwrap().iter().find(|row|row["name"]=="hinted").unwrap()["input"],"Folder path");
    }
    peer.call("command.register",json!({"name":"hinted","input":"é".repeat(128)})).await.unwrap();
    for hint in ["é".repeat(129),String::new()," \t ".into()] {
        let error=peer.call("command.register",json!({"name":"hinted","input":hint})).await.unwrap_err();
        assert_eq!(error.kind(),"invalid");
        assert_eq!(core.lock().unwrap().commands["hinted"].to_json()["input"],"é".repeat(128));
    }
    let plain=peer.call("command.register",json!({"name":"hinted"})).await.unwrap();
    assert!(plain.get("input").is_none(),"replacement clears the old hint; legacy rows stay unchanged");
    server::shutdown(&core).await;
}

#[tokio::test]
async fn input_hints_charge_the_encoded_registry_budget_and_replace_atomically(){
    let root=tempfile::Builder::new().prefix("pcmd").tempdir_in("/tmp").unwrap();let socket=root.path().join("s");
    let core=server::start(socket.clone(),root.path().join("st"),false,Backend::Fake,None).unwrap();
    let(peer,_rx,_)=client::connect(&socket,"command-owner").await.unwrap();
    let row=peer.call("command.register",json!({"name":"budget.hint","title":""})).await.unwrap();
    let retained=core.lock().unwrap().commands.values().filter(|c|c.name!="budget.hint")
        .fold(2usize,|sum,c|sum+vqro::limits::encoded_bytes(&c.to_json())+1);
    let title="x".repeat(vqro::limits::COMMAND_BYTES-retained-vqro::limits::encoded_bytes(&row)-400);
    peer.call("command.register",json!({"name":"budget.hint","title":title})).await.unwrap();
    let hint="\"".repeat(256); // 256 raw bytes, but >400 encoded bytes including the field.
    let error=peer.call("command.register",json!({"name":"budget.hint","title":title,"input":hint})).await.unwrap_err();
    assert_eq!(error.kind(),"overloaded");
    assert!(core.lock().unwrap().commands["budget.hint"].to_json().get("input").is_none());
    peer.call("command.register",json!({"name":"budget.hint","title":"short","input":hint})).await.unwrap();
    assert_eq!(core.lock().unwrap().commands["budget.hint"].to_json()["input"],hint);
    server::shutdown(&core).await;
}

#[tokio::test]
async fn disconnected_command_names_are_removed_instead_of_accumulating(){
    let root=tempfile::Builder::new().prefix("pcmd").tempdir_in("/tmp").unwrap();let socket=root.path().join("s");
    let core=server::start(socket.clone(),root.path().join("st"),false,Backend::Fake,None).unwrap();let baseline=core.lock().unwrap().commands.len();
    for i in 0..100 {
        let(peer,_rx,_)=client::connect(&socket,"command-owner").await.unwrap();let name=format!("temporary-{i}");
        peer.call("command.register",json!({"name":name,"title":"temporary"})).await.unwrap();peer.close();
        tokio::time::timeout(Duration::from_secs(2),async{while core.lock().unwrap().commands.contains_key(&name){tokio::task::yield_now().await;}}).await.expect("disconnected command must leave the registry");
        assert_eq!(core.lock().unwrap().commands.len(),baseline);
    }
    server::shutdown(&core).await;
}

#[tokio::test]
async fn command_metadata_admission_counts_escaped_bytes_and_replacement_credit(){
    let root=tempfile::Builder::new().prefix("pcmd").tempdir_in("/tmp").unwrap();let socket=root.path().join("s");
    let core=server::start(socket.clone(),root.path().join("st"),false,Backend::Fake,None).unwrap();let(peer,_rx,_)=client::connect(&socket,"command-owner").await.unwrap();
    let title="\0".repeat(70*1024); // ~420KiB encoded, not70KiB
    for name in ["budget.a","budget.b"] {peer.call("command.register",json!({"name":name,"title":title})).await.unwrap();}
    let error=peer.call("command.register",json!({"name":"budget.c","title":title})).await.unwrap_err();
    assert_eq!(error.kind(),"overloaded");assert!(!core.lock().unwrap().commands.contains_key("budget.c"));
    peer.call("command.register",json!({"name":"budget.a","title":"short"})).await.unwrap();
    peer.call("command.register",json!({"name":"budget.c","title":title})).await.unwrap();
    let list=peer.call("command.list",json!({})).await.unwrap();assert!(vqro::limits::encoded_bytes(&list["commands"])<=1024*1024);
    let oversized=peer.call("command.register",json!({"name":"budget.too-large","title":"\0".repeat(200*1024)})).await.unwrap_err();
    assert_eq!(oversized.kind(),"too_large");
    let snapshot=peer.call("workspace.snapshot",json!({})).await.unwrap();
    assert!(vqro::limits::encoded_bytes(&snapshot["commands"])<=1024*1024,"command names/titles cannot consume the recovery envelope");
    server::shutdown(&core).await;
}
