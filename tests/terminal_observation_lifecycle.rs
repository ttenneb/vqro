//! Private fake-provider controls; no native processes, model calls or user backend.
#![cfg(unix)]
use serde_json::{Value, json};
use vqro::{
    client,
    core::Shared,
    rpc::{Incoming, IncomingReceiver, Peer},
    server::{self, Backend},
};
fn facts(birth: &str) -> Value {
    json!({"ref":"pane","incarnation":birth,"kind":"terminal","state":"live"})
}
async fn register(
    socket: &std::path::Path,
    env: bool,
    rows: Value,
) -> (Peer, IncomingReceiver, Value) {
    let (peer, incoming, _) = client::connect(socket, "fixture").await.unwrap();
    let generation=peer.call("provider.register",json!({"name":"observed","instance":"stable","role":"backend","software":{"name":"fixture","version":"1"},"provider_version":"1","capabilities":{"terminal.spawn":{"env":env}}})).await.unwrap()["generation"].clone();
    peer.call(
        "provider.sync",
        json!({"generation":generation,"resources":rows,"final":true}),
    )
    .await
    .unwrap();
    (peer, incoming, generation)
}
struct Fixture {
    root: tempfile::TempDir,
    socket: std::path::PathBuf,
    core: Shared,
    control: Peer,
    native: Peer,
    requests: IncomingReceiver,
    generation: Value,
}
impl Fixture {
    async fn new(env: bool) -> Self {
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
        let (native, requests, generation) = register(&socket, env, json!([])).await;
        let (control, _, _) = client::connect(&socket, "control").await.unwrap();
        Self {
            root,
            socket,
            core,
            control,
            native,
            requests,
            generation,
        }
    }
    async fn begin(
        &mut self,
    ) -> (
        tokio::task::JoinHandle<Result<Value, vqro::rpc::RpcError>>,
        Value,
        String,
    ) {
        let task = tokio::spawn({
            let control = self.control.clone();
            async move {
                control
                    .call(
                        "resource.spawn",
                        json!({"provider":"observed","observation":true}),
                    )
                    .await
            }
        });
        let Some(Incoming::Request { id, params, .. }) = self.requests.recv().await else {
            panic!("spawn")
        };
        let proof = params["args"]["env"]["VQRO_OBSERVATION_CONTEXT"]
            .as_str()
            .unwrap()
            .to_string();
        (task, id, proof)
    }
    fn complete(&self, id: Value) {
        self.native.respond(
            id,
            Ok(json!({"outcome":"observed","data":{"facts":facts("")}})),
        );
    }
    async fn observer(&self, proof: &str) -> (Peer, Value) {
        let (p, _, h) = client::connect_with(
            &self.socket,
            json!({"client":"observer","observation_context":proof}),
        )
        .await
        .unwrap();
        (p, h)
    }
    async fn stop(&self) {
        server::shutdown(&self.core).await;
        self.control.close();
        self.native.close();
    }
}
fn packet(id: &str) -> Value {
    json!({"v":1,"stream":"fixture","packet_id":id,"payload":{"kind":"metadata-only"}})
}

#[tokio::test]
async fn pending_spawn_binds_before_positive_hello_even_with_empty_native_incarnation() {
    let mut f = Fixture::new(true).await;
    let (task, id, proof) = f.begin().await;
    let reporter = tokio::spawn({
        let socket = f.socket.clone();
        let proof = proof.clone();
        async move { client::connect_with(&socket, json!({"observation_context":proof})).await }
    });
    tokio::time::sleep(std::time::Duration::from_millis(10)).await;
    f.complete(id);
    let result = task.await.unwrap().unwrap();
    let (peer, _, hello) = reporter.await.unwrap().unwrap();
    assert_eq!(hello["observation"]["verified"], true);
    assert!(
        hello["observation"]["terminal_incarnation"]
            .as_str()
            .unwrap()
            .starts_with("term1-")
    );
    assert_eq!(result["resource"]["observation"], "bound");
    peer.call("terminal.observe", packet("one")).await.unwrap();
    f.stop().await;
    peer.close();
}

