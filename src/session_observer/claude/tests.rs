use super::super::facts::{Features, StreamScopes};
use super::*;
use crate::session_observer::{Config, Runtime};
use serde_json::json;
use std::path::PathBuf;

fn native(event: &str) -> Value {
    json!({"hook_event_name":event,"session_id":"native-id","cwd":std::env::temp_dir(),"transcript_path":null,
           "prompt":"private input","tool_input":{"secret":true},"last_assistant_message":"private output","native_mode":"tui"})
}

#[test]
fn state_only_phases_have_independent_correlation_and_no_identity_withdrawal() {
    for (event, expected) in [
        ("UserPromptSubmit", AgentState::Running),
        ("PreToolUse", AgentState::Running),
        ("PermissionRequest", AgentState::RequiresAction),
        ("PostToolBatch", AgentState::Unknown),
        ("Stop", AgentState::Unknown),
        ("StopFailure", AgentState::Unknown),
    ] {
        let NativeFacts::Observed { identity, state } = decode(&native(event)) else {
            panic!()
        };
        assert!(identity.is_none());
        let fact = state.unwrap().unwrap();
        assert_eq!(fact.event, event);
        assert_eq!(fact.state, expected);
        assert_eq!(fact.session.unwrap().id, "native-id");
        assert_eq!(fact.native_mode, NativeMode::NotReported);
    }
}

#[test]
fn notification_subtype_is_native_and_stop_is_not_settled_idle() {
    let mut value = native("Notification");
    assert!(matches!(
        decode(&value),
        NativeFacts::Observed {
            identity: None,
            state: None
        }
    ));
    value["notification_type"] = json!("idle_prompt");
    let NativeFacts::Observed {
        identity: None,
        state: Some(Ok(state)),
    } = decode(&value)
    else {
        panic!()
    };
    assert_eq!(state.state, AgentState::Idle);
    for event in ["Stop", "StopFailure"] {
        let NativeFacts::Observed {
            state: Some(Ok(state)),
            ..
        } = decode(&native(event))
        else {
            panic!()
        };
        assert_eq!(state.state, AgentState::Unknown);
    }
}

#[test]
fn lifecycle_keeps_native_source_and_bad_identity_source_does_not_poison_state() {
    for (event, key) in [("SessionStart", "source"), ("SessionEnd", "reason")] {
        let mut value = native(event);
        value[key] = json!("native-reason");
        let NativeFacts::Observed {
            identity: Some(Ok(fact)),
            state: Some(Ok(state)),
        } = decode(&value)
        else {
            panic!()
        };
        assert_eq!(fact.source.as_deref(), Some("native-reason"));
        assert_eq!(state.state, AgentState::Unknown);
        value[key] = json!({"raw_secret":"never echo"});
        assert!(matches!(
            decode(&value),
            NativeFacts::Observed {
                identity: Some(Err(UnknownReason::InvalidNativeFacts)),
                state: Some(Ok(_))
            }
        ));
    }
}

#[test]
fn child_and_malformed_root_never_become_root_metadata() {
    for event in ["SessionStart", "PreToolUse"] {
        let mut value = native(event);
        value["agent_id"] = json!("child");
        assert!(matches!(decode(&value), NativeFacts::IgnoreChild));
        value["agent_id"] = json!(false);
        let NativeFacts::Observed {
            identity,
            state: Some(Err(UnknownReason::InvalidNativeRoot)),
        } = decode(&value)
        else {
            panic!()
        };
        assert_eq!(identity.is_some(), event == "SessionStart");
    }
}

#[test]
fn metadata_whitelist_never_echoes_native_content_or_invented_mode() {
    let config = Config {
        runtime: Runtime::Claude,
        profile: "claude-one".into(),
        revision: 1,
        activation: PathBuf::new(),
    };
    let mut scopes = StreamScopes::new("identity".into(), "state".into()).unwrap();
    let plan = scopes.plan(
        &config,
        decode(&native("SessionStart")),
        Features {
            identity: true,
            state: true,
        },
    );
    assert_eq!(plan.len(), 2);
    assert_eq!(plan[0].stream, "agent-session");
    for publication in plan {
        assert_eq!(publication.payload["native_mode"], "not-reported");
        let encoded = publication.payload.to_string();
        assert!(!encoded.contains("private"));
        assert!(!encoded.contains("tool_input"));
    }
}

#[test]
fn bounded_native_paths_and_required_identity_fail_only_applicable_lanes() {
    let mut value = native("PreToolUse");
    value["cwd"] = json!("relative");
    assert!(matches!(
        decode(&value),
        NativeFacts::Observed {
            identity: None,
            state: Some(Err(UnknownReason::InvalidNativeFacts))
        }
    ));
    let mut value = native("SessionEnd");
    value.as_object_mut().unwrap().remove("cwd");
    assert!(matches!(
        decode(&value),
        NativeFacts::Observed {
            identity: Some(Ok(_)),
            ..
        }
    ));
    value["hook_event_name"] = json!("SessionStart");
    assert!(matches!(
        decode(&value),
        NativeFacts::Observed {
            identity: Some(Err(UnknownReason::InvalidNativeFacts)),
            ..
        }
    ));
}
