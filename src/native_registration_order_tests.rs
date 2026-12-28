//! Deterministic native startup ordering: metadata acceptance and a native reply use
//! different channels. Do not let writer receipt scheduling turn an older inventory
//! into evidence that a later successful creation disappeared.
use super::*;
use crate::adapter::{AdapterCmd, AdapterEvent, AdapterHandle, ResourceFacts};
use std::{sync::Condvar, time::Duration};

struct Gate {
    fail: std::sync::atomic::AtomicBool,
    entered: tokio::sync::Notify,
    released: Mutex<bool>,
    wake: Condvar,
}
impl Gate {
    fn new() -> Arc<Self> {
        Arc::new(Self {
            fail: std::sync::atomic::AtomicBool::new(false),
            entered: tokio::sync::Notify::new(),
            released: Mutex::new(false),
            wake: Condvar::new(),
        })
    }
    fn writer(self: &Arc<Self>) -> crate::store::DurableWriter {
        let gate = self.clone();
        Arc::new(move |path, bytes| {
            gate.entered.notify_one();
            let released = gate.released.lock().unwrap();
            let (released, _) = gate
                .wake
                .wait_timeout_while(released, Duration::from_secs(5), |released| !*released)
                .unwrap();
            assert!(*released, "test must release its owned registration writer");
            if gate.fail.load(std::sync::atomic::Ordering::SeqCst) {
                return Err(std::io::Error::other("injected registration write failure").into());
            }
            crate::store::write_atomic(path, bytes)
        })
    }
    fn release(&self) {
        *self.released.lock().unwrap() = true;
        self.wake.notify_all();
    }
}
struct Native {
    core: Shared,
    gate: Arc<Gate>,
    events: mpsc::UnboundedSender<(String, AdapterEvent)>,
    commands: mpsc::UnboundedReceiver<AdapterCmd>,
    _root: tempfile::TempDir,
}
impl Native {
    fn unregistered() -> Self {
        let root = tempfile::tempdir().unwrap();
        let mut c = Core::new(
            crate::store::Store::in_memory(),
            Some(root.path().into()),
            root.path().join("unused"),
            false,
        )
        .unwrap();
        let gate = Gate::new();
        c.configure_identity_writer(gate.writer()).unwrap();
        let core = Arc::new(Mutex::new(c));
        let (events, observations) = mpsc::unbounded_channel();
        let (commands_tx, commands) = mpsc::unbounded_channel();
        crate::core::add_adapter(
            &core,
            AdapterHandle {
                name: "native".into(),
                session: None,
                context: None,
                capabilities: json!({"terminal.spawn":{"env":true},"terminal.input":{"stream":true,"effect":false}}),
                cmds: commands_tx,
            },
            observations,
            true,
        );
        Self {
            core,
            gate,
            events,
            commands,
            _root: root,
        }
    }
    async fn new() -> Self {
        let native = Self::unregistered();
        native.send(AdapterEvent::Registered(crate::provider::ProviderInfo {
            connection: 1,
            instance: "instance".into(),
            role: "backend".into(),
            software: json!({"name":"fixture","version":"1"}),
        }));
        tokio::time::timeout(Duration::from_secs(2), native.gate.entered.notified())
            .await
            .unwrap();
        native
    }
    fn send(&self, event: AdapterEvent) {
        self.events.send(("native".into(), event)).unwrap();
    }
}
impl Drop for Native {
    fn drop(&mut self) {
        self.gate.release();
    }
}

