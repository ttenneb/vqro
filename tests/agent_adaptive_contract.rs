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
fn restored_unattributed_native_user_has_unknown_sender_and_menu_provenance_in_the_rust_model() {
    let value: Value = serde_json::from_str(include_str!("fixtures/client/agent-adaptive.json")).unwrap();
    let mut enhanced = panel::BASE_FEATURES.to_vec();
    enhanced.extend(["message", "card", "fold"]);
    for features in [panel::BASE_FEATURES, enhanced.as_slice()] {
        let rows = panel::rows_for(&value, &Default::default(), features);
        let message = rows.iter().find(|row| row.id == "m:question").unwrap();
        assert_eq!(message.item["text"], "unknown sender?");
        assert_eq!(message.item["style"], "plain", "an unknown sender is not a matched human");
        let details: Vec<&Value> = message.item["menu"].as_array().expect("message provenance menu").iter()
            .filter(|action| action["label"] == "Copy details").collect();
        assert_eq!(details.len(), 1);
        assert_eq!(details[0]["command"], "client.copy");
        assert!(!rows.iter().any(|row| row.item["text"].as_str().unwrap_or("").starts_with("Sender not recorded")));
        let copied: Value = serde_json::from_str(details[0]["args"]["text"].as_str().unwrap()).unwrap();
        assert_eq!(copied, json!({"sender_status": "Sender not recorded"}));
        assert!(!rows.iter().any(|row| row.id == "conversation-gap"));
    }
    assert!(!value.to_string().contains("retained history"));
}

#[test]
fn reported_time_with_unknown_sender_has_the_decided_caption_in_either_panel_profile() {
    let value: Value = serde_json::from_str(include_str!("fixtures/client/agent-quiet-time.json")).unwrap();
    let mut enhanced = panel::BASE_FEATURES.to_vec();
    enhanced.extend(["message", "card", "fold"]);
    for features in [panel::BASE_FEATURES, enhanced.as_slice()] {
        let rows = panel::rows_for(&value, &Default::default(), features);
        let message = rows.iter().find(|row| row.id == "m:m1").unwrap();
        assert_eq!(message.item["text"], "unknown sender? · 18:38");
        assert!(!rows.iter().any(|row| row.item["text"].as_str().unwrap_or("").starts_with("Sender not recorded")));
    }
}

#[test]
fn a_tiny_lazy_thought_cannot_be_omitted_by_a_presentation_hint() {
    let fixture: Value = serde_json::from_str(include_str!("fixtures/client/agent-view-modes.json")).unwrap();
    let mut value = fixture["cases"].as_array().unwrap().iter()
        .find(|case| case["name"] == "ordinary-lazy-thinking-admission").unwrap()["panel"].clone();
    let row = value["items"].as_array_mut().unwrap().iter_mut().find(|row| row["id"] == "th:m").unwrap();
    // Exactly the live 290f0ab5 adaptive path: strip actions/menu but leave
    // whole-thoughts' on_toggle, then attempt to omit the interactive row.
    row.as_object_mut().unwrap().remove("actions");
    row.as_object_mut().unwrap().remove("menu");
    row["presentation"] = json!({"when":{"thinking":["show"]},"otherwise":"omit"});
    value["kind"] = json!("panel");
    let error = Store::in_memory().apply("fixture", None, vec![Op::Set {
        key: "view/agent-example".into(), value, expect: None,
    }]).expect_err("on_toggle must not be hidden through omit even for a 26-byte thought");
    assert!(format!("{error:?}").contains("malformed optional panel adaptive/presentation"));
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
        let mut declaration = source.clone();
        declaration["kind"] = json!("panel");
        Store::in_memory().apply("fixture", None, vec![Op::Set {
            key: "view/agent-example".into(), value: declaration, expect: None,
        }]).unwrap_or_else(|error| panic!("{} must pass real core admission: {error:?}", case["name"]));
        assert!(source.get("presentation").is_none(), "axis semantics are producer-resolved");
        // Local adaptation is size-only. An old client profile cannot reinterpret Summary.
        let state = adaptive::resolve(source, &[json!({"agent-view":"doc/stack"})],
            &json!({"doc/stack":{"values":{"thinking":"show","tools":"show"}}}), 160, 45);
        let value = adaptive::effective(source, &state);
        let rows = panel::rows_for(&value, &Default::default(), &features);
        let ids: Vec<_> = rows.iter().filter(|row| mode_row(&row.id)).map(|row| row.id.clone()).collect();
        assert_eq!(json!(ids), case["expected"], "{}", case["name"]);
        if let Some(lazy) = case["lazy"].as_str() {
            let row = rows.iter().find(|row| row.id == lazy).unwrap();
            assert_eq!(row.item["on_toggle"]["command"], "agents.thinking_detail");
            assert!(row.item.get("presentation").is_none(), "interactive lazy rows must never carry omit");
        }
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
