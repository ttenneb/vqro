//! Idle-only shutdown admission. The shipped Pi command performs the final native guard.
use serde_json::{json, Value};
use super::{admission::Refusal, contract};

pub(super) fn request(args: &Value, metadata: &Value, idle: bool, queue: Option<&Value>, pending: bool) -> Result<String, Refusal> {
    let refuse = |kind, message: &str| Refusal { kind, message: message.into() };
    if !idle || pending || queue != Some(&json!([])) {
        return Err(refuse("busy", "native idle, empty queue and no unresolved mutation are required; nothing stopped"));
    }
    let text = args["args"].as_str().ok_or_else(|| refuse("invalid", "restart guard arguments required"))?;
    let request: Value = serde_json::from_str(text).map_err(|_| refuse("invalid", "invalid restart guard"))?;
    if request.as_object().is_none_or(|row| row.len() != 5)
        || request["session"] != metadata["sessionId"] || !request["session"].is_string()
        || request["file"] != metadata["sessionFile"] || !request["file"].is_string()
        || request["model"] != metadata["model"]["id"] || !request["model"].is_string()
        || request["provider"] != metadata["model"]["provider"] || !request["provider"].is_string()
        || request["thinking"] != metadata["thinkingLevel"] || !request["thinking"].is_string() {
        return Err(refuse("stale", "native restart session/model/thinking guard changed; nothing stopped"));
    }
    Ok(format!("/vqro-restart-quiesce {text}"))
}

fn positively_busy(data: &Value) -> bool {
    data["isStreaming"] == true || data["isCompacting"] == true
        || data["pendingMessageCount"].as_u64().is_some_and(|count| count > 0)
}

#[test]
fn positive_busy_never_infers_busy_from_unknown_or_missing_native_fields() {
    for data in [json!({}), json!({"isStreaming":null,"isCompacting":null,"pendingMessageCount":null}),
                 json!({"isStreaming":false,"isCompacting":false,"pendingMessageCount":0})] {
        assert!(!positively_busy(&data), "{data}");
    }
    for data in [json!({"isStreaming":true}), json!({"isCompacting":true}), json!({"pendingMessageCount":1})] {
        assert!(positively_busy(&data), "{data}");
    }
}

/// A read on the same ordered native channel, after earlier admitted UI RPCs
/// drained. Never decide external-check restart from the asynchronous publisher.
/// Holding the start/session gate excludes an unresolved admitted preflight.
pub(super) async fn observe(shared: &std::sync::Arc<super::Shared>, args: &Value, deadline: tokio::time::Instant)
    -> Result<vqro::provider_client::Outcome, vqro::provider_client::ProviderError> {
    use super::{native_failure, rejected};
    use vqro::provider_client::{Outcome, ProviderError};
    let _guard = match shared.starts.get().unwrap().session_guard() {
        Ok(guard) => guard, Err(error) => return rejected(error.kind, error.message),
    };
    let native = shared.native.get().unwrap();
    let reply = match native.call("get_state", json!({}), deadline.saturating_duration_since(tokio::time::Instant::now())).await {
        Ok(reply) if reply.success && reply.data.is_object() => reply,
        Ok(_) => return Err(ProviderError::new("backend", "native status read did not return current metadata")),
        Err(error) => return native_failure(error),
    };
    let agent = shared.agent.lock().unwrap();
    let current = agent.signals.current();
    let context = contract::Context { caps_rev: agent.caps()["rev"].as_u64().unwrap(), epoch: agent.epoch(),
        session: current.metadata["sessionId"].as_str(), owner_proven: false, sender_name: None, images: false, literal: true, slash_names: None };
    if let Err(error) = contract::common(args, &context) { return rejected(error.kind, error.message); }
    let session = agent.session.as_ref().unwrap_or(&Value::Null);
    let model = &session["model"];
    let queue_empty = reply.data["pendingMessageCount"].as_u64() == Some(0);
    // Project only bounded public model/session fields; raw native model objects
    // can contain configured credential-bearing headers.
    let mut observation = json!({"source":"native.get_state", "epoch":agent.epoch(), "session":session["id"],
        "idle":agent.state()=="idle" && current.idle() && reply.data["isStreaming"]==false && reply.data["isCompacting"]==false,
        "queue_empty":queue_empty,
        "model":{"id":model["id"],"provider":model["native"]["provider"],"api":model["native"]["api"],"thinking":model["effort"]}});
    // Optional positive evidence, never reinterpret false idle/queue proof as busy.
    if positively_busy(&reply.data) { observation["busy"] = json!(true); }
    Ok(Outcome::Observed(Some(observation)))
}

