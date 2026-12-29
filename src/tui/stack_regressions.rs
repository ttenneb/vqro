//! Public-shape and renderer regressions for the independent client/input review.
use super::*;
#[path = "stack_review_tests.rs"]
mod review;
#[path = "stack_round2_tests.rs"]
mod round2;
#[path = "stack_round3_tests.rs"]
mod round3;
#[path = "stack_relay119_tests.rs"]
mod relay119;
#[path = "resize_relay136_tests.rs"]
mod relay136;

fn setup(root: Value) -> App {
    let (mut app, _) = tests::app();
    let mut entries = serde_json::Map::new();
    entries.insert("layout/main".into(), json!({"version":7,"value":root}));
    for view in views_of(&root) {
        entries.insert(format!("view/{view}"),json!({"version":1,"value":{"kind":"panel","title":"Shared view title","items":[{"type":"text","text":"body"}]}}));
    }
    app.load(&json!({"epoch":"e","seq":0,"entries":entries}));
    app
}
fn paint(app: &mut App, width: u16, height: u16) -> Buffer {
    let mut terminal =
        ratatui::Terminal::new(ratatui::backend::TestBackend::new(width, height)).unwrap();
    terminal.draw(|frame| app.draw(frame)).unwrap();
    terminal.backend().buffer().clone()
}
fn mixed() -> Value {
    json!({"presentation":"stack","id":"s","title":"Stack","tabs":[
        {"id":"a","title":"First","size":{"cells":4},"node":{"view":"t"}},
        {"id":"b","title":"Second","size":{"cells":4},"node":{"view":"q"}}
    ]})
}
fn selector(stack: &str, entry: &str, view: &str) -> Value {
    json!({"entries":[{"stack_id":stack,"stack_entry_id":entry}],"view":view})
}
fn fixture() -> Value {
    serde_json::from_str(include_str!(
        "../../tests/fixtures/client/stack-occurrence.json"
    ))
    .unwrap()
}

#[tokio::test]
async fn relay172_status_item_keeps_its_own_sending_glyph_and_ink_in_frame_and_stack() {
    for width in [80, 40] { for stack in [false, true] { for icon_style in [None, Some("dim")] {
        let root = if stack { json!({"presentation":"stack","id":"s","title":"Stack","tabs":[
            {"id":"a","title":"First","size":{"cells":6},"node":{"view":"p"}}]}) } else { json!({"view":"p"}) };
        let mut app = setup(root);
        let mut item = json!({"id":"pending","text":"2 with Pi","short":"2 with Pi","display_hint":"status",
            "icon":{"name":"sending","text":"◷"},"style":"muted"});
        if let Some(style) = icon_style { item["icon_style"] = json!(style); }
        app.ws.entries.insert("view/p".into(), json!({"kind":"panel","title":"Panel","items":[item,{"text":"Body"}]}));
        let buf = paint(&mut app, width, 16);
        let (rect, _, action) = app.hit.title_actions.iter().find(|(_, _, action)| action["args"]["action"] == "status")
            .unwrap_or_else(|| panic!("missing status control: width={width} stack={stack}"));
        assert_eq!(action["_status_glyph"], "◷");
        let style = icon_style.unwrap_or("muted");
        assert_eq!(action["_status_style"], style);
        assert_eq!(buf[(rect.x + 1, rect.y)].symbol(), "◷");
        assert_eq!(buf[(rect.x + 1, rect.y)].fg, Palette::default().style(Some(style)).fg.unwrap());
        let label: String = (rect.x..rect.right()).map(|x| buf[(x, rect.y)].symbol()).collect();
        assert!(label.contains("◷ 2 with Pi"), "{label}");
        assert!(!label.contains(['⚠', '✗', '✋']), "not a blocked/error control: {label}");
    }}}
}

