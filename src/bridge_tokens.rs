//! Opt-in runtime credentials. Spawn tokens are ephemeral; rotated resume credentials are durable
//! so a backend-owned bridge can reconnect after a core restart without resending any work.
use std::collections::BTreeMap;
use std::path::PathBuf;
use std::sync::{Arc, Mutex, Weak};
use std::time::Duration;
use serde::{Deserialize, Serialize};
use serde_json::json;
use tokio::sync::watch;
use crate::core::{Core, Shared};
use crate::rpc::{Peer, RpcError};
use crate::provider;

/// Compare all equal-length credential bytes without content-dependent early exit. Length is public.
/// black_box is a best-effort optimizer barrier, not a formal hardware/compiler timing guarantee;
/// the cooperative same-user protocol is still not a security boundary.
pub(crate) fn token_matches(expected:&str,presented:&str)->bool {
    if expected.is_empty() || expected.len()!=presented.len(){return false}
    let difference=expected.bytes().zip(presented.bytes()).fold(0u8,|difference,(a,b)|std::hint::black_box(difference|(a^b)));
    difference==0
}

#[cfg(test)]
#[test]
fn credential_comparison_preserves_exact_opaque_equality() {
    let expected="a".repeat(64);
    assert!(token_matches(&expected,&expected));
    for index in 0..64 {let mut different=expected.as_bytes().to_vec();different[index]^=1;assert!(!token_matches(&expected,std::str::from_utf8(&different).unwrap()));}
    assert!(!token_matches("",""));assert!(!token_matches(&expected,&expected[..63]));assert!(!token_matches(&expected,&format!("{expected}x")));
    assert!(token_matches("opaque-é","opaque-é"));assert!(!token_matches("opaque-é","opaque-e"));
}