/// The writer has its own thread. Waiting for a queued marker WITHOUT yielding
/// this current-thread runtime lets us deterministically hold the native pump at
/// its earlier Registered receipt, even after durable adoption finished.
fn flush_writer_without_yield(core: &Shared) {
    let (done, received) = std::sync::mpsc::channel();
    let _receipt = crate::identity_commit::enqueue(core, 256, move |_, _, _| {
        Ok(Box::new(move |_, _| {
            done.send(()).unwrap();
            Ok(json!({}))
        }))
    })
    .unwrap();
    received.recv_timeout(Duration::from_secs(2)).unwrap();
}
async fn poll_once<F: std::future::Future + ?Sized>(
    mut future: std::pin::Pin<&mut F>,
) -> std::task::Poll<F::Output> {
    std::future::poll_fn(|cx| std::task::Poll::Ready(future.as_mut().poll(cx))).await
}
fn facts() -> ResourceFacts {
    serde_json::from_value(
        json!({"backend_ref":"born","incarnation":"birth","kind":"terminal","state":"live"}),
    )
    .unwrap()
}

#[tokio::test]
async fn terminal_launch_env_principal_survives_core_rehydration() {
    let mut native = Native::new().await;
    native.gate.release();
    let (socket, _remote) = tokio::io::duplex(4096);
    let (reader, writer) = tokio::io::split(socket);
    let (peer, incoming) = Peer::spawn(reader, writer);
    let conn = super::operational_read_tests::connection(
        91,
        peer.clone(),
        crate::provider_wire::Connection::new(91, peer.clone()),
    );
    let principal = "p:1234567890abcdef1234567890abcdef";
    let mut spawn = Box::pin(dispatch(
        &native.core,
        &conn,
        "resource.spawn",
        json!({"argv":["fixture"],"env":{"VQRO_PRINCIPAL":principal}}),
    ));
    let command=tokio::time::timeout(Duration::from_secs(2),async{
        tokio::select!{command=native.commands.recv()=>command.unwrap(),result=&mut spawn=>panic!("spawn completed without native command: {result:?}")}
    }).await.unwrap();
    let Some(AdapterCmd::Spawn(request, reply)) = crate::adapter::command_for(command, 1) else {
        panic!("expected spawn")
    };
    assert_eq!(request.env["VQRO_PRINCIPAL"], principal);
    reply.send(Ok(facts())).unwrap();
    let DispatchReply::Json(result) = spawn.await.unwrap() else {
        panic!("expected JSON spawn reply")
    };
    let id = result["resource"]["id"].as_str().unwrap();
    assert_eq!(
        native.core.lock().unwrap().resources[id]
            .principal
            .as_deref(),
        Some(principal)
    );
    crate::identity_commit::shutdown(&native.core, Duration::from_secs(1)).await;
    let saved: Value =
        serde_json::from_slice(&std::fs::read(native._root.path().join("resources.json")).unwrap())
            .unwrap();
    assert_eq!(
        saved["ids"][id]["principal"], principal,
        "launch reply follows principal persistence"
    );
    let mut restarted = Core::new(
        crate::store::Store::in_memory(),
        Some(native._root.path().into()),
        native._root.path().join("new"),
        false,
    )
    .unwrap();
    let (commands, _received) = mpsc::unbounded_channel();
    restarted
        .install_adapter(
            AdapterHandle {
                name: "native".into(),
                session: None,
                context: None,
                capabilities: json!({}),
                cmds: commands,
            },
            true,
        )
        .unwrap();
    restarted.on_adapter_event(
        "native",
        AdapterEvent::Registered(crate::provider::ProviderInfo {
            connection: 1,
            instance: "instance".into(),
            role: "backend".into(),
            software: json!({"name":"fixture","version":"1"}),
        }),
    );
    assert_eq!(restarted.upsert_resource("native", facts()).unwrap(), id);
    assert_eq!(restarted.resources[id].to_json()["principal"], principal);
    let mut changed = facts();
    changed.incarnation = "replacement".into();
    let new_id = restarted.upsert_resource("native", changed).unwrap();
    assert!(
        restarted.resources[&new_id].principal.is_none(),
        "a new incarnation never inherits an old principal"
    );
    peer.close();
    drop(incoming);
}