pub(super) async fn dispatch(shared: &std::sync::Arc<super::Shared>, args: &Value, deadline: tokio::time::Instant)
    -> Result<vqro::provider_client::Outcome, vqro::provider_client::ProviderError> {
    use super::{native_failure, rejected};
    use vqro::provider_client::{Outcome, ProviderError};
    let guard = match shared.starts.get().unwrap().session_guard() {
        Ok(guard) => guard, Err(error) => return rejected(error.kind, error.message),
    };
    let message = {
        let mut agent = shared.agent.lock().unwrap();
        let current = agent.signals.current();
        let context = contract::Context { caps_rev: agent.caps()["rev"].as_u64().unwrap(), epoch: agent.epoch(),
            session: current.metadata["sessionId"].as_str(), owner_proven: false, sender_name: None, images: false, literal: true, slash_names: None };
        if let Err(error) = contract::common(args, &context) { return rejected(error.kind, error.message); }
        let message = match request(args, &current.metadata, agent.state() == "idle", agent.queue.as_ref(),
                                    agent.configuration.pending || agent.session_pending) {
            Ok(message) => message, Err(error) => return rejected(error.kind, error.message),
        };
        agent.configuration_pending(true);
        message
    };
    shared.wake();
    let native = shared.native.get().unwrap().clone();
    let mut ticket = match native.submit("prompt", json!({"message": message}), deadline).await {
        Ok(ticket) => ticket,
        Err(error) => { shared.agent.lock().unwrap().configuration_pending(false); shared.wake(); return native_failure(error); }
    };
    let (send, receive) = tokio::sync::oneshot::channel();
    let retained = shared.clone();
    tokio::spawn(async move {
        let result = ticket.reply().await;
        let clean_refusal = matches!(&result, Ok(reply) if !reply.success)
            || matches!(&result, Err(error) if !error.may_have_acted);
        let _ = send.send(result);
        if clean_refusal {
            retained.agent.lock().unwrap().configuration_pending(false);
            retained.wake();
        } else {
            // Keep *all* prompt/session admission fenced even after caller expiry.
            // A successful slash-command ACK is not proof of a completed shutdown.
            // If native refuses its final guard without typed evidence, stay closed.
            let _ = native.exited().await;
        }
        drop(guard);
    });
    match tokio::time::timeout_at(deadline, receive).await {
        Ok(Ok(Ok(reply))) if reply.success => Ok(Outcome::Accepted(None)),
        Ok(Ok(Ok(reply))) => Err(ProviderError::new("backend", super::native_message(&reply))),
        Ok(Ok(Err(error))) => native_failure(error),
        Ok(Err(_)) => Err(ProviderError::new("backend", "restart admission task ended; shutdown outcome unknown")),
        Err(_) => Ok(Outcome::Dispatched(None)),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn fixture() -> (Value, Value) {
        let metadata = json!({"sessionId":"s", "sessionFile":"/fake/history", "model":{"id":"m","provider":"p"},"thinkingLevel":"high"});
        let args = json!({"args":json!({"session":"s","file":"/fake/history","model":"m","provider":"p","thinking":"high"}).to_string()});
        (args, metadata)
    }
    #[test]
    fn restart_has_no_error_requirement_but_requires_complete_native_idle() {
        let (args, metadata) = fixture();
        assert!(request(&args, &metadata, true, Some(&json!([])), false).unwrap().starts_with("/vqro-restart-quiesce "));
        for (idle, queue, pending) in [(false, Some(json!([])), false), (true, None, false),
            (true, Some(json!([{}])), false), (true, Some(json!([])), true)] {
            assert_eq!(request(&args, &metadata, idle, queue.as_ref(), pending).unwrap_err().kind, "busy");
        }
    }
    #[test]
    fn restart_checks_every_session_model_and_thinking_field() {
        let (args, metadata) = fixture();
        for key in ["session", "file", "model", "provider", "thinking", "extra"] {
            let mut changed: Value = serde_json::from_str(args["args"].as_str().unwrap()).unwrap();
            changed[key] = json!("changed");
            assert!(request(&json!({"args":changed.to_string()}), &metadata, true, Some(&json!([])), false).is_err());
        }
    }
}
