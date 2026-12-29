//! Real-renderer Stack regressions; no provider or real session is needed.
use super::*;

fn setup() -> App {
    let (mut app, _) = tests::app();
    app.ws.entries.insert(
        "layout/main".into(),
        json!({"presentation":"stack","id":"helpers","title":"Helpers","tabs":[
            {"id":"a","title":"First","size":{"cells":4},"node":{"view":"p"}},
            {"id":"b","title":"Second","size":{"cells":4},"node":{"view":"q"}},
            {"id":"c","title":"Collapsed","expanded":false,"node":{"view":"r"}}
        ]}),
    );
    for id in ["p", "q", "r"] {
        app.ws.entries.insert(
            format!("view/{id}"),
            json!({"kind":"panel","items":[{"type":"text","text":format!("body-{id}")}]}),
        );
    }
    app
}
fn paint(app: &mut App, width: u16, height: u16) -> Buffer {
    let mut term =
        ratatui::Terminal::new(ratatui::backend::TestBackend::new(width, height)).unwrap();
    term.draw(|frame| app.draw(frame)).unwrap();
    term.backend().buffer().clone()
}
fn line(buf: &Buffer, y: u16) -> String {
    (0..buf.area.width).map(|x| buf[(x, y)].symbol()).collect()
}

#[tokio::test]
async fn relay121_outer_frame_matches_an_ordinary_pane_without_an_extra_heading_row() {
    for (width, height) in [(48, 10), (40, 24), (80, 24)] {
        let mut ordinary = setup();
        ordinary.ws.entries.insert("layout/main".into(), json!({"view":"p"}));
        let reference = paint(&mut ordinary, width, height);
        let rect = ordinary.hit.leaves[0].1;
        let mut app = setup();
        let buf = paint(&mut app, width, height);
        for (x, y) in [(rect.x, rect.y), (rect.right()-1, rect.y),
                       (rect.x, rect.bottom()-1), (rect.right()-1, rect.bottom()-1)] {
            assert_eq!(buf[(x,y)], reference[(x,y)], "ordinary pane corner at {x},{y}");
        }
        assert!(line(&buf, rect.y).contains(" Helpers "), "{}", line(&buf, rect.y));
        let hit = app.hit.stacks.iter().find(|s| s.id == "helpers").unwrap();
        let inner = Block::bordered().inner(rect);
        assert_eq!(hit.heading.y, rect.y);
        assert_eq!(hit.list, inner);
        assert_eq!(hit.entries[0].title.x, inner.x);
        assert_eq!(hit.entries[0].title.y, inner.y, "first title immediately below top border");
    }
}

#[tokio::test]
async fn relay121_nested_stacks_and_child_bodies_remain_line_free() {
    let mut ordinary = setup();
    ordinary.ws.entries.insert("layout/main".into(), json!({"view":"p"}));
    let reference = paint(&mut ordinary, 48, 24);
    let forbidden = [reference[(0,0)].symbol().to_owned(),
                     reference[(47,0)].symbol().to_owned(),
                     reference[(0,1)].symbol().to_owned()];
    let mut app = setup();
    app.ws.entries.insert("layout/main".into(), json!({
        "presentation":"stack","id":"helpers","title":"Helpers","tabs":[
            {"id":"a","title":"Nested slot","size":{"cells":14},"node":{
                "presentation":"stack","id":"inner","title":"Nested","tabs":[
                    {"id":"p","title":"First","size":{"cells":3},"node":{"view":"p"}},
                    {"id":"q","title":"Second","expanded":false,"node":{"view":"q"}}
                ]}}
        ]
    }));
    let buf = paint(&mut app, 48, 24);
    let outer = app.hit.stacks.iter().find(|s| s.id == "helpers").unwrap();
    assert_eq!(app.hit.stacks.len(), 2);
    for y in outer.list.y..outer.list.bottom() {
        for x in outer.list.x..outer.list.right() {
            assert!(!forbidden.iter().any(|s| s == buf[(x,y)].symbol()),
                    "no nested frame at {x},{y}; resize corner marks remain allowed");
        }
    }
}

#[tokio::test]
async fn relay121_fixed_body_sizes_and_hit_regions_use_the_pane_inner_rect() {
    for body_rows in [14, 28] {
        let mut ordinary = setup();
        ordinary.ws.entries.insert("layout/main".into(), json!({"view":"p"}));
        paint(&mut ordinary, 80, 60);
        let inner = Block::bordered().inner(ordinary.hit.leaves[0].1);
        let mut app = setup();
        app.ws.entries.insert("layout/main".into(), json!({
            "presentation":"stack","id":"helpers","title":"Helpers","tabs":[
                {"id":"a","title":"First","size":{"cells":body_rows},"min_rows":6,"node":{"view":"p"}}
            ]
        }));
        paint(&mut app, 80, 60);
        let hit = &app.hit.stacks[0];
        assert_eq!(hit.entries[0].body_rows, body_rows);
        assert_eq!(hit.list, inner);
        for rect in [hit.entries[0].title, hit.entries[0].handle] {
            assert_eq!(rect.intersection(inner), rect);
            assert_eq!(rect.x, inner.x);
            assert_eq!(rect.width, inner.width);
        }
        let viewport = &app.hit.viewports[&app.leaves[0]];
        assert_eq!(viewport.screen, Rect::new(inner.x, inner.y+1, inner.width, body_rows));
        assert_eq!(viewport.logical.height, body_rows);
        assert!(!viewport.screen.contains(Position::new(0, inner.y+1)), "frame is not body input");
    }
}

