//! Review R3: controlled transitions at the old server/action and admission/queue-head cuts.
use super::*;
type Hook=(usize,Box<dyn FnOnce(&Shared)+Send>);
static RESTART:Mutex<Option<Hook>>=Mutex::new(None);
static TOGGLE:Mutex<Option<Hook>>=Mutex::new(None);
static DIAGNOSTICS:Mutex<Option<Hook>>=Mutex::new(None);
fn run(core:&Shared,slot:&Mutex<Option<Hook>>) {
    let hook={let mut hook=slot.lock().unwrap();if hook.as_ref().is_some_and(|(id,_)|*id==Arc::as_ptr(core) as usize){hook.take()}else{None}};
    if let Some((_,hook))=hook{hook(core);}
}
pub(super) fn restart_cut(core:&Shared){run(core,&RESTART);}
pub(super) fn toggle_cut(core:&Shared){run(core,&TOGGLE);}
pub(super) fn diagnostic_cut(core:&Shared){run(core,&DIAGNOSTICS);}
fn transition(core:&Shared,ops:Vec<Op>) {
    {let mut c=core.lock().unwrap();let result=c.store.apply("review-fixture",None,ops);c.finish_txn(result).unwrap();}
    ext::reconcile(core);
}
fn map(id:&str,backing:&str)->Value {json!({"version":1,"entries":[{"id":id,"backing":backing,"aliases":[]}]})}
fn set(key:&str,value:Value)->Op {Op::Set{key:key.into(),value,expect:None}}
#[tokio::test]
async fn restart_does_not_follow_a_backing_string_that_became_an_alias_at_the_action_cut() {
    let root=tempfile::tempdir().unwrap();let socket=root.path().join("s");let dir=root.path().join("ext");std::fs::create_dir(&dir).unwrap();
    let core=start(socket.clone(),root.path().join("st"),true,Backend::Extensions,Some(dir)).unwrap();let(p,_,_)=crate::client::connect(&socket,"review").await.unwrap();
    p.call("workspace.apply",json!({"ops":[{"op":"set","key":"extension/first-agent","value":{"argv":["first"],"enabled":false}},{"op":"set","key":"extension/other-agent","value":{"argv":["other"],"enabled":false}},{"op":"set","key":"doc/vqro/extension-names","value":map("public-agent","first-agent")}]})).await.unwrap();
    let generation=core.lock().unwrap().exts["other-agent"].generation;
    *RESTART.lock().unwrap()=Some((Arc::as_ptr(&core) as usize,Box::new(|core|transition(core,vec![Op::Delete{key:"extension/first-agent".into(),expect:None},set(crate::extension_names::KEY,map("first-agent","other-agent"))]))));
    let result=p.call("command.invoke",json!({"name":"vqro.extension.restart","args":{"name":"public-agent"}})).await;
    assert!(result.is_err(),"public-agent never identified other-agent");assert_eq!(core.lock().unwrap().exts["other-agent"].generation,generation);
    shutdown(&core).await;
}
#[tokio::test]
async fn toggle_diagnostics_follow_the_actual_queue_head_target() {
    let root=tempfile::tempdir().unwrap();let socket=root.path().join("s");let dir=root.path().join("ext");std::fs::create_dir_all(dir.join("manifests")).unwrap();
    for name in ["first-agent","second-agent"] {std::fs::write(dir.join("manifests").join(format!("{name}.json")),json!({"name":name,"needs":[format!("command/missing-{name}")]}).to_string()).unwrap();}
    let core=start(socket.clone(),root.path().join("st"),true,Backend::Extensions,Some(dir)).unwrap();let(p,_,_)=crate::client::connect(&socket,"review").await.unwrap();
    p.call("workspace.apply",json!({"ops":[{"op":"set","key":"extension/first-agent","value":{"argv":["first"],"enabled":false}},{"op":"set","key":"extension/second-agent","value":{"argv":["second"],"enabled":false}},{"op":"set","key":"doc/vqro/extension-names","value":map("public-agent","first-agent")}]})).await.unwrap();
    *TOGGLE.lock().unwrap()=Some((Arc::as_ptr(&core) as usize,Box::new(|core|transition(core,vec![set(crate::extension_names::KEY,map("public-agent","second-agent"))]))));
    let reply=p.call("command.invoke",json!({"name":"vqro.extension.enable","args":{"name":"public-agent"}})).await.unwrap();
    assert_eq!(p.call("workspace.get",json!({"key":"extension/second-agent"})).await.unwrap()["value"]["enabled"],true);
    assert_eq!(reply["needs_unmet"][0]["cap"],"command/missing-second-agent");shutdown(&core).await;
}
#[tokio::test]
async fn adopted_namespace_facts_are_declared_even_before_the_reconcile_hook() {
    let root=tempfile::tempdir().unwrap();let socket=root.path().join("s");let dir=root.path().join("ext");std::fs::create_dir_all(dir.join("manifests")).unwrap();
    std::fs::write(dir.join("manifests/first-agent.json"),json!({"name":"first-agent","provides":["command/old-feature"]}).to_string()).unwrap();
    std::fs::write(dir.join("manifests/other-agent.json"),json!({"name":"other-agent","needs":["command/old-feature"]}).to_string()).unwrap();
    let core=start(socket.clone(),root.path().join("st"),true,Backend::Extensions,Some(dir)).unwrap();let(p,_,_)=crate::client::connect(&socket,"review").await.unwrap();
    p.call("workspace.apply",json!({"ops":[{"op":"set","key":"extension/first-agent","value":{"argv":["first"],"enabled":false}},{"op":"set","key":"extension/other-agent","value":{"argv":["other"],"enabled":false}},{"op":"set","key":"doc/vqro/extension-names","value":map("public-agent","first-agent")}]})).await.unwrap();
    {
        let mut c=core.lock().unwrap();c.safe_mode_allow.insert("first-agent".into());
        let result=c.store.apply("review-fixture",None,vec![Op::Delete{key:"extension/first-agent".into(),expect:None},set(crate::extension_names::KEY,map("first-agent","other-agent"))]);c.finish_txn(result).unwrap();
        // The core mutex is released between adoption and the supervisor hook in production.
        let legacy=c.snapshot();assert_eq!(legacy["extensions"].as_object().unwrap().len(),1);
        assert_eq!(legacy["safe_mode_allow"],json!([]));
        assert_eq!(legacy["extensions"]["other-agent"]["dependencies"]["needs"][0]["status"],"missing");
        let canonical=c.capture_snapshot().into_value_projected(crate::rpc::LARGE_REPLY_BYTES,true).unwrap();
        assert_eq!(canonical["extensions"]["first-agent"]["backing"],"other-agent");
        let raw=json!({"type":"extension","data":{"name":"first-agent","status":"removed"}});
        let retired=crate::extension_names::Event{raw:raw.clone(),index:c.extension_names.clone(),transition:false};assert!(retired.project(true).is_none());assert_eq!(retired.project(false).unwrap(),raw);
        let result=c.store.apply("review-fixture",None,vec![set("extension/new-agent",json!({"argv":["new"],"enabled":false}))]);c.finish_txn(result).unwrap();
        let fresh=c.snapshot();assert_eq!(fresh["extensions"]["new-agent"]["running"],false);assert_eq!(fresh["extensions"]["new-agent"]["spec_version"],c.store.get("extension/new-agent").unwrap().version);
    }
    shutdown(&core).await;
}
#[tokio::test]
async fn copied_toggle_diagnostics_keep_their_observation_index_for_both_projections() {
    for (enable,canonical) in [(true,false),(true,true),(false,false),(false,true)] {
        let root=tempfile::tempdir().unwrap();let socket=root.path().join("s");let dir=root.path().join("ext");std::fs::create_dir_all(dir.join("manifests")).unwrap();
        for (name,manifest) in [("reader",json!({"name":"reader","needs":[{"cap":"command/old-cap","suggest":"old-provider"}]})),("old-provider",json!({"name":"old-provider","provides":["command/old-cap"]})),("other-agent",json!({"name":"other-agent"}))] {std::fs::write(dir.join("manifests").join(format!("{name}.json")),manifest.to_string()).unwrap();}
        let core=start(socket.clone(),root.path().join("st"),true,Backend::Extensions,Some(dir)).unwrap();let mut hello=json!({"client":"diagnostic-review"});if canonical{hello=crate::client::extension_names_hello(hello);}
        let(p,_,_)=crate::client::connect_with(&socket,hello).await.unwrap();
        p.call("workspace.apply",json!({"ops":[{"op":"set","key":"extension/reader","value":{"argv":["reader"],"enabled":!enable}},{"op":"set","key":"extension/old-provider","value":{"argv":["provider"],"enabled":!enable}},{"op":"set","key":"extension/other-agent","value":{"argv":["other"],"enabled":false}}]})).await.unwrap();
        let old=if enable{"old-provider"}else{"reader"};
        *DIAGNOSTICS.lock().unwrap()=Some((Arc::as_ptr(&core) as usize,Box::new(move |core|transition(core,vec![Op::Delete{key:format!("extension/{old}"),expect:None},set(crate::extension_names::KEY,json!({"version":1,"entries":[{"id":"new-public","backing":"other-agent","aliases":[old]}]}))]))));
        let reply=p.call("command.invoke",json!({"name":if enable{"vqro.extension.enable"}else{"vqro.extension.disable"},"args":{"name":if enable{"reader"}else{"old-provider"}}})).await.unwrap();
        if enable {assert_eq!(reply["needs_unmet"][0]["providers"][0]["name"],"old-provider");assert_eq!(reply["needs_unmet"][0]["cap"],"command/old-cap");}
        else {assert_eq!(reply["breaks"][0]["name"],"reader");}
        shutdown(&core).await;
    }
}
#[tokio::test]
async fn removed_backing_is_not_restartable_even_before_its_runtime_is_reconciled() {
    let root=tempfile::tempdir().unwrap();let socket=root.path().join("s");let dir=root.path().join("ext");std::fs::create_dir(&dir).unwrap();
    let core=start(socket.clone(),root.path().join("st"),true,Backend::Extensions,Some(dir)).unwrap();let(p,_,_)=crate::client::connect(&socket,"tombstone-action").await.unwrap();
    p.call("workspace.apply",json!({"ops":[{"op":"set","key":"extension/old-agent","value":{"argv":["old"],"enabled":false}},{"op":"set","key":"doc/vqro/extension-names","value":map("public-agent","old-agent")}]})).await.unwrap();
    let generation=core.lock().unwrap().exts["old-agent"].generation;
    {let mut c=core.lock().unwrap();let result=c.store.apply("review-fixture",None,vec![Op::Delete{key:"extension/old-agent".into(),expect:None}]);c.finish_txn(result).unwrap();}
    assert!(ext::restart(&core,"public-agent").is_err(),"a tombstone must report not installed before any restart effect");
    assert_eq!(core.lock().unwrap().exts["old-agent"].generation,generation);
    {let mut c=core.lock().unwrap();let result=c.store.apply("review-fixture",None,vec![set("extension/new-agent",json!({"argv":["new"],"enabled":false}))]);c.finish_txn(result).unwrap();}
    assert_eq!(ext::restart(&core,"new-agent").unwrap_err().kind(),"unavailable");
    assert!(!core.lock().unwrap().exts.contains_key("new-agent"));shutdown(&core).await;
}
