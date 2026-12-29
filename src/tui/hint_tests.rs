//! Hint disclosure is local presentation, never a choice or invocation.
use super::*;

fn key(app: &mut App, code: KeyCode) {
    app.on_key(KeyEvent::new(code, KeyModifiers::NONE));
}
fn draw(app: &mut App, width: u16, height: u16) -> Buffer {
    let mut terminal =
        ratatui::Terminal::new(ratatui::backend::TestBackend::new(width, height)).unwrap();
    terminal
        .draw(|frame| {
            app.draw_menu_overlay(
                frame,
                Rect::new(0, 0, width, height),
                &Palette::default(),
                &Icons::new(None, false),
            )
        })
        .unwrap();
    terminal.backend().buffer().clone()
}
fn text(buffer: &Buffer) -> String {
    let area = buffer.area;
    (area.y..area.bottom())
        .map(|y| {
            (area.x..area.right())
                .map(|x| buffer[(x, y)].symbol())
                .collect::<String>()
        })
        .collect::<Vec<_>>()
        .join("\n")
}
fn fixture() -> Value {
    json!({"text":"When to send","command":"fixture.pick","args":{"keep":"yes"},"value":"auto","options":[
        {"label":"Auto","value":"auto","input":"chosen auto","hint":"send now or after work"},
        {"label":"Steer","value":"steer","input":"chosen steer","hint":"after current tool"},
        {"label":"Queue","value":"queue","input":"chosen queue","hint":"after it finishes"}]})
}
fn click(app: &mut App, x: u16, y: u16) {
    app.on_mouse(MouseEvent {
        kind: MouseEventKind::Down(MouseButton::Left),
        column: x,
        row: y,
        modifiers: KeyModifiers::NONE,
    });
}

#[tokio::test]
async fn picker_focused_hint_is_inline_and_enter_keeps_exact_choice() {
    for width in [80, 40] {
        let (mut app, _) = super::tests::app();
        app.options_menu(&fixture(), json!({"panel":"p"}), None);
        let before = text(&draw(&mut app, width, 20));
        assert!(app.hit.overlay_hint.is_none(), "picker has no global disclosure button");
        assert!(before.lines().any(|line| line.contains("Auto") && line.contains("send now or after work")), "{width}: {before}");
        assert!(!before.contains("after current tool"));
        assert!(!before.contains("Esc close"));
        key(&mut app, KeyCode::Down);
        let focused = text(&draw(&mut app, width, 20));
        assert!(focused.lines().any(|line| line.contains("Steer") && line.contains("after current tool")));
        assert!(!focused.contains("send now or after work"));
        assert!(matches!(app.overlay, Some(Overlay::Menu { sel: 1, .. })), "focus never chooses");
        key(&mut app, KeyCode::Up);
        key(&mut app, KeyCode::Enter);
        assert!(matches!(&app.overlay,Some(Overlay::Input{item,..})if item.args==json!({"keep":"yes","value":"auto"})), "real value unchanged");
    }
}

#[tokio::test]
async fn picker_hint_cells_focus_without_choosing_and_keep_dim_inline_at_80_40() {
    for width in [80, 40] {
        let (mut app, _) = super::tests::app();
        app.options_menu(&fixture(), json!({}), None);
        draw(&mut app, width, 20);
        let question = app.hit.overlay_option_hints.iter().find(|(_, index)| *index == 1).unwrap().0;
        click(&mut app, question.x, question.y);
        assert!(matches!(app.overlay, Some(Overlay::Menu { sel: 1, .. })), "? focuses but never chooses");
        let buffer = draw(&mut app, width, 20);
        let screen = text(&buffer);
        assert!(screen.lines().any(|line| line.contains("Steer") && line.contains("after current tool")), "{width}: {screen}");
        assert!(!screen.contains("send now or after work"));
        assert!(!screen.contains("after it finishes"));
        let help = app.hit.overlay_option_hints.iter().find(|(_, index)| *index == 1).unwrap().0;
        assert_eq!(buffer[(help.x,help.y)].fg, Palette::default().style(Some("dim")).fg.unwrap());
        click(&mut app, help.x, help.y);
        assert!(matches!(app.overlay, Some(Overlay::Menu { sel: 1, .. })), "inline explanation is display-only");
        key(&mut app, KeyCode::Enter);
        assert!(matches!(&app.overlay,Some(Overlay::Input{item,..})if item.args==json!({"keep":"yes","value":"steer"})));
    }
}