#[tokio::test]
async fn relay121_declared_18_rows_stay_full_density_while_weighted_space_uses_the_inner_cutoff() {
    for (size, rows, compact) in [(json!({"cells":18}), 18, false), (json!(1), 17, true)] {
        let mut app = setup();
        let root = json!({"presentation":"stack","id":"helpers","title":"Helpers","tabs":[
            {"id":"a","title":"Agent","size":size,"min_rows":6,"node":{"view":"p"}}
        ]});
        app.ws.entries.insert("layout/main".into(), root.clone());
        app.ws.entries.insert("view/p".into(), json!({"kind":"panel","adaptive":{"below_rows":18},"items":[
            {"text":"Short reply"},
            {"id":"draft","type":"composer","essential":true,"autofocus":true,
             "pin":"bottom","command":"fixture.send","send_button":false}
        ]}));
        paint(&mut app, 80, 22);
        let key = app.leaves[0].clone();
        assert_eq!(app.hit.stacks[0].entries[0].body_rows, rows);
        let effective = app.panel_effective.lock().unwrap().get(&key)
            .map(|effective| (effective.dimensions.1, effective.presentation.compact)).unwrap();
        assert_eq!(effective, (rows, compact));
        assert!(app.panel_context_visible(&key));
        app.on_key(KeyEvent::new(KeyCode::Char('x'), KeyModifiers::NONE));
        assert_eq!(app.pstate[&key].composers["draft"].editor.string(), "x");
        assert_eq!(app.ws.entries["layout/main"], root, "no size/minimum rewriting");
        assert!(app.command_submissions.is_empty());
    }
}

#[tokio::test]
async fn relay121_narrow_frame_never_bypasses_the_required_composer_control_width() {
    let mut app = setup();
    app.ws.entries.insert("layout/main".into(), json!({"presentation":"stack","id":"helpers","title":"Helpers","tabs":[
        {"id":"a","title":"Agent","size":{"cells":28},"node":{"view":"p"}}
    ]}));
    app.ws.entries.insert("view/p".into(), json!({"kind":"panel","follow":true,"adaptive":{"below_cols":72,"below_rows":18},"items":[
        {"id":"reply","text":"An ordinary short reply"},
        {"id":"draft","type":"composer","essential":true,"autofocus":true,"pin":"bottom","rows":8,"text":"Message",
         "prefill":"keep","command":"fixture.send","send_button":false,
         "controls":[{"type":"select","arg":"mode","text":"Send option","value":"auto",
                      "options":[{"label":"Auto","value":"auto"}]}]}
    ]}));
    paint(&mut app, 24, 52);
    let key = app.leaves[0].clone();
    assert_eq!(app.hit.viewports[&key].logical.width, 22);
    assert!(!app.panel_context_visible(&key));
    app.on_key(KeyEvent::new(KeyCode::Char('x'), KeyModifiers::NONE));
    app.on_key(KeyEvent::new(KeyCode::Enter, KeyModifiers::NONE));
    app.paste_text("not admitted");
    assert_eq!(app.pstate[&key].composers["draft"].editor.string(), "keep");
    assert!(app.command_submissions.is_empty());
}

#[tokio::test]
async fn relay121_pane_side_borders_are_not_child_resize_handles() {
    for x in [0, 39] {
        let mut app = setup();
        let before = app.ws.entries["layout/main"].clone();
        paint(&mut app, 40, 24);
        tests::panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), x, 6);
        assert!(app.stack_drag.is_none());
        assert_eq!(app.ws.entries["layout/main"], before);
        assert!(app.command_submissions.is_empty());
    }
}

#[tokio::test]
async fn relay121_outer_frame_uses_the_same_unfocused_and_title_focus_palette() {
    let mut app = setup();
    let root = app.ws.entries["layout/main"].clone();
    app.ws.entries.insert("layout/main".into(), json!({"split":"h","children":[{"view":"other"},root]}));
    app.ws.entries.insert("view/other".into(), json!({"kind":"panel","items":[]}));
    let buf = paint(&mut app, 100, 30);
    let stack = &app.hit.stacks[0];
    let rect = stack.frame.as_ref().unwrap().0;
    let key = stack.key.clone();
    assert_eq!(buf[(rect.x,rect.y)].fg, Palette::default().border(false).fg.unwrap());
    app.stack_title = Some((key, "b".into()));
    let buf = paint(&mut app, 100, 30);
    assert_eq!(buf[(rect.x,rect.y)].fg, Palette::default().border(true).fg.unwrap());
    assert_eq!(buf[(rect.x,rect.y)].bg, ratatui::style::Color::Reset);
}

