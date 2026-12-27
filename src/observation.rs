//! Purpose-separated, pane-only metadata provenance. No provider slot or runtime authority.
use crate::{
    core::{Core, Shared},
    provider::{self, Identity},
    rpc::{Peer, RpcError},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::BTreeMap;
use std::sync::{Arc, Mutex, Weak};
use std::time::Duration;
use tokio::sync::{Semaphore, watch};

/// Private field of the durable active resource identity; never part of public resource facts.
#[derive(Clone, Serialize)]
pub(crate) struct Binding {
    pub token: String,
    pub context_id: String,
    pub terminal_incarnation: String,
}
impl<'de> Deserialize<'de> for Binding {
    fn deserialize<D: serde::Deserializer<'de>>(d: D) -> Result<Self, D::Error> {
        let value = Value::deserialize(d)?;
        let token = value["token"]
            .as_str()
            .filter(|s| s.strip_prefix("obs1-").is_some_and(hex));
        let context = value["context_id"]
            .as_str()
            .filter(|s| s.strip_prefix("ctx1-").is_some_and(hex));
        let terminal = value["terminal_incarnation"]
            .as_str()
            .filter(|s| s.strip_prefix("term1-").is_some_and(hex));
        match (token, context, terminal) {
            (Some(token), Some(context_id), Some(terminal_incarnation)) => Ok(Self {
                token: token.into(),
                context_id: context_id.into(),
                terminal_incarnation: terminal_incarnation.into(),
            }),
            _ => Err(serde::de::Error::custom(
                "invalid private observation binding",
            )),
        }
    }
}
fn hex(s: &str) -> bool {
    s.len() == 64 && s.bytes().all(|b| b.is_ascii_hexdigit())
}
#[derive(Clone)]
enum State {
    Pending,
    Ready,
    Invalid,
}
#[derive(Default)]
pub(crate) struct Contexts {
    pending: BTreeMap<String, watch::Sender<State>>,
    slots: BTreeMap<String, Weak<Semaphore>>,
}
impl Contexts {
    fn publication_slot(&mut self, context_id: &str) -> Arc<Semaphore> {
        self.slots.retain(|_, slot| slot.strong_count() > 0);
        self.slots
            .get(context_id)
            .and_then(Weak::upgrade)
            .unwrap_or_else(|| {
                let slot = Arc::new(Semaphore::new(1));
                self.slots.insert(context_id.into(), Arc::downgrade(&slot));
                slot
            })
    }
}
#[derive(Clone)]
pub(crate) struct Claim {
    pub resource: String,
    pub identity: Identity,
    pub context_id: String,
    pub terminal_incarnation: String,
    pub publication: Arc<Semaphore>,
}
impl Claim {
    pub fn check(&self, c: &Core) -> Result<(), RpcError> {
        let current = c.observation_identity_matches(
            &self.resource,
            &self.identity,
            &self.context_id,
            &self.terminal_incarnation,
        );
        let resource = c.resources.get(&self.resource).filter(|r| {
            r.available
                && r.facts.kind == "terminal"
                && provider::identity(&r.adapter, &r.instance, &r.facts) == self.identity
        });
        let provider = c.providers.get(&self.identity.provider).filter(|p| {
            p.synced
                && p.health.borrow().connected
                && p.info
                    .as_ref()
                    .is_some_and(|i| i.instance == self.identity.instance)
        });
        if !current || resource.is_none() || provider.is_none() {
            return Err(RpcError::new(
                "forbidden",
                "observation terminal/provider incarnation is unavailable or retired",
            ));
        }
        Ok(())
    }
    pub fn metadata(&self, c: &Core) -> Value {
        json!({"verified":true,"resource":self.resource,"provider":self.identity.provider,"terminal_incarnation":self.terminal_incarnation,"context_id":self.context_id,"epoch":c.epoch})
    }
}

