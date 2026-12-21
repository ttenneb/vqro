//! The renderer must project rows with the same features it advertises.
use super::*;

#[test]
fn tui_feature_requirements_match_advertised_projection() {
    for feature in ["layout_stack@1", "adaptive_panel@1", "presentation_profile@1"] {
        let value = json!({"requires":[feature], "items":[
            {"id":"stand-in", "text":"Startup stand-in", "requires_absent":[feature]},
            {"id":"native", "text":"Native", "requires":[feature], "fallback":{"text":"Fallback"}}
        ]});
        assert!(panel::missing(&value).is_empty(), "advertised {feature} is supported");
        let rows = panel::rows(&value, &panel::State::default());
        assert_eq!(rows.iter().map(|r| r.id.as_str()).collect::<Vec<_>>(), ["native"]);
        assert_eq!(rows[0].item["text"], "Native");
    }
}

#[tokio::test]
async fn tui_feature_startup_standins_do_not_block_small_stack_input() {
    // The production startup row shape: command/menu stand-ins are not optional
    // input context once the renderer advertises the adaptive enhancement.
    let mut value: Value = serde_json::from_str(include_str!("../../tests/fixtures/client/agent-adaptive.json")).unwrap();
    value["kind"] = json!("panel");
    for category in ["identity", "skills", "commands", "extensions", "prompts"] {
        value["items"].as_array_mut().unwrap().insert(0, json!({
            "id":format!("startup:{category}"), "type":"text", "text":format!("Startup {category}"),
            "requires_absent":["adaptive_panel@1"], "focusable":true,
            "command":"agents.startup", "args":{"category":category,"resource":"r2"},
            "menu":[{"label":"Full start-up details and sources…", "command":"agents.startup"}],
            "children":[{"type":"text","style":"warn","text":"Incomplete start-up details: extensions (partial)"}]
        }));
    }
    for width in [40,52,80,120] {
        let (mut app,_) = tests::app();
        app.ws.entries.insert("view/p".into(), value.clone());
        app.ws.entries.insert("layout/main".into(), json!({"presentation":"stack","id":"s","title":"Startup",
            "tabs":[{"id":"a","title":"Agent","size":{"cells":28},"node":{"view":"p"}}]}));
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(width,50)).unwrap();
        terminal.draw(|f| app.draw(f)).unwrap();
        let screen: String = terminal.backend().buffer().content.iter().map(|cell| cell.symbol()).collect();
        assert!(!screen.contains("Startup identity"), "width={width}: stand-in must be dropped");
        assert!(!screen.contains("Pane too small"), "width={width}: hidden startup rows are not input context");
        let key = app.leaves[0].clone();
        assert!(!app.hit.panels[&key].composers.is_empty());
        let id = app.pstate[&key].editing.clone().expect("agent autofocus");
        app.panel_key(&key,&key,KeyEvent::new(KeyCode::Char('x'),KeyModifiers::NONE),json!({}));
        assert_eq!(app.pstate[&key].composers[&id].editor.string(), "x");
        assert!(app.command_submissions.is_empty(), "typing must not dispatch a send");
    }
}

#[test]
fn tui_feature_cache_navigation_and_detail_share_the_projection() {
    let value = Arc::new(json!({"list_detail":{"requires":["adaptive_panel@1"]},"items":[
        {"id":"stand-in","text":"Hidden","requires_absent":["adaptive_panel@1"],"children":[{"text":"Hidden child"}]},
        {"id":"native","text":"Native","requires":["adaptive_panel@1"],"detail_panel":{"items":[{"text":"Details"}]}},
        {"id":"fallback","text":"Unsupported","requires":["future-feature"],"fallback":{"text":"Readable fallback"}}
    ]}));
    let mut state = panel::State::default();
    let base = state.prepare(&value);
    assert!(base.rows.iter().any(|row| row.id == "stand-in"), "other model consumers keep their defaults");
    let full = state.prepare_for(&value, panel::SUPPORTED);
    assert!(!Arc::ptr_eq(&base, &full), "feature set is a preparation cache key");
    assert_eq!(full.rows.iter().map(|row| row.id.as_str()).collect::<Vec<_>>(), ["native","fallback"]);
    assert!(panel::reveal(&value, &mut state, "stand-in").is_none());
    assert!(panel::parent_ids(&value, &state).is_empty());
    assert!(panel::reveal(&value, &mut state, "native").is_some());
    assert!(panel::list_detail(&value, &state));
    assert_eq!(panel::selected_detail(&value, &state).unwrap().0, "native");
    assert!(panel::rows(&value, &state).iter().any(|row| row.item["text"] == "Readable fallback"));
    state.prepare(&value); // Even a predecessor cache for another consumer cannot leak into detail selection.
    assert_eq!(panel::selected_detail(&value, &state).unwrap().0, "native");
}

#[test]
fn tui_feature_reconciliation_and_input_signature_ignore_hidden_controls() {
    let value = json!({"items":[
        {"id":"hidden","text":"Hidden safety context","essential":true,"requires_absent":["adaptive_panel@1"],
         "on_toggle":{"command":"ignored"},"expanded":false,"children":[{"text":"Old"}]},
        {"id":"native","text":"Visible","requires":["adaptive_panel@1"],
         "fallback":{"type":"composer","id":"unused-input","text":"Unused input","essential":true},
         "detail_panel":{"requires":["future-feature"],"items":[{"essential":true,"text":"Unavailable detail"}]}}
    ]});
    let mut state = panel::State::default();
    state.open.insert("hidden".into(), true);
    state.resync_lazy_for(&value, panel::SUPPORTED);
    assert_eq!(state.open.get("hidden"), Some(&true), "unpainted stand-in cannot reset lazy state");
    let signature = stack_input::signature(&value).to_string();
    assert!(!signature.contains("Hidden safety context"));
    assert!(!signature.contains("Unused input"), "native support excludes the fallback input");
    assert!(!signature.contains("Unavailable detail"), "unsupported details have no editable context");
    let composer = json!({"items":[{"type":"composer","id":"stand-in","text":"Old input",
        "requires_absent":["adaptive_panel@1"]}]});
    state.composers.insert("stand-in".into(), crate::ui_model::composer::Composer::new(&composer["items"][0]));
    state.retire_composers_for(&composer, panel::SUPPORTED);
    assert!(!state.composers.contains_key("stand-in"), "unsupported declaration is not a live input identity");
}
