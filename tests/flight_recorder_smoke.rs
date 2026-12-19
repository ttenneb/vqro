//! Repeatable slice-3 integration over a fresh private core and real offline CLI.
//! Run with `cargo test --test flight_recorder_smoke` after building the current checkout.
#![cfg(unix)] // Native Windows/macOS qualification is not claimed by this Linux fixture.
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
fn records(state: &Path) -> Vec<Value> {
    let mut out = vec![];
    for generation in (0..4).rev() {
        let file = state.join(if generation == 0 {
            "events.jsonl".into()
        } else {
            format!("events.jsonl.{generation}")
        });
        if let Ok(bytes) = fs::read(file) {
            out.extend(
                bytes
                    .split(|b| *b == b'\n')
                    .filter_map(|line| serde_json::from_slice::<Value>(line).ok()),
            );
        }
    }
    out
}
async fn until(mut observed: impl FnMut() -> bool) {
    let deadline = Instant::now() + Duration::from_secs(30);
    while !observed() {
        assert!(
            Instant::now() < deadline,
            "private fixture observation deadline"
        );
        tokio::time::sleep(Duration::from_millis(10)).await;
    }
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
    name: &str,
) -> (Process, mpsc::Receiver<String>, std::thread::JoinHandle<()>) {
    let mut process = Process(
        command(root)
            .args(["logs", "--follow", "--json"])
            .args(args)
            .stderr(private_output(&root.join(format!("{name}.stderr"))))
            .spawn()
            .unwrap(),
    );
    let stdout = process.0.stdout.take().unwrap();
    let (tx, rx) = mpsc::channel();
    let mut capture = private_output(&root.join(format!("{name}.stdout")));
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

#[test]
#[ignore = "private subprocess fixture invoked by integrated_core_cli_privacy_and_legacy_smoke"]
fn legacy_timing_child() {
    let root =
        PathBuf::from(std::env::var_os("FLIGHT_RECORDER_FIXTURE").expect("private fixture only"));
    let send = "fixture-send-id";
    let correlation = format!("vqro-send:{:x}", Sha256::digest(send.as_bytes()));
    let mut bridge = Trace::for_pi("fixture-delivery-id", Some(&correlation));
    let mut client = Trace::new(Layer::Client, send);
    // Deliberately induce one slow observation; this is not a timing/nonblocking proof.
    std::thread::sleep(Duration::from_millis(1100));
    bridge.mark(Stage::Ack);
    client.mark(Stage::Reply);
    bridge.finish();
    client.finish();
    let deadline = Instant::now() + Duration::from_secs(10);
    let complete =
        |path: &Path| fs::read(path).is_ok_and(|bytes| !bytes.is_empty() && bytes.ends_with(b"\n"));
    while !complete(&root.join("host/bridge-timing.log"))
        || !complete(&root.join("state/client-timing.log"))
    {
        assert!(
            Instant::now() < deadline,
            "legacy worker persistence deadline"
        );
        std::thread::sleep(Duration::from_millis(5));
    }
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn integrated_core_cli_privacy_and_legacy_smoke() {
    let root = tempfile::Builder::new()
        .prefix("fr-smoke-")
        .tempdir()
        .unwrap();
    {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(root.path(), fs::Permissions::from_mode(0o700)).unwrap();
    }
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
        assert!(Instant::now() < deadline, "private core hello deadline");
        tokio::time::sleep(Duration::from_millis(10)).await;
    };
    let epoch = hello["epoch"].as_str().unwrap();
    until(|| !records(&state).is_empty()).await;
    let (timeline, timeline_rx, timeline_thread) =
        follow(root.path(), &["--limit", "1"], "timeline-follow");
    let _: Value =
        serde_json::from_str(&timeline_rx.recv_timeout(Duration::from_secs(30)).unwrap()).unwrap();
    let since = event_log::now_ms();
    let key = format!("doc/{}", SECRETS[1]);
    let committed=peer.call("workspace.apply",json!({"ops":[{"op":"set","key":key,"value":{"value":SECRETS[0],"path":SECRETS[2]}}],"note":SECRETS[3]})).await.unwrap();
    let spawned = peer
        .call(
            "resource.spawn",
            json!({"argv":["fake-fixture-not-executed"]}),
        )
        .await
        .unwrap();
    assert!(spawned["resource"]["id"].is_string());
    let fixture =
        Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/flight_recorder_extension.py");
    peer.call("workspace.apply",json!({"ops":[{"op":"set","key":"extension/recorder-fixture","value":{"argv":[test_python::python(),fixture]}}]})).await.unwrap();
    until(|| {
        records(&state)
            .iter()
            .any(|r| r["kind"] == "extension.start")
    })
    .await;
    until(|| {
        fs::read_to_string(state.join("ext-recorder-fixture.log"))
            .is_ok_and(|text| text.contains("fixture-ready"))
    })
    .await;
    peer.call("workspace.apply",json!({"ops":[{"op":"set","key":"extension/recorder-fixture","value":{"enabled":false,"argv":[test_python::python(),fixture]}}]})).await.unwrap();
    until(|| {
        records(&state)
            .iter()
            .any(|r| r["kind"] == "extension.exit")
    })
    .await;
    let emit = |sequence, kind: &str, trace: &str| json!({"kind":kind,"level":"info","source":"bridge","source_instance":epoch,"source_seq":sequence,"ts_unix_ms":event_log::now_ms(),"trace":trace,"stage":"reported","outcome":"observed"});
    peer.notify(
        "logs.emit",
        emit(1, "message.report", "fixture-follow-trace"),
    );
    let mut denied = emit(2, "message.send", "safe-denied-trace");
    denied["data"] = json!({(SECRETS[1]):SECRETS[0],"path":SECRETS[2],"note":SECRETS[3]});
    peer.notify("logs.emit", denied);
    peer.call("workspace.snapshot", json!({})).await.unwrap(); // RPC read barrier after notifications.
    until(|| {
        records(&state)
            .iter()
            .any(|r| r["kind"] == "message.report")
    })
    .await;
    let expected = [
        "transaction.commit",
        "effect.result",
        "extension.start",
        "extension.exit",
        "message.report",
    ];
    let mut followed = std::collections::BTreeSet::new();
    while !expected.iter().all(|kind| followed.contains(*kind)) {
        let observed: Value =
            serde_json::from_str(&timeline_rx.recv_timeout(Duration::from_secs(30)).unwrap())
                .unwrap();
        followed.insert(observed["kind"].as_str().unwrap().to_owned());
    }
    drop(timeline);
    timeline_thread.join().unwrap();
    let until_ms = event_log::now_ms();
    let all = query(
        root.path(),
        &state,
        &[
            "--since",
            &since.to_string(),
            "--until",
            &until_ms.to_string(),
        ],
        "time-filter",
    );
    for kind in [
        "transaction.commit",
        "effect.result",
        "extension.start",
        "extension.exit",
        "message.report",
    ] {
        assert!(all.iter().any(|r| r["kind"] == kind), "missing {kind}");
    }
    assert!(all.iter().any(|r| r["txn"] == committed["txn"]));
    let started = all.iter().find(|r| r["kind"] == "extension.start").unwrap();
    assert_eq!(
        started["extension"],
        event_log::digest("recorder-fixture").unwrap().text()
    );
    assert!(started["generation"].as_u64().is_some());
    let transaction_ref = format!("txn:{epoch}:{}", committed["txn"].as_u64().unwrap());
    assert_eq!(
        query(
            root.path(),
            &state,
            &["--kind", "transaction.commit", "--id", &transaction_ref],
            "transaction-filter"
        )
        .len(),
        1
    );
    let effect = all.iter().find(|r| r["kind"] == "effect.result").unwrap();
    let effect_ref = format!("effect:{epoch}:{}", effect["effect"].as_str().unwrap());
    assert_eq!(
        query(
            root.path(),
            &state,
            &["--kind", "effect.result", "--id", &effect_ref],
            "effect-filter"
        )
        .len(),
        1
    );
    let only = query(
        root.path(),
        &state,
        &["--kind", "message.report", "--id", "fixture-follow-trace"],
        "id-kind-filter",
    );
    assert_eq!(only.len(), 1);
    assert_eq!(
        only[0]["trace"],
        event_log::digest("fixture-follow-trace").unwrap().text()
    );
    let (follower, rx, reader) = follow(
        root.path(),
        &["--kind", "message.report", "--limit", "1"],
        "follow",
    );
    let first: Value =
        serde_json::from_str(&rx.recv_timeout(Duration::from_secs(30)).unwrap()).unwrap();
    peer.notify(
        "logs.emit",
        emit(3, "message.report", "fixture-follow-trace"),
    );
    let second: Value =
        serde_json::from_str(&rx.recv_timeout(Duration::from_secs(30)).unwrap()).unwrap();
    assert_ne!(first["event_id"], second["event_id"]);
    drop(follower);
    reader.join().unwrap();
    let mut legacy = Command::new(std::env::current_exe().unwrap());
    legacy
        .env_clear()
        .env("HOME", root.path().join("home"))
        .env("FLIGHT_RECORDER_FIXTURE", root.path())
        .env("VQRO_STATE_DIR", &state)
        .env("VQRO_BRIDGE_TIMING_DIR", root.path().join("host"))
        .args(["--exact", "legacy_timing_child", "--ignored"])
        .stdout(private_output(&root.path().join("legacy.stdout")))
        .stderr(private_output(&root.path().join("legacy.stderr")));
    assert!(legacy.status().unwrap().success());
    let bridge = query(
        root.path(),
        &root.path().join("host"),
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
    assert_eq!(bridge.len(), 1);
    assert!(bridge[0]["ack_ms"].as_u64().unwrap() >= 1000);
    let client = query(
        root.path(),
        &state,
        &["--source", "client", "--since", &since.to_string()],
        "client-filter",
    );
    assert_eq!(client.len(), 1);
    assert_eq!(client[0]["send"], bridge[0]["send"]);
    peer.call("core.shutdown", json!({})).await.unwrap();
    peer.close();
    until(|| core.0.try_wait().unwrap().is_some()).await;
    let history =
        serde_json::from_slice::<Value>(&fs::read(state.join("workspace.json")).unwrap()).unwrap();
    let authoritative = history.to_string();
    for secret in SECRETS {
        assert!(
            authoritative.contains(secret),
            "authoritative store/history must preserve {secret}"
        );
    }
    assert!(
        history["history"].to_string().contains(SECRETS[3]),
        "the note remains authoritative history"
    );
    for path in walk(root.path()) {
        if path == state.join("workspace.json") {
            continue;
        }
        let bytes = fs::read(&path).unwrap();
        for secret in SECRETS {
            assert!(
                !bytes
                    .windows(secret.len())
                    .any(|part| part == secret.as_bytes()),
                "diagnostic leak into {}",
                path.file_name().unwrap().to_string_lossy()
            );
        }
        let name = path.file_name().unwrap().to_string_lossy();
        if name.starts_with("events.jsonl")
            || name == ".events.lock"
            || name.starts_with("bridge-timing.log")
        {
            use std::os::unix::fs::PermissionsExt;
            assert_eq!(
                path.metadata().unwrap().permissions().mode() & 0o777,
                0o600,
                "new diagnostic file must be owner-only"
            );
        }
    }
    use std::os::unix::fs::PermissionsExt;
    assert_eq!(
        root.path().metadata().unwrap().permissions().mode() & 0o077,
        0,
        "legacy client/output files remain confined in a private root; their legacy umask policy is not reclassified as 0600"
    );
}
