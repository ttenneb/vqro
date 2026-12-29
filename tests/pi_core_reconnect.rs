#![cfg(unix)]
//! Production bridge + synthetic native, private provider-wire peer. No real Pi/model/Core.
#[path = "support/python.rs"]
mod test_python;
use serde_json::{json, Value};
use std::{
    process::Stdio,
    sync::{Arc, Mutex},
    time::Duration,
};
use tokio::{net::UnixListener, process::Command, sync::Notify};
use vqro::rpc::{Incoming, Peer, RpcError};

const NATIVE: &str = r#"
import json,os,sys
if '--version' in sys.argv:
 print('synthetic-native');sys.exit(0)
ledger=os.environ['NATIVE_LEDGER']
def record(value):
 with open(ledger,'a') as f:f.write(json.dumps(value)+'\n')
record({'started':os.getpid(),'herdr':any(k.startswith('HERDR_') for k in os.environ)})
for line in sys.stdin:
 row=json.loads(line);kind=row['type'];record({'command':kind,'pid':os.getpid()})
 if kind=='get_state':data={'sessionId':'private-session','sessionFile':os.environ['NATIVE_SESSION_FILE'],'messageCount':0,'isStreaming':False,'isCompacting':False,'pendingMessageCount':1,'model':{'id':'fixture','provider':'offline','input':['text']}}
 elif kind=='get_messages':data={'messages':[]}
 elif kind=='get_commands':data={'commands':[]}
 elif kind=='get_available_models':data={'models':[]}
 elif kind=='get_available_thinking_levels':data={'levels':['off']}
 else:data={}
 print(json.dumps({'type':'response','id':row['id'],'command':kind,'success':True,'data':data}),flush=True)
"#;

#[derive(Default)]
struct Observed {
    registrations: usize,
    fault_sent: bool,
    first_facts: Value,
    recovered_facts: Value,
}

