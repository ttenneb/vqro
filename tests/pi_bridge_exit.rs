//! Credential-free fake native, no core, account, model or real session.
use std::process::Stdio;
use std::time::Duration;
use tokio::process::Command;

async fn bridge(mode: &str) -> std::process::Output {
    let root = tempfile::tempdir().unwrap();
    let mut command = Command::new(env!("CARGO_BIN_EXE_vqro-bridge-pi"));
    command.env_clear().env("HOME", root.path()).env("PATH", std::env::var_os("PATH").unwrap())
        .env("VQRO_SOCKET", root.path().join("absent.sock")).env("VQRO_BRIDGE_TOKEN", "fixture-not-a-credential")
        .current_dir(root.path()).args(["--", "python3", concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fixtures/pi_exit.py"), mode])
        .stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped()).kill_on_drop(true);
    tokio::time::timeout(Duration::from_secs(12), command.output()).await.unwrap().unwrap()
}

#[tokio::test]
async fn native_exit_23_after_completed_turn_is_not_bridge_success() {
    let output = bridge("exit23").await;
    assert_eq!(output.status.code(), Some(23), "{}", String::from_utf8_lossy(&output.stderr));
    assert!(String::from_utf8_lossy(&output.stderr).contains("classification=native_nonzero native_exit=23"));
}
#[tokio::test]
async fn native_clean_exit_remains_success() {
    let output = bridge("clean").await;
    assert!(output.status.success(), "{}", String::from_utf8_lossy(&output.stderr));
    assert!(String::from_utf8_lossy(&output.stderr).contains("classification=native_clean native_exit=0"));
}
#[cfg(unix)]
#[tokio::test]
async fn native_signal_is_nonzero_and_not_clean_exit() {
    let output = bridge("signal").await;
    assert_eq!(output.status.code(), Some(71));
    assert!(String::from_utf8_lossy(&output.stderr).contains("classification=native_signal native_exit=unavailable"));
}
#[tokio::test]
async fn protocol_and_live_stdout_eof_are_distinct() {
    for (mode, code, class) in [("protocol", 72, "native_protocol"), ("eof", 73, "native_stdout_eof")] {
        let output = bridge(mode).await;
        assert_eq!(output.status.code(), Some(code), "{}", String::from_utf8_lossy(&output.stderr));
        assert!(String::from_utf8_lossy(&output.stderr).contains(&format!("classification={class}")));
    }
}
#[tokio::test]
async fn startup_exit_retains_native_status() {
    let output = bridge("early23").await;
    assert_eq!(output.status.code(), Some(23), "{}", String::from_utf8_lossy(&output.stderr));
    assert!(String::from_utf8_lossy(&output.stderr).contains("classification=native_nonzero native_exit=23"));
}
