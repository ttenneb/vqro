//! Identity and runtime-token filesystem stalls must not hold the core mutex. The core has
//! a separate runtime, so its blocked workers cannot also stop the test's wall-clock deadlines.
use serde_json::{Value, json};
use std::{
    path::PathBuf,
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, AtomicUsize, Ordering},
    },
    time::{Duration, Instant},
};
use vqro::{
    client,
    core::{Core, Shared},
    rpc::Peer,
    server, store,
};

struct Slow {
    armed: AtomicBool,
    fault: AtomicUsize,
    entered: tokio::sync::Notify,
}
impl Slow {
    fn new() -> Arc<Self> {
        Arc::new(Self {
            armed: AtomicBool::new(false),
            fault: AtomicUsize::new(0),
            entered: tokio::sync::Notify::new(),
        })
    }
    fn writer(self: &Arc<Self>) -> store::DurableWriter {
        let slow = self.clone();
        Arc::new(move |path, bytes| {
            if slow.armed.swap(false, Ordering::SeqCst) {
                slow.entered.notify_one();
                std::thread::sleep(Duration::from_secs(2));
            }
            match slow.fault.load(Ordering::SeqCst) {
                1 => Err(std::io::Error::other("token pre-rename fault").into()),
                2 => {
                    store::write_atomic(path, bytes)?;
                    let mut error: store::AtomicWriteError =
                        std::io::Error::other("token post-rename fault").into();
                    error.renamed = true;
                    Err(error)
                }
                _ => store::write_atomic(path, bytes),
            }
        })
    }
    async fn entered(&self) {
        tokio::time::timeout(Duration::from_secs(5), self.entered.notified())
            .await
            .unwrap();
    }
}
struct Fixture {
    core: Shared,
    socket: PathBuf,
    slow: Arc<Slow>,
    stop: Option<tokio::sync::oneshot::Sender<()>>,
    thread: Option<std::thread::JoinHandle<()>>,
    root: tempfile::TempDir,
}
impl Fixture {
    async fn new(tokens: bool) -> Self {
        let root = tempfile::Builder::new()
            .prefix("iq")
            .tempdir_in("/tmp")
            .unwrap();
        if tokens {
            std::fs::write(
                root.path().join("runtime-tokens.json"),
                json!({"seed":{"host":"r1","provider":"runtime","instance":"same"}}).to_string(),
            )
            .unwrap();
        }
        let socket = root.path().join("s");
        let endpoint = socket.clone();
        let state = root.path().to_owned();
        let slow = Slow::new();
        let writer = slow.writer();
        let (ready, got) = std::sync::mpsc::channel();
        let (stop, stopped) = tokio::sync::oneshot::channel();
        let thread = std::thread::spawn(move || {
            tokio::runtime::Builder::new_multi_thread()
                .worker_threads(2)
                .enable_all()
                .build()
                .unwrap()
                .block_on(async move {
                    let mut c = Core::new(
                        store::Store::in_memory(),
                        Some(state),
                        endpoint.clone(),
                        false,
                    )
                    .unwrap();
                    if tokens {
                        c.configure_runtime_token_writer(writer).unwrap();
                    } else {
                        c.configure_identity_writer(writer).unwrap();
                    }
                    let core = Arc::new(Mutex::new(c));
                    let listener = vqro::transport::Listener::bind(&endpoint).unwrap();
                    let (tx, rx) = tokio::sync::mpsc::unbounded_channel();
                    let handle = vqro::adapter::Backend::Fake.start(tx).unwrap();
                    vqro::core::add_adapter(&core, handle, rx, true);
                    let serving = tokio::spawn(server::serve(core.clone(), listener));
                    ready.send(core.clone()).unwrap();
                    let _ = stopped.await;
                    server::shutdown(&core).await;
                    serving.await.unwrap().unwrap();
                });
        });
        let core = got.recv_timeout(Duration::from_secs(5)).unwrap();
        tokio::time::timeout(Duration::from_secs(5), async {
            loop {
                if core
                    .lock()
                    .unwrap()
                    .providers
                    .get("fake")
                    .is_some_and(|p| p.synced)
                {
                    break;
                }
                tokio::time::sleep(Duration::from_millis(2)).await;
            }
        })
        .await
        .unwrap();
        Self {
            core,
            socket,
            slow,
            stop: Some(stop),
            thread: Some(thread),
            root,
        }
    }
    async fn peer(&self) -> Peer {
        let (peer, mut incoming, _) = client::connect(&self.socket, "identity-test")
            .await
            .unwrap();
        tokio::spawn(async move { while incoming.recv().await.is_some() {} });
        peer
    }
    async fn spawn(&self, peer: &Peer) -> Value {
        peer.call("resource.spawn", json!({"argv":["fixture"]}))
            .await
            .unwrap()["resource"]["id"]
            .clone()
    }
    async fn responsive(&self, reader: &Peer, terminal: &Peer, stream: &Value) {
        for (method, params, peer) in [
            ("hello", json!({"client":"while-writing"}), reader),
            ("workspace.get", json!({"key":"doc/absent"}), reader),
            (
                "stream.input",
                json!({"stream":stream,"text":"during-flush"}),
                terminal,
            ),
        ] {
            let started = Instant::now();
            tokio::time::timeout(Duration::from_millis(250), peer.call(method, params))
                .await
                .expect("unrelated RPC blocked on identity writer")
                .unwrap();
            assert!(
                started.elapsed() < Duration::from_millis(250),
                "{method} wall time exceeded 250 ms"
            );
            eprintln!(
                "{method} wall_ms={:.2}",
                started.elapsed().as_secs_f64() * 1000.0
            );
        }
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        if let Some(stop) = self.stop.take() {
            let _ = stop.send(());
        }
        if let Some(thread) = self.thread.take() {
            thread.join().unwrap();
        }
    }
}

