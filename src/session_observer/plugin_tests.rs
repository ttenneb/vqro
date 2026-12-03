use super::facts::{Features, NativeFacts, StreamScopes, UnknownReason};
use super::{Config, Runtime, plugin_facts};
use serde_json::json;
use std::path::PathBuf;

#[test]
fn real_parent_dispatches_codex_after_bounded_parse_without_identity_withdrawal() {
    let cwd = std::env::temp_dir();
    let input = json!({"hook_event_name":"Stop","session_id":"native-id","cwd":cwd,"transcript_path":null,
        "prompt":"excluded secret","last_assistant_message":"excluded output"});
    let facts = plugin_facts(Runtime::Codex, &serde_json::to_vec(&input).unwrap()).unwrap();
    assert!(matches!(
        &facts,
        NativeFacts::Observed {
            identity: None,
            state: Some(Ok(_))
        }
    ));
    let config = Config {
        runtime: Runtime::Codex,
        profile: "codex-one".into(),
        revision: 1,
        activation: PathBuf::new(),
    };
    let plan = StreamScopes::new("identity".into(), "state".into())
        .unwrap()
        .plan(
            &config,
            facts,
            Features {
                identity: true,
                state: true,
            },
        );
    assert_eq!(plan.len(), 1);
    assert_eq!(plan[0].stream, "agent-state");
    assert_eq!(plan[0].payload["state"], "unknown");
    assert_eq!(plan[0].payload["event"], "Stop");
    assert!(!plan[0].payload.to_string().contains("excluded"));
}

#[test]
fn common_parse_errors_are_fixed_bounded_for_each_adapter() {
    for input in [b"{secret invalid".to_vec(), vec![b'x'; 65537]] {
        let NativeFacts::Observed { identity, state } =
            plugin_facts(Runtime::Codex, &input).unwrap()
        else {
            panic!()
        };
        assert!(matches!(
            identity,
            Some(Err(
                UnknownReason::InvalidNativePayload | UnknownReason::NativePayloadTooLarge
            ))
        ));
        assert!(state.unwrap().is_err());
    }
    assert!(matches!(
        plugin_facts(Runtime::Claude, b"{}"),
        Some(NativeFacts::Observed {
            identity: Some(Err(UnknownReason::InvalidNativePayload)),
            state: Some(Err(_))
        })
    ));
}
