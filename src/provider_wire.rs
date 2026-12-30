//! Socket-backed providers. All backend/runtime policy stays on the other end of the connection.
//! This module adapts pinned provider-v0 messages to the same routes native adapters use.

use std::collections::{BTreeMap, BTreeSet, HashMap, VecDeque};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex, Weak};
use std::time::Instant;
pub use crate::bridge_tokens::BridgeReservation;
use base64::Engine;
use serde::Deserialize;
use serde_json::{json, Value};
use tokio::sync::{mpsc, oneshot, watch, OwnedSemaphorePermit, Semaphore};
use crate::adapter::{self, AdapterCmd, AdapterError, AdapterHandle, EffectContext, EffectResult, ResourceFacts, Stream, StreamEnd, StreamInput, StreamOutput};
use crate::core::{Core, Shared};
use crate::provider::{self, ProviderInfo};
use crate::rpc::{params, Peer, RpcError, RpcResult};

pub const MAX_RECORD_BYTES: usize = 1024 * 1024;
pub use crate::provider::MAX_PROVIDERS;
pub const MAX_REGISTRATION_BYTES: usize = 128 * 1024;
pub(crate) const REGISTRATION_REQUESTS: usize = 256;
pub(crate) const REGISTRATION_PENDING_BYTES: usize = 32 * 1024 * 1024;
const REGISTRATION_FRAME_CHARGE: usize = 64 * 1024;
const REGISTRATION_WAIT: std::time::Duration = std::time::Duration::from_secs(1);
pub use crate::resource_admission::{encoded_bytes, MAX_FACT_BYTES, MAX_RESOURCES};
const RECENT_EFFECTS: usize = 256;
const MAX_INFLIGHT: usize = 128;
/// Concurrent stream opens per provider, a budget separate from effects (agent-v0 §9.2): first
/// paint and reattach after a restart open agents × viewers streams at once.
const MAX_OPENS: usize = 1024;
/// Core cap on one provider's item streams (separate from the 512 terminal streams): at least
/// agents × max viewers (target 200 × 4 = 800).
pub const MAX_ITEM_STREAMS: usize = 8192;
const CONTROL_BYTES: usize = 4 * 1024 * 1024;
const B64: base64::engine::GeneralPurpose = base64::engine::general_purpose::STANDARD;

fn invalid(message: impl Into<String>) -> RpcError { RpcError::invalid(message) }
fn overloaded(message: impl Into<String>) -> RpcError { provider::rejected("overloaded", message) }
/// Gap reasons of provider-v0 9.5 plus `retention` (an item stream fell out of the journal).
fn gap_reason_known(why: &Value) -> bool {
    why["reason"] == "gap" && matches!(why["gap"].as_str(), Some("backend_dropped" | "paused" | "viewer_slow" | "retention"))
}

fn reason(value: &Value) -> Result<Value, RpcError> {
    crate::limits::json_depth(value,crate::limits::JSON_DEPTH)?;
    if value.is_object() && value["reason"].is_string() { Ok(value.clone()) } else { Err(invalid("reason must be an object with a string reason")) }
}

#[derive(Deserialize)]
struct Registration {
    name: String,
    role: String,
    instance: String,
    software: Software,
    provider_version: String,
    capabilities: BTreeMap<String, Value>,
    #[serde(default)] limits: Limits,
    token: Option<String>,
    #[serde(default)] host_context:bool,
}
// A queued registration owns bounded encoded bytes, not an arbitrary retained JSON tree.
// Both request and active permits live through registration, including identity persistence.
struct RegistrationAdmission {
    _request: OwnedSemaphorePermit,
    _active: OwnedSemaphorePermit,
}
fn not_admitted(message: &'static str) -> RpcError { provider::rejected("unavailable", message) }
async fn admit_registration(core:&Shared,peer:&Peer,p:Value)->Result<(RegistrationAdmission,Registration),RpcError> {
    let (active,requests,bytes,shutdown)={let c=core.lock().unwrap();
        (c.registration_slots.clone(),c.registration_requests.clone(),c.registration_pending_bytes.clone(),c.shutdown.clone())};
    let request=requests.try_acquire_owned().map_err(|_|not_admitted("registration queue full; not admitted"))?;
    crate::limits::json_depth(&p,crate::limits::JSON_DEPTH)?;
    let length=encoded_bytes(&p);
    if length>MAX_REGISTRATION_BYTES {return Err(overloaded("registration exceeds 128 KiB"));}
    let mut charge=crate::queue::Charge::reserve(bytes,REGISTRATION_PENDING_BYTES,
        length.saturating_add(REGISTRATION_FRAME_CHARGE))
        .map_err(|_|not_admitted("registration queue byte budget full; not admitted"))?;
    let mut encoded=Vec::with_capacity(length);
    serde_json::to_writer(&mut encoded,&p).map_err(|_|invalid("invalid registration encoding"))?;
    drop(p);
    charge.try_resize(encoded.capacity().saturating_add(REGISTRATION_FRAME_CHARGE))
        .map_err(|_|not_admitted("registration queue byte budget full; not admitted"))?;
    // No token claim, rotation, registry or identity write precedes this wait. A timeout here is
    // a definite rejection, not a classification for any later, possibly partial registration.
    let slot=tokio::select! {biased;
        _=shutdown.requested()=>return Err(not_admitted("core stopping; registration not admitted")),
        _=peer.closed()=>return Err(not_admitted("connection closed; registration not admitted")),
        result=tokio::time::timeout(REGISTRATION_WAIT,active.acquire_owned())=>
            result.map_err(|_|not_admitted("registration slot wait expired; not admitted"))?
                .map_err(|_|not_admitted("registration admission closed; not admitted"))?,
    };
    let registration=serde_json::from_slice(&encoded).map_err(|error|invalid(error.to_string()))?;
    // Drop queued bytes before entering the existing admitted registration path.
    drop(encoded);drop(charge);
    Ok((RegistrationAdmission{_request:request,_active:slot},registration))
}

#[derive(Deserialize, serde::Serialize)] struct Software { name: String, version: String }
#[derive(Deserialize)]
struct Limits {
    #[serde(default = "default_streams")] max_streams: usize,
    #[serde(default = "default_item_streams")] max_item_streams: usize,
    #[serde(default = "default_window")] stream_window_bytes: usize,
    /// Sender supports the receiver's per-frame credit accounting floor.
    #[serde(default = "legacy_credit_minimum")] stream_credit_min_bytes: usize,
}
fn default_streams() -> usize { 512 }
fn default_item_streams() -> usize { 1024 }
fn default_window() -> usize { adapter::STREAM_BUFFER_BYTES }
fn legacy_credit_minimum() -> usize { 1 }
impl Default for Limits { fn default() -> Self { Self { max_streams: default_streams(), max_item_streams: default_item_streams(), stream_window_bytes: default_window(), stream_credit_min_bytes: 1 } } }

#[derive(Deserialize)]
struct WireFacts {
    #[serde(rename = "ref")] reference: String,
    #[serde(default)] incarnation: String,
    kind: String,
    state: String,
    name: Option<String>, title: Option<String>, cwd: Option<String>,
    #[serde(default)] argv: Option<Vec<String>>,
    #[serde(default)] status: Value,
    #[serde(default)] exit: Value,
    #[serde(default = "empty_object")] data: Value,
    #[serde(default)] machine: crate::machine::Machine,
    #[serde(default)] files_shared: crate::shared_files::SharedFiles,
}
fn empty_object() -> Value { json!({}) }
pub fn parse_facts(value: Value) -> Result<ResourceFacts, RpcError> {
    crate::limits::json_depth(&value,crate::limits::JSON_DEPTH)?;
    if encoded_bytes(&value) > MAX_FACT_BYTES { return Err(overloaded("whole facts record exceeds 128 KiB")); }
    let f: WireFacts = params(value)?;
    let facts = ResourceFacts { backend_ref: f.reference, incarnation: f.incarnation, kind: f.kind, state: f.state,
        name: f.name, title: f.title, cwd: f.cwd, argv: f.argv, status: f.status, exit: f.exit, data: f.data, machine: f.machine, files_shared: f.files_shared };
    if !facts.valid() || !(facts.status.is_null() || facts.status.is_object()) || !(facts.exit.is_null() || facts.exit.is_object()) { return Err(invalid("invalid resource facts")); }
    Ok(facts)
}

struct Inventory {
    started: bool,
    syncing: bool,
    seen: BTreeMap<String, ResourceFacts>,
    current: BTreeMap<String, ResourceFacts>,
    effects: BTreeSet<String>,
    recent_effects: VecDeque<String>,
    creations:crate::spawn_fence::Registry,
}
/// IDs are core-generated and never resent. Retain active calls plus a small duplicate window,
/// not every effect ever seen by a healthy long-lived provider. Drop also covers cancellation.
struct EffectLease<'a> { inventory:&'a Mutex<Inventory>, effect:&'a str }
impl Drop for EffectLease<'_> {
    fn drop(&mut self) {
        let mut inventory=self.inventory.lock().unwrap();
        inventory.recent_effects.push_back(self.effect.to_string());
        while inventory.recent_effects.len()>RECENT_EFFECTS {
            if let Some(old)=inventory.recent_effects.pop_front() { inventory.effects.remove(&old); }
        }
    }
}
struct Credit { offset: u64, outstanding: usize }
struct WireStream {
    output: crate::queue::Sender<StreamOutput>,
    errors: crate::queue::Sender<StreamOutput>,
    terminal: Option<oneshot::Sender<StreamEnd>>,
    credit: Arc<Mutex<Credit>>,
    _slot: OwnedSemaphorePermit,
}

