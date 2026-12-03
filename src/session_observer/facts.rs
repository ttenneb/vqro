//! Pure plugin metadata planning; no activation, I/O, credentials, or native configuration.
//! Each lane owns its sequence space. NotApplicable is `None`, never an identity withdrawal.
use super::{Config, nonce, text};
use serde_json::{Value, json};

pub const STATE_STREAM: &str = "agent-state";
const MAX_PAYLOAD: usize = 16 * 1024;
const MAX_SEQUENCE: u64 = (1 << 53) - 1;

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum NativeMode {
    Tui,
    NotReported,
}
impl NativeMode {
    fn name(self) -> &'static str {
        match self {
            Self::Tui => "tui",
            Self::NotReported => "not-reported",
        }
    }
}
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Root {
    Native,
    Unknown,
}
impl Root {
    fn name(self) -> &'static str {
        match self {
            Self::Native => "native-root",
            Self::Unknown => "unknown",
        }
    }
}
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum IdentityEvent {
    Start,
    End,
}
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum AgentState {
    Running,
    RequiresAction,
    Idle,
    Unknown,
}
impl AgentState {
    fn name(self) -> &'static str {
        match self {
            Self::Running => "running",
            Self::RequiresAction => "requires_action",
            Self::Idle => "idle",
            Self::Unknown => "unknown",
        }
    }
}
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum UnknownReason {
    InvalidNativePayload,
    InvalidNativeRoot,
    MissingNativeIdentity,
    InvalidNativeFacts,
    NativePayloadTooLarge,
    UnsupportedNativeEvent,
}
impl UnknownReason {
    fn name(self) -> &'static str {
        match self {
            Self::InvalidNativePayload => "invalid_native_payload",
            Self::InvalidNativeRoot => "invalid_native_root",
            Self::MissingNativeIdentity => "missing_native_identity",
            Self::InvalidNativeFacts => "invalid_native_facts",
            Self::NativePayloadTooLarge => "native_payload_too_large",
            Self::UnsupportedNativeEvent => "unsupported_native_event",
        }
    }
}
#[derive(Clone, Debug)]
pub struct NativeSession {
    pub id: String,
    pub cwd: Option<String>,
    pub file: Option<String>,
}
impl NativeSession {
    fn value(&self) -> Option<Value> {
        if !text(&self.id, 1024)
            || self.cwd.as_ref().is_some_and(|s| !text(s, 4096))
            || self.file.as_ref().is_some_and(|s| !text(s, 4096))
        {
            return None;
        }
        let mut value = json!({"id":self.id});
        if let Some(cwd) = &self.cwd {
            value["cwd"] = json!(cwd);
        }
        if let Some(file) = &self.file {
            value["file"] = json!(file);
        }
        Some(value)
    }
}
#[derive(Clone, Debug)]
pub struct IdentityFact {
    pub event: IdentityEvent,
    pub session: NativeSession,
    pub source: Option<String>,
    pub root: Root,
    pub native_mode: NativeMode,
}
#[derive(Clone, Debug)]
pub struct StateFact {
    pub event: String,
    pub state: AgentState,
    // Deliberately independent of IdentityFact, including when identity is OFF/NotApplicable.
    pub session: Option<NativeSession>,
    pub root: Root,
    pub native_mode: NativeMode,
}
pub type Lane<T> = Option<Result<T, UnknownReason>>;
#[derive(Clone, Debug)]
pub enum NativeFacts {
    IgnoreChild,
    Observed {
        identity: Lane<IdentityFact>,
        state: Lane<StateFact>,
    },
}
#[derive(Clone, Copy, Debug, Default)]
pub struct Features {
    pub identity: bool,
    pub state: bool,
}
#[derive(Clone, Debug)]
pub struct Publication {
    pub stream: &'static str,
    pub payload: Value,
}