#[tokio::test]
async fn stack_status_composer_typing_keeps_optional_pinned_siblings() {
    for width in [80, 40, 24] { for with_status in [false, true] { for with_pinned in [false, true] {
        let mut app = setup();
        app.ws.entries.insert("layout/main".into(), json!({"presentation":"stack","id":"helpers","title":"Helpers","tabs":[{"id":"a","title":"Agent","size":{"cells":28},"node":{"view":"p"}}]}));
        let mut items = vec![json!({"id":"reply","text":"An ordinary short reply"})];
        if with_status { items.push(json!({"id":"condition","text":"Tests unavailable","style":"warn","display_hint":"status"})); }
        if with_pinned { items.push(json!({"id":"pending","text":"Pending work · 3","pin":"bottom","children":[{"text":"Waiting A"},{"text":"Waiting B"},{"text":"Waiting C"}]})); }
        items.push(json!({"id":"draft","type":"composer","essential":true,"pin":"bottom","autofocus":true,"rows":8,"text":"Message","command":"fixture.send","send_button":false,
            "controls":[{"type":"select","arg":"mode","text":"Send option","value":"auto","options":[{"label":"Auto","value":"auto"}]}]}));
        app.ws.entries.insert("view/p".into(), json!({"kind":"panel","follow":true,"adaptive":{"below_cols":72,"below_rows":18},"items":items}));
        // Keep the original assigned body widths; the pane adds two border columns.
        let screen = paint(&mut app, width + 2, 52);
        let key = app.leaves[0].clone();
        assert_eq!(app.hit.viewports[&key].logical.width, width);
        let visible = app.panel_context_visible(&key);
        eprintln!("stack status typing width={width} status={with_status} pinned={with_pinned} context_visible={visible}");
        assert!(visible, "width={width} status={with_status} pinned={with_pinned}: {}", screen.content.iter().map(|c|c.symbol()).collect::<String>());
        app.on_key(KeyEvent::new(KeyCode::Char('x'), KeyModifiers::NONE));
        assert_eq!(app.pstate[&key].composers["draft"].editor.string(), "x");
        assert!(app.command_submissions.is_empty(), "typing never sends");
    } } }
}

fn assert_paused_recovery_label(position: usize, top: usize, too_small: bool, label: &str) {
    for width in [80u16, 40] {
        let mut app = setup();
        app.ws.entries.insert("layout/main".into(), json!({"presentation":"stack","id":"helpers","title":"Helpers",
            "tabs":[{"id":"a","title":"Agent","size":{"cells":20},"node":{"view":"p"}}]}));
        let mut items: Vec<Value> = (0..30).map(|index| json!({"id":format!("row-{index}"),"type":"text","text":"History"})).collect();
        items[position] = json!({"id":"required","type":"text","essential":true,"wrap":true,
            "text":if too_small { "Required line\n".repeat(80) } else { "Required row".into() }});
        items.push(json!({"id":"draft","type":"composer","essential":true,"pin":"bottom","autofocus":true,
            "prefill":"keep","command":"fixture.send","send_button":false}));
        app.ws.entries.insert("view/p".into(), json!({"kind":"panel","follow":true,"list_footer":false,"items":items}));
        paint(&mut app, width, 46);
        let key = app.leaves[0].clone();
        let state = app.pstate.get_mut(&key).unwrap();
        state.manual_scroll = true; state.top = top;
        let frame = paint(&mut app, width, 46);
        let body = (0..45).map(|y| line(&frame,y)).collect::<Vec<_>>().join("\n");
        assert!(body.contains(label), "{body}");
        assert!(!app.hit.viewports[&key].safe);
        assert_eq!(app.pstate[&key].composers["draft"].editor.string(), "keep");
        if !too_small { assert!(!body.contains(panel::PANE_TOO_SMALL), "{body}"); }
        if width == 40 {
            if !too_small {
                let recovery = body.lines().find(|row| row.contains(label)).unwrap();
                assert!(recovery.contains('…'), "40-column recovery must mark its cut: {recovery}");
            }
            let status = line(&frame,45);
            assert!(status.contains("Input paused") && status.trim_end().ends_with('…'), "40-column paused prefix must mark its cut: {status}");
        }
        assert!(app.command_submissions.is_empty());
    }
}

#[tokio::test]
async fn paused_recovery_paints_required_context_above() {
    assert_paused_recovery_label(0, 8, false, "Required context above");
}
#[tokio::test]
async fn paused_recovery_paints_required_context_below() {
    assert_paused_recovery_label(29, 0, false, "Required context below");
}
#[tokio::test]
async fn paused_recovery_paints_real_too_small() {
    assert_paused_recovery_label(0, 0, true, panel::PANE_TOO_SMALL);
}

