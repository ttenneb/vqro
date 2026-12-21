//! Real Python producer publications through the clients' common panel contracts.
use serde_json::{json, Value};
use vqro::store::{Op, Store};
use vqro::ui_model::{adaptive, panel};

#[test]
fn ordinary_agent_adaptive_publication_is_an_admitted_panel() {
    let mut declaration: Value = serde_json::from_str(include_str!("fixtures/client/agent-adaptive.json")).unwrap();
    declaration["kind"] = "panel".into();
    Store::in_memory()
        .apply("fixture", None, vec![Op::Set {
            key: "view/agent-example".into(), value: declaration, expect: None,
        }])
        .expect("the real agent publisher passes generic admission");
}

#[test]
fn restored_native_user_is_an_ordinary_you_message_in_the_rust_model() {
    let value: Value = serde_json::from_str(include_str!("fixtures/client/agent-adaptive.json")).unwrap();
    let mut enhanced = panel::BASE_FEATURES.to_vec();
    enhanced.extend(["message", "card", "fold"]);
    for features in [panel::BASE_FEATURES, enhanced.as_slice()] {
        let rows = panel::rows_for(&value, &Default::default(), features);
        let message = rows.iter().find(|row| row.id == "m:question").unwrap();
        assert_eq!(message.item["text"], "You");
        assert!(!rows.iter().any(|row| row.id == "conversation-gap"));
    }
    assert!(!value.to_string().contains("retained history"));
}

fn mode_row(id: &str) -> bool {
    ["t:", "th:", "g:", "thinking:"].iter().any(|prefix| id.starts_with(prefix))
}

#[test]
fn ordinary_and_stack_axis_matrix_and_attached_pager_use_real_producer_rows() {
    let fixture: Value = serde_json::from_str(include_str!("fixtures/client/agent-view-modes.json")).unwrap();
    let mut features = panel::BASE_FEATURES.to_vec();
    features.extend(["message", "card", "fold", "markdown", "columns", "column_actions", "actions", "pin", "composer"]);
    for case in fixture["cases"].as_array().unwrap() {
        let source = &case["panel"];
        assert!(source.get("presentation").is_none(), "axis semantics are producer-resolved");
        // Local adaptation is size-only. An old client profile cannot reinterpret Summary.
        let state = adaptive::resolve(source, &[json!({"agent-view":"doc/stack"})],
            &json!({"doc/stack":{"values":{"thinking":"show","tools":"show"}}}), 160, 45);
        let value = adaptive::effective(source, &state);
        let rows = panel::rows_for(&value, &Default::default(), &features);
        let ids: Vec<_> = rows.iter().filter(|row| mode_row(&row.id)).map(|row| row.id.clone()).collect();
        assert_eq!(json!(ids), case["expected"], "{}", case["name"]);
        if let Some(pager) = case["pager"].as_str() {
            assert!(!rows.iter().any(|row| row.id == pager), "pager folds with its group");
            let mut opened = panel::State::default();
            opened.open.insert("g:0".into(), true);
            let rows = panel::rows_for(&value, &opened, &features);
            let pager_index = rows.iter().position(|row| row.id == pager).unwrap();
            let reply_index = rows.iter().position(|row| row.id == case["reply"].as_str().unwrap()).unwrap();
            assert!(pager_index < reply_index, "pager stays before final reply inside its table");
            assert_eq!(rows[pager_index].item["type"], "chips");
        }
    }
}
