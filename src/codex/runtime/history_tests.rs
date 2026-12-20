use super::*;
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};

async fn relay104_history_result(response: Result<Value, RpcError>) -> Vec<Change> {
    let (client, _server) = tokio::io::duplex(8192);
    let (reader, writer) = tokio::io::split(client);
    let (peer, _incoming) = Peer::spawn(reader, writer);
    let records = Arc::new(Mutex::new(Vec::<Change>::new()));
    let observed = records.clone();
    let runtime = Runtime::new(peer.clone(), 1, "inc".into(), Some(Arc::new(move |_, _, items, _| {
        observed.lock().unwrap().extend(items);
    })));
    let (epoch, activity) = {
        let mut endpoint = runtime.slots[0].endpoint.lock().unwrap();
        endpoint.set_session_response_from(&json!({"thread":{"id":"native","status":{"type":"idle"}}}),
            "history-epoch".into(), "rpc:thread/resume").unwrap();
        assert_eq!(endpoint.state, "idle");
        assert!(endpoint.own_inputs_quiescent());
        (endpoint.epoch.clone(), endpoint.history_activity)
    };
    assert!(activity.is_some());
    runtime.finish_history_read(HistoryRead { index: 0, thread: "native".into(), epoch, activity, response });
    peer.close();
    let result = records.lock().unwrap().clone();
    result
}

#[tokio::test]
async fn relay104_complete_codex_history_has_no_distinction_notice() {
    let changes = relay104_history_result(Ok(json!({"data":[{"turnId":"old","item":{
        "type":"agentMessage","id":"old","text":"past answer"}}],"nextCursor":null}))).await;
    assert!(changes.iter().any(|change| change.value["historical"] == true));
    assert!(!changes.iter().any(|change| change.id == "resume-history-notice"));
}

#[tokio::test]
async fn relay104_omitted_codex_history_uses_the_generic_gap_marker() {
    let changes = relay104_history_result(Ok(json!({"data":[],"nextCursor":"more"}))).await;
    let gap = changes.iter().find(|change| change.id == "resume-history-notice").unwrap();
    assert_eq!(gap.kind, "notice");
    assert_eq!(gap.value["text"], "Earlier messages not shown");
    assert_eq!(gap.value["display_hint"], "conversation_gap");
    assert!(gap.value["native"]["reason"].as_str().unwrap().contains("count unknown"));
}

#[tokio::test]
async fn relay104_failed_codex_history_uses_the_generic_gap_marker() {
    let changes = relay104_history_result(Err(RpcError::new("too_large", "synthetic reply limit"))).await;
    let gap = changes.iter().find(|change| change.id == "resume-history-notice").unwrap();
    assert_eq!(gap.kind, "notice");
    assert_eq!(gap.value["display_hint"], "conversation_gap");
    assert!(gap.value["native"]["reason"].as_str().unwrap().contains("too large"));
}