struct Opening { provider: Weak<WireProvider>, id: u64, armed: bool }
impl Drop for Opening {
    fn drop(&mut self) {
        if self.armed { if let Some(provider) = self.provider.upgrade() { provider.end(self.id, false, json!({"reason": "closed"}), true); } }
    }
}

pub struct Connection {
    id: u64,
    peer: Peer,
    hello: AtomicBool,
    provider: Arc<Mutex<Option<Arc<WireProvider>>>>,
}

pub struct WireProvider {
    name: String,
    generation: u64,
    source: u64,
    connection: u64,
    peer: Peer,
    core: Weak<Mutex<Core>>,
    window: usize,
    credit_minimum: usize,
    error_budget: Arc<Semaphore>,
    streams: Mutex<HashMap<u64, WireStream>>,
    stream_slots: Arc<Semaphore>,
    /// Item streams: their own budget, so agents × viewers never competes with terminal streams.
    item_slots: Arc<Semaphore>,
    /// Concurrent stream opens: outside the effect in-flight limit.
    opens: Arc<Semaphore>,
    control: Arc<Semaphore>,
    inflight: Arc<Semaphore>,
    next_stream: AtomicU64,
    inventory: Mutex<Inventory>,
    stopped: watch::Sender<bool>,
    health: watch::Receiver<crate::provider::Health>,
    activation:Mutex<Option<oneshot::Sender<()>>>,
}

#[cfg(test)]
#[path = "provider_wire_lifecycle_tests.rs"]
mod lifecycle_tests;
#[cfg(test)]
#[path = "provider_registration_tests.rs"]
mod registration_tests;

impl Connection {
    pub fn new(id: u64, peer: Peer) -> Self { Self { id, peer, hello: AtomicBool::new(false), provider: Arc::new(Mutex::new(None)) } }
    pub fn is_provider(&self) -> bool { self.provider.lock().unwrap().is_some() }
    pub fn hello(&self) -> Result<(), RpcError> {
        if self.is_provider() { return Err(RpcError::new("conflict", "provider connection already registered")); }
        self.hello.store(true, Ordering::Release);
        Ok(())
    }
    pub fn validate(&self, core: &Shared, p: &Value) -> Result<Arc<WireProvider>, RpcError> {
        let provider = self.provider.lock().unwrap().clone().ok_or_else(|| invalid("provider must register first"))?;
        if p["generation"].as_u64() != Some(provider.generation) || !provider.current(core) {
            return Err(RpcError::new("stale_generation", "provider generation does not match this connection"));
        }
        Ok(provider)
    }
    pub async fn register(&self, core: &Shared, p: Value, owner: Option<crate::ext::Owner>) -> RpcResult {
        if !self.hello.load(Ordering::Acquire) { return Err(invalid("hello must precede provider.register")); }
        if self.is_provider() { return Err(RpcError::new("conflict", "one registration per connection")); }
        let (admission,r)=admit_registration(core,&self.peer,p).await?;
        let _admission=Arc::new(admission);
        if r.name.is_empty() || r.name.len() > 128 || r.instance.is_empty() || r.instance.len() > 256
            || !matches!(r.role.as_str(), "backend" | "runtime") || r.software.name.is_empty() || r.provider_version.is_empty()
            || !r.capabilities.values().all(Value::is_object) || r.limits.max_streams == 0 || r.limits.stream_window_bytes == 0 || !matches!(r.limits.stream_credit_min_bytes, 1 | 64) {
            return Err(invalid("invalid provider registration, capabilities or limits"));
        }
        if r.host_context && r.role!="runtime"{return Err(invalid("host_context requires a registered runtime host"));}
        let host_context=if r.host_context {Some(crate::bridge_tokens::random_token()?)}else{None};
        let claim = if r.role == "runtime" { Some(crate::bridge_tokens::claim(core, &self.peer, r.token.as_deref().ok_or_else(|| RpcError::new("forbidden", "runtime provider requires a token"))?).await?) } else { None };
        let host = claim.as_ref().map(|claim| claim.host.clone());
        self.peer.set_max_record_bytes(MAX_RECORD_BYTES)?;
        let (commands, inbox) = mpsc::unbounded_channel();
        let (connection,peer,provider_slot)=(self.id,self.peer.clone(),self.provider.clone());
        let weak_core=Arc::downgrade(core);
        // The queued identity job outlives a cancelled caller. It must own these permits too,
        // through preparation, I/O and finish; the caller keeps its share until register returns.
        let job_admission=_admission.clone();
        crate::identity_commit::submit(core,MAX_REGISTRATION_BYTES,move|c,map,tokens| {
        // Revalidate both stop and recovery admission after a pending host-token wait.
        if c.shutdown.is_requested() { return Err(provider::rejected("unavailable","core stopping; provider registration not admitted")); }
        if peer.is_closed(){return Err(provider::rejected("unavailable","provider connection ended before registration"));}
        if owner.as_ref().is_some_and(|owner| !crate::ext::owner_valid(&c,owner)) { return Err(crate::provider::rejected("forbidden","supervised extension lifetime ended before registration")); }
        if c.safe_mode && owner.as_ref().is_none_or(|owner| !c.safe_mode_allow.contains(&owner.name)) {
            let mut error = crate::provider::rejected("forbidden", "safe mode requires an explicitly allowed extension owner");
            error.data.as_mut().unwrap()["reason"] = json!("safe_mode");
            return Err(error);
        }
        if provider_slot.lock().unwrap().is_some() { return Err(RpcError::new("conflict", "one registration per connection")); }
        if let Some(claim) = &claim {
            if !tokens.valid_claim(r.token.as_deref().unwrap(), claim, &r.name, &r.instance) { return Err(RpcError::new("forbidden", "runtime resume identity mismatch or token used")); }
        }
        let resuming = claim.as_ref().is_some_and(|claim| claim.resuming);
        if c.providers.get(&r.name).is_some_and(|p| p.health.borrow().connected)
            && !(resuming && c.providers[&r.name].metadata["host"].as_str() == host.as_deref()) {
            return Err(RpcError::new("conflict", "provider name already has a live connection"));
        }
        let window=r.limits.stream_window_bytes.min(default_window());
        // Tiny legacy/test windows cannot grant even one floor-charged frame.
        let credit_minimum = if window >= 64 { r.limits.stream_credit_min_bytes } else { 1 };
        let metadata=json!({"provider_version":r.provider_version,"limits":{"max_streams":r.limits.max_streams.min(512),"max_item_streams":r.limits.max_item_streams.min(MAX_ITEM_STREAMS),"stream_window_bytes":window,"stream_credit_min_bytes":credit_minimum,"max_record_bytes":MAX_RECORD_BYTES},"host":host,"owner_extension":owner.as_ref().map(|o|&o.name)});
        let info=ProviderInfo{connection,instance:r.instance.clone(),role:r.role.clone(),software:json!(r.software)};
        let charge=provider::registration_charge(&r.name,&json!(r.capabilities),Some(&info),&metadata);c.admit_provider_registration(&r.name,charge)?;
        let resume_token = if let Some(claim) = &claim {
            if !c.has_resource_identity(&claim.host) { return Err(RpcError::new("forbidden", "runtime host removed")); }
            Some(tokens.rotate(r.token.as_deref().unwrap(), claim, &r.name, &r.instance)?)
        } else { None };
        let handle = AdapterHandle { name: r.name.clone(), capabilities: json!(r.capabilities), session: None, context: None, cmds: commands };
        // The default backend is the one whose extension entry says so (`extension/<name>`
        // `{kind: "provider", default: true}`), else the first backend; never a runtime bridge.
        let backend = r.role == "backend";
        let preferred = backend && c.store.get(&format!("extension/{}", r.name)).is_some_and(|e| e.value["default"] == true);
        let source = c.install_provider(handle, preferred, backend)?;
        c.providers.get_mut(&r.name).unwrap().metadata=metadata;
        c.providers.get_mut(&r.name).unwrap().owner=owner.clone();
        let registered=c.stage_adapter_event(map,tokens,r.name.clone(),adapter::AdapterEvent::Registered(info))?;
        let generation=c.providers[&r.name].generation;
        c.providers.get_mut(&r.name).unwrap().host_context_token=host_context.clone();
        if let Some(owner) = owner { c.provider_extensions.insert(owner.name); }
        let mut result = json!({"provider": r.name, "generation": generation, "limits": {"stream_window_bytes": window, "stream_credit_min_bytes": credit_minimum, "max_record_bytes": MAX_RECORD_BYTES,
            "max_streams": r.limits.max_streams.min(512), "max_item_streams": r.limits.max_item_streams.min(MAX_ITEM_STREAMS)}});
        if let Some(token) = resume_token { result["resume_token"] = json!(token); }
        if let Some(host)=host {result["host"]=json!(host);}
        if let Some(token)=host_context {result["host_context"]=json!(token);}
        Ok(Box::new(move|c,outcome|{
            let _job_admission=job_admission;
            // EOF can arrive while the registration replacement is off-thread.
            // Fence it before connected publication wakes waiting effects.
            if peer.is_closed()&&c.providers.get(&r.name).is_some_and(|p|p.source==source){
                c.on_adapter_event(&r.name,adapter::AdapterEvent::Connected(false,Some("connection closed during registration".into())));
            }
            registered(c,outcome)?;
            let result_status=outcome.identity_result().and(outcome.tokens.clone());
            if let Err(mut error)=result_status{
                if error.kind()=="durability_unconfirmed"&&!result["resume_token"].is_null(){error.data.as_mut().unwrap()["resume_token"]=result["resume_token"].clone();}
                if c.providers.get(&r.name).is_some_and(|p|p.source==source){c.on_adapter_event(&r.name,adapter::AdapterEvent::Connected(false,Some("registration persistence unconfirmed".into())));}
                return Err(error);
            }
            if !c.providers.get(&r.name).is_some_and(|p|p.source==source&&p.generation==generation&&p.health.borrow().connected&&p.owner.as_ref().is_none_or(|o|crate::ext::owner_valid(c,o))){return Err(RpcError::new("stale_generation","provider changed during registration persistence"));}
            // Subscribe after adopted connected health, not before: an unseen
            // preparation->adoption transition must not look like retirement.
            let health=c.providers[&r.name].health.subscribe();
            let(stopped,_)=watch::channel(false);
            let(activate,activated)=oneshot::channel();
            c.providers.get_mut(&r.name).unwrap().set_registration_pending(true);
            let provider=Arc::new(WireProvider{name:r.name,generation,source,connection,peer,core:weak_core,window,credit_minimum,
                error_budget:Arc::new(Semaphore::new(MAX_RECORD_BYTES)),streams:Mutex::new(HashMap::new()),
                stream_slots:Arc::new(Semaphore::new(r.limits.max_streams.min(512))),item_slots:Arc::new(Semaphore::new(r.limits.max_item_streams.min(MAX_ITEM_STREAMS))),
                opens:Arc::new(Semaphore::new(MAX_OPENS)),control:Arc::new(Semaphore::new(CONTROL_BYTES)),inflight:Arc::new(Semaphore::new(MAX_INFLIGHT)),next_stream:AtomicU64::new(1),
                inventory:Mutex::new(Inventory{started:false,syncing:false,seen:BTreeMap::new(),current:BTreeMap::new(),effects:BTreeSet::new(),recent_effects:VecDeque::new(),creations:Default::default()}),stopped,health,activation:Mutex::new(Some(activate))});
            *provider_slot.lock().unwrap()=Some(provider.clone());
            tokio::spawn(provider.run(inbox,activated));
            Ok(result)
        }))
        }).await
    }
    /// The SDK activates its generation from this reply. Never enable commands
    /// merely because persistence completed on another thread.
    pub(crate) async fn reply_registered(&self,core:&Shared,id:Value,result:RpcResult)->bool{
        let successful=result.is_ok();
        let success_envelope=match &result{Ok(value)=>crate::limits::json_depth(&json!({"jsonrpc":"2.0","id":&id,"result":value}),crate::limits::MESSAGE_DEPTH).is_ok(),Err(_)=>false};
        let flushed=self.peer.respond_flushed(id,result).await.is_ok();
        if !flushed||(successful&&!success_envelope){self.peer.close();self.disconnect(core);return false;}
        if !successful{
            let pending=self.provider.lock().unwrap().as_ref().is_some_and(|provider|provider.activation.lock().unwrap().is_some());
            if pending{self.peer.close();self.disconnect(core);}return false;
        }
        let provider=self.provider.lock().unwrap().clone();
        let Some(provider)=provider else{self.peer.close();return false;};
        let active={let mut c=core.lock().unwrap();
            if c.shutdown.is_requested()||self.peer.is_closed()||!provider.current_locked(&c){false}else{
                let active=provider.activation.lock().unwrap().take().is_some_and(|activate|activate.send(()).is_ok());
                if active{c.providers.get_mut(&provider.name).unwrap().set_registration_pending(false);}active
            }
        };
        if !active{self.peer.close();provider.disconnect(core);}active
    }