#[tokio::test]
async fn offscreen_required_context_reports_direction_without_allowing_or_replaying_input() {
    for width in [80u16, 40] {
        for (position, top, expected) in [(0, 8, panel::CONTEXT_ABOVE), (29, 0, panel::CONTEXT_BELOW), (0, 0, panel::PANE_TOO_SMALL)] {
            let mut app = setup();
            app.ws.entries.insert("layout/main".into(), json!({"presentation":"stack","id":"helpers","title":"Helpers",
                "tabs":[{"id":"a","title":"Agent","size":{"cells":20},"node":{"view":"p"}}]}));
            let mut items: Vec<Value> = (0..30).map(|index| json!({"id":format!("row-{index}"),"type":"text","text":"History"})).collect();
            items[position] = json!({"id":"required","type":"text","essential":true,"wrap":true,
                "text":if expected == panel::PANE_TOO_SMALL { "Required line\n".repeat(80) } else { "Required row".into() }});
            items.push(json!({"id":"draft","type":"composer","text":"Message","essential":true,"pin":"bottom",
                "autofocus":true,"prefill":"keep","command":"fixture.send","send_button":false}));
            app.ws.entries.insert("view/p".into(), json!({"kind":"panel","follow":true,"list_footer":false,"items":items}));
            paint(&mut app, width, 46);
            let key = app.leaves[0].clone();
            {
                let state = app.pstate.get_mut(&key).unwrap();
                state.manual_scroll = true;
                state.top = top;
            }
            paint(&mut app, width, 46);
            assert!(!app.panel_context_visible(&key));
            assert!(!app.hit.viewports[&key].safe, "diagnostics must not weaken the existing admission decision");
            app.on_key(KeyEvent::new(KeyCode::Char('x'), KeyModifiers::NONE));
            assert_eq!(app.message, expected);
            assert_eq!(app.pstate[&key].composers["draft"].editor.string(), "keep");
            assert!(app.command_submissions.is_empty());
            let frame = paint(&mut app, width, 46);
            let footer = line(&frame, 45);
            assert!(footer.contains(if expected == panel::CONTEXT_ABOVE { "above" } else if expected == panel::CONTEXT_BELOW { "below" } else { "too small" }), "{footer}");
            app.hit.panels.get_mut(&key).unwrap().invalidate_input();
            assert_eq!(app.panel_context_notice(&key), panel::CONTEXT_REPAINT);
            if expected != panel::PANE_TOO_SMALL {
                let state = app.pstate.get_mut(&key).unwrap();
                state.manual_scroll = true;
                state.top = if position == 0 { 0 } else { usize::MAX };
                paint(&mut app, width, 46);
                assert!(app.panel_context_visible(&key));
                assert!(app.hit.viewports[&key].safe);
                assert_eq!(app.pstate[&key].composers["draft"].editor.string(), "keep", "reveal must not replay the refused key");
                app.on_key(KeyEvent::new(KeyCode::Char('x'), KeyModifiers::NONE));
                assert_eq!(app.pstate[&key].composers["draft"].editor.string().matches('x').count(), 1);
                assert!(!panel::is_context_notice(&app.message));
                assert!(app.command_submissions.is_empty());
            }
        }
    }
}

#[tokio::test]
async fn stack_status_context_never_bypasses_required_surfaces() {
    for width in [80, 40] { for (status, essential, height) in [(false, false, 28), (true, true, 28), (true, false, 3)] {
        let mut app = setup();
        app.ws.entries.insert("layout/main".into(), json!({"presentation":"stack","id":"helpers","tabs":[{"id":"a","title":"Agent","size":{"cells":height},"node":{"view":"p"}}]}));
        let mut warning = json!({"id":"warning","text":if status {"Condition".into()} else {"Required warning\n".repeat(100)},"style":"warn","pin":"bottom","wrap":true,"essential":essential});
        if status { warning["display_hint"] = json!("status"); }
        else { warning["type"] = json!("message"); warning["body"] = json!("Required warning\n".repeat(100)); }
        app.ws.entries.insert("view/p".into(), json!({"kind":"panel","items":[warning,{"id":"draft","type":"composer","essential":true,"pin":"bottom","autofocus":true,"prefill":"keep","command":"fixture.send"}]}));
        paint(&mut app, width, 52);
        let key = app.leaves[0].clone();
        assert!(!app.panel_context_visible(&key), "width={width} status={status} essential={essential} height={height}");
        app.on_key(KeyEvent::new(KeyCode::Char('x'), KeyModifiers::NONE));
        assert_eq!(app.pstate[&key].composers["draft"].editor.string(), "keep");
        assert!(app.command_submissions.is_empty());
    } }
}

#[tokio::test]
async fn stack_status_context_accepts_adjacent_four_row_fit_without_submitting() {
    for width in [80,40] {
        let mut app=setup();
        app.ws.entries.insert("layout/main".into(),json!({"presentation":"stack","id":"helpers","tabs":[{"id":"a","title":"Agent","size":{"cells":4},"node":{"view":"p"}}]}));
        app.ws.entries.insert("view/p".into(),json!({"kind":"panel","items":[
            {"id":"warning","text":"Condition","style":"warn","pin":"bottom","wrap":true,"essential":false,"display_hint":"status"},
            {"id":"draft","type":"composer","essential":true,"pin":"bottom","autofocus":true,"prefill":"keep","command":"fixture.send"}]}));
        paint(&mut app,width,52);
        let key=app.leaves[0].clone();
        assert!(app.panel_context_visible(&key),"adjacent complete four-row fit at {width}");
        app.on_key(KeyEvent::new(KeyCode::Char('x'),KeyModifiers::NONE));
        assert_eq!(app.pstate[&key].composers["draft"].editor.string(),"keepx");
        assert!(app.command_submissions.is_empty(),"typing a safe draft never submits");
    }
}

