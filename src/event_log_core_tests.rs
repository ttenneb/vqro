use super::*;
use crate::{core::Core,store::{Store,Op},principal::Attribution};
use std::sync::mpsc;

#[tokio::test]
async fn provider_and_adopted_agent_epoch_projection_does_not_copy_native_facts() {
    use crate::adapter::{AdapterHandle,AdapterEvent};
    use crate::provider::ProviderInfo;
    let (tx,rx)=mpsc::channel();let (release,start)=mpsc::channel();let mut c=Core::new(Store::in_memory(),None,"unused".into(),false).unwrap();let epoch=c.epoch.clone();
    c.recorder=Recorder::test_paused_writer(&epoch,start,move |line|{tx.send(line.to_vec()).unwrap();Ok(())});
    let (commands,_)=tokio::sync::mpsc::unbounded_channel();let handle=AdapterHandle {name:"provider-private".into(),capabilities:json!({}),session:None,context:None,cmds:commands};
    c.install_provider(handle,false,false).unwrap();
    c.on_adapter_event("provider-private",AdapterEvent::Registered(ProviderInfo {connection:1,instance:"instance-private".into(),role:"runtime".into(),software:json!({"name":"SECRET-SOFTWARE","version":"0"})}));
    let generation=c.providers["provider-private"].generation;
    let facts=json!({"backend_ref":"reference-private","incarnation":"incarnation-private","kind":"agent","name":"SECRET-NAME","title":"SECRET-TITLE","state":"live","cwd":"SECRET-CWD","data":{"agent":{"epoch":"agent-epoch-private","secret":"SECRET-DATA"}},"argv":["SECRET-ARGV"],"status":"SECRET-STATUS"});
    let facts:crate::adapter::ResourceFacts=serde_json::from_value(facts).unwrap();let _initial_id=c.upsert_resource("provider-private",facts.clone()).unwrap();
    c.upsert_resource("provider-private",facts).unwrap();
    c.on_adapter_event("provider-private",AdapterEvent::Connected(false,Some("SECRET-PROVIDER-ERROR".into())));
    release.send(()).unwrap();
    let value:Value=serde_json::from_slice(&rx.recv_timeout(Duration::from_secs(2)).unwrap()).unwrap();assert_eq!(value["kind"],"provider.connect");assert_eq!(value["provider_generation"],generation);assert!(!value.to_string().contains("SECRET"));
    let value:Value=serde_json::from_slice(&rx.recv_timeout(Duration::from_secs(2)).unwrap()).unwrap();assert_eq!(value["kind"],"agent.epoch");assert_eq!(value["agent_epoch"],digest("agent-epoch-private").unwrap().text());assert!(!value.to_string().contains("SECRET"));
    let value:Value=serde_json::from_slice(&rx.recv_timeout(Duration::from_secs(2)).unwrap()).unwrap();assert_eq!(value["kind"],"provider.disconnect");assert!(!value.to_string().contains("SECRET"));
    assert!(rx.try_recv().is_err(),"unchanged epoch must not produce an observation");
}

#[test]
fn transaction_projection_has_no_change_note_key_value_label_or_cause_extras() {
    let (tx,rx)=mpsc::channel();let (release,start)=mpsc::channel();let mut c=Core::new(Store::in_memory(),None,"unused".into(),true).unwrap();
    c.recorder=Recorder::test_paused_writer(&c.epoch,start,move |line|{tx.send(line.to_vec()).unwrap();Ok(())});
    let mut attribution=Attribution {actor:Some("actor-private".into()),principal:Some("principal-private".into()),label:Some("SECRET-LABEL".into()),..Default::default()};
    attribution.causality.correlation=Some("trace-private".into());
    attribution.causality.cause=Some(json!({"kind":"effect","id":"effect-private","boot":"boot-private","provenance":"asserted","secret":"SECRET-CAUSE-EXTRA"}));
    let transaction=c.store.apply_context("writer-private",None,attribution,Some("SECRET-NOTE".into()),vec![Op::Set {key:"doc/SECRET-KEY".into(),value:json!("SECRET-VALUE"),expect:None}]).unwrap();
    c.finish_txn(Ok(transaction.clone())).unwrap();
    let mut failure=crate::rpc::RpcError::new("invalid","SECRET-ERROR");failure.data.as_mut().unwrap()["content"]=json!("SECRET-BODY");assert!(c.finish_txn(Err(failure)).is_err());
    release.send(()).unwrap();
    let value:Value=serde_json::from_slice(&rx.recv_timeout(Duration::from_secs(2)).unwrap()).unwrap();
    assert_eq!(value["kind"],"transaction.commit");assert_eq!(value["txn"],transaction.id);assert_eq!(value["changes"],1);
    let line=value.to_string();for secret in ["SECRET-LABEL","SECRET-CAUSE-EXTRA","SECRET-NOTE","SECRET-KEY","SECRET-VALUE","writer-private","actor-private","principal-private","trace-private","effect-private","boot-private"] {assert!(!line.contains(secret));}
    assert_eq!(value["trace"],digest("trace-private").unwrap().text());assert_eq!(value["parent"]["boot"],digest("boot-private").unwrap().text());
    let value:Value=serde_json::from_slice(&rx.recv_timeout(Duration::from_secs(2)).unwrap()).unwrap();assert_eq!(value["kind"],"transaction.reject");assert!(!value.to_string().contains("SECRET"));
}
