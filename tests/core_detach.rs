//! An owned inert core exits after an actual client exec; no live endpoint or session is used.
#![cfg(target_os = "linux")]
use std::{path::Path, process::{Command, Stdio}, time::{Duration, Instant}};

fn wait_file(path: &Path) {
    let until = Instant::now() + Duration::from_secs(10);
    while !path.exists() {
        assert!(Instant::now() < until, "fixture barrier did not arrive: {}", path.display());
        std::thread::sleep(Duration::from_millis(5));
    }
}

#[tokio::test]
async fn exec_probe() {
    let Ok(root) = std::env::var("VQRO_DETACH_PROBE") else { return };
    let root = Path::new(&root);
    if std::env::var_os("VQRO_DETACH_AFTER_EXEC").is_none() {
        let mut core = Command::new("/bin/sh");
        core.args(["-c", "echo $$ > \"$1\"; read release < \"$2\"", "inert-core"])
            .arg(root.join("pid")).arg(root.join("release"))
            .stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
        let mut intermediate = Command::new(env!("CARGO_BIN_EXE_vqro"));
        intermediate.arg("__detach").arg("--report").arg("--").arg(core.get_program()).args(core.get_args())
            .stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
        vqro::client::spawn_core_process(core, intermediate).await.unwrap();
        wait_file(&root.join("pid"));
        use std::os::unix::process::CommandExt;
        let error = Command::new(std::env::current_exe().unwrap()).args(["--exact", "exec_probe", "--nocapture"])
            .env_clear().env("PATH", "/usr/bin:/bin").env("VQRO_DETACH_PROBE", root)
            .env("VQRO_DETACH_AFTER_EXEC", "1").exec();
        panic!("fixture exec failed: {error}");
    }
    // Exec has destroyed every old Tokio child handle. Waiting this unrelated child must still work.
    let mut unrelated = Command::new("/bin/sh").args(["-c", "exit 7"]).spawn().unwrap();
    std::fs::write(root.join("after-exec"), b"ready").unwrap();
    assert_eq!(unrelated.wait().unwrap().code(), Some(7));
    let pid: u32 = std::fs::read_to_string(root.join("pid")).unwrap().trim().parse().unwrap();
    let until = tokio::time::Instant::now() + Duration::from_secs(2);
    let no_owned_zombie = loop {
        // SAFETY: observe only this fixture's known inert process, without reaping it on its owner's behalf.
        let mut info = unsafe { std::mem::zeroed::<libc::siginfo_t>() };
        let result = unsafe { libc::waitid(libc::P_PID, pid, &mut info, libc::WEXITED | libc::WNOHANG | libc::WNOWAIT) };
        if result == -1 && std::io::Error::last_os_error().raw_os_error() == Some(libc::ECHILD) { break true; }
        if tokio::time::Instant::now() >= until { break false; }
        tokio::time::sleep(Duration::from_millis(5)).await;
    };
    if !no_owned_zombie {
        // RED cleanup: the parent has released the FIFO, so this exact child has exited.
        unsafe { libc::waitpid(pid as libc::pid_t, std::ptr::null_mut(), 0); }
    }
    assert!(no_owned_zombie, "client exec retained the core as an untracked child");
}

#[test]
fn core_exit_after_client_exec_does_not_leave_a_zombie_or_steal_other_status() {
    let root = tempfile::tempdir().unwrap();
    let fifo = std::ffi::CString::new(root.path().join("release").as_os_str().as_encoded_bytes()).unwrap();
    // SAFETY: private new fixture path; no existing user filesystem entry is changed.
    assert_eq!(unsafe { libc::mkfifo(fifo.as_ptr(), 0o600) }, 0);
    let mut client = Command::new(std::env::current_exe().unwrap())
        .args(["--exact", "exec_probe", "--nocapture"]).env_clear().env("PATH", "/usr/bin:/bin")
        .env("VQRO_DETACH_PROBE", root.path()).spawn().unwrap();
    wait_file(&root.path().join("after-exec"));
    std::fs::write(root.path().join("release"), b"exit\n").unwrap();
    assert!(client.wait().unwrap().success());
}
