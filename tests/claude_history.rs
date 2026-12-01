//! Synthetic transcripts only; no native executable, login, RPC or model.
use serde_json::json;
use std::collections::HashMap;
use vqro::claude_code::history::{MAX_BYTES, Request, read};
use vqro::claude_code::state::State;

fn fixture() -> (tempfile::TempDir, Request) {
    let dir = tempfile::tempdir().unwrap();
    let env = HashMap::from([(
        "CLAUDE_CONFIG_DIR".into(),
        dir.path().to_string_lossy().into_owned(),
    )]);
    let req = Request::from_launch("test-session", dir.path(), &env).unwrap();
    std::fs::create_dir_all(req.path.parent().unwrap()).unwrap();
    (dir, req)
}
fn row(req: &Request, id: &str, text: &str) -> String {
    json!({"type":"user","version":"2.1.329","sessionId":req.session,
        "cwd":req.cwd,"uuid":id,"isSidechain":false,"parentUuid":null,
        "message":{"role":"user","content":text}})
    .to_string()
        + "\n"
}
#[test]
fn small_transcript_projects_labelled_extra_and_never_replaces_live_message() {
    let (_dir, req) = fixture();
    std::fs::write(&req.path, row(&req, "u1", "past message")).unwrap();
    let tail = read(&req, "2.1.329").unwrap();
    let mut state = State::new("boot".into());
    state.put(
        "message",
        "u1",
        json!({"role":"assistant","content":[{"type":"text","text":"live"}]}),
    );
    assert!(state.apply_transcript_history(&req.session, 0, tail));
    assert_eq!(
        state.journal.entity("message", "u1").unwrap().1["content"][0]["text"],
        "live"
    );
    let old = &state
        .journal
        .entity("message", "transcript-history:u1")
        .unwrap()
        .1;
    assert_eq!(old["historical"], true);
    assert_eq!(old["history_source"], "claude-transcript-extra");
    assert!(
        state.journal.entity("notice", "restore-history").unwrap().1["text"]
            .as_str()
            .unwrap()
            .contains("extra")
    );
}
#[test]
fn known_metadata_and_tool_blocks_are_summarized_without_raw_json() {
    let (_dir, req) = fixture();
    let metadata = json!({"type":"file-history-snapshot","messageId":"u1","snapshot":{},"isSnapshotUpdate":false});
    let mut assistant: serde_json::Value =
        serde_json::from_str(&row(&req, "a1", "unused")).unwrap();
    assistant["type"] = json!("assistant");
    assistant["message"] = json!({"role":"assistant","content":[{"type":"text","text":"answer"},
        {"type":"thinking","thinking":"private internal reasoning","signature":"known"},
        {"type":"tool_use","id":"t1","name":"Read","input":{"secret-looking":"not shown"}}]});
    std::fs::write(&req.path, format!("{metadata}\n{assistant}\n")).unwrap();
    let tail = read(&req, "2.1.329").unwrap();
    assert_eq!(tail.items.len(), 1);
    let shown = tail.items[0].1.to_string();
    assert!(shown.contains("[tool call: Read]"));
    assert!(!shown.contains("secret-looking"));
    assert!(!shown.contains("private internal reasoning"));
    assistant["message"]["content"] = json!([{"type":"unknown-new-block","raw":"do not guess"}]);
    std::fs::write(&req.path, format!("{assistant}\n")).unwrap();
    assert!(read(&req, "2.1.329").is_err());
}
#[test]
fn existing_live_entity_in_history_namespace_is_not_overwritten() {
    let (_dir, req) = fixture();
    std::fs::write(&req.path, row(&req, "u1", "past")).unwrap();
    let mut state = State::new("boot".into());
    state.put(
        "message",
        "transcript-history:u1",
        json!({"role":"assistant","content":[{"type":"text","text":"live wins"}]}),
    );
    state.apply_transcript_history(&req.session, 0, read(&req, "2.1.329").unwrap());
    assert_eq!(
        state
            .journal
            .entity("message", "transcript-history:u1")
            .unwrap()
            .1["content"][0]["text"],
        "live wins"
    );
}
#[test]
fn bounded_tail_drops_partial_first_line_and_caps_items() {
    let (_dir, req) = fixture();
    let mut data = "x".repeat(MAX_BYTES + 300) + "\n";
    for i in 0..160 {
        data.push_str(&row(&req, &format!("u{i}"), "small"));
    }
    std::fs::write(&req.path, data).unwrap();
    let tail = read(&req, "2.1.329").unwrap();
    assert_eq!(tail.items.len(), 128);
    assert!(tail.omitted);
    assert!(tail.bytes_read <= MAX_BYTES);
}
#[test]
fn any_unknown_or_garbled_record_discards_projection() {
    let (_dir, req) = fixture();
    for bad in [
        "{broken}\n".to_owned(),
        json!({"type":"new-internal-format","raw":"never display"}).to_string() + "\n",
    ] {
        std::fs::write(&req.path, row(&req, "u1", "valid but discarded") + &bad).unwrap();
        assert!(
            read(&req, "2.1.329")
                .unwrap_err()
                .contains("unrecognised Claude transcript format")
        );
    }
}
#[test]
fn missing_and_wrong_identity_fail_visibly() {
    let (_dir, req) = fixture();
    assert!(read(&req, "2.1.329").unwrap_err().contains("missing"));
    std::fs::write(
        &req.path,
        row(&req, "u1", "old").replace("test-session", "other-session"),
    )
    .unwrap();
    assert!(read(&req, "2.1.329").is_err());
    assert!(read(&req, "unknown-version").is_err());
}
#[test]
fn live_activity_after_resume_discards_late_history() {
    let (_dir, req) = fixture();
    std::fs::write(&req.path, row(&req, "u1", "old")).unwrap();
    let mut state = State::new("boot".into());
    state.observe(&vqro::native_process::Event::Record(json!({"type":"assistant","uuid":"live","message":{"content":[{"type":"text","text":"new"}]}})));
    assert!(!state.apply_transcript_history(&req.session, 0, read(&req, "2.1.329").unwrap()));
    assert!(
        state
            .journal
            .entity("message", "transcript-history:u1")
            .is_none()
    );
}
#[test]
fn exact_launch_paths_honor_config_then_home_and_refuse_unknown_project_override() {
    let dir = tempfile::tempdir().unwrap();
    let mut env = HashMap::from([("HOME".into(), dir.path().to_string_lossy().into_owned())]);
    let req = Request::from_launch("safe-id", dir.path(), &env).unwrap();
    assert!(req.path.starts_with(dir.path().join(".claude/projects")));
    env.insert(
        "CLAUDE_CODE_PROJECT_DIR_NAME".into(),
        "unverified-override".into(),
    );
    assert!(Request::from_launch("safe-id", dir.path(), &env).is_err());
    assert!(Request::from_launch("../escape", dir.path(), &HashMap::new()).is_err());
}