#[derive(Clone)] enum State { Pending, Ready(String), Invalid }
#[derive(Clone, Serialize, Deserialize)] struct Resume { host: String, provider: String, instance: String }
#[derive(Default, Clone)]
pub struct Tokens {
    pending: BTreeMap<String, watch::Sender<State>>,
    resumes: Arc<BTreeMap<String, Resume>>,
    path: Option<PathBuf>,
    staged: bool,
    dirty: bool,
    needs_sync: bool,
    removed_pending: BTreeMap<String, bool>,
    writer: Option<crate::store::DurableWriter>,
    revoked_hosts: std::collections::BTreeSet<String>,
}
#[derive(Clone)]
pub struct Claim { pub host: String, pub resuming: bool }
/// Shared credential entropy only; callers choose their own lifetime/storage.
pub(crate) fn random_token() -> Result<String, RpcError> {
    let mut bytes = [0u8; 32];
    getrandom::fill(&mut bytes).map_err(|e| provider::rejected("io", format!("credential randomness: {e}")))?;
    Ok(bytes.iter().map(|b| format!("{b:02x}")).collect())
}
impl Tokens {
    /// Public host classification uses existing claims only, never token contents or argv guesses.
    pub(crate) fn has_host(&self, host: &str) -> bool {
        self.resumes.values().any(|resume| resume.host == host)
            || self.pending.values().any(|state| matches!(&*state.borrow(), State::Ready(id) if id == host))
    }
    pub fn open(path: Option<PathBuf>) -> anyhow::Result<Self> {
        let resumes = match &path {
            Some(path) => match std::fs::read(path) {
                Ok(bytes) => serde_json::from_slice(&bytes)?,
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => Arc::new(BTreeMap::new()),
                Err(e) => return Err(e.into()),
            },
            None => Arc::new(BTreeMap::new()),
        };
        Ok(Self { pending: BTreeMap::new(), resumes, path, ..Default::default() })
    }
    pub(crate) fn set_writer(&mut self,writer:crate::store::DurableWriter){self.writer=Some(writer);}
    pub(crate) fn staged_copy(&self) -> Self {
        let mut candidate = self.clone();
        candidate.staged = true;
        candidate.dirty = self.needs_sync;
        candidate.removed_pending.clear();
        candidate.revoked_hosts.clear();
        candidate
    }
    pub(crate) fn staged_changed(&self)->bool{self.dirty||!self.removed_pending.is_empty()}
    pub(crate) fn persist_staged(&mut self) -> Result<(), RpcError> {
        self.staged = false;
        if !self.dirty { return Ok(()); }
        let result=self.save(self.resumes.clone());
        self.needs_sync=result.is_err();
        result
    }
    /// Identity retirement is already adopted even if saving its credential revocation failed.
    /// Keep the in-memory fence without accidentally adopting an unpersisted rotation.
    pub(crate) fn adopt_revocations(&mut self,candidate:&Self){
        self.needs_sync|=!candidate.revoked_hosts.is_empty();
        Arc::make_mut(&mut self.resumes).retain(|_,resume|!candidate.revoked_hosts.contains(&resume.host));
        for (token,invalid) in &candidate.removed_pending{
            if *invalid{if let Some(state)=self.pending.remove(token){state.send_replace(State::Invalid);}}
        }
    }
    pub(crate) fn adopt(&mut self, candidate: Self) {
        self.resumes = candidate.resumes;
        self.needs_sync=candidate.needs_sync;
        for (token, invalid) in candidate.removed_pending {
            if let Some(state) = self.pending.remove(&token) {
                if invalid { state.send_replace(State::Invalid); }
            }
        }
    }
    fn save(&mut self, candidate: Arc<BTreeMap<String, Resume>>) -> Result<(), RpcError> {
        if let Some(path) = self.path.as_ref().filter(|_| !self.staged) {
            let bytes = serde_json::to_vec(&candidate).map_err(|e| RpcError::new("io", e.to_string()))?;
            if let Err(error) = crate::identity_timing::write(||match &self.writer{Some(writer)=>writer(path,&bytes),None=>crate::store::write_atomic(path,&bytes)}) {
                if error.renamed { self.resumes = candidate; return Err(RpcError::new("durability_unconfirmed", "runtime credential rotation adopted but directory durability is unconfirmed")); }
                return Err(RpcError::new("io", format!("could not persist runtime credentials: {error}")));
            }
        }
        self.resumes = candidate;
        self.dirty |= self.staged;
        Ok(())
    }
    pub fn valid_claim(&self, token: &str, claim: &Claim, provider: &str, instance: &str) -> bool {
        if claim.resuming {
            self.resumes.get(token).is_some_and(|r| r.host == claim.host && r.provider == provider && r.instance == instance)
        } else { self.pending.get(token).is_some_and(|t| matches!(&*t.borrow(), State::Ready(id) if id == &claim.host)) }
    }
    pub fn rotate(&mut self, token: &str, claim: &Claim, provider: &str, instance: &str) -> Result<String, RpcError> {
        if !self.valid_claim(token, claim, provider, instance) { return Err(RpcError::new("forbidden", "runtime token used or identity differs from its registration")); }
        let next = random_token()?;
        let mut candidate = self.resumes.clone();
        // Keep exactly the presented credential and the newly issued one for this host.
        // Presenting current acknowledges receipt and retires the older previous credential;
        // presenting previous after a lost reply preserves it while replacing unseen current.
        let records=Arc::make_mut(&mut candidate);
        records.retain(|old, resume| resume.host != claim.host || old == token);
        records.insert(token.into(), Resume { host: claim.host.clone(), provider: provider.into(), instance: instance.into() });
        records.insert(next.clone(), Resume { host: claim.host.clone(), provider: provider.into(), instance: instance.into() });
        let result = self.save(candidate);
        if result.is_ok() || result.as_ref().is_err_and(|e| e.kind() == "durability_unconfirmed") { self.pending.remove(token); if self.staged { self.removed_pending.insert(token.into(), false); } }
        result.map_err(|mut error| {
            if error.kind() == "durability_unconfirmed" { error.data.as_mut().unwrap()["resume_token"] = json!(next); }
            error
        })?;
        Ok(next)
    }
    pub fn expire_host(&mut self,host:&str)->Result<(),RpcError>{self.expire_matching(|id|id==host)}
    pub fn expire_hosts(&mut self,hosts:&std::collections::HashSet<&str>)->Result<(),RpcError>{self.expire_matching(|id|hosts.contains(id))}
    fn expire_matching(&mut self,expired:impl Fn(&str)->bool)->Result<(),RpcError>{
        if self.staged{self.revoked_hosts.extend(self.resumes.values().filter(|resume|expired(&resume.host)).map(|resume|resume.host.clone()));}
        self.pending.retain(|key, token| {
            let remove = matches!(&*token.borrow(), State::Ready(id) if expired(id));
            if remove && !self.staged { token.send_replace(State::Invalid); }
            if remove && self.staged { self.removed_pending.insert(key.clone(), true); }
            !remove
        });
        if !self.resumes.values().any(|resume|expired(&resume.host)){return Ok(());}
        let mut candidate = self.resumes.clone();
        Arc::make_mut(&mut candidate).retain(|_, resume| !expired(&resume.host));
        // Identity tombstones independently reject this host even if persisting revocation fails.
        self.resumes = candidate.clone();
        self.save(candidate)
    }
}