#[tokio::test]
async fn hint_filter_question_is_text_and_f1_does_not_change_selection_or_values() {
    let (mut app, _) = super::tests::app();
    let options = (0..12)
        .map(|i| {
            json!({"label":format!("Choice {i}{}",if i==7{"?"}else{""}),
        "value":i,"input":format!("chosen {i}"),"hint":"secret not a search label"})
        })
        .collect::<Vec<_>>();
    app.options_menu(
        &json!({"command":"fixture.pick","options":options}),
        json!({}),
        None,
    );
    key(&mut app, KeyCode::F(1));
    assert!(!app.picker_hints.shown, "picker focus owns inline help, not the global toggle");
    key(&mut app, KeyCode::Char('?'));
    assert!(!app.picker_hints.shown);
    assert!(matches!(&app.overlay,Some(Overlay::Menu{query,..})if query=="?"));
    assert_eq!(app.pick_matches(), vec![7]);
    key(&mut app, KeyCode::Enter);
    assert!(matches!(&app.overlay,Some(Overlay::Input{item,..})if item.args["value"]==7));
    app.options_menu(
        &json!({"command":"fixture.pick","options":options}),
        json!({}),
        None,
    );
    for c in "secret".chars() {
        key(&mut app, KeyCode::Char(c));
    }
    assert_eq!(app.overlay_len(), 0, "hint prose is never a search key");
}

#[tokio::test]
async fn hint_menu_group_and_hint_rows_keep_exact_mouse_choice_mapping() {
    let (mut app, _) = super::tests::app();
    app.row_menu(&json!({"menu":[{"label":"First","command":"fixture.first","input":"first","hint":"first explanation"},
        {"label":"Second","command":"fixture.second","input":"second","hint":"second explanation","group":"next"}]}),json!({}),None);
    key(&mut app, KeyCode::Char('?'));
    let buffer = draw(&mut app, 40, 16);
    let screen = text(&buffer);
    let hint_y = screen
        .lines()
        .position(|r| r.contains("first explanation"))
        .unwrap() as u16;
    let list = app.hit.overlay.unwrap().1;
    click(&mut app, list.x + 2, hint_y);
    assert!(
        matches!(app.overlay, Some(Overlay::Menu { .. })),
        "hint line is not an action"
    );
    let second_y = screen.lines().position(|r| r.contains("Second")).unwrap() as u16;
    click(&mut app, list.x + 2, second_y);
    assert!(
        matches!(&app.overlay,Some(Overlay::Input{prompt,..})if prompt=="second"),
        "group/hint lines never shift the target"
    );
}

#[tokio::test]
async fn hint_scrolled_inline_picker_click_uses_the_rendered_logical_index() {
    let (mut app, _) = super::tests::app();
    app.options_menu(&json!({"command":"fixture.pick","options":(0..15).map(|i|json!({
        "label":format!("Choice {i:02}"),"value":i,"input":format!("chosen {i}"),"hint":"one short explanatory hint"})).collect::<Vec<_>>()}),json!({}),None);
    key(&mut app, KeyCode::F(1));
    for _ in 0..13 {
        key(&mut app, KeyCode::Down);
    }
    draw(&mut app, 40, 10);
    let (_, list, _) = app.hit.overlay.unwrap();
    let (line, index) = app
        .hit
        .overlay_lines
        .iter()
        .enumerate()
        .find_map(|(line, index)| index.map(|index| (line, index)))
        .unwrap();
    assert!(index > 0, "actually scrolled");
    click(&mut app, list.x + 2, list.y + line as u16);
    assert!(
        matches!(&app.overlay,Some(Overlay::Input{item,..})if item.args["value"]==index as u64)
    );
}

