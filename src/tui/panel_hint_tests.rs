//! Explicit row hints are independent controls, never row/action activation.
use super::*;
use crate::ui_model::panel_hint::{self, Anchor};

fn fixture() -> Arc<Value> {
    let value: Value = serde_json::from_str(include_str!("../../tests/fixtures/client/column-hints.json")).unwrap();
    Arc::new(value["panel"].clone())
}
fn paint(value: &Arc<Value>, state: &mut panel::State, width: u16) -> (Buffer, panel::Hits) {
    let area = Rect::new(0, 0, width, 12);
    let mut buffer = Buffer::empty(area);
    let hits = panel::render_popup(&mut buffer, area, value, state, true, &Palette::default(), &Icons::new(None, false), None);
    (buffer, hits)
}
fn text(buffer: &Buffer) -> String {
    (buffer.area.y..buffer.area.bottom()).map(|y| (buffer.area.x..buffer.area.right()).map(|x| buffer[(x,y)].symbol()).collect::<String>()).collect::<Vec<_>>().join("\n")
}

#[test]
fn panel_hint_column_precedence_explicit_focus_enter_and_selection_close_at_80_40() {
    for width in [80, 40] {
        let value = fixture();
        let before = value.clone();
        let mut state = panel::State::default();
        let (buffer, hits) = paint(&value, &mut state, width);
        assert_eq!(hits.hints.len(), 1, "width={width}: {}", text(&buffer));
        let (rect, target) = &hits.hints[0];
        assert_eq!(target.anchor, Anchor::Column(1));
        assert_eq!(buffer[(rect.x,rect.y)].symbol(), "?");
        assert_eq!(buffer[(rect.x,rect.y)].fg, Palette::default().warn);
        assert!(!text(&buffer).contains("Claim not matched"));
        assert!(!text(&buffer).contains("Badge loses"));
        let targets = hits.hints.iter().map(|(_, target)| target.clone()).collect::<Vec<_>>();
        assert!(hints::row_key(&value, &mut state, &KeyEvent::new(KeyCode::Tab,KeyModifiers::NONE), &targets));
        assert!(state.hint_open.is_none(), "focus never discloses");
        assert!(hints::row_key(&value, &mut state, &KeyEvent::new(KeyCode::Enter,KeyModifiers::NONE), &targets));
        let (shown, _) = paint(&value, &mut state, width);
        assert!(text(&shown).contains("Claim not matched"));
        assert_eq!(value.as_ref(), before.as_ref(), "display leaves callbacks/values untouched");
        let changed = Arc::new(json!({"items":[{"id":"other","text":"Other"}]}));
        paint(&changed, &mut state, width);
        assert!(state.hint_open.is_none());
        assert!(state.hint_focus.is_none());
    }
}

#[test]
fn panel_hint_older_column_capable_client_keeps_literal_uncertainty_and_args() {
    let value = fixture();
    let features: Vec<_> = panel::SUPPORTED.iter().copied().filter(|feature| *feature != "column_hints").collect();
    assert!(features.contains(&"columns"));
    let rows = crate::ui_model::panel::rows_for(&value, &panel::State::default(), &features);
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0].item["text"], "11:14 vqro-lead?: preview");
    assert!(!rows[0].item["columns"].is_array());
    assert_eq!(rows[0].item["args"], json!({"value":{"hint":"literal value"}}));
}

#[test]
fn panel_hint_badge_wins_row_and_message_gets_no_generated_mark() {
    for width in [80,40] {
        let value = Arc::new(json!({"list_footer":false,"items":[
            {"id":"badge","text":"Saved value","hint":"Row loses","badges":[{"text":"Model","hint":"Model not observed"}]},
            {"id":"message","type":"message","text":"alice?","body":"plain body","hint":"Never generated"}
        ]}));
        let mut state = panel::State::default();
        let (buffer,hits) = paint(&value,&mut state,width);
        assert_eq!(hits.hints.len(),1,"{}",text(&buffer));
        assert_eq!(hits.hints[0].1.anchor,Anchor::Badge(0));
        assert!(!text(&buffer).contains("Never generated"));
        assert!(panel_hint::source(&value["items"][1]).is_none());
    }
}

#[test]
fn panel_hint_chips_text_and_clipped_hit_coordinates_are_retained() {
    let value = Arc::new(json!({"list_footer":false,"items":[{"id":"restore","type":"chips","text":"Restored after restart","hint":"Subagents unpause separately","chips":[{"text":"Unpause","command":"fixture.unpause"}]}]}));
    for width in [80,40] {
        let (buffer,mut hits)=paint(&value,&mut panel::State::default(),width);
        assert!(text(&buffer).contains("Restored after restart"));
        assert_eq!(hits.hints.len(),1);
        assert_eq!(hits.chips.len(),1);
        let (rect,target)=hits.hints[0].clone();
        hits.clip_translate(Rect::new(rect.x,rect.y,1,1),3,2);
        assert_eq!(hits.hints[0].0,Rect::new(rect.x+3,rect.y+2,1,1));
        assert_eq!(hits.hints[0].1,target);
        hits.clip_translate(Rect::new(0,20,width,1),0,0);
        assert!(hits.hints.is_empty());
    }
}

