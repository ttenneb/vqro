//! In-process provider mechanism. Backends own execution; core owns identity, availability and
//! generation-fenced routing. This is not the proposed external provider wire protocol.

use std::collections::BTreeMap;
use std::path::PathBuf;
use std::sync::Arc;
use std::time::Duration;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use tokio::sync::watch;
use crate::adapter::{AdapterHandle, ResourceFacts};
use crate::rpc::RpcError;

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct ProviderInfo {
    /// Adapter-local connection token; never a public wire generation or persisted identity.
    #[serde(skip)]
    pub connection: u64,
    pub instance: String,
    pub role: String,
    pub software: Value,
}

#[derive(Clone, Debug)]
pub struct Health {
    pub connected: bool,
    pub generation: u64,
    pub instance: String,
}

pub const MAX_PROVIDERS:usize=1024;
pub const MAX_REGISTRY_METADATA_BYTES:usize=4*1024*1024;
pub const REGISTRATION_FLOOR:usize=1024;
pub fn registration_charge(name:&str,capabilities:&Value,info:Option<&ProviderInfo>,metadata:&Value)->usize {
    crate::resource_admission::encoded_bytes(&json!({"name":name,"capabilities":capabilities,"info":info,"metadata":metadata})).saturating_add(REGISTRATION_FLOOR)
}

pub struct Provider {
    pub registration_bytes:usize,
    pub handle: AdapterHandle,
    pub info: Option<ProviderInfo>,
    pub source: u64,
    pub generation: u64,
    pub since: u64,
    pub error: Option<String>,
    pub synced: bool,
    /// Validated first-final inventory, not adopted readiness. Never crosses a registration/source.
    pub(crate) initial_inventory: Option<(u64,u64)>,
    /// Additional validated wire registration metadata (version, effective limits, runtime host).
    pub metadata: Value,
    pub owner: Option<crate::ext::Owner>,
    // Private, opt-in registration credential. Never part of metadata/list/history or persistence.
    pub(crate) host_context_token:Option<String>,
    pub health: watch::Sender<Health>,
    /// A known registration awaits persistence or wire-reply activation, not reconnect policy.
    pub(crate) registration_pending:bool,
    pub(crate) registration_progress:watch::Sender<()>,
    /// Native metadata consumption only; wire providers keep their existing protocol ordering.
    pub(crate) native_observations:Option<tokio::sync::mpsc::Sender<tokio::sync::oneshot::Sender<()>>>,
}

impl Provider {
    pub fn new(handle: AdapterHandle, source: u64, generation: u64) -> Self {
        let (health, _) = watch::channel(Health { connected: false, generation, instance: String::new() });
        Self { registration_bytes:0,handle, info: None, source, generation, since: crate::store::now_ms(), error: None, synced: false, initial_inventory: None, metadata: json!({}), owner:None, host_context_token:None, health, registration_pending:false, registration_progress:watch::channel(()).0, native_observations:None }
    }

    pub fn register(&mut self, info: ProviderInfo) {
        let witness=self.prepare_registration(info);
        self.publish_registration(&witness);
    }

    pub(crate) fn set_registration_pending(&mut self,pending:bool){
        self.registration_pending=pending;self.registration_progress.send_replace(());
    }

    pub(crate) fn prepare_registration(&mut self, info:ProviderInfo)->watch::Receiver<Health>{
        self.host_context_token=None;
        self.generation += 1;
        self.since = crate::store::now_ms();
        self.error = None;
        self.synced = false;
        self.initial_inventory = None;
        self.set_registration_pending(true);
        self.health.send_replace(Health { connected: false, generation: self.generation, instance: info.instance.clone() });
        self.handle.session = Some(info.connection);
        self.info = Some(info);
        self.health.subscribe()
    }

    pub(crate) fn publish_registration(&mut self,witness:&watch::Receiver<Health>)->bool{
        if witness.has_changed().unwrap_or(true)||self.info.is_none(){return false;}
        let instance=self.info.as_ref().unwrap().instance.clone();
        if witness.borrow().generation!=self.generation{return false;}
        self.set_registration_pending(false);
        self.health.send_replace(Health{connected:true,generation:self.generation,instance});
        true
    }

    pub(crate) fn fail_registration(&mut self,witness:&watch::Receiver<Health>){
        if witness.has_changed().unwrap_or(true)||witness.borrow().generation!=self.generation{return;}
        self.set_registration_pending(false);
        let health=self.health.borrow().clone();self.health.send_replace(health);
    }

    pub fn disconnect(&mut self, error: Option<String>) {
        self.host_context_token=None;
        self.set_registration_pending(false);
        let mut health = self.health.borrow().clone();
        health.connected = false;
        self.health.send_replace(health);
        self.error = error;
        self.synced = false;
        self.initial_inventory = None;
        self.since = crate::store::now_ms();
    }