    pub async fn sync(&self, core: &Shared, p: Value) -> RpcResult {
        let provider = self.validate(core, &p)?;
        crate::identity_commit::wait(provider.sync(core, p)?).await
    }
    pub async fn notification(&self, core: &Shared, method: &str, p: Value) -> Result<(), RpcError> {
        crate::limits::json_depth(&p,crate::limits::MESSAGE_DEPTH)?;
        let provider = if method == "resource.gone" {
            // Peer EOF can disable execution routes before connection() drains
            // complete accepted records. Retirement is monotonic, but must still
            // belong to this generation/source (checked atomically below).
            let provider = self.provider.lock().unwrap().clone().ok_or_else(|| invalid("provider must register first"))?;
            if p["generation"].as_u64() != Some(provider.generation) {
                return Err(RpcError::new("stale_generation", "provider generation does not match this connection"));
            }
            provider
        } else { self.validate(core, &p)? };
        if let Some(receipt)=provider.notification(core, method, p)? {
            if let Err(error)=crate::identity_commit::wait(receipt).await {
                if !matches!(error.kind(),"io"|"durability_unconfirmed"){return Err(error);}
            }
        }
        Ok(())
    }
    pub fn disconnect(&self, core: &Shared) {
        let provider = self.provider.lock().unwrap().take();
        if let Some(provider) = provider { provider.disconnect(core); }
    }
}

