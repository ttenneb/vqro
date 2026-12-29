//! Relay174: generic panel offsets cannot outlive the last full page.
use super::{icons::Icons, panel, theme::Palette};
use super::clip_buffer::Buffer;
use crate::ui_model::panel::State;
use crossterm::event::{KeyCode, KeyEvent, KeyModifiers, MouseButton, MouseEventKind};
use ratatui::layout::Rect;
use serde_json::{json, Value};
use std::sync::Arc;

fn fixture() -> Arc<Value> {
    Arc::new(serde_json::from_str(include_str!("../../tests/fixtures/client/sidebar-scroll-clamp.json")).unwrap())
}

fn paint(value: &Arc<Value>, state: &mut State, width: u16, height: u16) -> String {
    let area = Rect::new(0, 0, width, height);
    let mut buffer = Buffer::empty(area);
    panel::render(&mut buffer, area, value, state, true, &Palette::default(), &Icons::default(), None);
    (0..height).map(|y| (0..width).map(|x| buffer[(x, y)].symbol()).collect::<String>()).collect::<Vec<_>>().join("\n")
}

fn bottom(value: &Arc<Value>, state: &mut State, width: u16) {
    paint(value, state, width, 22);
    state.manual_scroll = true;
    state.top = usize::MAX;
    paint(value, state, width, 22);
    assert_eq!(state.top, 3, "25 rows minus22 visible");
}

#[test]
fn relay174_republish_empty_and_taller_viewport_clamp_at_80_and_40() {
    for width in [80, 40] { for change in ["remove", "empty", "taller"] {
        let value = fixture();
        let mut state = State::default();
        bottom(&value, &mut state, width);
        let mut next = (*value).clone();
        match change {
            "remove" => next["items"].as_array_mut().unwrap().truncate(5),
            "empty" => next["items"] = json!([]),
            _ => {}
        }
        let screen = paint(&Arc::new(next), &mut state, width, if change == "taller" {30} else {22});
        assert_eq!(state.top, 0, "width={width} change={change}");
        assert!(state.manual_scroll, "a geometry clamp is not a follow/navigation request");
        if change == "empty" { assert!(state.scroll_anchor.is_none()); }
        else { assert!(screen.contains("Repository 00")); }
    }}
}

#[test]
fn relay174_shrink_keeps_a_surviving_anchor_when_it_is_still_in_range() {
    for width in [80, 40] {
        let value = fixture();
        let mut state = State::default();
        paint(&value, &mut state, width, 10);
        state.manual_scroll = true;
        state.top = 3;
        paint(&value, &mut state, width, 10);
        let anchor = state.scroll_anchor.as_ref().unwrap().row.clone();
        let mut next = (*value).clone();
        next["items"][8]["children"].as_array_mut().unwrap().truncate(11);
        paint(&Arc::new(next), &mut state, width, 10);
        assert_eq!(state.top, 3);
        assert_eq!(state.scroll_anchor.as_ref().unwrap().row, anchor);
        assert!(state.manual_scroll);
    }
}

#[tokio::test]
async fn relay174_caret_and_keyboard_collapse_show_all_fitting_rows_at_80_and_40() {
    for width in [80, 40] { for keyboard in [false, true] {
        let (mut app, _) = super::tests::app();
        app.ws.entries.insert("view/probe".into(), (*fixture()).clone());
        app.leaves = vec!["probe".into()];
        let draw = |app: &mut super::App| {
            let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(width, 24)).unwrap();
            app.hit.leaves = vec![("probe".into(), Rect::new(0, 0, width, 24), Rect::new(1, 1, width - 2, 22))];
            terminal.draw(|frame| { app.draw_view(frame, "probe", Rect::new(0, 0, width, 24), true, &Palette::default(), &Icons::default()); }).unwrap();
            (0..24).map(|y| (0..width).map(|x| terminal.backend().buffer()[(x, y)].symbol()).collect::<String>()).collect::<Vec<_>>().join("\n")
        };
        draw(&mut app);
        app.pstate.get_mut("probe").unwrap().sel = 8;
        super::tests::panel_mouse(&mut app, MouseEventKind::ScrollDown, 4, 4);
        draw(&mut app);
        assert_eq!(app.pstate["probe"].top, 3);
        if keyboard {
            assert!(app.panel_key("probe", "probe", KeyEvent::new(KeyCode::Left, KeyModifiers::NONE), json!({})));
        } else {
            let caret = app.hit.panels["probe"].expanders[0].0;
            super::tests::panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), caret.x, caret.y);
            super::tests::panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), caret.x, caret.y);
        }
        let screen = draw(&mut app);
        assert_eq!(app.pstate["probe"].open.get("group"), Some(&false), "keyboard={keyboard}");
        assert_eq!(app.pstate["probe"].top, 0, "width={width} keyboard={keyboard}");
        for index in 0..8 { assert!(screen.contains(&format!("Repository {index:02}")), "{screen}"); }
        assert!(screen.contains("Workspace group"));
        assert!(!screen.contains("Pane 00"));
    }}
}
