//! Window-local folding, distinct from shared saved-default edits.
use super::*;

fn setup() -> App {
    let (mut app, _) = tests::app();
    app.connected = false;
    let tabs: Vec<Value> = (0..5).map(|i| json!({
        "id":format!("entry-{i}"),"title":format!("Child {i}"),"expanded":false,
        "size":{"cells":14},"min_rows":6,"node":{"view":format!("p{i}")}
    })).collect();
    app.ws.entries.insert("layout/main".into(), json!({
        "presentation":"stack","id":"helpers","title":"Five children","tabs":tabs
    }));
    for i in 0..5 {
        app.ws.entries.insert(format!("view/p{i}"), json!({
            "kind":"panel","title_right":"● idle","title_right_style":"ok",
            "items":[{"type":"text","text":format!("body-{i}")}]
        }));
    }
    app
}

fn paint(app: &mut App, width: u16, height: u16) -> Buffer {
    let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(width, height)).unwrap();
    terminal.draw(|frame| app.draw(frame)).unwrap();
    terminal.backend().buffer().clone()
}

#[tokio::test]
async fn relay128_five_collapsed_children_show_titles_and_status_without_bodies() {
    let mut app = setup();
    let buf = paint(&mut app, 60, 12);
    let stack = &app.hit.stacks[0];
    assert_eq!(stack.entries.len(), 5);
    for entry in &stack.entries {
        assert_eq!(entry.body_rows, 0);
        assert_eq!(entry.title.height, 1);
        assert_eq!(entry.handle.height, 0);
        let row: String = (entry.title.x..entry.title.right()).map(|x| buf[(x,entry.title.y)].symbol()).collect();
        assert!(row.contains("Child") && row.contains('●') && row.contains('▸'), "{row}");
    }
    let rendered: String = buf.content.iter().map(|cell| cell.symbol()).collect();
    assert!(!rendered.contains("body-"));
    assert!(app.command_submissions.is_empty());
}

#[tokio::test]
async fn relay128_bulk_actions_fold_every_child_only_in_the_invoking_window() {
    let mut app = setup();
    let mut other = setup();
    paint(&mut app, 60, 12);
    paint(&mut other, 60, 12);
    let before = app.ws.entries.clone();
    // Stack menu context targets the Stack, not a stale child left in surrounding context.
    let context = json!({"stack_id":"helpers","stack_entry_id":"deleted-child"});
    app.stack_command(&json!({"action":"expand_all"}), &context);
    paint(&mut app, 60, 12);
    assert!(app.hit.stacks[0].entries.iter().all(|entry| entry.body_rows == 14));
    let key = app.hit.stacks[0].key.clone();
    assert_eq!(app.stacks[&key].expanded.len(), 5, "offscreen children are included");
    assert!(app.stacks[&key].expanded.values().all(|expanded| *expanded));
    assert_eq!(app.ws.entries, before, "folding never writes shared defaults");
    paint(&mut other, 60, 12);
    assert!(other.hit.stacks[0].entries.iter().all(|entry| entry.body_rows == 0));
    app.stack_command(&json!({"action":"collapse_all","stack_id":"helpers"}), &json!({}));
    paint(&mut app, 60, 12);
    assert!(app.hit.stacks[0].entries.iter().all(|entry| entry.body_rows == 0));
    assert!(app.stacks[&key].expanded.values().all(|expanded| !*expanded));
    assert_eq!(app.ws.entries, before);
    assert!(app.command_submissions.is_empty());
}

