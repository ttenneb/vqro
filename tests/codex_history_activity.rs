//! Native notifications queued before a history reply must fence its application.
use serde_json::{Value, json};
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use vqro::codex::{Change, runtime::Runtime};
use vqro::provider_client::Outcome;
use vqro::rpc::Peer;

#[tokio::test]
async fn queued_completed_activity_precedes_history_application_and_preserves_live_items() {
    let (client, server) = tokio::io::duplex(8192);
    let (reader, writer) = tokio::io::split(client);
    let (peer, incoming) = Peer::spawn(reader, writer);
    peer.enable_optional_record_discard();
    let records = Arc::new(Mutex::new(Vec::<Change>::new()));
    let observed = records.clone();
    let (notice, notice_seen) = tokio::sync::oneshot::channel();
    let notice = Mutex::new(Some(notice));
    let runtime = Runtime::new(peer.clone(), 1, "inc".into(), Some(Arc::new(move |_, _, changes, _| {
        let fenced = changes.iter().any(|c| c.kind == "notice" && c.id == "resume-history-notice"
            && c.value["display_hint"] == "conversation_gap"
            && c.value["native"]["reason"].as_str().is_some_and(|s| s.contains("new activity")));
        observed.lock().unwrap().extend(changes);
        if fenced { if let Some(done) = notice.lock().unwrap().take() { let _ = done.send(()); } }
    })));
    let (queued, queue_written) = tokio::sync::oneshot::channel();
    let native = tokio::spawn(async move {
        let (reader, mut writer) = tokio::io::split(server);
        let mut lines = BufReader::new(reader).lines();
        let mut queued = Some(queued);
        while let Some(line) = lines.next_line().await.unwrap() {
            let request: Value = serde_json::from_str(&line).unwrap();
            let result = match request["method"].as_str().unwrap() {
                "thread/resume" => json!({"thread":{"id":"native","status":{"type":"idle"}}}),
                "thread/items/list" => {
                    // All four notifications precede the history response on the wire.
                    for (method, params) in [
                        ("turn/started", json!({"threadId":"native","turn":{"id":"live","status":"inProgress"}})),
                        ("item/started", json!({"threadId":"native","item":{"type":"agentMessage","id":"same","text":""}})),
                        ("item/completed", json!({"threadId":"native","item":{"type":"agentMessage","id":"same","text":"live answer"}})),
                        ("turn/completed", json!({"threadId":"native","turn":{"id":"live","status":"completed"}})),
                    ] {
                        writer.write_all(format!("{}\n", json!({"method":method,"params":params})).as_bytes()).await.unwrap();
                    }
                    json!({"data":[
                        {"turnId":"old","item":{"id":"same","type":"agentMessage","text":"stale answer"}},
                        {"turnId":"old","item":{"id":"old-unique","type":"agentMessage","text":"unseen old answer"}}
                    ],"nextCursor":null})
                }
                "fixture/alive" => json!({"connected":true}),
                "turn/start" | "turn/steer" => panic!("this queued-notification oracle sends no input"),
                _ => json!({}),
            };
            writer.write_all(format!("{}\n", json!({"id":request["id"],"result":result})).as_bytes()).await.unwrap();
            writer.flush().await.unwrap();
            if request["method"] == "thread/items/list" { let _ = queued.take().unwrap().send(()); }
        }
    });
    assert!(matches!(runtime.invoke("endpoint-1", "inc", "agent.session", json!({"v":0,"action":"resume","session":"native"}), tokio::time::Instant::now()+Duration::from_secs(2)).await.unwrap(), Outcome::Observed(_)));
    tokio::time::timeout(Duration::from_secs(2), queue_written).await.unwrap().unwrap();
    // Peer parses notification records in wire order before this subsequent reply.
    // The runtime drain has deliberately NOT started: those events remain queued.
    assert_eq!(peer.call_with_timeout("fixture/alive", json!({}), Duration::from_secs(2)).await.unwrap(), json!({"connected":true}));
    let drained = runtime.clone();
    let drain = tokio::spawn(async move { drained.drain_native(incoming).await; });
    tokio::time::timeout(Duration::from_secs(2), notice_seen).await
        .expect("queued live cycle must produce the neutral activity-fenced history notice").unwrap();
    let records = records.lock().unwrap();
    assert!(!records.iter().any(|c| c.value["historical"] == true), "queued activity invalidates the whole old page");
    assert!(!records.iter().any(|c| c.value["content"][0]["text"] == "unseen old answer"));
    let live = records.iter().rev().find(|c| c.kind == "message" && c.value["content"][0]["text"] == "live answer").unwrap();
    assert_ne!(live.value["historical"], true);
    drop(records);
    assert_eq!(runtime.fact("endpoint-1").unwrap()["data"]["agent"]["state"], "idle");
    peer.close(); native.abort(); drain.abort();
}
