//! Named regressions for relay144; every changing case runs at both80/40 columns.
use super::{compose, icons::Icons, panel, theme::Palette};
use super::clip_buffer::Buffer;
use crate::ui_model::panel::State;
use ratatui::layout::Rect;
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashMap};
use std::sync::Arc;

fn publication(count: usize, queue: usize, growth: Option<(usize, usize)>, pinned: usize) -> Arc<Value> {
    let mut items: Vec<Value> = (0..count).map(|index| {
        let mut text = format!("Row {index:04}");
        if let Some((row, lines)) = growth.filter(|(row, _)| *row == index) {
            for line in 1..lines { text.push_str(&format!("\nExpanded {row:04} line {line:02}")); }
        }
        json!({"id":format!("r{index:04}"),"type":"text","text":text,"wrap":true,"focusable":true})
    }).collect();
    if queue > 0 {
        items.push(json!({"id":"queue","type":"header","text":"Queue","expanded":true,
            "children":(0..queue).map(|index|json!({"id":format!("q{index:04}"),"text":format!("Queued {index:04}"),"focusable":true})).collect::<Vec<_>>()}));
    }
    items.extend((0..pinned).map(|index|json!({"id":format!("p{index:04}"),"type":"text","text":"Pinned","pin":"bottom"})));
    let entries = BTreeMap::from([("view/probe".into(),json!({"kind":"panel","follow":true,"list_footer":false,"items":items}))]);
    Arc::new(compose::resolve("probe", &entries, &HashMap::new()).0)
}

fn draw(value: &Arc<Value>, state: &mut State, width: u16) -> String {
    let area = Rect::new(0, 0, width, 14);
    let mut buffer = Buffer::empty(area);
    let hits = panel::render(&mut buffer, area, value, state, true, &Palette::default(), &Icons::default(), None);
    let first = hits.rows.iter().map(|(rect, _)| rect.y).min().unwrap_or(area.y);
    (0..width).map(|x| buffer[(x, first)].symbol()).collect::<String>()
}

fn reader(value: &Arc<Value>, state: &mut State, width: u16, top: usize) -> String {
    draw(value, state, width);
    // These are the same client-local mutations as a wheel event; the live pty proof also sends SGR wheels.
    state.manual_scroll = true;
    state.top = top;
    draw(value, state, width)
}

fn selected(value: &Arc<Value>, state: &State) -> String {
    panel::rows(value, state)[state.sel].id.clone()
}

#[test]
fn cap_append_while_wheel_scrolled_preserves_surviving_top_at_80_and_40() {
    for width in [80, 40] {
        let before = publication(2200, 0, None, 0);
        let after = publication(2232, 0, None, 0);
        let mut state = State::default();
        let line = reader(&before, &mut state, width, 1500);
        let id = state.scroll_anchor.as_ref().unwrap().row.clone();
        assert_eq!(draw(&after, &mut state, width), line, "width{width}");
        assert_eq!(state.scroll_anchor.as_ref().unwrap().row, id);
        assert!(state.manual_scroll);
    }
}

#[test]
fn cap_append_preserves_keyboard_selected_row_id_at_80_and_40() {
    for width in [80, 40] {
        let before = publication(2200, 0, None, 0);
        let after = publication(2232, 0, None, 0);
        let mut state = State::default();
        draw(&before, &mut state, width);
        state.sel = panel::rows(&before, &state).iter().position(|row| row.id == "r0352").unwrap();
        draw(&before, &mut state, width);
        assert_eq!(selected(&before, &state), "r0352");
        draw(&after, &mut state, width);
        assert_eq!(selected(&after, &state), "r0352", "width{width}");
    }
}

#[test]
fn queue_growth_spending_the_cap_preserves_reader_at_80_and_40() {
    for width in [80, 40] {
        let before = publication(2200, 0, None, 0);
        let after = publication(2200, 8, None, 0);
        let mut state = State::default();
        let line = reader(&before, &mut state, width, 1500);
        let top = state.top;
        assert_eq!(draw(&after, &mut state, width), line, "width{width}");
        assert_eq!(state.top, top - 9, "queue header and8children spend the same unchanged budget");
    }
}