#[tokio::test]
async fn updating_one_stack_child_does_not_rewrap_its_unchanged_sibling() {
    use crate::ui_model::panel_body::{large_fixture, WRAP_PROBE};
    let _fixture = large_fixture();
    for kind in ["text", "message"] {
        let mut root = mixed();
        root["tabs"][0]["size"] = json!({"cells":8});
        root["tabs"][1]["size"] = json!({"cells":8});
        let mut app = setup(root);
        app.ws.entries.insert("view/t".into(), json!({"kind":"panel","items":[{"id":"output","type":"text","wrap":true,"text":"BEFORE"}]}));
        let text = format!("UNCHANGED-SIBLING {}", "same text ".repeat(50));
        app.ws.entries.insert("view/q".into(), json!({"kind":"panel","items":[{"id":"output","type":kind,"wrap":true,"text":text}]}));
        WRAP_PROBE.with(|probe| *probe.borrow_mut() = Some(("UNCHANGED-SIBLING", 0)));
        paint(&mut app, 80, 30);
        let initial = WRAP_PROBE.with(|probe| probe.borrow().unwrap().1);
        assert!(initial > 0, "positive control must reach the production wrap function");
        WRAP_PROBE.with(|probe| *probe.borrow_mut() = Some(("UNCHANGED-SIBLING", 0)));
        app.on_event_record(&json!({"epoch":"e","seq":1,"type":"view.content","data":{"view":"t","content":{"kind":"panel","items":[{"id":"output","type":"text","wrap":true,"text":"AFTER"}]}}}));
        let buf = paint(&mut app, 80, 30);
        assert!((0..buf.area.height).any(|y| (0..buf.area.width).map(|x| buf[(x,y)].symbol()).collect::<String>().contains("AFTER")));
        let wraps = WRAP_PROBE.with(|probe| probe.borrow_mut().take().unwrap().1);
        eprintln!("sibling_reflow_receipt={}", json!({"kind":kind,"initial_sibling_wrap_calls":initial,"sibling_wrap_calls_after_other_child_update":wraps,"required_zero_sibling_reflows":wraps==0,"renderer":"production Rust TUI / TestBackend"}));
        assert_eq!(wraps, 0, "{kind}: unchanged sibling must reuse body and copy-join layouts");
    }
}

#[tokio::test]
async fn shared_occurrence_navigation_and_context_vectors_reach_the_real_renderer() {
    let f = fixture();
    for case in f["cases"].as_array().unwrap() {
        let mut root = f["tree"].clone();
        if case["reorder"] == true {
            root["children"].as_array_mut().unwrap().swap(0, 1);
        }
        let mut app = setup(root);
        paint(&mut app, 100, 30);
        let args = json!({"view":case["view"],"occurrence":case["occurrence"]});
        let resolved =
            app.occurrence_target("client.focus", &args, &json!({"layout":"main"}), "view");
        if case["expected"].is_string() {
            assert!(resolved.is_none(), "{}", case["name"]);
        } else {
            let key = resolved.unwrap()["view"].as_str().unwrap().to_string();
            assert_eq!(
                json!(app.occurrences[&key].path),
                case["path"],
                "{}",
                case["name"]
            );
            if case["temporary_zoom"] == true {
                app.run_command(
                    "client.zoom",
                    json!({"occurrence":case["occurrence"],"enabled":true}),
                    json!({"layout":"main"}),
                    None,
                );
                paint(&mut app, 100, 30);
                assert_eq!(app.leaves, [key]);
            }
        }
    }
    let mut app = setup(f["tree"].clone());
    paint(&mut app, 100, 30);
    for case in f["contexts"].as_array().unwrap() {
        let path: Vec<usize> = serde_json::from_value(case["path"].clone()).unwrap();
        let index = app.hit.leaf_paths.iter().position(|p| p == &path).unwrap();
        let context = app.ctx_leaf(index);
        for (field, value) in case["expected"].as_object().unwrap() {
            assert_eq!(&context[field], value, "{field}");
        }
    }
}

