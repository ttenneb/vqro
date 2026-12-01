use super::*;
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};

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
    assert!(late.iter().any(|c| c.id == "resume-history-notice" && c.value["content"][0]["text"].as_str().is_some_and(|s| s.contains("new activity"))));
    assert!(!late.iter().any(|c| c.value["historical"] == true), "old items cannot append after a completed live cycle");
    let live = records.iter().rev().find(|c| c.kind == "message" && c.value["content"][0]["text"] == "live answer").unwrap();
    assert_ne!(live.value["historical"], true);
    drop(records);
    assert_eq!(turns.load(Ordering::Relaxed), 1, "only the explicit synthetic public send, never history replay");
    peer.close(); native.abort(); drain.abort();
}