    pub fn to_json(&self) -> Value {
        let health = self.health.borrow();
        let mut value = json!({"name": self.handle.name, "role": self.info.as_ref().map(|i| &i.role),
            "instance": health.instance, "generation": self.generation,
            "software": self.info.as_ref().map(|i| &i.software), "capabilities": self.handle.capabilities,
            "state": if health.connected { "connected" } else { "disconnected" },
            "connected": health.connected, "synced": self.synced, "since": self.since, "error": self.error});
        for key in ["provider_version", "limits", "host"] {
            if let Some(extra) = self.metadata.get(key) { value[key] = extra.clone(); }
        }
        value
    }

    pub fn route(&self, capability: &str) -> Result<Route, RpcError> {
        if !self.health.borrow().connected || self.owner.as_ref().is_some_and(|o|!o.is_live()) {
            return Err(rejected("unavailable", format!("provider {} is disconnected", self.handle.name)));
        }
        if !self.handle.capabilities.get(capability).is_some_and(Value::is_object) {
            return Err(rejected("unsupported", format!("provider {} does not declare {capability}", self.handle.name)));
        }
        Ok(Route { handle: self.handle.clone(), health: self.health.subscribe(), generation: self.generation, instance: self.health.borrow().instance.clone(), resource: None, target: None, owner:self.owner.clone() })
    }
}

/// A verified tool connection is fenced to the exact opt-in provider registration, not an endpoint.
#[derive(Clone,Debug)]
pub struct HostContext {provider:String,generation:u64,host:String,health:watch::Receiver<Health>,resource:watch::Receiver<bool>,owner:Option<crate::ext::Owner>}
impl HostContext {
    pub(crate) fn actor(&self)->String{format!("host:{}",self.host)}
    pub fn is_live(&self)->bool{
        let health=self.health.borrow();health.connected && health.generation==self.generation && *self.resource.borrow() && self.owner.as_ref().is_none_or(|owner|owner.is_live())
    }
    pub(crate) fn valid(&self,core:&crate::core::Core)->bool {
        self.is_live() && core.has_resource_identity(&self.host) && core.providers.get(&self.provider).is_some_and(|provider|
            provider.generation==self.generation && provider.health.borrow().connected &&
            provider.metadata["host"].as_str()==Some(self.host.as_str()) &&
            provider.owner.as_ref().is_none_or(|owner|crate::ext::owner_valid(core,owner)))
    }
}
pub(crate) fn authenticate_host_context(core:&crate::core::Core,token:&str)->Option<HostContext>{
    if token.is_empty(){return None}
    core.providers.iter().find_map(|(name,provider)|{
        if provider.host_context_token.as_deref().is_none_or(|expected|!crate::bridge_tokens::token_matches(expected,token)){return None}
        let host=provider.metadata["host"].as_str()?;
        let context=HostContext{provider:name.clone(),generation:provider.generation,host:host.into(),health:provider.health.subscribe(),resource:core.resources.get(host)?.lifetime(),owner:provider.owner.clone()};
        context.valid(core).then_some(context)
    })
}

#[derive(Clone)]
pub struct Route {
    pub handle: AdapterHandle,
    pub generation: u64,
    pub instance: String,
    pub health: watch::Receiver<Health>,
    pub resource: Option<watch::Receiver<bool>>,
    pub target: Option<(String, String)>,
    pub owner: Option<crate::ext::Owner>,
}

impl Route {
    pub fn valid(&self) -> bool {
        let health = self.health.borrow();
        self.owner.as_ref().is_none_or(|o|o.is_live()) && health.connected && health.generation == self.generation && health.instance == self.instance
            && self.resource.as_ref().is_none_or(|r| *r.borrow())
    }

    pub async fn ended(&self) {
        let mut health = self.health.clone();
        let mut resource = self.resource.clone();
        // Do not erase an unseen generation transition. The validity check also catches a
        // disconnect/reconnect that happened before this future was first polled.
        if !self.valid() { return; }
        tokio::select! {
            _ = health.changed() => {},
            _ = async {
                match resource.as_mut() {
                    Some(r) => { let _ = r.changed().await; }
                    None => std::future::pending::<()>().await,
                }
            } => {},
        }
    }

    pub async fn guard<T>(&self, work: impl std::future::Future<Output = Result<T, RpcError>>) -> Result<T, RpcError> {
        if !self.valid() { return Err(rejected("unavailable", "provider changed before dispatch")); }
        let result = tokio::select! {
            biased;
            _ = self.ended() => Err(indeterminate("provider generation or resource ended while effect was in flight")),
            result = work => result,
        };
        if !self.valid() { return Err(indeterminate("provider changed while effect was in flight")); }
        result
    }
}

pub fn rejected(kind: &str, message: impl Into<String>) -> RpcError {
    let mut error = RpcError::new(kind, message);
    error.data.as_mut().unwrap()["outcome"] = json!("rejected");
    error
}