pub struct BridgeReservation { core: Weak<Mutex<Core>>, pub token: String, committed: bool }
impl BridgeReservation {
    pub fn new(core: &Shared) -> Result<Self, RpcError> {
        let token = random_token()?;
        let mut c = core.lock().unwrap();
        if c.bridge_tokens.pending.len() >= 1024 { return Err(provider::rejected("overloaded", "pending bridge token limit reached")); }
        c.bridge_tokens.pending.insert(token.clone(), watch::channel(State::Pending).0);
        Ok(Self { core: Arc::downgrade(core), token, committed: false })
    }
    pub fn bind(mut self, host: &str) -> Result<(), RpcError> {
        let core = self.core.upgrade().ok_or_else(|| provider::indeterminate("core closed before bridge host was established"))?;
        let c = core.lock().unwrap();
        let token = c.bridge_tokens.pending.get(&self.token).ok_or_else(|| provider::indeterminate("bridge token expired before host was established"))?;
        token.send_replace(State::Ready(host.into()));
        self.committed = true;
        Ok(())
    }
}
impl Drop for BridgeReservation {
    fn drop(&mut self) {
        if !self.committed {
            if let Some(core) = self.core.upgrade() {
                if let Some(token) = core.lock().unwrap().bridge_tokens.pending.remove(&self.token) { token.send_replace(State::Invalid); }
            }
        }
    }
}

pub async fn claim(core: &Shared, peer: &Peer, token: &str) -> Result<Claim, RpcError> {
    let mut state = {
        let c = core.lock().unwrap();
        if let Some(resume) = c.bridge_tokens.resumes.get(token) {
            if !c.has_resource_identity(&resume.host) { return Err(RpcError::new("forbidden", "runtime host was removed")); }
            return Ok(Claim { host: resume.host.clone(), resuming: true });
        }
        c.bridge_tokens.pending.get(token).ok_or_else(|| RpcError::new("forbidden", "unknown, used or expired bridge token"))?.subscribe()
    };
    let wait = async {
        loop {
            let current = state.borrow_and_update().clone();
            match current {
                State::Ready(host) => return Ok(host),
                State::Invalid => return Err(RpcError::new("forbidden", "bridge spawn failed or expired")),
                State::Pending => { if state.changed().await.is_err() { return Err(RpcError::new("forbidden", "bridge token expired")); } }
            }
        }
    };
    let host = tokio::select! {
        _ = peer.closed() => return Err(provider::indeterminate("runtime connection closed while waiting for host")),
        result = tokio::time::timeout(Duration::from_secs(5), wait) => result.map_err(|_| RpcError::new("forbidden", "host not established within pending-token wait"))??,
    };
    if !core.lock().unwrap().has_resource_identity(&host) { return Err(RpcError::new("forbidden", "runtime host was removed")); }
    Ok(Claim { host, resuming: false })
}

#[cfg(test)]
#[test]
fn staged_token_snapshots_share_immutable_records_without_publishing_rotations(){
    let mut original=Tokens::open(None).unwrap();
    Arc::make_mut(&mut original.resumes).insert("presented".into(),Resume{host:"r1".into(),provider:"fixture".into(),instance:"instance".into()});
    let mut staged=original.staged_copy();let checkpoint=staged.clone();
    assert!(Arc::ptr_eq(&original.resumes,&staged.resumes));assert!(Arc::ptr_eq(&staged.resumes,&checkpoint.resumes));
    let claim=Claim{host:"r1".into(),resuming:true};let next=staged.rotate("presented",&claim,"fixture","instance").unwrap();
    assert!(!original.resumes.contains_key(&next));assert!(!checkpoint.resumes.contains_key(&next));
    staged.persist_staged().unwrap();original.adopt(staged);assert!(original.resumes.contains_key(&next));
}

#[cfg(test)] mod contention_profile {
    use super::*;
    #[test] #[ignore="private credential rotation profile"]
    fn rotation_400_hosts() {
        let root=tempfile::tempdir().unwrap();let mut tokens=Tokens::open(Some(root.path().join("tokens.json"))).unwrap();
        for i in 0..400 {for j in 0..2 {Arc::make_mut(&mut tokens.resumes).insert(format!("{i}-{j}"),Resume {host:format!("r{i}"),provider:format!("p{i}"),instance:"instance".into()});}}
        let mut token="0-1".to_string();let mut times=Vec::new();
        for _ in 0..100 {let t=std::time::Instant::now();token=tokens.rotate(&token,&Claim {host:"r0".into(),resuming:true},"p0","instance").unwrap();times.push(t.elapsed().as_secs_f64()*1000.);}
        times.sort_by(f64::total_cmp);eprintln!("credential400 p50_ms={} p99_ms={} max_ms={}",times[50],times[98],times[99]);
    }
}
