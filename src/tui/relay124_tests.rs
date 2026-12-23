//! Generic current-row following, independent of sidebar labels or extension names.
use super::*;

fn draw(app: &mut App) -> Buffer {
    let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(80, 16)).unwrap();
    terminal.draw(|frame| app.draw(frame)).unwrap();
    terminal.backend().buffer().clone()
}

fn fixture(current: &str, tab: bool) -> App {
    let (mut app, _) = super::tests::app();
    let mut items = ["a", "b", "c", "d"].into_iter().map(|name| json!({
        "id":name,"text":format!("Workspace {name}"),"current_when":{"layout":name},
        "command":"client.layout","args":{"name":name}
    })).collect::<Vec<_>>();
    if tab {
        items[0]["expanded"] = json!(true);
        items[0]["children"] = json!([{"id":"tab-a","text":"Tab A",
            "command":"client.focus","args":{"dir":"next"}}]);
    }
    let layout = json!({"split":"h","sizes":[{"cells":26},1],
        "children":[{"view":"nav"},{"view":"body"}]});
    app.load(&json!({"epoch":"e","seq":1,"entries":{
        "view/nav":{"value":{"kind":"panel","items":items}},
        "view/body":{"value":{"kind":"panel","items":[{"type":"text","text":"Body"}]}},
        "layout/a":{"value":layout.clone()},"layout/b":{"value":layout.clone()},
        "layout/c":{"value":layout.clone()},"layout/d":{"value":layout},
        "workspace/active":{"value":{"layout":current}}
    }}));
    draw(&mut app);
    app
}

fn nav_key(app: &App) -> String {
    app.hit.leaves.iter().find(|(key, _, _)| app.real_view(key) == "nav")
        .unwrap_or_else(|| panic!("navigation occurrence missing: {:?}, window {:?}", app.hit.leaves, app.window)).0.clone()
}

fn selected(app: &App) -> String {
    let key = nav_key(app);
    let value = app.panel_value_for(&key, "nav");
    let state = app.pstate.get(&key).unwrap_or_else(|| panic!("navigation state missing: {key}, states {:?}", app.pstate.keys().collect::<Vec<_>>()));
    panel::rows(&value, state)[state.sel].id.clone()
}

fn key(app: &mut App, code: KeyCode) {
    let key = nav_key(app);
    let ctx = app.ctx_leaf(app.focus);
    app.panel_key(&key, "nav", KeyEvent::new(code, KeyModifiers::NONE), ctx);
    draw(app);
}

fn click(app: &mut App, id: &str) {
    let key = nav_key(app);
    let hits = &app.hit.panels[&key];
    let index = hits.row_ids.iter().find(|(_, row)| row.as_str() == id).unwrap().0;
    let rect = hits.rows.iter().find(|(_, row)| row == index).unwrap().0;
    for kind in [MouseEventKind::Down(MouseButton::Left), MouseEventKind::Up(MouseButton::Left)] {
        app.on_mouse(MouseEvent { kind, column: rect.x + 5, row: rect.y, modifiers: KeyModifiers::NONE });
    }
}

