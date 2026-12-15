#![cfg(unix)]
use serde_json::{json,Value};
use vqro::{client,server::{self,Backend}};
#[tokio::test]
async fn fresh_defaults_publish_one_backing_with_manifest_but_upgrades_never_rename_or_resurrect() {
    let root=tempfile::tempdir().unwrap();let socket=root.path().join("s");let state=root.path().join("st");let ext=root.path().join("ext");std::fs::create_dir(&ext).unwrap();
    let mut defaults=json!({"version":1,"extensions":[{"name":"public-agent","argv":["python3","main.py"],"enabled":false,"manifest":"canonical.json"}],"extension_names":{"version":1,"entries":[{"id":"public-agent","backing":"old-agent","aliases":["old-agent"]}]}});
    std::fs::write(ext.join("canonical.json"),json!({"name":"public-agent"}).to_string()).unwrap();
    std::fs::write(ext.join("defaults.json"),defaults.to_string()).unwrap();
    let core=server::start(socket.clone(),state.clone(),true,Backend::Extensions,Some(ext.clone())).unwrap();let(p,_,_)=client::connect_with(&socket,client::extension_names_hello(json!({"client":"default-fixture"}))).await.unwrap();
    let snapshot=p.call("workspace.snapshot",Value::Null).await.unwrap();assert!(snapshot["entries"]["extension/old-agent"].is_null());assert_eq!(snapshot["entries"]["extension/public-agent"]["value"]["enabled"],false);
    assert_eq!(snapshot["extensions"]["public-agent"]["manifest"]["name"],"public-agent");assert_eq!(core.lock().unwrap().exts.len(),1);
    p.call("workspace.apply",json!({"ops":[{"op":"delete","key":"extension/public-agent"}]})).await.unwrap();server::shutdown(&core).await;
    defaults["version"]=json!(2);defaults["extensions"][0]["since"]=json!(2);std::fs::write(ext.join("defaults.json"),defaults.to_string()).unwrap();
    let core=server::start(socket.clone(),state,true,Backend::Extensions,Some(ext.clone())).unwrap();let(p,_,_)=client::connect(&socket,"default-fixture").await.unwrap();
    assert!(p.call("workspace.get",json!({"key":"extension/public-agent"})).await.unwrap().is_null());assert!(core.lock().unwrap().exts.is_empty());server::shutdown(&core).await;
    // An existing installation without an index is not silently renamed by a defaults upgrade.
    let state=root.path().join("old-st");let empty=root.path().join("empty");std::fs::create_dir(&empty).unwrap();let core=server::start(socket.clone(),state.clone(),true,Backend::Extensions,Some(empty)).unwrap();let(p,_,_)=client::connect(&socket,"old-fixture").await.unwrap();
    p.call("workspace.apply",json!({"ops":[{"op":"set","key":"doc/vqro/defaults","value":{"version":1,"installed":["old-agent"]}},{"op":"set","key":"extension/old-agent","value":{"argv":["/never-run"],"enabled":false,"custom":true}}]})).await.unwrap();server::shutdown(&core).await;
    let core=server::start(socket,state,true,Backend::Extensions,Some(ext)).unwrap();assert!(core.lock().unwrap().snapshot()["entries"]["doc/vqro/extension-names"].is_null());assert_eq!(core.lock().unwrap().snapshot()["entries"]["extension/old-agent"]["value"]["custom"],true);server::shutdown(&core).await;
}