pub fn indeterminate(message: impl Into<String>) -> RpcError {
    let mut error = RpcError::new("unavailable", message);
    error.data.as_mut().unwrap()["outcome"] = json!("indeterminate");
    error
}

pub fn deadline(ms: Option<u64>) -> Result<Duration, RpcError> {
    let ms = ms.unwrap_or(30_000);
    if !(1..=300_000).contains(&ms) { return Err(rejected("invalid", "deadline_ms must be between 1 and 300000")); }
    Ok(Duration::from_millis(ms))
}

#[derive(Debug, Clone, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub struct Identity {
    pub provider: String,
    pub instance: String,
    pub reference: String,
    pub incarnation: String,
}

#[derive(Clone, Serialize, Deserialize)]
pub struct IdentityRecord {
    pub identity: Identity,
    pub retired: bool,
    /// Exact core-recorded terminal launch assignment, never inferred from provider facts.
    #[serde(default,skip_serializing_if="Option::is_none")]
    pub(crate) principal:Option<String>,
    #[serde(default,skip_serializing_if="Option::is_none")]
    pub(crate) observation:Option<crate::observation::Binding>,
}

#[derive(Clone, Serialize)]
struct Persisted {
    #[cfg(test)]
    #[serde(skip)]
    allocation: MapAllocation,
    next: u64,
    ids: BTreeMap<String, IdentityRecord>,
    reservations:Reservations,
    reservation_recovered:bool,
}

#[cfg(test)]
#[path="identity_reservation_tests.rs"]
mod identity_reservation_tests;
#[cfg(test)]
#[path="observation_identity_tests.rs"]
mod observation_identity_tests;
#[cfg(test)]
#[path="identity_retirement_tests.rs"]
mod identity_retirement_tests;
#[cfg(test)]
#[path="identity_recovery_tests.rs"]
mod identity_recovery_tests;
#[cfg(test)]
#[path="identity_highwater_tests.rs"]
mod identity_highwater_tests;

pub const IDENTITY_RESERVATIONS:usize=4096;
const RESERVATION_BYTES:usize=2048;

/// Bounded identity hints, never execution/evidence state. Persisted with the active map/high-water. Both indexes share the full identity.
/// Only cached-forget creates a hint; durable reappearance consumes it after adoption, not before IO.
#[derive(Default,Clone)]
struct Reservations {
    identities:std::collections::HashMap<std::sync::Arc<Identity>,(String,u64,usize)>,
    oldest:BTreeMap<u64,std::sync::Arc<Identity>>,next:u64,bytes:usize,
}
impl Reservations {
    fn get(&self,identity:&Identity)->Option<&str>{self.identities.get(identity).map(|row|row.0.as_str())}
    fn remove(&mut self,identity:&Identity)->Option<String>{let(id,order,bytes)=self.identities.remove(identity)?;self.oldest.remove(&order);self.bytes-=bytes;Some(id)}
    fn invalidate(&mut self,mut predicate:impl FnMut(&Identity)->bool)->Vec<String>{
        let keys=self.oldest.values().filter(|identity|predicate(identity)).cloned().collect::<Vec<_>>();
        keys.into_iter().filter_map(|identity|self.remove(&identity)).collect()
    }
    fn has_provider(&self,name:&str)->bool{self.identities.keys().any(|identity|identity.provider==name)}
    fn remember(&mut self,identity:Identity,id:String){
        self.remove(&identity);
        let bytes=crate::limits::encoded_bytes(&serde_json::json!({"identity":identity,"id":id}));
        if bytes>RESERVATION_BYTES{return;} // An uncachable hint must never refuse ordinary registration/forget.
        if self.next==u64::MAX { // Renumber order, never silently evict a surviving reservation.
            let ordered=self.oldest.values().cloned().collect::<Vec<_>>();self.oldest.clear();
            for (order,identity) in ordered.into_iter().enumerate(){self.identities.get_mut(&identity).unwrap().1=order as u64;self.oldest.insert(order as u64,identity);}
            self.next=self.identities.len() as u64;
        }
        while self.identities.len()>=IDENTITY_RESERVATIONS {let(_,old)=self.oldest.pop_first().unwrap();self.remove(&old);}
        let identity=std::sync::Arc::new(identity);let order=self.next;self.next+=1;self.bytes+=bytes;
        self.oldest.insert(order,identity.clone());self.identities.insert(identity,(id,order,bytes));
    }
}