#[test]
fn growth_above_preserves_row_and_intra_row_line_at_80_and_40() {
    for width in [80, 40] {
        let before = publication(256, 0, Some((100, 25)), 0);
        let mut after = (*before).clone();
        after["items"][0]["text"] = json!((0..20).map(|line|format!("Expanded first {line:02}")).collect::<Vec<_>>().join("\n"));
        let after = Arc::new(after);
        let mut state = State::default();
        let line = reader(&before, &mut state, width, 103);
        assert!(line.contains("Expanded 0100 line 03"), "{line}");
        assert_eq!(state.scroll_anchor.as_ref().unwrap().line, 3);
        let top = state.top;
        assert_eq!(draw(&after, &mut state, width), line, "width{width}");
        assert_eq!(state.scroll_anchor.as_ref().unwrap().row, "r0100");
        assert_eq!(state.scroll_anchor.as_ref().unwrap().line, 3);
        assert_eq!(state.top, top + 19);
    }
}

fn near_tail(width: u16) -> (State, String) {
    let before = publication(80, 20, None, 0);
    let mut state = State::default();
    let line = reader(&before, &mut state, width, 70);
    assert!(line.contains("Row 0070"), "{line}");
    (state, line)
}

#[test]
fn removal_near_tail_clamps_excess_offset_at_80_and_40() {
    for width in [80, 40] {
        let (mut state, _) = near_tail(width);
        let line = draw(&publication(80, 0, None, 0), &mut state, width);
        assert!(line.contains("Row 0066"), "width{width}: {line}");
        assert_eq!(state.top, 66, "relay174: 80 rows minus 14 visible, not blank over-scroll at 70");
    }
}

#[test]
fn layout_clamp_does_not_resume_follow_after_removal_at_80_and_40() {
    for width in [80, 40] {
        let (mut state, _) = near_tail(width);
        let line = draw(&publication(80, 0, None, 0), &mut state, width);
        assert_eq!(state.top, 66, "relay174: clamp only the now-invalid excess offset");
        assert!(state.manual_scroll, "a content clamp cannot requestLatest");
        assert_eq!(draw(&publication(81, 0, None, 0), &mut state, width), line, "width{width}");
        assert!(state.manual_scroll);
        assert_eq!(state.scroll_anchor.as_ref().unwrap().row, "r0066");
    }
}

#[test]
fn republish_below_growth_and_pinned_height_are_stable_at_80_and_40() {
    for width in [80, 40] {
        for after in [publication(256, 0, None, 1), publication(256, 0, Some((255, 20)), 1), publication(256, 0, None, 8)] {
            let before = publication(256, 0, None, 1);
            let mut state = State::default();
            let line = reader(&before, &mut state, width, 120);
            assert_eq!(draw(&after, &mut state, width), line, "width{width}");
        }
    }
}

#[test]
fn explicit_latest_and_scroll_back_to_tail_still_follow_at_80_and_40() {
    for width in [80, 40] {
        let value = publication(256, 0, None, 0);
        let mut state = State::default();
        reader(&value, &mut state, width, 120);
        state.manual_scroll = false;
        state.follow_end = None; // Existing explicitLatest action, not a geometry clamp.
        draw(&value, &mut state, width);
        let next = publication(257, 0, None, 0);
        draw(&next, &mut state, width);
        assert_eq!(selected(&next, &state), "r0256");
        assert!(state.scroll_anchor.as_ref().unwrap().following);
        state.manual_scroll = true;
        state.top -= 3;
        draw(&next, &mut state, width);
        state.top += 3;
        draw(&next, &mut state, width);
        assert!(!state.manual_scroll, "explicit wheel return to tail resumesfollow");
    }
}

#[test]
fn actually_omitted_anchor_uses_nearest_surviving_successor_at_80_and_40() {
    for width in [80, 40] {
        let value = publication(256, 0, None, 0);
        let mut state = State::default();
        reader(&value, &mut state, width, 120);
        let mut next = (*value).clone();
        next["items"].as_array_mut().unwrap().retain(|row|row["id"] != "r0120");
        let line = draw(&Arc::new(next), &mut state, width);
        assert!(line.contains("Row 0121"), "{line}");
        assert!(state.manual_scroll);
    }
}

#[test]
fn validation_cache_copy_preserves_anchor_and_pending_wheel_at_80_and_40() {
    for width in [80, 40] {
        let before = publication(2200, 0, None, 0);
        let after = publication(2232, 0, None, 0);
        let mut state = State::default();
        reader(&before, &mut state, width, 1500);
        let old = state.scroll_anchor.as_ref().unwrap().row[1..].parse::<usize>().unwrap();
        let mut validation = state.clone();
        draw(&after, &mut validation, width);
        state.prepared = validation.prepared; // Exact cache-only handoff used byinvalidate_panel.
        state.top -= 3; // A pending wheel event before the realpaint must not be replayed or lost.
        let line = draw(&after, &mut state, width);
        assert!(line.contains(&format!("Row {:04}",old - 3)), "width{width}: {line}");
    }
}

