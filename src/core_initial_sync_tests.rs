//! Synchronous/native pending-recovery controls; no backend command or runtime.
use super::*;

fn fixture() -> (Core, tempfile::TempDir) {
    let root = tempfile::tempdir().unwrap();
    let mut c = Core::new(Store::in_memory(), Some(root.path().into()), root.path().join("s"), false).unwrap();
    let (tx, _) = mpsc::unbounded_channel();
    c.install_adapter(AdapterHandle { name: "fixture".into(), session: None, context: None,
        capabilities: json!({}), cmds: tx }, true).unwrap();
    register(&mut c, 1);
    (c, root)
}
fn register(c: &mut Core, connection: u64) {
    c.on_adapter_event("fixture", AdapterEvent::Registered(provider::ProviderInfo {
        connection, instance: "instance".into(), role: "backend".into(),
        software: json!({"name":"fixture","version":"1"}),
    }));
}
fn facts(reference: &str) -> ResourceFacts {
    serde_json::from_value(json!({"backend_ref":reference,"incarnation":"birth","kind":"terminal","state":"live"})).unwrap()
}
fn fail_once(c: &mut Core) {
    let fired = std::sync::atomic::AtomicBool::new(false);
    c.identities.set_writer(Arc::new(move |path, bytes| {
        if !fired.swap(true, std::sync::atomic::Ordering::SeqCst) {
            return Err(std::io::Error::other("first final IO").into());
        }
        crate::store::write_atomic(path, bytes)
    }));
}
#[test]
fn relay170_legacy_first_final_failure_recovers_complete_inventory() {
    for prefix in [false, true] {
        let (mut c, _root) = fixture();
        let mut all = vec![facts("first"), facts("second")];
        if prefix { c.upsert_resources("fixture", vec![facts("prefix")], false).unwrap(); all.push(facts("prefix")); }
        fail_once(&mut c);
        assert_eq!(c.upsert_resources("fixture", all, true).unwrap_err().kind(), "io");
        assert!(!c.providers["fixture"].synced);
        c.recover_pending_identities();
        assert!(c.providers["fixture"].synced, "prefix={prefix}: retry must complete the adopted first inventory");
        assert_eq!(c.resources.len(), if prefix { 3 } else { 2 });
        assert!(c.resources.values().all(|r| r.available && r.provider_generation == c.providers["fixture"].generation));
        assert!(c.pending_facts.values().all(|rows| rows.is_empty()));
    }
}
#[test]
fn relay170_legacy_failed_empty_final_keeps_the_removal_work() {
    let (mut c, _root) = fixture();
    let old = c.upsert_resources("fixture", vec![facts("old")], true).unwrap()[0].clone();
    register(&mut c, 2);
    fail_once(&mut c);
    assert_eq!(c.upsert_resources("fixture", vec![], true).unwrap_err().kind(), "io");
    c.recover_pending_identities();
    assert!(c.providers["fixture"].synced);
    assert!(!c.has_resource_identity(&old));
    assert!(c.resources.is_empty());
}
#[test]
fn relay170_legacy_prefix_and_failed_retry_never_publish_ready() {
    let (mut c, _root) = fixture();
    c.identities.set_writer(Arc::new(|_, _| Err(std::io::Error::other("still broken").into())));
    assert!(c.upsert_resources("fixture", vec![facts("prefix")], false).is_err());
    c.recover_pending_identities();
    assert!(!c.providers["fixture"].synced);
    assert!(c.upsert_resources("fixture", vec![facts("prefix"), facts("last")], true).is_err());
    c.recover_pending_identities();
    assert!(!c.providers["fixture"].synced);
    assert!(c.resources.is_empty());
    assert_eq!(c.pending_facts["fixture"].len(), 2);
}
#[test]
fn relay170_legacy_same_instance_new_generation_cannot_inherit_final() {
    let (mut c, _root) = fixture();
    fail_once(&mut c);
    assert!(c.upsert_resources("fixture", vec![facts("old-pending")], true).is_err());
    let old_generation = c.providers["fixture"].generation;
    register(&mut c, 2);
    c.recover_pending_identities();
    assert!(c.providers["fixture"].generation > old_generation);
    assert!(!c.providers["fixture"].synced);
    assert!(c.resources.is_empty());
}