#[test]
fn panel_hint_chips_row_text_keeps_previously_fitting_full_control_labels() {
    let value = Arc::new(json!({"list_footer":false,"items":[{"id":"pager","type":"chips","text":"3-11 of 11 tools","chips":[
        {"text":"‹ Prev","short":"‹","command":"fixture.prev"},
        {"text":"· 3-11 of 11 ·","style":"dim"},{"text":"Next ›","style":"dim"}
    ]}]}));
    for width in [80,40] {
        let (buffer,hits)=paint(&value,&mut panel::State::default(),width);
        assert!(text(&buffer).contains("Prev"),"full controls still fit at{width}: {}",text(&buffer));
        assert_eq!(hits.chips.len(),3);
        assert!(hits.chips.iter().all(|(rect,_,_)|rect.y==hits.chips[0].0.y));
    }
}

#[test]
fn panel_hint_individual_chip_metadata_is_ignored_in_this_contract() {
    let value=Arc::new(json!({"list_footer":false,"items":[{"type":"chips","text":"Control strip","chips":[{"text":"Open","hint":"Not part of this item","command":"fixture.open"}]}]}));
    let (buffer,hits)=paint(&value,&mut panel::State::default(),40);
    assert!(hits.hints.is_empty());
    assert!(!text(&buffer).contains("?"));
    assert_eq!(hits.chips.len(),1);
}

#[test]
fn panel_hint_binding_epoch_change_closes_even_identical_row_ids_and_text() {
    let value = fixture();
    let mut state = panel::State::default();
    let rows = panel::rows(&value, &state);
    state.bind_hint_epoch(1);
    state.sync_hints(&rows);
    state.toggle_hint(panel_hint::target(&rows[0]).unwrap());
    state.bind_hint_epoch(1);
    assert!(state.hint_open.is_some());
    state.bind_hint_epoch(2);
    assert!(state.hint_open.is_none());
    assert!(state.hint_focus.is_none());
}

#[test]
fn panel_hint_metadata_does_not_become_filter_text_or_mutate_args() {
    let value = fixture();
    let state = panel::State { filter: "Claim not matched".into(), ..Default::default() };
    assert!(panel::rows(&value, &state).is_empty());
    assert_eq!(value["items"][0]["args"], json!({"value":{"hint":"literal value"}}));
    assert_eq!(panel_hint::source(&json!({"text":"Row","hint":"  one\nline\t only "})),Some((Anchor::Row,"one line only".into())));
}

#[tokio::test]
async fn panel_hint_nonfocusable_header_click_enter_never_runs_or_expands_row() {
    for width in [80,40] {
        let (mut app,_) = super::tests::app();
        app.load(&json!({"epoch":"e","seq":1,"entries":{
            "view/p":{"value":{"kind":"panel","list_footer":false,"items":[
                {"id":"header","type":"header","focusable":false,"text":"Queue 2","hint":"Some may repeat earlier sends","command":"client.palette"},
                {"id":"a","text":"First"},{"id":"b","text":"Second"}]}},
            "layout/main":{"value":{"view":"p"}},"workspace/active":{"value":{"layout":"main"}}
        }}));
        let mut terminal=ratatui::Terminal::new(ratatui::backend::TestBackend::new(width,16)).unwrap();
        terminal.draw(|frame|{app.draw(frame);}).unwrap();
        let (rect,target)=app.hit.panels["p"].hints[0].clone();
        let selected=app.pstate["p"].sel;
        app.panel_mouse_press("p","p",Position::new(rect.x,rect.y),MouseButton::Left,json!({}));
        assert_eq!(app.pstate["p"].hint_open.as_ref(),Some(&target));
        assert_eq!(app.pstate["p"].sel,selected);
        assert!(app.overlay.is_none(),"hint never runs header command");
        assert!(app.pstate["p"].open.is_empty());
        app.panel_key("p","p",KeyEvent::new(KeyCode::Enter,KeyModifiers::NONE),json!({}));
        assert!(app.pstate["p"].hint_open.is_none(),"Enter on focused mark closes only its line");
        assert!(app.overlay.is_none());
        app.panel_key("p","p",KeyEvent::new(KeyCode::Tab,KeyModifiers::NONE),json!({}));
        assert!(app.pstate["p"].hint_open.is_none());
    }
}