#[tokio::test]
async fn stack_status_chip_preserves_title_controls_and_falls_back_when_narrow() {
    for width in [12,40,80] {for count in [1,2] {
        let mut app=setup();
        app.ws.entries.insert("layout/main".into(),json!({"presentation":"stack","id":"helpers","title":"Helpers","tabs":[{"id":"a","title":"Agent","size":{"cells":6},"node":{"view":"p"}}]}));
        let mut items=vec![json!({"id":"older","display_hint":"status","text":"Tests unavailable","short":"Tests unavail.","style":"warn","command":"client.panel","args":{"action":"last"}})];
        if count==2 {items.push(json!({"id":"newer","display_hint":"status","text":"Send failed","style":"error","command":"client.panel","args":{"action":"last"}}));}
        items.extend([json!({"id":"a","text":"first reply"}),json!({"id":"b","text":"last reply"})]);
        app.ws.entries.insert("view/p".into(),json!({"kind":"panel","title_right":"● idle","items":items}));
        let buf=paint(&mut app,width,16);let key=app.leaves[0].clone();
        assert!(line(&buf,1).contains('▾'));assert!(line(&buf,1).contains('●'));
        let chip=app.hit.title_actions.iter().find(|(_,v,a)|v==&key&&a["args"]["action"]=="status").cloned();
        if width==12 {assert!(chip.is_none());assert!(app.hit.panels[&key].row_ids.values().any(|id|id=="older"));continue;}
        let (rect,_,_)=chip.expect("Stack title status control");assert_eq!(rect.y,1);
        assert!(line(&buf,1).contains(if count==1 {"Tests"}else{"Send failed +1"}));
        assert!(!app.hit.panels[&key].row_ids.values().any(|id|id=="older"));
        tests::panel_mouse(&mut app,MouseEventKind::Down(MouseButton::Left),rect.x,rect.y);
        if count==1 {assert_eq!(app.pstate[&key].sel,1);}else{assert!(matches!(app.overlay,Some(Overlay::Popup{..})));}
    }}
}

#[tokio::test]
async fn status_contract_stack_condition_must_fit_at_intermediate_width() {
    for width in [24,40] {
        let mut app=setup();
        app.ws.entries.insert("layout/main".into(),json!({"presentation":"stack","id":"helpers","tabs":[{"id":"a","title":"Agent","size":{"cells":6},"node":{"view":"p"}}]}));
        app.ws.entries.insert("view/p".into(),json!({"kind":"panel","items":[{"id":"condition","display_hint":"status","text":"Lengthy condition","short":"Long condition","command":"client.prefix"}]}));
        paint(&mut app,width,16);let key=app.leaves[0].clone();
        assert_eq!(app.hit.title_actions.iter().any(|(_,_,a)|a["args"]["action"]=="status"),width==40);
        assert_eq!(app.hit.panels[&key].row_ids.values().any(|id|id=="condition"),width==24);
    }
}

#[tokio::test]
async fn stack_full_viewport_heading_vectors_match_c_fixture() {
    let fixture: Value = serde_json::from_str(include_str!("../../tests/fixtures/client/stack.json")).unwrap();
    assert_eq!(fixture["heading_rows"], 1);
    for case in fixture["allocation"].as_array().unwrap().iter().filter(|c| c["viewport_rows"].is_number()) {
        let mut app = setup();
        let mut entries = case["entries"].as_array().unwrap().clone();
        for (index, entry) in entries.iter_mut().enumerate() {
            entry["id"] = json!(format!("entry-{index}"));
            entry["title"] = json!(format!("Child {index}"));
            entry["node"] = json!({"view":"p"});
        }
        app.ws.entries.insert("layout/main".into(), json!({"presentation":"stack","id":"helpers","title":"Helpers","tabs":entries}));
        // The common vectors describe the unframed list/heading. Add pane side columns
        // and the new bottom row, plus the existing application status row.
        let buf = paint(&mut app, case["columns"].as_u64().unwrap() as u16 + 2, case["viewport_rows"].as_u64().unwrap() as u16 + 2);
        let stack = &app.hit.stacks[0];
        assert_eq!(stack.heading.height, 1);
        assert_eq!(stack.list.y, 1, "{}: no blank row after Helpers", case["name"]);
        assert_eq!(stack.list.height, case["rows"].as_u64().unwrap() as u16);
        assert_eq!(stack.list.width, case["columns"].as_u64().unwrap() as u16);
        assert_eq!(stack.entries[0].title.y, 1);
        assert!(line(&buf, 1).contains("Child 0"));
        assert_eq!(stack.entries[0].body_rows as u64, case["expected"]["body_rows"][0].as_u64().unwrap());
        assert_eq!(stack.max_scroll, case["expected"]["max_scroll"].as_u64().unwrap());
        assert_eq!(stack.rail.width > 0, case["expected"]["overflow"].as_bool().unwrap());
    }
}

#[tokio::test]
async fn stack_real_children_plain_titles_and_adjacent_handle() {
    let mut app = setup();
    let buf = paint(&mut app, 40, 24);
    assert!(line(&buf, 2).contains("body-p"));
    assert!(
        line(&buf, 9).contains("body-q"),
        "both expanded bodies must render"
    );
    assert!(line(&buf, 15).contains("Collapsed"));
    assert_eq!(
        buf[(1, 6)].symbol(),
        ratatui::symbols::border::PLAIN.bottom_left
    );
    assert_eq!(
        buf[(38, 6)].symbol(),
        ratatui::symbols::border::PLAIN.bottom_right
    );
    assert!(!buf[(7, 1)].modifier.contains(Modifier::BOLD));
    assert_eq!(
        buf[(1, 5)].symbol(),
        " ",
        "last body row is directly above corner row"
    );
}