impl WireProvider {
    fn current_locked(&self, core:&Core) -> bool { core.providers.get(&self.name).is_some_and(|p| p.source == self.source && p.generation == self.generation && p.health.borrow().connected && p.owner.as_ref().is_none_or(|o|crate::ext::owner_valid(core,o))) }
    fn current(&self, core: &Shared) -> bool { self.current_locked(&core.lock().unwrap()) }
    fn check_capacity(inventory:&Inventory, facts:&[ResourceFacts]) -> Result<(),RpcError> {
        let additional:BTreeSet<_>=facts.iter().filter(|f| !inventory.current.contains_key(&f.backend_ref)).map(|f|f.backend_ref.as_str()).collect();
        if inventory.current.len().saturating_add(additional.len())>MAX_RESOURCES { return Err(overloaded("provider resource count exceeds 4096")); }
        Ok(())
    }
    fn record_locked(inventory:&mut Inventory,facts:ResourceFacts) {
        if inventory.current.get(&facts.backend_ref).is_none_or(|old|old.incarnation!=facts.incarnation){inventory.creations.observe("",&facts.backend_ref,Some(&facts.incarnation));}
        inventory.current.insert(facts.backend_ref.clone(),facts.clone());
        if inventory.syncing { inventory.seen.insert(facts.backend_ref.clone(),facts); }
    }
    fn record(&self, facts: ResourceFacts, creation:Option<&crate::spawn_fence::Lease>) -> Result<(), RpcError> {
        let mut inventory = self.inventory.lock().unwrap();
        // Creation is not a newer publication. In particular it must not replace an already-seen
        // sync row, or the final chunk would roll Core back after record_spawn preserved its facts.
        if let Some(creation)=creation {
            creation.check("",&facts.backend_ref,&facts.incarnation)?;
            if inventory.current.get(&facts.backend_ref).is_some_and(|current|current.incarnation==facts.incarnation){return Ok(());}
        }
        Self::check_capacity(&inventory,std::slice::from_ref(&facts))?;
        Self::record_locked(&mut inventory,facts);
        Ok(())
    }
    fn publish_locked(self:&Arc<Self>,core:&Shared,inventory:&mut Inventory,facts:ResourceFacts) -> Result<crate::identity_commit::Receipt,RpcError> {
        let provider=self.clone();let observed=facts.clone();
        let receipt=crate::identity_commit::enqueue(core,encoded_bytes(&facts),move|c,map,tokens|{
            if !provider.current_locked(c){return Err(RpcError::new("stale_generation","provider changed before facts publication"));}
            c.stage_upsert(map,tokens,provider.name.clone(),vec![observed],false)
        })?;
        Self::record_locked(inventory,facts);
        Ok(receipt)
    }
    fn sync(self:&Arc<Self>, core: &Shared, p: Value) -> Result<crate::identity_commit::Receipt,RpcError> {
        if !self.current(core){return Err(RpcError::new("stale_generation","provider changed before sync publication"));}
        let final_chunk = p["final"].as_bool().ok_or_else(|| invalid("sync requires final boolean"))?;
        let records = p["resources"].as_array().ok_or_else(|| invalid("sync requires resources array"))?;
        let facts: Vec<_> = records.iter().cloned().map(parse_facts).collect::<Result<_, _>>()?;
        let mut inventory=self.inventory.lock().unwrap();
        Self::check_capacity(&inventory,&facts)?;
        if !inventory.syncing { inventory.seen.clear(); inventory.syncing=true; }
        inventory.started=true;
        // The final chunk includes authoritative removals in this same durable batch, not a second write.
        let records=if final_chunk {let mut all=inventory.seen.clone();for f in &facts{all.insert(f.backend_ref.clone(),f.clone());}all.into_values().collect()}else{facts.clone()};
        if final_chunk {
            // Remember authoritative disappearance BEFORE Core identity IO can fail.
            let seen=records.iter().map(|f|(&f.backend_ref,&f.incarnation)).collect::<BTreeSet<_>>();
            let removed=inventory.current.iter().filter(|(reference,facts)|!seen.contains(&(*reference,&facts.incarnation))).map(|(reference,_)|reference.clone()).collect::<Vec<_>>();
            for reference in removed{inventory.creations.observe("",&reference,None);}
        }
        let provider=self.clone();
        let receipt=crate::identity_commit::enqueue(core,encoded_bytes(&records),move|c,map,tokens|{
            if !provider.current_locked(c){return Err(RpcError::new("stale_generation","provider changed before sync publication"));}
            let finish=c.stage_upsert(map,tokens,provider.name.clone(),records,final_chunk)?;
            Ok(Box::new(move|c,outcome|{finish(c,outcome)?;Ok(json!({}))}))
        })?;
        for facts in facts {Self::record_locked(&mut inventory,facts);}
        if final_chunk {
            let removed=inventory.current.keys().filter(|reference|!inventory.seen.contains_key(*reference)).cloned().collect::<Vec<_>>();
            for reference in removed{inventory.creations.observe("",&reference,None);}
            inventory.current=std::mem::take(&mut inventory.seen);
            inventory.syncing=false;
        }
        Ok(receipt)
    }
    fn notification(self:&Arc<Self>, core: &Shared, method: &str, p: Value) -> Result<Option<crate::identity_commit::Receipt>, RpcError> {
        match method {
            "resource.upsert" => {
                let facts=parse_facts(p.get("facts").cloned().ok_or_else(||invalid("upsert requires facts"))?)?;
                let mut inventory=self.inventory.lock().unwrap();
                if !inventory.started { return Err(invalid("first sync must start before upsert")); }
                Self::check_capacity(&inventory,std::slice::from_ref(&facts))?;
                return self.publish_locked(core,&mut inventory,facts).map(Some);
            }
            "resource.gone" => {
                let reference = p["ref"].as_str().ok_or_else(|| invalid("gone requires ref"))?.to_string();
                let incarnation = p["incarnation"].as_str().ok_or_else(|| invalid("gone requires incarnation"))?.to_string();
                let reason=reason(&p["reason"])?;
                {
                    let mut inventory = self.inventory.lock().unwrap();
                    inventory.creations.observe("",&reference,None);
                    if inventory.current.get(&reference).is_some_and(|f| f.incarnation == incarnation) { inventory.current.remove(&reference); }
                    if inventory.seen.get(&reference).is_some_and(|f| f.incarnation == incarnation) { inventory.seen.remove(&reference); }
                }
                let provider=self.clone();
                return crate::identity_commit::enqueue(core,256,move|c,map,tokens|{
                    if !c.providers.get(&provider.name).is_some_and(|p|p.source==provider.source&&p.generation==provider.generation&&p.owner.as_ref().is_none_or(|o|crate::ext::owner_valid(c,o))){return Err(RpcError::new("stale_generation","provider changed before retirement publication"));}
                    c.stage_adapter_event(map,tokens,provider.name.clone(),adapter::AdapterEvent::Removed{reference,incarnation,reason})
                }).map(Some);
            }
            "stream.data" | "stream.closed" | "stream.gap" | "stream.error" => self.stream_message(method, p)?,
            _ => return Err(RpcError::method_not_found(method)),
        }
        Ok(None)
    }
    fn stream_message(&self, method: &str, p: Value) -> Result<(), RpcError> {
        let id = p["stream"].as_u64().ok_or_else(|| invalid("stream id must be u64"))?;
        // Closed or unknown stream messages are deliberately ignored, including stale late tails.
        if !self.streams.lock().unwrap().contains_key(&id) { return Ok(()); }
        match method {
            "stream.data" => {
                let encoded = p["data"].as_str().ok_or_else(|| invalid("stream data must be base64"))?;
                if encoded.len() > (adapter::MAX_STREAM_CHUNK + 2) / 3 * 4 { self.end(id, false, json!({"reason": "invalid", "message": "data chunk exceeds 64 KiB"}), true); return Ok(()); }
                let data = B64.decode(encoded).map_err(|_| invalid("invalid base64 stream data"))?;
                let charge = if data.is_empty() { 0 } else { data.len().max(self.credit_minimum) };
                let streams = self.streams.lock().unwrap();
                let Some(stream) = streams.get(&id) else { return Ok(()) };
                let mut credit = stream.credit.lock().unwrap();
                if data.len() > adapter::MAX_STREAM_CHUNK || p["offset"].as_u64() != Some(credit.offset) || credit.outstanding.saturating_add(charge) > self.window {
                    drop(credit); drop(streams);
                    self.end(id, false, json!({"reason": "invalid", "message": "noncontiguous offset or exceeded credit"}), true);
                    return Ok(());
                }
                // Empty frames still validate offsets, but occupy no queue space.
                if data.is_empty() { return Ok(()); }
                credit.offset = credit.offset.checked_add(data.len() as u64).ok_or_else(|| invalid("stream offset overflow"))?;
                credit.outstanding += charge;
                let failed = stream.output.try_send(StreamOutput::Data(data), charge).is_err();
                drop(credit); drop(streams);
                if failed { self.end(id, false, json!({"reason": "slow_consumer"}), true); }
            }
            "stream.closed" | "stream.gap" => {
                // A malformed or unknown reason is a protocol error that ends **that stream** as invalid (agent-v0
                // §4); the connection and the provider's other streams and resources are unaffected. Only a
                // malformed envelope (no stream id) is a connection error.
                let why = match reason(&p["reason"]) {
                    Ok(why) if method != "stream.gap" || gap_reason_known(&why) => why,
                    Ok(_) | Err(_) => {
                        self.end(id, false, json!({"reason": "invalid", "message": format!("{method} with an unknown or malformed reason")}), true);
                        return Ok(());
                    }
                };
                if method == "stream.gap" {
                    let expected = self.streams.lock().unwrap().get(&id).map(|s| s.credit.lock().unwrap().offset);
                    if p["offset"].as_u64() != expected { self.end(id, false, json!({"reason": "invalid", "message": "gap offset mismatch"}), true); return Ok(()); }
                }
                self.end(id, method == "stream.gap", why, false);
            }
            "stream.error" => {
                crate::limits::json_depth(&p["error"],crate::limits::JSON_DEPTH)?;
                if p["outcome"] != "rejected" || !p["error"]["kind"].is_string() || !p["error"]["message"].is_string() { return Err(invalid("stream.error requires rejected and error kind/message")); }
                let streams = self.streams.lock().unwrap();
                let Some(stream) = streams.get(&id) else { return Ok(()) };
                let bytes = encoded_bytes(&p["error"]);
                if stream.errors.try_send(StreamOutput::Error(p["error"].clone()), bytes).is_err() { drop(streams); self.end(id, false, json!({"reason": "slow_consumer"}), true); }
            }
            _ => unreachable!(),
        }
        Ok(())
    }
    /// End stream `id` if it is still open; returns whether it was.
    fn end(&self, id: u64, gap: bool, why: Value, tell_provider: bool) -> bool {
        let removed = self.streams.lock().unwrap().remove(&id);
        let ended = removed.is_some();
        if let Some(mut stream) = removed {
            let bytes = encoded_bytes(&why).max(64);
            match self.control.clone().try_acquire_many_owned(bytes.min(u32::MAX as usize) as u32) {
                Ok(permit) => { if let Some(reply) = stream.terminal.take() { let _ = reply.send(StreamEnd { gap, reason: why, _permit: Some(permit) }); } }
                Err(_) => self.peer.close(),
            }
            if tell_provider { self.peer.notify("stream.close", json!({"generation": self.generation, "stream": id})); }
        }
        ended
    }
    fn disconnect(&self, core: &Shared) {
        drop(self.activation.lock().unwrap().take());
        self.stopped.send_replace(true);
        self.stream_slots.close();
        self.item_slots.close();
        self.opens.close();
        self.inflight.close();
        self.error_budget.close();
        self.streams.lock().unwrap().clear();
        let mut c = core.lock().unwrap();
        if c.providers.get(&self.name).is_some_and(|p| p.source == self.source && p.health.borrow().connected) {
            c.on_adapter_event(&self.name, adapter::AdapterEvent::Connected(false, Some("provider connection closed".into())));
        }
    }
    async fn run(self: Arc<Self>, mut commands: mpsc::UnboundedReceiver<AdapterCmd>, activated:oneshot::Receiver<()>) {
        let mut stopped = self.stopped.subscribe();
        let mut health = self.health.clone();
        let ready=tokio::select!{biased;
            _=stopped.changed()=>false,
            _=health.changed()=>{self.peer.close();false},
            _=self.peer.closed()=>false,
            result=activated=>result.is_ok(),
        };
        if !ready{if let Some(core)=self.core.upgrade(){self.disconnect(&core);}return;}
        loop {
            let cmd = tokio::select! { biased; _ = stopped.changed() => break, _ = health.changed() => { self.peer.close(); break; }, _ = self.peer.closed() => break, cmd = commands.recv() => match cmd { Some(cmd) => cmd, None => break } };
            let (context, cmd) = match cmd {
                AdapterCmd::Shutdown(reply) => { self.peer.close(); let _ = reply.send(Ok(())); break; }
                AdapterCmd::Bound { connection, context, command } if connection == self.connection => (context, *command),
                stale => { adapter::reject_command(stale, "wire provider connection changed"); continue; }
            };
            let Some(context) = context else { adapter::reject_command(cmd, "wire effects require a core context"); continue };
            if context.caller.as_ref().is_some_and(|o|!o.is_live()) { adapter::reject_command(cmd,"supervised caller retired before dispatch"); continue; }
            let Some(cmd) = adapter::command_for(cmd, self.connection) else { continue };
            // Stream opens have their own concurrency budget; effects keep the in-flight limit.
            let budget = if matches!(cmd, AdapterCmd::Attach { .. }) { (&self.opens, "provider stream-open limit reached") } else { (&self.inflight, "provider in-flight effect limit reached") };
            let Ok(slot) = budget.0.clone().try_acquire_owned() else { adapter::reject_command(cmd, budget.1); continue };
            let provider = self.clone();
            tokio::spawn(async move { let _slot = slot; provider.command(context, cmd).await; });
        }
        if let Some(core) = self.core.upgrade() { self.disconnect(&core); }
    }
    async fn command(self: Arc<Self>, context: EffectContext, cmd: AdapterCmd) {
        match cmd {
            AdapterCmd::Shutdown(reply) => { self.peer.close(); let _ = reply.send(Ok(())); }
            AdapterCmd::Spawn(req, reply) => {
                let mut args = json!({"argv": req.argv, "env": req.env});
                if let Some(cwd) = req.cwd { args["cwd"] = json!(cwd); }
                if let Some(name) = req.name { args["name"] = json!(name); }
                if let Some(cols) = req.cols { args["cols"] = json!(cols); }
                if let Some(rows) = req.rows { args["rows"] = json!(rows); }
                if let Some(placement) = req.placement { args["placement"] = placement; }
                if let Some(keep) = req.keep { args["keep"] = json!(keep); }
                let result = self.invoke(&context, "terminal.spawn", None, args).await.and_then(|r| {
                    if r.outcome != "observed" { return Err(AdapterError::Backend("terminal.spawn must return observed facts".into())); }
                    r.facts.ok_or_else(|| AdapterError::Backend("terminal.spawn omitted facts".into()))
                });
                let _ = reply.send(result);
            }
            AdapterCmd::Kill(reference, reply) => { let _ = reply.send(self.invoke(&context, "terminal.kill", Some((reference, context.target.as_ref().map(|t| t.1.clone()).unwrap_or_default())), json!({})).await); }
            AdapterCmd::Invoke { op, reference, incarnation, args, reply } => { let _ = reply.send(self.invoke(&context, &op, Some((reference, incarnation)), args).await); }
            AdapterCmd::Attach { backend_ref, cols, rows, history, items, reply } => { let _ = reply.send(self.open(&context, backend_ref, cols, rows, history, items).await); }
            AdapterCmd::Bound { .. } => adapter::reject_command(cmd, "nested provider binding"),
        }
    }
    async fn invoke(&self, context: &EffectContext, op: &str, target: Option<(String, String)>, args: Value) -> Result<EffectResult, AdapterError> {
        let remaining=context.deadline.saturating_duration_since(Instant::now());
        if remaining.is_zero() { return Err(AdapterError::RejectedKind { kind:"timeout".into(),message:"effect deadline expired before provider dispatch".into() }); }
        let creation={
            let mut inventory=self.inventory.lock().unwrap();
            if inventory.effects.contains(&context.effect) { return Err(AdapterError::RejectedKind { kind:"conflict".into(),message:"duplicate effect id".into() }); }
            if inventory.effects.len().saturating_sub(inventory.recent_effects.len())>=MAX_INFLIGHT { return Err(AdapterError::RejectedKind { kind:"overloaded".into(),message:"provider in-flight effect limit reached".into() }); }
            let creation=if op=="terminal.spawn"{Some(inventory.creations.capture("").map_err(|error|AdapterError::RejectedKind{kind:error.kind().into(),message:error.message})?)}else{None};
            inventory.effects.insert(context.effect.clone());
            creation
        };
        let _effect=EffectLease { inventory:&self.inventory,effect:&context.effect };
        let mut p = json!({"generation": self.generation, "effect": context.effect, "op": op, "args": args,"principal":context.author.effective().unwrap_or(crate::principal::UNDECLARED), "author":context.author.author,"actor":context.author.attribution.actor,"initiator":context.author.attribution.initiator,"label":context.author.attribution.label, "deadline_ms": remaining.as_millis().clamp(1, 300000) as u64});
        context.author.attribution.causality.annotate(&mut p);
        if let Some((reference, incarnation)) = target { p["ref"] = json!(reference); p["incarnation"] = json!(incarnation); }
        if encoded_bytes(&p) + 128 > MAX_RECORD_BYTES { return Err(AdapterError::RejectedKind { kind: "overloaded".into(), message: "provider effect record exceeds 1 MiB".into() }); }
        let remaining=context.deadline.saturating_duration_since(Instant::now());
        if remaining.is_zero() { return Err(AdapterError::RejectedKind { kind:"timeout".into(),message:"effect deadline expired before provider dispatch".into() }); }
        p["deadline_ms"]=json!(remaining.as_millis().clamp(1,300000) as u64);
        self.check_dispatch(context)?;
        let response = self.peer.call_with_timeout("effect.invoke", p, remaining).await;
        if Instant::now() >= context.deadline { return Err(AdapterError::Timeout("provider effect deadline expired; outcome indeterminate".into())); }
        let r = response.map_err(provider_error)?;
        let outcome = match r["outcome"].as_str() {
            Some("accepted") => "accepted", Some("observed") => "observed", Some("dispatched") => "dispatched",
            Some("rejected") => {
                let kind = r["error"]["kind"].as_str().ok_or_else(|| AdapterError::Backend("rejected result omitted error kind".into()))?;
                let message = r["error"]["message"].as_str().ok_or_else(|| AdapterError::Backend("rejected result omitted message".into()))?;
                return Err(AdapterError::RejectedKind { kind: kind.into(), message: message.into() });
            }
            _ => return Err(AdapterError::Backend("invalid provider effect outcome".into())),
        };
        let data = r.get("data").cloned().unwrap_or(Value::Null);
        let facts = if matches!(op, "terminal.spawn" | "terminal.kill") {
            match data.get("facts") {
                Some(facts) => { let facts = parse_facts(facts.clone()).map_err(|e| AdapterError::Backend(e.to_string()))?; self.record(facts.clone(),creation.as_ref()).map_err(|e| AdapterError::Backend(e.to_string()))?; Some(facts) }
                None => None,
            }
        } else { None };
        Ok(EffectResult { outcome, data, facts })
    }
    fn check_dispatch(&self,context:&EffectContext)->Result<(),AdapterError> {
        if context.caller.as_ref().is_some_and(|o|!o.is_live()) || self.core.upgrade().is_none_or(|c|!self.current(&c)) {
            return Err(AdapterError::RejectedKind {kind:"stale_generation".into(),message:"supervised lifetime or provider retired before native dispatch".into()});
        }
        Ok(())
    }
    fn output_channel(&self) -> (crate::queue::Sender<StreamOutput>, crate::queue::Receiver<StreamOutput>) {
        if self.credit_minimum == 1 {
            crate::queue::payload_channel(adapter::STREAM_BUFFER_BYTES)
        } else {
            crate::queue::channel(adapter::STREAM_BUFFER_BYTES)
        }
    }
    async fn open(self: &Arc<Self>, context: &EffectContext, reference: String, cols: u16, rows: u16, history: u32, items: Option<Value>) -> Result<Stream, AdapterError> {
        let slot = match &items {
            Some(_) => self.item_slots.clone().try_acquire_owned().map_err(|_| AdapterError::RejectedKind { kind: "overloaded".into(), message: "provider max_item_streams reached".into() })?,
            None => self.stream_slots.clone().try_acquire_owned().map_err(|_| AdapterError::RejectedKind { kind: "overloaded".into(), message: "provider max_streams reached".into() })?,
        };
        let id = self.next_stream.fetch_add(1, Ordering::Relaxed);
        let (output, receiver) = self.output_channel();
        let (errors, control) = crate::queue::shared_channel(MAX_RECORD_BYTES, self.error_budget.clone());
        let (input, mut incoming) = crate::queue::channel(adapter::STREAM_BUFFER_BYTES);
        let (terminal, end) = oneshot::channel();
        let credit = Arc::new(Mutex::new(Credit { offset: 0, outstanding: 0 }));
        self.streams.lock().unwrap().insert(id, WireStream { output, errors, terminal: Some(terminal), credit: credit.clone(), _slot: slot });
        let mut opening = Opening { provider: Arc::downgrade(self), id, armed: true };
        let remaining = context.deadline.saturating_duration_since(Instant::now());
        self.check_dispatch(context)?;
        let incarnation = context.target.as_ref().map(|t| t.1.as_str()).unwrap_or("");
        // Item streams carry no dimensions; the provider answers `continue`/`reset` and its epoch.
        let mut open = match &items {
            Some(items) => {
                let mut open = json!({"generation": self.generation, "stream": id, "ref": reference, "incarnation": incarnation, "channel": "items", "window_bytes": self.window, "stream_credit_min_bytes": self.credit_minimum});
                if let Some(after) = items.get("after").filter(|a| !a.is_null()) { open["after"] = after.clone(); }
                open
            }
            None => json!({"generation": self.generation, "stream": id, "ref": reference, "incarnation": incarnation, "cols": cols, "rows": rows, "history_lines": history, "window_bytes": self.window, "stream_credit_min_bytes": self.credit_minimum}),
        };
        open["principal"]=json!(context.author.effective().unwrap_or(crate::principal::UNDECLARED));
        open["author"]=json!(context.author.author);open["actor"]=json!(context.author.attribution.actor);
        open["initiator"]=json!(context.author.attribution.initiator);open["label"]=json!(context.author.attribution.label);
        context.author.attribution.causality.annotate(&mut open);
        let result = self.peer.call_reserved("stream.open", open, remaining).await;
        if Instant::now() >= context.deadline { return Err(AdapterError::Timeout("provider stream.open deadline expired; outcome indeterminate".into())); }
        let epoch = if items.is_some() { result.as_ref().ok().and_then(|r| r["epoch"].as_str()).filter(|e| !e.is_empty() && e.len() <= 256).map(String::from) } else { None };
        // `continue` is only meaningful for an open that carried `after`, in that same epoch (agent-v0 §4).
        let after_epoch = items.as_ref().and_then(|i| i["after"]["epoch"].as_str());
        let initial = match (items.is_some(), result.as_ref().ok().and_then(|r| r["initial"].as_str())) {
            (false, Some("history")) => "history", (false, Some("repaint")) => "repaint", (false, Some("none")) => "none",
            (true, Some("continue")) if epoch.is_some() && epoch.as_deref() == after_epoch => "continue",
            (true, Some("reset")) if epoch.is_some() => "reset", _ => {
            self.end(id, false, json!({"reason": "closed"}), true);
            return Err(result.err().map(provider_error).unwrap_or_else(|| AdapterError::Backend("stream.open returned invalid initial".into())));
        }};
        let provider = self.clone();
        let mut stopped = self.stopped.subscribe();
        tokio::spawn(async move {
            loop {
                let item = tokio::select! { biased; _ = stopped.changed() => break, input = incoming.recv() => match input { Some(input) => input, None => break } };
                match item.value {
                    StreamInput::Data(data) => provider.peer.notify("stream.input", json!({"generation": provider.generation, "stream": id, "data": B64.encode(data)})),
                    StreamInput::Resize(cols, rows) => provider.peer.notify("stream.resize", json!({"generation": provider.generation, "stream": id, "cols": cols, "rows": rows})),
                    StreamInput::Consumed(n) => {
                        if provider.streams.lock().unwrap().contains_key(&id) {
                            let mut state = credit.lock().unwrap();
                            let n = (n as usize).min(state.outstanding);
                            state.outstanding -= n;
                            drop(state);
                            if n > 0 { provider.peer.notify("stream.credit", json!({"generation": provider.generation, "stream": id, "bytes": n})); }
                        }
                    }
                    StreamInput::Close => break,
                }
            }
            // The viewer's input side is done. If the provider already ended this stream's output (a gap
            // or close), it still delivers the input forwarded above until it hears this close.
            if !provider.end(id, false, json!({"reason": "closed"}), true) {
                provider.peer.notify("stream.close", json!({"generation": provider.generation, "stream": id}));
            }
        });
        opening.armed = false;
        Ok(Stream { initial, epoch, input, output: receiver, control: Some(control), terminal: Some(end) })
    }
}

