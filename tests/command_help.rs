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
async fn discovery_escapes_pinned_unicode_controls_and_separators_but_round_trips_json() {
    let text = "C1:\u{0085}; bidi:\u{202e}; lines:\u{2028}\u{2029}; tag:\u{e0001}";
    let args = json!({"text":text});
    let output = cli(&["help","controls"],json!({"commands":[{"name":"controls","title":text,"owner":"core","available":true,"examples":[{"args":args}]}],"total":1,"next_after":null}),
        json!({"paged":true,"name":"controls","summary":false,"limit":1})).await;
    assert!(output.status.success(),"{}",String::from_utf8_lossy(&output.stderr));
    let stdout = String::from_utf8(output.stdout).unwrap();
    for literal in ['\u{0085}','\u{202e}','\u{2028}','\u{2029}','\u{e0001}'] { assert!(!stdout.contains(literal),"literal control U+{:04X} in CLI output",literal as u32); }
    for escaped in ["\\u0085","\\u202e","\\u2028","\\u2029","\\udb40\\udc01"] { assert!(stdout.contains(escaped),"missing {escaped}"); }
    let help:Value = serde_json::from_str(&stdout).unwrap();
    assert_eq!(help["summary"],text); assert_eq!(help["examples"][0]["args"],args);
}

#[tokio::test]
async fn discovery_errors_escape_dynamic_command_names() {
    let name = "missing\u{0085}\u{202e}\u{2028}\u{2029}";
    let output = cli(&["help",name],json!({"commands":[],"total":0,"next_after":null}),
        json!({"paged":true,"name":name,"summary":false,"limit":1})).await;
    assert!(!output.status.success()); assert!(output.stdout.is_empty());
    let stderr = String::from_utf8(output.stderr).unwrap();
    for literal in ['\u{0085}','\u{202e}','\u{2028}','\u{2029}'] { assert!(!stderr.contains(literal),"literal control in error name"); }
    assert!(stderr.contains("not_found")); assert!(stderr.contains("\\u0085\\u202e\\u2028\\u2029"));
}

#[tokio::test]
async fn discovery_checks_output_bound_after_unicode_escaping() {
    let output = cli(&["help","controls"],json!({"commands":[{"name":"controls","title":"\u{0085}".repeat(8000),"owner":"core","available":true}],"total":1,"next_after":null}),
        json!({"paged":true,"name":"controls","summary":false,"limit":1})).await;
    assert!(!output.status.success()); assert!(output.stdout.is_empty()); assert!(String::from_utf8_lossy(&output.stderr).contains("too_large"));
}

#[tokio::test]
async fn text_help_is_short_literal_and_careful_is_optional_while_json_stays_default() {
    let args = json!({"text":"It's $HOME; `literal`\n雪"});
    let row = json!({"name":"fixture.show","title":"Show","owner":"ext:fixture","available":true,
        "description":"Show one literal message.","args_schema":{"type":"object","properties":{"text":{"type":"string"}}},
        "examples":[{"args":args},{"args":{"text":"not printed"}}],"careful":"May change focus.\nNever auto resend."});
    let query = json!({"paged":true,"name":"fixture.show","summary":false,"limit":1});
    let page = json!({"commands":[row],"total":1,"next_after":null});
    let output = cli(&["help","fixture.show","--text"],page.clone(),query.clone()).await;
    assert!(output.status.success(),"{}",String::from_utf8_lossy(&output.stderr)); assert!(output.stderr.is_empty());
    let text = String::from_utf8(output.stdout).unwrap(); let lines:Vec<_> = text.lines().collect();
    assert_eq!(lines.len(),4); assert_eq!(lines[0],"fixture.show — Show one literal message.");
    assert_eq!(lines[1],"Args: text");
    let argv:Value = serde_json::from_str(lines[2].strip_prefix("Example (argv): ").unwrap()).unwrap();
    assert_eq!(argv[0],"vqro"); assert_eq!(argv[1],"run"); assert_eq!(argv[2],"fixture.show");
    assert_eq!(serde_json::from_str::<Value>(argv[3].as_str().unwrap()).unwrap(),args);
    assert_eq!(lines[3],"Careful: May change focus.\\u000aNever auto resend.");
    assert!(!text.contains("not printed"));
    let output = cli(&["help","fixture.show"],page,query).await;
    let help:Value = serde_json::from_slice(&output.stdout).unwrap();
    assert_eq!(help["careful"],"May change focus.\nNever auto resend.");
    assert_eq!(help["examples"].as_array().unwrap().len(),2);
}

#[tokio::test]
async fn text_help_names_missing_metadata_and_escapes_control_characters() {
    let query = json!({"paged":true,"name":"plain","summary":false,"limit":1});
    let output = cli(&["help","plain","--text"],json!({"commands":[{"name":"plain","title":"Plain","owner":"core","available":true}],"total":1,"next_after":null}),query.clone()).await;
    assert!(output.status.success()); let text = String::from_utf8(output.stdout).unwrap();
    assert_eq!(text,"plain — Plain\nArgs: not declared\nExample: not declared\n");
    let controls = "\u{0085}\u{202e}\u{2028}\u{2029}\u{e0001}";
    let output = cli(&["help","plain","--text"],json!({"commands":[{"name":"plain","title":controls,"careful":controls,"examples":[{"args":{"text":controls}}]}],"total":1,"next_after":null}),query).await;
    assert!(output.status.success()); let text = String::from_utf8(output.stdout).unwrap();
    assert_eq!(text.lines().count(),4);
    for literal in controls.chars() { assert!(!text.contains(literal)); }
    assert!(text.contains("\\u0085\\u202e\\u2028\\u2029\\udb40\\udc01"));
}

#[tokio::test]
async fn text_help_does_not_expand_large_metadata_into_verbose_output() {
    let row = json!({"name":"large","title":"Large","description":"x".repeat(2048),
        "args_schema":{"properties":(0..20).map(|i|(format!("arg{i:02}"),json!({}))).collect::<serde_json::Map<_,_>>()},
        "examples":[{"args":{"text":"x".repeat(4096)}}]});
    let output = cli(&["help","large","--text"],json!({"commands":[row],"total":1,"next_after":null}),
        json!({"paged":true,"name":"large","summary":false,"limit":1})).await;
    assert!(output.status.success()); let text = String::from_utf8(output.stdout).unwrap();
    assert_eq!(text.lines().count(),3); assert!(text.len()<1024); assert!(text.contains("see JSON help"));
}

#[tokio::test]
async fn help_rejects_oversized_discovery_output_before_printing() {
    let output=cli(&["help","plain"],json!({"commands":[{"name":"plain","title":"x".repeat(33*1024)}],"total":1,"next_after":null}),
        json!({"paged":true,"name":"plain","summary":false,"limit":1})).await;
    assert!(!output.status.success()); assert!(output.stdout.is_empty()); assert!(String::from_utf8_lossy(&output.stderr).contains("too_large"));
}
