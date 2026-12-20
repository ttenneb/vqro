use super::*;
use crate::claude_code::history::{Request as HistoryRequest, Tail};
fn fixture() -> Arc<Shared> {
    let shared = Shared::new("boot".into(), "synthetic".into(), "test".into());
    {
        let mut state = shared.state.lock().unwrap();
        state.ready = true;
        state.version = Some("2.1.329".into());
    }
    shared.configure_transcript_history(Ok(HistoryRequest {
        path: "synthetic-unused".into(),
        session: "s".into(),
        cwd: "synthetic".into(),
    }));
    shared
}
fn tail() -> Tail {
    Tail {
        items: vec![(
            "transcript-history:u1".into(),
            json!({"role":"user","content":[{"type":"text","text":"past"}],"historical":true}),
        )],
        omitted: false,
        bytes_read: 1,
    }
}
async fn notice(shared: &Arc<Shared>, needle: &str) {
    tokio::time::timeout(Duration::from_secs(2), async {
        loop {
            let found = shared
                .state
                .lock()
                .unwrap()
                .journal
                .entity("notice", "restore-history")
                .is_some_and(|(_, v)| v["native"]["reason"].as_str().or_else(|| v["text"].as_str()).is_some_and(|s| s.contains(needle)));
            if found {
                return;
            }
            tokio::task::yield_now().await;
        }
    })
    .await
    .unwrap();
}
#[test]
fn relay104_loading_and_complete_history_have_no_notice() {
    let shared = fixture();
    let mut state = shared.state.lock().unwrap();
    state.replace_owned(json!({}), 1);
    assert!(state.journal.entity("notice", "restore-history").is_none());
    let fence = state.history_activity;
    assert!(state.apply_transcript_history("s", fence, tail()));
    assert!(state.journal.entity("notice", "restore-history").is_none());
}
#[test]
fn relay104_omitted_history_has_a_short_generic_gap_marker() {
    let shared = fixture();
    let mut state = shared.state.lock().unwrap();
    let mut value = tail();
    value.omitted = true;
    let fence = state.history_activity;
    assert!(state.apply_transcript_history("s", fence, value));
    let (_, notice) = state.journal.entity("notice", "restore-history").unwrap();
    assert_eq!(notice["text"], "Earlier messages not shown");
    assert_eq!(notice["display_hint"], "conversation_gap");
    assert!(state.apply_transcript_history("s", fence, tail()));
    assert!(state.journal.entity("notice", "restore-history").is_none(), "a successful complete cut clears a previous gap");
}
#[test]
fn relay104_failed_history_preserves_native_diagnostic_behind_short_gap() {
    let shared = fixture();
    let mut state = shared.state.lock().unwrap();
    state.transcript_history_failed("synthetic unreadable transcript");
    let (_, notice) = state.journal.entity("notice", "restore-history").unwrap();
    assert_eq!(notice["text"], "Earlier messages not shown");
    assert_eq!(notice["display_hint"], "conversation_gap");
    assert_eq!(notice["native"]["reason"], "synthetic unreadable transcript");
}
#[tokio::test]
async fn slow_reader_times_out_without_ending_agent_and_ignores_late_result() {
    let shared = fixture();
    let (release, wait) = std::sync::mpsc::channel();
    let (done, done_wait) = tokio::sync::oneshot::channel();
    shared.start_transcript_history_with(
        move |_, _| {
            let _ = wait.recv_timeout(Duration::from_secs(2));
            let _ = done.send(());
            Ok(tail())
        },
        Duration::from_millis(10),
    );
    notice(&shared, "too slow").await;
    assert!(shared.state.lock().unwrap().ready);
    assert!(shared.state.lock().unwrap().exit.is_none());
    release.send(()).unwrap();
    done_wait.await.unwrap();
    tokio::task::yield_now().await;
    assert!(
        shared
            .state
            .lock()
            .unwrap()
            .journal
            .entity("message", "transcript-history:u1")
            .is_none()
    );
}
#[tokio::test]
async fn read_error_is_visible_and_activity_fences_success() {
    let shared = fixture();
    shared.start_transcript_history_with(
        |_, _| Err("earlier messages could not be shown (transcript missing)".into()),
        Duration::from_secs(1),
    );
    notice(&shared, "missing").await;
    assert!(shared.state.lock().unwrap().exit.is_none());
    let other = fixture();
    other
        .state
        .lock()
        .unwrap()
        .save_receipt("new-input", json!({"stage":"admitted"}));
    other.start_transcript_history_with(
        |_, _| panic!("activity must prevent disk read"),
        Duration::from_secs(1),
    );
    notice(&other, "new activity").await;
    assert!(
        other
            .state
            .lock()
            .unwrap()
            .journal
            .entity("message", "transcript-history:u1")
            .is_none()
    );
}
#[tokio::test]
async fn activity_during_read_discards_result() {
    let shared = fixture();
    let (entered, entered_wait) = tokio::sync::oneshot::channel();
    let (release, wait) = std::sync::mpsc::channel();
    shared.start_transcript_history_with(
        move |_, _| {
            let _ = entered.send(());
            let _ = wait.recv_timeout(Duration::from_secs(2));
            Ok(tail())
        },
        Duration::from_secs(1),
    );
    entered_wait.await.unwrap();
    shared.state.lock().unwrap().observe(&crate::native_process::Event::Record(json!({"type":"assistant","uuid":"new","message":{"content":[{"type":"text","text":"live"}]}})));
    release.send(()).unwrap();
    notice(&shared, "new activity").await;
    assert!(
        shared
            .state
            .lock()
            .unwrap()
            .journal
            .entity("message", "transcript-history:u1")
            .is_none()
    );
}
#[tokio::test]
async fn bootstrap_idle_is_not_new_activity_and_history_is_single_shot() {
    let shared = fixture();
    shared.state.lock().unwrap().observe(&crate::native_process::Event::Record(json!({"type":"system","subtype":"session_state_changed","session_id":"s","state":"idle"})));
    let completed = shared.changed.notified();
    tokio::pin!(completed);
    completed.as_mut().enable();
    shared.start_transcript_history_with(|_, _| Ok(tail()), Duration::from_secs(1));
    tokio::time::timeout(Duration::from_secs(2), completed).await.unwrap();
    assert!(shared.state.lock().unwrap().journal.entity("notice", "restore-history").is_none());
    assert!(
        shared
            .state
            .lock()
            .unwrap()
            .journal
            .entity("message", "transcript-history:u1")
            .is_some()
    );
    shared.start_transcript_history_with(
        |_, _| panic!("must not reread on reconnect"),
        Duration::from_secs(1),
    );
}
#[tokio::test]
async fn replaced_epoch_discards_old_worker() {
    let shared = fixture();
    let (release, wait) = std::sync::mpsc::channel();
    let (done, done_wait) = tokio::sync::oneshot::channel();
    shared.start_transcript_history_with(
        move |_, _| {
            let _ = wait.recv_timeout(Duration::from_secs(2));
            let _ = done.send(());
            Ok(tail())
        },
        Duration::from_secs(1),
    );
    shared
        .state
        .lock()
        .unwrap()
        .replace_owned(json!({"id":"synthetic"}), 2);
    release.send(()).unwrap();
    done_wait.await.unwrap();
    tokio::time::sleep(Duration::from_millis(10)).await;
    assert!(
        shared
            .state
            .lock()
            .unwrap()
            .journal
            .entity("message", "transcript-history:u1")
            .is_none()
    );
}