#[tokio::test]
async fn a_hidden_duplicate_does_not_turn_view_only_focus_into_a_first_match() {
    let f = fixture();
    let mut root = f["tree"].clone();
    root["children"][0]["tabs"][0]["expanded"] = json!(false);
    let mut app = setup(root);
    paint(&mut app, 100, 30);
    assert!(app
        .occurrence_target("client.focus", &json!({"view":"a"}), &json!({}), "view")
        .is_none());
    assert!(
        matches!(app.overlay, Some(Overlay::Menu { .. })),
        "an explicit picker, not automatic selection of the one visible duplicate"
    );
}

#[tokio::test]
async fn exact_reveal_expands_every_collapsed_ancestor_before_reply_focus() {
    let f = fixture();
    let mut root = f["nested"]["tree"].clone();
    root["tabs"][0]["expanded"] = json!(false);
    root["tabs"][0]["node"]["tabs"][0]["expanded"] = json!(false);
    let mut app = setup(root);
    paint(&mut app, 80, 30);
    assert!(app.leaves.is_empty());
    let target = f["nested"]["occurrence"].clone();
    app.on_msg(Msg::CommandReply{connection:app.connection,name:"show.exact".into(),ctx:json!({"layout":"main"}),composer:None,resize:None,result:Ok(json!({"client":{"reveal":{"occurrence":target},"focus":{"view":"a","occurrence":target}}}))});
    paint(&mut app, 80, 30);
    assert_eq!(app.leaves.len(), 1);
    assert_eq!(app.ctx_leaf(app.focus)["occurrence"], target);
    assert!(app.pending_focus.is_none());
    assert_eq!(
        app.ws.entries["layout/main"]["tabs"][0]["expanded"], false,
        "Reveal expansion is local, not a workspace write"
    );
    assert!(app.command_submissions.is_empty());
}

#[tokio::test]
async fn structural_child_zoom_is_a_picker_and_never_the_first_descendant() {
    let f = fixture();
    let mut app = setup(f["duplicate_inside_entry"]["tree"].clone());
    paint(&mut app, 100, 30);
    tests::panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), 10, 1);
    let context = app.ctx_leaf(0);
    assert_eq!(context["occurrence"], Value::Null);
    app.run_command("client.zoom", json!({}), context, None);
    assert!(app.zoomed.is_none());
    let Some(Overlay::Menu { items, .. }) = &app.overlay else {
        panic!("choose a leaf")
    };
    assert_eq!(items.len(), 2);
    assert_ne!(items[0].args["view"], items[1].args["view"]);
}

#[tokio::test]
async fn stack_heading_and_child_menu_contexts_are_structural_or_exact_not_guessed() {
    let f = fixture();
    let mut app = setup(f["tree"].clone());
    paint(&mut app, 100, 30);
    for (y, index) in [(0, 0), (1, 1)] {
        app.overlay = None;
        tests::panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Right), 10, y);
        let Some(Overlay::Menu { ctx, .. }) = &app.overlay else {
            panic!("menu")
        };
        for (field, value) in f["menu_contexts"][index]["context"].as_object().unwrap() {
            assert_eq!(&ctx[field], value, "{field}");
        }
    }
}

#[tokio::test]
async fn nested_ordinary_tab_hits_cannot_cross_the_pinned_heading() {
    let mut root = mixed();
    root["tabs"][0]["size"] = json!({"cells":12});
    root["tabs"][0]["node"] = json!({"tabs":[{"title":"A very long tab label that must clip","node":{"view":"t"}},{"title":"Other","node":{"view":"q"}}],"active":0});
    let mut app = setup(root);
    paint(&mut app, 40, 14);
    let key = app.hit.stacks[0].key.clone();
    assert!(!app.hit.tabs.is_empty());
    assert!(!app.hit.tab_overflows.is_empty());
    app.scroll_stack(&key, 3);
    paint(&mut app, 40, 14);
    assert!(
        app.hit.tabs.is_empty(),
        "the nested tab bar is above the list, not over the pinned heading"
    );
    assert!(app.hit.tab_overflows.is_empty(), "overflow controls clip with their strip");
    let before = app.ws.entries["layout/main"].clone();
    tests::panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), 5, 0);
    assert_eq!(app.ws.entries["layout/main"], before);
    assert!(app.command_submissions.is_empty());
}

