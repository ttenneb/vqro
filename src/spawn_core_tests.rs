use super::*;
fn fixture() -> Core {
    fixture_at(None)
}
fn fixture_at(state: Option<PathBuf>) -> Core {
    let mut c = Core::new(Store::in_memory(), state, PathBuf::from("unused"), false).unwrap();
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
fn first_admission_failure_then_gone_denies_late_creation(recover: bool) {
    let root = tempfile::tempdir().unwrap();
    let shared = Arc::new(Mutex::new(fixture_at(Some(root.path().into()))));
    shared
        .lock()
        .unwrap()
        .upsert_resources("backend", vec![], true)
        .unwrap();
    let mut reservation = crate::observation::Reservation::new(&shared).unwrap();
    let token = reservation.token.clone();
    let lease = shared.lock().unwrap().creations.capture("backend").unwrap();
    let before;
    {
        let mut c = shared.lock().unwrap();
        let route = c.provider_route(Some("backend"), "terminal.spawn").unwrap();
        c.set_identity_writer(Arc::new(|_, _| {
            Err(std::io::Error::other("first admission pre-rename fault").into())
        }));
        assert!(c.upsert_resource("backend", fact("A")).is_err());
        assert!(c.resources.is_empty());
        assert_eq!(c.pending_facts["backend"].len(), 1);
        assert!(c.upsert_resources("backend", vec![], true).is_err());
        assert!(c.pending_facts["backend"].is_empty());
        assert!(
            route.valid(),
            "identity IO does not supply a provider-generation fence"
        );
        c.set_identity_writer(Arc::new(crate::store::write_atomic));
        if recover {
            c.upsert_resources("backend", vec![fact("A")], true)
                .unwrap();
        }
        before = c.resources.keys().cloned().collect::<Vec<_>>();
        let late = c
            .record_spawn("backend", fact("A"), None, false, &lease)
            .and_then(|id| {
                reservation.bind_locked(&mut c, &id)?;
                Ok(id)
            });
        assert!(
            late.is_err(),
            "first-admission disappearance must deny late A, including recovery"
        );
        assert_eq!(
            c.resources.keys().cloned().collect::<Vec<_>>(),
            before,
            "late ACK never recreates an identity"
        );
        assert!(
            c.observation_identity_for_token(&token).is_none(),
            "obsolete proof never binds"
        );
    }
    drop(reservation);
}
#[test]
fn unadopted_pending_a_disappears_before_late_ack() {
    first_admission_failure_then_gone_denies_late_creation(false);
}
#[test]
fn unadopted_pending_a_recovery_cannot_clear_disappearance() {
    first_admission_failure_then_gone_denies_late_creation(true);
}
#[test]
fn fresh_creation_after_unadopted_gone_window_may_bind() {
    let root = tempfile::tempdir().unwrap();
    let mut c = fixture_at(Some(root.path().into()));
    c.upsert_resources("backend", vec![], true).unwrap();
    c.set_identity_writer(Arc::new(|_, _| {
        Err(std::io::Error::other("first admission pre-rename fault").into())
    }));
    assert!(c.upsert_resource("backend", fact("A")).is_err());
    assert!(c.upsert_resources("backend", vec![], true).is_err());
    c.set_identity_writer(Arc::new(crate::store::write_atomic));
    let shared = Arc::new(Mutex::new(c));
    let mut reservation = crate::observation::Reservation::new(&shared).unwrap();
    let token = reservation.token.clone();
    {
        let mut c = shared.lock().unwrap();
        let fresh = c.creations.capture("backend").unwrap();
        let id = c
            .record_spawn("backend", fact("new"), None, false, &fresh)
            .unwrap();
        reservation.bind_locked(&mut c, &id).unwrap();
        assert!(
            c.observation_identity_for_token(&token).is_some(),
            "fresh dispatch gets its own valid binding"
        );
    }
}
#[test]
fn disappearance_fences_core_creation_before_failed_retirement_write() {
    let root = tempfile::tempdir().unwrap();
    let mut c = fixture_at(Some(root.path().into()));
    let lease = c.creations.capture("backend").unwrap();
    c.upsert_resource("backend", fact("A")).unwrap();
    c.set_identity_writer(Arc::new(|_, _| {
        Err(std::io::Error::other("pre-rename disappearance fault").into())
    }));
    assert!(c.upsert_resources("backend", vec![], true).is_err());
    c.set_identity_writer(Arc::new(crate::store::write_atomic));
    c.upsert_resources("backend", vec![fact("A")], true)
        .unwrap();
    assert!(
        c.record_spawn("backend", fact("A"), None, false, &lease)
            .is_err(),
        "known disappearance survives A recovery and late A ACK"
    );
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