#[test]
fn presentation_release_keeps_identity_without_fabricating_a_wheel_gesture_at_80_and_40() {
    for width in [80, 40] {
        let value = publication(256, 0, None, 0);
        let mut state = State::default();
        draw(&value, &mut state, width);
        state.sel = panel::rows(&value, &state).iter().position(|row|row.id == "r0120").unwrap();
        draw(&value, &mut state, width);
        state.release_presentation();
        assert!(state.prepared.is_none());
        let mut next = (*value).clone();
        next["items"].as_array_mut().unwrap().retain(|row|row["id"] != "r0120");
        let next = Arc::new(next);
        let line = draw(&next, &mut state, width);
        assert!(line.contains("Row 0121"), "{line}");
        assert_eq!(selected(&next, &state), "r0121");
        assert!(!state.manual_scroll, "a missing-row fallback must not fabricate a wheel gesture");
    }
}

#[test]
fn capped_publication_keeps_pinned_composer_draft_and_focus_at_80_and_40() {
    for width in [80, 40] {
        let with_input = |count| {
            let mut value = (*publication(count, 0, None, 0)).clone();
            value["items"].as_array_mut().unwrap().push(json!({"id":"input","type":"composer","pin":"bottom",
                "essential":true,"command":"example.send","prefill":"draft remains","rows":3}));
            Arc::new(value)
        };
        let before = with_input(2200);
        let after = with_input(2232);
        let mut state = State { editing:Some("input".into()), ..Default::default() };
        let line = reader(&before, &mut state, width, 1500);
        assert_eq!(draw(&after, &mut state, width), line);
        assert_eq!(state.editing.as_deref(), Some("input"));
        assert_eq!(selected(&after, &state), "input");
        let input = &state.composers["input"];
        assert_eq!(input.editor.text.iter().collect::<String>(), "draft remains");
        assert!(input.sending.is_none() && input.recoveries.is_empty());
        assert!(state.retired_composers.is_empty());
    }
}

#[test]
fn explicit_filter_reset_wins_over_saved_anchor_at_80_and_40() {
    for width in [80, 40] {
        let value = publication(256, 0, None, 0);
        let mut state = State::default();
        reader(&value, &mut state, width, 120);
        state.filter = "Row 000".into(); state.sel = 0; state.top = 0;
        state.clear_navigation_anchors();
        let line = draw(&value, &mut state, width);
        assert!(line.contains("Row 0000"), "{line}");
        assert_eq!(state.top, 0);
        assert_eq!(state.scroll_anchor.as_ref().unwrap().row, "r0000");
    }
}

/// relay-151: a click on the input (selection moves from a list row to the bottom-pinned composer) follows the end as a
/// full page. Before the fix, the reader anchor's "may sit near the end" allowance left only the last line at the top.
#[test]
fn moving_selection_from_a_list_row_to_the_input_shows_a_full_last_page_at_80_and_40() {
    for width in [80, 40] {
        let mut value = (*publication(200, 0, None, 0)).clone();
        value["items"].as_array_mut().unwrap().push(json!({"id":"input","type":"composer","pin":"bottom",
            "essential":true,"command":"example.send","rows":3}));
        let value = Arc::new(value);
        let mut state = State::default();
        draw(&value, &mut state, width);
        state.sel = 5;  // selection on an early list row: the anchor is not following
        draw(&value, &mut state, width);
        assert!(!state.scroll_anchor.as_ref().unwrap().following, "width{width}");
        let input = panel::rows(&value, &state).iter().position(|row| row.id == "input").unwrap();
        state.sel = input;  // the click on the input
        let line = draw(&value, &mut state, width);
        assert_eq!(selected(&value, &state), "input", "width{width}");
        assert!(!line.contains("Row 0199"), "only the last line at the top (width{width}): {line}");
        assert!(line.contains("Row 01"), "a full last page (width{width}): {line}");
        assert!(state.top > 0 && !state.manual_scroll);
        // And it is stable: drawing again changes nothing.
        assert_eq!(draw(&value, &mut state, width), line, "width{width}");
    }
}
