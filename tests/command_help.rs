#![cfg(unix)]
//! The discovery CLI reads metadata once; examples are JSON, not executable shell fragments.
use serde_json::{json,Value};
use vqro::rpc::{Incoming,Peer};
use std::time::Duration;

async fn cli(args: &[&str], reply: Value, expected: Value) -> std::process::Output {
    let root=tempfile::Builder::new().prefix("vhelp").tempdir_in("/tmp").unwrap(); let socket=root.path().join("s");
    let listener=tokio::net::UnixListener::bind(&socket).unwrap();
    let mock=tokio::spawn(async move {
        let (stream,_)=listener.accept().await.unwrap(); let (r,w)=stream.into_split(); let (peer,mut incoming)=Peer::spawn(r,w);
        let Some(Incoming::Request{id,method,..})=incoming.recv().await else {panic!("hello")}; assert_eq!(method,"hello");
        peer.respond(id,Ok(json!({"server":"private"})));
        let Some(Incoming::Request{id,method,params})=incoming.recv().await else {panic!("discovery")};
        assert_eq!(method,"command.list","help must never invoke a command"); assert_eq!(params,expected);
        peer.respond(id,Ok(reply)); assert!(incoming.recv().await.is_none(),"no silent retries/fallback requests");
    });
    let output=tokio::time::timeout(Duration::from_secs(5),tokio::process::Command::new(env!("CARGO_BIN_EXE_vqro"))
        .args(args).env_clear().env("HOME",root.path()).env("VQRO_SOCKET",socket).kill_on_drop(true).output()).await.expect("bounded CLI deadline").unwrap();
    tokio::time::timeout(Duration::from_secs(1),mock).await.unwrap().unwrap(); output
}

#[tokio::test]
async fn help_displays_summary_schema_and_raw_json_examples_without_shell_interpolation() {
    let args=json!({"text":"It's $HOME; `literal`\n雪\u{1b}[31m"});
    let schema=json!({"type":"object","properties":{"text":{"type":"string"}}});
    let row=json!({"name":"fixture.show","title":"Show text","description":"Literal text only","owner":"ext:fixture","available":true,
        "args_schema":schema,"examples":[{"description":"Literal","args":args}]});
    let output=cli(&["help","fixture.show"],json!({"commands":[row],"total":1,"next_after":null}),
        json!({"paged":true,"name":"fixture.show","summary":false,"limit":1})).await;
    assert!(output.status.success(),"{}",String::from_utf8_lossy(&output.stderr));
    assert!(output.stdout.len()<=32*1024); assert!(!output.stdout.contains(&0x1b));
    let help:Value=serde_json::from_slice(&output.stdout).unwrap();
    assert_eq!(help["summary"],"Show text"); assert_eq!(help["args_schema"],schema); assert_eq!(help["examples"][0]["args"],args);
    assert_eq!(help["usage"],json!(["vqro","run","fixture.show","<JSON args>"]));
    assert!(help["quoting"].as_str().unwrap().contains("one argument"));
}

#[tokio::test]
async fn help_reports_absent_metadata_unknown_commands_and_old_cores_honestly() {
    let query=json!({"paged":true,"name":"plain","summary":false,"limit":1});
    let row=json!({"name":"plain","title":"Plain","owner":"core","available":true});
    let output=cli(&["help","plain"],json!({"commands":[row.clone()],"total":1,"next_after":null}),query.clone()).await;
    assert!(output.status.success()); let help:Value=serde_json::from_slice(&output.stdout).unwrap();
    assert!(help["args_schema"].is_null()); assert_eq!(help["examples"],json!([])); assert!(help["metadata_notice"].as_str().unwrap().contains("not declared"));
    let output=cli(&["help","plain"],json!({"commands":[],"total":0,"next_after":null}),query.clone()).await;
    assert!(!output.status.success()); assert!(String::from_utf8_lossy(&output.stderr).contains("not_found")); assert!(output.stdout.is_empty());
    let output=cli(&["help","plain"],json!({"commands":[row]}),query).await;
    assert!(!output.status.success()); assert!(String::from_utf8_lossy(&output.stderr).contains("paged command discovery")); assert!(output.stdout.is_empty());
}

#[tokio::test]
async fn inventory_passes_filters_and_cursor_and_does_not_auto_page() {
    let expected=json!({"paged":true,"extension":"fixture","prefix":"trial.","text":"literal","after":"trial.a","limit":3,"summary":false});
    let reply=json!({"commands":[],"total":0,"next_after":null});
    let output=cli(&["commands","--extension","fixture","--prefix","trial.","--text","literal","--after","trial.a","--limit","3","--details"],reply.clone(),expected).await;
    assert!(output.status.success(),"{}",String::from_utf8_lossy(&output.stderr)); assert_eq!(serde_json::from_slice::<Value>(&output.stdout).unwrap(),reply);
}

#[tokio::test]
async fn help_rejects_oversized_discovery_output_before_printing() {
    let output=cli(&["help","plain"],json!({"commands":[{"name":"plain","title":"x".repeat(33*1024)}],"total":1,"next_after":null}),
        json!({"paged":true,"name":"plain","summary":false,"limit":1})).await;
    assert!(!output.status.success()); assert!(output.stdout.is_empty()); assert!(String::from_utf8_lossy(&output.stderr).contains("too_large"));
}