#[tokio::test]
async fn refused_initial_registration_clears_pending_wakes_waiters_and_can_recover() {
    let mut native = Native::unregistered();
    let noop = || {
        crate::identity_commit::enqueue(&native.core, 1, |_, _, _| {
            Ok(Box::new(|_, _| Ok(json!({}))))
        })
        .unwrap()
    };
    let unrelated = crate::identity_commit::enqueue(&native.core, 256, |_, map, _| {
        map.identify_many(&[crate::provider::Identity {
            provider: "unrelated".into(),
            instance: "instance".into(),
            reference: "held".into(),
            incarnation: "birth".into(),
        }])?;
        Ok(Box::new(|_, _| Ok(json!({}))))
    })
    .unwrap();
    let mut requests = vec![unrelated];
    tokio::time::timeout(Duration::from_secs(2), native.gate.entered.notified())
        .await
        .unwrap();
    for _ in 1..128 {
        requests.push(noop());
    }
    assert_eq!(native.core.lock().unwrap().identity_pending_commits(), 128);
    let (socket, _remote) = tokio::io::duplex(4096);
    let (reader, writer) = tokio::io::split(socket);
    let (peer, incoming) = Peer::spawn(reader, writer);
    let conn = super::operational_read_tests::connection(
        23,
        peer.clone(),
        crate::provider_wire::Connection::new(23, peer.clone()),
    );
    let mut spawn = Box::pin(dispatch(
        &native.core,
        &conn,
        "resource.spawn",
        json!({"argv":["fixture"],"deadline_ms":1000}),
    ));
    assert!(poll_once(spawn.as_mut()).await.is_pending());
    native.send(AdapterEvent::Registered(crate::provider::ProviderInfo {
        connection: 1,
        instance: "initial".into(),
        role: "backend".into(),
        software: json!({"name":"fixture","version":"1"}),
    }));
    native.send(AdapterEvent::Snapshot(Vec::new()));
    // A core-local FIFO marker proves the rejected source records were handled
    // while the unrelated writer STILL occupies every identity slot.
    let barrier = native.core.lock().unwrap().providers["native"]
        .native_observations
        .as_ref()
        .unwrap()
        .clone();
    let (ack, done) = tokio::sync::oneshot::channel();
    barrier.send(ack).await.unwrap();
    tokio::time::timeout(Duration::from_secs(2), done)
        .await
        .unwrap()
        .unwrap();
    let pending = native.core.lock().unwrap().providers["native"].registration_pending;
    let refused = tokio::time::timeout(Duration::from_millis(250), spawn.as_mut()).await;
    native.gate.release();
    for receipt in requests {
        crate::identity_commit::wait(receipt).await.unwrap();
    }
    assert!(
        !pending,
        "refused initial Registered must end pending registration"
    );
    let error = refused
        .expect("refusal must wake waiters before their deadline")
        .unwrap_err();
    assert_eq!(error.kind(), "unavailable");
    assert_eq!(error.data.unwrap()["outcome"], "rejected");
    drop(spawn);
    assert!(
        native.commands.try_recv().is_err(),
        "refused registration dispatches nothing"
    );
    // Recovery is a genuinely new producer registration, never a hidden retry of
    // the refused record or the caller's first spawn.
    native.send(AdapterEvent::Registered(crate::provider::ProviderInfo {
        connection: 2,
        instance: "recovered".into(),
        role: "backend".into(),
        software: json!({"name":"fixture","version":"1"}),
    }));
    native.send(AdapterEvent::Snapshot(Vec::new()));
    let (ack, done) = tokio::sync::oneshot::channel();
    barrier.send(ack).await.unwrap();
    tokio::time::timeout(Duration::from_secs(2), done)
        .await
        .unwrap()
        .unwrap();
    {
        let c = native.core.lock().unwrap();
        assert!(!c.providers["native"].registration_pending);
        assert!(c.providers["native"].health.borrow().connected);
        assert!(c.providers["native"].synced);
    }
    let mut retry = Box::pin(dispatch(
        &native.core,
        &conn,
        "resource.spawn",
        json!({"argv":["explicit-new-request"]}),
    ));
    assert!(poll_once(retry.as_mut()).await.is_pending());
    let command = native.commands.try_recv().unwrap();
    let Some(AdapterCmd::Spawn(_, reply)) = crate::adapter::command_for(command, 2) else {
        panic!("expected new-generation spawn")
    };
    native.send(AdapterEvent::Upsert(facts()));
    reply.send(Ok(facts())).unwrap();
    retry.await.unwrap();
    assert!(
        native.commands.try_recv().is_err(),
        "only the explicit new request may dispatch"
    );
    peer.close();
    drop(incoming);
}

