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

#[test]
fn combined_thinking_fallback_preserves_history_without_false_gap_but_real_drop_has_one() {
    let (_dir,req)=fixture();
    let rows=(0..5).map(|n|json!({"type":"user","version":"2.1.329","sessionId":req.session,"cwd":req.cwd,
        "isSidechain":false,"uuid":format!("m{n}"),"parentUuid":if n==0 {serde_json::Value::Null}else{json!(format!("m{}",n-1))},
        "message":{"role":"user","content":[{"type":"text","text":format!("restored conversation {n}")}]}}).to_string()+"\n").collect::<String>();
    std::fs::write(&req.path,rows).unwrap();
    let tail=read(&req,"2.1.329").unwrap();assert!(!tail.omitted);assert_eq!(tail.items.len(),5);
    let mut state=State::new("combined".into());
    assert!(state.apply_transcript_history(&req.session,0,tail));
    let gaps=|state:&State|std::str::from_utf8(&state.journal.snapshot()).unwrap().lines()
        .map(|line|serde_json::from_str::<serde_json::Value>(line).unwrap())
        .filter(|r|r["op"]=="put" && r["kind"]=="notice" && r["value"]["display_hint"]=="conversation_gap").count();
    assert_eq!(gaps(&state),0);
    let baseline=(0..5).map(|n|state.journal.entity("message",&format!("transcript-history:m{n}")).unwrap().1.clone()).collect::<Vec<_>>();
    assert!(state.put("message","too-large",json!({"role":"thought","position":1,"final":true,
        "content":[{"type":"text","text":"x".repeat(250*1024)}]})));
    let fallback=state.journal.entity("message","too-large").unwrap().1;
    assert_eq!(fallback["content"][0]["_preview_bytes"],250*1024);
    assert_eq!(fallback["content"][0]["_preview_shown"],256);
    for (n,before) in baseline.iter().enumerate() {assert_eq!(state.journal.entity("message",&format!("transcript-history:m{n}")).unwrap().1,before);}
    assert_eq!(gaps(&state),0,"a successful preview fallback is not a dropped conversation");
    assert!(state.put("message","owned",json!({"role":"thought","position":2,"final":true,
        "content":[{"type":"text","text":"t".repeat(95*1024)}]})));
    let mut retained=state.journal.entity("message","owned").unwrap().1.clone();
    let reference=retained["content"][0]["text_ref"].clone();retained["incomplete"]=json!(true);
    assert!(state.put("message","owned",retained));
    assert_eq!(state.journal.entity("message","owned").unwrap().1["content"][0]["text_ref"],reference);
    assert_eq!(gaps(&state),0,"owned reference updates do not invent retention loss");
    for n in 0..40 {assert!(state.put("message",&format!("pressure-{n}"),json!({"role":"assistant","position":n+3,"final":true,
        "content":[{"type":"text","text":"p".repeat(8192)}]})));}
    assert!(state.journal.entity("message","transcript-history:m0").is_none());
    assert_eq!(gaps(&state),1,"a genuine retention drop must retain exactly one typed gap");
    assert!(state.apply_transcript_history(&req.session,0,read(&req,"2.1.329").unwrap()));
    assert_eq!(gaps(&state),1,"a complete file cannot erase an earlier epoch-local retention drop");
    state.replace_owned(json!({}),2);
    assert_eq!(gaps(&state),0);
    assert!(state.apply_transcript_history(&req.session,0,read(&req,"2.1.329").unwrap()));
    assert_eq!(gaps(&state),0,"reset clears the retention evidence latch");
}

#[test]
fn relay104_complete_reader_cut_exceeding_state_budget_has_a_typed_gap() {
    let (_dir, req) = fixture();
    let rows: Vec<_> = (0..64).map(|i| {
        let parent = if i == 0 { serde_json::Value::Null } else { json!(format!("m{}", i - 1)) };
        json!({"type":"user","version":"2.1.329","sessionId":req.session,"cwd":req.cwd,
            "isSidechain":false,"uuid":format!("m{i}"),"parentUuid":parent,
            "message":{"role":"user","content":(0..4).map(|_| json!({"type":"text","text":"x".repeat(1024)})).collect::<Vec<_>>()}})
    }).collect();
    let file = rows.iter().map(|row| row.to_string() + "\n").collect::<String>();
    assert!(file.len() < MAX_BYTES);
    std::fs::write(&req.path, file).unwrap();
    let tail = read(&req, "2.1.329").unwrap();
    assert!(!tail.omitted);
    assert_eq!(tail.items.len(), 64);
    let mut state = State::new("retention".into());
    assert!(state.apply_transcript_history(&req.session, 0, tail));
    assert!(state.journal.entity("message", "transcript-history:m0").is_none());
    assert!(state.journal.entity("message", "transcript-history:m63").is_some());
    let (_, notice) = state.journal.entity("notice", "restore-history").expect("State retention is omission evidence");
    assert_eq!(notice["text"], "Earlier messages not shown");
    assert_eq!(notice["display_hint"], "conversation_gap");
}

#[test]
fn relay104_later_provider_retention_removal_keeps_a_typed_gap() {
    let (_dir, req) = fixture();
    std::fs::write(&req.path, row(&req, "old", "restored before live retention")).unwrap();
    let mut state = State::new("retention".into());
    assert!(state.apply_transcript_history(&req.session, 0, read(&req, "2.1.329").unwrap()));
    assert!(state.journal.entity("notice", "restore-history").is_none());
    for i in 0..80 {
        assert!(state.put("message", &format!("live-{i}"), json!({"position":i + 1,"role":"assistant",
            "content":[{"type":"text","text":"y".repeat(8192)}],"final":true})));
    }
    assert!(state.journal.entity("message", "transcript-history:old").is_none());
    assert!(state.journal.entity("message", "live-79").is_some());
    let (_, notice) = state.journal.entity("notice", "restore-history").expect("provider removes need backend evidence");
    assert_eq!(notice["display_hint"], "conversation_gap");
    // A small complete file does not erase retention loss elsewhere in this epoch.
    assert!(state.apply_transcript_history(&req.session, 0, read(&req, "2.1.329").unwrap()));
    assert!(state.journal.entity("notice", "restore-history").is_some());
    state.replace_owned(json!({}), 2);
    assert!(state.journal.entity("notice", "restore-history").is_none());
    assert!(state.apply_transcript_history(&req.session, 0, read(&req, "2.1.329").unwrap()));
    assert!(state.journal.entity("notice", "restore-history").is_none(), "a new epoch does not inherit old loss");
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
    assert!(state.journal.entity("notice", "restore-history").is_none());
}
#[test]
fn known_tool_metadata_is_summarized_but_disclosed_thinking_text_is_retained() {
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
    assert!(shown.contains("private internal reasoning"));
    assert!(!shown.contains("\"signature\""), "opaque native signatures are not display source");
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