#[tokio::test]
async fn optional_toolbar_projection_keeps_the_composer_declaration_identity() {
    let mut app = setup(json!({"view":"p"}));
    app.ws.entries.insert("view/p".into(),json!({"kind":"panel","adaptive":{"below_rows":18},"toolbar":[{"type":"text","text":"optional","compact":"omit"},{"type":"composer","text":"target","command":"send"}],"items":[]}));
    paint(&mut app, 80, 14);
    let value = app.panel_value("p");
    assert_eq!(value["toolbar"].as_array().unwrap().len(), 1);
    assert_eq!(value["toolbar"][0]["id"], "toolbar/1");
    assert!(app.pstate["p"].composers.contains_key("toolbar/1"));
    assert!(app.panel_source("p")["toolbar"].as_array().unwrap().len() == 2);
}

#[tokio::test]
async fn a_small_ordinary_adaptive_pane_cannot_submit_through_its_read_only_fallback() {
    let mut app = setup(json!({"view":"p"}));
    app.ws.entries.insert("view/p".into(),json!({"kind":"panel","adaptive":{"below_rows":18},"items":[{"type":"composer","id":"draft","text":"Target","command":"send","prefill":"keep","autofocus":true,"pin":"bottom"}]}));
    paint(&mut app, 40, 7);
    app.on_key(KeyEvent::new(KeyCode::Enter, KeyModifiers::NONE));
    app.composer_command(
        &json!({"panel":"p","row":"draft","action":"send"}),
        &json!({}),
    );
    assert!(app.command_submissions.is_empty());
    assert_eq!(app.pstate["p"].composers["draft"].editor.string(), "keep");
}

#[tokio::test]
async fn explicit_send_checks_the_second_composer_not_the_selected_first() {
    let mut app = setup(json!({"view":"p"}));
    app.ws.entries.insert(
        "view/p".into(),
        json!({"kind":"panel","items":[
            {"type":"composer","id":"first","text":"First","command":"send","prefill":"first"},
            {"type":"text","text":"long middle\n".repeat(15),"wrap":true},
            {"type":"composer","id":"second","text":"Second","command":"send","prefill":"second"}
        ]}),
    );
    paint(&mut app, 60, 12);
    app.composer_command(
        &json!({"panel":"p","row":"second","action":"send"}),
        &json!({}),
    );
    assert!(app.command_submissions.is_empty());
    assert_eq!(
        app.pstate["p"].composers["second"].editor.string(),
        "second"
    );
    app.composer_command(
        &json!({"panel":"p","row":"first","action":"send"}),
        &json!({}),
    );
    assert_eq!(
        app.command_submissions.len(),
        1,
        "an unrelated hidden composer must not disable the visible one"
    );
}

#[tokio::test]
async fn clipped_detail_send_is_checked_even_when_list_focus_is_active() {
    let mut root = mixed();
    root["tabs"][0]["node"] = json!({"view":"p"});
    root["tabs"][0]["size"] = json!({"cells":14});
    let mut app = setup(root);
    app.ws.entries.insert("view/p".into(),json!({"kind":"panel","list_detail":true,"items":[{"id":"owner","text":"Owner","detail_panel":{"items":[{"id":"warning","text":"warning context","style":"warn"},{"type":"composer","id":"draft","text":"Detail target","command":"send","prefill":"keep"}]}}]}));
    // Keep the detail clipped after reclaiming the former blank heading row.
    paint(&mut app, 60, 11);
    let key = app.leaves[0].clone();
    {
        let state = app.pstate.get_mut(&key).unwrap();
        state.detail_focus = true;
    }
    paint(&mut app, 60, 11);
    let value = app.panel_value(&key);
    let state = app.pstate.get(&key).unwrap();
    let (owner, detail) = panel::selected_detail(&value, state).unwrap();
    let row = panel::rows(&detail, state.detail.as_deref().unwrap())
        .into_iter()
        .find(|r| r.id == "draft")
        .unwrap();
    app.pstate.get_mut(&key).unwrap().detail_focus = false;
    app.send_composer(
        &key,
        "draft",
        &row.item,
        json!({"text":"keep"}),
        app.ctx_leaf(0),
        Some(owner),
    );
    assert!(app.command_submissions.is_empty());
}