#[tokio::test]
async fn initially_collapsed_collection_focuses_its_first_title_control() {
    let mut app=setup();for entry in app.ws.entries.get_mut("layout/main").unwrap()["tabs"].as_array_mut().unwrap(){entry["expanded"]=json!(false);}
    paint(&mut app,60,12);assert!(app.leaves.is_empty());
    assert_eq!(app.stack_title.as_ref().map(|(_,id)|id.as_str()),Some("a"));
    app.on_key(KeyEvent::new(KeyCode::Right,KeyModifiers::NONE));paint(&mut app,60,12);
    assert!(app.hit.stacks[0].entries[0].body_rows>0,"Right expands the focused title");
}

#[tokio::test]
async fn stack_collapse_is_not_composer_deletion() {
    let mut app = setup();
    app.ws.entries.get_mut("view/p").unwrap()["items"] = json!([{"id":"draft","type":"composer","text":"Message exact target","command":"send.exact","pin":"bottom"}]);
    app.ws.entries.get_mut("layout/main").unwrap()["tabs"][1]["node"] = json!({"view":"p"});
    paint(&mut app, 50, 24);
    assert_eq!(
        app.leaves.len(),
        2,
        "a Stack renders every expanded child, not its active tab"
    );
    let first = app.leaves[0].clone();
    let second = app.leaves[1].clone();
    assert_ne!(first, second);
    app.pstate
        .get_mut(&first)
        .unwrap()
        .composers
        .get_mut("draft")
        .unwrap()
        .editor = Editor::new("first draft", None, None);
    app.pstate
        .get_mut(&second)
        .unwrap()
        .composers
        .get_mut("draft")
        .unwrap()
        .editor = Editor::new("second draft", None, None);
    app.stack_command(
        &json!({"action":"collapse","stack_id":"helpers","entry_id":"a"}),
        &json!({}),
    );
    paint(&mut app, 50, 24);
    assert_eq!(
        app.pstate[&first].composers["draft"].editor.string(),
        "first draft"
    );
    app.ws.entries.get_mut("layout/main").unwrap()["tabs"]
        .as_array_mut()
        .unwrap()
        .swap(0, 1);
    paint(&mut app, 50, 24);
    assert_eq!(app.leaves[0], second, "identity is not the visible ordinal");
    app.stack_command(
        &json!({"action":"expand","stack_id":"helpers","entry_id":"a"}),
        &json!({}),
    );
    paint(&mut app, 50, 24);
    assert_eq!(
        app.pstate[&first].composers["draft"].editor.string(),
        "first draft"
    );
    assert_eq!(
        app.pstate[&second].composers["draft"].editor.string(),
        "second draft"
    );
    assert_eq!(app.ctx_leaf(1)["view"], "p");
    assert_eq!(app.ctx_leaf(1)["stack_entry_id"], "a");
    assert!(
        app.ctx_leaf(1).get("tab_path").is_none(),
        "a Stack is not a real tab group"
    );
}

#[tokio::test]
async fn stack_whole_handle_row_hover_and_cancel_have_no_effects() {
    for offset in [0, 8, 19, 36, 37] {
        let mut app = setup();
        let before = app.ws.entries["layout/main"].clone();
        paint(&mut app, 40, 24);
        let handle = app.hit.stacks[0].entries[0].handle;
        assert_eq!(handle, Rect::new(1, 6, 38, 1));
        let x = handle.x + offset;
        tests::panel_mouse(&mut app, MouseEventKind::Moved, x, 6);
        let buf = paint(&mut app, 40, 24);
        assert_eq!(buf[(handle.x, handle.y)].fg, Palette::default().accent);
        assert_eq!(line(&buf, 6).chars().position(|c| c == 'd'), Some((40 - "drag to resize".len()) / 2), "hover hint is centred between the corners");
        tests::panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), x, 6);
        assert!(app.stack_drag.is_some(), "all handle cells capture, x={x}");
        tests::panel_mouse(&mut app, MouseEventKind::Drag(MouseButton::Left), x, 9);
        paint(&mut app, 40, 24);
        assert_eq!(app.hit.stacks[0].entries[0].body_rows, 7);
        assert_eq!(
            app.hit.stacks[0].entries[1].body_rows, 4,
            "sibling request does not change"
        );
        app.on_key(KeyEvent::new(KeyCode::Esc, KeyModifiers::NONE));
        paint(&mut app, 40, 24);
        assert!(app.stack_drag.is_none());
        assert_eq!(app.ws.entries["layout/main"], before);
        assert!(app.command_submissions.is_empty());
    }
}