#[derive(Debug)]
struct Scope {
    id: String,
    seq: u64,
}
impl Scope {
    fn writer(&mut self) -> Option<Value> {
        self.seq = self.seq.checked_add(1).filter(|seq| *seq <= MAX_SEQUENCE)?;
        Some(json!({"id":self.id,"seq":self.seq,"ordering":"unreported"}))
    }
}
#[derive(Debug)]
pub struct StreamScopes {
    identity: Scope,
    state: Scope,
}
impl StreamScopes {
    pub fn new(identity: String, state: String) -> Option<Self> {
        if identity == state || !text(&identity, 128) || !text(&state, 128) {
            return None;
        }
        Some(Self {
            identity: Scope {
                id: identity,
                seq: 0,
            },
            state: Scope { id: state, seq: 0 },
        })
    }
    pub fn fresh() -> Option<Self> {
        Self::new(nonce()?, nonce()?)
    }

    /// A fixed, at-most-two publication plan, identity/end FIRST. Caller services this plan under
    /// ONE existing deadline; there is no state queue, worker, retry, coalescer or cancellation hook.
    /// Feature flags only request producer work. The consumer must still apply current admission.
    pub fn plan(
        &mut self,
        config: &Config,
        facts: NativeFacts,
        features: Features,
    ) -> Vec<Publication> {
        let NativeFacts::Observed { identity, state } = facts else {
            return Vec::new();
        };
        let mut result = Vec::with_capacity(2);
        if let Some(fact) = identity.filter(|_| features.identity) {
            if let Some(writer) = self.identity.writer() {
                result.push(Publication {
                    stream: super::STREAM,
                    payload: render(config, writer, fact.map(identity_value), false),
                });
            }
        }
        if let Some(fact) = state.filter(|_| features.state) {
            if let Some(writer) = self.state.writer() {
                result.push(Publication {
                    stream: STATE_STREAM,
                    payload: render(config, writer, fact.map(state_value), true),
                });
            }
        }
        result
    }
}
fn identity_value(fact: IdentityFact) -> Option<Value> {
    if fact.source.as_ref().is_some_and(|s| !text(s, 128)) {
        return None;
    }
    let mut value = json!({"event":match fact.event { IdentityEvent::Start => "start", IdentityEvent::End => "end" },
        "session":fact.session.value()?,"root":fact.root.name(),"native_mode":fact.native_mode.name()});
    if let Some(source) = fact.source {
        value["source"] = json!(source);
    }
    Some(value)
}
fn state_value(fact: StateFact) -> Option<Value> {
    if !text(&fact.event, 128) {
        return None;
    }
    let session = match fact.session {
        Some(session) => session.value()?,
        None => Value::Null,
    };
    // Missing correlation/root cannot advertise a stronger state, even if the adapter asks for one.
    let state = if session.is_null() || fact.root != Root::Native {
        AgentState::Unknown
    } else {
        fact.state
    };
    Some(
        json!({"event":fact.event,"state":state.name(),"coverage":"partial","session":session,
        "root":fact.root.name(),"native_mode":fact.native_mode.name()}),
    )
}
fn render(
    config: &Config,
    writer: Value,
    fact: Result<Option<Value>, UnknownReason>,
    state: bool,
) -> Value {
    let unknown = |reason: UnknownReason| {
        let mut value = json!({"v":1,"profile":config.profile,"profile_revision":config.revision,"family":config.runtime.family(),
            "writer":writer,"event":"unknown","session":null,"root":"unknown","native_mode":"not-reported","native_version":null,"source":reason.name()});
        if state {
            value["state"] = json!("unknown");
            value["coverage"] = json!("partial");
        }
        value
    };
    let mut value = match fact {
        Ok(Some(value)) => value,
        Ok(None) => return unknown(UnknownReason::InvalidNativeFacts),
        Err(reason) => return unknown(reason),
    };
    value["v"] = json!(1);
    value["profile"] = json!(config.profile);
    value["profile_revision"] = json!(config.revision);
    value["family"] = json!(config.runtime.family());
    value["writer"] = writer.clone();
    // Claude/Codex hooks do not report their current CLI version. Never substitute the install tuple.
    value["native_version"] = Value::Null;
    if serde_json::to_vec(&value).is_ok_and(|bytes| bytes.len() <= MAX_PAYLOAD) {
        value
    } else {
        unknown(UnknownReason::NativePayloadTooLarge)
    }
}

#[cfg(test)]
mod tests;