#[tokio::test]
async fn wire_registration_reply_precedes_the_first_effect() {
    use tokio::io::{AsyncBufReadExt, AsyncWriteExt};
    let native = Native::unregistered();
    let (socket, remote) = tokio::io::duplex(65536);
    let (reader, writer) = tokio::io::split(socket);
    let (wire_peer, _incoming) = Peer::spawn(reader, writer);
    let wire = crate::provider_wire::Connection::new(71, wire_peer.clone());
    wire.hello().unwrap();
    let mut registration=Box::pin(wire.register(&native.core,json!({"name":"wire","role":"backend","instance":"wire-instance","software":{"name":"fixture","version":"1"},"provider_version":"1","capabilities":{"terminal.spawn":{"env":true}}}),None));
    assert!(poll_once(registration.as_mut()).await.is_pending());
    tokio::time::timeout(Duration::from_secs(2), native.gate.entered.notified())
        .await
        .unwrap();
    let (viewer_socket, _viewer_remote) = tokio::io::duplex(4096);
    let (reader, writer) = tokio::io::split(viewer_socket);
    let (viewer, viewer_incoming) = Peer::spawn(reader, writer);
    let conn = super::operational_read_tests::connection(
        72,
        viewer.clone(),
        crate::provider_wire::Connection::new(72, viewer.clone()),
    );
    let mut effect = Box::pin(dispatch(
        &native.core,
        &conn,
        "resource.spawn",
        json!({"provider":"wire","argv":["fixture"]}),
    ));
    assert!(poll_once(effect.as_mut()).await.is_pending());
    native.gate.release();
    flush_writer_without_yield(&native.core);
    // Deliberately do NOT resume the registration future/send its reply yet.
    assert!(poll_once(effect.as_mut()).await.is_pending());
    let (reader, mut remote_writer) = tokio::io::split(remote);
    let mut lines = tokio::io::BufReader::new(reader).lines();
    let early = tokio::time::timeout(Duration::from_millis(100), lines.next_line()).await;
    assert!(
        early.is_err(),
        "wire command escaped before the register reply: {early:?}"
    );
    let result = registration.await.unwrap();
    assert!(
        wire.reply_registered(&native.core, json!("registration"), Ok(result))
            .await
    );
    let first = tokio::time::timeout(Duration::from_secs(2), lines.next_line())
        .await
        .unwrap()
        .unwrap()
        .unwrap();
    let registration_record: Value = serde_json::from_str(&first).unwrap();
    assert_eq!(registration_record["id"], "registration");
    assert!(registration_record["result"]["generation"].is_u64());
    let second = tokio::time::timeout(Duration::from_secs(2), async {
        tokio::select! {
            record=lines.next_line()=>record.unwrap().unwrap(),
            result=&mut effect=>panic!("effect ended before its wire reply: {result:?}"),
        }
    })
    .await
    .unwrap();
    let invocation: Value = serde_json::from_str(&second).unwrap();
    assert_eq!(invocation["method"], "effect.invoke");
    // The actual Python SDK processes these core-produced records, activates its
    // generation from the reply, and executes exactly one registered handler.
    let home = tempfile::tempdir().unwrap();
    let mut python = tokio::process::Command::new(
        std::env::var("VQRO_PYTHON").unwrap_or_else(|_| "python3".into()),
    );
    python
        .args(["-I", "tests/fixtures/check_registration_activation.py"])
        .current_dir(env!("CARGO_MANIFEST_DIR"))
        .env_clear()
        .env("HOME", home.path())
        .env("PATH", std::env::var_os("PATH").unwrap_or_default())
        .stdin(std::process::Stdio::piped())
        .stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::piped())
        .kill_on_drop(true);
    let mut child = python.spawn().unwrap();
    child
        .stdin
        .take()
        .unwrap()
        .write_all(format!("{first}\n{second}\n").as_bytes())
        .await
        .unwrap();
    let output = tokio::time::timeout(Duration::from_secs(5), child.wait_with_output())
        .await
        .unwrap()
        .unwrap();
    assert!(
        output.status.success(),
        "SDK rejected registration/effect ordering: {}",
        String::from_utf8_lossy(&output.stderr)
    );
    let reply = json!({"jsonrpc":"2.0","id":invocation["id"],"result":{"outcome":"observed","data":{"facts":{"ref":"f1","incarnation":"birth","kind":"terminal","state":"live"}}}});
    remote_writer
        .write_all(format!("{reply}\n").as_bytes())
        .await
        .unwrap();
    effect.await.unwrap();
    assert!(
        tokio::time::timeout(Duration::from_millis(50), lines.next_line())
            .await
            .is_err(),
        "no duplicate native effect"
    );
    wire_peer.close();
    viewer.close();
    drop(viewer_incoming);
}

