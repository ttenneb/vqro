//! Command timeouts in vqro::tmux against a deterministic fake control-mode tmux
//! (`tests/fixtures/fake_tmux_cc.py`): a read-only command that times out is not fatal and its late
//! reply never pairs with a later command; a mutating one is (outcome unknown); a late reply that
//! never comes is a desync.
#![cfg(unix)]

#[path = "support/python.rs"] mod test_python;
#[path = "support/script.rs"] mod test_script;
use std::path::{Path, PathBuf};
use std::time::Duration;

use vqro::tmux::{Client, Config, Error, Notification, PaneId};
use tokio::sync::broadcast;

fn fake() -> Option<PathBuf> {
    let fake = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/fake_tmux_cc.py");
    Path::new(test_python::python()).exists().then_some(fake)
}

async fn client(dir: &Path, conf: &str, timeout_ms: u64) -> Client {
    let socket = dir.join("s");
    std::fs::write(dir.join("s.conf"), conf).unwrap();
    let mut config = Config::new(socket, "test");
    // Run the fixture with the same resolved interpreter, even with an old python3 first on PATH.
    let wrapper = dir.join("fake-tmux");
    test_script::write_executable(&wrapper, format!("#!/bin/sh\nexec '{}' '{}' \"$@\"\n", test_python::python().replace('\'', "'\\''"), fake().unwrap().to_string_lossy().replace('\'', "'\\''")).as_bytes());
    config.binary = wrapper;
    config.command_timeout = Duration::from_millis(timeout_ms);
    Client::connect(config).await.unwrap()
}

fn disconnected(rx: &mut broadcast::Receiver<Notification>) -> bool {
    while let Ok(n) = rx.try_recv() {
        if matches!(n, Notification::Disconnected { .. }) {
            return true;
        }
    }
    false
}

