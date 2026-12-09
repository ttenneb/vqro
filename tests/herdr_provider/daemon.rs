//! Layer 1 only: verify one detached daemon and observe its exit; no signal API.
//! Descendants require separate custody and remain explicitly unverified.
use std::io;
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::MetadataExt;
use std::path::Path;
use std::time::Duration;

#[derive(Debug)]
pub struct Daemon(OwnedFd);

impl Daemon {
    pub fn bind(pid: u64, root: &Path, executable: &Path) -> io::Result<Self> {
        bind_with(pid, root, executable, open_pidfd)
    }

    pub fn wait_exit(&self, timeout: Duration) -> io::Result<()> {
        match ready(&self.0, timeout) {
            Ok(true) => Ok(()),
            Ok(false) => Err(io::Error::new(io::ErrorKind::TimedOut,
                "quiescence unknown: detached daemon exit not observed by pidfd")),
            Err(error) => Err(io::Error::new(error.kind(), format!("quiescence unknown: pidfd wait failed: {error}"))),
        }
    }
}

fn open_pidfd(pid: libc::pid_t) -> io::Result<OwnedFd> {
    // SAFETY: integer PID, zero flags; success transfers a new owned descriptor.
    let fd = unsafe { libc::syscall(libc::SYS_pidfd_open, pid, 0u32) };
    if fd < 0 { Err(io::Error::last_os_error()) } else {
        // SAFETY: the successful syscall returned a unique, live descriptor.
        Ok(unsafe { OwnedFd::from_raw_fd(fd as i32) })
    }
}

fn bind_with(pid: u64, root: &Path, executable: &Path,
             open: impl FnOnce(libc::pid_t) -> io::Result<OwnedFd>) -> io::Result<Daemon> {
    let capture = || {
        let pid = libc::pid_t::try_from(pid).ok().filter(|pid| *pid > 0)
            .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "invalid daemon PID"))?;
        let fd = open(pid)?;
        // Verify AFTER opening, so reuse before open cannot authorize a decoy.
        let environment = std::fs::read(format!("/proc/{pid}/environ"))?;
        let mut runtime = b"XDG_RUNTIME_DIR=".to_vec();
        runtime.extend_from_slice(root.join("r").as_os_str().as_bytes());
        let has = |entry: &[u8]| environment.split(|b| *b == 0).any(|value| value == entry);
        if !has(&runtime) || !has(b"HC_SESSION=p") {
            return Err(io::Error::new(io::ErrorKind::PermissionDenied, "private runtime/session mismatch"));
        }
        let actual = std::fs::metadata(format!("/proc/{pid}/exe"))?;
        let expected = std::fs::metadata(executable)?;
        if (actual.dev(), actual.ino()) != (expected.dev(), expected.ino()) {
            return Err(io::Error::new(io::ErrorKind::PermissionDenied, "daemon executable mismatch"));
        }
        // If the bound process exited during verification, /proc could now describe
        // a replacement. Do not attribute replacement metadata to an exited pidfd.
        if ready(&fd, Duration::ZERO)? {
            return Err(io::Error::other("daemon exited during identity verification"));
        }
        Ok(Daemon(fd))
    };
    capture().map_err(|error| io::Error::new(error.kind(), format!("identity unknown: {error}")))
}

