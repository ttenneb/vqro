//! Review R5: the apply invocation must be bound to the separately reviewed preview.
#![cfg(unix)]
#[path="support/python.rs"] mod test_python;
use serde_json::{json,Value};
use sha2::{Digest,Sha256};
use vqro::{client,server::{self,Backend}};
#[tokio::test(flavor="multi_thread",worker_threads=2)]
async fn apply_refuses_changed_preview_conclusions_and_accepts_only_the_reviewed_digest() {
    let root=tempfile::tempdir().unwrap();let socket=root.path().join("s");let ext=root.path().join("ext");std::fs::create_dir(&ext).unwrap();let artifact=ext.join("fixture.py");std::fs::write(&artifact,b"# never executed\n").unwrap();
    let core=server::start(socket.clone(),root.path().join("st"),true,Backend::Extensions,Some(ext)).unwrap();let(p,_,_)=client::connect(&socket,"preview-review").await.unwrap();
    let declaration=json!({"argv":["python3",artifact],"enabled":false});
    p.call("workspace.apply",json!({"ops":[{"op":"set","key":"extension/first-agent","value":declaration},{"op":"set","key":"doc/vqro/defaults","value":{"version":1,"installed":["first-agent","second-agent"]}}]})).await.unwrap();
    let hash=format!("{:x}",Sha256::digest(std::fs::read(&artifact).unwrap()));let plan=root.path().join("plan.json");
    let rows=[("public-first","first-agent"),("public-second","second-agent")].into_iter().map(|(id,backing)|json!({"id":id,"backing":backing,"aliases":[],"expected":{"argv":["python3",artifact]},"artifacts":[{"path":artifact,"sha256":hash}]})).collect::<Vec<_>>();std::fs::write(&plan,json!({"version":1,"entries":rows}).to_string()).unwrap();
    let run=|extra:Vec<String>|std::process::Command::new(test_python::python()).arg(std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("scripts/migrate-extension-names.py")).arg("--socket").arg(&socket).arg("--plan").arg(&plan).args(extra).env_clear().env("HOME",root.path()).env("PATH",std::env::var("PATH").unwrap()).output().unwrap();
    let preview=run(vec![]);assert!(preview.status.success(),"{}",String::from_utf8_lossy(&preview.stderr));let preview:Value=serde_json::from_slice(&preview.stdout).unwrap();
    let digest=preview["preview_digest"].as_str().expect("preview must expose the exact approval digest").to_string();
    p.call("workspace.apply",json!({"ops":[{"op":"set","key":"extension/second-agent","value":declaration},{"op":"set","key":"doc/vqro/defaults","value":{"version":2,"installed":["first-agent","second-agent"]}}]})).await.unwrap();
    let before=p.call("workspace.snapshot",Value::Null).await.unwrap();let backup=root.path().join("before.json");
    let failed=run(vec!["--apply".into(),"--expect-preview".into(),digest,"--backup".into(),backup.to_string_lossy().into()]);assert!(!failed.status.success());assert!(!backup.exists());assert_eq!(p.call("workspace.snapshot",Value::Null).await.unwrap()["entries"],before["entries"]);
    let refreshed=run(vec![]);let refreshed:Value=serde_json::from_slice(&refreshed.stdout).unwrap();
    let applied=run(vec!["--apply".into(),"--expect-preview".into(),refreshed["preview_digest"].as_str().unwrap().into(),"--backup".into(),backup.to_string_lossy().into()]);assert!(applied.status.success(),"{}",String::from_utf8_lossy(&applied.stderr));
    assert_eq!(p.call("workspace.get",json!({"key":"doc/vqro/extension-names"})).await.unwrap()["value"]["entries"].as_array().unwrap().len(),2);server::shutdown(&core).await;
}