#[tokio::test]
async fn stack_outer_scroll_clips_titles_bodies_and_hits_without_changing_logical_height() {
    let mut app = setup();
    paint(&mut app, 40, 12);
    let key = app.hit.stacks[0].key.clone();
    let first = app.leaves[0].clone();
    assert_eq!(app.hit.viewports[&first].logical.height, 4);
    app.scroll_stack(&key, 3);
    let buf = paint(&mut app, 40, 12);
    assert_eq!(app.hit.viewports[&first].logical.height, 4);
    assert!(!app.hit.viewports[&first].title_visible);
    assert!(!app.hit.viewports[&first].safe);
    assert!(app.hit.panels[&first]
        .rows
        .iter()
        .all(|(r, _)| r.y >= 2 && r.bottom() <= 11));
    assert!(
        line(&buf, 0).contains("Helpers"),
        "container heading stays pinned"
    );
    assert!(line(&buf, 11).contains("Input paused"));
    let draft_before = app.command_submissions.len();
    assert!(!app.stack_input_allowed(&first));
    assert_eq!(
        app.command_submissions.len(),
        draft_before,
        "revealing never submits"
    );
    paint(&mut app, 40, 12);
    assert!(app.hit.viewports[&first].title_visible);
}

#[tokio::test]
async fn stack_mouse_body_wheel_never_bubbles_to_outer_scroll() {
    let mut app = setup();
    paint(&mut app, 40, 12);
    let key = app.hit.stacks[0].key.clone();
    tests::panel_mouse(&mut app, MouseEventKind::ScrollDown, 10, 4);
    paint(&mut app, 40, 12);
    assert_eq!(app.stacks[&key].scroll, 0);
    tests::panel_mouse(&mut app, MouseEventKind::ScrollDown, 10, 1);
    paint(&mut app, 40, 12);
    assert_eq!(app.stacks[&key].scroll, 3);
}

#[tokio::test]
async fn stack_oversized_terminal_context_refuses_instead_of_reveal_loop() {
    let mut app = setup();
    app.ws.entries.insert(
        "view/p".into(),
        json!({"kind":"terminal","resource":"term"}),
    );
    app.ws.entries.get_mut("layout/main").unwrap()["tabs"][0]["size"] = json!({"cells":35});
    paint(&mut app, 40, 30);
    let key = app.leaves[0].clone();
    let stack = app.hit.stacks[0].key.clone();
    assert!(!app.hit.viewports[&key].fits);
    for _ in 0..2 {
        assert!(!app.stack_input_allowed(&key));
        assert_eq!(app.stacks[&stack].scroll, 0);
        assert_eq!(app.message,panel::PANE_TOO_SMALL);
    }
    app.run_command("client.zoom", json!({}), app.ctx_leaf(0), None);
    paint(&mut app, 40, 40);
    assert_eq!(app.leaves[0], key, "zoom keeps the SAME occurrence");
    assert!(!app.hit.viewports.contains_key(&key));
}

#[tokio::test]
async fn stack_profiles_use_one_source_and_occurrence_local_selection() {
    let fixture: Value =
        serde_json::from_str(include_str!("../../tests/fixtures/client/stack.json")).unwrap();
    let mut app = setup();
    let source = fixture["presentation"]["panel"].clone();
    app.ws.entries.insert("view/p".into(), source.clone());
    app.ws.entries.get_mut("view/p").unwrap()["kind"] = json!("panel");
    for (key, value) in fixture["presentation"]["records"].as_object().unwrap() {
        app.ws.entries.insert(key.clone(), value.clone());
    }
    app.ws.entries.insert("layout/main".into(),json!({"split":"h","children":[
        {"presentation":"stack","id":"A","title":"A","profiles":{"example":"doc/profile/a"},"tabs":[{"id":"same","title":"Same","size":{"cells":20},"node":{"view":"p"}}]},
        {"presentation":"stack","id":"B","title":"B","profiles":{"example":"doc/profile/b"},"tabs":[{"id":"same","title":"Same","size":{"cells":20},"node":{"view":"p"}}]},
        {"view":"p"}
    ]}));
    paint(&mut app, 240, 30);
    let a = app.leaves[0].clone();
    let b = app.leaves[1].clone();
    assert_ne!(a, b);
    assert_eq!(app.real_view(&a), "p");
    assert_eq!(app.real_view(&b), "p");
    assert_eq!(app.panel_value(&a)["items"][0]["text"], "Full tool output");
    assert_eq!(app.panel_value(&b)["items"][0]["text"], "Tool summary");
    assert_eq!(app.panel_value("p")["items"][0]["text"], "Full tool output");
    assert!(app.panel_value(&a)["items"]
        .as_array()
        .unwrap()
        .iter()
        .any(|i| i["id"] == "thinking"));
    assert!(!app.panel_value(&b)["items"]
        .as_array()
        .unwrap()
        .iter()
        .any(|i| i["id"] == "thinking"));
    assert_eq!(
        app.panel_value(&a)["items"]
            .as_array()
            .unwrap()
            .last()
            .unwrap()["args"],
        source["items"].as_array().unwrap().last().unwrap()["args"]
    );
    assert_eq!(
        app.panel_source(&a)["items"],
        source["items"],
        "source declaration is never narrowed"
    );
}

