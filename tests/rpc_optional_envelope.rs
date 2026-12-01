//! Real Peer frames: optional recovery requires the exact top-level response id.
use serde_json::{Value, json};
use std::time::Duration;
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use vqro::rpc::{Incoming, Peer};

#[tokio::test]
async fn history_id_after_a_megabyte_result_is_attributed_without_decoding_content() {
    let (client_io, server_io) = tokio::io::duplex(8192);
    let (reader, writer) = tokio::io::split(client_io);
    let (client, _) = Peer::spawn(reader, writer);
    client.set_max_record_bytes(1024 * 1024).unwrap(); client.enable_optional_record_discard();
    let native = tokio::spawn(async move {
        let (reader, mut writer) = tokio::io::split(server_io);
        let mut lines = BufReader::new(reader).lines();
        let request: Value = serde_json::from_str(&lines.next_line().await.unwrap().unwrap()).unwrap();
        writer.write_all(b"{\"result\":{\"nested\":{\"id\":999,\"method\":\"not-top-level\"},\"text\":\"").await.unwrap();
        let chunk = b"text with escaped quote \\\" and fake \\\"id\\\":999; ";
        for _ in 0..26000 { writer.write_all(chunk).await.unwrap(); }
        writer.write_all(format!("\"}},\"id\":{}}}\n", request["id"]).as_bytes()).await.unwrap();
        writer.flush().await.unwrap();
        let request: Value = serde_json::from_str(&lines.next_line().await.unwrap().unwrap()).unwrap();
        writer.write_all(format!("{}\n", json!({"id":request["id"],"result":"alive"})).as_bytes()).await.unwrap();
        writer.flush().await.unwrap();
    });
    assert_eq!(client.call_optional_singleflight("history", Value::Null, Duration::from_secs(5)).await.unwrap_err().kind(), "too_large");
    assert_eq!(client.call_with_timeout("control", Value::Null, Duration::from_secs(2)).await.unwrap(), "alive");
    native.await.unwrap(); client.close();
}

#[tokio::test]
async fn late_ordinary_reply_cannot_be_attributed_to_optional_history() {
    let (a, b) = tokio::io::duplex(256);
    let (ar, aw) = tokio::io::split(a); let (br, bw) = tokio::io::split(b);
    let (client, _) = Peer::spawn(ar, aw); let (server, mut incoming) = Peer::spawn(br, bw);
    client.set_max_record_bytes(512).unwrap(); client.enable_optional_record_discard();
    let ordinary = client.clone();
    let call = tokio::spawn(async move { ordinary.call_with_timeout("ordinary", Value::Null, Duration::from_millis(20)).await });
    let Some(Incoming::Request { id: old_id, .. }) = incoming.recv().await else { panic!() };
    assert!(call.await.unwrap().is_err());
    let history = client.clone();
    let call = tokio::spawn(async move { history.call_optional_singleflight("history", Value::Null, Duration::from_secs(1)).await });
    let Some(Incoming::Request { id: history_id, .. }) = incoming.recv().await else { panic!() };
    assert_ne!(old_id, history_id);
    server.respond(old_id, Ok(json!("x".repeat(4096))));
    let error = call.await.unwrap().unwrap_err();
    assert_eq!(error.kind(), "disconnected", "old reply must NOT complete history as too_large");
    assert!(client.is_closed());
}

async fn unsolicited_overcap_during_history(request: bool) {
    let (a, b) = tokio::io::duplex(256);
    let (ar, aw) = tokio::io::split(a); let (br, mut bw) = tokio::io::split(b);
    let (client, _) = Peer::spawn(ar, aw);
    client.set_max_record_bytes(512).unwrap(); client.enable_optional_record_discard();
    let history = client.clone();
    let call = tokio::spawn(async move { history.call_optional_singleflight("history", Value::Null, Duration::from_secs(1)).await });
    let mut lines = BufReader::new(br).lines();
    let history: Value = serde_json::from_str(&lines.next_line().await.unwrap().unwrap()).unwrap();
    let envelope = if request { json!({"id":history["id"],"method":"native/control","params":"x".repeat(4096)}) }
                   else { json!({"method":"native/event","params":{"text":"fake id and escaped quote \\\"".repeat(512)}}) };
    let writer = tokio::spawn(async move { let _ = bw.write_all(format!("{envelope}\n").as_bytes()).await; });
    assert_eq!(call.await.unwrap().unwrap_err().kind(), "disconnected");
    assert!(client.is_closed()); writer.abort();
}
#[tokio::test]
async fn oversized_notification_during_history_is_fail_closed() { unsolicited_overcap_during_history(false).await; }
#[tokio::test]
async fn oversized_request_with_matching_id_during_history_is_fail_closed() { unsolicited_overcap_during_history(true).await; }