#[tokio::test]
async fn read_only_timeout_keeps_the_client_and_its_late_reply_never_pairs_with_the_next_command() {
    let Some(_) = fake() else { return eprintln!("skipped: no test Python") };
    let dir = tempfile::Builder::new().prefix("pft").tempdir_in("/tmp").unwrap();
    let c = client(dir.path(), r#"{"slow": {"list-panes": 0.6}}"#, 200).await;
    let mut notes = c.notifications();
    assert!(matches!(c.command(&["list-panes", "-a"]).await, Err(Error::TimedOut(_))));
    // Sent while the late reply is still due: it must get its own reply, not "%0 %1".
    let next = tokio::time::timeout(Duration::from_secs(3), c.command(&["display-message", "-p", "after"])).await.unwrap();
    assert_eq!(next.unwrap(), vec![b"after".to_vec()]);
    assert_eq!(c.command(&["list-panes"]).await.err().map(|e| matches!(e, Error::TimedOut(_))), Some(true), "still slow, still alive");
    assert_eq!(c.command(&["display-message", "-p", "still-paired"]).await.unwrap(), vec![b"still-paired".to_vec()]);
    assert!(!disconnected(&mut notes), "a read-only timeout does not drop the control client");
    // Each command was written once: no resend after the timeout.
    let log = std::fs::read_to_string(dir.path().join("s.log")).unwrap();
    assert_eq!(log.lines().filter(|l| l.starts_with("'list-panes'")).count(), 2);
    c.close().await;
}

#[tokio::test]
async fn short_read_deadline_does_not_destroy_the_late_reply_drain_window() {
    let Some(_) = fake() else { return };
    let dir = tempfile::Builder::new().prefix("pft").tempdir_in("/tmp").unwrap();
    let c = client(dir.path(), r#"{"slow": {"list-panes": 0.8}}"#, 50).await;
    let mut notes = c.notifications();
    assert!(matches!(c.command(&["list-panes"]).await, Err(Error::TimedOut(_))));
    // Healthy FIFO reply is later than the old 10*50ms drain allowance. The caller still
    // times out promptly, but a queued request must wait for the old barrier, not lose pairing.
    let next = tokio::time::timeout(Duration::from_secs(2), c.command(&["display-message", "-p", "own-reply"])).await.unwrap();
    assert_eq!(next.unwrap(), vec![b"own-reply".to_vec()]);
    assert!(!disconnected(&mut notes));
    let log = std::fs::read_to_string(dir.path().join("s.log")).unwrap();
    assert_eq!(log.lines().filter(|line| line.starts_with("'list-panes'")).count(), 1, "never resend a timed-out read");
    c.close().await;
}

#[tokio::test]
async fn mutating_timeout_is_indeterminate_and_drops_the_client() {
    let Some(_) = fake() else { return };
    let dir = tempfile::Builder::new().prefix("pft").tempdir_in("/tmp").unwrap();
    let c = client(dir.path(), r#"{"slow": {"kill-pane": 0.6}}"#, 200).await;
    let mut notes = c.notifications();
    assert!(matches!(c.command(&["kill-pane", "-t", "%1"]).await, Err(Error::Indeterminate(_))));
    tokio::time::sleep(Duration::from_millis(50)).await;
    assert!(disconnected(&mut notes));
    assert!(matches!(c.command(&["display-message", "-p", "x"]).await, Err(Error::Disconnected)));
    let log = std::fs::read_to_string(dir.path().join("s.log")).unwrap();
    assert_eq!(log.lines().filter(|line| line.starts_with("'kill-pane'")).count(), 1, "never resend an indeterminate mutation");
}

#[tokio::test]
async fn a_slow_attach_is_not_held_to_the_command_timeout() {
    // Flake on f05a2409: connect waited for tmux's attach block only `command_timeout` (50 ms in these tests), so a
    // slow start of the control client (python fake under load) failed connect with Disconnected.
    let Some(_) = fake() else { return };
    let dir = tempfile::Builder::new().prefix("pft").tempdir_in("/tmp").unwrap();
    let c = client(dir.path(), r#"{"attach_delay": 0.3}"#, 50).await;
    assert_eq!(c.command(&["display-message", "-p", "attached"]).await.unwrap(), vec![b"attached".to_vec()]);
    c.close().await;
}

#[tokio::test]
async fn input_preserves_acknowledged_progress_when_close_rejects_a_later_chunk() {
    use std::future::{Future, poll_fn};
    use std::task::Poll;

    let Some(_) = fake() else { return };
    let dir = tempfile::Builder::new().prefix("pft").tempdir_in("/tmp").unwrap();
    let c = client(dir.path(), r#"{"slow": {"run-shell": 60}}"#, 5000).await;
    let other = c.clone();
    let pane = PaneId::parse("%0").unwrap();
    let mut bytes = vec![0x41; 2048];
    bytes.extend_from_slice(&[0x42; 2048]);
    let mut input = Box::pin(c.input(&pane, &bytes));
    poll_fn(|cx| {
        assert!(input.as_mut().poll(cx).is_pending()); // Queue only the first input chunk.
        Poll::Ready(())
    }).await;
    let mut busy = Box::pin(other.command(&["run-shell", "intervening-command"]));
    poll_fn(|cx| {
        assert!(busy.as_mut().poll(cx).is_pending()); // FIFO behind that first chunk.
        Poll::Ready(())
    }).await;
    let log_path = dir.path().join("s.log");
    tokio::time::timeout(Duration::from_secs(2), async {
        loop {
            if std::fs::read_to_string(&log_path).unwrap().lines().any(|line| line.starts_with("'run-shell'")) {
                break;
            }
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
    }).await.unwrap();
    // The actor cannot dispatch run-shell until chunk one's end barrier has been acknowledged.
    // Resume input now: it consumes that ACK, records 2048 delivered, and queues chunk two.
    poll_fn(|cx| {
        assert!(input.as_mut().poll(cx).is_pending());
        Poll::Ready(())
    }).await;
    let mut unsent = Box::pin(other.input(&pane, b"never-sent"));
    poll_fn(|cx| {
        assert!(unsent.as_mut().poll(cx).is_pending());
        Poll::Ready(())
    }).await;
    tokio::time::timeout(Duration::from_secs(1), c.close()).await.unwrap();
    assert!(matches!(input.await, Err(Error::Indeterminate(reason))
        if reason.contains("NotSent") && reason.contains("after 2048 of 4096 bytes were delivered")));
    assert_eq!(unsent.await, Err(Error::NotSent("connection closed; command never sent".into())));
    assert!(matches!(busy.await, Err(Error::Indeterminate(_))));
    let log = std::fs::read_to_string(log_path).unwrap();
    let chunks: Vec<_> = log.lines().filter(|line| line.starts_with("'send-keys'")).collect();
    assert_eq!(chunks.len(), 1, "never send the queued chunk or replay acknowledged input");
    assert_eq!(chunks[0].split_whitespace().filter(|arg| *arg == "'41'").count(), 2048);
}

#[tokio::test]
async fn input_preserves_acknowledged_progress_when_close_finishes_before_repoll() {
    use std::future::{Future, poll_fn};
    use std::task::Poll;

    let Some(_) = fake() else { return };
    let dir = tempfile::Builder::new().prefix("pft").tempdir_in("/tmp").unwrap();
    let c = client(dir.path(), "{}", 5000).await;
    let other = c.clone();
    let pane = PaneId::parse("%0").unwrap();
    let mut bytes = vec![0x41; 2048];
    bytes.extend_from_slice(&[0x42; 2048]);
    let mut input = Box::pin(c.input(&pane, &bytes));
    poll_fn(|cx| {
        assert!(input.as_mut().poll(cx).is_pending()); // Submit only chunk one.
        Poll::Ready(())
    }).await;
    // This FIFO reply proves the actor acknowledged chunk one's complete end barrier,
    // while input remains unpolled with the successful first reply waiting in its oneshot.
    assert_eq!(other.command(&["display-message", "-p", "ack-fence"]).await.unwrap(), vec![b"ack-fence".to_vec()]);
    tokio::time::timeout(Duration::from_secs(1), other.close()).await.unwrap();
    // Now input consumes the ACK and attempts chunk two against the already closed queue.
    assert_eq!(input.await, Err(Error::Indeterminate(
        "tmux: Disconnected (after 2048 of 4096 bytes were delivered)".into()
    )));
    assert_eq!(c.input(&pane, b"zero-progress").await, Err(Error::Disconnected));
    let log = std::fs::read_to_string(dir.path().join("s.log")).unwrap();
    let chunks: Vec<_> = log.lines().filter(|line| line.starts_with("'send-keys'")).collect();
    assert_eq!(chunks.len(), 1, "no tail submission or replay after teardown");
    assert_eq!(chunks[0].split_whitespace().filter(|arg| *arg == "'41'").count(), 2048);
}

#[tokio::test]
async fn close_interrupts_the_late_read_only_drain() {
    let Some(_) = fake() else { return };
    let dir = tempfile::Builder::new().prefix("pft").tempdir_in("/tmp").unwrap();
    let c = client(dir.path(), r#"{"slow": {"list-panes": 60}}"#, 50).await;
    let mut notes = c.notifications();
    assert!(matches!(c.command(&["list-panes"]).await, Err(Error::TimedOut(_))));
    tokio::time::timeout(Duration::from_millis(1000), c.close()).await.unwrap();
    assert!(disconnected(&mut notes), "teardown notification precedes the close acknowledgement");
}

#[tokio::test]
async fn a_late_reply_that_never_comes_is_a_desync_and_drops_the_client() {
    let Some(_) = fake() else { return };
    let dir = tempfile::Builder::new().prefix("pft").tempdir_in("/tmp").unwrap();
    // 50 ms caller timeout, bounded five-second drain floor. This peer never answers in time.
    let c = client(dir.path(), r#"{"slow": {"list-panes": 60}}"#, 50).await;
    let mut notes = c.notifications();
    assert!(matches!(c.command(&["list-panes"]).await, Err(Error::TimedOut(_))));
    let next = tokio::time::timeout(Duration::from_secs(6), c.command(&["display-message", "-p", "queued"])).await.unwrap();
    assert!(matches!(next, Err(Error::NotSent(_))), "{next:?}");
    // Unsent callers are rejected before child teardown; close joins that same teardown.
    c.close().await;
    assert!(disconnected(&mut notes));
}
