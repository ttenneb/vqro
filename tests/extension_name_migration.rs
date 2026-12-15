//! The installed-source migration tool uses public primitives and has one undoable unit.
#![cfg(unix)]
#[path="support/python.rs"] mod test_python;
use serde_json::{json,Value};
use sha2::{Digest,Sha256};
use vqro::{client,server::{self,Backend}};
#[tokio::test(flavor="multi_thread",worker_threads=2)]
async fn bundled_three_names_preview_apply_undo_preserve_legacy_keymaps_and_values() {
    let root=tempfile::Builder::new().prefix("bundled names").tempdir().unwrap();let socket=root.path().join("s");
    let source=std::path::Path::new(env!("CARGO_MANIFEST_DIR"));let ext=source.join("extensions");
    // Safe mode and no defaults at startup: no bundled program/provider/native action runs.
    let core=server::start(socket.clone(),root.path().join("st"),true,Backend::Extensions,Some(ext.clone())).unwrap();
    let(p,_,_)=client::connect(&socket,"bundled-migration-fixture").await.unwrap();
    // Model an existing installation: remove the fresh-install index using its normal transaction.
    let index=p.call("workspace.get",json!({"key":"doc/vqro/extension-names"})).await.unwrap();
    assert_eq!(index["value"]["entries"].as_array().unwrap().len(),3);
    p.call("workspace.apply",json!({"ops":[{"op":"delete","key":"doc/vqro/extension-names","expect":index["version"]},
        {"op":"set","key":"binding/old-launch","value":{"key":"C-g a","command":"tier1.claude"}},
        {"op":"set","key":"doc/settings/restore","value":{"enabled":false,"custom":"keep"}}]})).await.unwrap();
    let before=p.call("workspace.snapshot",Value::Null).await.unwrap();
    let script=source.join("scripts/migrate-extension-names.py");
    let run=|args:Vec<String>| {
        let output=std::process::Command::new(test_python::python()).arg(&script).arg("--socket").arg(&socket).args(args)
            .env_clear().env("HOME",root.path()).env("PATH",std::env::var("PATH").unwrap()).output().unwrap();
        assert!(output.status.success(),"{}",String::from_utf8_lossy(&output.stderr));serde_json::from_slice::<Value>(&output.stdout).unwrap()
    };
    let args=vec!["--bundled".into(),ext.to_string_lossy().into()];
    let preview=run(args.clone());assert_eq!(preview["ops"].as_array().unwrap().len(),2);
    assert_eq!(p.call("workspace.snapshot",Value::Null).await.unwrap()["entries"],before["entries"]);
    let mut apply=args;apply.extend(["--apply".into(),"--expect-preview".into(),preview["preview_digest"].as_str().unwrap().into(),"--backup".into(),root.path().join("before.json").to_string_lossy().into()]);
    let applied=run(apply);
    let(new,_,_)=client::connect_with(&socket,json!({"client":"canonical-fixture","features":["extension-names@1"]})).await.unwrap();
    let legacy=p.call("extension.list",Value::Null).await.unwrap();let canonical=new.call("extension.list",Value::Null).await.unwrap();
    for (backing,public) in [("tier1","terminal-agents"),("coord","coordination"),("restore","shell-restore")] {
        assert!(legacy["extensions"].get(public).is_none());assert!(canonical["extensions"].get(backing).is_none());
        assert_eq!(canonical["extensions"][public]["manifest"]["name"],public);
        assert_eq!(legacy["extensions"][backing]["manifest"]["name"],backing);
        assert_eq!(p.call("workspace.get",json!({"key":format!("extension/{public}")})).await.unwrap(),before["entries"][format!("extension/{backing}")]);
    }
    let after=p.call("workspace.snapshot",Value::Null).await.unwrap();
    assert_eq!(after["entries"]["binding/old-launch"],before["entries"]["binding/old-launch"]);
    assert_eq!(after["entries"]["doc/settings/restore"],before["entries"]["doc/settings/restore"]);
    run(vec!["--undo".into(),applied["txn"].to_string(),"--backup".into(),root.path().join("undo.json").to_string_lossy().into()]);
    assert_eq!(p.call("workspace.snapshot",Value::Null).await.unwrap()["entries"],before["entries"]);
    assert_eq!(p.call("extension.list",Value::Null).await.unwrap()["extensions"]["tier1"]["manifest"]["name"],"tier1");
    server::shutdown(&core).await;
}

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