#[tokio::test]
async fn relay124_switch_workspace_popup_starts_first_and_down_enter_selects_a() {
    let mut app = fixture("b", false);
    app.ws.entries.insert("view/switcher".into(), json!({"kind":"panel","title":"Switch workspace","items":[
        {"id":"main","text":"main","current_when":{"layout":"main"},"command":"client.layout","args":{"name":"main"}},
        {"id":"a","text":"a","current_when":{"layout":"a"},"command":"client.layout","args":{"name":"a"}},
        {"id":"b","text":"b","current_when":{"layout":"b"},"command":"client.layout","args":{"name":"b"}},
        {"type":"separator"},
        {"id":"add","text":"Add workspace…","command":"workspace.add"}
    ]}));
    app.open_popup("switcher".into(), 60, json!({}), None);
    let buffer = draw(&mut app);
    let value = app.panel_value_for("@popup", "switcher");
    let rows = panel::rows(&value, &app.pstate["@popup"]);
    assert_eq!(rows[app.pstate["@popup"].sel].id, "main", "popups retain their first-row start, not the current row");
    assert!(rows.iter().any(|row| row.id == "b" && row.item["current"] == true), "current marker remains independent of popup selection");
    let hits = &app.hit.panels["@popup"];
    let index = *hits.row_ids.iter().find(|(_, id)| id.as_str() == "b").unwrap().0;
    let rect = hits.rows.iter().find(|(_, row)| *row == index).unwrap().0;
    assert!((rect.x..rect.right()).any(|x| buffer[(x, rect.y)].symbol() == "*"), "popup still paints the current marker");
    app.on_popup_key(KeyEvent::new(KeyCode::Down, KeyModifiers::NONE));
    draw(&mut app);
    app.on_popup_key(KeyEvent::new(KeyCode::Enter, KeyModifiers::NONE));
    draw(&mut app);
    assert_eq!(app.window.shown(&app.ws).as_deref(), Some("a"), "Down then Enter must switch to a, not activate Add workspace");
    assert_eq!(selected(&app), "a", "pane navigation still follows current after the switch");
}

#[tokio::test]
async fn relay124_initial_selection_follows_current_row_not_first_row() {
    let app = fixture("c", false);
    assert_eq!(selected(&app), "c");
}

#[tokio::test]
async fn relay124_keyboard_navigation_is_temporary_and_escape_returns_to_current() {
    let mut app = fixture("a", false);
    for _ in 0..3 { key(&mut app, KeyCode::Down); }
    assert_eq!(selected(&app), "d", "keyboard navigation must remain free");
    assert_eq!(app.window.shown(&app.ws).as_deref(), Some("a"));
    key(&mut app, KeyCode::Esc);
    assert_eq!(selected(&app), "a", "ending navigation returns to current, not the last cursor");
}

#[tokio::test]
async fn relay124_keyboard_enter_switches_and_retains_the_new_current_row() {
    let mut app = fixture("a", false);
    for _ in 0..3 { key(&mut app, KeyCode::Down); }
    key(&mut app, KeyCode::Enter);
    assert_eq!(app.window.shown(&app.ws).as_deref(), Some("d"));
    assert_eq!(selected(&app), "d");
}

#[tokio::test]
async fn relay124_focus_leave_ends_temporary_navigation() {
    let mut app = fixture("a", false);
    key(&mut app, KeyCode::Down);
    key(&mut app, KeyCode::Down);
    assert_eq!(selected(&app), "c");
    app.focus_to("next");
    draw(&mut app);
    assert_eq!(selected(&app), "a");
}

#[tokio::test]
async fn relay124_external_window_switch_moves_an_existing_keyboard_cursor() {
    let mut app = fixture("a", false);
    key(&mut app, KeyCode::Down);
    app.run_command("client.layout", json!({"name":"c"}), json!({}), None);
    draw(&mut app);
    assert_eq!(app.window.shown(&app.ws).as_deref(), Some("c"));
    assert_eq!(selected(&app), "c");
    app.run_command("client.layout", json!({"name":"a"}), json!({}), None);
    draw(&mut app);
    assert_eq!(selected(&app), "a", "returning to a cached occurrence must not resurrect its old temporary cursor");
}

#[tokio::test]
async fn relay124_row_body_click_band_follows_the_switched_workspace_after_paint() {
    let mut app = fixture("a", false);
    click(&mut app, "c");
    assert_eq!(app.window.shown(&app.ws).as_deref(), Some("c"), "control: a row-body click invokes its command");
    assert_eq!(selected(&app), "c", "control: the same click selects the target");
    draw(&mut app);
    assert_eq!(selected(&app), "c");
}

