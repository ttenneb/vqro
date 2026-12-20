//! Actual Peer framing at the production 1 MiB native limit; no runtime/model/login.
use serde_json::{Value, json};
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use vqro::codex::{Change, runtime::Runtime};
use vqro::provider_client::Outcome;
use vqro::rpc::Peer;

#[tokio::test]
async fn oversized_saved_history_is_not_requested_and_resumed_rpc_survives() {
    let (client, server) = tokio::io::duplex(64 * 1024);
    let (reader, writer) = tokio::io::split(client);
    let (peer, incoming) = Peer::spawn(reader, writer);
    peer.set_max_record_bytes(1024 * 1024).unwrap();
    let ledger = Arc::new(Mutex::new(Vec::<Value>::new()));
    let requests = ledger.clone();
    let records = Arc::new(Mutex::new(Vec::<Change>::new()));
    let observed = records.clone();
    let (notice_sent, notice_observed) = tokio::sync::oneshot::channel();
    let notice_sent = Mutex::new(Some(notice_sent));
    let runtime = Runtime::new(peer.clone(), 1, "inc".into(), Some(Arc::new(move |_, _, changes, _| {
        let fallback_notice = changes.iter().any(|change| change.kind == "notice"
            && change.id == "resume-history-notice"
            && change.value["text"] == "Earlier messages not shown"
            && change.value["display_hint"] == "conversation_gap"
            && change.value["native"]["reason"] == "Earlier messages could not be shown.");
        observed.lock().unwrap().extend(changes);
        if fallback_notice {
            if let Some(sent) = notice_sent.lock().unwrap().take() { let _ = sent.send(()); }
        }
    })));
    let drain_runtime = runtime.clone();
    let drain = tokio::spawn(async move { drain_runtime.drain_native(incoming).await; });
    let native = tokio::spawn(async move {
        let (reader, mut writer) = tokio::io::split(server);
        let mut lines = BufReader::new(reader).lines();
        // Each item is small; aggregation alone makes the optional history unsafe.
        let items: Vec<_> = (0..1024).map(|i| json!({"id":format!("m{i}"),"type":"agentMessage","text":"x".repeat(1200)})).collect();
        let history = json!({"thread":{"id":"native-thread","turns":[{"id":"past-turn","items":items}]}});
        assert!(serde_json::to_vec(&history).unwrap().len() > 1024 * 1024);
        while let Some(line) = lines.next_line().await.unwrap() {
            let request: Value = serde_json::from_str(&line).unwrap();
            requests.lock().unwrap().push(request.clone());
            let result = match request["method"].as_str().unwrap() {
                "thread/resume" => json!({"thread":{"id":"native-thread","status":{"type":"idle"}}}),
                // Before the fix this actual >cap response closes the Peer. It
                // remains server-side after the fix: unsupported content is not read.
                "thread/read" if request["params"]["includeTurns"] == true => history.clone(),
                "thread/turns/list" | "thread/items/list" => {
                    // Even notLoaded can return an unrestricted historical
                    // Turn.error message. Optional metadata is not byte-safe.
                    let metadata = json!({"data":[{"id":"past-turn","items":[],"itemsView":"notLoaded","status":"failed","error":{"message":"x".repeat(1200 * 1024)}}],"nextCursor":null});
                    assert!(serde_json::to_vec(&metadata).unwrap().len() > 1024 * 1024);
                    metadata
                }
                "fixture/alive" => json!({"connected":true}),
                "turn/start" | "turn/steer" => panic!("history must never call a model"),
                _ => json!({}),
            };
            let bytes = format!("{}\n", json!({"id":request["id"],"result":result}));
            if writer.write_all(bytes.as_bytes()).await.is_err() { break; }
            if writer.flush().await.is_err() { break; }
        }
    });
    let result = runtime.invoke("endpoint-1", "inc", "agent.session",
        json!({"v":0,"action":"resume","session":"native-thread"}),
        tokio::time::Instant::now() + Duration::from_secs(5)).await.unwrap();
    assert!(matches!(result, Outcome::Observed(_)));
    // Session ACK and an unrelated RPC are not a join with detached history.
    tokio::time::timeout(Duration::from_secs(2), notice_observed).await
        .expect("detached history must publish its explicit fallback notice")
        .expect("fallback-notice observer must remain alive");
    let alive = peer.call_with_timeout("fixture/alive", json!({}), Duration::from_secs(2)).await;
    assert_eq!(alive.expect("optional oversized history must not close resumed native RPC"), json!({"connected":true}));
    let log = ledger.lock().unwrap();
    assert_eq!(log.iter().find(|r| r["method"] == "thread/resume").unwrap()["params"]["excludeTurns"], true);
    assert!(!log.iter().any(|r| r["method"] == "thread/read" && r["params"]["includeTurns"] == true));
    assert!(!log.iter().any(|r| matches!(r["method"].as_str(), Some("thread/turns/list" | "thread/items/list"))));
    drop(log);
    let changes = records.lock().unwrap();
    assert!(changes.iter().any(|c| c.kind == "notice" && c.value["display_hint"] == "conversation_gap"
        && c.value["native"]["reason"].as_str().is_some_and(|s| s.contains("Earlier messages could not be shown"))));
    assert!(changes.iter().any(|c| c.kind == "state" && c.value["state"] == "idle"));
    drop(changes);
    peer.close();
    native.abort();
    drain.abort();
}
