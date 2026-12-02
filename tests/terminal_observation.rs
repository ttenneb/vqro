//! Pane provenance only: no runtime/root inference or registration authority.
#![cfg(unix)]
use serde_json::{json, Value};
use vqro::{
    client,
    rpc::{Incoming, Peer},
    server::{self, Backend},
};

async fn backend(
    socket: &std::path::Path,
    instance: &str,
) -> (Peer, vqro::rpc::IncomingReceiver, Value) {
    let (peer, incoming, _) = client::connect(socket, "observation-backend")
        .await
        .unwrap();
    let generation=peer.call("provider.register",json!({"name":"observed-backend","instance":instance,"role":"backend",
        "software":{"name":"fixture","version":"1"},"provider_version":"1","capabilities":{"terminal.spawn":{"env":true}}})).await.unwrap()["generation"].clone();
    peer.call(
        "provider.sync",
        json!({"generation":generation,"resources":[],"final":true}),
    )
    .await
    .unwrap();
    (peer, incoming, generation)
}

#[tokio::test]
async fn explicit_spawn_context_proves_only_recorded_pane_and_has_no_other_authority() {
    let root = tempfile::Builder::new()
        .prefix("obs")
        .tempdir_in("/tmp")
        .unwrap();
    let socket = root.path().join("s");
    let core = server::start(
        socket.clone(),
        root.path().join("st"),
        false,
        Backend::Fake,
        None,
    )
    .unwrap();
    let (native, mut requests, _) = backend(&socket, "stable").await;
    let (control, _, hello) = client::connect(&socket, "control").await.unwrap();
    let task = tokio::spawn({
        let control = control.clone();
        async move {
            control
                .call(
                    "resource.spawn",
                    json!({"provider":"observed-backend","observation":true}),
                )
                .await
        }
    });
    let Some(Incoming::Request { id, params, .. }) = requests.recv().await else {
        panic!("spawn request")
    };
    let proof = params["args"]["env"]["VQRO_OBSERVATION_CONTEXT"]
        .as_str()
        .map(String::from);
    native.respond(id,Ok(json!({"outcome":"observed","data":{"facts":{"ref":"terminal","incarnation":"birth","kind":"terminal","state":"live"}}})));
    let resource = task.await.unwrap().unwrap()["resource"]["id"].clone();
    assert!(
        proof.is_some(),
        "explicit observation spawn must reserve a purpose-separated credential"
    );
    let proof = proof.unwrap();
    for key in [
        "identity",
        "extension",
        "extension_token",
        "host_context",
        "token",
        "bridge_token",
        "resume_token",
        "invocation",
        "on_behalf_of",
    ] {
        let mut mixed = json!({"observation_context":proof});
        mixed[key] = json!("other-proof");
        assert!(
            client::connect_with(&socket, mixed).await.is_err(),
            "mixed proof {key} rejected"
        );
    }
    let (reporter, _, verified) = client::connect_with(
        &socket,
        json!({"client":"observer","observation_context":proof}),
    )
    .await
    .unwrap();
    assert_eq!(verified["observation"]["verified"], true);
    assert_eq!(verified["observation"]["resource"], resource);
    assert!(hello["provides"]
        .as_array()
        .unwrap()
        .contains(&json!("ability/vqro.terminal-observation@1")));
    let receipt=reporter.call("terminal.observe",json!({"v":1,"stream":"fixture","packet_id":"one","payload":{"resource":"forged-pane","event":"start"}})).await.unwrap();
    assert_eq!(receipt["outcome"], "observed");
    let event = core
        .lock()
        .unwrap()
        .events_since(0)
        .unwrap()
        .into_iter()
        .find(|e| e["type"] == "terminal.observation")
        .unwrap();
    assert_eq!(event["data"]["resource"], resource);
    assert_eq!(event["data"]["provider"], "observed-backend");
    assert!(event["data"]["terminal_incarnation"]
        .as_str()
        .unwrap()
        .starts_with("term1-"));
    assert_eq!(event["seq"], receipt["seq"]);
    assert_eq!(event["data"]["epoch"], event["epoch"]);
    assert_eq!(event["data"]["seq"], event["seq"]);
    assert!(
        !event.to_string().contains(&proof),
        "proof must never be published"
    );
    for method in [
        "workspace.snapshot",
        "workspace.apply",
        "workspace.revert",
        "operational.register",
        "operational.apply",
        "command.invoke",
        "command.register",
        "resource.spawn",
        "resource.invoke",
        "resource.attach",
        "provider.register",
        "events.subscribe",
        "stream.input",
        "stream.resize",
        "stream.close",
        "view.publish",
        "core.shutdown",
    ] {
        assert_eq!(
            reporter.call(method, json!({})).await.unwrap_err().kind(),
            "forbidden",
            "restricted method {method}"
        );
    }
    assert!(reporter
        .call("hello", json!({"client":"drop-context"}))
        .await
        .is_err());
    assert!(control
        .call(
            "terminal.observe",
            json!({"v":1,"stream":"raw","packet_id":"x","payload":{}})
        )
        .await
        .is_err());
    server::shutdown(&core).await;
    native.close();
    reporter.close();
    control.close();
}

#[tokio::test]
async fn old_or_forged_context_is_not_positive_hello_and_cannot_downgrade() {
    let root = tempfile::Builder::new()
        .prefix("obs")
        .tempdir_in("/tmp")
        .unwrap();
    let socket = root.path().join("s");
    let core = server::start(
        socket.clone(),
        root.path().join("st"),
        false,
        Backend::Fake,
        None,
    )
    .unwrap();
    let stream = vqro::transport::connect(&socket).await.unwrap();
    let (r, w) = tokio::io::split(stream);
    let (peer, _) = Peer::spawn(r, w);
    let result = peer
        .call(
            "hello",
            json!({"observation_context":"obs1-forged","identity":{"kind":"owner"}}),
        )
        .await;
    assert!(
        result.is_err(),
        "observation proof must not be ignored or combined with owner identity"
    );
    assert_eq!(
        peer.call(
            "workspace.apply",
            json!({"ops":[{"op":"set","key":"doc/forged","value":true}]})
        )
        .await
        .unwrap_err()
        .kind(),
        "forbidden"
    );
    server::shutdown(&core).await;
    peer.close();
}
