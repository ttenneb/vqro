//! Integrated worker/store barriers and reduced-cap retention. Included only in lib tests.
use super::*;
use crate::{adapter::Backend, client, server};
use std::sync::mpsc;

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn transaction_returns_before_the_actual_recorder_file_append_is_released() {
    let root = tempfile::tempdir().unwrap();
    let socket = crate::transport::test_endpoint(root.path());
    let core = server::start(
        socket.clone(),
        root.path().join("state"),
        true,
        Backend::Extensions,
        None,
    )
    .unwrap();
    let epoch = core.lock().unwrap().epoch.clone();
    let disk_root = root.path().join("blocked-diagnostics");
    let mut disk = Disk::open(&disk_root, 4096, now_ms()).unwrap();
    let disk_path = disk_root.join("events.jsonl");
    let (entered_tx, entered_rx) = mpsc::channel();
    let (release_tx, release_rx) = mpsc::channel();
    let (written_tx, written_rx) = mpsc::channel();
    let mut first = true;
    let (initialize, start) = mpsc::channel();
    core.lock().unwrap().recorder = Recorder::test_paused_writer(&epoch, start, move |bytes| {
        if first {
            first = false;
            entered_tx.send(()).unwrap();
            // Real append is behind this event barrier, not a timing-dependent slow disk guess.
            release_rx
                .recv()
                .map_err(|_| io::Error::other("fixture cancelled"))?;
        }
        let record: Value = serde_json::from_slice(bytes).unwrap();
        disk.append(bytes, record["received_unix_ms"].as_u64().unwrap())?;
        let _ = written_tx.send(record);
        Ok(())
    });
    assert!(
        core.lock()
            .unwrap()
            .recorder
            .offer(Event::new(Kind::SlowStep), "core", "system")
    );
    initialize.send(()).unwrap();
    entered_rx.recv_timeout(Duration::from_secs(10)).unwrap();
    assert!(!disk_path.exists(), "append is still behind its barrier");
    let (peer, _incoming, _) = client::connect_as(&socket, "recorder-barrier", "fixture-principal")
        .await
        .unwrap();
    let result = tokio::time::timeout(Duration::from_secs(30), peer.call("workspace.apply", json!({"ops":[{"op":"set","key":"doc/barrier-proof","value":"committed-before-recorder-release"}]}))).await;
    let still_blocked = written_rx.try_recv().is_err() && !disk_path.exists();
    // Always release our worker before assertions/cleanup, even on a failed domain operation.
    release_tx.send(()).unwrap();
    assert!(result.expect("commit hang guard").is_ok());
    assert!(
        still_blocked,
        "commit returned while recorder append barrier remained unreleased"
    );
    let mut kinds = Vec::new();
    while !kinds.iter().any(|kind| kind == "transaction.commit") {
        kinds.push(
            written_rx.recv_timeout(Duration::from_secs(10)).unwrap()["kind"]
                .as_str()
                .unwrap()
                .to_owned(),
        );
    }
    assert!(
        std::fs::read_to_string(&disk_path)
            .unwrap()
            .contains("transaction.commit")
    );
    peer.close();
    server::shutdown(&core).await;
}

#[test]
fn small_cap_rotation_and_pruning_preserve_private_bounded_generations() {
    let root = tempfile::tempdir().unwrap();
    let epoch = Epoch::parse("0123456789abcdef0123456789abcdef").unwrap();
    let line = |seq, at| {
        Record::new(
            Event::new(Kind::CoreStart),
            epoch,
            seq,
            at,
            "core",
            "system",
        )
        .line()
        .unwrap()
    };
    let cap = (line(1, 1000).len() * 2 + 64) as u64;
    let mut disk = Disk::open(root.path(), cap, 1000).unwrap();
    for seq in 1..=20 {
        disk.append(&line(seq, 1000), 1000).unwrap();
        let mut generations = 0;
        for name in &FILE_NAMES[1..] {
            let path = root.path().join(name);
            if let Ok(metadata) = path.metadata() {
                generations += 1;
                assert!(metadata.len() <= cap);
                for bytes in std::fs::read(path)
                    .unwrap()
                    .split(|byte| *byte == b'\n')
                    .filter(|line| !line.is_empty())
                {
                    assert_eq!(serde_json::from_slice::<Value>(bytes).unwrap()["v"], 1);
                }
            }
        }
        assert!(generations <= 4);
    }
    let retained_sequences = |name: &str| -> Vec<u64> {
        assert!(root.path().join(name).is_file(),"rotation must positively retain generation {name}");
        std::fs::read(root.path().join(name))
            .unwrap()
            .split(|byte| *byte == b'\n')
            .filter(|line| !line.is_empty())
            .map(|line| {
                let record: Value = serde_json::from_slice(line).unwrap();
                record["event_id"]
                    .as_str()
                    .unwrap()
                    .rsplit_once(':')
                    .unwrap()
                    .1
                    .parse()
                    .unwrap()
            })
            .collect()
    };
    assert_eq!(retained_sequences("events.jsonl.3"), vec![13, 14]);
    assert_eq!(retained_sequences("events.jsonl.2"), vec![15, 16]);
    assert_eq!(retained_sequences("events.jsonl.1"), vec![17, 18]);
    assert_eq!(retained_sequences("events.jsonl"), vec![19, 20]);
    assert_eq!(
        std::fs::read_dir(root.path()).unwrap().count(),
        5,
        "four positively observed generations plus stable lock"
    );
    for name in FILE_NAMES {
        let path = root.path().join(name);
        if path.exists() {
            #[cfg(unix)]
            {
                use std::os::unix::fs::PermissionsExt;
                assert_eq!(path.metadata().unwrap().permissions().mode() & 0o777, 0o600);
            }
        }
    }
    disk.maintain(1000 + RETENTION_MS + 1).unwrap();
    assert!(
        FILE_NAMES[1..]
            .iter()
            .all(|name| !root.path().join(name).exists())
    );
    disk.append(&line(21, 1000 + RETENTION_MS + 1), 1000 + RETENTION_MS + 1)
        .unwrap();
    assert_eq!(
        std::fs::read_dir(root.path()).unwrap().count(),
        2,
        "one new active plus stable lock after pruning"
    );
}