async fn barrier(app: &App, incoming: &mut crate::rpc::IncomingReceiver) -> Vec<(String, Value)> {
    app.peer.notify("test.barrier", Value::Null);
    let mut events = Vec::new();
    loop {
        let event = tokio::time::timeout(std::time::Duration::from_secs(3), incoming.recv())
            .await
            .unwrap()
            .unwrap();
        match event {
            Incoming::Notification { method, params } if method == "test.barrier" => {
                let _ = params;
                return events;
            }
            Incoming::Notification { method, params }
            | Incoming::Request { method, params, .. } => events.push((method, params)),
        }
    }
}
fn terminal_app() -> (App, Peer, crate::rpc::IncomingReceiver) {
    let (app, peer, incoming, _) = terminal_app_full();
    (app, peer, incoming)
}
fn terminal_app_full() -> (
    App,
    Peer,
    crate::rpc::IncomingReceiver,
    mpsc::UnboundedReceiver<Msg>,
) {
    terminal_app_at(mixed(), 40, 12)
}
fn terminal_app_at(
    root: Value,
    width: u16,
    height: u16,
) -> (
    App,
    Peer,
    crate::rpc::IncomingReceiver,
    mpsc::UnboundedReceiver<Msg>,
) {
    let (a, b) = tokio::io::duplex(65536);
    let (ar, aw) = tokio::io::split(a);
    let (br, bw) = tokio::io::split(b);
    let (peer, _) = Peer::spawn(ar, aw);
    let (server, incoming) = Peer::spawn(br, bw);
    let (tx, messages) = mpsc::unbounded_channel();
    let mut app = App::new(peer, tx);
    app.ws = setup(root).ws;
    app.ws
        .entries
        .insert("view/t".into(), json!({"kind":"terminal","resource":"r"}));
    app.ws.entries.insert(
        "doc/settings/tui".into(),
        json!({"terminal_engine":"vt100"}),
    );
    paint(&mut app, width, height);
    let key = app.leaves[0].clone();
    app.terms.get_mut(&key).unwrap().stream = Some(17);
    app.stream_view.insert(17, key.clone());
    app.view_streams.lock().unwrap().insert(key, 17);
    app.ws.resources.insert(
        "r".into(),
        json!({"id":"r","kind":"terminal","state":"live","available":true}),
    );
    paint(&mut app, width, height);
    (app, server, incoming, messages)
}

