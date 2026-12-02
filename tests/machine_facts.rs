use serde_json::json;
use vqro::machine::{Machine, canonical_id, parse_ioreg, parse_registry};

const RAW: &str = "0123456789abcdef0123456789abcdef";

#[test]
fn os_sources_are_strict_canonical_and_private() {
    assert_eq!(canonical_id("linux", &format!("{RAW}\n")), Some(RAW.into()));
    assert_eq!(canonical_id("windows", "01234567-89AB-CDEF-0123-456789ABCDEF"), Some(RAW.into()));
    assert_eq!(canonical_id("macos", "01234567-89ab-cdef-0123-456789abcdef"), Some(RAW.into()));
    for text in ["", "uninitialized", "00000000000000000000000000000000", "bad", "a\nb"] {
        assert!(canonical_id("linux", text).is_none());
    }
    let linux = Machine::from_source("linux", RAW);
    let windows = Machine::from_source("windows", "01234567-89AB-CDEF-0123-456789ABCDEF");
    assert_eq!(linux.os_family, "posix");
    assert_eq!(windows.os_family, "windows");
    assert_ne!(linux.id, windows.id);
    assert!(!serde_json::to_string(&linux).unwrap().contains(RAW));
    assert_eq!(linux.id.as_ref().unwrap().len(), 64);
    assert_eq!(linux, Machine::from_source("linux", &RAW.to_uppercase()));
}

#[test]
fn fixtures_parse_only_the_named_os_property() {
    assert_eq!(parse_ioreg("  | \"IOPlatformUUID\" = \"01234567-89AB-CDEF-0123-456789ABCDEF\"\n"), Some(RAW.into()));
    assert!(parse_ioreg("\"other\" = \"01234567-89AB-CDEF-0123-456789ABCDEF\"").is_none());
    assert_eq!(parse_registry("HKEY_LOCAL_MACHINE\\SOFTWARE\\Microsoft\\Cryptography\r\n    MachineGuid    REG_SZ    01234567-89AB-CDEF-0123-456789ABCDEF\r\n"), Some(RAW.into()));
    assert!(parse_registry("MachineGuid REG_DWORD 01234567-89AB-CDEF-0123-456789ABCDEF").is_none());
}

#[test]
fn unknown_sources_and_missing_native_facts_stay_unknown() {
    assert!(Machine::from_source("linux", "uninitialized").id.is_none());
    assert_eq!(Machine::from_source("mystery", RAW), Machine::default());
    let facts = vqro::provider_wire::parse_facts(json!({"ref":"local-looking", "kind":"terminal", "state":"live", "cwd":"/local", "name":"same-host"})).unwrap();
    assert_eq!(facts.machine, Machine::default());
    let declared = Machine::from_source("linux", RAW);
    let facts = vqro::provider_wire::parse_facts(json!({"ref":"remote-looking", "kind":"terminal", "state":"live", "machine":declared})).unwrap();
    assert_eq!(facts.machine, declared);
}

#[test]
fn declared_machine_facts_and_provider_generations_survive_core_projection() {
    use vqro::adapter::{AdapterEvent, AdapterHandle};
    let mut core = vqro::core::Core::new(vqro::store::Store::in_memory(), None, "unused".into(), false).unwrap();
    core.machine = Machine::from_source("linux", RAW);
    let (tx, _rx) = tokio::sync::mpsc::unbounded_channel();
    core.install_provider(AdapterHandle {name:"backend".into(), session:None, context:None, capabilities:json!({}), cmds:tx}, false, false).unwrap();
    let registration = vqro::provider::ProviderInfo {connection:1, instance:"backend-instance".into(), role:"backend".into(), software:json!({"name":"fixture","version":"1"})};
    core.on_adapter_event("backend", AdapterEvent::Registered(registration.clone()));
    let facts: vqro::adapter::ResourceFacts = serde_json::from_value(json!({
        "backend_ref":"r-local-looking", "kind":"terminal", "state":"live", "machine":core.machine})).unwrap();
    let rid = core.upsert_resource("backend", facts.clone()).unwrap();
    let first = core.resources[&rid].to_json();
    assert_eq!(first["machine"]["id"], core.snapshot()["machine"]["id"]);
    assert_eq!(first["provider_generation"], core.snapshot()["providers"]["backend"]["generation"]);
    core.on_adapter_event("backend", AdapterEvent::Registered(registration));
    assert_ne!(first["provider_generation"], core.snapshot()["providers"]["backend"]["generation"]);
    core.upsert_resource("backend", facts).unwrap();
    assert_eq!(core.resources[&rid].to_json()["provider_generation"], core.snapshot()["providers"]["backend"]["generation"]);
    let different = Machine::from_source("linux", "fedcba9876543210fedcba9876543210");
    assert_ne!(different.id, core.machine.id);
}

#[cfg(unix)]
#[tokio::test]
async fn bounded_nonce_api_cleans_before_positive_publication() {
    let root = tempfile::tempdir().unwrap();
    let files = vqro::shared_files::BoundedFiles::new().unwrap();
    let challenge = files.create(root.path(), "epoch").await.unwrap();
    let path = challenge.path().to_owned();
    let text = std::fs::read_to_string(&path).unwrap();
    assert_eq!(text.len(), 65);
    assert_eq!(challenge.finish(Some(&text), "posix").await.state, "yes");
    assert!(!path.exists());
}

#[test]
fn core_reports_its_own_machine_without_persisting_identity() {
    let core = vqro::core::Core::new(vqro::store::Store::in_memory(), None, "unused".into(), true).unwrap();
    assert!(core.snapshot()["machine"].is_object());
    assert_eq!(core.snapshot()["machine"], serde_json::to_value(&core.machine).unwrap());
}