#[tokio::test]
async fn wire_registration_reply_failures_never_activate_native_work() {
    for mode in ["eof", "error", "depth", "queue", "flush"] {
        let native = Native::unregistered();
        let (socket, remote) = tokio::io::duplex(if mode == "flush" { 1 } else { 65536 });
        let (reader, writer) = tokio::io::split(socket);
        let (wire_peer, _incoming) = Peer::spawn(reader, writer);
        let wire = crate::provider_wire::Connection::new(81, wire_peer.clone());
        wire.hello().unwrap();
        let mut registration=Box::pin(wire.register(&native.core,json!({"name":"wire","role":"backend","instance":"wire-instance","software":{"name":"fixture","version":"1"},"provider_version":"1","capabilities":{"terminal.spawn":{"env":true}}}),None));
        assert!(poll_once(registration.as_mut()).await.is_pending());
        tokio::time::timeout(Duration::from_secs(2), native.gate.entered.notified())
            .await
            .unwrap();
        let (viewer_socket, _viewer_remote) = tokio::io::duplex(4096);
        let (reader, writer) = tokio::io::split(viewer_socket);
        let (viewer, viewer_incoming) = Peer::spawn(reader, writer);
        let conn = super::operational_read_tests::connection(
            82,
            viewer.clone(),
            crate::provider_wire::Connection::new(82, viewer.clone()),
        );
        let mut effect = Box::pin(dispatch(
            &native.core,
            &conn,
            "resource.spawn",
            json!({"provider":"wire","argv":["fixture"]}),
        ));
        assert!(poll_once(effect.as_mut()).await.is_pending());
        native.gate.release();
        flush_writer_without_yield(&native.core);
        let reply = registration.await.unwrap();
        assert!(poll_once(effect.as_mut()).await.is_pending());
        assert!(
            native.core.lock().unwrap().providers["wire"].registration_pending,
            "routing remains closed before reply activation"
        );
        let mut remote = Some(remote);
        let mut id = json!("registration");
        if mode == "eof" {
            drop(remote.take());
        }
        if mode == "depth" {
            for _ in 0..=crate::limits::MESSAGE_DEPTH {
                id = json!({"nested":id});
            }
        }
        if mode == "queue" {
            let fill = "x".repeat(900 * 1024);
            for _ in 0..4 {
                wire_peer.notify("fixture.fill", json!({"data":fill}));
            }
            id = json!("x".repeat(600 * 1024));
        }
        let result = if mode == "error" {
            Err(RpcError::new("io", "registration reply refused"))
        } else {
            Ok(reply)
        };
        assert!(
            !wire.reply_registered(&native.core, id, result).await,
            "{mode} must not activate"
        );
        assert!(
            tokio::time::timeout(Duration::from_secs(2), effect)
                .await
                .unwrap()
                .is_err()
        );
        assert!(
            native.core.lock().unwrap().resources.is_empty(),
            "{mode}: no native creation"
        );
        assert!(!native.core.lock().unwrap().providers["wire"].registration_pending);
        if mode != "queue" && mode != "flush" {
            if let Some(remote) = remote {
                use tokio::io::AsyncReadExt;
                let (mut reader, _) = tokio::io::split(remote);
                let mut records = String::new();
                tokio::time::timeout(Duration::from_secs(2), reader.read_to_string(&mut records))
                    .await
                    .unwrap()
                    .unwrap();
                assert!(
                    !records.contains("effect.invoke"),
                    "{mode}: no wire native effect before failed activation"
                );
            }
        }
        wire_peer.close();
        viewer.close();
        drop(viewer_incoming);
    }
}