impl Serialize for Reservations {
    fn serialize<S:serde::Serializer>(&self,serializer:S)->Result<S::Ok,S::Error>{
        use serde::ser::SerializeSeq;
        #[derive(Serialize)]struct Row<'a>{identity:&'a Identity,id:&'a str}
        let mut rows=serializer.serialize_seq(Some(self.oldest.len()))?;
        for identity in self.oldest.values(){rows.serialize_element(&Row {identity,id:&self.identities[identity].0})?;}
        rows.end()
    }
}
impl<'de> Deserialize<'de> for Reservations {
    fn deserialize<D:serde::Deserializer<'de>>(deserializer:D)->Result<Self,D::Error>{
        struct Visitor;
        impl<'de> serde::de::Visitor<'de> for Visitor {
            type Value=Reservations;
            fn expecting(&self,f:&mut std::fmt::Formatter)->std::fmt::Result{f.write_str("bounded ordered resource identity reservations")}
            fn visit_seq<A:serde::de::SeqAccess<'de>>(self,mut rows:A)->Result<Self::Value,A::Error>{
                #[derive(Deserialize)]struct Row {identity:Identity,id:String}
                let mut cache=Reservations::default();let mut ids=std::collections::HashSet::new();
                while let Some(row)=rows.next_element::<Row>()? {
                    if cache.identities.len()>=IDENTITY_RESERVATIONS||cache.get(&row.identity).is_some()||!ids.insert(row.id.clone())||crate::limits::encoded_bytes(&serde_json::json!({"identity":row.identity,"id":row.id}))>RESERVATION_BYTES {return Err(serde::de::Error::custom("invalid/duplicate/oversized resource identity reservation"));}
                    cache.remember(row.identity,row.id);
                }
                Ok(cache)
            }
        }
        deserializer.deserialize_seq(Visitor)
    }
}

/// Conservatively scan EVERY string token in an invalid cache, including duplicate keys/values.
/// No object/map materialization may erase earlier id occurrences. If traversal cannot finish within
/// serde's recursion bound, fresh allocation is disabled rather than guessing an unseen high-water.
fn reservation_high_water(raw:&serde_json::value::RawValue,next:&mut u64){
    struct Scan<'a>(&'a mut u64);
    impl Scan<'_>{fn token(&mut self,value:&str){if let Some(number)=value.strip_prefix('r').and_then(|n|n.parse::<u64>().ok()){*self.0=(*self.0).max(number.saturating_add(1));}}}
    impl<'de> serde::de::DeserializeSeed<'de> for Scan<'_>{
        type Value=();
        fn deserialize<D:serde::Deserializer<'de>>(self,parser:D)->Result<(),D::Error>{parser.deserialize_any(self)}
    }
    impl<'de> serde::de::Visitor<'de> for Scan<'_>{
        type Value=();
        fn expecting(&self,f:&mut std::fmt::Formatter)->std::fmt::Result{f.write_str("complete reservation-cache JSON")}
        fn visit_map<A:serde::de::MapAccess<'de>>(mut self,mut fields:A)->Result<(),A::Error>{
            while let Some(key)=fields.next_key::<String>()?{self.token(&key);fields.next_value_seed(Scan(self.0))?;}Ok(())
        }
        fn visit_seq<A:serde::de::SeqAccess<'de>>(self,mut values:A)->Result<(),A::Error>{while values.next_element_seed(Scan(self.0))?.is_some(){}Ok(())}
        fn visit_str<E:serde::de::Error>(mut self,value:&str)->Result<(),E>{self.token(value);Ok(())}
        fn visit_string<E:serde::de::Error>(self,value:String)->Result<(),E>{self.visit_str(&value)}
        fn visit_bool<E:serde::de::Error>(self,_:bool)->Result<(),E>{Ok(())}
        fn visit_i64<E:serde::de::Error>(self,_:i64)->Result<(),E>{Ok(())}
        fn visit_u64<E:serde::de::Error>(self,_:u64)->Result<(),E>{Ok(())}
        fn visit_f64<E:serde::de::Error>(self,_:f64)->Result<(),E>{Ok(())}
        fn visit_unit<E:serde::de::Error>(self)->Result<(),E>{Ok(())}
    }
    let mut parser=serde_json::Deserializer::from_str(raw.get());
    if serde::de::DeserializeSeed::deserialize(Scan(next),&mut parser).is_err()||parser.end().is_err(){*next=u64::MAX;}
}

