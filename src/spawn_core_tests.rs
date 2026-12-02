use super::*;
fn fixture() -> Core {
    let mut c = Core::new(Store::in_memory(), None, PathBuf::from("unused"), false).unwrap();
    let (tx, _rx) = mpsc::unbounded_channel();
    c.install_provider(
        AdapterHandle {
            name: "backend".into(),
            session: None,
            context: None,
            capabilities: json!({"terminal.spawn":{"env":true}}),
            cmds: tx,
        },
        false,
        false,
    )
    .unwrap();
    c.on_adapter_event(
        "backend",
        AdapterEvent::Registered(crate::provider::ProviderInfo {
            connection: 1,
            instance: "instance".into(),
            role: "backend".into(),
            software: json!({"name":"fixture","version":"1"}),
        }),
    );
    c
}
fn fact(inc: &str) -> ResourceFacts {
    serde_json::from_value(
        json!({"backend_ref":"pane","incarnation":inc,"kind":"terminal","state":"live"}),
    )
    .unwrap()
}
#[test]
fn core_creation_snapshot_cannot_reinstate_replacement_or_retirement() {
    for gone in [false, true] {
        let mut c = fixture();
        let lease = c.creations.capture("backend").unwrap();
        c.upsert_resource("backend", fact("A")).unwrap();
        if gone {
            c.on_adapter_event(
                "backend",
                AdapterEvent::Removed {
                    reference: "pane".into(),
                    incarnation: "A".into(),
                    reason: json!({"reason":"closed"}),
                },
            );
        } else {
            c.upsert_resource("backend", fact("B")).unwrap();
        }
        assert!(
            c.record_spawn("backend", fact("A"), None, false, &lease)
                .is_err()
        );
        assert!(if gone {
            c.resources.is_empty()
        } else {
            c.resources.values().all(|r| r.facts.incarnation == "B")
        });
    }
}
#[test]
fn core_fresh_creation_after_previous_known_life_is_allowed() {
    let mut c = fixture();
    c.upsert_resource("backend", fact("previous")).unwrap();
    let lease = c.creations.capture("backend").unwrap();
    let id = c
        .record_spawn("backend", fact("new"), None, false, &lease)
        .unwrap();
    assert_eq!(c.resources[&id].facts.incarnation, "new");
}
