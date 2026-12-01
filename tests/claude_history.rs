//! Synthetic transcripts only; no native executable, login, RPC or model.
#![cfg(not(windows))] // Windows transcript mapping is explicitly unqualified; unit tests cover refusal.
use serde_json::json;
use std::collections::HashMap;
use vqro::claude_code::history::{MAX_BYTES, Request, read};
use vqro::claude_code::state::State;
#[path = "support/python.rs"]
mod test_python;

#[test]
fn projected_history_survives_publication_root_filter_and_pane_rows_before_live_items() {
    use std::io::Write;
    use std::process::{Command, Stdio};
    use vqro::native_process::Event;

    let (dir, req) = fixture();
    let user = row(&req, "past-user", "earlier question");
    let mut assistant: serde_json::Value =
        serde_json::from_str(&linked(&req, "past-assistant", Some("past-user"))).unwrap();
    assistant["type"] = json!("assistant");
    assistant["message"] = json!({"role":"assistant","content":[
        {"type":"text","text":"earlier answer"},
        {"type":"tool_use","id":"old-tool","name":"Read","input":{}}]});
    std::fs::write(&req.path, user + &assistant.to_string() + "\n").unwrap();
    let mut state = State::new("boot".into());
    let live = |id: &str, content| {
        Event::Record(json!({"type":"assistant","uuid":id,
        "session_id":req.session,"message":{"content":content}}))
    };
    state.observe(&live(
        "live-first",
        json!([{"type":"text","text":"live before load"}]),
    ));
    state.observe(&live(
        "live-tool",
        json!([{"type":"tool_use","id":"live-tool",
        "name":"Read","input":{}}]),
    ));
    let before = state
        .journal
        .entity("message", "live-first.0")
        .unwrap()
        .1
        .clone();
    let tool_before = state
        .journal
        .entity("tool", "tool-live-tool")
        .unwrap()
        .1
        .clone();
    let fence = state.history_activity;
    assert!(state.apply_transcript_history(&req.session, fence, read(&req, "2.1.329").unwrap()));
    // Reapplication cannot revise an already-published position or touch live entities.
    assert!(state.apply_transcript_history(&req.session, fence, read(&req, "2.1.329").unwrap()));
    assert_eq!(
        state.journal.entity("message", "live-first.0").unwrap().1,
        &before
    );
    assert_eq!(
        state.journal.entity("tool", "tool-live-tool").unwrap().1,
        &tool_before
    );
    state.observe(&live(
        "live-last",
        json!([{"type":"text","text":"live after load"}]),
    ));

    // Consume the actual wire snapshot, not a hand-positioned Python history fixture.
    let repo = std::path::Path::new(env!("CARGO_MANIFEST_DIR"));
    let mut child = Command::new(test_python::python())
        .env_clear()
        .env("HOME", dir.path())
        .env("PATH", "/usr/bin:/bin")
        .arg(repo.join("tests/claude_history_pane.py"))
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    child
        .stdin
        .take()
        .unwrap()
        .write_all(&state.journal.snapshot())
        .unwrap();
    let output = child.wait_with_output().unwrap();
    assert!(
        output.status.success(),
        "{}\n{}",
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    );
}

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
        let parent = (i > 0).then(|| format!("u{}", i - 1));
        data.push_str(&linked(&req, &format!("u{i}"), parent.as_deref()));
    }
    std::fs::write(&req.path, data).unwrap();
    let tail = read(&req, "2.1.329").unwrap();
    assert_eq!(tail.items.len(), 128);
    assert!(tail.omitted);
    assert!(tail.bytes_read <= MAX_BYTES);
}
fn linked(req: &Request, id: &str, parent: Option<&str>) -> String {
    let mut value: serde_json::Value = serde_json::from_str(&row(req, id, id)).unwrap();
    value["parentUuid"] = json!(parent);
    value.to_string() + "\n"
}
#[test]
fn divergent_branches_show_only_the_explicit_active_leaf_chain() {
    let (_dir, req) = fixture();
    let data = linked(&req, "root", None)
        + &linked(&req, "inactive", Some("root"))
        + &linked(&req, "active", Some("root"))
        + &json!({"type":"last-prompt","sessionId":req.session,"leafUuid":"active"}).to_string()
        + "\n";
    std::fs::write(&req.path, data).unwrap();
    let tail = read(&req, "2.1.329").unwrap();
    assert_eq!(
        tail.items
            .iter()
            .map(|(id, _)| id.as_str())
            .collect::<Vec<_>>(),
        vec!["transcript-history:root", "transcript-history:active"]
    );
}
#[test]
fn ambiguous_missing_or_interior_hole_leaf_fails_without_guessing() {
    let (_dir, req) = fixture();
    let branches = linked(&req, "root", None)
        + &linked(&req, "left", Some("root"))
        + &linked(&req, "right", Some("root"));
    for data in [
        branches.clone(),
        branches
            + &json!({"type":"last-prompt","sessionId":req.session,"leafUuid":"missing"})
                .to_string()
            + "\n",
        linked(&req, "root", None) + &linked(&req, "hole", Some("absent")),
    ] {
        std::fs::write(&req.path, data).unwrap();
        assert!(
            read(&req, "2.1.329")
                .unwrap_err()
                .contains("earlier messages could not be shown")
        );
    }
}
#[test]
fn truncated_window_edge_is_disclosed_but_interior_parent_holes_fail() {
    let (_dir, req) = fixture();
    let prefix = "x".repeat(MAX_BYTES + 100) + "\n";
    std::fs::write(
        &req.path,
        prefix.clone() + &linked(&req, "edge", Some("outside-window")),
    )
    .unwrap();
    let tail = read(&req, "2.1.329").unwrap();
    assert_eq!(tail.items.len(), 1);
    assert!(tail.omitted);
    let interior = prefix
        + &linked(&req, "oldest", None)
        + &linked(&req, "bad", Some("hole"))
        + &json!({"type":"last-prompt","sessionId":req.session,"leafUuid":"bad"}).to_string()
        + "\n";
    std::fs::write(&req.path, interior).unwrap();
    assert!(read(&req, "2.1.329").is_err());
}
#[test]
fn checkpoint_older_than_newer_divergent_message_fails_visibly() {
    let (_dir, req) = fixture();
    let data = linked(&req, "root", None)
        + &linked(&req, "left", Some("root"))
        + &json!({"type":"last-prompt","sessionId":req.session,"leafUuid":"left"}).to_string()
        + "\n"
        + &linked(&req, "right", Some("root"));
    std::fs::write(&req.path, data).unwrap();
    assert!(
        read(&req, "2.1.329")
            .unwrap_err()
            .contains("earlier messages could not be shown")
    );
}
#[test]
fn latest_explicit_checkpoint_selects_only_its_branch() {
    let (_dir, req) = fixture();
    let marker = |leaf: &str| {
        json!({"type":"last-prompt","sessionId":req.session,"leafUuid":leaf}).to_string() + "\n"
    };
    let data = linked(&req, "root", None)
        + &linked(&req, "left", Some("root"))
        + &marker("left")
        + &linked(&req, "right", Some("root"))
        + &marker("right");
    std::fs::write(&req.path, data).unwrap();
    let tail = read(&req, "2.1.329").unwrap();
    assert_eq!(tail.items.last().unwrap().0, "transcript-history:right");
    assert!(
        !tail
            .items
            .iter()
            .any(|(id, _)| id == "transcript-history:left")
    );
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
fn unsupported_empty_unicode_and_dot_config_paths_are_refused_before_read() {
    let dir = tempfile::tempdir().unwrap();
    let mut accepted = Vec::new();
    for config in [
        "".to_string(),
        dir.path()
            .join("cafe\u{0301}")
            .to_string_lossy()
            .into_owned(),
        dir.path()
            .join("absent/../config")
            .to_string_lossy()
            .into_owned(),
        dir.path().join("./config").to_string_lossy().into_owned(),
    ] {
        let env = HashMap::from([
            ("CLAUDE_CONFIG_DIR".into(), config),
            ("HOME".into(), dir.path().to_string_lossy().into_owned()),
        ]);
        match Request::from_launch("safe-id", dir.path(), &env) {
            Ok(_) => accepted.push(env["CLAUDE_CONFIG_DIR"].clone()),
            Err(reason) => assert!(reason.contains("could not be shown")),
        }
    }
    assert!(
        accepted.is_empty(),
        "unsupported mappings accepted: {accepted:?}"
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
