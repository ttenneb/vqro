//! Script interaction is non-breaking for legacy handlers and inherited through live proofs, never guessed from args.
use serde_json::json;
#[cfg(unix)]
use serde_json::Value;
use vqro::{client, rpc::Incoming, server::{self, Backend}};
#[cfg(unix)]
use vqro::rpc::Peer;

#[tokio::test]
async fn script_dispatch_preserves_undeclared_handlers_and_nested_proof() {
    let root = tempfile::Builder::new().prefix("vscript").tempdir().unwrap();
    let socket = root.path().join("s");
    let core = server::start(socket.clone(), root.path().join("st"), false, Backend::Fake, None).unwrap();
    let (caller, _, hello) = client::connect(&socket, "script-caller").await.unwrap();
    assert!(hello["provides"].as_array().unwrap().contains(&json!("ability/vqro.command-interaction@1")));
    let (owner, mut incoming, _) = client::connect(&socket, "script-owner").await.unwrap();
    let lean = owner.call("command.register", json!({"name":"fixture.outer","execution":{"script":true}})).await.unwrap();
    assert_eq!(lean["execution"]["script"], true);
    owner.call("command.register", json!({"name":"fixture.legacy"})).await.unwrap();
    // Execution metadata is an optional qualification, not admission to the command surface.
    for execution in [None, Some(json!({})), Some(json!({"script":false})), Some(json!({"script":true}))] {
        let mut declaration = json!({"name":"fixture.legacy"});
        if let Some(execution) = execution { declaration["execution"] = execution; }
        owner.call("command.register", declaration).await.unwrap();
        let invoking = caller.clone();
        let effect = tokio::spawn(async move { invoking.call("command.invoke", json!({"name":"fixture.legacy","interaction":"script","args":{"value":42,"context":{"layout":"main"}}})).await });
        let Some(Incoming::Request {id, method, params}) = tokio::time::timeout(std::time::Duration::from_secs(2), incoming.recv()).await.expect("script invocation must reach an undeclared handler") else { panic!("legacy callback") };
        assert_eq!(method,"command.invoke");
        assert_eq!(params["interaction"],"script");
        assert_eq!(params["args"],json!({"value":42,"context":{"layout":"main"}}));
        owner.respond(id, Ok(json!({"receipt":"original"})));
        assert_eq!(effect.await.unwrap().unwrap(),json!({"receipt":"original"}));
    }
    owner.call("command.register", json!({"name":"fixture.legacy"})).await.unwrap();
    // Owner fencing still selects atomically, independently of optional execution metadata.
    let error = caller.call("command.invoke", json!({"name":"fixture.legacy","interaction":"script","owner":"stale"})).await.unwrap_err();
    assert_eq!(error.kind(),"conflict");
    assert_eq!(error.data.as_ref().unwrap()["outcome"],"rejected");
    assert!(incoming.try_recv().is_err());
    let effect = tokio::spawn(async move { caller.call("command.invoke", json!({"name":"fixture.outer","interaction":"script"})).await });
    let Some(Incoming::Request {id, method, params}) = incoming.recv().await else { panic!("callback") };
    assert_eq!(method,"command.invoke"); assert_eq!(params["interaction"],"script");
    for requested in [None, Some("interactive"), Some("script")] {
        let mut nested = json!({"name":"fixture.legacy","invocation":params["invocation"]});
        if let Some(interaction) = requested { nested["interaction"] = json!(interaction); }
        let invoking = owner.clone();
        let effect = tokio::spawn(async move { invoking.call("command.invoke", nested).await });
        let Some(Incoming::Request {id, params,..}) = incoming.recv().await else { panic!("nested callback") };
        assert_eq!(params["name"],"fixture.legacy");
        assert_eq!(params["interaction"],"script");
        owner.respond(id, Ok(json!({"nested":true})));
        assert_eq!(effect.await.unwrap().unwrap(),json!({"nested":true}));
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
    // Dropping qualification on re-registration does not break script callers. Popup detection
    // still retains the original result and reports uncertainty, never a pre-effect rejection.
    owner.call("command.register", json!({"name":"fixture.outer"})).await.unwrap();
    let (caller, _, _) = client::connect(&socket, "script-caller").await.unwrap();
    let effect = tokio::spawn(async move { caller.call("command.invoke", json!({"name":"fixture.outer","interaction":"script"})).await });
    let Some(Incoming::Request {id, params,..}) = incoming.recv().await else { panic!("replacement callback") };
    assert_eq!(params["interaction"],"script");
    owner.respond(id, Ok(original.clone()));
    let error = effect.await.unwrap().unwrap_err();
    assert_eq!(error.kind(), "unsupported");
    assert_eq!(error.data.as_ref().unwrap()["outcome"],"indeterminate");
    assert_eq!(error.data.as_ref().unwrap()["result"],original);
    server::shutdown(&core).await;
}

#[tokio::test]
async fn near_limit_raw_popup_keeps_compact_uncertainty_instead_of_transport_too_large() {
    let root = tempfile::Builder::new().prefix("vscript").tempdir().unwrap();
    let socket = root.path().join("s");
    let core = server::start(socket.clone(), root.path().join("st"), false, Backend::Fake, None).unwrap();
    let (owner, mut incoming, _) = client::connect(&socket, "raw-popup-owner").await.unwrap();
    owner.call("command.register",json!({"name":"fixture.large-popup"})).await.unwrap();
    let (caller, _, _) = client::connect(&socket, "script-caller").await.unwrap();
    let effect = tokio::spawn(async move { caller.call("command.invoke",json!({"name":"fixture.large-popup","interaction":"script"})).await });
    let Some(Incoming::Request {id,..}) = incoming.recv().await else { panic!("raw popup callback") };
    let mut original = json!({"outcome":"observed","delivery":"original-delivery","padding":"","client":{"popup":{"view":"chooser"}}});
    let overhead = vqro::limits::encoded_bytes(&json!({"jsonrpc":"2.0","id":id,"result":original})) + 1;
    // The owner's valid success fits, but the additional core error wrapper does not.
    original["padding"] = json!("x".repeat(vqro::rpc::LARGE_REPLY_BYTES - overhead - 100));
    assert!(vqro::limits::encoded_bytes(&json!({"jsonrpc":"2.0","id":id,"result":original})) + 1 <= vqro::rpc::LARGE_REPLY_BYTES);
    owner.respond(id,Ok(original));
    let error = effect.await.unwrap().unwrap_err();
    assert_eq!(error.kind(),"unsupported");
    let data = error.data.unwrap();
    assert_eq!(data["outcome"],"indeterminate");
    assert_eq!(data["incomplete"],true);
    assert_eq!(data["next"]["text"],"inspect the original delivery; do not resend.");
    assert_eq!(data["result_summary"]["popup_requested"],true);
    assert_eq!(data["result_summary"]["delivery"],"original-delivery");
    assert_eq!(data["result_summary"]["outcome"],"observed");
    assert!(data.get("result").is_none(),"do not present partial evidence as the complete original result");
    assert!(vqro::limits::encoded_bytes(&data)<1024);
    assert!(incoming.try_recv().is_err(),"no fallback or replay");
    server::shutdown(&core).await;
}

#[tokio::test]
async fn non_tty_cli_runs_undeclared_commands_and_refuses_the_chooser_result() {
    let root = tempfile::Builder::new().prefix("vscript").tempdir().unwrap();
    let socket = root.path().join("s");
    let core = server::start(socket.clone(), root.path().join("st"), false, Backend::Fake, None).unwrap();
    let (owner, mut incoming, _) = client::connect(&socket, "undeclared-owner").await.unwrap();
    owner.call("command.register",json!({"name":"fixture.undeclared"})).await.unwrap();
    for (args, popup) in [
        (vec!["run","fixture.undeclared"],false),
        (vec!["call","command.invoke","{\"name\":\"fixture.undeclared\"}"],false),
        (vec!["run","fixture.undeclared"],true),
        (vec!["call","command.invoke","{\"name\":\"fixture.undeclared\"}"],true),
        (vec!["run","--json","fixture.undeclared"],true),
    ] {
        let json_error = args.contains(&"--json");
        let mut command = tokio::process::Command::new(env!("CARGO_BIN_EXE_vqro"));
        command.args(&args).env_clear().env("HOME",root.path()).env("VQRO_SOCKET",&socket)
            .stdin(std::process::Stdio::null()).kill_on_drop(true);
        let output = tokio::spawn(async move { tokio::time::timeout(std::time::Duration::from_secs(5),command.output()).await.unwrap().unwrap() });
        let Some(Incoming::Request {id, params,..}) = tokio::time::timeout(std::time::Duration::from_secs(3),incoming.recv()).await.unwrap() else { panic!("undeclared callback") };
        assert_eq!(params["interaction"],"script");
        let original = if popup { json!({"receipt":"original","client":{"popup":{"view":"chooser"}}}) }
            else { json!({"receipt":"original"}) };
        // The popup request is the handler result, not a request the CLI must answer or wait for.
        // Earlier effects cannot be undone or relabelled as a clean pre-effect rejection.
        owner.respond(id,Ok(original.clone()));
        let output = output.await.unwrap();
        if popup {
            assert!(!output.status.success()); assert!(output.stdout.is_empty());
            if json_error {
                let error: serde_json::Value = serde_json::from_slice(&output.stderr).unwrap();
                assert_eq!(error["error"]["data"]["outcome"],"indeterminate");
                assert_eq!(error["error"]["data"]["result"],original);
                assert_eq!(error["error"]["data"]["next"]["text"],"inspect the original delivery; do not resend.");
            } else {
                let text = String::from_utf8(output.stderr).unwrap();
                assert_eq!(text.lines().count(),2,"{text}");
                assert!(text.contains("popup"));
                assert!(text.ends_with("next: inspect the original delivery; do not resend.\n"));
            }
        } else {
            assert!(output.status.success(),"{:?}",output.stderr); assert!(output.stderr.is_empty());
            assert_eq!(serde_json::from_slice::<serde_json::Value>(&output.stdout).unwrap(),original);
        }
        assert!(incoming.try_recv().is_err(),"no chooser answer, fallback or replay");
    }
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
async fn cli_old_peer_dispatches_without_a_support_gate_and_legacy_is_explicit() {
    for (args, expected) in [
        (vec!["run","fixture"],json!({"name":"fixture","args":null,"interaction":"script"})),
        (vec!["call","command.invoke","{\"name\":\"fixture\"}"],json!({"name":"fixture","interaction":"script"})),
    ] {
        let output = mock_cli(&args,json!([]),Some(Ok(json!({"original":true}))),expected).await;
        assert!(output.status.success()); assert!(output.stderr.is_empty());
        assert_eq!(serde_json::from_slice::<Value>(&output.stdout).unwrap(),json!({"original":true}));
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
