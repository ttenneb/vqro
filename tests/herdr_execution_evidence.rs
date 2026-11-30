//! Exercise the actual native session boundary, not a duplicate locality predicate.
#[cfg(unix)]
#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn namesake_hc_wrapper_with_colliding_pid_uses_only_native_root_observation() {
    use std::os::unix::fs::PermissionsExt;
    use std::time::Duration;
    use vqro::server::{self, Backend};

    let dir = tempfile::Builder::new().prefix("pe").tempdir().unwrap();
    // This is an inert remote-transport stand-in named hc, precisely the old positive classifier.
    let wrapper = dir.path().join("hc");
    std::fs::write(&wrapper, include_str!("fixtures/pid_collision_backend.py")).unwrap();
    std::fs::set_permissions(&wrapper, std::fs::Permissions::from_mode(0o700)).unwrap();
    let argv = vec![wrapper.to_string_lossy().into_owned(), std::process::id().to_string()];
    let core = server::start(dir.path().join("s"), dir.path().join("st"), false, Backend::Herdr(argv), None).unwrap();
    let rows = tokio::time::timeout(Duration::from_secs(5), async {
        loop {
            let snapshot = core.lock().unwrap().snapshot();
            let rows = snapshot["resources"].as_array().unwrap();
            if rows.len() == 2 { break rows.clone(); }
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
    }).await.unwrap();
    for row in rows {
        assert!(row["data"].get("execution").is_none(), "native snapshot and event pids are not execution identities: {row}");
        assert_eq!(row["data"]["root_process"], format!("hc-root-process-v1:{}", std::process::id()),
                   "root observation comes only from the native record, never local boot/start or foreground pid");
        assert_eq!(row["data"]["keep"], true);
    }
    server::shutdown(&core).await;
}
