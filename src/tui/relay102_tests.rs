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
async fn relay115_ordinary_agent_beside_collapsed_collection_keeps_box_footer_and_full_height() {
    let (mut app,_) = tests::app();
    app.ws.entries.insert("view/p".into(),agent());
    app.ws.entries.insert("layout/main".into(),json!({"split":"h","sizes":[{"cells":62},1],"children":[
        {"view":"p"},{"presentation":"stack","id":"helpers","title":"Phase 2 agents","tabs":
            (0..5).map(|i|json!({"id":format!("child{i}"),"title":format!("Child {i}"),"expanded":false,"node":{"view":"p"}})).collect::<Vec<_>>()}]}));
    let mut terminal=ratatui::Terminal::new(ratatui::backend::TestBackend::new(124,48)).unwrap();
    terminal.draw(|f|app.draw(f)).unwrap();
    let key=app.leaves[0].clone();
    assert!(!app.has_stack_ancestor(&key));
    let value=app.effective_panel(&key,app.panel_source(&key));
    assert_ne!(value["_tui_compact_panel"],json!(true),"ordinary60x45 inner pane must not compact by width");
    let buf=terminal.backend().buffer();
    let left=|y| (0..62).map(|x|buf[(x,y)].symbol()).collect::<String>();
    assert!((1..=3).any(|y|left(y).contains("Ordinary retained history")),"transcript starts at top, not a ten-line bottom tail");
    assert!((1..47).any(|y|left(y).trim_matches(|c:char|c.is_whitespace()||c=='│')=="Pi"),"producer footer must actually paint");
    let editor=app.hit.panels[&key].composers[0].0;
    assert!(left(editor.y.saturating_sub(1)).matches('─').count()>20,"boxed editor retains its upper rule");
    let id=app.pstate[&key].editing.clone().expect("autofocus");
    app.panel_key(&key,&key,KeyEvent::new(KeyCode::Char('x'),KeyModifiers::NONE),json!({}));
    assert_eq!(app.pstate[&key].composers[&id].editor.string(),"x");
    assert!(app.command_submissions.is_empty());
}

#[tokio::test]
async fn relay115_default_and_28_row_children_keep_input_with_producer_height_policy() {
    for width in [40,62,80] { for body in [14,28] {
        let (mut app,_) = tests::app();
        app.ws.entries.insert("view/p".into(),agent());
        app.ws.entries.insert("layout/main".into(),json!({"presentation":"stack","id":"s","title":"Helpers",
            "tabs":[{"id":"a","title":"Agent","size":{"cells":body},"node":{"view":"p"}}]}));
        let screen=paint(&mut app,width,50);let key=app.leaves[0].clone();
        let value=app.effective_panel(&key,app.panel_source(&key));
        assert_eq!(value["_tui_compact_panel"],json!(body<18),"width={width}, body={body}");
        assert!(!screen.contains("Pane too small"),"width={width}, body={body}");
        let id=app.pstate[&key].editing.clone().expect("child autofocus");
        app.panel_key(&key,&key,KeyEvent::new(KeyCode::Char('x'),KeyModifiers::NONE),json!({}));
        assert_eq!(app.pstate[&key].composers[&id].editor.string(),"x","width={width}, body={body}");
        assert!(app.command_submissions.is_empty());
    } }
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