#[tokio::test]
async fn stack_compact_composer_has_plain_shaded_input_and_tiny_fallback_retains_draft() {
    let fixture: Value =
        serde_json::from_str(include_str!("../../tests/fixtures/client/stack.json")).unwrap();
    let mut app = setup();
    let mut source = fixture["presentation"]["panel"].clone();
    source["kind"] = json!("panel");
    source["items"][3]["prefill"] = json!("retained draft");
    app.ws.entries.insert("view/p".into(), source);
    app.ws.entries.get_mut("layout/main").unwrap()["tabs"][0]["size"] = json!({"cells":8});
    let buf = paint(&mut app, 48, 30);
    let first = app.leaves[0].clone();
    assert!(
        app.hit.viewports[&first].safe,
        "complete compact warning/input context is safe"
    );
    assert!((3..11).any(|y| line(&buf, y).contains("retained draft")));
    let body_lines=(3..11).map(|y|line(&buf,y)).collect::<Vec<_>>();
    assert_eq!(body_lines.iter().filter(|line|line.contains('╶') && line.contains('╴')).count(),1,"exactly one inset input boundary");
    assert!(body_lines.iter().filter(|line|!line.contains('╶')).all(|line|!line.contains("────")),"no lower or nested rule");
    assert_eq!(
        app.pstate[&first].composers["draft"].editor.string(),
        "retained draft"
    );
    let (draft, _, _) = app.hit.panels[&first].composers[0];
    assert_eq!(draft.x, app.hit.viewports[&first].clip.x + 2);
    assert!(app.panel_click(&first, &first, Position::new(draft.x + 3, draft.y), MouseButton::Left, json!({})));
    assert_eq!(app.pstate[&first].composers["draft"].editor.cursor, 3, "prompt is not counted by mouse editing");
    assert!(app.panel_key(&first, &first, KeyEvent::new(KeyCode::Right, KeyModifiers::NONE), json!({})));
    assert_eq!(app.pstate[&first].composers["draft"].editor.cursor, 4);
    app.ws.entries.get_mut("layout/main").unwrap()["tabs"][0]["size"] = json!({"cells":4});
    let buf = paint(&mut app, 48, 30);
    assert!((3..7).any(|y| line(&buf, y).contains("Pane too small")));
    assert!(!app.hit.viewports[&first].safe);
    assert_eq!(
        app.pstate[&first].composers["draft"].editor.string(),
        "retained draft"
    );
    app.composer_command(
        &json!({"panel":first,"row":"draft","action":"send"}),
        &json!({}),
    );
    assert!(app.command_submissions.is_empty());
}

#[tokio::test]
async fn stack_drag_commits_one_cas_or_one_delegated_effect() {
    for delegated in [false, true] {
        let (a, b) = tokio::io::duplex(8192);
        let (ar, aw) = tokio::io::split(a);
        let (br, bw) = tokio::io::split(b);
        let (peer, _) = Peer::spawn(ar, aw);
        let (server, mut incoming) = Peer::spawn(br, bw);
        let (tx, mut rx) = mpsc::unbounded_channel();
        let mut app = App::new(peer, tx);
        app.ws = setup().ws;
        app.ws.versions.insert("layout/main".into(), 7);
        if delegated {
            app.ws.entries.get_mut("layout/main").unwrap()["resize"] =
                json!({"command":"example.resize"});
        }
        paint(&mut app, 40, 24);
        tests::panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), 20, 6);
        tests::panel_mouse(&mut app, MouseEventKind::Drag(MouseButton::Left), 20, 9);
        paint(&mut app, 40, 24);
        assert!(
            incoming.try_recv().is_err(),
            "preview is local, with no native or workspace effects"
        );
        tests::panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), 20, 9);
        let event = tokio::time::timeout(std::time::Duration::from_secs(2), incoming.recv())
            .await
            .unwrap()
            .unwrap();
        let Incoming::Request { id, method, params } = event else {
            panic!("expected resize effect")
        };
        if delegated {
            assert_eq!(method, "command.invoke");
            assert_eq!(params["name"], "example.resize");
            assert_eq!(params["args"]["entry_id"], "a");
            assert_eq!(params["args"]["size"], json!({"cells":7}));
            assert_eq!(params["args"]["context"]["layout_version"], 7);
        } else {
            assert_eq!(method, "workspace.apply");
            assert_eq!(params["ops"][0]["expect"], 7);
            assert_eq!(
                params["ops"][0]["value"]["tabs"][0]["size"],
                json!({"cells":7})
            );
            assert_eq!(
                params["ops"][0]["value"]["tabs"][1]["size"],
                json!({"cells":4})
            );
        }
        server.respond(id, Err(crate::rpc::RpcError::new("conflict", "changed")));
        let reply = tokio::time::timeout(std::time::Duration::from_secs(2), rx.recv())
            .await
            .unwrap()
            .unwrap();
        app.on_msg(reply);
        assert!(
            incoming.try_recv().is_err(),
            "refusal never falls back or retries"
        );
    }
}

#[tokio::test]
async fn stack_status_uses_one_dot_and_plain_text() {
    for role in ["accent", "ok", "warn", "error", "dim"] {
        let mut app = setup();
        app.ws.entries.get_mut("view/p").unwrap()["title_right"] = json!("● state");
        app.ws.entries.get_mut("view/p").unwrap()["title_right_style"] = json!(role);
        let buf = paint(&mut app, 40, 24);
        let title = line(&buf, 1);
        assert_eq!(title.matches('●').count(), 1);
        assert_eq!(
            buf[(4, 1)].fg,
            Palette::default().style(Some(role)).fg.unwrap()
        );
        assert_eq!(buf[(6, 1)].fg, Palette::default().text);
        assert_eq!(buf[(14, 1)].fg, Palette::default().dim);
    }
}
