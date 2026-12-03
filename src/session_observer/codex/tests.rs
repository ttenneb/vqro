use super::*;
use crate::session_observer::facts::*;
use serde_json::json;

fn input(event: &str) -> Value {
    json!({"hook_event_name":event,"session_id":"native-session","cwd":std::env::temp_dir(),
           "transcript_path":null,"source":"startup","reason":"other"})
}
fn observed(input: &Value) -> (Lane<IdentityFact>, Lane<StateFact>) {
    match decode(input) {
        NativeFacts::Observed { identity, state } => (identity, state),
        NativeFacts::IgnoreChild => panic!("unexpected child"),
    }
}

#[test]
fn start_and_end_have_independent_partial_state_and_no_mode_guess() {
    for (event, expected) in [
        ("SessionStart", IdentityEvent::Start),
        ("SessionEnd", IdentityEvent::End),
    ] {
        let (identity, state) = observed(&input(event));
        let identity = identity.unwrap().unwrap();
        assert_eq!(identity.event, expected);
        assert_eq!(identity.native_mode, NativeMode::NotReported);
        assert_eq!(identity.root, Root::Native);
        assert_eq!(identity.session.id, "native-session");
        assert!(identity.session.file.is_none());
        let state = state.unwrap().unwrap();
        assert_eq!(state.event, event);
        assert_eq!(state.state, AgentState::Unknown);
        assert_eq!(state.native_mode, NativeMode::NotReported);
        assert_eq!(state.session.unwrap().id, "native-session");
    }
}
#[test]
fn state_only_never_withdraws_identity_even_when_correlation_is_bad() {
    for event in ["UserPromptSubmit", "PermissionRequest", "Stop", "Interrupt"] {
        let mut packet = input(event);
        let (identity, state) = observed(&packet);
        assert!(identity.is_none());
        assert_eq!(state.unwrap().unwrap().state, AgentState::Unknown);
        packet["session_id"] = json!(null);
        let (identity, state) = observed(&packet);
        assert!(identity.is_none());
        assert_eq!(
            state.unwrap().unwrap_err(),
            UnknownReason::MissingNativeIdentity
        );
    }
}
#[test]
fn children_are_never_root_state_or_identity() {
    for event in [
        "SessionStart",
        "SessionEnd",
        "PermissionRequest",
        "SubagentStart",
        "SubagentStop",
    ] {
        let mut packet = input(event);
        packet["agent_id"] = json!("native-child");
        assert!(matches!(decode(&packet), NativeFacts::IgnoreChild));
    }
    assert!(matches!(
        decode(&input("SubagentStart")),
        NativeFacts::IgnoreChild
    ));
}
#[test]
fn malformed_root_fields_have_fixed_affected_lane_errors() {
    for marker in [json!(3), json!({"secret":"never echo"}), json!("")] {
        let mut packet = input("Stop");
        packet["agent_id"] = marker;
        let (identity, state) = observed(&packet);
        assert!(identity.is_none());
        assert_eq!(
            state.unwrap().unwrap_err(),
            UnknownReason::InvalidNativeRoot
        );
    }
    let mut packet = input("SessionStart");
    packet["agent_type"] = json!("child-without-id");
    let (identity, state) = observed(&packet);
    assert_eq!(
        identity.unwrap().unwrap_err(),
        UnknownReason::InvalidNativeRoot
    );
    assert_eq!(
        state.unwrap().unwrap_err(),
        UnknownReason::InvalidNativeRoot
    );
}
#[test]
fn malformed_global_input_is_fixed_unknown_not_echo() {
    for packet in [
        json!(null),
        json!([]),
        json!({"hook_event_name":{"secret":"hidden"}}),
    ] {
        let (identity, state) = observed(&packet);
        assert_eq!(
            identity.unwrap().unwrap_err(),
            UnknownReason::InvalidNativePayload
        );
        assert_eq!(
            state.unwrap().unwrap_err(),
            UnknownReason::InvalidNativePayload
        );
    }
    let (identity, state) = observed(&input("FutureEvent"));
    assert_eq!(
        identity.unwrap().unwrap_err(),
        UnknownReason::UnsupportedNativeEvent
    );
    assert_eq!(
        state.unwrap().unwrap_err(),
        UnknownReason::UnsupportedNativeEvent
    );
}
#[test]
fn required_identity_and_paths_fail_closed_without_guessing() {
    for id in [
        json!(""),
        json!("bad\nidentity"),
        json!("x".repeat(1025)),
        json!(5),
    ] {
        let mut packet = input("SessionStart");
        packet["session_id"] = id;
        assert_eq!(
            observed(&packet).0.unwrap().unwrap_err(),
            UnknownReason::MissingNativeIdentity
        );
    }
    for field in ["cwd", "transcript_path"] {
        for value in [
            json!("relative/path"),
            json!("x".repeat(4097)),
            json!({"secret":"hidden"}),
        ] {
            let mut packet = input("SessionStart");
            packet[field] = value;
            let (identity, state) = observed(&packet);
            assert_eq!(
                identity.unwrap().unwrap_err(),
                UnknownReason::InvalidNativeFacts
            );
            assert_eq!(
                state.unwrap().unwrap_err(),
                UnknownReason::InvalidNativeFacts
            );
        }
    }
}
#[test]
fn invalid_identity_source_does_not_poison_valid_state() {
    let mut packet = input("SessionStart");
    packet["source"] = json!({"secret":"hidden"});
    let (identity, state) = observed(&packet);
    assert_eq!(
        identity.unwrap().unwrap_err(),
        UnknownReason::InvalidNativeFacts
    );
    assert_eq!(state.unwrap().unwrap().event, "SessionStart");
}
#[test]
fn whitelist_discards_native_content_and_invented_mode() {
    let mut packet = input("UserPromptSubmit");
    for field in [
        "prompt",
        "tool_input",
        "last_assistant_message",
        "mode",
        "hasUI",
    ] {
        packet[field] = json!("PRIVATE_CONTENT");
    }
    let before = packet.clone();
    let facts = decode(&packet);
    assert_eq!(packet, before);
    let config = crate::session_observer::Config {
        runtime: crate::session_observer::Runtime::Codex,
        profile: "codex-test".into(),
        revision: 1,
        activation: std::path::PathBuf::from("unused"),
    };
    let mut scopes =
        StreamScopes::new("identity-producer".into(), "state-producer".into()).unwrap();
    let plan = scopes.plan(
        &config,
        facts,
        Features {
            identity: true,
            state: true,
        },
    );
    assert_eq!(plan.len(), 1);
    assert_eq!(plan[0].stream, STATE_STREAM);
    assert_eq!(plan[0].payload["native_mode"], "not-reported");
    assert_eq!(plan[0].payload["writer"]["seq"], 1);
    assert_eq!(plan[0].payload["writer"]["ordering"], "unreported");
    assert!(!plan[0].payload.to_string().contains("PRIVATE_CONTENT"));
}
#[test]
fn identity_priority_and_independent_sequence_are_preserved() {
    let config = crate::session_observer::Config {
        runtime: crate::session_observer::Runtime::Codex,
        profile: "codex-test".into(),
        revision: 1,
        activation: std::path::PathBuf::from("unused"),
    };
    let mut scopes =
        StreamScopes::new("identity-producer".into(), "state-producer".into()).unwrap();
    let plan = scopes.plan(
        &config,
        decode(&input("SessionEnd")),
        Features {
            identity: true,
            state: true,
        },
    );
    assert_eq!(plan.len(), 2);
    assert_eq!(plan[0].stream, crate::session_observer::STREAM);
    assert_eq!(plan[0].payload["event"], "end");
    assert_eq!(plan[1].stream, STATE_STREAM);
    assert_eq!(plan[0].payload["writer"]["seq"], 1);
    assert_eq!(plan[1].payload["writer"]["seq"], 1);
}
