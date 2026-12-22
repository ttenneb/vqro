#![cfg(unix)] // Private transport/signal fixtures; product diagnostics stay platform-neutral.
//! A live peer answers hello only after the CLI's progress event releases the barrier.
use std::{process::Stdio, time::Duration};
use serde_json::{json, Value};
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};

const WAITING: &str = "vqro: still waiting for the core…";

fn command(root: &std::path::Path, socket: &std::path::Path, args: &[&str]) -> tokio::process::Command {
    let mut command = tokio::process::Command::new(env!("CARGO_BIN_EXE_vqro"));
    command.args(args).env_clear().env("HOME", root).env("VQRO_STATE_DIR", root.join("st"))
        .env("VQRO_SOCKET", socket).stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped()).kill_on_drop(true);
    command
}

async fn reply(writer: &mut tokio::net::unix::OwnedWriteHalf, request: &Value, result: Value) {
    writer.write_all(format!("{}\n", json!({"jsonrpc":"2.0","id":request["id"],"result":result})).as_bytes()).await.unwrap();
}

#[tokio::test]
async fn every_cli_entry_waits_for_hello_until_progress_releases_the_peer() {
    let mut waiting = Vec::new();
    let mut releases = Vec::new();
    for (args, method, result) in [
        (vec!["call", "workspace.snapshot"], "workspace.snapshot", json!({"private":true})),
        (vec!["run", "--legacy-interaction", "fixture"], "command.invoke", json!({"private":true})),
        (vec!["status"], "client.list", json!({"clients":[]})),
        (vec!["commands"], "command.list", json!({"commands":[],"total":0,"next_after":null})),
        (vec!["help", "fixture"], "command.list", json!({"commands":[{"name":"fixture"}],"total":1,"next_after":null})),
        (vec!["stop"], "core.shutdown", json!({"outcome":"accepted"})),
    ] {
        let root = tempfile::Builder::new().prefix("vh").tempdir_in("/tmp").unwrap();
        let socket = root.path().join("s");
        let listener = tokio::net::UnixListener::bind(&socket).unwrap();
        let (release, barrier) = tokio::sync::oneshot::channel();
        let peer = tokio::spawn(async move {
            let (stream, _) = listener.accept().await.unwrap();
            let (reader, mut writer) = stream.into_split();
            let mut lines = BufReader::new(reader).lines();
            let hello: Value = serde_json::from_str(&lines.next_line().await.unwrap().unwrap()).unwrap();
            assert_eq!(hello["method"], "hello");
            // No wall-clock sleep: only the observed stderr line permits hello to complete.
            barrier.await.unwrap();
            reply(&mut writer, &hello, json!({"server":"private"})).await;
            let request: Value = serde_json::from_str(&lines.next_line().await.unwrap().unwrap()).unwrap();
            assert_eq!(request["method"], method);
            reply(&mut writer, &request, result).await;
            assert!(lines.next_line().await.unwrap().is_none(), "no replay or extra request");
        });
        let mut child = command(root.path(), &socket, &args).spawn().unwrap();
        let mut stderr = BufReader::new(child.stderr.take().unwrap()).lines();
        let line = stderr.next_line().await.unwrap();
        assert_eq!(line.as_deref(), Some(WAITING), "{args:?}: old hello deadline must not fail a live peer");
        assert!(child.try_wait().unwrap().is_none());
        releases.push(release);
        waiting.push((root, args, child, stderr, peer));
    }
    // Stagger starts by progress events, then release every peer together. The first CLI remains
    // waiting through five later clients' progress events: a repeating notice would be detected.
    for release in releases { release.send(()).unwrap(); }
    for (_root, args, child, mut stderr, peer) in waiting {
        let output = child.wait_with_output().await.unwrap();
        let mut notices = vec![WAITING.to_owned()];
        while let Some(line) = stderr.next_line().await.unwrap() { notices.push(line); }
        assert!(output.status.success(), "{args:?}: {notices:?}");
        assert_eq!(notices, [WAITING], "exactly one stderr line, {args:?}");
        assert!(!output.stdout.is_empty(), "command completed, {args:?}");
        peer.await.unwrap();
    }
}

