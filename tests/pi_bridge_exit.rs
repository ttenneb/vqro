//! Credential-free fake native, no core, account, model or real session.
use std::process::Stdio;
use std::time::Duration;
use tokio::process::Command;

async fn bridge(mode: &str) -> std::process::Output { bridge_fixture("pi_exit.py",&[mode]).await }

async fn bridge_fixture(fixture: &str, args: &[&str]) -> std::process::Output {
    let root = tempfile::tempdir().unwrap();
    let mut command = Command::new(env!("CARGO_BIN_EXE_vqro-bridge-pi"));
    command.env_clear().env("HOME", root.path()).env("PATH", std::env::var_os("PATH").unwrap())
        .env("VQRO_SOCKET", root.path().join("absent.sock")).env("VQRO_BRIDGE_TOKEN", "fixture-not-a-credential")
        .current_dir(root.path()).args(["--", "python3"])
        .arg(std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures").join(fixture)).args(args)
        .stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped()).kill_on_drop(true);
    tokio::time::timeout(Duration::from_secs(12), command.output()).await.unwrap().unwrap()
}

#[tokio::test]
async fn oversized_agent_end_is_not_bridge_exit_72() {
    let output=bridge_fixture("oversized_native.py",&["--exit-after-inventory"]).await;
    let text=String::from_utf8_lossy(&output.stderr);
    assert!(output.status.success(),"{text}");
    assert!(text.contains("classification=native_clean native_exit=0"),"{text}");
    assert!(!text.contains("classification=native_protocol"));
}

#[tokio::test]
async fn oversized_first_state_still_refuses_unverified_startup_with_plain_exit_75() {
    let output=bridge("oversized-state").await;
    let text=String::from_utf8_lossy(&output.stderr);
    assert_eq!(output.status.code(),Some(75),"{text}");
    assert!(text.contains("classification=startup_unconfirmed"),"{text}");
    assert!(text.contains("the native account or startup information could not be verified"),"{text}");
    assert!(text.contains("no agent endpoint was registered"),"{text}");
    assert!(!text.contains("classification=native_protocol"));
}

#[tokio::test]
async fn native_exit_23_after_completed_turn_is_not_bridge_success() {
    let output = bridge("exit23").await;
    assert_eq!(output.status.code(), Some(23), "{}", String::from_utf8_lossy(&output.stderr));
    assert!(String::from_utf8_lossy(&output.stderr).contains("classification=native_nonzero native_exit=23"));
}
#[tokio::test]
async fn native_71_and_72_are_passthrough_not_bridge_protocol_or_signal_failures() {
    for code in [71,72] {
        let output=bridge(&format!("exit{code}")).await;
        assert_eq!(output.status.code(),Some(code));
        let text=String::from_utf8_lossy(&output.stderr);
        assert!(text.contains(&format!("classification=native_nonzero native_exit={code}")),"{text}");
        assert!(text.contains("Pi itself exited unsuccessfully"),"{text}");
        assert!(!text.contains("classification=native_protocol"));
    }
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
        let text=String::from_utf8_lossy(&output.stderr);
        assert!(text.contains(&format!("classification={class}")));
        if mode=="protocol" { assert!(text.contains("Pi bridge stopped: its native connection failed protocol checks"),"{text}"); }
    }
}
#[tokio::test]
async fn stderr_diagnostic_is_bounded_redacted_and_present_at_startup_and_final_exit() {
    for mode in ["diagnostics", "early-diagnostics"] {
        let output = bridge(mode).await;
        let text = String::from_utf8_lossy(&output.stderr);
        assert!(!output.status.success());
        assert!(text.contains("Native stderr tail (last <=5 lines; truncated="), "{text}");
        assert!(text.contains("lines withheld: could not verify they are free of private data"),"{text}");
        assert!(text.contains("drain=incomplete"), "{text}");
        assert!(!text.contains("fixture-credential"));
        assert!(!text.contains("fixture-key"));
        assert!(!text.contains('\u{1b}'));
        assert!(!text.contains("fixture native failure"), "{text}");
        assert!(!text.contains("profile-owned-value"), "{text}");
    }
}
#[tokio::test]
async fn startup_exit_retains_native_status() {
    let output = bridge("early23").await;
    assert_eq!(output.status.code(), Some(23), "{}", String::from_utf8_lossy(&output.stderr));
    assert!(String::from_utf8_lossy(&output.stderr).contains("classification=native_nonzero native_exit=23"));
    assert!(String::from_utf8_lossy(&output.stderr).contains("phase=startup_get_state"));
}