#[tokio::test]
async fn relay128_bulk_collapse_preserves_drafts_and_returns_body_focus_to_its_title() {
    let mut app = setup();
    app.ws.entries.insert("view/p0".into(), json!({"kind":"panel","items":[
        {"id":"draft","type":"composer","essential":true,"autofocus":true,
         "prefill":"keep this draft","command":"fixture.send"}
    ]}));
    paint(&mut app, 80, 30);
    app.stack_command(&json!({"action":"expand","stack_id":"helpers","entry_id":"entry-0"}), &json!({}));
    paint(&mut app, 80, 30);
    let view = app.leaves.iter().find(|view| app.real_view(view) == "p0").unwrap().clone();
    app.focus = app.leaves.iter().position(|key| key == &view).unwrap();
    app.stack_title = None;
    app.stack_command(&json!({"action":"collapse_all","stack_id":"helpers"}), &json!({}));
    paint(&mut app, 80, 30);
    assert_eq!(app.stack_title.as_ref().map(|(_,entry)| entry.as_str()), Some("entry-0"));
    assert!(app.hit.stacks[0].entries.iter().all(|entry| entry.body_rows == 0));
    assert_eq!(app.pstate[&view].composers["draft"].editor.string(), "keep this draft");
    assert!(app.command_submissions.is_empty());
}

#[tokio::test]
async fn relay128_bulk_collapse_of_an_outer_stack_returns_nested_focus_to_outer_entry_title() {
    let mut app = setup();
    let root = app.ws.entries.get_mut("layout/main").unwrap();
    root["tabs"][0]["expanded"] = json!(true);
    root["tabs"][0]["size"] = json!({"cells":20});
    root["tabs"][0]["node"] = json!({"presentation":"stack","id":"nested","title":"Nested","tabs":[
        {"id":"inner","title":"Inner","size":{"cells":14},"node":{"view":"p0"}}
    ]});
    paint(&mut app, 80, 40);
    app.focus = app.leaves.iter().position(|view| app.real_view(view) == "p0").unwrap();
    app.stack_title = None;
    app.stack_command(&json!({"action":"collapse_all","stack_id":"helpers"}), &json!({}));
    paint(&mut app, 80, 40);
    let outer = app.hit.stacks.iter().find(|s| s.id == "helpers").unwrap();
    assert!(outer.entries.iter().all(|entry| entry.body_rows == 0));
    assert_eq!(app.stack_title, Some((outer.key.clone(), "entry-0".into())));
}

#[tokio::test]
async fn relay128_bulk_actions_keep_the_existing_mouse_capture_guard() {
    let mut app = setup();
    app.ws.entries.get_mut("layout/main").unwrap()["tabs"][0]["expanded"] = json!(true);
    paint(&mut app, 80, 30);
    let view = app.leaves.iter().find(|view| app.real_view(view) == "p0").unwrap().clone();
    app.mouse_owner = Some(view);
    for action in ["expand_all", "collapse_all"] {
        app.message.clear();
        let before = app.stacks[&app.hit.stacks[0].key].expanded.clone();
        app.stack_command(&json!({"action":action,"stack_id":"helpers"}), &json!({}));
        assert!(app.message.contains("Finish the current mouse gesture"));
        assert_eq!(app.stacks[&app.hit.stacks[0].key].expanded, before);
    }
    app.mouse_owner = None;
}

#[tokio::test]
async fn relay128_local_choice_survives_same_entry_rebind_and_shared_default_changes() {
    let mut app = setup();
    paint(&mut app, 80, 30);
    app.stack_command(&json!({"action":"expand","stack_id":"helpers","entry_id":"entry-0"}), &json!({}));
    let mut rebound = app.ws.entries["view/p0"].clone();
    rebound["resource"] = json!("new-runtime-binding");
    app.ws.entries.insert("view/p0".into(), rebound);
    // Migration edits shared defaults but is not a new local folding choice.
    app.ws.entries.get_mut("layout/main").unwrap()["tabs"][0]["expanded"] = json!(false);
    paint(&mut app, 80, 30);
    assert_eq!(app.hit.stacks[0].entries[0].body_rows, 14);
    app.stack_command(&json!({"action":"collapse","stack_id":"helpers","entry_id":"entry-0"}), &json!({}));
    app.ws.entries.get_mut("layout/main").unwrap()["tabs"][0]["expanded"] = json!(true);
    paint(&mut app, 80, 30);
    assert_eq!(app.hit.stacks[0].entries[0].body_rows, 0);
}