// Count actual Persisted generations, not Arc handles, per map family. This is
// test-only: it neither changes the durable file nor instruments the allocator.
#[cfg(test)]
struct MapAllocation { probe:MapAllocationProbe }
#[cfg(test)]
#[derive(Clone)]
pub(crate) struct MapAllocationProbe(Arc<MapAllocationCounts>);
#[cfg(test)]
struct MapAllocationCounts { live:std::sync::atomic::AtomicUsize,peak:std::sync::atomic::AtomicUsize,clones:std::sync::atomic::AtomicUsize }
#[cfg(test)]
impl Default for MapAllocation {
    fn default()->Self{use std::sync::atomic::AtomicUsize;Self{probe:MapAllocationProbe(Arc::new(MapAllocationCounts{live:AtomicUsize::new(1),peak:AtomicUsize::new(1),clones:AtomicUsize::new(0)}))}}
}
#[cfg(test)]
impl Clone for MapAllocation {
    fn clone(&self)->Self{use std::sync::atomic::Ordering::Relaxed;let live=self.probe.0.live.fetch_add(1,Relaxed)+1;self.probe.0.peak.fetch_max(live,Relaxed);self.probe.0.clones.fetch_add(1,Relaxed);Self{probe:self.probe.clone()}}
}
#[cfg(test)]
impl Drop for MapAllocation {fn drop(&mut self){self.probe.0.live.fetch_sub(1,std::sync::atomic::Ordering::Relaxed);}}
#[cfg(test)]
impl MapAllocationProbe {
    pub(crate) fn counts(&self)->(usize,usize,usize){use std::sync::atomic::Ordering::Relaxed;(self.0.live.load(Relaxed),self.0.peak.load(Relaxed),self.0.clones.load(Relaxed))}
    pub(crate) fn reset(&self){use std::sync::atomic::Ordering::Relaxed;self.0.peak.store(self.0.live.load(Relaxed),Relaxed);self.0.clones.store(0,Relaxed);}
}

#[derive(Clone)]
pub struct IdentityMap {
    state: Arc<Persisted>,
    path: Option<PathBuf>,
    needs_sync: bool,
    writer: crate::store::DurableWriter,
    // Candidate copies never perform I/O. Only the ordered identity writer flushes them.
    staged: bool,
    dirty: bool,
    by_identity: Arc<std::collections::HashMap<Identity,String>>,
    by_reference: Arc<std::collections::HashMap<(String,String),String>>,
    by_provider:Arc<std::collections::HashMap<String,std::collections::BTreeSet<String>>>,
    #[cfg(test)] writes:usize,
}

pub struct IdentityBatch {
    pub ids:Vec<String>, pub replaced:Vec<String>, pub removed:Vec<String>, pub uncertain:Option<RpcError>,
}

pub struct IdentityUpdate {
    pub id: String,
    pub retired: Vec<String>,
    pub uncertain: Option<RpcError>,
}