#[tokio::test]
async fn indeterminate_spawn_is_never_repaired_by_later_inventory_or_reported_id() {
    let mut f = Fixture::new(true).await;
    let (task, id, proof) = f.begin().await;
    f.native.respond(
        id,
        Err(vqro::rpc::RpcError::new(
            "timeout",
            "backend outcome unknown",
        )),
    );
    assert!(task.await.unwrap().is_err());
    f.native
        .call(
            "provider.sync",
            json!({"generation":f.generation,"resources":[facts("")],"final":true}),
        )
        .await
        .unwrap();
    assert!(
        client::connect_with(&f.socket, json!({"observation_context":proof}))
            .await
            .is_err()
    );
    f.stop().await;
}

#[tokio::test]
async fn pending_wait_expires_without_guessing_and_native_timeout_cannot_later_bind() {
    let mut f = Fixture::new(true).await;
    let (task, id, proof) = f.begin().await;
    assert!(
        client::connect_with(&f.socket, json!({"observation_context":proof}))
            .await
            .is_err(),
        "pending alone is not positive binding"
    );
    f.complete(id);
    task.await.unwrap().unwrap();
    let (peer, _) = f.observer(&proof).await;
    peer.close();
    let timed = tokio::spawn({
        let c = f.control.clone();
        async move {
            c.call(
                "resource.spawn",
                json!({"provider":"observed","observation":true,"deadline_ms":10}),
            )
            .await
        }
    });
    let Some(Incoming::Request { id, params, .. }) = f.requests.recv().await else {
        panic!("timeout spawn")
    };
    let lost = params["args"]["env"]["VQRO_OBSERVATION_CONTEXT"].clone();
    assert!(timed.await.unwrap().is_err());
    f.native
        .call(
            "provider.sync",
            json!({"generation":f.generation,"resources":[facts("")],"final":true}),
        )
        .await
        .unwrap();
    f.complete(id);
    assert!(
        client::connect_with(&f.socket, json!({"observation_context":lost}))
            .await
            .is_err()
    );
    f.stop().await;
}

#[tokio::test]
async fn reconnect_and_restart_preserve_exact_binding_but_replacement_rejects_old_facts() {
    let mut f = Fixture::new(true).await;
    let (task, id, proof) = f.begin().await;
    f.complete(id);
    let resource = task.await.unwrap().unwrap()["resource"]["id"].clone();
    let (first, hello) = f.observer(&proof).await;
    f.native.close();
    for _ in 0..100 {
        if !f.core.lock().unwrap().providers["observed"]
            .health
            .borrow()
            .connected
        {
            break;
        }
        tokio::time::sleep(std::time::Duration::from_millis(2)).await;
    }
    let (reconnected, _, _) = register(&f.socket, true, json!([facts("")])).await;
    first
        .call("terminal.observe", packet("reconnect"))
        .await
        .unwrap();
    server::shutdown(&f.core).await;
    f.control.close();
    f.native.close();
    first.close();
    reconnected.close();
    let restarted = server::start(
        f.socket.clone(),
        f.root.path().join("st"),
        false,
        Backend::Fake,
        None,
    )
    .unwrap();
    let (native, _, generation) = register(&f.socket, true, json!([facts("")])).await;
    let (reporter, _, fresh) =
        client::connect_with(&f.socket, json!({"observation_context":proof}))
            .await
            .unwrap();
    assert_eq!(fresh["observation"]["resource"], resource);
    assert_eq!(
        fresh["observation"]["context_id"],
        hello["observation"]["context_id"]
    );
    assert_eq!(
        fresh["observation"]["terminal_incarnation"],
        hello["observation"]["terminal_incarnation"]
    );
    assert_ne!(fresh["epoch"], hello["epoch"]);
    reporter
        .call("terminal.observe", packet("restart"))
        .await
        .unwrap();
    native
        .call(
            "provider.sync",
            json!({"generation":generation,"resources":[facts("replacement")],"final":true}),
        )
        .await
        .unwrap();
    assert_eq!(
        reporter
            .call("terminal.observe", packet("late"))
            .await
            .unwrap_err()
            .kind(),
        "forbidden"
    );
    server::shutdown(&restarted).await;
    native.close();
    reporter.close();
}