#[tokio::test]
async fn relay124_tab_click_selects_then_focus_leave_follows_its_workspace() {
    let mut app = fixture("a", true);
    click(&mut app, "tab-a");
    assert_eq!(selected(&app), "tab-a", "the immediate click selection is the tab");
    assert_eq!(app.focus, 1, "its command transfers focus into the pane");
    draw(&mut app);
    assert_eq!(selected(&app), "a", "neutral selection follows the existing layout marker, not a new tab marker");
}

#[tokio::test]
async fn relay124_immediate_row_body_click_already_switches_and_selects_control() {
    let mut app = fixture("a", false);
    click(&mut app, "c");
    assert_eq!(app.window.shown(&app.ws).as_deref(), Some("c"));
    assert_eq!(selected(&app), "c", "the existing press/release path already selects and invokes");
}

#[tokio::test]
async fn relay124_collapsed_current_uses_nearest_visible_ancestor_without_opening_it() {
    let mut app = fixture("c", false);
    app.ws.entries.insert("view/nav".into(), json!({"kind":"panel","items":[
        {"id":"folder","text":"Folder","expanded":false,"children":[
            {"id":"worktree","text":"Worktree C","current_when":{"layout":"c"},
             "command":"client.layout","args":{"name":"c"}}]},
        {"id":"other","text":"Other","command":"client.layout","args":{"name":"d"}}
    ]}));
    app.invalidate_panel("nav");
    draw(&mut app);
    key(&mut app, KeyCode::Down);
    assert_eq!(selected(&app), "other", "keyboard navigation is still temporary");
    app.focus_to("next");
    draw(&mut app);
    assert_eq!(selected(&app), "folder");
    assert_ne!(app.pstate[&nav_key(&app)].open.get("folder"), Some(&true), "following never expands the user's collapsed tree");
}

#[tokio::test]
async fn relay124_filtered_out_current_has_no_neutral_band_and_keeps_search() {
    let mut app = fixture("c", false);
    let panel_key = nav_key(&app);
    app.pstate.get_mut(&panel_key).unwrap().filter = "Workspace a".into();
    draw(&mut app);
    app.focus_to("next");
    draw(&mut app);
    app.focus_to("prev");
    let buffer = draw(&mut app);
    let panel_key = nav_key(&app);
    assert_eq!(app.pstate[&panel_key].filter, "Workspace a");
    let area = app.hit.panels[&panel_key].area;
    let selection = Palette::default().selected();
    let band = |cell: &ratatui::buffer::Cell| selection.bg.is_some_and(|bg| cell.bg == bg)
        || (selection.add_modifier.contains(Modifier::REVERSED) && cell.modifier.contains(Modifier::REVERSED));
    assert!(!(area.y..area.bottom()).any(|y| (area.x..area.right()).any(|x| band(&buffer[(x,y)]))),
        "a hidden current row is not permission to band another filtered result");
    key(&mut app, KeyCode::Enter);
    assert_eq!(app.window.shown(&app.ws).as_deref(), Some("c"), "no band means no implicit Enter target");
    assert_eq!(app.pstate[&nav_key(&app)].filter, "Workspace a");
    click(&mut app, "a");
    draw(&mut app);
    assert_eq!(app.window.shown(&app.ws).as_deref(), Some("a"), "an explicit row click still selects and invokes");
    assert_eq!(selected(&app), "a");
}

#[tokio::test]
async fn relay124_unmarked_panel_keeps_its_ordinary_independent_cursor_control() {
    let mut app = fixture("a", false);
    app.ws.entries.insert("view/nav".into(), json!({"kind":"panel","items":[
        {"id":"plain-a","text":"Plain A","command":"client.copy","args":{"text":"a"}},
        {"id":"plain-b","text":"Plain B","command":"client.copy","args":{"text":"b"}}
    ]}));
    app.invalidate_panel("nav");
    draw(&mut app);
    key(&mut app, KeyCode::Down);
    key(&mut app, KeyCode::Esc);
    app.focus_to("next");
    draw(&mut app);
    app.focus_to("prev");
    draw(&mut app);
    assert_eq!(selected(&app), "plain-b", "a current-row mechanism must not change unmarked panels");
}