async fn wire_case(kind: &'static str, fail_sync: bool, recover: bool) {
    wire_outage(kind,fail_sync,recover,1).await;
}
async fn wire_outage(kind: &'static str, fail_sync: bool, recover: bool, failures:usize) {
    let root = tempfile::Builder::new()
        .prefix("pi-reconnect-")
        .tempdir()
        .unwrap();
    let socket = root.path().join("core.sock");
    let listener = UnixListener::bind(&socket).unwrap();
    let script = root.path().join("native.py");
    let ledger = root.path().join("native.jsonl");
    let session = root.path().join("session.jsonl");
    std::fs::write(&script, NATIVE).unwrap();
    std::fs::write(
        &session,
        format!(
            "{}\n",
            json!({"type":"session","version":3,"id":"private-session","cwd":root.path()})
        ),
    )
    .unwrap();
    let observed = Arc::new(Mutex::new(Observed::default()));
    let changed = Arc::new(Notify::new());
    let (seen, wake) = (observed.clone(), changed.clone());
    let server = tokio::spawn(async move {
        while let Ok((stream, _)) = listener.accept().await {
            let (read, write) = stream.into_split();
            let (peer, mut incoming) = Peer::spawn(read, write);
            let (seen, wake) = (seen.clone(), wake.clone());
            tokio::spawn(async move {
                while let Some(message) = incoming.recv().await {
                    match message {
                        Incoming::Request { id, method, params } => {
                            let result = match method.as_str() {
                                "hello" => Ok(json!({"server":"private-wire-fixture"})),
                                "provider.register" => {
                                    let mut s = seen.lock().unwrap();
                                    s.registrations += 1;
                                    if !fail_sync && s.registrations<=failures {
                                        s.fault_sent = true;
                                        let mut error=RpcError::new(kind, "controlled registration refusal");
                                        if kind=="durability_unconfirmed" {error.data.as_mut().unwrap()["resume_token"]=json!("private-rotated");}
                                        Err(error)
                                    } else if kind=="durability_unconfirmed" && params["token"]!="private-rotated" {
                                        Err(RpcError::new("forbidden", "old credential is spent"))
                                    } else {
                                        Ok(
                                            json!({"provider":params["name"],"generation":s.registrations,
                                            "limits":{"stream_window_bytes":262144,"max_record_bytes":1048576}}),
                                        )
                                    }
                                }
                                "provider.sync" => {
                                    let mut s = seen.lock().unwrap();
                                    if fail_sync && !s.fault_sent {
                                        s.first_facts = params["resources"][0].clone();
                                        s.fault_sent = true;
                                        Err(RpcError::new(kind, "controlled hard identity failure"))
                                    } else {
                                        s.recovered_facts = params["resources"][0].clone();
                                        Ok(json!({}))
                                    }
                                }
                                "workspace.get" => Ok(Value::Null),
                                "resource.list" => Ok(json!({"resources":[]})),
                                other => panic!("unexpected fixture request {other}"),
                            };
                            peer.respond(id, result);
                            wake.notify_one();
                        }
                        Incoming::Notification { method, params } => {
                            if method == "resource.upsert" {
                                seen.lock().unwrap().recovered_facts = params["facts"].clone();
                                wake.notify_one();
                            }
                        }
                    }
                }
            });
        }
    });
    let stderr = std::fs::File::create(root.path().join("bridge.stderr")).unwrap();
    let mut bridge = Command::new(env!("CARGO_BIN_EXE_vqro-bridge-pi"));
    bridge
        .env_clear()
        .env("HOME", root.path())
        .env("PATH", "/usr/bin:/bin")
        .env("VQRO_SOCKET", &socket)
        .env("VQRO_BRIDGE_TOKEN", "private-bootstrap")
        .env("VQRO_EXTENSION_LIFETIME", "stdin")
        .env("NATIVE_LEDGER", &ledger)
        .env("NATIVE_SESSION_FILE", &session)
        .env("PI_CODING_AGENT_DIR", root.path())
        .current_dir(root.path())
        .args([
            "--name",
            "reconnect-test",
            "--instance",
            "private-instance",
            "--",
            test_python::python(),
            "-I",
        ])
        .arg(&script)
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(stderr)
        .kill_on_drop(true);
    let mut child = bridge.spawn().unwrap();
    // Child::wait closes its own stdin; retain lifetime custody outside Child while observing.
    let lifetime = child.stdin.take();
    let observation = tokio::time::timeout(Duration::from_secs(8), async {
        loop {
            let notification = changed.notified();
            tokio::pin!(notification);
            notification.as_mut().enable();
            if !observed.lock().unwrap().recovered_facts.is_null() {
                return None;
            }
            tokio::select! {
                _ = notification => {},
                exit = child.wait() => return Some(exit.unwrap()),
            }
        }
    })
    .await;
    // Always clean up BEFORE asserting the RED/green result. Lifetime EOF stops only our native.
    drop(lifetime);
    let cleanup = tokio::time::timeout(Duration::from_secs(8), child.wait()).await;
    server.abort();
    let rows: Vec<Value> = std::fs::read_to_string(&ledger)
        .unwrap()
        .lines()
        .map(|row| serde_json::from_str(row).unwrap())
        .collect();
    let state = observed.lock().unwrap();
    let trace = std::fs::read_to_string(root.path().join("bridge.stderr")).unwrap();
    eprintln!(
        "WIRE_RECONNECT {}",
        json!({"kind":kind,"fail_sync":fail_sync,
        "registrations":state.registrations,"fault_sent":state.fault_sent,
        "native_starts":rows.iter().filter(|r|r.get("started").is_some()).count(),
        "recovered":!state.recovered_facts.is_null(),"bridge_stderr":trace})
    );
    assert!(
        cleanup.is_ok(),
        "owned bridge did not stop after lifetime EOF"
    );
    assert!(state.fault_sent);
    assert!(!trace.contains("private-rotated"),"registration credentials never appear in diagnostics");
    if recover && failures>=3 {
        assert!(trace.contains("Core not reachable for registration after 3 attempts"));
        assert!(trace.contains("Core connection restored"));
    }
    assert_eq!(
        rows.iter().filter(|r| r.get("started").is_some()).count(),
        1
    );
    assert!(rows.iter().all(|r| r["herdr"] != true));
    assert!(
        rows.iter()
            .filter_map(|r| r["command"].as_str())
            .all(|command| command.starts_with("get_") || command == "get_commands"),
        "no input, queue clear or mutation is replayed: {rows:?}"
    );
    if recover {
        assert!(
            matches!(observation, Ok(None)),
            "{kind}: bridge/native must survive and re-register: {observation:?}; {trace}"
        );
        assert!(state.registrations >= 2);
        assert!(!state.recovered_facts.is_null());
        if fail_sync {
            assert_eq!(
                state.first_facts["data"]["agent"]["epoch"],
                state.recovered_facts["data"]["agent"]["epoch"]
            );
            assert_eq!(
                state.first_facts["incarnation"],
                state.recovered_facts["incarnation"]
            );
        }
    } else {
        assert!(
            matches!(observation, Ok(Some(status)) if !status.success()),
            "genuine refusal must terminate cleanly, not reconnect: {observation:?}"
        );
        assert_eq!(state.registrations, 1);
        assert!(state.recovered_facts.is_null());
    }
}