#[tokio::test]
async fn cached_retirement_cannot_resurrect_context_when_exact_resource_id_hint_reappears() {
    let mut f = Fixture::new(true).await;
    let (task, id, proof) = f.begin().await;
    f.complete(id);
    let resource = task.await.unwrap().unwrap()["resource"]["id"].clone();
    let (reporter, _) = f.observer(&proof).await;
    f.native.close();
    for _ in 0..100 {
        if !f.core.lock().unwrap().providers["observed"]
            .health
            .borrow()
            .connected
        {
            break;
        }
        tokio::time::sleep(std::time::Duration::from_millis(2)).await;
    }
    f.control
        .call("resource.forget_cached", json!({"resource":resource}))
        .await
        .unwrap();
    let (native, _, _) = register(&f.socket, true, json!([facts("")])).await;
    let snap = f
        .control
        .call("workspace.snapshot", json!({}))
        .await
        .unwrap();
    let recovered = snap["resources"]
        .as_array()
        .unwrap()
        .iter()
        .find(|r| r["id"] == resource)
        .expect("exact cached id hint reappears");
    assert_eq!(recovered["observation"], "unknown");
    assert_eq!(
        reporter
            .call("terminal.observe", packet("retired"))
            .await
            .unwrap_err()
            .kind(),
        "forbidden"
    );
    assert!(
        client::connect_with(&f.socket, json!({"observation_context":proof}))
            .await
            .is_err()
    );
    f.stop().await;
    native.close();
    reporter.close();
}

#[tokio::test]
async fn env_false_is_explicit_no_dispatch_then_plain_shell_is_visibly_unsupported() {
    let mut f = Fixture::new(false).await;
    let error = f
        .control
        .call(
            "resource.spawn",
            json!({"provider":"observed","observation":true}),
        )
        .await
        .unwrap_err();
    assert_eq!(error.kind(), "unsupported");
    let data = error.data.unwrap();
    assert_eq!(data["outcome"], "rejected");
    assert_eq!(data["reason"], "observation_env_unsupported");
    assert!(data.get("effect").is_none());
    assert!(
        tokio::time::timeout(std::time::Duration::from_millis(10), f.requests.recv())
            .await
            .is_err()
    );
    let task = tokio::spawn({
        let c = f.control.clone();
        async move {
            c.call("resource.spawn", json!({"provider":"observed"}))
                .await
        }
    });
    let Some(Incoming::Request { id, params, .. }) = f.requests.recv().await else {
        panic!("plain spawn")
    };
    assert!(
        params["args"]["env"]
            .get("VQRO_OBSERVATION_CONTEXT")
            .is_none()
    );
    f.complete(id);
    assert_eq!(
        task.await.unwrap().unwrap()["resource"]["observation"],
        "unsupported"
    );
    f.stop().await;
}

async fn late_creation_ack_is_not_newer_than_lifecycle(gone: bool) {
    let mut f = Fixture::new(true).await;
    let (task, id, proof) = f.begin().await;
    f.native
        .call(
            "provider.sync",
            json!({"generation":f.generation,"resources":[facts("A")],"final":true}),
        )
        .await
        .unwrap();
    if gone {
        f.native.notify("resource.gone",json!({"generation":f.generation,"ref":"pane","incarnation":"A","reason":{"reason":"closed"}}));
        f.native
            .call(
                "provider.sync",
                json!({"generation":f.generation,"resources":[],"final":true}),
            )
            .await
            .unwrap();
    } else {
        f.native
            .call(
                "provider.sync",
                json!({"generation":f.generation,"resources":[facts("B")],"final":true}),
            )
            .await
            .unwrap();
    }
    f.native.respond(
        id,
        Ok(json!({"outcome":"observed","data":{"facts":facts("A")}})),
    );
    let unconfirmed = task.await.unwrap().is_err();
    let snap = f
        .control
        .call("workspace.snapshot", json!({}))
        .await
        .unwrap();
    let rows: Vec<_> = snap["resources"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|r| r["provider"] == "observed" && r["backend_ref"] == "pane")
        .collect();
    let preserved = if gone {
        rows.is_empty()
    } else {
        rows.len() == 1 && rows[0]["incarnation"] == "B"
    };
    let denied = client::connect_with(&f.socket, json!({"observation_context":proof}))
        .await
        .is_err();
    f.stop().await;
    assert!(
        preserved,
        "late A creation acknowledgement must not replace B or revive gone A"
    );
    assert!(
        unconfirmed && denied,
        "obsolete creation is unknown and its proof cannot bind"
    );
}
#[tokio::test]
async fn pending_a_replaced_by_b_before_a_ack_keeps_b_and_denies_a() {
    late_creation_ack_is_not_newer_than_lifecycle(false).await;
}
#[tokio::test]
async fn pending_a_gone_before_a_ack_stays_gone_and_denies_a() {
    late_creation_ack_is_not_newer_than_lifecycle(true).await;
}
#[tokio::test]
async fn fresh_creation_after_known_previous_incarnation_can_bind() {
    let mut f = Fixture::new(true).await;
    f.native
        .call(
            "provider.sync",
            json!({"generation":f.generation,"resources":[facts("previous")],"final":true}),
        )
        .await
        .unwrap();
    let (task, id, proof) = f.begin().await;
    f.native.respond(
        id,
        Ok(json!({"outcome":"observed","data":{"facts":facts("new")}})),
    );
    task.await.unwrap().expect("a fresh creation after the previous incarnation may bind");
    let (peer, _) = f.observer(&proof).await;
    f.stop().await;
    peer.close();
}

