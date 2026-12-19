use super::tests::{EPOCH, args, event, event_line, hash};
use super::*;
use serde_json::{Value, json};
use std::fs;

#[test]
fn structured_filters_are_anded_and_ids_are_ored_with_typed_digests() {
    let root = tempfile::tempdir().unwrap();
    fs::write(root.path().join("events.jsonl"), event_line(1)).unwrap();
    for filters in [
        vec!["--agent".to_owned(), "resource:resource-id".to_owned()],
        vec!["--agent".to_owned(), "principal:principal-id".to_owned()],
        vec![
            "--workspace".to_owned(),
            "workspace-id".to_owned(),
            "--id".to_owned(),
            "trace-id".to_owned(),
        ],
        vec!["--id".to_owned(), format!("trace:{}", hash("trace-id"))],
        vec!["--id".to_owned(), format!("effect:{EPOCH}:effect-id")],
        vec!["--id".to_owned(), format!("txn:{EPOCH}:42")],
        vec!["--id".to_owned(), hash("delivery-id")[..18].to_owned()],
        vec![
            "--kind".to_owned(),
            "message.admit".to_owned(),
            "--event-source".to_owned(),
            "bridge".to_owned(),
        ],
    ] {
        let refs = filters.iter().map(String::as_str).collect::<Vec<_>>();
        let mut reader = Reader::new(root.path().into(), &args(&refs)).unwrap();
        assert_eq!(reader.poll().unwrap().records.len(), 1, "{filters:?}");
    }
    for filters in [
        vec!["--id", "delivery-id", "--kind", "agent.done"],
        vec!["--agent", "resource:principal-id"],
        vec!["--since", "1002"],
        vec!["--until", "1000"],
    ] {
        let mut reader = Reader::new(root.path().into(), &args(&filters)).unwrap();
        assert!(reader.poll().unwrap().records.is_empty(), "{filters:?}");
    }
}
#[test]
fn schema_projection_preserves_qualified_parent_and_all_core_metadata() {
    let root = tempfile::tempdir().unwrap();
    let mut record = event(1);
    record["parent"] =
        json!({"kind":"effect","id":hash("parent"),"boot":hash("boot"),"provenance":"adapter"});
    record["provenance"] = json!("asserted");
    record["agent_epoch"] = json!(hash("agent-lifetime"));
    record["reverts"] = json!(41);
    fs::write(root.path().join("events.jsonl"), format!("{record}\n")).unwrap();
    let mut reader = Reader::new(root.path().into(), &args(&[])).unwrap();
    assert_eq!(reader.poll().unwrap().records, vec![record]);
    let mut reader = Reader::new(root.path().into(), &args(&["--id", "parent:parent"])).unwrap();
    assert_eq!(reader.poll().unwrap().records.len(), 1);
}
#[test]
fn scanner_bounds_line_size_skips_unknown_versions_and_retains_limited_tail() {
    let root = tempfile::tempdir().unwrap();
    let mut future = event(1);
    future["v"] = json!(99);
    let lines = format!(
        "{}\nnot json\n{future}\n{}{}unfinished",
        "x".repeat(3000),
        event_line(1),
        event_line(2)
    );
    fs::write(root.path().join("events.jsonl"), lines).unwrap();
    let mut reader = Reader::new(root.path().into(), &args(&["--limit", "1"])).unwrap();
    let page = reader.poll().unwrap();
    assert_eq!(page.records, vec![event(2)]);
    assert_eq!(page.skipped, 4);
    assert!(!page.gap); // Selecting a historical tail is intentional, not unseen follow loss.
}
#[test]
fn structured_follow_preserves_clock_rollback_without_inventing_loss_from_sequence_gaps() {
    let root = tempfile::tempdir().unwrap();
    let active = root.path().join("events.jsonl");
    fs::write(&active, event_line(1)).unwrap();
    let mut reader = Reader::new(
        root.path().into(),
        &args(&["--follow", "--kind", "message.admit"]),
    )
    .unwrap();
    assert_eq!(reader.poll().unwrap().records.len(), 1);
    let mut hidden = event(3);
    hidden["kind"] = json!("slow.step");
    let mut rollback = event(4);
    rollback["ts_unix_ms"] = json!(1);
    super::tests::append(&active, &format!("{hidden}\n{rollback}\n"));
    fs::rename(&active, root.path().join("events.jsonl.1")).unwrap();
    fs::write(&active, event_line(5)).unwrap();
    let page = reader.poll().unwrap();
    assert!(!page.gap);
    assert_eq!(page.records, vec![rollback, event(5)]);
    assert!(reader.poll().unwrap().records.is_empty());
}
#[test]
fn follow_limit_selects_history_not_new_events_and_reports_partial_rotations() {
    let root = tempfile::tempdir().unwrap();
    let active = root.path().join("events.jsonl");
    fs::write(&active, event_line(1)).unwrap();
    let mut reader = Reader::new(root.path().into(), &args(&["--follow", "--limit", "1"])).unwrap();
    reader.poll().unwrap();
    super::tests::append(
        &active,
        &format!("{}{}partial", event_line(2), event_line(3)),
    );
    fs::rename(&active, root.path().join("events.jsonl.1")).unwrap();
    fs::write(&active, event_line(4)).unwrap();
    let page = reader.poll().unwrap();
    assert!(!page.gap);
    assert_eq!(page.records, vec![event(2), event(3), event(4)]);
    assert_eq!(page.skipped, 1);
}
#[test]
fn bounded_follow_overflow_is_explicit_and_epoch_change_is_not_replayed() {
    let root = tempfile::tempdir().unwrap();
    let active = root.path().join("events.jsonl");
    fs::write(&active, event_line(1)).unwrap();
    let mut reader = Reader::new(root.path().into(), &args(&["--follow"])).unwrap();
    reader.poll().unwrap();
    let lines = (2..=1003).map(event_line).collect::<String>();
    super::tests::append(&active, &lines);
    let page = reader.poll().unwrap();
    assert!(page.gap);
    assert_eq!(page.records.len(), 1000);
    assert_eq!(page.records.first().unwrap()["source_seq"], 4);
    let mut next_epoch = event(1);
    next_epoch["core_epoch"] = json!("fedcba9876543210fedcba9876543210");
    next_epoch["source_instance"] = next_epoch["core_epoch"].clone();
    next_epoch["event_id"] = json!("fedcba9876543210fedcba9876543210:1");
    super::tests::append(&active, &format!("{}{next_epoch}\n", event_line(1003)));
    let page = reader.poll().unwrap();
    assert!(!page.gap);
    assert_eq!(page.records, vec![event(1003), next_epoch]);
}
#[test]
fn actual_recorder_metadata_round_trips_without_schema_loss() {
    use crate::event_log::{Event, Recorder};
    let root = tempfile::tempdir().unwrap();
    let path = root.path().join("events.jsonl");
    let (release, start) = std::sync::mpsc::channel();
    // Freeze worker initialization so one fixture offer is deterministically uncontended.
    // Record admission/serialization is real; the end-to-end smoke covers actual Disk I/O.
    let recorder = Recorder::test_paused_writer(EPOCH, start, move |line| {
        let mut file = fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(&path)?;
        std::io::Write::write_all(&mut file, line)
    });
    let mut observation=Event::parse(&json!({"kind":"slow.step","level":"info","source":"bridge","source_instance":EPOCH,"source_seq":7,"ts_unix_ms":1000,"extension":"fixture-extension","duration_ms":1234,"durations":{"queue":1,"persist":2,"temp_sync":3,"rename":4,"dir_sync":5,"adopt":6,"hook":7,"receipt":8,"snapshot":9,"inventory":10,"invoke":11,"notify":12,"owner":13,"preflight":14,"write":15,"ack":16}})).unwrap();
    observation.generation = Some(3);
    assert!(recorder.offer(observation, "core", "system"));
    release.send(()).unwrap();
    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(10);
    let expected = loop {
        if let Ok(bytes) = fs::read(root.path().join("events.jsonl")) {
            if let Some(value) = bytes
                .split(|b| *b == b'\n')
                .filter_map(|line| serde_json::from_slice::<Value>(line).ok())
                .find(|v| v["kind"] == "slow.step")
            {
                break value;
            }
        }
        assert!(
            std::time::Instant::now() < deadline,
            "recorder write readiness deadline"
        );
        std::thread::sleep(std::time::Duration::from_millis(5));
    };
    let mut reader = Reader::new(root.path().into(), &args(&["--kind", "slow.step"])).unwrap();
    assert_eq!(reader.poll().unwrap().records, vec![expected]);
    let mut reader = Reader::new(
        root.path().into(),
        &args(&["--id", "extension:fixture-extension"]),
    )
    .unwrap();
    assert_eq!(reader.poll().unwrap().records.len(), 1);
}
#[test]
fn displayed_json_and_human_fields_cannot_inject_terminal_controls() {
    let value = json!({"field":"\u{1b}[31m\u{202e}test\n"});
    let encoded = safe_json(&value).unwrap();
    assert!(!encoded.contains('\u{1b}'));
    assert!(!encoded.contains('\u{202e}'));
    assert_eq!(serde_json::from_str::<Value>(&encoded).unwrap(), value);
    let human = safe_text("hi\u{1b}[31m\u{202e}");
    assert!(!human.contains('\u{1b}'));
    assert!(!human.contains('\u{202e}'));
}
