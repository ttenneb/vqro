use super::probe::{ProbeRoot, observe};
use super::Frame;
#[cfg(unix)]
use super::DATA;
use serde_json::json;
#[cfg(unix)]
use serde_json::Value;
#[cfg(unix)]
use std::sync::{Arc, Mutex};

#[cfg(unix)]
async fn fixture(mode: &'static str) -> (super::probe::Observation, Vec<Value>, Vec<String>) {
    let root = tempfile::tempdir().unwrap();
    let (tx, mut requests) = crate::queue::channel::<Vec<u8>>(32768);
    let (responses, mut rx) = crate::queue::channel::<Frame>(32768);
    let calls = Arc::new(Mutex::new(Vec::new()));
    let paths = Arc::new(Mutex::new(Vec::new()));
    let (seen, files) = (calls.clone(), paths.clone());
    let native = tokio::spawn(async move {
        while let Some(item) = requests.recv().await {
            let request: Value = serde_json::from_slice(&item.value[9..]).unwrap();
            seen.lock().unwrap().push(request.clone());
            assert_eq!(request["method"], "file.read"); // Linux needs no process/shell
            let path = request["params"]["path"].as_str().unwrap();
            let text = match path {
                "/proc/sys/kernel/ostype" => Some("Linux\n".to_string()),
                "/etc/machine-id" => Some("0123456789abcdef0123456789abcdef\n".to_string()),
                _ => {
                    files.lock().unwrap().push(path.to_string());
                    let content = std::fs::read_to_string(path).unwrap();
                    match mode {
                        "match" => Some(content),
                        "mismatch" => Some("previous-connection-or-cloned-state\n".into()),
                        "oversize" => Some("x".repeat(5000)),
                        _ => None,
                    }
                }
            };
            let reply = match text {
                Some(text) => json!({"id":request["id"], "result":{"text":text}}),
                None => json!({"id":request["id"], "error":{"message":"not found"}}),
            };
            let payload = serde_json::to_vec(&reply).unwrap();
            let len = payload.len();
            if responses.send(Frame {channel:0, kind:DATA, payload}, len).await.is_err() { break; }
        }
    });
    let mut next = 1;
    let result = observe(&tx, &mut rx, &mut next, &json!(["file.read"]), Some(&ProbeRoot::new(root.path().into(), "core-epoch".into()))).await;
    let calls = calls.lock().unwrap().clone();
    let paths = paths.lock().unwrap().clone();
    for path in &paths { assert!(!std::path::Path::new(path).exists(), "nonce must be removed before observation publication"); }
    native.abort();
    let _ = native.await;
    (result, calls, paths)
}

#[cfg(unix)]
#[tokio::test]
async fn same_path_readback_not_machine_id_is_the_positive_proof() {
    let (matched, calls, paths) = fixture("match").await;
    assert_eq!(matched.files_shared.state, "yes");
    assert_eq!(matched.files_shared.epoch, "core-epoch");
    assert_eq!(matched.machine.os_family, "posix");
    assert!(matched.machine.id.is_some());
    assert_eq!(calls.len(), 3);
    assert_eq!(paths.len(), 1);
    let (different, _, _) = fixture("mismatch").await;
    assert_eq!(matched.machine.id, different.machine.id); // cloned ids are informational only
    assert_eq!(different.files_shared.state, "no");
    assert_ne!(matched.files_shared.connection, different.files_shared.connection);
    for mode in ["missing", "oversize"] {
        let (unknown, _, _) = fixture(mode).await;
        assert_eq!(unknown.files_shared.state, "unknown");
    }
    let remote = matched.facts(&json!({"address":"remote/t1","_vqro_machine":{"id":"backend-id"},"state":"live"}));
    assert_eq!(remote.files_shared.state, "unknown");
    assert!(remote.machine.id.is_none());
}

#[tokio::test(start_paused = true)]
async fn timeout_is_bounded_without_replaying_a_native_request() {
    let root = tempfile::tempdir().unwrap();
    let (tx, mut requests) = crate::queue::channel::<Vec<u8>>(32768);
    let (_responses, mut rx) = crate::queue::channel::<Frame>(32768);
    let mut next = 1;
    let context = ProbeRoot::new(root.path().into(), "epoch".into());
    let result = observe(&tx, &mut rx, &mut next, &json!(["file.read"]), Some(&context)).await;
    assert_eq!(result.files_shared.state, "unknown");
    assert!(result.machine.id.is_none());
    assert_eq!(next, 2); // precisely one request, no native retry after timeout
    drop(tx);
    assert!(requests.recv().await.is_some());
    assert!(requests.recv().await.is_none());
    for _ in 0..1000 {
        if !context.pending_local() { break; }
        std::thread::sleep(std::time::Duration::from_millis(1));
        tokio::task::yield_now().await;
    }
    assert!(!context.pending_local());
    assert_eq!(std::fs::read_dir(root.path()).unwrap().count(), 0);
}
