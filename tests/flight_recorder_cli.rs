//! Pure file fixtures: no core/backend/real user state, even with inherited endpoint variables.
use serde_json::{Value, json};
use std::{
    fs,
    io::{BufRead, BufReader, Write},
    process::{Child, Command, Stdio},
    sync::mpsc,
    time::Duration,
};

fn cli(root: &std::path::Path) -> Command {
    let mut cmd = Command::new(env!("CARGO_BIN_EXE_vqro"));
    cmd.env_clear()
        .env("HOME", root)
        .env("LOCALAPPDATA", root)
        .env("VQRO_SOCKET_SOURCE", "terminal")
        .env("VQRO_SOCKET", "not-a-valid-or-running-endpoint")
        .env("VQRO_STATE_DIR", root.join("ignored-root"))
        .args(["logs", "--state-dir"])
        .arg(root)
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    cmd
}
fn record(seq: u64) -> Value {
    let epoch = "0123456789abcdef0123456789abcdef";
    json!({"v":1,"kind":"message.admit","level":"info","ts_unix_ms":seq,"received_unix_ms":seq,"core_epoch":epoch,"source":"bridge","source_instance":epoch,"source_seq":seq,"event_id":format!("{epoch}:{seq}"),"writer":format!("h:{}","a".repeat(64)),"writer_category":"client"})
}
fn line(seq: u64) -> String {
    format!("{}\n", record(seq))
}
struct Process(Child);
impl Drop for Process {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

#[test]
fn offline_json_reads_only_selected_root_and_never_starts_core() {
    let root = tempfile::tempdir().unwrap();
    fs::write(
        root.path().join("events.jsonl"),
        format!("{}{}", line(1), line(2)),
    )
    .unwrap();
    let output = cli(root.path())
        .args([
            "--json",
            "--since",
            "2",
            "--limit",
            "1",
            "--event-source",
            "bridge",
        ])
        .output()
        .unwrap();
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    assert_eq!(
        serde_json::from_slice::<Value>(&output.stdout).unwrap(),
        record(2)
    );
    assert!(!root.path().join("serve.pid").exists());
    assert!(!root.path().join("ignored-root").exists());
    assert_eq!(fs::read_dir(root.path()).unwrap().count(), 1);
    let missing = root.path().join("missing");
    let output = cli(&missing).output().unwrap();
    assert!(output.status.success());
    assert!(output.stdout.is_empty());
    assert!(!missing.exists());
}
#[test]
fn legacy_source_is_explicit_and_serve_log_is_unchanged() {
    let root = tempfile::tempdir().unwrap();
    let path = root.path().join("serve.log");
    let original = "vqro: slow_commit total_ms=1234 ts_unix_ms=1000 conn=9 req=71\n";
    fs::write(&path, original).unwrap();
    let before = fs::metadata(&path).unwrap().modified().unwrap();
    let output = cli(root.path())
        .args([
            "--source", "serve", "--json", "--id", "req:71", "--since", "1000",
        ])
        .output()
        .unwrap();
    assert!(output.status.success());
    assert_eq!(
        serde_json::from_slice::<Value>(&output.stdout).unwrap()["total_ms"],
        1234
    );
    assert_eq!(fs::read_to_string(&path).unwrap(), original);
    assert_eq!(fs::metadata(&path).unwrap().modified().unwrap(), before);
    let output = cli(root.path())
        .args(["--source", "bridge", "--agent", "resource-id"])
        .output()
        .unwrap();
    assert!(!output.status.success());
    assert!(String::from_utf8_lossy(&output.stderr).contains("legacy timing has no"));
}
#[test]
fn real_cli_follow_reopens_after_rename_without_replaying_history() {
    let root = tempfile::tempdir().unwrap();
    let path = root.path().join("events.jsonl");
    fs::write(&path, line(1)).unwrap();
    let mut process = Process(
        cli(root.path())
            .args(["--follow", "--json"])
            .spawn()
            .unwrap(),
    );
    let stdout = process.0.stdout.take().unwrap();
    let (tx, rx) = mpsc::channel();
    let reader = std::thread::spawn(move || {
        for line in BufReader::new(stdout).lines() {
            let Ok(line) = line else {
                break;
            };
            if tx.send(line).is_err() {
                break;
            }
        }
    });
    let next = || {
        serde_json::from_str::<Value>(
            &rx.recv_timeout(Duration::from_secs(10))
                .expect("bounded follow output deadline"),
        )
        .unwrap()
    };
    assert_eq!(next(), record(1));
    let mut file = fs::OpenOptions::new().append(true).open(&path).unwrap();
    file.write_all(line(2).as_bytes()).unwrap();
    drop(file);
    fs::rename(&path, root.path().join("events.jsonl.1")).unwrap();
    fs::write(&path, line(3)).unwrap();
    assert_eq!(next(), record(2));
    assert_eq!(next(), record(3));
    assert!(rx.recv_timeout(Duration::from_millis(350)).is_err());
    drop(process); // Terminates only this private CLI, not any core or backend.
    reader.join().unwrap();
}
#[cfg(unix)]
#[test]
fn prefix_preserving_truncation_announces_restart_before_any_repeated_json_line() {
    use std::os::{fd::OwnedFd, unix::net::UnixStream};
    let root = tempfile::tempdir().unwrap();
    let path = root.path().join("events.jsonl");
    let first = line(1);
    fs::write(&path, format!("{first}{}", line(2))).unwrap();
    // One shared destination proves stderr notice ordering relative to stdout records.
    let (receiver, sender) = UnixStream::pair().unwrap();
    let output = fs::File::from(OwnedFd::from(sender));
    let process = Process(
        cli(root.path())
            .args(["--follow", "--json"])
            .stdout(Stdio::from(output.try_clone().unwrap()))
            .stderr(Stdio::from(output))
            .spawn()
            .unwrap(),
    );
    let (tx, rx) = mpsc::channel();
    let reader = std::thread::spawn(move || {
        for line in BufReader::new(receiver).lines() {
            let Ok(line) = line else {
                break;
            };
            if tx.send(line).is_err() {
                break;
            }
        }
    });
    let next = || {
        rx.recv_timeout(Duration::from_secs(10))
            .expect("bounded fixture output guard")
    };
    assert_eq!(serde_json::from_str::<Value>(&next()).unwrap(), record(1));
    assert_eq!(serde_json::from_str::<Value>(&next()).unwrap(), record(2));
    fs::OpenOptions::new()
        .write(true)
        .open(&path)
        .unwrap()
        .set_len(first.len() as u64)
        .unwrap();
    assert_eq!(
        next(),
        "vqro logs: events.jsonl was truncated; reading it again from the start; earlier lines may repeat"
    );
    assert_eq!(serde_json::from_str::<Value>(&next()).unwrap(), record(1));
    assert!(
        rx.recv_timeout(Duration::from_millis(350)).is_err(),
        "one notice and one reread only"
    );
    fs::OpenOptions::new()
        .append(true)
        .open(&path)
        .unwrap()
        .write_all(line(0).as_bytes())
        .unwrap();
    assert_eq!(serde_json::from_str::<Value>(&next()).unwrap(), record(0));
    drop(process);
    reader.join().unwrap();
}
#[test]
fn limits_times_and_human_output_are_explicit() {
    let root = tempfile::tempdir().unwrap();
    fs::write(root.path().join("events.jsonl"), line(1)).unwrap();
    for params in [
        ["--limit", "0"],
        ["--limit", "1001"],
        ["--since", "2026-12-18T17:00:00"],
    ] {
        assert!(!cli(root.path()).args(params).status().unwrap().success());
    }
    let output = cli(root.path()).output().unwrap();
    assert!(output.status.success());
    assert!(String::from_utf8_lossy(&output.stdout).contains("(local) bridge message.admit"));
}
