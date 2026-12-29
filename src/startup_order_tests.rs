//! Private startup-stage controls. No extension/backend, scheduler sleep or live endpoint.
use super::{Backend, start_with_loader};
use crate::{
    client,
    store::{Op, Store},
    transport,
};
use serde_json::json;
use std::{path::PathBuf, time::Duration};

fn fixture() -> (tempfile::TempDir, PathBuf, PathBuf) {
    let root = tempfile::Builder::new()
        .prefix("vbs")
        .tempdir_in("/tmp")
        .unwrap();
    let socket = root.path().join("p");
    let state = root.path().join("st");
    std::fs::create_dir(&state).unwrap();
    (root, socket, state)
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn endpoint_and_state_fence_precede_selected_history_loading() {
    let (_root, socket, state) = fixture();
    let path = state.join("workspace.json");
    let mut seed = Store::open(path.clone()).unwrap();
    let txn = seed
        .apply(
            "fixture",
            None,
            vec![Op::Set {
                key: "doc/kept".into(),
                value: json!("from selected history"),
                expect: None,
            }],
        )
        .unwrap()
        .id;
    drop(seed);
    let document: serde_json::Value =
        serde_json::from_slice(&std::fs::read(&path).unwrap()).unwrap();
    assert!(
        document["history_log"].is_object(),
        "exercise a real selected sidecar"
    );
    let (entered, ready) = tokio::sync::oneshot::channel();
    let (release, gate) = std::sync::mpsc::channel();
    let (endpoint, directory) = (socket.clone(), state.clone());
    let startup = tokio::task::spawn_blocking(move || {
        start_with_loader(
            endpoint,
            directory,
            true,
            Backend::Extensions,
            None,
            Duration::ZERO,
            move |path, lock| {
                entered
                    .send(())
                    .map_err(|_| anyhow::anyhow!("test observer gone"))?;
                gate.recv()?;
                Store::open_with_state_lock(path, lock)
            },
        )
    });
    ready.await.unwrap();
    // This is the real Store loader boundary, before both main and sidecar reads.
    // Raw transport can connect, but no partial Core or RPC dispatcher is published.
    let connected = transport::connect(&socket)
        .await
        .expect("endpoint must already be bound while history loader is held");
    assert!(!startup.is_finished());
    assert!(
        Store::lock_state_within(&path, Duration::ZERO).is_err(),
        "state fence remains owned"
    );
    drop(connected);
    release.send(()).unwrap();
    let core = startup.await.unwrap().unwrap();
    assert_eq!(core.lock().unwrap().store.history(1)[0].id, txn);
    let (peer, _incoming, _) = client::connect(&socket, "startup-order").await.unwrap();
    let snapshot = peer.call("workspace.snapshot", json!({})).await.unwrap();
    assert_eq!(
        snapshot["entries"]["doc/kept"]["value"],
        "from selected history"
    );
    let history = peer
        .call("workspace.history", json!({"limit": 1}))
        .await
        .unwrap();
    assert_eq!(history["txns"][0]["id"], txn);
    super::shutdown(&core).await;
    assert!(!socket.exists());
}

#[tokio::test]
async fn failed_load_retires_the_owned_endpoint_and_releases_the_state_fence() {
    let (_root, socket, state) = fixture();
    let path = state.join("workspace.json");
    let error = start_with_loader(
        socket.clone(),
        state.clone(),
        true,
        Backend::Extensions,
        None,
        Duration::ZERO,
        |_, _| Err(anyhow::anyhow!("injected load refusal")),
    )
    .err()
    .expect("loader must refuse startup");
    assert!(error.to_string().contains("injected load refusal"));
    assert!(
        !socket.exists(),
        "failed initialization must retire its own endpoint"
    );
    drop(
        Store::lock_state_within(&path, Duration::ZERO).expect("failed startup released its fence"),
    );
    let core = super::start(socket.clone(), state, true, Backend::Extensions, None).unwrap();
    let (_peer, _incoming, _) = client::connect(&socket, "after-refusal").await.unwrap();
    super::shutdown(&core).await;
    assert!(!socket.exists());
}

#[tokio::test]
async fn state_lock_refusal_does_not_touch_an_existing_endpoint() {
    use std::os::unix::fs::MetadataExt;
    let (_root, socket, state) = fixture();
    let _store = Store::open_locked(state.join("workspace.json")).unwrap();
    let _listener = transport::Listener::bind(&socket).unwrap();
    let before = std::fs::symlink_metadata(&socket).unwrap();
    let error = start_with_loader(
        socket.clone(),
        state,
        true,
        Backend::Extensions,
        None,
        Duration::ZERO,
        |_, _| panic!("state refusal must precede loading"),
    )
    .err()
    .expect("existing state owner must refuse another startup");
    assert!(error.to_string().contains("workspace state still in use"));
    let after = std::fs::symlink_metadata(&socket).unwrap();
    assert_eq!((before.dev(), before.ino()), (after.dev(), after.ino()));
    drop(
        transport::connect(&socket)
            .await
            .expect("original listener remains reachable"),
    );
}
