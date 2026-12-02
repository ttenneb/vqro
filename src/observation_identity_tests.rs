use super::*;
fn identity() -> Identity {
    Identity {
        provider: "backend".into(),
        instance: "instance".into(),
        reference: "pane".into(),
        incarnation: String::new(),
    }
}
fn binding() -> crate::observation::Binding {
    crate::observation::Binding {
        token: format!("obs1-{}", "a".repeat(64)),
        context_id: format!("ctx1-{}", "b".repeat(64)),
        terminal_incarnation: format!("term1-{}", "c".repeat(64)),
    }
}
#[test]
fn observation_binding_uses_identity_atomic_adoption_and_private_mode() {
    for renamed in [false, true] {
        let root = tempfile::tempdir().unwrap();
        let path = root.path().join("identities");
        let mut map = IdentityMap::open(Some(path.clone())).unwrap();
        let identity = identity();
        let id = map.identify(identity.clone()).unwrap().id;
        map.set_writer(std::sync::Arc::new(move |path, bytes| {
            if renamed {
                crate::store::write_atomic(path, bytes)?;
            }
            let mut error: crate::store::AtomicWriteError =
                std::io::Error::other("injected observation bind fault").into();
            error.renamed = renamed;
            Err(error)
        }));
        let credential = binding();
        let token = credential.token.clone();
        let error = map
            .bind_observation(&id, &identity, credential)
            .unwrap_err();
        assert_eq!(
            error.kind(),
            if renamed {
                "durability_unconfirmed"
            } else {
                "io"
            }
        );
        assert_eq!(map.observation_for_token(&token).is_some(), renamed);
        let reopened = IdentityMap::open(Some(path.clone())).unwrap();
        assert_eq!(reopened.observation_for_token(&token).is_some(), renamed);
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            assert_eq!(
                std::fs::metadata(path).unwrap().permissions().mode() & 0o777,
                0o600
            );
        }
    }
}
#[test]
fn durable_cached_identity_hint_contains_no_old_observation_binding() {
    let root = tempfile::tempdir().unwrap();
    let path = root.path().join("identities");
    let mut map = IdentityMap::open(Some(path.clone())).unwrap();
    let identity = identity();
    let id = map.identify(identity.clone()).unwrap().id;
    let credential = binding();
    let token = credential.token.clone();
    map.bind_observation(&id, &identity, credential).unwrap();
    map.forget_cached(&identity).unwrap();
    let mut recovered = IdentityMap::open(Some(path)).unwrap();
    assert_eq!(recovered.identify(identity).unwrap().id, id);
    assert!(recovered.observation_for_token(&token).is_none());
}
#[test]
fn malformed_private_binding_errors_do_not_echo_proof() {
    let root = tempfile::tempdir().unwrap();
    let path = root.path().join("identities");
    let mut map = IdentityMap::open(Some(path.clone())).unwrap();
    let identity = identity();
    let id = map.identify(identity.clone()).unwrap().id;
    let credential = binding();
    let token = credential.token.clone();
    map.bind_observation(&id, &identity, credential).unwrap();
    let mut saved: serde_json::Value =
        serde_json::from_slice(&std::fs::read(&path).unwrap()).unwrap();
    saved["ids"][&id]["observation"] = serde_json::json!(token);
    crate::store::write_atomic(&path, &serde_json::to_vec(&saved).unwrap()).unwrap();
    let error = IdentityMap::open(Some(path))
        .err()
        .expect("malformed binding rejected");
    assert!(!error.to_string().contains(&token));
}