impl IdentityMap {
    pub fn open(path: Option<PathBuf>) -> anyhow::Result<Self> {
        #[derive(Deserialize)]
        #[serde(untagged)]
        enum Record { Current(IdentityRecord), Legacy((String, String)) }
        fn empty_cache()->Box<serde_json::value::RawValue>{serde_json::value::RawValue::from_string("[]".into()).unwrap()}
        #[derive(Deserialize)]
        struct File { next: u64, ids: BTreeMap<String, Record>,#[serde(default="empty_cache")] reservations:Box<serde_json::value::RawValue>,#[serde(default)] reservation_recovered:bool }
        let mut state = Persisted { #[cfg(test)] allocation:MapAllocation::default(), next: 1, ids: BTreeMap::new(),reservations:Reservations::default(),reservation_recovered:false };
        if let Some(path) = &path {
            match std::fs::read(path) {
                Ok(bytes) => {
                    let saved: File = serde_json::from_slice(&bytes)?;
                    state.next = saved.next.max(1);state.reservation_recovered=saved.reservation_recovered;
                    let cache=serde_json::from_str::<Reservations>(saved.reservations.get()).ok().filter(|cache|cache.identities.values().all(|(id,_,_)|id.strip_prefix('r').and_then(|n|n.parse::<u64>().ok()).is_some_and(|n|n<u64::MAX)&&!saved.ids.contains_key(id)));
                    match cache {Some(cache)=>{for(id,_,_)in cache.identities.values(){let number=id[1..].parse::<u64>().unwrap();state.next=state.next.max(number+1);}state.reservations=cache;},None=>{reservation_high_water(&saved.reservations,&mut state.next);state.reservation_recovered=true;}}
                    for (id, record) in saved.ids {
                        let record = match record {
                            Record::Current(record) => record,
                            // Old two-part identities cannot prove which backend instance they
                            // named. Preserve their ids as tombstones, never silently rebind them.
                            Record::Legacy((provider, reference)) => IdentityRecord {
                                identity: Identity { provider, reference, instance: String::new(), incarnation: String::new() }, retired: true, principal:None, observation:None,
                            },
                        };
                        let number: u64 = id.strip_prefix('r').ok_or_else(|| anyhow::anyhow!("invalid resource id {id}"))?.parse()?;
                        state.next = state.next.max(number.checked_add(1).ok_or_else(|| anyhow::anyhow!("resource id exhausted"))?);
                        // The high-water mark was advanced above even for discarded legacy/tombstone ids.
                        if !record.retired {state.ids.insert(id, record);}
                    }
                }
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
                Err(e) => return Err(e.into()),
            }
        }
        // Confirm loaded identities (and any legacy migration) before returning durable ids,
        // including a restart following an earlier unconfirmed directory sync.
        let needs_sync = path.is_some();
        let mut map=Self { state:Arc::new(state), path, needs_sync, writer:std::sync::Arc::new(crate::store::write_atomic), staged:false, dirty:false, by_identity:Default::default(),by_reference:Default::default(), by_provider:Default::default(), #[cfg(test)] writes:0 };
        for (id,record) in &map.state.ids {
            Arc::make_mut(&mut map.by_provider).entry(record.identity.provider.clone()).or_default().insert(id.clone());
            if Arc::make_mut(&mut map.by_identity).insert(record.identity.clone(),id.clone()).is_some() || Arc::make_mut(&mut map.by_reference).insert((record.identity.provider.clone(),record.identity.reference.clone()),id.clone()).is_some() {anyhow::bail!("duplicate active resource identity/reference");}
        }
        if map.state.reservations.identities.keys().any(|identity|map.by_identity.contains_key(identity.as_ref())) {let state=Arc::make_mut(&mut map.state);state.reservations=Reservations::default();state.reservation_recovered=true;}
        Ok(map)
    }

    #[cfg(test)]
    pub(crate) fn allocation_probe(&self)->MapAllocationProbe{self.state.allocation.probe.clone()}

    pub(crate) fn staged_copy(&self) -> Self {
        let mut candidate = self.clone();
        candidate.staged = true;
        candidate.dirty = false;
        candidate
    }

    /// Called only off the core lock. A clean failure leaves the adopted map untouched;
    /// a renamed candidate must still be adopted, with its unconfirmed result reported.
    pub(crate) fn persist_staged(&mut self) -> Result<Option<RpcError>, RpcError> {
        self.staged = false;
        if !self.dirty { return Ok(None); }
        // The candidate already owns its indexes. Only encode/write it here; rebuilding
        // all maps again on a blocking-pool thread retained large allocator arenas at scale.
        let state=self.state.clone();
        let result = self.persist(&state);
        if let Ok(uncertain)=&result { self.dirty=false;self.needs_sync=uncertain.is_some(); }
        result
    }

    pub(crate) fn require_sync(&mut self) { self.needs_sync = true; }

    fn persist(&mut self,candidate:&Persisted)->Result<Option<RpcError>,RpcError>{
        let mut uncertain = None;
        if let Some(path) = self.path.as_ref() {
            #[cfg(test)] {self.writes+=1;}
            let bytes = serde_json::to_vec(&candidate).map_err(|e| RpcError::new("io", e.to_string()))?;
            if let Err(error) = crate::identity_timing::write(||(self.writer)(path, &bytes)) {
                if !error.renamed {
                    self.needs_sync = true;
                    return Err(RpcError::new("io", format!("could not persist resource identities: {error}")));
                }
                uncertain = Some(RpcError::new("durability_unconfirmed", format!("resource identities adopted after rename; directory sync failed: {error}")));
            }
        }
        Ok(uncertain)
    }

    fn commit(&mut self, candidate: Persisted) -> Result<Option<RpcError>, RpcError> {
        let uncertain=if self.staged{None}else{self.persist(&candidate)?};
        self.by_identity=Arc::new(candidate.ids.iter().map(|(id,r)|(r.identity.clone(),id.clone())).collect());
        self.by_reference=Arc::new(candidate.ids.iter().map(|(id,r)|((r.identity.provider.clone(),r.identity.reference.clone()),id.clone())).collect());
        let mut by_provider=std::collections::HashMap::<String,std::collections::BTreeSet<String>>::new();
        for (id,record) in &candidate.ids{by_provider.entry(record.identity.provider.clone()).or_default().insert(id.clone());}
        self.by_provider=Arc::new(by_provider);
        self.state = Arc::new(candidate);
        self.dirty |= self.staged;
        self.needs_sync = uncertain.is_some();
        Ok(uncertain)
    }

    pub fn has_provider(&self,name:&str)->bool{self.by_provider.contains_key(name)}
    pub fn provider_ids(&self,name:&str)->Vec<String>{self.by_provider.get(name).map(|ids|ids.iter().cloned().collect()).unwrap_or_default()}
    pub fn reference_id(&self,name:&str,reference:&str)->Option<&str>{self.by_reference.get(&(name.into(),reference.into())).map(String::as_str)}
    pub fn retire_provider_except(&mut self,name:&str,instance:&str)->Result<(Vec<String>,Option<RpcError>),RpcError>{
        if !self.needs_sync && !self.state.reservations.has_provider(name) && self.provider_ids(name).iter().all(|id|self.state.ids[id].identity.instance==instance){return Ok((Vec::new(),None));}
        self.retire(|i|i.provider==name&&i.instance!=instance)
    }
    pub fn sync_provider(&mut self,name:&str,identities:&[Identity])->Result<IdentityBatch,RpcError>{
        if !self.needs_sync && !self.state.reservations.has_provider(name) && self.by_provider.get(name).map(|ids|ids.len()).unwrap_or(0)==identities.len() {
            if let Some(ids)=identities.iter().map(|i|self.lookup(i).map(String::from)).collect::<Option<Vec<_>>>() {return Ok(IdentityBatch{ids,replaced:Vec::new(),removed:Vec::new(),uncertain:None});}
        }
        let seen=identities.iter().collect::<std::collections::HashSet<_>>();
        self.batch(identities,|i|i.provider==name&&!seen.contains(i))
    }
    pub(crate) fn has_observation(&self,id:&str)->bool{self.state.ids.get(id).is_some_and(|record|record.observation.is_some())}
    pub(crate) fn observation_for_token(&self,token:&str)->Option<(String,Identity,String,String)>{
        self.state.ids.iter().find_map(|(id,record)|record.observation.as_ref().filter(|binding|crate::bridge_tokens::token_matches(&binding.token,token)).map(|binding|(id.clone(),record.identity.clone(),binding.context_id.clone(),binding.terminal_incarnation.clone())))
    }
    pub(crate) fn observation_matches(&self,id:&str,identity:&Identity,context_id:&str,terminal_incarnation:&str)->bool{
        self.state.ids.get(id).is_some_and(|record|&record.identity==identity&&record.observation.as_ref().is_some_and(|binding|binding.context_id==context_id&&binding.terminal_incarnation==terminal_incarnation))
    }
    pub(crate) fn bind_observation(&mut self,id:&str,identity:&Identity,binding:crate::observation::Binding)->Result<(),RpcError>{
        let mut candidate=(*self.state).clone();
        let record=candidate.ids.get_mut(id).filter(|record|&record.identity==identity).ok_or_else(||RpcError::new("forbidden","spawn identity retired before observation binding"))?;
        record.observation=Some(binding);
        if let Some(error)=self.commit(candidate)?{return Err(error)}
        Ok(())
    }
    pub(crate) fn recorded_principal(&self,id:&str,identity:&Identity)->Option<&str>{
        self.state.ids.get(id).filter(|record|&record.identity==identity).and_then(|record|record.principal.as_deref())
    }
    pub(crate) fn bind_principal(&mut self,id:&str,identity:&Identity,principal:String)->Result<String,RpcError>{
        let mut candidate=(*self.state).clone();
        let record=candidate.ids.get_mut(id).filter(|record|&record.identity==identity).ok_or_else(||RpcError::new("forbidden","spawn identity retired before principal binding"))?;
        if let Some(known)=&record.principal{return Ok(known.clone());}
        record.principal=Some(principal.clone());
        if let Some(error)=self.commit(candidate)?{return Err(error)}
        Ok(principal)
    }
    pub(crate) fn active_identity(&self,id:&str)->Option<&Identity>{self.state.ids.get(id).map(|record|&record.identity)}
    pub fn active(&self, id: &str) -> bool { self.state.ids.contains_key(id) }
    pub fn lookup(&self,identity:&Identity)->Option<&str>{self.by_identity.get(identity).map(String::as_str)}

    /// One candidate, one durable replace, then adoption. No candidate id escapes a failed write.
    pub fn batch(&mut self,identities:&[Identity],remove:impl FnMut(&Identity)->bool)->Result<IdentityBatch,RpcError>{self.batch_inner(identities,remove,false)}
    fn batch_inner(&mut self,identities:&[Identity],mut remove:impl FnMut(&Identity)->bool,reserve_removed:bool)->Result<IdentityBatch,RpcError>{
        let mut candidate=(*self.state).clone();let mut exact=(*self.by_identity).clone();let mut references=(*self.by_reference).clone();
        let mut result=IdentityBatch{ids:Vec::with_capacity(identities.len()),replaced:Vec::new(),removed:Vec::new(),uncertain:None};
        let mut changed=false;
        for identity in identities {
            // A definite replacement retires previously forgotten hints too, in this SAME candidate.
            let replaced=candidate.reservations.invalidate(|old|old.provider==identity.provider&&old.reference==identity.reference&&old!=identity);
            changed|=!replaced.is_empty();result.replaced.extend(replaced);
            if let Some(id)=exact.get(identity){result.ids.push(id.clone());continue;}
            let reference=(identity.provider.clone(),identity.reference.clone());
            if let Some(old)=references.remove(&reference) {if let Some(record)=candidate.ids.remove(&old){exact.remove(&record.identity);}result.replaced.push(old);}
            let id=if let Some(id)=candidate.reservations.get(identity).filter(|id|!candidate.ids.contains_key(*id)) {
                id.to_owned()
            }else{let id=format!("r{}",candidate.next);candidate.next=candidate.next.checked_add(1).ok_or_else(||RpcError::new("io","resource ids exhausted"))?;id};
            candidate.reservations.remove(identity);
            candidate.ids.insert(id.clone(),IdentityRecord{identity:identity.clone(),retired:false,principal:None,observation:None});exact.insert(identity.clone(),id.clone());references.insert(reference,id.clone());result.ids.push(id);changed=true;
        }
        let reservations=&mut candidate.reservations;
        candidate.ids.retain(|id,record|{if remove(&record.identity){if reserve_removed {reservations.remember(record.identity.clone(),id.clone());}result.removed.push(id.clone());changed=true;false}else{true}});
        if !reserve_removed {let removed=candidate.reservations.invalidate(remove);changed|=!removed.is_empty();result.removed.extend(removed);}
        if changed || self.needs_sync {result.uncertain=self.commit(candidate)?;}
        Ok(result)
    }
    pub fn identify_many(&mut self,identities:&[Identity])->Result<IdentityBatch,RpcError>{
        if !self.needs_sync {if let Some(ids)=identities.iter().map(|i|self.lookup(i).map(String::from)).collect::<Option<Vec<_>>>() {return Ok(IdentityBatch{ids,replaced:Vec::new(),removed:Vec::new(),uncertain:None});}}
        self.batch(identities,|_|false)
    }
    pub fn identify(&mut self, identity: Identity) -> Result<IdentityUpdate, RpcError> {
        if !self.needs_sync {if let Some(id)=self.lookup(&identity){return Ok(IdentityUpdate{id:id.into(),retired:Vec::new(),uncertain:None});}}
        let mut batch=self.batch(&[identity],|_|false)?;
        Ok(IdentityUpdate{id:batch.ids.remove(0),retired:batch.replaced,uncertain:batch.uncertain})
    }
    pub fn retire(&mut self, predicate: impl FnMut(&Identity) -> bool) -> Result<(Vec<String>, Option<RpcError>), RpcError> {
        let batch=self.batch(&[],predicate)?;Ok((batch.removed,batch.uncertain))
    }
    /// Unlike native forget/end, cached retirement may recover the EXACT identity while this hint survives.
    /// On clean failure no hint is created; uncertain retirement follows the actual adopted candidate.
    pub fn forget_cached(&mut self,identity:&Identity)->Result<(Vec<String>,Option<RpcError>),RpcError>{
        let batch=self.batch_inner(&[],|candidate|candidate==identity,true)?;
        Ok((batch.removed,batch.uncertain))
    }
    pub fn reservation_stats(&self)->serde_json::Value {serde_json::json!({"count":self.state.reservations.identities.len(),"bytes":self.state.reservations.bytes,"max_entries":IDENTITY_RESERVATIONS,"max_entry_bytes":RESERVATION_BYTES,"persistent":self.path.is_some(),"durability_confirmed":self.path.is_some()&&!self.needs_sync,"fresh_allocation":self.state.next<u64::MAX,"recovery_notice":if self.state.reservation_recovered {Some("invalid identity reservation cache discarded; resource high-water preserved")}else{None}})}
    #[cfg(test)] pub(crate) fn writes(&self)->usize{self.writes}
    pub(crate) fn set_writer(&mut self,writer:crate::store::DurableWriter){self.writer=writer;}
}

#[cfg(test)]
#[test]
fn staged_identity_snapshots_share_immutable_maps_and_writes_keep_their_indexes(){
    let identity=|reference:&str|Identity{provider:"fixture".into(),instance:"instance".into(),reference:reference.into(),incarnation:"birth".into()};
    let mut original=IdentityMap::open(None).unwrap();original.identify(identity("old")).unwrap();
    let mut staged=original.staged_copy();let checkpoint=staged.clone();
    assert!(Arc::ptr_eq(&staged.state,&original.state));
    assert!(Arc::ptr_eq(&staged.by_identity,&checkpoint.by_identity));
    assert!(Arc::ptr_eq(&staged.by_reference,&checkpoint.by_reference));
    assert!(Arc::ptr_eq(&staged.by_provider,&checkpoint.by_provider));
    staged.identify(identity("new")).unwrap();assert!(original.lookup(&identity("new")).is_none());assert!(checkpoint.lookup(&identity("new")).is_none());
    let indexes=staged.by_identity.clone();let state=staged.state.clone();staged.persist_staged().unwrap();
    assert!(Arc::ptr_eq(&staged.by_identity,&indexes),"writer must not rebuild indexes on another allocator arena");
    assert!(Arc::ptr_eq(&staged.state,&state));
}

pub fn identity(provider: &str, instance: &str, facts: &ResourceFacts) -> Identity {
    Identity { provider: provider.into(), instance: instance.into(), reference: facts.backend_ref.clone(), incarnation: facts.incarnation.clone() }
}
