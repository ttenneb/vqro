//! The diagnostic helper must retain real child output without a pipe or another panic.
#![cfg(unix)]
#[path = "support/core_stderr.rs"]
mod core_stderr;
use std::{
    fs,
    process::{Command, Stdio},
};

#[test]
fn child_stderr_survives_exit_and_fixture_restart() {
    use std::os::unix::fs::PermissionsExt;
    let root = tempfile::tempdir().unwrap();
    for line in ["first core startup failed", "second core startup failed"] {
        let status = Command::new("/bin/sh")
            .env_clear()
            .args([
                "-c",
                "printf '%s\\n' \"$1\" >&2; exit 23",
                "core-stderr-control",
                line,
            ])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(core_stderr::capture(root.path()))
            .status()
            .unwrap();
        assert_eq!(status.code(), Some(23));
    }
    let failure = format!("private core startup\n{}", core_stderr::detail(root.path()));
    assert!(failure.contains("first core startup failed"));
    assert!(failure.contains("second core startup failed"));
    assert_eq!(
        fs::metadata(root.path().join("core.stderr"))
            .unwrap()
            .permissions()
            .mode()
            & 0o777,
        0o600
    );
}

#[test]
fn diagnostic_tail_is_bounded_and_lossy_without_truncating_the_log() {
    let root = tempfile::tempdir().unwrap();
    drop(core_stderr::capture(root.path()));
    let mut bytes = vec![b'x'; 128 * 1024];
    bytes.extend_from_slice(b"\xfflast failure\n");
    fs::write(root.path().join("core.stderr"), &bytes).unwrap();
    let failure = core_stderr::detail(root.path());
    assert!(failure.contains("last 65536 of"));
    assert!(failure.ends_with("\u{fffd}last failure\n"));
    assert!(
        failure.len() < 66 * 1024,
        "failure output must stay bounded"
    );
    assert_eq!(fs::read(root.path().join("core.stderr")).unwrap(), bytes);
}

#[test]
fn unavailable_diagnostic_does_not_mask_the_original_failure() {
    let root = tempfile::tempdir().unwrap();
    let failure = format!("private core startup\n{}", core_stderr::detail(root.path()));
    assert!(failure.starts_with("private core startup\ncore stderr"));
    assert!(failure.contains("could not read log:"));
}
