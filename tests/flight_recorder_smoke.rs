//! Private subprocess smoke: domain outcomes, privacy, retained CLI data and actual legacy sinks.
//! Positive core-event admission is proved by the paused-worker library fixture, not assumed here.
#![cfg(unix)]
#[path = "support/python.rs"]
mod test_python;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    fs,
    io::{BufRead, BufReader, Write},
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    sync::mpsc,
    time::{Duration, Instant},
};
use vqro::{
    client, event_log,
    send_timing::{Layer, Stage, Trace},
};
const SECRETS: [&str; 4] = [
    "PLANTED-TRANSACTION-VALUE",
    "PLANTED-KEY-NAME",
    "/fixture/private/PLANTED-PATH",
    "PLANTED-NOTE",
];
struct Process(Child);
impl Drop for Process {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}
fn private_output(path: &Path) -> fs::File {
    use std::os::unix::fs::OpenOptionsExt;
    fs::OpenOptions::new()
        .create(true)
        .truncate(true)
        .write(true)
        .mode(0o600)
        .open(path)
        .unwrap()
}
fn command(root: &Path) -> Command {
    let mut cmd = Command::new(env!("CARGO_BIN_EXE_vqro"));
    cmd.env_clear()
        .env("HOME", root.join("home"))
        .env("PATH", std::env::var_os("PATH").unwrap())
        .env("VQRO_STATE_DIR", root.join("state"))
        .env("VQRO_SOCKET", root.join("core.sock"))
        .env("VQRO_EXTENSIONS_DIR", root.join("extensions"))
        .env("VQRO_EVENT_LOG", "1")
        .env("XDG_RUNTIME_DIR", root.join("runtime"))
        .env("HC_SOCKET", root.join("hc.sock"))
        .env("HC_SESSION", "private-flight-recorder")
        .env("VQRO_HERDR", "[\"/bin/false\"]")
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    cmd
}
fn query(root: &Path, state: &Path, args: &[&str], name: &str) -> Vec<Value> {
    let output = command(root)
        .args(["logs", "--state-dir"])
        .arg(state)
        .arg("--json")
        .args(args)
        .output()
        .unwrap();
    private_output(&root.join(format!("{name}.stdout")))
        .write_all(&output.stdout)
        .unwrap();
    private_output(&root.join(format!("{name}.stderr")))
        .write_all(&output.stderr)
        .unwrap();
    assert!(output.status.success(), "CLI query failed");
    output
        .stdout
        .split(|b| *b == b'\n')
        .filter(|line| !line.is_empty())
        .map(|line| serde_json::from_slice(line).unwrap())
        .collect()
}
fn follow(
    root: &Path,
    args: &[&str],
) -> (Process, mpsc::Receiver<String>, std::thread::JoinHandle<()>) {
    let mut process = Process(
        command(root)
            .args(["logs", "--follow", "--json"])
            .args(args)
            .stderr(private_output(&root.join("follow.stderr")))
            .spawn()
            .unwrap(),
    );
    let stdout = process.0.stdout.take().unwrap();
    let (tx, rx) = mpsc::channel();
    let mut capture = private_output(&root.join("follow.stdout"));
    let reader = std::thread::spawn(move || {
        for line in BufReader::new(stdout).lines() {
            let Ok(line) = line else {
                break;
            };
            writeln!(capture, "{line}").unwrap();
            if tx.send(line).is_err() {
                break;
            }
        }
    });
    (process, rx, reader)
}
fn walk(root: &Path) -> Vec<PathBuf> {
    let mut files = vec![];
    for entry in fs::read_dir(root).unwrap() {
        let entry = entry.unwrap();
        if entry.file_type().unwrap().is_dir() {
            files.extend(walk(&entry.path()));
        } else if entry.file_type().unwrap().is_file() {
            files.push(entry.path());
        }
    }
    files
}
fn legacy_command(root: &Path) -> Command {
    let mut cmd = Command::new(std::env::current_exe().unwrap());
    cmd.env_clear()
        .env("HOME", root.join("home"))
        .env("FLIGHT_RECORDER_FIXTURE", root)
        .env("VQRO_STATE_DIR", root.join("state"))
        .env("VQRO_BRIDGE_TIMING_DIR", root.join("host"))
        .args(["--exact", "legacy_timing_child", "--ignored"])
        .stdout(private_output(&root.join("legacy.stdout")))
        .stderr(private_output(&root.join("legacy.stderr")));
    cmd
}
#[test]
#[ignore = "subprocess-only timing fixture, invoked by integrated_core_cli_privacy_and_legacy_smoke"]
fn legacy_timing_child() {
    let root =
        PathBuf::from(std::env::var_os("FLIGHT_RECORDER_FIXTURE").expect("private fixture only"));
    let complete = |path: &Path| {
        fs::read(path)
            .ok()
            .map(|bytes| bytes.iter().filter(|b| **b == b'\n').count())
            .unwrap_or(0)
    };
    let bridge_path = root.join("host/bridge-timing.log");
    let client_path = root.join("state/client-timing.log");
    let old_bridge = complete(&bridge_path);
    let old_client = complete(&client_path);
    let send = "fixture-send-id";
    let correlation = format!("vqro-send:{:x}", Sha256::digest(send.as_bytes()));
    let mut bridge = Trace::for_pi("fixture-delivery-id", Some(&correlation));
    let mut client = Trace::new(Layer::Client, send);
    // Induce one slow observation; this is not a latency/nonblocking proof.
    std::thread::sleep(Duration::from_millis(1100));
    bridge.mark(Stage::Ack);
    client.mark(Stage::Reply);
    bridge.finish();
    client.finish();
    let deadline = Instant::now() + Duration::from_secs(10);
    while complete(&bridge_path) <= old_bridge || complete(&client_path) <= old_client {
        assert!(Instant::now() < deadline, "legacy persistence guard");
        std::thread::sleep(Duration::from_millis(5));
    }
}
#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn integrated_core_cli_privacy_and_legacy_smoke() {
    use std::os::unix::fs::PermissionsExt;
    let root = tempfile::Builder::new()
        .prefix("fr-smoke-")
        .tempdir()
        .unwrap();
    fs::set_permissions(root.path(), fs::Permissions::from_mode(0o700)).unwrap();
    for name in ["home", "state", "extensions", "runtime", "host"] {
        fs::create_dir(root.path().join(name)).unwrap();
    }
    let state = root.path().join("state");
    let socket = root.path().join("core.sock");
    let mut core = Process(
        command(root.path())
            .args(["serve", "--fake"])
            .stdout(Stdio::null())
            .stderr(private_output(&root.path().join("core.stderr")))
            .spawn()
            .unwrap(),
    );
    let deadline = Instant::now() + Duration::from_secs(30);
    let (peer, _incoming, hello) = loop {
        if let Ok(connection) =
            client::connect_as(&socket, "flight-recorder-smoke", "fixture-principal").await
        {
            break connection;
        }
        assert!(
            core.0.try_wait().unwrap().is_none(),
            "private core exited before hello"
        );
        assert!(Instant::now() < deadline, "private hello guard");
        tokio::time::sleep(Duration::from_millis(10)).await;
    };
    let since = event_log::now_ms();
    let key = format!("doc/{}", SECRETS[1]);
    let committed=peer.call("workspace.apply",json!({"ops":[{"op":"set","key":key,"value":{"value":SECRETS[0],"path":SECRETS[2]}}],"note":SECRETS[3]})).await.unwrap();
    assert!(committed["txn"].as_u64().is_some());
    let spawned = peer
        .call("resource.spawn", json!({"argv":["fake-not-executed"]}))
        .await
        .unwrap();
    assert!(spawned["resource"]["id"].is_string());
    let script =
        Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/flight_recorder_extension.py");
    let specification = json!({"argv":[test_python::python(),script]});
    peer.call(
        "workspace.apply",
        json!({"ops":[{"op":"set","key":"extension/recorder-fixture","value":specification}]}),
    )
    .await
    .unwrap();
    while !fs::read_to_string(state.join("ext-recorder-fixture.log"))
        .is_ok_and(|text| text.contains("fixture-ready"))
    {
        assert!(
            Instant::now() < deadline,
            "native extension readiness guard"
        );
        tokio::time::sleep(Duration::from_millis(10)).await;
    }
    let mut disabled = specification;
    disabled["enabled"] = json!(false);
    peer.call(
        "workspace.apply",
        json!({"ops":[{"op":"set","key":"extension/recorder-fixture","value":disabled}]}),
    )
    .await
    .unwrap();
    loop {
        let list = peer.call("extension.list", json!({})).await.unwrap();
        if list["extensions"]["recorder-fixture"]["status"] == "stopped" {
            break;
        }
        assert!(Instant::now() < deadline, "native extension stop guard");
        tokio::time::sleep(Duration::from_millis(10)).await;
    }
    let observation = json!({"kind":"message.report","level":"info","source":"bridge","source_instance":hello["epoch"],"source_seq":1,"ts_unix_ms":event_log::now_ms(),"trace":"fixture-follow-trace","stage":"reported"});
    peer.notify("logs.emit", observation.clone());
    let mut denied = observation;
    denied["source_seq"] = json!(2);
    denied["data"] = json!({(SECRETS[1]):SECRETS[0],"path":SECRETS[2],"note":SECRETS[3]});
    peer.notify("logs.emit", denied);
    peer.call("workspace.snapshot", json!({})).await.unwrap();
    // Never retry a domain operation or count a best-effort record as admission proof here.
    peer.call("core.shutdown", json!({})).await.unwrap();
    peer.close();
    while core.0.try_wait().unwrap().is_none() {
        assert!(Instant::now() < deadline, "core stop guard");
        tokio::time::sleep(Duration::from_millis(10)).await;
    }
    let until = event_log::now_ms();
    for record in query(
        root.path(),
        &state,
        &["--since", &since.to_string(), "--until", &until.to_string()],
        "time-filter",
    ) {
        let at = record["ts_unix_ms"].as_u64().unwrap();
        assert!((since..=until).contains(&at));
    }
    for record in query(
        root.path(),
        &state,
        &["--kind", "message.report", "--id", "fixture-follow-trace"],
        "kind-id-filter",
    ) {
        assert_eq!(record["kind"], "message.report");
        assert_eq!(
            record["trace"],
            event_log::digest("fixture-follow-trace").unwrap().text()
        );
    }
    assert!(legacy_command(root.path()).status().unwrap().success());
    let host = root.path().join("host");
    let host_text = host.to_str().unwrap();
    let (follower, rx, reader) = follow(
        root.path(),
        &[
            "--source",
            "bridge",
            "--state-dir",
            host_text,
            "--limit",
            "1",
        ],
    );
    let first: Value =
        serde_json::from_str(&rx.recv_timeout(Duration::from_secs(30)).unwrap()).unwrap();
    assert!(legacy_command(root.path()).status().unwrap().success());
    let second: Value =
        serde_json::from_str(&rx.recv_timeout(Duration::from_secs(30)).unwrap()).unwrap();
    assert!(second["ts_unix_ms"].as_u64().unwrap() > first["ts_unix_ms"].as_u64().unwrap());
    drop(follower);
    reader.join().unwrap();
    let bridge = query(
        root.path(),
        &host,
        &[
            "--source",
            "bridge",
            "--since",
            &since.to_string(),
            "--id",
            "fixture-delivery-id",
        ],
        "bridge-filter",
    );
    let client = query(
        root.path(),
        &state,
        &["--source", "client", "--since", &since.to_string()],
        "client-filter",
    );
    assert_eq!(bridge.len(), 2);
    assert_eq!(client.len(), 2);
    assert_eq!(client[0]["send"], bridge[0]["send"]);
    let persisted: Value =
        serde_json::from_slice(&fs::read(state.join("workspace.json")).unwrap()).unwrap();
    let history_path=state.join(format!("workspace.json.history-{}.jsonl",persisted["history_log"]["generation"].as_str().unwrap()));
    let history=fs::read_to_string(&history_path).unwrap();
    let authoritative=format!("{persisted}{history}");
    for secret in SECRETS {
        assert!(
            authoritative.contains(secret),
            "authoritative store/history must preserve {secret}"
        );
    }
    assert_eq!(persisted["history"],json!([]));
    assert!(history.contains(SECRETS[3]));
    assert_eq!(history_path.metadata().unwrap().permissions().mode() & 0o777,0o600);
    for path in walk(root.path()) {
        if path == state.join("workspace.json") || path==history_path {
            continue;
        }
        let bytes = fs::read(&path).unwrap();
        for secret in SECRETS {
            assert!(
                !bytes
                    .windows(secret.len())
                    .any(|part| part == secret.as_bytes()),
                "diagnostic/output leak"
            );
        }
        let name = path.file_name().unwrap().to_string_lossy();
        if name.starts_with("events.jsonl")
            || name == ".events.lock"
            || name.starts_with("bridge-timing.log")
            || name.starts_with("client-timing.log")
        {
            assert_eq!(path.metadata().unwrap().permissions().mode() & 0o777, 0o600);
        }
    }
    assert_eq!(
        root.path().metadata().unwrap().permissions().mode() & 0o077,
        0,
        "other outputs stay in a private root"
    );
}