#[tokio::test]
async fn registered_health_is_not_connected_until_identity_adoption() {
    let native = Native::new().await;
    let prematurely_connected = native.core.lock().unwrap().providers["native"]
        .health
        .borrow()
        .connected;
    native.gate.release();
    flush_writer_without_yield(&native.core);
    assert!(
        !prematurely_connected,
        "Registered exposed connected health while its identity candidate was still unwritten"
    );
    assert!(
        native.core.lock().unwrap().providers["native"]
            .health
            .borrow()
            .connected
    );
}

#[tokio::test]
async fn pending_registration_waits_off_lock_then_dispatches_spawn_once() {
    let mut native = Native::new().await;
    let (socket, _remote) = tokio::io::duplex(4096);
    let (reader, writer) = tokio::io::split(socket);
    let (peer, incoming) = Peer::spawn(reader, writer);
    let conn = super::operational_read_tests::connection(
        19,
        peer.clone(),
        crate::provider_wire::Connection::new(19, peer.clone()),
    );
    let mut spawn = Box::pin(dispatch(
        &native.core,
        &conn,
        "resource.spawn",
        json!({"argv":["fixture"]}),
    ));
    assert!(poll_once(spawn.as_mut()).await.is_pending());
    assert!(native.commands.try_recv().is_err());
    tokio::time::timeout(
        Duration::from_millis(250),
        dispatch(
            &native.core,
            &conn,
            "workspace.get",
            json!({"key":"workspace/active"}),
        ),
    )
    .await
    .unwrap()
    .unwrap();
    native.send(AdapterEvent::Snapshot(Vec::new()));
    native.gate.release();
    flush_writer_without_yield(&native.core);
    let command = tokio::time::timeout(Duration::from_secs(2), async {
        tokio::select! {
            command=native.commands.recv()=>command.unwrap(),
            result=&mut spawn=>panic!("spawn completed before native reply: {result:?}"),
        }
    })
    .await
    .unwrap();
    let Some(AdapterCmd::Spawn(_, reply)) = crate::adapter::command_for(command, 1) else {
        panic!("expected spawn")
    };
    native.send(AdapterEvent::Upsert(facts()));
    reply.send(Ok(facts())).unwrap();
    assert!(matches!(spawn.await.unwrap(), DispatchReply::Json(_)));
    assert!(native.commands.try_recv().is_err(), "no dispatch replay");
    peer.close();
    drop(incoming);
}

