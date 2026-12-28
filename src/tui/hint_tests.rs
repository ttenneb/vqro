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
async fn hint_chip_starts_hidden_keyboard_focus_enter_and_short_question_toggle() {
    let (mut app, _) = super::tests::app();
    app.options_menu(&fixture(), json!({"panel":"p"}), None);
    let before = draw(&mut app, 80, 20);
    assert!(app.hit.overlay_hint.is_some());
    assert!(!text(&before).contains("send now or after work"));
    key(&mut app, KeyCode::Tab);
    assert!(app.picker_hints.focused);
    key(&mut app, KeyCode::Enter);
    assert!(app.picker_hints.shown);
    assert!(
        matches!(app.overlay, Some(Overlay::Menu { sel: 0, .. })),
        "chip Enter never chooses"
    );
    assert!(text(&draw(&mut app, 80, 20)).contains("send now or after work"));
    key(&mut app, KeyCode::Char('?'));
    assert!(!app.picker_hints.shown);
    app.on_key(KeyEvent::new(KeyCode::BackTab, KeyModifiers::SHIFT));
    assert!(!app.picker_hints.focused);
    key(&mut app, KeyCode::Enter);
    assert!(
        matches!(&app.overlay,Some(Overlay::Input{item,..})if item.args==json!({"keep":"yes","value":"auto"})),
        "real value unchanged"
    );
}

#[tokio::test]
async fn hint_chip_click_is_not_a_choice_and_shown_rows_fit_at_eighty_and_forty() {
    for width in [80, 40] {
        let (mut app, _) = super::tests::app();
        app.options_menu(&fixture(), json!({}), None);
        draw(&mut app, width, 20);
        let chip = app.hit.overlay_hint.unwrap();
        click(&mut app, chip.x + 1, chip.y);
        assert!(app.picker_hints.shown);
        assert!(matches!(app.overlay, Some(Overlay::Menu { sel: 0, .. })));
        let buffer = draw(&mut app, width, 20);
        let screen = text(&buffer);
        for hint in [
            "send now or after work",
            "after current tool",
            "after it finishes",
        ] {
            assert!(screen.contains(hint), "{width}: {screen}");
        }
        let rows: Vec<_> = screen.lines().collect();
        let label = rows.iter().position(|r| r.contains("Auto")).unwrap();
        if width == 40 {
            assert!(!rows[label].contains("send now"));
            assert!(rows[label + 1].contains("send now"));
        } else {
            assert!(rows[label].contains("send now"));
        }
        let y = rows
            .iter()
            .position(|r| r.contains("after current tool"))
            .unwrap() as u16;
        let x = rows[y as usize].find("after current tool").unwrap() as u16;
        assert_eq!(
            buffer[(x, y)].fg,
            Palette::default().style(Some("dim")).fg.unwrap()
        );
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
    assert!(app.picker_hints.shown);
    key(&mut app, KeyCode::Char('?'));
    assert!(app.picker_hints.shown);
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
async fn hint_scrolled_multiline_menu_click_uses_the_rendered_logical_index() {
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
async fn hint_absent_null_and_empty_buffers_are_identical_and_reopening_hides() {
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
        key(&mut app, KeyCode::Char('?'));
        assert!(app.picker_hints.shown);
        app.options_menu(&fixture(), json!({}), None);
        assert!(!app.picker_hints.shown);
    }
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