#[tokio::test]
async fn two_second_identity_write_keeps_input_hello_and_get_below_250ms() {
    let f = Fixture::new(false).await;
    let reader = f.peer().await;
    let terminal = f.peer().await;
    let id = f.spawn(&terminal).await;
    let stream = terminal
        .call("resource.attach", json!({"resource":id}))
        .await
        .unwrap()["stream"]
        .clone();
    let writer = f.peer().await;
    f.slow.armed.store(true, Ordering::SeqCst);
    let pending = tokio::spawn(async move {
        writer
            .call("resource.spawn", json!({"argv":["pending"]}))
            .await
    });
    f.slow.entered().await;
    f.responsive(&reader, &terminal, &stream).await;
    assert!(
        !pending.is_finished(),
        "reply cannot precede its durable identity write"
    );
    assert_eq!(
        reader.call("resource.list", json!({})).await.unwrap()["resources"]
            .as_array()
            .unwrap()
            .len(),
        1,
        "candidate id leaked before durability"
    );
    let second = pending.await.unwrap().unwrap()["resource"]["id"].clone();
    assert_ne!(second, id);
    let saved: Value =
        serde_json::from_slice(&std::fs::read(f.root.path().join("resources.json")).unwrap())
            .unwrap();
    assert!(saved["ids"].get(second.as_str().unwrap()).is_some());
}

#[tokio::test]
async fn queued_gone_wins_over_kill_facts_waiting_for_identity_writer() {
    let f = Fixture::new(false).await;
    let viewer = f.peer().await;
    let (native, mut incoming, _) = client::connect(&f.socket, "controlled-provider")
        .await
        .unwrap();
    let registration=native.call("provider.register",json!({"name":"controlled","role":"backend","instance":"same","software":{"name":"fixture","version":"1"},"provider_version":"1","capabilities":{"terminal.kill":{}}})).await.unwrap();
    let generation = registration["generation"].clone();
    let facts = json!({"ref":"target","incarnation":"birth","kind":"terminal","state":"live"});
    native
        .call(
            "provider.sync",
            json!({"generation":generation,"resources":[facts],"final":true}),
        )
        .await
        .unwrap();
    let target = viewer
        .call("resource.list", json!({"provider":"controlled"}))
        .await
        .unwrap()["resources"][0]["id"]
        .clone();
    f.slow.armed.store(true, Ordering::SeqCst);
    let blocker = f.peer().await;
    let blocked = tokio::spawn(async move {
        blocker
            .call("resource.spawn", json!({"argv":["blocker"]}))
            .await
    });
    f.slow.entered().await;
    async fn pending(f: &Fixture, count: usize) {
        tokio::time::timeout(Duration::from_secs(1), async {
            while f.core.lock().unwrap().identity_pending_commits() < count {
                tokio::task::yield_now().await;
            }
        })
        .await
        .unwrap();
    }
    // The native upsert holds the writer; its spawn completion now waits for native
    // FIFO consumption instead of overtaking those facts. Queue the controlled
    // provider's gone and deliberately late kill snapshot behind that one write.
    pending(&f, 1).await;
    let killed = tokio::spawn({
        let viewer = viewer.clone();
        async move {
            viewer
                .call("resource.kill", json!({"resource":target}))
                .await
        }
    });
    let effect = tokio::time::timeout(Duration::from_secs(1), async {
        loop {
            if let Some(vqro::rpc::Incoming::Request { id, method, .. }) = incoming.recv().await {
                assert_eq!(method, "effect.invoke");
                break id;
            }
        }
    })
    .await
    .unwrap();
    native.notify("resource.gone",json!({"generation":generation,"ref":"target","incarnation":"birth","reason":{"reason":"killed"}}));
    pending(&f, 2).await;
    assert!(
        f.core
            .lock()
            .unwrap()
            .resources
            .values()
            .any(|r| r.adapter == "controlled" && r.available),
        "gone is queued, not prepared yet"
    );
    let mut finished = facts;
    finished["state"] = json!("finished");
    native.respond(
        effect,
        Ok(json!({"outcome":"observed","data":{"facts":finished}})),
    );
    pending(&f, 3).await;
    blocked.await.unwrap().unwrap();
    assert_eq!(killed.await.unwrap().unwrap()["outcome"], "observed");
    assert!(
        f.core
            .lock()
            .unwrap()
            .resources
            .values()
            .all(|r| r.adapter != "controlled" || !r.available),
        "late kill facts cannot allocate a replacement id after queued gone"
    );
    native.close();
}