#[tokio::test]
async fn queued_paste_and_key_stop_at_hide_before_repaint_and_never_resume() {
    for action in ["scroll", "collapse", "resize"] {
        let (mut app, server, mut incoming, mut messages) = terminal_app_full();
        barrier(&app, &mut incoming).await;
        let key = app.leaves[0].clone();
        let stack = app.hit.stacks[0].key.clone();
        app.paste(&"x".repeat(PASTE_CHUNK * 2 + 4));
        let Incoming::Request { id, method, .. } =
            tokio::time::timeout(std::time::Duration::from_secs(3), incoming.recv())
                .await
                .unwrap()
                .unwrap()
        else {
            panic!("first chunk")
        };
        assert_eq!(method, "stream.input");
        app.on_key(KeyEvent::new(KeyCode::Char('k'), KeyModifiers::NONE));
        match action {
            "scroll" => app.scroll_stack(&stack, 3),
            "collapse" => app.stack_command(
                &json!({"action":"collapse","stack_id":"s","entry_id":"a"}),
                &json!({}),
            ),
            _ => {
                app.on_event(Event::Resize(40, 6));
            }
        }
        assert!(
            !app.input_queues.contains_key(&key),
            "{action}: remaining input must be retired before repaint"
        );
        assert!(app.message.contains("remainder"), "{}", app.message);
        server.respond(id, Ok(json!({})));
        loop {
            tokio::select! {message=messages.recv()=>{let message=message.unwrap();let joined=matches!(message,Msg::InputIdle{done:0,..});app.on_msg(message);if joined{break;}},event=incoming.recv()=>{panic!("{action}: input dispatched after hiding: {:?}",event);}}
        }
        assert!(barrier(&app, &mut incoming).await.is_empty());
        app.scroll_stack(&stack, -3);
        app.stack_command(
            &json!({"action":"expand","stack_id":"s","entry_id":"a"}),
            &json!({}),
        );
        app.stack_command(
            &json!({"action":"enter","stack_id":"s","entry_id":"a"}),
            &json!({}),
        );
        paint(&mut app, 40, 12);
        assert!(barrier(&app, &mut incoming).await.is_empty());
        app.on_key(KeyEvent::new(KeyCode::Char('z'), KeyModifiers::NONE));
        let events = barrier(&app, &mut incoming).await;
        assert_eq!(events.len(), 1);
        assert_eq!(
            B64.decode(events[0].1["data"].as_str().unwrap()).unwrap(),
            b"z"
        );
    }
}

#[tokio::test]
async fn terminal_outer_scroll_has_zero_resize_and_first_key_is_consumed_never_replayed() {
    let (mut app, _server, mut incoming) = terminal_app();
    assert!(barrier(&app, &mut incoming).await.is_empty());
    let key = app.leaves[0].clone();
    let stack = app.hit.stacks[0].key.clone();
    let size = app.terms[&key].size;
    app.scroll_stack(&stack, 3);
    paint(&mut app, 40, 12);
    assert_eq!(app.terms[&key].size, size);
    assert!(barrier(&app, &mut incoming).await.is_empty());
    app.on_key(KeyEvent::new(KeyCode::Char('a'), KeyModifiers::NONE));
    assert!(barrier(&app, &mut incoming).await.is_empty());
    paint(&mut app, 40, 12);
    assert!(barrier(&app, &mut incoming).await.is_empty());
    app.on_key(KeyEvent::new(KeyCode::Char('b'), KeyModifiers::NONE));
    let events = barrier(&app, &mut incoming).await;
    assert_eq!(events.len(), 1);
    assert_eq!(events[0].0, "stream.input");
    assert_eq!(
        B64.decode(events[0].1["data"].as_str().unwrap()).unwrap(),
        b"b"
    );
}

#[tokio::test]
async fn hidden_paste_does_not_reveal_or_survive_for_later_delivery() {
    let (mut app, _server, mut incoming) = terminal_app();
    barrier(&app, &mut incoming).await;
    let stack = app.hit.stacks[0].key.clone();
    app.scroll_stack(&stack, 3);
    paint(&mut app, 40, 12);
    let before = app.stacks[&stack].scroll;
    app.on_event(Event::Paste("old paste".into()));
    assert_eq!(app.stacks[&stack].scroll, before);
    assert!(barrier(&app, &mut incoming).await.is_empty());
    app.scroll_stack(&stack, -3);
    paint(&mut app, 40, 12);
    assert!(barrier(&app, &mut incoming).await.is_empty());
    app.on_event(Event::Paste("new paste".into()));
    let events = barrier(&app, &mut incoming).await;
    assert_eq!(events.len(), 1);
    assert_eq!(
        B64.decode(events[0].1["data"].as_str().unwrap()).unwrap(),
        b"new paste"
    );
}