#[tokio::test]
async fn hint_absent_null_empty_buffers_match_and_reopening_resets_picker_focus() {
    for width in [80, 40] {
        let (mut app, _) = super::tests::app();
        let mut plain = fixture();
        for option in plain["options"].as_array_mut().unwrap() {
            option.as_object_mut().unwrap().remove("hint");
        }
        app.options_menu(&plain, json!({}), None);
        let baseline = draw(&mut app, width, 20);
        assert!(app.hit.overlay_hint.is_none());
        for value in [Value::Null, json!(" \n "), json!(false)] {
            let mut inert = plain.clone();
            for option in inert["options"].as_array_mut().unwrap() {
                option["hint"] = value.clone();
            }
            app.options_menu(&inert, json!({}), None);
            assert_eq!(draw(&mut app, width, 20), baseline);
            assert!(app.hit.overlay_hint.is_none());
        }
        app.options_menu(&fixture(), json!({}), None);
        key(&mut app, KeyCode::Down);
        assert!(text(&draw(&mut app,width,20)).contains("after current tool"));
        app.options_menu(&fixture(), json!({}), None);
        assert!(!app.picker_hints.shown);
        let reopened=text(&draw(&mut app,width,20));
        assert!(reopened.contains("send now or after work"));
        assert!(!reopened.contains("after current tool"));
    }
}

#[tokio::test]
async fn ordinary_menu_hints_keep_explicit_keyboard_disclosure() {
    let (mut app, _) = super::tests::app();
    app.row_menu(&json!({"menu":[{"label":"Inspect","command":"fixture.inspect","input":"inspect","hint":"Only after explicit activation"}]}),json!({}),None);
    let before=text(&draw(&mut app,80,20));
    assert!(!before.contains("Only after explicit activation"));
    assert!(app.hit.overlay_hint.is_some());
    key(&mut app,KeyCode::Tab);
    key(&mut app,KeyCode::Enter);
    assert!(app.picker_hints.shown);
    assert!(matches!(app.overlay,Some(Overlay::Menu{..})),"help activation never invokes");
    assert!(text(&draw(&mut app,80,20)).contains("Only after explicit activation"));
    key(&mut app,KeyCode::Esc);
    assert!(app.overlay.is_none());
}

#[tokio::test]
async fn picker_focus_keeps_popup_size_and_esc_without_border_hint() {
    for width in [80,40] {
        let (mut app, _) = super::tests::app();
        app.options_menu(&fixture(),json!({}),None);
        draw(&mut app,width,20);
        let first=app.hit.overlay.unwrap().0;
        key(&mut app,KeyCode::Down);
        let shown=text(&draw(&mut app,width,20));
        assert_eq!(app.hit.overlay.unwrap().0,first,"focus does not resize picker");
        assert!(!shown.contains("Esc close"));
        key(&mut app,KeyCode::Esc);
        assert!(app.overlay.is_none(),"Esc still closes");
    }
}

#[test]
fn picker_origin_is_display_metadata_not_action_equality() {
    let plain=Item::from_entry(&json!({"label":"Pick","command":"fixture.pick","args":{"value":{"hint":"actual data"}}}));
    let mut picker=plain.clone();picker.option_picker=true;
    assert!(plain.same_action(&picker));
    assert_eq!(picker.args,json!({"value":{"hint":"actual data"}}));
}

#[test]
fn hint_changes_are_not_action_changes_and_values_named_hint_are_preserved() {
    let original = json!({"label":"Pick","command":"fixture.pick","hint":"top help","options":[{"label":"One","hint":"help","value":{"hint":"actual data"}}]});
    let mut changed = original.clone();
    changed["hint"] = json!("different");
    changed["options"][0]["hint"] = json!("different");
    assert!(Item::from_entry(&original).same_action(&Item::from_entry(&changed)));
    changed["options"][0]["value"]["hint"] = json!("different data");
    assert!(!Item::from_entry(&original).same_action(&Item::from_entry(&changed)));
}
