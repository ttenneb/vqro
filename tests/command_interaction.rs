//! Strict interaction is checked at selection, inherited through live proofs, never guessed from args.
use serde_json::json;
#[cfg(unix)]
use serde_json::Value;
use vqro::{client, rpc::Incoming, server::{self, Backend}};
#[cfg(unix)]
use vqro::rpc::Peer;

#[tokio::test]
async fn script_selection_checks_current_declaration_and_nested_proof() {
    let root = tempfile::Builder::new().prefix("vscript").tempdir().unwrap();
    let socket = root.path().join("s");
    let core = server::start(socket.clone(), root.path().join("st"), false, Backend::Fake, None).unwrap();
    let (caller, _, hello) = client::connect(&socket, "script-caller").await.unwrap();
    assert!(hello["provides"].as_array().unwrap().contains(&json!("ability/vqro.command-interaction@1")));
    let (owner, mut incoming, _) = client::connect(&socket, "script-owner").await.unwrap();
    let lean = owner.call("command.register", json!({"name":"fixture.outer","execution":{"script":true}})).await.unwrap();
    assert_eq!(lean["execution"]["script"], true);
    owner.call("command.register", json!({"name":"fixture.legacy"})).await.unwrap();
    let refusal = caller.call("command.invoke", json!({"name":"fixture.legacy","interaction":"script"})).await.unwrap_err();
    assert_eq!(refusal.kind(), "unsupported");
    assert_eq!(refusal.data.as_ref().unwrap()["outcome"], "rejected");
    assert!(incoming.try_recv().is_err(), "unsupported handler must never be called");
    let effect = tokio::spawn(async move { caller.call("command.invoke", json!({"name":"fixture.outer","interaction":"script"})).await });
    let Some(Incoming::Request {id, method, params}) = incoming.recv().await else { panic!("callback") };
    assert_eq!(method,"command.invoke"); assert_eq!(params["interaction"],"script");
    for requested in [None, Some("interactive"), Some("script")] {
        let mut nested = json!({"name":"fixture.legacy","invocation":params["invocation"]});
        if let Some(interaction) = requested { nested["interaction"] = json!(interaction); }
        let error = owner.call("command.invoke", nested).await.unwrap_err();
        assert!(matches!(error.kind(), "unsupported" | "invalid"));
        assert_eq!(error.data.as_ref().unwrap()["outcome"], "rejected");
        assert!(incoming.try_recv().is_err(), "proof must not downgrade script to legacy");
    }
    owner.respond(id, Ok(json!({"sent":false})));
    assert_eq!(effect.await.unwrap().unwrap(), json!({"sent":false}));
    let (popup_caller, _, _) = client::connect(&socket, "popup-caller").await.unwrap();
    let popup_effect = tokio::spawn(async move { popup_caller.call("command.invoke", json!({"name":"fixture.outer","interaction":"script"})).await });
    let Some(Incoming::Request {id,..}) = incoming.recv().await else { panic!("popup callback") };
    let original = json!({"outcome":"accepted","delivery":"original","client":{"popup":{"view":"chooser"}}});
    owner.respond(id, Ok(original.clone()));
    let error = popup_effect.await.unwrap().unwrap_err();
    assert_eq!(error.kind(), "unsupported");
    assert_eq!(error.data.as_ref().unwrap()["outcome"], "indeterminate");
    assert_eq!(error.data.as_ref().unwrap()["result"], original);
    // Replacement drops qualification; discovery cannot authorize a stale script dispatch.
    owner.call("command.register", json!({"name":"fixture.outer"})).await.unwrap();
    let (caller, _, _) = client::connect(&socket, "script-caller").await.unwrap();
    let error = caller.call("command.invoke", json!({"name":"fixture.outer","interaction":"script"})).await.unwrap_err();
    assert_eq!(error.kind(), "unsupported");
    assert!(incoming.try_recv().is_err());
    server::shutdown(&core).await;
}

