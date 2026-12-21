//! Ordinary upgraded panes must not inherit Stack ancestor-clip admission.
use super::*;
fn agent() -> Value {
    let mut value: Value = serde_json::from_str(include_str!("../../tests/fixtures/client/agent-adaptive.json")).unwrap();
    value["kind"] = json!("panel");
    value["items"].as_array_mut().unwrap().insert(2, json!({"id":"old-output","type":"text","wrap":true,"group":"agent-output","text":(0..100).map(|i|format!("Ordinary retained history {i}\n")).collect::<String>()}));
    value
}
fn paint(app:&mut App,w:u16,h:u16)->String {
    let mut terminal=ratatui::Terminal::new(ratatui::backend::TestBackend::new(w,h)).unwrap();
    terminal.draw(|f|app.draw(f)).unwrap();
    terminal.backend().buffer().content.iter().map(|cell|cell.symbol()).collect()
}
#[tokio::test]
async fn ordinary_and_stack_own_history_scroll_keep_the_agent_input_editable() {
    for stacked in [false,true] {
        for width in [52,120] {
            let (mut app,_) = tests::app();
            app.ws.entries.insert("view/p".into(),agent());
            app.ws.entries.insert("layout/main".into(),if stacked {json!({"presentation":"stack","id":"s","title":"Helpers","tabs":[{"id":"a","title":"Agent","size":{"cells":40},"node":{"view":"p"}}]})} else {json!({"tabs":[{"title":"Ordinary agent","node":{"view":"p"}}],"active":0})});
            let screen=paint(&mut app,width,50);
            let key=app.leaves[0].clone();
            assert_eq!(app.has_stack_ancestor(&key),stacked);
            assert_eq!(app.occurrences[&key].stacks.is_empty(),!stacked);
            assert!(!screen.contains("Pane too small"),"stacked={stacked}, width={width}: scrolling old coverage metadata away is not a too-small input");
            assert!(!app.hit.panels[&key].composers.is_empty());
            let id=app.pstate[&key].editing.clone().expect("agent autofocus");
            app.panel_key(&key,&key,KeyEvent::new(KeyCode::Char('x'),KeyModifiers::NONE),json!({}));
            assert_eq!(app.pstate[&key].composers[&id].editor.string(),"x");
            assert!(app.command_submissions.is_empty(),"typing never dispatches a send");
        }
    }
}
#[tokio::test]
async fn working_activity_does_not_block_small_stack_child_input() {
    // Actual Python producer output, kept exact by test_agent_history_context.
    let mut panel: Value = serde_json::from_str(include_str!("../../tests/fixtures/client/agent-working.json")).unwrap();
    panel["kind"] = json!("panel");
    for width in [52,120] {
        let (mut app,_) = tests::app();
        app.ws.entries.insert("view/p".into(),panel.clone());
        app.ws.entries.insert("layout/main".into(),json!({"presentation":"stack","id":"s","title":"Working agent","tabs":[{"id":"a","title":"Agent","size":{"cells":28},"node":{"view":"p"}}]}));
        let screen = paint(&mut app,width,50);
        let key = app.leaves[0].clone();
        assert!(app.has_stack_ancestor(&key));
        assert!(!screen.contains("Pane too small"),"width={width}: activity is not required input context");
        assert!(!app.hit.panels[&key].composers.is_empty());
        let id = app.pstate[&key].editing.clone().expect("working agent autofocus");
        app.panel_key(&key,&key,KeyEvent::new(KeyCode::Char('x'),KeyModifiers::NONE),json!({}));
        assert_eq!(app.pstate[&key].composers[&id].editor.string(),"x");
        assert!(app.command_submissions.is_empty(),"typing must not dispatch a send");
        assert!(!stack_input::signature(&panel).to_string().contains("t:running"));
    }
}
#[tokio::test]
async fn ordinary_actually_tiny_adaptive_input_stays_read_only() {
    let (mut app,_)=tests::app();
    app.ws.entries.insert("view/p".into(),agent());
    app.ws.entries.insert("layout/main".into(),json!({"view":"p"}));
    assert!(paint(&mut app,20,12).contains("Pane too small"));
    let id=app.pstate["p"].composers.keys().next().unwrap().clone();
    app.pstate.get_mut("p").unwrap().editing=Some(id.clone());
    app.panel_key("p","p",KeyEvent::new(KeyCode::Char('x'),KeyModifiers::NONE),json!({}));
    assert!(app.pstate["p"].composers[&id].editor.string().is_empty());
    assert!(app.paste_text("not retained"));
    assert!(app.pstate["p"].composers[&id].editor.string().is_empty());
    assert!(app.command_submissions.is_empty());
}
