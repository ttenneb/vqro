//! Deterministic domain/recorder admission: one async producer thread, real Disk worker paused.
use super::{tests::args, *};
use crate::{
    client,
    event_log::{Event, Kind, Recorder},
    server,
};
use serde_json::json;
use std::{
    fs,
    path::Path,
    sync::mpsc,
    time::{Duration, Instant},
};
#[path = "../support/python.rs"]
mod test_python;

#[tokio::test]
async fn paused_real_disk_admits_each_domain_family_once_then_reader_follows_and_filters() {
    let root = tempfile::tempdir().unwrap();
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(root.path(), fs::Permissions::from_mode(0o700)).unwrap();
    }
    let state = root.path().join("state");
    let socket = crate::transport::test_endpoint(root.path());
    let core = server::start(
        socket.clone(),
        state.clone(),
        false,
        crate::adapter::Backend::Fake,
        None,
    )
    .unwrap();
    let epoch = core.lock().unwrap().epoch.clone();
    let disk_root = root.path().join("recorded");
    let (initialize, start) = mpsc::channel();
    let (written, observed) = mpsc::channel();
    let recorder = Recorder::test_paused_disk(&disk_root, &epoch, start, written);
    core.lock().unwrap().recorder = recorder.clone();
    assert!(recorder.offer(Event::new(Kind::CoreStart), "core", "system"));
    let (peer, _incoming, _) =
        client::connect_as(&socket, "admission-fixture", "fixture-principal")
            .await
            .unwrap();
    let before = crate::event_log::now_ms();
    let commit = peer
        .call(
            "workspace.apply",
            json!({"ops":[{"op":"set","key":"doc/admission","value":"private fixture"}]}),
        )
        .await
        .unwrap();
    peer.call("resource.spawn", json!({"argv":["fake-not-executed"]}))
        .await
        .unwrap();
    let script =
        Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/flight_recorder_extension.py");
    let specification = json!({"argv":[test_python::python(),"-I",script,root.path()]});
    peer.call(
        "workspace.apply",
        json!({"ops":[{"op":"set","key":"extension/admission-fixture","value":specification}]}),
    )
    .await
    .unwrap();
    let deadline = Instant::now() + Duration::from_secs(30);
    while !fs::read_to_string(state.join("ext-admission-fixture.log"))
        .is_ok_and(|text| text.contains("fixture-ready"))
    {
        assert!(Instant::now() < deadline, "extension readiness guard");
        tokio::time::sleep(Duration::from_millis(5)).await;
    }
    let mut stopped = specification;
    stopped["enabled"] = json!(false);
    peer.call(
        "workspace.apply",
        json!({"ops":[{"op":"set","key":"extension/admission-fixture","value":stopped}]}),
    )
    .await
    .unwrap();
    loop {
        let stopped = {
            let c = core.lock().unwrap();
            c.exts
                .get("admission-fixture")
                .is_some_and(|rt| rt.pid.is_none() && rt.status == "stopped")
        };
        if stopped {
            break;
        }
        assert!(Instant::now() < deadline, "extension stop guard");
        tokio::time::sleep(Duration::from_millis(5)).await;
    }
    peer.notify("logs.emit",json!({"kind":"message.report","level":"info","source":"bridge","source_instance":epoch,"source_seq":1,"ts_unix_ms":crate::event_log::now_ms(),"trace":"admitted-trace","stage":"reported"}));
    peer.call("workspace.snapshot", json!({})).await.unwrap();
    let after = crate::event_log::now_ms();
    // Worker has never touched the queue: current-thread RPC/tasks cannot contend with each other.
    assert_eq!(
        recorder.stats().dropped,
        0,
        "no single best-effort offer is assumed admitted"
    );
    assert_eq!(recorder.stats().suppressed, 0);
    let expected = [
        "transaction.commit",
        "effect.result",
        "extension.start",
        "extension.exit",
        "message.report",
    ];
    let mut follower = Reader::new(disk_root.clone(), &args(&["--follow"])).unwrap();
    assert!(follower.poll().unwrap().records.is_empty());
    initialize.send(()).unwrap();
    let mut kinds = std::collections::BTreeSet::new();
    while !expected.iter().all(|kind| kinds.contains(*kind)) {
        kinds.insert(
            observed.recv_timeout(Duration::from_secs(30)).unwrap()["kind"]
                .as_str()
                .unwrap()
                .to_owned(),
        );
    }
    let records = follower.poll().unwrap().records;
    for kind in expected {
        assert!(records.iter().any(|record| record["kind"] == kind));
    }
    let query = args(&[
        "--kind",
        "message.report",
        "--id",
        "admitted-trace",
        "--since",
        &before.to_string(),
        "--until",
        &after.to_string(),
    ]);
    assert_eq!(
        Reader::new(disk_root.clone(), &query)
            .unwrap()
            .poll()
            .unwrap()
            .records
            .len(),
        1
    );
    let transaction = format!("txn:{epoch}:{}", commit["txn"].as_u64().unwrap());
    assert_eq!(
        Reader::new(disk_root, &args(&["--id", &transaction]))
            .unwrap()
            .poll()
            .unwrap()
            .records
            .len(),
        1
    );
    assert!(follower.poll().unwrap().records.is_empty());
    peer.close();
    server::shutdown(&core).await;
}