#[tokio::test]
async fn eof_before_hello_is_a_plain_error_without_a_deadline_or_retry() {
    for (delayed, observe_progress) in [(false, false), (true, true), (false, true)] {
        let root = tempfile::Builder::new().prefix("vh").tempdir_in("/tmp").unwrap();
        let socket = root.path().join("s");
        let listener = tokio::net::UnixListener::bind(&socket).unwrap();
        let mut child = command(root.path(), &socket, &["call", "workspace.snapshot"]).spawn().unwrap();
        let (stream, _) = listener.accept().await.unwrap();
        let mut reader = BufReader::new(stream);
        let mut hello = String::new();
        reader.read_line(&mut hello).await.unwrap();
        assert_eq!(serde_json::from_str::<Value>(&hello).unwrap()["method"], "hello");
        let mut stderr = BufReader::new(child.stderr.take().unwrap()).lines();
        let mut notices = 0;
        let mut early_line = None;
        if observe_progress {
            let line = stderr.next_line().await.unwrap().unwrap();
            assert_eq!(line, WAITING);
            if delayed { notices += 1; } else { early_line = Some(line); }
        }
        drop(reader); // EOF, not an elapsed deadline, ends the wait.
        let output = child.wait_with_output().await.unwrap();
        assert!(!output.status.success());
        let mut error = match early_line {
            Some(line) => line, // Event-controlled model of progress preceding an immediate close.
            None => stderr.next_line().await.unwrap().unwrap(),
        };
        // Even an immediate fixture close may follow progress if this task was descheduled.
        if error == WAITING {
            notices += 1;
            error = stderr.next_line().await.unwrap().unwrap();
        }
        assert!(notices <= 1, "at most one progress line, even before an immediate close");
        assert!(error.contains("disconnected") && error.contains("connection closed"), "{error}");
        assert!(!error.contains("timeout") && !error.contains("deadline"));
        assert!(stderr.next_line().await.unwrap().unwrap().starts_with("next: "));
        assert!(stderr.next_line().await.unwrap().is_none());
    }
}

// Background shell launches preserve SIG_IGN across exec. Exercise that environment
// explicitly: CPU load was incidental to the original gate rerun's lost SIGINT.
#[test]
fn ctrl_c_fixture_is_independent_of_the_launchers_signal_disposition() {
    use std::os::unix::process::CommandExt;
    let root = tempfile::tempdir().unwrap();
    let mut command = std::process::Command::new(std::env::current_exe().unwrap());
    command.args(["--exact", "ctrl_c_interrupts_a_live_hello_wait", "--nocapture"])
        .env_clear().env("HOME", root.path());
    // SAFETY: only this child's pre-exec signal disposition is changed.
    unsafe {
        command.pre_exec(|| {
            if libc::signal(libc::SIGINT, libc::SIG_IGN) == libc::SIG_ERR {
                return Err(std::io::Error::last_os_error());
            }
            Ok(())
        });
    }
    assert!(command.status().unwrap().success());
}

#[tokio::test]
async fn ctrl_c_interrupts_a_live_hello_wait() {
    let root = tempfile::Builder::new().prefix("vh").tempdir_in("/tmp").unwrap();
    let socket = root.path().join("s");
    let listener = tokio::net::UnixListener::bind(&socket).unwrap();
    let mut launch = command(root.path(), &socket, &["call", "workspace.snapshot"]);
    // Model a foreground terminal command, not a shell-backgrounded gate inheriting
    // SIG_IGN. Exec preserves ignored signals; the progress event cannot fix that.
    // SAFETY: this runs only in our own pre-exec child and uses a signal-safe call.
    unsafe {
        launch.pre_exec(|| {
            if libc::signal(libc::SIGINT, libc::SIG_DFL) == libc::SIG_ERR {
                return Err(std::io::Error::last_os_error());
            }
            Ok(())
        });
    }
    let mut child = launch.spawn().unwrap();
    let (_stream, _) = listener.accept().await.unwrap();
    let mut stderr = BufReader::new(child.stderr.take().unwrap()).lines();
    assert_eq!(stderr.next_line().await.unwrap().as_deref(), Some(WAITING));
    // SAFETY: signal only this test's still-running child, whose handle is retained until wait.
    assert_eq!(unsafe { libc::kill(child.id().unwrap() as libc::pid_t, libc::SIGINT) }, 0);
    let status = tokio::time::timeout(Duration::from_secs(5), child.wait()).await.expect("Ctrl-C ends wait").unwrap();
    use std::os::unix::process::ExitStatusExt;
    assert_eq!(status.signal(), Some(libc::SIGINT));
    assert!(stderr.next_line().await.unwrap().is_none());
}
