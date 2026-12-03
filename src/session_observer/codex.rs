//! Pure Codex 0.170 native hook facts; no IO, envelope, writer identity, or authority.
//! Hook phases are partial observations, never proof of settled idle or model execution.
use super::facts::{
    AgentState, IdentityEvent, IdentityFact, NativeFacts, NativeMode, NativeSession, Root,
    StateFact, UnknownReason,
};
use serde_json::Value;
use std::path::Path;

fn text(value: &str, max: usize) -> bool {
    !value.is_empty() && value.len() <= max && !value.chars().any(char::is_control)
}
fn unknown(identity: bool, reason: UnknownReason) -> NativeFacts {
    NativeFacts::Observed {
        identity: identity.then_some(Err(reason)),
        state: Some(Err(reason)),
    }
}
fn absolute(value: &Value) -> Option<String> {
    value
        .as_str()
        .filter(|value| text(value, 4096) && Path::new(value).is_absolute())
        .map(str::to_owned)
}

/// Common code parses/bounds input and owns authoritative feature admission in the consumer.
/// A recognized state-only event is NotApplicable to identity, including on a lane error.
pub(super) fn decode(input: &Value) -> NativeFacts {
    let Some(object) = input.as_object() else {
        return unknown(true, UnknownReason::InvalidNativePayload);
    };
    let Some(event) = object
        .get("hook_event_name")
        .and_then(Value::as_str)
        .filter(|value| text(value, 128))
    else {
        return unknown(true, UnknownReason::InvalidNativePayload);
    };
    if matches!(event, "SubagentStart" | "SubagentStop") {
        return NativeFacts::IgnoreChild;
    }
    let identity_event = match event {
        "SessionStart" => Some(IdentityEvent::Start),
        "SessionEnd" => Some(IdentityEvent::End),
        "UserPromptSubmit" | "PermissionRequest" | "Stop" | "Interrupt" => None,
        _ => return unknown(true, UnknownReason::UnsupportedNativeEvent),
    };
    let fail = |reason| unknown(identity_event.is_some(), reason);
    match object.get("agent_id") {
        Some(Value::String(id)) if text(id, 1024) => return NativeFacts::IgnoreChild,
        None | Some(Value::Null) => {}
        _ => return fail(UnknownReason::InvalidNativeRoot),
    }
    // A child type without its native identity is not evidence of a native root.
    if !matches!(object.get("agent_type"), None | Some(Value::Null)) {
        return fail(UnknownReason::InvalidNativeRoot);
    }
    let Some(id) = object
        .get("session_id")
        .and_then(Value::as_str)
        .filter(|id| text(id, 1024))
    else {
        return fail(UnknownReason::MissingNativeIdentity);
    };
    let Some(cwd) = object.get("cwd").and_then(absolute) else {
        return fail(UnknownReason::InvalidNativeFacts);
    };
    let file = match object.get("transcript_path") {
        None | Some(Value::Null) => None,
        Some(value) => match absolute(value) {
            Some(path) => Some(path),
            None => return fail(UnknownReason::InvalidNativeFacts),
        },
    };
    let session = NativeSession {
        id: id.to_owned(),
        cwd: Some(cwd),
        file,
    };
    let state = StateFact {
        event: event.to_owned(),
        state: AgentState::Unknown,
        session: Some(session.clone()),
        root: Root::Native,
        native_mode: NativeMode::NotReported,
    };
    let identity = identity_event.map(|event| {
        let key = match event {
            IdentityEvent::Start => "source",
            IdentityEvent::End => "reason",
        };
        let source = match object.get(key) {
            None | Some(Value::Null) => None,
            Some(Value::String(value)) if text(value, 128) => Some(value.clone()),
            _ => return Err(UnknownReason::InvalidNativeFacts),
        };
        Ok(IdentityFact {
            event,
            session,
            source,
            root: Root::Native,
            native_mode: NativeMode::NotReported,
        })
    });
    NativeFacts::Observed {
        identity,
        state: Some(Ok(state)),
    }
}

#[cfg(test)]
#[path = "codex/tests.rs"]
mod tests;
