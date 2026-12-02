//! A creation reply is a snapshot, not evidence newer than intervening lifecycle facts.
//! Ephemeral, bounded dispatch windows; overflow fails closed, never evicts evidence into yes.
use crate::{provider, rpc::RpcError};
use std::collections::BTreeMap;
use std::sync::{Arc, Mutex, Weak};
const LIVE: usize = 128;
const CHANGES: usize = 256;
const BYTES: usize = 64 * 1024;
#[derive(Default)]
pub(crate) struct Registry {
    live: Vec<Weak<Mutex<State>>>,
}
struct State {
    scope: String,
    changes: BTreeMap<String, Option<String>>,
    bytes: usize,
    unknown: bool,
}
pub(crate) struct Lease(Arc<Mutex<State>>);
impl Registry {
    pub fn capture(&mut self, scope: &str) -> Result<Lease, RpcError> {
        self.live.retain(|entry| entry.strong_count() > 0);
        if self.live.len() >= LIVE {
            return Err(provider::rejected(
                "overloaded",
                "creation lifecycle window limit reached",
            ));
        }
        let state = Arc::new(Mutex::new(State {
            scope: scope.into(),
            changes: BTreeMap::new(),
            bytes: 0,
            unknown: false,
        }));
        self.live.push(Arc::downgrade(&state));
        Ok(Lease(state))
    }
    /// Call only for independent first appearance/replacement or retirement, not same-life metadata.
    pub fn observe(&mut self, scope: &str, reference: &str, incarnation: Option<&str>) {
        self.live.retain(|entry| entry.strong_count() > 0);
        for entry in &self.live {
            if let Some(entry) = entry.upgrade() {
                let mut state = entry.lock().unwrap();
                if state.scope != scope || state.unknown {
                    continue;
                }
                if let Some(previous) = state.changes.get_mut(reference) {
                    if previous.as_deref() != incarnation {
                        *previous = None;
                    } // conflict/retirement is sticky
                    continue;
                }
                let bytes = reference
                    .len()
                    .saturating_add(incarnation.map_or(0, str::len))
                    .saturating_add(64);
                if state.changes.len() >= CHANGES || state.bytes.saturating_add(bytes) > BYTES {
                    state.unknown = true;
                    state.changes.clear();
                    continue;
                }
                state.bytes += bytes;
                state
                    .changes
                    .insert(reference.into(), incarnation.map(String::from));
            }
        }
    }
}
impl Lease {
    pub fn check(&self, scope: &str, reference: &str, incarnation: &str) -> Result<(), RpcError> {
        let state = self.0.lock().unwrap();
        if state.scope != scope
            || state.unknown
            || state
                .changes
                .get(reference)
                .is_some_and(|seen| seen.as_deref() != Some(incarnation))
        {
            return Err(provider::indeterminate(
                "creation acknowledgement crossed lifecycle evidence; not rebound; do not replay",
            ));
        }
        Ok(())
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn evidence_is_sticky_bounded_and_released() {
        let mut registry = Registry::default();
        let old = registry.capture("p").unwrap();
        registry.observe("p", "r", Some("A"));
        assert!(old.check("p", "r", "A").is_ok());
        registry.observe("p", "r", Some("B"));
        registry.observe("p", "r", Some("A"));
        assert!(old.check("p", "r", "A").is_err());
        let fresh = registry.capture("p").unwrap();
        assert!(fresh.check("p", "r", "new").is_ok());
        registry.observe("p", "gone", None);
        assert!(fresh.check("p", "gone", "A").is_err());
        for n in 0..=CHANGES {
            registry.observe("p", &format!("r{n}"), Some("birth"));
        }
        assert!(
            fresh.check("p", "unseen", "birth").is_err(),
            "overflow cannot manufacture fresh evidence"
        );
        drop(old);
        drop(fresh);
        registry.capture("p").unwrap();
        assert_eq!(registry.live.len(), 1);
    }
}