#[tokio::test]
async fn terminal_capture_prevents_hiding_and_resize_cancels_without_a_program_release() {
    let (mut app, _server, mut incoming) = terminal_app();
    barrier(&app, &mut incoming).await;
    let key = app.leaves[0].clone();
    let stack = app.hit.stacks[0].key.clone();
    app.terms
        .get_mut(&key)
        .unwrap()
        .feed(b"\x1b[?1003h\x1b[?1006h");
    tests::panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), 5, 4);
    assert_eq!(app.mouse_owner.as_deref(), Some(key.as_str()));
    assert_eq!(barrier(&app, &mut incoming).await.len(), 1);
    app.scroll_stack(&stack, 3);
    app.stack_command(
        &json!({"action":"collapse","stack_id":"s","entry_id":"a"}),
        &json!({}),
    );
    assert_eq!(app.stacks[&stack].scroll, 0);
    assert_eq!(app.hit.stacks[0].entries[0].body_rows, 4);
    assert!(barrier(&app, &mut incoming).await.is_empty());
    tests::panel_mouse(&mut app, MouseEventKind::Drag(MouseButton::Left), 6, 4);
    assert_eq!(barrier(&app, &mut incoming).await.len(), 1);
    app.on_event(Event::Resize(40, 6));
    assert!(app.mouse_owner.is_none());
    paint(&mut app, 40, 6);
    barrier(&app, &mut incoming).await;
    tests::panel_mouse(&mut app, MouseEventKind::Drag(MouseButton::Left), 6, 4);
    tests::panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), 6, 4);
    assert!(barrier(&app, &mut incoming).await.is_empty());
    assert!(app.stack_drag.is_none());
}

#[tokio::test]
async fn double_prefix_addresses_the_visible_terminal_occurrence_once() {
    let (mut app, _server, mut incoming) = terminal_app();
    barrier(&app, &mut incoming).await;
    assert_eq!(app.ctx_leaf(0)["occurrence"], selector("s", "a", "t"));
    let prefix = KeyEvent::new(KeyCode::Char('g'), KeyModifiers::CONTROL);
    app.on_key(prefix);
    app.on_key(prefix);
    let events = barrier(&app, &mut incoming).await;
    assert_eq!(events.len(), 1);
    assert_eq!(events[0].0, "stream.input");
    assert_eq!(
        B64.decode(events[0].1["data"].as_str().unwrap()).unwrap(),
        b"\x07"
    );
    let stack = app.hit.stacks[0].key.clone();
    app.scroll_stack(&stack, 3);
    paint(&mut app, 40, 12);
    app.on_key(prefix);
    app.on_key(prefix);
    assert!(barrier(&app, &mut incoming).await.is_empty());
    paint(&mut app, 40, 12);
    assert!(barrier(&app, &mut incoming).await.is_empty());
}

#[tokio::test]
async fn terminal_window_resize_is_deduplicated_and_collapse_never_sends_zero_size() {
    let (mut app, _server, mut incoming) = terminal_app();
    barrier(&app, &mut incoming).await;
    let key = app.leaves[0].clone();
    paint(&mut app, 42, 12);
    let events = barrier(&app, &mut incoming).await;
    assert_eq!(events.len(), 1);
    assert_eq!(events[0].0, "stream.resize");
    assert_eq!(events[0].1["rows"], 4);
    assert_eq!(events[0].1["cols"], 39); // 42 - pane borders - overflow rail.
    paint(&mut app, 42, 12);
    assert!(barrier(&app, &mut incoming).await.is_empty());
    app.stack_command(
        &json!({"action":"collapse","stack_id":"s","entry_id":"a"}),
        &json!({}),
    );
    paint(&mut app, 42, 12);
    assert!(app.terms.contains_key(&key));
    assert!(barrier(&app, &mut incoming).await.is_empty());
}

