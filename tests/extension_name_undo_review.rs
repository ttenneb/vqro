//! Review R1: immutable backing keys in undo must never acquire today's alias meaning.
use serde_json::json;
use vqro::store::{Store,Op};
fn set(key:&str,value:serde_json::Value)->Op {Op::Set{key:key.into(),value,expect:None}}
fn delete(key:&str)->Op {Op::Delete{key:key.into(),expect:None}}
#[test]
fn historical_delete_name_reuse_and_tombstone_cannot_restore_under_another_identity() {
    let mut store=Store::in_memory();
    store.apply("fixture",None,vec![set("extension/first-agent",json!({"argv":["first-program"],"enabled":false}))]).unwrap();
    let deleted=store.apply("fixture",None,vec![delete("extension/first-agent")]).unwrap();
    store.apply("fixture",None,vec![set("extension/second-agent",json!({"argv":["second-program"],"enabled":false})),set("doc/vqro/extension-names",json!({"version":1,"entries":[{"id":"first-agent","backing":"second-agent","aliases":[]}]}))]).unwrap();
    store.apply("fixture",None,vec![delete("extension/second-agent")]).unwrap();
    let before=serde_json::to_value(store.entries()).unwrap();
    vqro::extension_names::Index::read(store.entries()).expect("the pre-undo namespace is valid, not recovery metadata");
    let history=store.history(256).len();
    assert!(store.revert("fixture",deleted.id).is_err(),"undo must fail namespace validation, not reroute custody");
    assert_eq!(serde_json::to_value(store.entries()).unwrap(),before);assert_eq!(store.history(256).len(),history);
    assert!(store.get("extension/first-agent").is_none());assert!(store.get("extension/second-agent").is_none());
}