#[tokio::test]
async fn completed_public_send_before_held_history_completion_keeps_live_items() {
    let (client, server) = tokio::io::duplex(8192);
    let (reader, writer) = tokio::io::split(client);
    let (peer, incoming) = Peer::spawn(reader, writer);
    peer.enable_optional_record_discard();
    let records = Arc::new(Mutex::new(Vec::<Change>::new()));
    let observed = records.clone();
    let (changed, mut changes) = watch::channel(0u64);
    let runtime = Runtime::new(peer.clone(), 1, "inc".into(), Some(Arc::new(move |_, _, items, _| {
        observed.lock().unwrap().extend(items);
        changed.send_modify(|n| *n += 1);
    })));
    // Hold only the history application, not native reads or the public send.
    // Production completion uses this exact finish_history_read application point.
    let mut held = runtime.history_results.lock().unwrap().take().unwrap();
    let (_unused, empty) = tokio::sync::mpsc::channel(1);
    *runtime.history_results.lock().unwrap() = Some(empty);
    let drained = runtime.clone();
    let drain = tokio::spawn(async move { drained.drain_native(incoming).await; });
    let turns = Arc::new(AtomicU64::new(0));
    let native_turns = turns.clone();
    let native = tokio::spawn(async move {
        let (reader, mut writer) = tokio::io::split(server);
        let mut lines = BufReader::new(reader).lines();
        while let Some(line) = lines.next_line().await.unwrap() {
            let request: Value = serde_json::from_str(&line).unwrap();
            let result = match request["method"].as_str().unwrap() {
                "thread/resume" => json!({"thread":{"id":"native","status":{"type":"idle"}}}),
                "thread/items/list" => json!({"data":[
                    {"turnId":"old","item":{"type":"agentMessage","id":"same","text":"stale text"}},
                    {"turnId":"old","item":{"type":"agentMessage","id":"old-unique","text":"previously unseen old text"}}
                ],"nextCursor":null}),
                "turn/start" => {
                    native_turns.fetch_add(1, Ordering::Relaxed);
                    for (method, params) in [
                        ("turn/started", json!({"threadId":"native","turn":{"id":"live","status":"inProgress"}})),
                        ("item/started", json!({"threadId":"native","item":{"type":"agentMessage","id":"same","text":""}})),
                        ("item/completed", json!({"threadId":"native","item":{"type":"agentMessage","id":"same","text":"live answer"}})),
                        ("turn/completed", json!({"threadId":"native","turn":{"id":"live","status":"completed"}})),
                    ] {
                        writer.write_all(format!("{}\n", json!({"method":method,"params":params})).as_bytes()).await.unwrap();
                    }
                    json!({"turn":{"id":"live","status":"completed"}})
                }
                _ => json!({}),
            };
            writer.write_all(format!("{}\n", json!({"id":request["id"],"result":result})).as_bytes()).await.unwrap();
            writer.flush().await.unwrap();
        }
    });
    assert!(matches!(runtime.invoke("endpoint-1", "inc", "agent.session", json!({"v":0,"action":"resume","session":"native"}), Instant::now()+Duration::from_secs(2)).await.unwrap(), Outcome::Observed(_)));
    assert!(!records.lock().unwrap().iter().any(|change| change.id == "resume-history-notice"),
        "pending history does not publish an unconditional loading distinction");
    let history = tokio::time::timeout(Duration::from_secs(2), held.recv()).await.unwrap().unwrap();
    let sent = runtime.invoke("endpoint-1", "inc", "agent.send", json!({"v":0,"mode":"admit","delivery":"live-delivery","origin":{"principal":"p","actor":"a","kind":"agent"},"content":[{"type":"text","text":"synthetic live input"}]}), Instant::now()+Duration::from_secs(2)).await.unwrap();
    assert!(!matches!(sent, Outcome::Rejected { .. }));
    tokio::time::timeout(Duration::from_secs(2), async {
        loop {
            let fact = runtime.fact("endpoint-1").unwrap();
            let agent = &fact["data"]["agent"];
            if agent["state"] == "idle" && agent["completion"]["id"] == "live"
                && agent["_codex"]["input_ledger"]["pending"] == 0 { break; }
            changes.changed().await.unwrap();
        }
    }).await.expect("public send must complete and return to empty idle before late history");
    let before = records.lock().unwrap().len();
    runtime.finish_history_read(history);
    let records = records.lock().unwrap();
    let late = &records[before..];
    assert!(late.iter().any(|c| c.kind == "notice" && c.id == "resume-history-notice"
        && c.value["display_hint"] == "conversation_gap"
        && c.value["native"]["reason"].as_str().is_some_and(|s| s.contains("new activity"))));
    assert!(!late.iter().any(|c| c.value["historical"] == true), "old items cannot append after a completed live cycle");
    let live = records.iter().rev().find(|c| c.kind == "message" && c.value["content"][0]["text"] == "live answer").unwrap();
    assert_ne!(live.value["historical"], true);
    drop(records);
    assert_eq!(turns.load(Ordering::Relaxed), 1, "only the explicit synthetic public send, never history replay");
    peer.close(); native.abort(); drain.abort();
}