#[tokio::test]
async fn removing_and_restoring_an_occurrence_never_transfers_its_retired_draft() {
    let mut app = setup(
        json!({"presentation":"stack","id":"s","title":"Stack","tabs":[{"id":"a","title":"Target","node":{"view":"p"}}]}),
    );
    app.ws.entries.insert("view/p".into(),json!({"kind":"panel","items":[{"id":"draft","type":"composer","text":"Target","command":"send","prefill":"old"}]}));
    paint(&mut app, 60, 20);
    let old = app.leaves[0].clone();
    app.pstate
        .get_mut(&old)
        .unwrap()
        .composers
        .get_mut("draft")
        .unwrap()
        .editor = Editor::new("private draft", None, None);
    let root = app.ws.entries["layout/main"].clone();
    app.ws
        .entries
        .insert("layout/main".into(), json!({"view":"other"}));
    app.collect_occurrences();
    assert!(app.retired_inputs.contains(&old));
    assert!(!app.retired_input_rows().is_empty());
    app.ws.entries.insert("layout/main".into(), root);
    paint(&mut app, 60, 20);
    let current = app.leaves[0].clone();
    assert_ne!(old, current);
    assert!(app.pstate[&old].composers.is_empty());
    assert_eq!(
        app.pstate[&old].retired_composers[0]
            .input
            .lock()
            .unwrap()
            .editor
            .string(),
        "private draft"
    );
    assert_eq!(
        app.pstate[&current].composers["draft"].editor.string(),
        "old"
    );
}

#[tokio::test]
async fn optional_streaming_output_and_routine_fences_do_not_drop_draft_keys_or_block_submit() {
    let mut app = setup(
        json!({"presentation":"stack","id":"s","title":"Stack","tabs":[{"id":"a","title":"Target","size":{"cells":8},"node":{"view":"p"}}]}),
    );
    let row = json!({"type":"composer","id":"draft","text":"Target","command":"send","args":{"inventory":"old"},"prefill":"keep","autofocus":true,"pin":"bottom"});
    app.ws.entries.insert(
        "view/p".into(),
        json!({"kind":"panel","items":[{"id":"output","text":"old output"},row]}),
    );
    paint(&mut app, 80, 24);
    let key = app.leaves[0].clone();
    let mut next = row;
    next["args"]["inventory"] = json!("new");
    app.on_event_record(&json!({"epoch":"e","seq":1,"type":"view.content","data":{"view":"p","content":{"items":[{"id":"output","text":"new output"},next]}}}));
    app.on_key(KeyEvent::new(KeyCode::Char('x'), KeyModifiers::NONE));
    assert_eq!(
        app.pstate[&key].composers["draft"].editor.string(),
        "keepx",
        "streamed optional text is not a missing input context"
    );
    app.composer_command(
        &json!({"panel":key,"row":"draft","action":"send"}),
        &json!({}),
    );
    assert_eq!(app.command_submissions.len(), 1);
    assert_eq!(
        app.command_submissions[0].1["inventory"], "new",
        "same-target submission uses the current native fence"
    );
}

#[tokio::test]
async fn virtual_extent_and_local_expansion_do_not_allocate_or_paint_hidden_children() {
    let entries:Vec<_>=(0..128).map(|i|json!({"id":format!("c{i}"),"title":format!("Child {i}"),"size":{"cells":65535},"node":{"view":"p"}})).collect();
    let root = json!({"presentation":"stack","id":"s","title":"Stack","tabs":entries});
    let mut a = setup(root.clone());
    let mut b = setup(root);
    paint(&mut a, 80, 44);
    paint(&mut b, 80, 44);
    assert_eq!(a.hit.stacks[0].max_scroll, 8_388_863 - 41); // 44 - status - two pane borders.
    assert_eq!(a.hit.panels.len(), 1);
    assert_eq!(a.pstate.len(), 1);
    a.stack_command(
        &json!({"action":"collapse","stack_id":"s","entry_id":"c0"}),
        &json!({}),
    );
    paint(&mut a, 80, 44);
    assert_eq!(b.hit.stacks[0].entries[0].body_rows, 65535);
    assert_eq!(a.hit.stacks[0].entries[0].body_rows, 0);
    assert!(a.command_submissions.is_empty());
}