#[tokio::test]
async fn token_faults_never_leave_an_unreceipted_live_registration() {
    for fault in [1, 2] {
        let f = Fixture::new(true).await;
        let client = f.peer().await;
        f.spawn(&client).await;
        let registration = json!({"name":"runtime","role":"runtime","instance":"same","token":"seed","software":{"name":"fixture","version":"1"},"provider_version":"1","capabilities":{}});
        f.slow.fault.store(fault, Ordering::SeqCst);
        let runtime = f.peer().await;
        let error = runtime
            .call("provider.register", registration.clone())
            .await
            .unwrap_err();
        assert_eq!(
            error.kind(),
            if fault == 1 {
                "io"
            } else {
                "durability_unconfirmed"
            }
        );
        assert!(
            !f.core
                .lock()
                .unwrap()
                .providers
                .get("runtime")
                .is_some_and(|p| p.health.borrow().connected)
        );
        let saved: Value = serde_json::from_slice(
            &std::fs::read(f.root.path().join("runtime-tokens.json")).unwrap(),
        )
        .unwrap();
        if fault == 2 {
            assert!(
                saved
                    .get(error.data.unwrap()["resume_token"].as_str().unwrap())
                    .is_some()
            );
        } else {
            assert_eq!(saved.as_object().unwrap().len(), 1);
        }
        f.slow.fault.store(0, Ordering::SeqCst);
        let retry = f.peer().await;
        retry.call("provider.register", registration).await.unwrap();
    }
}

#[tokio::test]
async fn token_rotation_and_retirement_wait_off_lock_and_are_durable() {
    let f = Fixture::new(true).await;
    let reader = f.peer().await;
    let terminal = f.peer().await;
    let host = f.spawn(&terminal).await;
    assert_eq!(host, "r1");
    let other = f.spawn(&terminal).await;
    let stream = terminal
        .call("resource.attach", json!({"resource":other}))
        .await
        .unwrap()["stream"]
        .clone();
    let runtime = f.peer().await;
    f.slow.armed.store(true, Ordering::SeqCst);
    let register = tokio::spawn(async move {
        runtime.call("provider.register",json!({"name":"runtime","role":"runtime","instance":"same","token":"seed","software":{"name":"fixture","version":"1"},"provider_version":"1","capabilities":{}})).await
    });
    f.slow.entered().await;
    f.responsive(&reader, &terminal, &stream).await;
    assert!(!register.is_finished());
    let registered = register.await.unwrap().unwrap();
    let next = registered["resume_token"].as_str().unwrap();
    let path = f.root.path().join("runtime-tokens.json");
    let saved: Value = serde_json::from_slice(&std::fs::read(&path).unwrap()).unwrap();
    assert!(saved.get("seed").is_some());
    assert!(saved.get(next).is_some());
    terminal
        .call("resource.kill", json!({"resource":host}))
        .await
        .unwrap();
    tokio::time::timeout(Duration::from_secs(5), async {
        loop {
            if f.core.lock().unwrap().resources["r1"].facts.state == "finished" {
                break;
            }
            tokio::time::sleep(Duration::from_millis(2)).await;
        }
    })
    .await
    .unwrap();
    f.slow.armed.store(true, Ordering::SeqCst);
    let writer = f.peer().await;
    let host_id = host.clone();
    let retire = tokio::spawn(async move {
        writer
            .call("resource.forget", json!({"resource":host_id}))
            .await
    });
    f.slow.entered().await;
    f.responsive(&reader, &terminal, &stream).await;
    assert!(!retire.is_finished());
    retire.await.unwrap().unwrap();
    let saved: Value = serde_json::from_slice(&std::fs::read(&path).unwrap()).unwrap();
    assert!(saved.as_object().unwrap().is_empty());
    let runtime = f.peer().await;
    let error=runtime.call("provider.register",json!({"name":"runtime","role":"runtime","instance":"same","token":next,"software":{"name":"fixture","version":"1"},"provider_version":"1","capabilities":{}})).await.unwrap_err();
    assert_eq!(error.kind(), "forbidden");
}