pub(crate) struct Reservation {
    core: Weak<Mutex<Core>>,
    pub token: String,
    binding: Binding,
    finished: bool,
}
impl Reservation {
    pub fn new(core: &Shared) -> Result<Self, RpcError> {
        let token = format!("obs1-{}", crate::bridge_tokens::random_token()?);
        let binding = Binding {
            token: token.clone(),
            context_id: format!("ctx1-{}", crate::bridge_tokens::random_token()?),
            terminal_incarnation: format!("term1-{}", crate::bridge_tokens::random_token()?),
        };
        let mut c = core.lock().unwrap();
        if c.observations.pending.len() >= 1024 {
            return Err(provider::rejected(
                "overloaded",
                "pending observation context limit reached",
            ));
        }
        c.observations
            .pending
            .insert(token.clone(), watch::channel(State::Pending).0);
        Ok(Self {
            core: Arc::downgrade(core),
            token,
            binding,
            finished: false,
        })
    }
    pub(crate) fn binding(&self) -> Binding { self.binding.clone() }
    pub(crate) fn finish_binding(&mut self, core: &Shared) {
        let mut c=core.lock().unwrap();
        let adopted=c.observation_identity_for_token(&self.token).is_some_and(|(id,_,_,_)|c.resources.get(&id).is_some_and(|r|r.available));
        if let Some(state)=c.observations.pending.remove(&self.token){state.send_replace(if adopted{State::Ready}else{State::Invalid});}
        self.finished=true;
    }
    /// Standalone synchronous binding; running cores bind in the spawn candidate.
    #[cfg(test)]
    pub fn bind_locked(&mut self, c: &mut Core, resource: &str) -> Result<(), RpcError> {
        let result = c.bind_observation_identity(resource, self.binding.clone());
        let adopted = result.is_ok()
            || result
                .as_ref()
                .is_err_and(|e| e.kind() == "durability_unconfirmed");
        if let Some(state) = c.observations.pending.remove(&self.token) {
            state.send_replace(if adopted {
                State::Ready
            } else {
                State::Invalid
            });
        }
        self.finished = true;
        result
    }
}
impl Drop for Reservation {
    fn drop(&mut self) {
        if !self.finished {
            if let Some(core) = self.core.upgrade() {
                if let Some(state) = core
                    .lock()
                    .unwrap()
                    .observations
                    .pending
                    .remove(&self.token)
                {
                    state.send_replace(State::Invalid);
                }
            }
        }
    }
}
fn bound(c: &mut Core, token: &str) -> Result<Option<Claim>, RpcError> {
    let Some((resource, identity, context_id, terminal_incarnation)) =
        c.observation_identity_for_token(token)
    else {
        return Ok(None);
    };
    let publication = c.observations.publication_slot(&context_id);
    let claim = Claim {
        resource,
        identity,
        context_id,
        terminal_incarnation,
        publication,
    };
    claim.check(c)?;
    Ok(Some(claim))
}
pub(crate) async fn claim(core: &Shared, peer: &Peer, token: &str) -> Result<Claim, RpcError> {
    if !token.strip_prefix("obs1-").is_some_and(hex) {
        return Err(RpcError::new("forbidden", "invalid observation context"));
    }
    let mut pending = {
        let mut c = core.lock().unwrap();
        if let Some(claim) = bound(&mut c, token)? {
            return Ok(claim);
        }
        c.observations
            .pending
            .get(token)
            .ok_or_else(|| RpcError::new("forbidden", "unknown or retired observation context"))?
            .subscribe()
    };
    let wait = async {
        loop {
            let state = pending.borrow_and_update().clone();
            match state {
                State::Ready => {
                    return bound(&mut core.lock().unwrap(), token)?.ok_or_else(|| {
                        RpcError::new("forbidden", "observation binding unavailable")
                    });
                }
                State::Invalid => {
                    return Err(RpcError::new(
                        "forbidden",
                        "observation spawn rejected or unconfirmed",
                    ));
                }
                State::Pending => {
                    if pending.changed().await.is_err() {
                        return Err(RpcError::new("forbidden", "observation reservation closed"));
                    }
                }
            }
        }
    };
    tokio::select! {_ = peer.closed()=>Err(RpcError::new("disconnected","observation connection closed")),
    result=tokio::time::timeout(Duration::from_millis(100),wait)=>result.map_err(|_|RpcError::new("unavailable","observation binding pending; not verified"))?}
}
pub(crate) fn redact_error(error: &mut RpcError, token: &str) {
    fn redact(value: &mut Value, token: &str) {
        match value {
            Value::String(text) => *text = text.replace(token, "[redacted]"),
            Value::Object(map) => {
                // Drop the complete secret-keyed diagnostic entry, not rename it:
                // renaming could overwrite a pre-existing safe "[redacted]" key.
                map.retain(|key, value| {
                    if key.contains(token) {
                        return false;
                    }
                    redact(value, token);
                    true
                });
            }
            Value::Array(array) => {
                for value in array {
                    redact(value, token);
                }
            }
            _ => {}
        }
    }
    error.message = error.message.replace(token, "[redacted]");
    if let Some(data) = &mut error.data {
        redact(data, token);
    }
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Packet {
    v: u64,
    stream: String,
    packet_id: String,
    payload: Value,
}
pub(crate) fn publish(c: &mut Core, claim: &Claim, params: Value) -> Result<Value, RpcError> {
    let packet: Packet = serde_json::from_value(params).map_err(|_| {
        RpcError::invalid("observation requires v, stream, packet_id and payload only")
    })?;
    if packet.v != 1 {
        return Err(RpcError::new(
            "unsupported",
            "observation version unsupported",
        ));
    }
    if [&packet.stream, &packet.packet_id]
        .iter()
        .any(|id| id.is_empty() || id.len() > 128)
    {
        return Err(RpcError::invalid(
            "observation ids must be 1-128 UTF-8 bytes",
        ));
    }
    if crate::limits::encoded_bytes(&packet.payload) > 16 * 1024 {
        return Err(RpcError::new(
            "too_large",
            "observation payload exceeds 16 KiB",
        ));
    }
    claim.check(c)?;
    let seq = c
        .seq
        .checked_add(1)
        .ok_or_else(|| RpcError::new("overloaded", "event sequence exhausted"))?;
    let mut event = claim.metadata(c);
    event.as_object_mut().unwrap().remove("verified");
    event["seq"] = json!(seq);
    event["v"] = json!(packet.v);
    event["stream"] = json!(packet.stream);
    event["packet_id"] = json!(packet.packet_id);
    event["payload"] = packet.payload;
    c.emit("terminal.observation", event);
    Ok(json!({"outcome":"observed","seq":seq}))
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn serde_error_key_echo_is_dropped_without_marker_collision() {
        let proof = format!("obs1-{}", "a".repeat(64));
        let mut nested = json!({"[redacted]":"keep-whole","prefix-[redacted]":"keep-prefix","array":[{"safe":"keep-nested"}]});
        nested[proof.as_str()] = json!(proof);
        nested[format!("prefix-{proof}")] = json!("drop-prefix");
        nested["array"][0][format!("deep-{proof}-suffix")] = json!(proof);
        let mut error = RpcError::new("refused", format!("echo {proof}"));
        error.data.as_mut().unwrap()["nested"] = nested;
        redact_error(&mut error, &proof);
        assert!(
            !serde_json::to_string(&error).unwrap().contains(&proof),
            "literal proof must not survive serde object keys or values"
        );
        assert_eq!(
            error.data.as_ref().unwrap()["nested"],
            json!({"[redacted]":"keep-whole","prefix-[redacted]":"keep-prefix","array":[{"safe":"keep-nested"}]})
        );
    }
    #[test]
    fn publication_slot_is_shared_across_connections_and_has_no_wait_queue() {
        let mut contexts = Contexts::default();
        let first = contexts.publication_slot("context");
        let second = contexts.publication_slot("context");
        let permit = first.try_acquire_owned().unwrap();
        assert!(second.clone().try_acquire_owned().is_err());
        drop(permit);
        assert!(second.try_acquire_owned().is_ok());
        contexts.publication_slot("new-context");
        assert_eq!(
            contexts.slots.len(),
            1,
            "closed contexts are not retained as history"
        );
    }
}
