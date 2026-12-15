//! Review R3: controlled transitions at the old server/action and admission/queue-head cuts.
use super::*;
type Hook=(usize,Box<dyn FnOnce(&Shared)+Send>);
static RESTART:Mutex<Option<Hook>>=Mutex::new(None);
static TOGGLE:Mutex<Option<Hook>>=Mutex::new(None);
fn run(core:&Shared,slot:&Mutex<Option<Hook>>) {
    let hook={let mut hook=slot.lock().unwrap();if hook.as_ref().is_some_and(|(id,_)|*id==Arc::as_ptr(core) as usize){hook.take()}else{None}};
    if let Some((_,hook))=hook{hook(core);}
}
pub(super) fn restart_cut(core:&Shared){run(core,&RESTART);}
pub(super) fn toggle_cut(core:&Shared){run(core,&TOGGLE);}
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