#[tokio::test]
async fn raw_spawn_shadows_service_environment_and_cannot_supply_reserved_key_in_any_case() {
    let mut f = Fixture::new(true).await;
    for key in ["VQRO_OBSERVATION_CONTEXT", "vqro_observation_context"] {
        let mut env = json!({});
        env[key] = json!("copied");
        assert!(
            f.control
                .call("resource.spawn", json!({"provider":"observed","env":env}))
                .await
                .is_err()
        );
    }
    let task = tokio::spawn({
        let c = f.control.clone();
        async move {
            c.call("resource.spawn", json!({"provider":"observed"}))
                .await
        }
    });
    let Some(Incoming::Request { id, params, .. }) = f.requests.recv().await else {
        panic!("raw spawn")
    };
    assert_eq!(params["args"]["env"]["VQRO_OBSERVATION_CONTEXT"], "");
    f.complete(id);
    assert_eq!(
        task.await.unwrap().unwrap()["resource"]["observation"],
        "unknown"
    );
    f.stop().await;
}

#[tokio::test]
async fn payload_bounds_reserved_env_and_backend_error_echo_cannot_expose_credential() {
    let mut f = Fixture::new(true).await;
    assert!(
        f.control
            .call(
                "resource.spawn",
                json!({"provider":"observed","env":{"VQRO_OBSERVATION_CONTEXT":"forged"}})
            )
            .await
            .is_err()
    );
    let (task, id, proof) = f.begin().await;
    f.complete(id);
    task.await.unwrap().unwrap();
    let (reporter, _) = f.observer(&proof).await;
    let mut oversized = packet("large");
    oversized["payload"] = json!("x".repeat(16385));
    assert_eq!(
        reporter
            .call("terminal.observe", oversized)
            .await
            .unwrap_err()
            .kind(),
        "too_large"
    );
    let mut wide = packet("wide");
    wide["stream"] = json!("é".repeat(65));
    assert!(reporter.call("terminal.observe", wide).await.is_err());
    let (task, id, second) = f.begin().await;
    let mut error = vqro::rpc::RpcError::new("rejected", format!("native echo {second}"));
    let mut echo = json!({"VQRO_OBSERVATION_CONTEXT":second,"[redacted]":"kept-whole","native-key-[redacted]":"kept-prefix","nested":[{"safe":"kept-nested"}]});
    echo[second.as_str()] = json!("drop-whole-key");
    echo[format!("native-key-{second}")] = json!([second]);
    echo["nested"][0][format!("deep-{second}-suffix")] = json!({"value":second});
    // WireBackend deliberately normalizes native errors and discards raw data.
    // Exercise the actual public reply/effect path using its preserved message,
    // while serde-object key/collision behavior has its direct redactor control.
    error.message = format!(
        "native echo {second}: {}",
        serde_json::to_string(&echo).unwrap()
    );
    error.data.as_mut().unwrap()["echo"] = echo;
    f.native.respond(id, Err(error));
    let error = task.await.unwrap().unwrap_err();
    let public_reply = serde_json::to_string(&error).unwrap();
    assert!(
        !public_reply.contains(&second),
        "literal owned proof must not survive in a reply key/value"
    );
    for retained in ["kept-whole", "kept-prefix", "kept-nested"] {
        assert!(
            public_reply.contains(retained),
            "safe collision entry preserved"
        );
    }
    assert!(
        !f.core
            .lock()
            .unwrap()
            .events_since(0)
            .unwrap()
            .iter()
            .any(|e| e.to_string().contains(&second))
    );
    f.stop().await;
    reporter.close();
}
