//! The extension's real one-source declaration must pass optional panel admission.
use serde_json::{json, Value};
use vqro::ui_model::adaptive::resolve;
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

#[test]
fn standalone_defaults_change_does_not_change_an_explicit_stack_profile() {
    let panel: Value = serde_json::from_str(include_str!("fixtures/client/agent-adaptive.json")).unwrap();
    let mut records = json!({
        "doc/settings/agents": {"values": {"tools":"summary", "thinking":"hide", "history":"show"}},
        "doc/collections/profiles/s": {"values": {"tools":"summary", "thinking":"hide", "history":"show"}}
    });
    let bindings = [json!({"agent-view":"doc/collections/profiles/s"})];
    let before = resolve(&panel, &bindings, &records, 80, 20);
    records["doc/settings/agents"]["values"] = json!({"tools":"show", "thinking":"show", "history":"hide"});
    let standalone = resolve(&panel, &[], &records, 80, 20);
    assert_eq!(standalone.axes["tools"], "show");
    assert_eq!(standalone.axes["thinking"], "show");
    assert_eq!(standalone.axes["history"], "hide");
    assert_eq!(resolve(&panel, &bindings, &records, 80, 20), before);
}
