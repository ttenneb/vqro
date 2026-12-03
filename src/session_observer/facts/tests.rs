use super::*;
use crate::session_observer::Runtime;
use std::path::PathBuf;

fn config() -> Config {
    Config {
        runtime: Runtime::Codex,
        profile: "codex-test".into(),
        revision: 3,
        activation: PathBuf::new(),
    }
}
fn session() -> NativeSession {
    NativeSession {
        id: "native-id".into(),
        cwd: Some("/workspace".into()),
        file: None,
    }
}
fn identity(event: IdentityEvent) -> Lane<IdentityFact> {
    Some(Ok(IdentityFact {
        event,
        session: session(),
        source: None,
        root: Root::Native,
        native_mode: NativeMode::NotReported,
    }))
}
fn state() -> Lane<StateFact> {
    Some(Ok(StateFact {
        event: "PermissionRequest".into(),
        state: AgentState::Unknown,
        session: Some(session()),
        root: Root::Native,
        native_mode: NativeMode::NotReported,
    }))
}
fn scopes() -> StreamScopes {
    StreamScopes::new("identity-producer".into(), "state-producer".into()).unwrap()
}
const BOTH: Features = Features {
    identity: true,
    state: true,
};

#[test]
fn state_never_consumes_identity_sequence_or_requires_identity_fact() {
    let mut scopes = scopes();
    for seq in 1..=20 {
        let plan = scopes.plan(
            &config(),
            NativeFacts::Observed {
                identity: None,
                state: state(),
            },
            BOTH,
        );
        assert_eq!(plan.len(), 1);
        assert_eq!(plan[0].stream, STATE_STREAM);
        assert_eq!(plan[0].payload["writer"]["seq"], seq);
        assert_eq!(plan[0].payload["session"]["id"], "native-id");
    }
    let plan = scopes.plan(
        &config(),
        NativeFacts::Observed {
            identity: identity(IdentityEvent::Start),
            state: None,
        },
        BOTH,
    );
    assert_eq!(plan[0].stream, super::super::STREAM);
    assert_eq!(plan[0].payload["writer"]["seq"], 1);
}

#[test]
fn identity_and_shutdown_are_first_with_separate_scopes() {
    for event in [IdentityEvent::Start, IdentityEvent::End] {
        let plan = scopes().plan(
            &config(),
            NativeFacts::Observed {
                identity: identity(event),
                state: state(),
            },
            BOTH,
        );
        assert_eq!(plan.len(), 2);
        assert_eq!(plan[0].stream, super::super::STREAM);
        assert_eq!(plan[1].stream, STATE_STREAM);
        assert_ne!(
            plan[0].payload["writer"]["id"],
            plan[1].payload["writer"]["id"]
        );
        for publication in plan {
            assert_eq!(publication.payload["writer"]["ordering"], "unreported");
            assert_eq!(publication.payload["writer"]["seq"], 1);
            assert_eq!(
                publication.payload.get("native_version"),
                Some(&serde_json::Value::Null)
            );
        }
    }
}

#[test]
fn feature_off_does_not_consume_its_sequence_or_suppress_other_lane() {
    let mut scopes = scopes();
    let state_only = Features {
        identity: false,
        state: true,
    };
    let plan = scopes.plan(
        &config(),
        NativeFacts::Observed {
            identity: identity(IdentityEvent::Start),
            state: state(),
        },
        state_only,
    );
    assert_eq!(plan.len(), 1);
    assert_eq!(plan[0].stream, STATE_STREAM);
    let plan = scopes.plan(
        &config(),
        NativeFacts::Observed {
            identity: identity(IdentityEvent::Start),
            state: state(),
        },
        Features {
            identity: true,
            state: false,
        },
    );
    assert_eq!(plan.len(), 1);
    assert_eq!(plan[0].payload["writer"]["seq"], 1);
}

#[test]
fn malformed_state_is_bounded_unknown_not_identity_withdrawal() {
    let bad = Some(Ok(StateFact {
        event: "secret\nmalformed".into(),
        state: AgentState::Running,
        session: Some(session()),
        root: Root::Native,
        native_mode: NativeMode::NotReported,
    }));
    let plan = scopes().plan(
        &config(),
        NativeFacts::Observed {
            identity: identity(IdentityEvent::Start),
            state: bad,
        },
        BOTH,
    );
    assert_eq!(plan[0].payload["event"], "start");
    assert_eq!(plan[1].payload["state"], "unknown");
    assert_eq!(plan[1].payload["source"], "invalid_native_facts");
    assert!(!plan[1].payload.to_string().contains("secret"));
}

#[test]
fn affected_lane_unknown_is_not_global_and_child_is_inert() {
    let plan = scopes().plan(
        &config(),
        NativeFacts::Observed {
            identity: Some(Err(UnknownReason::MissingNativeIdentity)),
            state: state(),
        },
        BOTH,
    );
    assert_eq!(plan[0].payload["source"], "missing_native_identity");
    assert_eq!(plan[1].payload["event"], "PermissionRequest");
    assert!(
        scopes()
            .plan(&config(), NativeFacts::IgnoreChild, BOTH)
            .is_empty()
    );
    assert!(
        scopes()
            .plan(
                &config(),
                NativeFacts::Observed {
                    identity: identity(IdentityEvent::Start),
                    state: state()
                },
                Features::default()
            )
            .is_empty()
    );
}

#[test]
fn missing_state_correlation_does_not_invent_running() {
    let fact = Some(Ok(StateFact {
        event: "UserPromptSubmit".into(),
        state: AgentState::Running,
        session: None,
        root: Root::Native,
        native_mode: NativeMode::NotReported,
    }));
    let plan = scopes().plan(
        &config(),
        NativeFacts::Observed {
            identity: None,
            state: fact,
        },
        BOTH,
    );
    assert_eq!(plan[0].payload["state"], "unknown");
    assert_eq!(plan[0].payload["native_mode"], "not-reported");
}

#[test]
fn serialized_oversize_becomes_fixed_unknown_never_truncated_identity() {
    let native = NativeSession {
        id: "\"".repeat(1024),
        cwd: Some("\"".repeat(4096)),
        file: Some("\"".repeat(4096)),
    };
    let fact = Some(Ok(IdentityFact {
        event: IdentityEvent::Start,
        session: native,
        source: None,
        root: Root::Native,
        native_mode: NativeMode::NotReported,
    }));
    let plan = scopes().plan(
        &config(),
        NativeFacts::Observed {
            identity: fact,
            state: None,
        },
        BOTH,
    );
    assert_eq!(plan[0].payload["source"], "native_payload_too_large");
    assert!(plan[0].payload["session"].is_null());
    assert!(serde_json::to_vec(&plan[0].payload).unwrap().len() < 1024);
}

#[test]
fn scopes_are_bounded_distinct_and_exhaustion_has_no_wrap() {
    assert!(StreamScopes::new("same".into(), "same".into()).is_none());
    assert!(StreamScopes::new("\n".into(), "state".into()).is_none());
    let mut scopes = scopes();
    scopes.identity.seq = MAX_SEQUENCE;
    let plan = scopes.plan(
        &config(),
        NativeFacts::Observed {
            identity: identity(IdentityEvent::End),
            state: state(),
        },
        BOTH,
    );
    assert_eq!(plan.len(), 1);
    assert_eq!(plan[0].stream, STATE_STREAM);
}
