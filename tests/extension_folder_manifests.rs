#![cfg(unix)] // Local-socket fixture; path resolution itself is platform-neutral.
use serde_json::{json, Value};
use vqro::{client, server::{self, Backend}};

/// Folder manifests need no new executable manifest field: declaration `manifest`
/// already passes through defaults and remains independent of argv/custom paths.
#[tokio::test]
async fn folder_and_custom_manifests_pass_through_defaults_without_changing_flat_lookup() {
    let root = tempfile::Builder::new().prefix("vfolder").tempdir().unwrap();
    let ext = root.path().join("extensions é");
    std::fs::create_dir_all(ext.join("owner-name")).unwrap();
    std::fs::create_dir_all(ext.join("manifests")).unwrap();
    std::fs::write(ext.join("owner-name/manifest.json"), r#"{"name":"folder","future":17}"#).unwrap();
    std::fs::write(ext.join("manifests/flat.json"), r#"{"name":"flat"}"#).unwrap();
    let custom = root.path().join("custom manifest.json");
    std::fs::write(&custom, r#"{"name":"custom"}"#).unwrap();
    std::fs::write(ext.join("defaults.json"), json!({"version":1,"extensions":[
        {"name":"folder","argv":["python3","owner-name/main.py"],"manifest":"owner-name/manifest.json","enabled":false},
        {"name":"flat","argv":["python3","flat.py"],"enabled":false},
        {"name":"custom","argv":["/custom/native-helper"],"manifest":custom,"enabled":false}
    ]}).to_string()).unwrap();
    let socket = root.path().join("s");
    let core = server::start(socket.clone(), root.path().join("state"), false, Backend::Extensions, Some(ext.clone())).unwrap();
    let (peer, _, _) = client::connect(&socket, "folder-manifest-test").await.unwrap();
    let snapshot = peer.call("workspace.snapshot", Value::Null).await.unwrap();
    let declaration = &snapshot["entries"]["extension/folder"]["value"];
    assert_eq!(declaration["manifest"], "owner-name/manifest.json");
    assert_eq!(declaration["argv"][1], ext.join("owner-name/main.py").to_string_lossy().as_ref());
    let facts = peer.call("extension.list", Value::Null).await.unwrap();
    for name in ["folder", "flat", "custom"] {
        assert_eq!(facts["extensions"][name]["manifest"]["name"], name);
        assert_eq!(facts["extensions"][name]["manifest_error"], Value::Null);
        assert!(!core.lock().unwrap().exts[name].running);
    }
    assert_eq!(facts["extensions"]["folder"]["manifest"]["future"], 17);
    // Missing metadata is diagnostic only; recovery starts no extension and reads
    // declarations without the installer map or Python bootstrap.
    std::fs::remove_file(ext.join("owner-name/manifest.json")).unwrap();
    peer.call("command.invoke", json!({"name":"vqro.safe_mode","args":{"on":true}})).await.unwrap();
    let facts = peer.call("extension.list", Value::Null).await.unwrap();
    assert!(facts["extensions"]["folder"]["manifest_error"].is_string());
    assert!(core.lock().unwrap().safe_mode);
    assert!(core.lock().unwrap().exts.values().all(|runtime| !runtime.running));
    server::shutdown(&core).await;
}