/// Provider JSON-RPC errors that mean the provider did nothing (provider-v0 9.1, 9.4): protocol
/// problems, refused before any effect. They are definite rejections with the provider's kind.
const NO_EFFECT_KINDS: &[&str] = &[
    "invalid", "unknown_method", "unsupported", "not_found", "stale_generation", "conflict", "forbidden", "overloaded",
    "too_large",
];

/// Map a provider's JSON-RPC error. Protocol errors are rejections with no effect; only an unknown
/// outcome stays indeterminate: the provider's own `backend` error (it may have acted), a lost
/// connection, a deadline, or a kind this core does not know.
fn provider_error(error: RpcError) -> AdapterError {
    match error.kind() {
        "disconnected" | "unavailable" => AdapterError::Indeterminate(error.to_string()),
        "timeout" => AdapterError::Timeout(error.to_string()),
        kind if NO_EFFECT_KINDS.contains(&kind) => AdapterError::RejectedKind { kind: kind.to_string(), message: error.message },
        _ => AdapterError::Backend(error.to_string()),
    }
}

#[cfg(test)]
mod qa2_tests {
    use super::*;
    pub(super) async fn fixture() -> (Shared,Arc<WireProvider>,Peer,crate::rpc::IncomingReceiver) {
        fixture_at(None).await
    }
    pub(super) async fn fixture_at(state:Option<std::path::PathBuf>) -> (Shared,Arc<WireProvider>,Peer,crate::rpc::IncomingReceiver) {
        fixture_accounting(state, 1).await
    }
    async fn fixture_accounting(state:Option<std::path::PathBuf>, minimum:usize) -> (Shared,Arc<WireProvider>,Peer,crate::rpc::IncomingReceiver) {
        let core=Arc::new(Mutex::new(Core::new(crate::store::Store::in_memory(),state,"unused".into(),false).unwrap()));
        let (a,b)=tokio::io::duplex(4096);
        let (r,w)=tokio::io::split(a); let (local,_incoming)=Peer::spawn(r,w);
        let (r,w)=tokio::io::split(b); let (remote,incoming)=Peer::spawn(r,w);
        let connection=Connection::new(1,local);
        connection.hello().unwrap();
        let registered=connection.register(&core,json!({"name":"qa2","role":"backend","instance":"i","software":{"name":"fixture","version":"1"},"provider_version":"0","capabilities":{"terminal.output":{"raw":true}},"limits":{"stream_credit_min_bytes":minimum}}),None).await.unwrap();
        assert!(connection.reply_registered(&core,json!("fixture-registration"),Ok(registered)).await);
        let provider=connection.provider.lock().unwrap().clone().unwrap();
        (core,provider,remote,incoming)
    }
    type PausedStream = (crate::queue::Receiver<StreamOutput>, crate::queue::Receiver<StreamOutput>, oneshot::Receiver<StreamEnd>);
    fn paused_stream(provider: &WireProvider, id: u64) -> PausedStream {
        let (output, receiver) = provider.output_channel();
        let (errors, control) = crate::queue::shared_channel(MAX_RECORD_BYTES, provider.error_budget.clone());
        let (terminal, end) = oneshot::channel();
        provider.streams.lock().unwrap().insert(id, WireStream {
            output, errors, terminal: Some(terminal),
            credit: Arc::new(Mutex::new(Credit { offset: 0, outstanding: 0 })),
            _slot: provider.item_slots.clone().try_acquire_owned().unwrap(),
        });
        (receiver, control, end)
    }
    #[tokio::test]
    async fn credited_snapshot_fragments_fit_each_viewers_window() {
        for minimum in [1, 64] { snapshot_credit_case(minimum).await; }
    }
    async fn snapshot_credit_case(minimum: usize) {
        // A private core and four independent viewers. Pause forwarding until each
        // provider has filled exactly its advertised window in the negotiated unit.
        let (_core, provider, remote, _incoming) = fixture_accounting(None, minimum).await;
        assert_eq!(provider.credit_minimum, minimum);
        use crate::provider_client::items::{ItemJournal, ItemView, JournalConfig, Next};
        let mut journal = ItemJournal::new("snapshot-epoch", JournalConfig::default());
        for n in 0..8 {
            journal.put("message", &format!("m{n}"), json!({"text": "x".repeat(60000)})).unwrap();
        }
        let mut cursor = journal.open(None);
        let mut snapshot = Vec::new();
        while let Next::Data(piece) = cursor.next(&mut journal, 65536) { snapshot.extend(piece); }
        assert!(snapshot.len() > provider.window, "exercise a snapshot larger than credit");
        let mut viewers = Vec::new();
        for id in 1..=4 {
            let (receiver, control, end) = paused_stream(&provider, id);
            viewers.push((id, receiver, (end, control), 0));
        }
        for (id, _, _, filled) in &mut viewers {
            let mut offset = 0;
            // Whole-line snapshot pieces can have short final chunks: send() does
            // not pad them. Fill precisely 256 KiB in the negotiated unit.
            let overhead = 3 * (minimum - 1);
            for n in [65536, 1, 65536, 1, 65536, 1, 65533 - overhead] {
                provider.stream_message("stream.data", json!({
                    "stream": id, "offset": offset, "data": B64.encode(&snapshot[offset..offset+n]),
                })).unwrap();
                offset += n;
            }
            assert_eq!(offset + overhead, provider.window);
            assert!(provider.streams.lock().unwrap().contains_key(id),
                "a compliant full window must fit even with short snapshot tails (viewer {id})");
            *filled = offset;
        }
        // All four queues are full together, before any consumer drains.
        for (_, receiver, _, _) in &viewers { assert_eq!(receiver.used_bytes(), provider.window); }
        for (id, receiver, _, filled) in &mut viewers {
            let mut offset = *filled;
            let mut view = ItemView::new();
            while let Ok(item) = receiver.try_recv() {
                let StreamOutput::Data(data) = item.value else { panic!("data expected") };
                view.feed(&data);
            }
            assert_eq!(view.snapshots, 0, "the full window is still only a partial snapshot");
            provider.streams.lock().unwrap()[id].credit.lock().unwrap().outstanding = 0;
            for data in snapshot[offset..].chunks(adapter::MAX_STREAM_CHUNK) {
                provider.stream_message("stream.data", json!({
                    "stream": id, "offset": offset, "data": B64.encode(data),
                })).unwrap();
                offset += data.len();
            }
            assert!(provider.streams.lock().unwrap().contains_key(id));
            while let Ok(item) = receiver.try_recv() {
                let StreamOutput::Data(data) = item.value else { panic!("data expected") };
                view.feed(&data);
            }
            assert_eq!(view.snapshots, 1);
            assert_eq!(view.errors.total(), 0);
            assert_eq!(view.digest(), journal.digest());
        }
        remote.close();
    }
    #[tokio::test]
    async fn legacy_full_credit_window_and_uncredited_error_have_independent_capacity() {
        error_window_case(1).await;
    }
    #[tokio::test]
    async fn floor_full_credit_window_and_uncredited_error_have_independent_capacity() {
        error_window_case(64).await;
    }
    async fn error_window_case(minimum: usize) {
        for error_first in [false, true] {
            let (_core, provider, remote, _incoming) = fixture_accounting(None, minimum).await;
            let (receiver, mut control, mut end) = paused_stream(&provider, 1);
            let error = json!({"stream":1,"outcome":"rejected",
                "error":{"kind":"overloaded","message":"ordinary input rejection"}});
            if error_first { provider.stream_message("stream.error", error.clone()).unwrap(); }
            for offset in (0..provider.window).step_by(adapter::MAX_STREAM_CHUNK) {
                provider.stream_message("stream.data", json!({"stream":1,"offset":offset,
                    "data":B64.encode(vec![b'x'; adapter::MAX_STREAM_CHUNK])})).unwrap();
            }
            if !error_first { provider.stream_message("stream.error", error).unwrap(); }
            assert!(provider.streams.lock().unwrap().contains_key(&1),
                "uncredited rejection must not steal data capacity (minimum {minimum}, error_first {error_first})");
            // Also fit a near-maximum error, not just a few bytes of spare slack.
            provider.stream_message("stream.error", json!({"stream":1,"outcome":"rejected",
                "error":{"kind":"overloaded","message":"x".repeat(MAX_RECORD_BYTES - 256)}})).unwrap();
            assert!(provider.streams.lock().unwrap().contains_key(&1));
            assert_eq!(receiver.used_bytes(), provider.window);
            assert_eq!(control.len(), 2, "errors are repeatable");
            assert!(end.try_recv().is_err(), "errors are nonterminal");
            // Normal end has its existing one-shot reserve even while both queues are full.
            provider.stream_message("stream.closed", json!({"stream":1,"reason":{"reason":"closed"}})).unwrap();
            assert_eq!(end.try_recv().unwrap().reason["reason"], "closed");
            for _ in 0..2 { assert!(matches!(control.try_recv().unwrap().value, StreamOutput::Error(_))); }
            remote.close();
        }
    }
    #[tokio::test]
    async fn repeated_errors_share_one_connection_budget_and_exhaustion_is_slow_consumer() {
        for minimum in [1, 64] {
            let (_core, provider, remote, _incoming) = fixture_accounting(None, minimum).await;
            let (_data1, control1, mut end1) = paused_stream(&provider, 1);
            let (_data2, _control2, mut end2) = paused_stream(&provider, 2);
            let error = |stream| json!({"stream":stream,"outcome":"rejected",
                "error":{"kind":"overloaded","message":"x".repeat(MAX_RECORD_BYTES / 2)}});
            provider.stream_message("stream.error", error(1)).unwrap();
            provider.stream_message("stream.error", json!({"stream":1,"outcome":"rejected",
                "error":{"kind":"invalid","message":"another ordinary rejection"}})).unwrap();
            assert_eq!(control1.len(), 2, "errors are repeatable, not one-shot end markers");
            assert!(end1.try_recv().is_err());
            provider.stream_message("stream.error", error(2)).unwrap();
            assert_eq!(end2.try_recv().unwrap().reason["reason"], "slow_consumer");
            assert!(provider.streams.lock().unwrap().contains_key(&1), "only the overflowing stream closes");
            drop(control1);
            assert_eq!(provider.error_budget.available_permits(), MAX_RECORD_BYTES);
            let (_data3, control3, mut end3) = paused_stream(&provider, 3);
            provider.stream_message("stream.error", error(3)).unwrap();
            assert_eq!(control3.len(), 1, "closing one stream does not poison the shared budget");
            assert!(end3.try_recv().is_err());
            remote.close();
        }
    }
    #[tokio::test]
    async fn disconnect_keeps_dequeued_error_charged_until_the_holder_drops_it() {
        let (core, provider, remote, _incoming) = fixture().await;
        let (_data, mut control, _end) = paused_stream(&provider, 1);
        provider.stream_message("stream.error", json!({"stream":1,"outcome":"rejected",
            "error":{"kind":"invalid","message":"retained rejection"}})).unwrap();
        let held = control.recv().await.unwrap();
        let remaining = provider.error_budget.available_permits();
        assert!(remaining < MAX_RECORD_BYTES);
        provider.disconnect(&core);
        assert!(provider.error_budget.is_closed());
        assert_eq!(provider.error_budget.available_permits(), remaining, "closing is not reclamation");
        drop(held);
        assert_eq!(provider.error_budget.available_permits(), MAX_RECORD_BYTES);
        remote.close();
    }
    #[tokio::test]
    async fn python_sink_sees_error_before_closed_at_writer_poll_boundary() {
        python_sink_end_case(false).await;
    }
    #[tokio::test]
    async fn python_sink_sees_error_before_gap_at_writer_poll_boundary() {
        python_sink_end_case(true).await;
    }
    async fn python_sink_end_case(gap: bool) {
        use tokio::io::{AsyncBufReadExt, AsyncWriteExt};
        let (_core, provider, remote, _incoming) = fixture().await;
        let (output, control, terminal) = paused_stream(&provider, 1);
        let (input, _inputs) = crate::queue::channel(adapter::STREAM_BUFFER_BYTES);
        let stream = Stream { initial:"none", epoch:None, input, output, control:Some(control), terminal:Some(terminal) };
        let (a, b) = tokio::io::duplex(4096);
        let (read, write) = tokio::io::split(a);
        let action: Arc<Mutex<Option<Box<dyn FnOnce() + Send>>>> = Arc::new(Mutex::new(None));
        let inject = action.clone();
        let (peer, _requests) = Peer::spawn_at_writer_poll_boundary(read, write, move || {
            inject.lock().unwrap().take().expect("armed before the writer is polled")();
        });
        let forward_peer = peer.clone();
        *action.lock().unwrap() = Some(Box::new(move || {
            // Both writer queues were empty. Its control branch has now polled
            // Pending; inject real provider messages before its data branch polls.
            provider.stream_message("stream.error", json!({"stream":1,"outcome":"rejected",
                "error":{"kind":"invalid","message":"admitted rejection"}})).unwrap();
            provider.stream_message(if gap { "stream.gap" } else { "stream.closed" },
                if gap { json!({"stream":1,"offset":0,"reason":{"reason":"gap","gap":"retention"}}) }
                else { json!({"stream":1,"reason":{"reason":"closed"}}) }).unwrap();
            let mut forwarding = Box::pin(crate::server::forward_stream(stream, forward_peer, 42, std::future::pending()));
            let mut context = std::task::Context::from_waker(std::task::Waker::noop());
            assert!(std::future::Future::poll(forwarding.as_mut(), &mut context).is_ready(),
                "all ingress and terminal inputs are already ready; no socket flush is awaited");
        }));
        let (read, _viewer_writer) = tokio::io::split(b);
        let mut reader = tokio::io::BufReader::new(read);
        let mut wire = String::new();
        for _ in 0..2 {
            let mut line = String::new();
            assert!(tokio::time::timeout(std::time::Duration::from_secs(2), reader.read_line(&mut line)).await.unwrap().unwrap() > 0);
            wire.push_str(&line);
        }
        let home = tempfile::tempdir().unwrap();
        let mut python = tokio::process::Command::new(std::env::var("VQRO_PYTHON").unwrap_or_else(|_| "python3".into()));
        python.arg("-I").arg("tests/fixtures/check_stream_end_sink.py").arg(if gap { "gap" } else { "closed" })
            .current_dir(env!("CARGO_MANIFEST_DIR")).env_clear().env("HOME", home.path())
            .env("PATH", std::env::var_os("PATH").unwrap_or_default())
            .stdin(std::process::Stdio::piped()).stdout(std::process::Stdio::piped()).stderr(std::process::Stdio::piped())
            .kill_on_drop(true);
        let mut child = python.spawn().unwrap();
        child.stdin.take().unwrap().write_all(wire.as_bytes()).await.unwrap();
        let result = tokio::time::timeout(std::time::Duration::from_secs(5), child.wait_with_output()).await.unwrap().unwrap();
        assert!(result.status.success(), "Python registered sink lost its rejection: {}", String::from_utf8_lossy(&result.stderr));
        peer.close();
        remote.close();
    }
    #[tokio::test]
    async fn disappearance_fences_wire_creation_before_failed_retirement_write(){
        let root=tempfile::tempdir().unwrap();let(core,provider,remote,_incoming)=fixture_at(Some(root.path().into())).await;
        let lease=provider.inventory.lock().unwrap().creations.capture("").unwrap();
        let row=json!({"ref":"pane","incarnation":"A","kind":"terminal","state":"live"});
        crate::identity_commit::wait(provider.sync(&core,json!({"generation":provider.generation,"resources":[row],"final":true})).unwrap()).await.unwrap();
        core.lock().unwrap().set_identity_writer(Arc::new(|_,_|Err(std::io::Error::other("pre-rename disappearance fault").into())));
        assert!(crate::identity_commit::wait(provider.sync(&core,json!({"generation":provider.generation,"resources":[],"final":true})).unwrap()).await.is_err());
        core.lock().unwrap().set_identity_writer(Arc::new(crate::store::write_atomic));
        crate::identity_commit::wait(provider.sync(&core,json!({"generation":provider.generation,"resources":[row],"final":true})).unwrap()).await.unwrap();
        assert!(provider.record(parse_facts(row).unwrap(),Some(&lease)).is_err(),"known disappearance survives A recovery and late A ACK");remote.close();
    }
    #[tokio::test]
    async fn registration_concurrency_rejects_without_consuming_identity_or_mutating_registry() {
        let (core,_provider,remote,_incoming)=fixture().await;
        let (a,_b)=tokio::io::duplex(4096);let(r,w)=tokio::io::split(a);let(peer,_rx)=Peer::spawn(r,w);
        let connection=Connection::new(2,peer);connection.hello().unwrap();
        let gate=core.lock().unwrap().registration_slots.clone();let held=gate.acquire_many_owned(8).await.unwrap();
        let p=json!({"name":"late","role":"backend","instance":"i","software":{"name":"fixture","version":"1"},"provider_version":"0","capabilities":{}});
        let error=connection.register(&core,p.clone(),None).await.unwrap_err();
        assert_eq!(error.kind(),"unavailable");assert_eq!(error.data.unwrap()["outcome"],"rejected");
        assert!(!connection.is_provider());assert!(!core.lock().unwrap().providers.contains_key("late"));
        drop(held);connection.register(&core,p,None).await.unwrap();remote.close();
    }
    #[tokio::test]
    async fn registration_rechecks_shutdown_before_mutating_state() {
        let (core,_provider,remote,_incoming)=fixture().await;
        let (a,_b)=tokio::io::duplex(4096);let (r,w)=tokio::io::split(a);let (peer,_rx)=Peer::spawn(r,w);
        let connection=Connection::new(2,peer);connection.hello().unwrap();
        core.lock().unwrap().shutdown.request();
        let error=connection.register(&core,json!({"name":"late","role":"backend","instance":"i","software":{"name":"fixture","version":"1"},"provider_version":"0","capabilities":{}}),None).await.unwrap_err();
        assert_eq!(error.kind(),"unavailable");assert_eq!(error.data.unwrap()["outcome"],"rejected");
        assert!(!core.lock().unwrap().providers.contains_key("late"));remote.close();
    }
    fn facts(reference:&str) -> ResourceFacts { parse_facts(json!({"ref":reference,"kind":"terminal","state":"live"})).unwrap() }
    fn fill_local(provider:&WireProvider) {
        let mut inventory=provider.inventory.lock().unwrap();
        inventory.started=true;
        for n in 0..MAX_RESOURCES { let facts=facts(&format!("old{n}")); inventory.current.insert(facts.backend_ref.clone(),facts); }
    }
    #[tokio::test]
    async fn expired_before_dispatch_is_definitely_rejected_and_sends_nothing() {
        let (_core,provider,remote,mut incoming)=fixture().await;
        let context=EffectContext { effect:"expired".into(),author:crate::principal::CallAuthor::default(),deadline:Instant::now()-std::time::Duration::from_millis(1),target:None,caller:None };
        let error=provider.invoke(&context,"fixture",None,json!({})).await.unwrap_err().rpc();
        assert!(incoming.try_recv().is_err(),"expired effect must never reach provider");
        assert_eq!(error.kind(),"timeout");
        assert_eq!(error.data.unwrap()["outcome"],"rejected");
        remote.close();
    }
    #[tokio::test]
    async fn completed_effect_window_evicts_old_ids_but_never_active_ids() {
        let (_core,provider,remote,_incoming)=fixture().await;
        provider.inventory.lock().unwrap().effects.insert("active".into());
        for n in 0..RECENT_EFFECTS+10 {
            let effect=format!("e{n}");
            provider.inventory.lock().unwrap().effects.insert(effect.clone());
            drop(EffectLease { inventory:&provider.inventory,effect:&effect });
        }
        let inventory=provider.inventory.lock().unwrap();
        assert_eq!(inventory.effects.len(),RECENT_EFFECTS+1);
        assert_eq!(inventory.recent_effects.len(),RECENT_EFFECTS);
        assert!(inventory.effects.contains("active"));
        assert!(!inventory.effects.contains("e0"));
        assert!(inventory.effects.contains(&format!("e{}",RECENT_EFFECTS+9)));
        remote.close();
    }
    #[tokio::test]
    async fn duplicate_active_and_recent_effect_ids_never_dispatch_twice() {
        let (_core,provider,remote,mut incoming)=fixture().await;
        let context=EffectContext { effect:"same".into(),author:crate::principal::CallAuthor::default(),deadline:Instant::now()+std::time::Duration::from_secs(2),target:None,caller:None };
        let call=tokio::spawn({let provider=provider.clone();let context=context.clone();async move { provider.invoke(&context,"fixture",None,json!({})).await }});
        let Some(crate::rpc::Incoming::Request { id,method,.. })=incoming.recv().await else { panic!("missing effect"); };
        assert_eq!(method,"effect.invoke");
        assert_eq!(provider.invoke(&context,"fixture",None,json!({})).await.unwrap_err().rpc().kind(),"conflict");
        remote.respond(id,Ok(json!({"outcome":"accepted"})));
        call.await.unwrap().unwrap();
        assert_eq!(provider.invoke(&context,"fixture",None,json!({})).await.unwrap_err().rpc().kind(),"conflict");
        assert!(incoming.try_recv().is_err());
        remote.close();
    }
    #[tokio::test]
    async fn local_sync_cap_is_checked_before_any_core_publication_or_sync_state_change() {
        let (core,provider,remote,_incoming)=fixture().await;
        fill_local(&provider);
        let seq=core.lock().unwrap().seq;
        let error=provider.sync(&core,json!({"resources":[{"ref":"new","kind":"terminal","state":"live"}],"final":false})).unwrap_err();
        assert_eq!(error.kind(),"overloaded");
        assert!(core.lock().unwrap().resources.is_empty(),"local refusal must not leave a core-only resource");
        assert_eq!(core.lock().unwrap().seq,seq);
        assert!(!provider.inventory.lock().unwrap().syncing);
        remote.close();
    }
    #[tokio::test]
    async fn empty_final_sync_cannot_clear_a_replaced_generations_resources() {
        let (core,provider,remote,_incoming)=fixture().await;
        { let mut c=core.lock().unwrap();c.providers.get_mut("qa2").unwrap().generation+=1;c.upsert_resource("qa2",facts("new-generation")).unwrap(); }
        assert_eq!(provider.sync(&core,json!({"resources":[],"final":true})).unwrap_err().kind(),"stale_generation");
        assert_eq!(core.lock().unwrap().resources.len(),1);
        remote.close();
    }
    #[tokio::test]
    async fn local_upsert_cap_is_checked_before_core_publication() {
        let (core,provider,remote,_incoming)=fixture().await;
        fill_local(&provider);
        let seq=core.lock().unwrap().seq;
        let error=provider.notification(&core,"resource.upsert",json!({"facts":{"ref":"new","kind":"terminal","state":"live"}})).unwrap_err();
        assert_eq!(error.kind(),"overloaded");
        assert!(core.lock().unwrap().resources.is_empty(),"local refusal must not leave a core-only resource");
        assert_eq!(core.lock().unwrap().seq,seq);
        remote.close();
    }
}

