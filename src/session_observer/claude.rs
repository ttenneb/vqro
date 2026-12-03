//! Claude 2.1.329 hook phases only. No transcript reads, input, IO, grants or activity inference.
use super::facts::{
    AgentState, IdentityEvent, IdentityFact, NativeFacts, NativeMode, NativeSession, Root,
    StateFact, UnknownReason,
};
use super::text;
use serde_json::Value;
use std::path::Path;

fn unknown(identity: bool, reason: UnknownReason) -> NativeFacts {
    NativeFacts::Observed {
        identity: identity.then_some(Err(reason)),
        state: Some(Err(reason)),
    }
}

pub(super) fn decode(input: &Value) -> NativeFacts {
    let Some(object) = input.as_object() else {
        return unknown(true, UnknownReason::InvalidNativePayload);
    };
    let Some(event) = object
        .get("hook_event_name")
        .and_then(Value::as_str)
        .filter(|s| text(s, 128))
    else {
        return unknown(true, UnknownReason::InvalidNativePayload);
    };
    if matches!(event, "SubagentStart" | "SubagentStop") {
        return NativeFacts::IgnoreChild;
    }
    let identity_event = match event {
        "SessionStart" => Some(IdentityEvent::Start),
        "SessionEnd" => Some(IdentityEvent::End),
        "UserPromptSubmit" | "PreToolUse" | "PermissionRequest" | "PostToolBatch" | "Stop"
        | "StopFailure" | "Notification" => None,
        _ => return unknown(true, UnknownReason::UnsupportedNativeEvent),
    };
    let fail = |reason| unknown(identity_event.is_some(), reason);
    match object.get("agent_id") {
        Some(Value::String(id)) if text(id, 1024) => return NativeFacts::IgnoreChild,
        None | Some(Value::Null) => {}
        _ => return fail(UnknownReason::InvalidNativeRoot),
    }
    // Native settings register only this Notification subtype; do not invent facts for the others.
    if event == "Notification"
        && object.get("notification_type").and_then(Value::as_str) != Some("idle_prompt")
    {
        return NativeFacts::Observed {
            identity: None,
            state: None,
        };
    }
    let Some(id) = object
        .get("session_id")
        .and_then(Value::as_str)
        .filter(|s| text(s, 1024))
    else {
        return fail(UnknownReason::MissingNativeIdentity);
    };
    let absolute = |value: &Value| {
        value
            .as_str()
            .filter(|s| text(s, 4096) && Path::new(s).is_absolute())
            .map(str::to_owned)
    };
    let cwd = match object.get("cwd") {
        Some(value) => match absolute(value) {
            Some(path) => Some(path),
            None => return fail(UnknownReason::InvalidNativeFacts),
        },
        None if event == "SessionEnd" => None,
        None => return fail(UnknownReason::InvalidNativeFacts),
    };
    let file = match object.get("transcript_path") {
        None | Some(Value::Null) => None,
        Some(value) => match absolute(value) {
            Some(path) => Some(path),
            None => return fail(UnknownReason::InvalidNativeFacts),
        },
    };
    let session = NativeSession {
        id: id.into(),
        cwd,
        file,
    };
    // These are the existing advisory hook mappings, not current-state/foreground attestation.
    // Stop may continue via other hooks/inbox; StopFailure is not proof of idle. Esc emits no Stop.
    let state = match event {
        "UserPromptSubmit" | "PreToolUse" => AgentState::Running,
        "PermissionRequest" => AgentState::RequiresAction,
        "Notification" => AgentState::Idle,
        _ => AgentState::Unknown,
    };
    let state = StateFact {
        event: event.into(),
        state,
        session: Some(session.clone()),
        root: Root::Native,
        native_mode: NativeMode::NotReported,
    };
    let identity = identity_event.map(|event| {
        let key = if event == IdentityEvent::Start {
            "source"
        } else {
            "reason"
        };
        let source = match object.get(key) {
            None | Some(Value::Null) => None,
            Some(Value::String(s)) if text(s, 128) => Some(s.clone()),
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
#[path = "claude/tests.rs"]
mod tests;