#[cfg(unix)]
async fn mock_cli(args: &[&str], abilities: Value, response: Option<Result<Value, vqro::rpc::RpcError>>, expected: Value) -> std::process::Output {
    let root = tempfile::Builder::new().prefix("vscript").tempdir().unwrap();
    let socket = root.path().join("s");
    let listener = tokio::net::UnixListener::bind(&socket).unwrap();
    let mock = tokio::spawn(async move {
        let (stream, _) = listener.accept().await.unwrap(); let (r,w) = stream.into_split();
        let (peer, mut incoming) = Peer::spawn(r,w);
        let Some(Incoming::Request{id,method,..}) = incoming.recv().await else { panic!("hello") };
        assert_eq!(method,"hello"); peer.respond(id, Ok(json!({"provides":abilities})));
        if let Some(response) = response {
            let Some(Incoming::Request{id,method,params}) = incoming.recv().await else { panic!("invoke") };
            assert_eq!(method,"command.invoke"); assert_eq!(params,expected);
            peer.respond(id, response);
        }
        assert!(incoming.recv().await.is_none(), "no fallback/replay");
    });
    let output = tokio::time::timeout(std::time::Duration::from_secs(5), tokio::process::Command::new(env!("CARGO_BIN_EXE_vqro"))
        .args(args).env_clear().env("HOME",root.path()).env("VQRO_SOCKET",socket).kill_on_drop(true).output()).await.unwrap().unwrap();
    tokio::time::timeout(std::time::Duration::from_secs(1), mock).await.unwrap().unwrap();
    output
}

#[cfg(unix)]
#[tokio::test]
async fn cli_old_peer_refuses_before_dispatch_and_legacy_is_explicit() {
    for args in [vec!["run","fixture"], vec!["call","command.invoke","{\"name\":\"fixture\"}"]] {
        let output = mock_cli(&args,json!([]),None,Value::Null).await;
        assert!(!output.status.success()); assert!(output.stdout.is_empty());
        let text = String::from_utf8(output.stderr).unwrap();
        assert_eq!(text.lines().count(),2,"{text}"); assert!(text.lines().nth(1).unwrap().starts_with("next: "));
    }
    let output = mock_cli(&["run","--legacy-interaction","fixture"], json!([]), Some(Ok(json!({"legacy":true}))),
        json!({"name":"fixture","args":null})).await;
    assert!(output.status.success()); assert_eq!(serde_json::from_slice::<Value>(&output.stdout).unwrap(),json!({"legacy":true}));
}

#[cfg(unix)]
#[tokio::test]
async fn cli_error_preserves_data_escapes_and_never_executes_next() {
    let mut error = vqro::rpc::RpcError::new("invalid","runtime required\n\u{1b}[31m\u{202e}");
    error.data = Some(json!({"kind":"invalid","outcome":"rejected","choices":["configured"],"next":{"text":"Choose\na runtime","argv":["vqro","help","pi.new"]}}));
    let expected = json!({"name":"pi.new","args":null,"interaction":"script"});
    let abilities = json!(["ability/vqro.command-interaction@1"]);
    let output = mock_cli(&["run","pi.new"],abilities.clone(),Some(Err(error.clone())),expected.clone()).await;
    assert!(!output.status.success()); assert!(output.stdout.is_empty());
    let text = String::from_utf8(output.stderr).unwrap();
    assert_eq!(text.lines().count(),2,"{text}"); assert!(text.contains("next: ")); assert!(!text.contains('\u{1b}')); assert!(!text.contains('\u{202e}'));
    let output = mock_cli(&["run","--json","pi.new"],abilities,Some(Err(error.clone())),expected).await;
    assert!(!output.status.success()); assert!(output.stdout.is_empty());
    let envelope: Value = serde_json::from_slice(&output.stderr).unwrap();
    assert_eq!(envelope["error"]["data"],error.data.unwrap());
}