#[tokio::test]
async fn pending_registration_disconnect_refuses_spawn_without_native_dispatch() {
    let mut native = Native::new().await;
    let (socket, _remote) = tokio::io::duplex(4096);
    let (reader, writer) = tokio::io::split(socket);
    let (peer, incoming) = Peer::spawn(reader, writer);
    let conn = super::operational_read_tests::connection(
        20,
        peer.clone(),
        crate::provider_wire::Connection::new(20, peer.clone()),
    );
    let mut spawn = Box::pin(dispatch(
        &native.core,
        &conn,
        "resource.spawn",
        json!({"argv":["fixture"]}),
    ));
    assert!(poll_once(spawn.as_mut()).await.is_pending());
    assert!(native.commands.try_recv().is_err());
    native.core.lock().unwrap().on_adapter_event(
        "native",
        AdapterEvent::Connected(false, Some("gone during registration".into())),
    );
    let error = spawn.await.unwrap_err();
    assert_eq!(error.kind(), "unavailable");
    assert_eq!(error.data.unwrap()["outcome"], "rejected");
    native.gate.release();
    flush_writer_without_yield(&native.core);
    assert!(
        !native.core.lock().unwrap().providers["native"]
            .health
            .borrow()
            .connected
    );
    assert!(native.commands.try_recv().is_err());
    peer.close();
    drop(incoming);
}

#[tokio::test]
async fn pending_registration_consumes_queued_disconnect_before_first_dispatch() {
    let mut native = Native::new().await;
    let (socket, _remote) = tokio::io::duplex(4096);
    let (reader, writer) = tokio::io::split(socket);
    let (peer, incoming) = Peer::spawn(reader, writer);
    let conn = super::operational_read_tests::connection(
        22,
        peer.clone(),
        crate::provider_wire::Connection::new(22, peer.clone()),
    );
    let mut spawn = Box::pin(dispatch(
        &native.core,
        &conn,
        "resource.spawn",
        json!({"argv":["fixture"]}),
    ));
    assert!(poll_once(spawn.as_mut()).await.is_pending());
    assert!(native.commands.try_recv().is_err());
    native.send(AdapterEvent::Connected(
        false,
        Some("transport ended during write".into()),
    ));
    native.gate.release();
    flush_writer_without_yield(&native.core);
    let error = spawn.await.unwrap_err();
    assert_eq!(error.kind(), "unavailable");
    assert_eq!(error.data.unwrap()["outcome"], "rejected");
    assert!(
        native.commands.try_recv().is_err(),
        "queued disconnect must win before any native dispatch"
    );
    peer.close();
    drop(incoming);
}

#[tokio::test]
async fn pending_registration_failure_or_deadline_never_dispatches_native_work() {
    for failure in [false, true] {
        let mut native = Native::new().await;
        let (socket, _remote) = tokio::io::duplex(4096);
        let (reader, writer) = tokio::io::split(socket);
        let (peer, incoming) = Peer::spawn(reader, writer);
        let conn = super::operational_read_tests::connection(
            21,
            peer.clone(),
            crate::provider_wire::Connection::new(21, peer.clone()),
        );
        let mut spawn = Box::pin(dispatch(
            &native.core,
            &conn,
            "resource.spawn",
            json!({"argv":["fixture"],"deadline_ms":if failure{1000}else{20}}),
        ));
        assert!(poll_once(spawn.as_mut()).await.is_pending());
        assert!(native.commands.try_recv().is_err());
        if failure {
            native
                .gate
                .fail
                .store(true, std::sync::atomic::Ordering::SeqCst);
            native.gate.release();
            flush_writer_without_yield(&native.core);
        }
        let error = spawn.await.unwrap_err();
        assert_eq!(
            error.kind(),
            if failure { "unavailable" } else { "timeout" }
        );
        assert_eq!(error.data.unwrap()["outcome"], "rejected");
        native.gate.release();
        flush_writer_without_yield(&native.core);
        assert!(native.commands.try_recv().is_err());
        peer.close();
        drop(incoming);
    }
}

#[tokio::test]
async fn retirement_during_registered_write_cannot_republish_connected_health() {
    let native = Native::new().await;
    native.core.lock().unwrap().on_adapter_event(
        "native",
        AdapterEvent::Connected(false, Some("retired during write".into())),
    );
    native.gate.release();
    flush_writer_without_yield(&native.core);
    assert!(
        !native.core.lock().unwrap().providers["native"]
            .health
            .borrow()
            .connected
    );
}

