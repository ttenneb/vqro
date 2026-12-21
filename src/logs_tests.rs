use super::*;
use clap::Parser;
use serde_json::{Value, json};
use std::{fs, io::Write};

pub(super) const EPOCH: &str = "0123456789abcdef0123456789abcdef";
pub(super) fn hash(value: &str) -> String {
    format!("h:{:x}", Sha256::digest(value.as_bytes()))
}
pub(super) fn event(sequence: u64) -> Value {
    json!({"v":1,"kind":"message.admit","level":"info","ts_unix_ms":1000+sequence,"received_unix_ms":2000+sequence,"core_epoch":EPOCH,"source":"bridge","source_instance":EPOCH,"source_seq":sequence,"event_id":format!("{EPOCH}:{sequence}"),"writer":hash("writer"),"writer_category":"client","resource":hash("resource-id"),"principal":hash("principal-id"),"workspace":hash("workspace-id"),"trace":hash("trace-id"),"delivery":hash("delivery-id"),"effect":hash("effect-id"),"txn":42})
}
pub(super) fn event_line(sequence: u64) -> String {
    format!("{}\n", event(sequence))
}

#[derive(Parser)]
struct Cli {
    #[command(flatten)]
    logs: Args,
}
pub(super) fn args(values: &[&str]) -> Args {
    Cli::try_parse_from(std::iter::once("logs").chain(values.iter().copied()))
        .unwrap()
        .logs
}
pub(super) fn append(path: &std::path::Path, text: &str) {
    fs::OpenOptions::new()
        .append(true)
        .create(true)
        .open(path)
        .unwrap()
        .write_all(text.as_bytes())
        .unwrap();
}
fn legacy(ts: u64, id: &str) -> String {
    format!(
        "vqro: slow_send_pi send={id} delivery=h:bbbbbbbbbbbbbbbb total_ms=1100 owner_ms=1 preflight_ms=2 write_ms=3 ack_ms=1094 other_ms=0 slow=ack suppressed=0 ts_unix_ms={ts}\n"
    )
}
#[test]
fn legacy_time_id_filters_and_rotated_history() {
    let root = tempfile::tempdir().unwrap();
    fs::write(
        root.path().join("bridge-timing.log.1"),
        legacy(1000, "h:aaaaaaaaaaaaaaaa"),
    )
    .unwrap();
    fs::write(
        root.path().join("bridge-timing.log"),
        legacy(2000, "h:cccccccccccccccc"),
    )
    .unwrap();
    // Default structured queries never ingest bridge history.
    let mut reader = Reader::new(root.path().into(), &args(&[])).unwrap();
    assert!(reader.poll().unwrap().records.is_empty());
    let mut reader = Reader::new(
        root.path().into(),
        &args(&[
            "--source",
            "bridge",
            "--since",
            "1500",
            "--until",
            "2500",
            "--id",
            "h:cccccccccccccccc",
        ]),
    )
    .unwrap();
    let page = reader.poll().unwrap();
    assert_eq!(page.records.len(), 1);
    assert_eq!(page.records[0]["ts_unix_ms"], 2000);
    assert_eq!(page.records[0]["ack_ms"], 1094);
    assert!(page.records[0].get("core_epoch").is_none());
}
#[test]
fn legacy_projection_never_echoes_arbitrary_text_or_controls() {
    let root = tempfile::tempdir().unwrap();
    fs::write(root.path().join("serve.log"), "secret prompt\nvqro: slow_commit total_ms=1001 ts_unix_ms=1000 conn=4 req=h:aaaaaaaaaaaaaaaa secret=credential slow=\u{1b}[31m\nvqro: slow_identity total_ms=3100 persist_ms=3000 temp_sync_ms=1000 dir_sync_ms=2000 core_lock_ms=3050 core_wait_ms=50 writes=1 ts_unix_ms=1001 conn=31 req=h:1234abcd secret=credential\n").unwrap();
    let mut reader = Reader::new(root.path().into(), &args(&["--source", "serve"])).unwrap();
    let page = reader.poll().unwrap();
    assert_eq!(page.records.len(), 2);
    assert_eq!(page.records[1]["core_lock_ms"],3050);
    assert_eq!(page.records[1]["req"],"h:1234abcd");
    let rendered = serde_json::to_string(&page.records).unwrap();
    assert!(!rendered.contains("secret"));
    assert!(!rendered.contains("credential"));
    assert!(!rendered.contains("31m"));
    assert_eq!(page.records[0]["conn"], 4);
}
#[test]
fn follow_closes_handles_and_reads_rotation_without_replay() {
    let root = tempfile::tempdir().unwrap();
    let active = root.path().join("bridge-timing.log");
    fs::write(&active, legacy(1000, "h:aaaaaaaaaaaaaaaa")).unwrap();
    let mut reader = Reader::new(
        root.path().into(),
        &args(&["--source", "bridge", "--follow"]),
    )
    .unwrap();
    assert_eq!(reader.poll().unwrap().records.len(), 1);
    append(&active, &legacy(2000, "h:bbbbbbbbbbbbbbbb"));
    fs::rename(&active, root.path().join("bridge-timing.log.1")).unwrap();
    fs::write(&active, legacy(3000, "h:cccccccccccccccc")).unwrap();
    let page = reader.poll().unwrap();
    assert_eq!(
        page.records
            .iter()
            .map(|r| r["ts_unix_ms"].as_u64().unwrap())
            .collect::<Vec<_>>(),
        vec![2000, 3000]
    );
    assert!(!page.gap);
    assert!(reader.poll().unwrap().records.is_empty());
    fs::remove_file(root.path().join("bridge-timing.log.1")).unwrap();
    fs::rename(&active, root.path().join("bridge-timing.log.1")).unwrap();
    fs::write(&active, legacy(4000, "h:dddddddddddddddd")).unwrap();
    fs::remove_file(root.path().join("bridge-timing.log.1")).unwrap();
    let page = reader.poll().unwrap();
    assert!(page.gap);
    assert_eq!(page.records.len(), 1);
}
#[test]
fn follow_preserves_partial_line_and_detects_truncation() {
    let root = tempfile::tempdir().unwrap();
    let active = root.path().join("client-timing.log");
    let line = legacy(1000, "h:aaaaaaaaaaaaaaaa").replace("slow_send_pi", "slow_send_client");
    fs::write(&active, &line[..30]).unwrap();
    let mut reader = Reader::new(
        root.path().into(),
        &args(&["--source", "client", "--follow"]),
    )
    .unwrap();
    assert!(reader.poll().unwrap().records.is_empty());
    append(&active, &line[30..]);
    assert_eq!(reader.poll().unwrap().records.len(), 1);
    fs::write(&active, "\n").unwrap();
    let page = reader.poll().unwrap();
    assert_eq!(page.truncated.as_deref(), Some("client-timing.log"));
    assert!(!page.gap);
}
#[test]
fn legacy_reader_preserves_finite_snapshot_and_send_stage_metadata() {
    let root = tempfile::tempdir().unwrap();
    fs::write(root.path().join("serve.log"), "vqro: slow_snapshot_admission wait_ms=1234 method=operational.list pool=provider state=cancelled ts_unix_ms=1000\nvqro: slow_commit total_ms=1200 active=persist slow=persist ts_unix_ms=1000\n[agents] slow_send_agents total_ms=1234 snapshot_ms=1 inventory_ms=2 lock_wait_ms=3 lock_hold_ms=4 second_snapshot_ms=5 invoke_ms=6 notify_ms=7 slow=lock_wait ts_unix_ms=1000\n").unwrap();
    let mut reader = Reader::new(root.path().into(), &args(&["--source", "serve"])).unwrap();
    let page = reader.poll().unwrap();
    assert_eq!(page.records.len(), 3);
    assert_eq!(page.records[0]["pool"], "provider");
    assert_eq!(page.records[0]["method"], "operational.list");
    assert_eq!(page.records[0]["state"], "cancelled");
    assert_eq!(page.records[1]["active"], "persist");
    assert_eq!(page.records[2]["lock_wait_ms"], 3);
    assert_eq!(page.records[2]["slow"], "lock_wait");
}
#[test]
fn time_inputs_require_offset_and_validate_calendar() {
    assert_eq!(parse_time("1970-01-01T01:00:00+01:00").unwrap(), 0);
    assert_eq!(
        parse_time("2024-02-29T00:00:00.123Z").unwrap(),
        1709164800123
    );
    assert_eq!(parse_time("1709164800123").unwrap(), 1709164800123);
    for invalid in [
        "2024-02-30T00:00:00Z",
        "2024-01-01T00:00:00",
        "-1",
        "2024-01-01T00:00:00-00:00",
        "2024-01-01T25:00:00Z",
    ] {
        assert!(parse_time(invalid).is_err(), "{invalid}");
    }
    assert!(
        Reader::new(
            "unused".into(),
            &args(&["--since", "2000", "--until", "1000"])
        )
        .is_err()
    );
}