#[tokio::test]
async fn production_bridge_rides_through_remote_shutdown_unavailable() {
    wire_case("unavailable", false, true).await;
}
#[tokio::test]
async fn production_bridge_rides_through_remote_shutdown_timeout() {
    wire_case("timeout", false, true).await;
}
#[tokio::test]
async fn production_bridge_rides_through_hard_remote_first_sync_io() {
    wire_case("io", true, true).await;
}
#[tokio::test]
async fn production_bridge_reports_a_longer_outage_without_stopping_native() {
    wire_outage("unavailable",false,true,3).await;
}
#[tokio::test]
async fn production_bridge_recovers_adopted_credential_from_registration_error() {
    wire_case("durability_unconfirmed", false, true).await;
}
#[tokio::test]
async fn production_bridge_still_ends_on_genuine_remote_forbidden() {
    wire_case("forbidden", false, false).await;
}

async fn physical_backend(
    socket: &std::path::Path,
    resources: Vec<Value>,
) -> (Peer, vqro::rpc::IncomingReceiver) {
    let (peer, incoming, _) = vqro::client::connect(socket, "private-host-fixture")
        .await
        .unwrap();
    let generation = peer
        .call(
            "provider.register",
            json!({"name":"physical-host","instance":"physical-host-instance",
        "role":"backend","software":{"name":"private-fixture","version":"1"},"provider_version":"1",
        "capabilities":{"terminal.spawn":{"env":true}},"limits":{}}),
        )
        .await
        .unwrap()["generation"]
        .clone();
    peer.call(
        "provider.sync",
        json!({"generation":generation,"resources":resources,"final":true}),
    )
    .await
    .unwrap();
    (peer, incoming)
}
async fn physical_ready(core: &vqro::core::Shared) -> Value {
    tokio::time::timeout(Duration::from_secs(10), async {
        loop {
            {
                let c = core.lock().unwrap();
                if let Some(p) = c.providers.get("physical-runtime") {
                    if p.synced && p.health.borrow().connected {
                        if let Some(resource) = c.resources.values().find(|r| {
                            r.adapter == "physical-runtime"
                                && r.available
                                && r.provider_generation == p.generation
                        }) {
                            return resource.to_json();
                        }
                    }
                }
            }
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
    })
    .await
    .expect("production bridge did not publish fresh actual-Core facts")
}

#[tokio::test]
async fn production_bridge_actual_core_io_then_restart_preserves_the_native() {
    let root = tempfile::Builder::new()
        .prefix("pc")
        .tempdir_in("/tmp")
        .unwrap();
    let socket = root.path().join("s");
    let state = root.path().join("st");
    // No defaults and no embedder backend: only our explicit wire fixture exists.
    let core = vqro::server::start(
        socket.clone(),
        state.clone(),
        false,
        vqro::server::Backend::Extensions,
        None,
    )
    .unwrap();
    let failed = Arc::new(std::sync::atomic::AtomicBool::new(false));
    let injected = failed.clone();
    core.lock()
        .unwrap()
        .configure_identity_writer(Arc::new(move |path, bytes| {
            if bytes
                .windows(b"\"agent\"".len())
                .any(|part| part == b"\"agent\"")
                && !injected.swap(true, std::sync::atomic::Ordering::SeqCst)
            {
                return Err(std::io::Error::other("private first-runtime-inventory io").into());
            }
            vqro::store::write_atomic(path, bytes)
        }))
        .unwrap();
    let (backend, mut requests) = physical_backend(&socket, vec![]).await;
    let (viewer, _incoming, _) = vqro::client::connect(&socket, "private-controller")
        .await
        .unwrap();
    let caller = viewer.clone();
    let spawn = tokio::spawn(async move {
        caller
            .call(
                "resource.spawn",
                json!({"provider":"physical-host","bridge":true}),
            )
            .await
            .unwrap()
    });
    let (effect, args) = tokio::time::timeout(Duration::from_secs(5), async {
        loop {
            if let Some(Incoming::Request { id, method, params }) = requests.recv().await {
                assert_eq!(method, "effect.invoke");
                return (id, params["args"].clone());
            }
        }
    })
    .await
    .unwrap();
    let host =
        json!({"ref":"host","incarnation":"host-birth","kind":"terminal","state":"live","argv":[]});
    backend.respond(
        effect,
        Ok(json!({"outcome":"observed","data":{"facts":host}})),
    );
    spawn.await.unwrap();
    let script = root.path().join("native.py");
    let ledger = root.path().join("native.jsonl");
    let session = root.path().join("session.jsonl");
    std::fs::write(&script, NATIVE).unwrap();
    std::fs::write(
        &session,
        format!(
            "{}\n",
            json!({"type":"session","version":3,"id":"private-session","cwd":root.path()})
        ),
    )
    .unwrap();
    let mut command = Command::new(env!("CARGO_BIN_EXE_vqro-bridge-pi"));
    command
        .env_clear()
        .env("HOME", root.path())
        .env("PATH", "/usr/bin:/bin")
        .env("VQRO_SOCKET", &socket)
        .env(
            "VQRO_BRIDGE_TOKEN",
            args["env"]["VQRO_BRIDGE_TOKEN"].as_str().unwrap(),
        )
        .env("VQRO_EXTENSION_LIFETIME", "stdin")
        .env("NATIVE_LEDGER", &ledger)
        .env("NATIVE_SESSION_FILE", &session)
        .env("PI_CODING_AGENT_DIR", root.path())
        .current_dir(root.path())
        .args([
            "--name",
            "physical-runtime",
            "--instance",
            "native-instance",
            "--",
            test_python::python(),
            "-I",
        ])
        .arg(&script)
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(std::fs::File::create(root.path().join("bridge.stderr")).unwrap())
        .kill_on_drop(true);
    let mut bridge = command.spawn().unwrap();
    let lifetime = bridge.stdin.take();
    let before = physical_ready(&core).await;
    let old_epoch = core.lock().unwrap().epoch.clone();
    let rows_before: Vec<Value> = std::fs::read_to_string(&ledger)
        .unwrap()
        .lines()
        .map(|row| serde_json::from_str(row).unwrap())
        .collect();
    let pid = rows_before
        .iter()
        .find_map(|row| row["started"].as_u64())
        .unwrap();
    #[cfg(target_os = "linux")]
    let birth = std::fs::read_to_string(format!("/proc/{pid}/stat"))
        .unwrap()
        .rsplit_once(')')
        .unwrap()
        .1
        .split_whitespace()
        .nth(19)
        .unwrap()
        .to_string();
    vqro::server::shutdown(&core).await;
    backend.close();
    viewer.close();
    let alive_between = bridge.try_wait().unwrap().is_none();
    let restarted = vqro::server::start(
        socket.clone(),
        state,
        false,
        vqro::server::Backend::Extensions,
        None,
    )
    .unwrap();
    let (again, _incoming) = physical_backend(&socket, vec![host]).await;
    let after = physical_ready(&restarted).await;
    let new_epoch = restarted.lock().unwrap().epoch.clone();
    #[cfg(target_os = "linux")]
    let same_birth = std::fs::read_to_string(format!("/proc/{pid}/stat"))
        .unwrap()
        .rsplit_once(')')
        .unwrap()
        .1
        .split_whitespace()
        .nth(19)
        .unwrap()
        == birth;
    let alive_after = bridge.try_wait().unwrap().is_none();
    drop(lifetime);
    let stopped = tokio::time::timeout(Duration::from_secs(8), bridge.wait()).await;
    again.close();
    vqro::server::shutdown(&restarted).await;
    let rows: Vec<Value> = std::fs::read_to_string(&ledger)
        .unwrap()
        .lines()
        .map(|row| serde_json::from_str(row).unwrap())
        .collect();
    eprintln!(
        "ACTUAL_CORE_RECONNECT {}",
        json!({"identity_io_injected":failed.load(std::sync::atomic::Ordering::SeqCst),
        "old_epoch":old_epoch,"new_epoch":new_epoch,"native_pid":pid,"alive_between":alive_between,
        "alive_after":alive_after,"before":before,"after":after,"ledger":rows})
    );
    assert!(stopped.is_ok());
    assert!(failed.load(std::sync::atomic::Ordering::SeqCst));
    assert_ne!(old_epoch, new_epoch);
    assert!(alive_between && alive_after);
    #[cfg(target_os = "linux")]
    assert!(
        same_birth,
        "the same native process survives; PID reuse is not evidence"
    );
    assert_eq!(
        rows.iter()
            .filter(|row| row.get("started").is_some())
            .count(),
        1
    );
    assert!(rows
        .iter()
        .filter_map(|row| row["command"].as_str())
        .all(|command| command.starts_with("get_")));
    assert_eq!(before["id"], after["id"]);
    assert_eq!(before["incarnation"], after["incarnation"]);
    assert_eq!(
        before["data"]["agent"]["epoch"],
        after["data"]["agent"]["epoch"]
    );
}