#[tokio::test]
async fn closed_and_full_native_barriers_are_indeterminate_without_native_replay() {
    for closed in [false, true] {
        let mut native = Native::new().await;
        native.gate.release();
        flush_writer_without_yield(&native.core);
        let route = native
            .core
            .lock()
            .unwrap()
            .provider_route(Some("native"), "terminal.spawn")
            .unwrap();
        let (sender, receiver) = mpsc::channel(1);
        if closed {
            drop(receiver);
        } else {
            let (ack, _) = tokio::sync::oneshot::channel();
            sender.try_send(ack).unwrap();
        }
        native
            .core
            .lock()
            .unwrap()
            .providers
            .get_mut("native")
            .unwrap()
            .native_observations = Some(sender);
        let result =
            crate::core::native_observations_consumed(&native.core, &route, Some("accepted")).await;
        let error = result.unwrap_err();
        assert_eq!(
            error.kind(),
            if closed { "unavailable" } else { "overloaded" }
        );
        let data = error.data.unwrap();
        assert_eq!(data["outcome"], "indeterminate");
        assert_eq!(data["backend_outcome"], "accepted");
        assert!(
            native.commands.try_recv().is_err(),
            "observation consumption never issues a native command or query"
        );
    }
}

#[tokio::test]
async fn queued_initial_snapshot_cannot_retire_a_completed_native_creation() {
    let mut native = Native::new().await;
    native.gate.release();
    flush_writer_without_yield(&native.core);
    assert!(
        native.core.lock().unwrap().providers["native"]
            .health
            .borrow()
            .connected
    );
    // This older inventory is accepted BEFORE the backend handles spawn, but its
    // pump has not yet resumed from the earlier durable Registered receipt.
    native.send(AdapterEvent::Snapshot(Vec::new()));
    let (socket, _remote) = tokio::io::duplex(4096);
    let (reader, writer) = tokio::io::split(socket);
    let (peer, incoming) = Peer::spawn(reader, writer);
    let conn = super::operational_read_tests::connection(
        18,
        peer.clone(),
        crate::provider_wire::Connection::new(18, peer.clone()),
    );
    let mut spawn = Box::pin(dispatch(
        &native.core,
        &conn,
        "resource.spawn",
        json!({"argv":["fixture"]}),
    ));
    assert!(poll_once(spawn.as_mut()).await.is_pending());
    let command = native
        .commands
        .try_recv()
        .expect("spawn must reach the controlled backend");
    let Some(AdapterCmd::Spawn(_, reply)) = crate::adapter::command_for(command, 1) else {
        panic!("expected native spawn")
    };
    native.send(AdapterEvent::Upsert(facts()));
    let (consumed, wait) = tokio::sync::oneshot::channel();
    native.send(AdapterEvent::Consumed(consumed));
    reply.send(Ok(facts())).unwrap();
    let completed = match poll_once(spawn.as_mut()).await {
        std::task::Poll::Ready(result) => Some(result),
        std::task::Poll::Pending => None,
    };
    // Drain bookkeeping already admitted by the effect without allowing the
    // native pump to consume its queued inventory. An event-consumption barrier
    // instead leaves creation waiting safely for that pump.
    flush_writer_without_yield(&native.core);
    let created = match completed {
        Some(result) => {
            drop(spawn);
            result
        }
        None => spawn.await,
    }
    .expect("a reported fresh native creation must retain its recorded identity");
    wait.await.unwrap();
    let DispatchReply::Json(created) = created else {
        panic!("spawn must return a JSON resource reply")
    };
    let id = created["resource"]["id"].clone();
    let error = dispatch(
        &native.core,
        &conn,
        "resource.invoke",
        json!({"resource":id,"op":"terminal.input","args":{"text":"x"}}),
    )
    .await
    .unwrap_err();
    assert_eq!(
        error.kind(),
        "unsupported",
        "an older queued startup Snapshot must not remove the completed spawn's id"
    );
    peer.close();
    drop(incoming);
}
