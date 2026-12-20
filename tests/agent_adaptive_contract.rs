//! The extension's real one-source declaration must pass optional panel admission.
use serde_json::Value;
use vqro::store::{Op, Store};

#[test]
fn ordinary_agent_adaptive_publication_is_an_admitted_panel() {
    let panel: Value = serde_json::from_str(include_str!("fixtures/client/agent-adaptive.json")).unwrap();
    let mut declaration = panel;
    declaration["kind"] = "panel".into();
    Store::in_memory()
        .apply("fixture", None, vec![Op::Set {
            key: "view/agent-example".into(), value: declaration, expect: None,
        }])
        .expect("the agent publisher and generic presentation contract agree");
}