#[cfg(unix)]
#[tokio::test]
async fn cli_indeterminate_overrides_unsafe_next_and_popup_does_not_claim_rejection() {
    let mut error = vqro::rpc::RpcError::new("timeout","delivery unknown");
    error.data = Some(json!({"kind":"timeout","outcome":"indeterminate","next":{"text":"resend it"}}));
    let abilities = json!(["ability/vqro.command-interaction@1"]);
    let expected = json!({"name":"fixture","args":null,"interaction":"script"});
    let output = mock_cli(&["run","fixture"],abilities.clone(),Some(Err(error)),expected.clone()).await;
    assert!(String::from_utf8(output.stderr).unwrap().ends_with("next: inspect the original delivery; do not resend.\n"));
    let output = mock_cli(&["run","--json","fixture"],abilities,Some(Ok(json!({"client":{"popup":{"view":"chooser"}}}))),expected).await;
    assert!(!output.status.success()); assert!(output.stdout.is_empty());
    let envelope: Value = serde_json::from_slice(&output.stderr).unwrap();
    assert_eq!(envelope["error"]["data"]["outcome"],"indeterminate");
    assert_eq!(envelope["error"]["data"]["result"]["client"]["popup"]["view"],"chooser");
}

#[cfg(unix)]
#[tokio::test]
async fn cli_bounded_errors_keep_classification_and_parser_errors_need_no_core() {
    let mut error = vqro::rpc::RpcError::new("timeout\u{202e}","\0".repeat(50000));
    error.data = Some(json!({"kind":"timeout\u{202e}","outcome":"indeterminate","receipt":{"text":"x".repeat(50000)},"next":{"text":"\0".repeat(50000)}}));
    let output = mock_cli(&["run","--json","fixture"],json!(["ability/vqro.command-interaction@1"]),Some(Err(error)),
        json!({"name":"fixture","args":null,"interaction":"script"})).await;
    assert!(!output.status.success()); assert!(output.stdout.is_empty()); assert!(output.stderr.len()<=32*1024);
    let text = String::from_utf8(output.stderr).unwrap();
    assert!(!text.contains('\u{202e}')); assert_eq!(text.lines().count(),1);
    let envelope: Value = serde_json::from_str(&text).unwrap();
    assert_eq!(envelope["error"]["data"]["outcome"],"indeterminate");
    assert_eq!(envelope["error"]["data"]["incomplete"],true);
    for (field,value) in [("kind",json!("\u{202e}".repeat(40000))), ("outcome",json!("\0".repeat(40000))),
                          ("outcome",json!({"oversized":"x".repeat(40000)}))] {
        let mut data = json!({"kind":"invalid","outcome":"indeterminate"}); data[field] = value;
        let mut error = vqro::rpc::RpcError::new("invalid", "fixture error"); error.data = Some(data);
        let output = mock_cli(&["run","--json","fixture"],json!(["ability/vqro.command-interaction@1"]),Some(Err(error)),
            json!({"name":"fixture","args":null,"interaction":"script"})).await;
        assert!(!output.status.success()); assert!(output.stdout.is_empty());
        assert!(output.stderr.len()<=32*1024, "unbounded {field}: {} bytes",output.stderr.len());
        let text = String::from_utf8(output.stderr).unwrap(); assert!(!text.contains('\u{202e}'));
        let envelope: Value = serde_json::from_str(&text).unwrap();
        assert_eq!(envelope["error"]["data"]["incomplete"],true);
        assert_eq!(envelope["error"]["data"]["next"]["text"],"inspect the original delivery; do not resend.");
    }
    for args in [vec!["run"], vec!["run","--json"]] {
        let output = tokio::process::Command::new(env!("CARGO_BIN_EXE_vqro")).args(&args).env_clear().output().await.unwrap();
        assert!(!output.status.success()); assert!(output.stdout.is_empty());
        if args.contains(&"--json") { assert!(serde_json::from_slice::<Value>(&output.stderr).unwrap()["error"]["data"]["next"].is_object()); }
        else { assert_eq!(String::from_utf8(output.stderr).unwrap().lines().count(),2); }
    }
}
