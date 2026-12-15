//! The installed-source migration tool uses public primitives and has one undoable unit.
#![cfg(unix)]
#[path="support/python.rs"] mod test_python;
use serde_json::{json,Value};
use sha2::{Digest,Sha256};
use vqro::{client,server::{self,Backend}};
#[tokio::test(flavor="multi_thread",worker_threads=2)]
async fn preview_apply_undo_and_redo_preserve_values_and_do_not_reinstall_removed_defaults() {
    let root=tempfile::Builder::new().prefix("name migrate κ").tempdir().unwrap();let socket=root.path().join("s");let ext=root.path().join("ext");std::fs::create_dir(&ext).unwrap();
    let artifact=ext.join("main.py");std::fs::write(&artifact,b"# fixture, not executed\n").unwrap();
    let core=server::start(socket.clone(),root.path().join("st"),true,Backend::Extensions,Some(ext)).unwrap();
    let(p,_,_)=client::connect(&socket,"migration-fixture").await.unwrap();
    p.call("workspace.apply",json!({"ops":[{"op":"set","key":"extension/old-agent","value":{"argv":["python3",artifact],"enabled":false,"custom":42}},{"op":"set","key":"doc/vqro/defaults","value":{"version":1,"installed":["old-agent","removed"]}}]})).await.unwrap();
    let plan=root.path().join("plan.json");let hash=format!("{:x}",Sha256::digest(std::fs::read(&artifact).unwrap()));
    std::fs::write(&plan,json!({"version":1,"entries":[{"id":"public-agent","backing":"old-agent","aliases":["old-agent"],"expected":{"argv":["python3",artifact]},"artifacts":[{"path":artifact,"sha256":hash}]},{"id":"removed-public","backing":"removed","aliases":["removed"]}]}).to_string()).unwrap();
    let script=std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("scripts/migrate-extension-names.py");
    let run=|args:Vec<String>| {
        let output=std::process::Command::new(test_python::python()).arg(&script).arg("--socket").arg(&socket).args(args).env_clear().env("HOME",root.path()).env("PATH",std::env::var("PATH").unwrap()).output().unwrap();
        assert!(output.status.success(),"{}",String::from_utf8_lossy(&output.stderr));serde_json::from_slice::<Value>(&output.stdout).unwrap()
    };
    let before=p.call("workspace.snapshot",Value::Null).await.unwrap();
    let preview=run(vec!["--plan".into(),plan.to_string_lossy().into()]);assert_eq!(preview["ops"].as_array().unwrap().len(),2);
    assert_eq!(p.call("workspace.snapshot",Value::Null).await.unwrap()["entries"],before["entries"]);
    let applied=run(vec!["--plan".into(),plan.to_string_lossy().into(),"--apply".into(),"--expect-preview".into(),preview["preview_digest"].as_str().unwrap().into(),"--backup".into(),root.path().join("before.json").to_string_lossy().into()]);
    assert_eq!(applied["changes"].as_array().unwrap().len(),2);
    let undo=run(vec!["--undo".into(),applied["txn"].to_string(),"--backup".into(),root.path().join("undo.json").to_string_lossy().into()]);
    assert_eq!(p.call("workspace.snapshot",Value::Null).await.unwrap()["entries"],before["entries"]);
    run(vec!["--undo".into(),undo["txn"].to_string(),"--backup".into(),root.path().join("redo.json").to_string_lossy().into()]);
    assert_eq!(p.call("workspace.get",json!({"key":"extension/public-agent"})).await.unwrap(),before["entries"]["extension/old-agent"]);
    assert!(p.call("workspace.get",json!({"key":"extension/removed"})).await.unwrap().is_null());
    server::shutdown(&core).await;
}