fn ready(fd: &OwnedFd, timeout: Duration) -> io::Result<bool> {
    let mut poll = libc::pollfd { fd: fd.as_raw_fd(), events: libc::POLLIN, revents: 0 };
    let millis = i32::try_from(timeout.as_millis()).unwrap_or(i32::MAX);
    // SAFETY: one initialized pollfd; its descriptor remains owned throughout poll.
    let result = unsafe { libc::poll(&mut poll, 1, millis) };
    if result < 0 { return Err(io::Error::last_os_error()); }
    if result == 0 { return Ok(false); }
    if poll.revents & (libc::POLLERR | libc::POLLNVAL) == 0 && poll.revents & libc::POLLIN != 0 {
        return Ok(true);
    }
    Err(io::Error::other(format!("unexpected pidfd poll events: {}", poll.revents)))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{Read, Write};
    use std::process::{Child, Command, Stdio};

    struct Fixture(Child);
    impl Fixture {
        fn new(root: &Path, owned: bool) -> Self { Self::session(root, owned, "p") }
        fn session(root: &Path, owned: bool, session: &str) -> Self {
            let mut child = Command::new("/bin/cat").env_clear()
                // Common session and a matching runtime PREFIX are not identity.
                .env("XDG_RUNTIME_DIR", root.join(if owned { "r" } else { "r-decoy" }))
                .env("HC_SESSION", session)
                .stdin(Stdio::piped()).stdout(Stdio::piped()).spawn().unwrap();
            child.stdin.as_mut().unwrap().write_all(b"ready\n").unwrap();
            let mut bytes = [0; 6];
            child.stdout.as_mut().unwrap().read_exact(&mut bytes).unwrap();
            assert_eq!(&bytes, b"ready\n", "exec/pipe readiness, not elapsed quiet time");
            Self(child)
        }
        fn assert_alive(&mut self) {
            self.0.stdin.as_mut().unwrap().write_all(b"alive\n").unwrap();
            let mut bytes = [0; 6];
            self.0.stdout.as_mut().unwrap().read_exact(&mut bytes).unwrap();
            assert_eq!(&bytes, b"alive\n");
        }
    }
    impl Drop for Fixture {
        fn drop(&mut self) {
            // Known pipe reader exits on retained stdin EOF; never use PID signals.
            self.0.stdin.take();
            self.0.wait().unwrap();
        }
    }

    #[test]
    fn decoy_identity_is_unknown_and_the_decoy_remains_alive() {
        let root = tempfile::tempdir().unwrap();
        let mut child = Fixture::new(root.path(), false);
        let error = Daemon::bind(u64::from(child.0.id()), root.path(), Path::new("/bin/cat")).unwrap_err();
        assert!(error.to_string().starts_with("identity unknown"));
        assert_eq!(error.kind(), io::ErrorKind::PermissionDenied);
        child.assert_alive();
    }

    #[test]
    fn exact_runtime_and_executable_but_wrong_session_is_identity_unknown() {
        let root = tempfile::tempdir().unwrap();
        let mut child = Fixture::session(root.path(), true, "decoy");
        let error = Daemon::bind(u64::from(child.0.id()), root.path(), Path::new("/bin/cat")).unwrap_err();
        assert!(error.to_string().starts_with("identity unknown"));
        child.assert_alive();
    }

    #[test]
    fn matching_environment_but_wrong_executable_is_identity_unknown() {
        let root = tempfile::tempdir().unwrap();
        let mut child = Fixture::new(root.path(), true);
        let error = Daemon::bind(u64::from(child.0.id()), root.path(), &std::env::current_exe().unwrap()).unwrap_err();
        assert!(error.to_string().starts_with("identity unknown"));
        child.assert_alive();
    }

    #[test]
    fn unavailable_pidfd_is_loudly_unknown_not_a_signal_fallback() {
        let root = tempfile::tempdir().unwrap();
        let mut child = Fixture::new(root.path(), true);
        let error = bind_with(u64::from(child.0.id()), root.path(), Path::new("/bin/cat"),
            |_| Err(io::Error::from_raw_os_error(libc::ENOSYS))).unwrap_err();
        assert!(error.to_string().starts_with("identity unknown"));
        child.assert_alive();
    }

    #[test]
    fn live_daemon_timeout_is_quiescence_unknown_and_does_not_signal() {
        let root = tempfile::tempdir().unwrap();
        let mut child = Fixture::new(root.path(), true);
        let daemon = Daemon::bind(u64::from(child.0.id()), root.path(), Path::new("/bin/cat")).unwrap();
        let error = daemon.wait_exit(Duration::ZERO).unwrap_err();
        assert_eq!(error.kind(), io::ErrorKind::TimedOut);
        assert!(error.to_string().starts_with("quiescence unknown"));
        child.assert_alive();
    }

    #[test]
    fn graceful_eof_exit_is_observed_by_pidfd_before_reap() {
        let root = tempfile::tempdir().unwrap();
        let mut child = Fixture::new(root.path(), true);
        let daemon = Daemon::bind(u64::from(child.0.id()), root.path(), Path::new("/bin/cat")).unwrap();
        child.0.stdin.take();
        daemon.wait_exit(Duration::from_secs(5)).unwrap();
        assert!(child.0.wait().unwrap().success());
    }

    #[test]
    fn exited_handle_cannot_borrow_metadata_from_a_live_replacement() {
        let root = tempfile::tempdir().unwrap();
        let live = Fixture::new(root.path(), true);
        let mut old = Fixture::new(root.path(), true);
        let old_fd = open_pidfd(old.0.id() as libc::pid_t).unwrap();
        old.0.stdin.take();
        old.0.wait().unwrap();
        // Simulate the reuse window with an exited handle + live metadata, never
        // by executing PID reuse or signalling a host process.
        let error = bind_with(u64::from(live.0.id()), root.path(), Path::new("/bin/cat"), |_| Ok(old_fd)).unwrap_err();
        assert!(error.to_string().contains("identity unknown: daemon exited during identity verification"));
    }
}
