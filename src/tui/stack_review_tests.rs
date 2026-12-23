use super::*;

#[tokio::test]
async fn status_uses_the_bound_terminal_resource_not_a_live_rebind_notice() {
    let mut app = setup(mixed());
    app.connected = false;
    app.ws.entries.insert(
        "view/t".into(),
        json!({"kind":"terminal","resource":"bound"}),
    );
    app.ws.live.insert("t".into(), json!({"resource":"other"}));
    app.ws.resources.insert(
        "bound".into(),
        json!({"kind":"terminal","available":false,"state":"finished"}),
    );
    app.ws.resources.insert(
        "other".into(),
        json!({"kind":"terminal","available":true,"state":"live"}),
    );
    let screen = paint(&mut app, 40, 12);
    let row: String = (0..40).map(|x| screen[(x, 1)].symbol()).collect();
    assert!(
        row.contains("unavailable") && !row.contains("running"),
        "{row}"
    );
}

#[tokio::test]
async fn a_late_attach_at_an_old_size_dispatches_current_resize_and_waits_for_paint() {
    let (mut app, server, mut incoming, mut messages) = terminal_app_full();
    barrier(&app, &mut incoming).await;
    let key = app.leaves[0].clone();
    app.terms.get_mut(&key).unwrap().stream = None;
    app.stream_view.remove(&17);
    app.view_streams.lock().unwrap().remove(&key);
    paint(&mut app, 40, 12);
    let Incoming::Request { id, method, params } =
        tokio::time::timeout(std::time::Duration::from_secs(3), incoming.recv())
            .await
            .unwrap()
            .unwrap()
    else {
        panic!("attach")
    };
    assert_eq!(method, "resource.attach");
    assert_eq!(params["cols"], 37); // 40 - two pane borders - the overflow rail.
    paint(&mut app, 42, 12);
    assert!(barrier(&app, &mut incoming).await.is_empty());
    server.respond(id, Ok(json!({"stream":23})));
    let reply = tokio::time::timeout(std::time::Duration::from_secs(3), messages.recv())
        .await
        .unwrap()
        .unwrap();
    app.on_msg(reply);
    let resize = super::round2::resize_request(&mut incoming).await;
    assert_eq!(resize["params"]["stream"], 23);
    assert_eq!(resize["params"]["cols"], 39); // 42 - two pane borders - the overflow rail.
    server.respond(resize["id"].clone(), Ok(json!({"outcome":"dispatched"})));
    super::round2::message(&mut app, &mut messages).await;
    app.on_key(KeyEvent::new(KeyCode::Char('x'), KeyModifiers::NONE));
    assert!(barrier(&app, &mut incoming).await.is_empty());
    paint(&mut app, 42, 12);
    app.on_key(KeyEvent::new(KeyCode::Char('z'), KeyModifiers::NONE));
    let sent = barrier(&app, &mut incoming).await;
    assert_eq!(sent.len(), 1);
    assert_eq!(sent[0].0, "stream.input");
    assert_eq!(
        B64.decode(sent[0].1["data"].as_str().unwrap()).unwrap(),
        b"z"
    );
}

#[tokio::test]
async fn refused_resize_pauses_keys_paste_and_program_mouse_until_a_new_assignment_is_painted() {
    for kind in ["unsupported", "not_owner", "unavailable"] {
        let (mut app, server, mut incoming, mut messages) = terminal_app_full();
        barrier(&app, &mut incoming).await;
        let key = app.leaves[0].clone();
        app.terms
            .get_mut(&key)
            .unwrap()
            .feed(b"\x1b[?1003h\x1b[?1006h");
        paint(&mut app, 42, 12);
        let resize = super::round2::resize_request(&mut incoming).await;
        server.respond(resize["id"].clone(), Ok(json!({"outcome":"dispatched"})));
        super::round2::message(&mut app, &mut messages).await;
        app.on_incoming(Incoming::Notification{method:"stream.error".into(),params:json!({"stream":17,"error":{"code":kind,"message":"resize refused"},"outcome":"rejected"})});
        app.on_key(KeyEvent::new(KeyCode::Char('x'), KeyModifiers::NONE));
        app.paste("old paste");
        tests::panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), 5, 4);
        assert!(barrier(&app, &mut incoming).await.is_empty(), "{kind}");
        assert!(app.message.contains("paused"));
        paint(&mut app, 42, 12);
        assert!(
            barrier(&app, &mut incoming).await.is_empty(),
            "no blind resize retry"
        );
        app.on_key(KeyEvent::new(KeyCode::Char('x'), KeyModifiers::NONE));
        assert!(barrier(&app, &mut incoming).await.is_empty());
        app.on_event(Event::Resize(44, 12));
        app.on_key(KeyEvent::new(KeyCode::Char('x'), KeyModifiers::NONE));
        assert!(
            barrier(&app, &mut incoming).await.is_empty(),
            "pending paint"
        );
        paint(&mut app, 44, 12);
        let resize = super::round2::resize_request(&mut incoming).await;
        server.respond(resize["id"].clone(), Ok(json!({"outcome":"dispatched"})));
        super::round2::message(&mut app, &mut messages).await;
        app.on_key(KeyEvent::new(KeyCode::Char('z'), KeyModifiers::NONE));
        let sent = barrier(&app, &mut incoming).await;
        assert_eq!(sent.len(), 1);
        assert_eq!(sent[0].0, "stream.input");
        assert_eq!(
            B64.decode(sent[0].1["data"].as_str().unwrap()).unwrap(),
            b"z"
        );
    }
}

#[tokio::test]
async fn toolbar_same_id_retains_latest_fences_and_replacement_is_copy_only() {
    let mut app = setup(json!({"view":"p"}));
    let row = json!({"type":"composer","id":"session-a","text":"Target","command":"send","args":{"inventory":"old"},"autofocus":true});
    app.ws.entries.insert(
        "view/p".into(),
        json!({"kind":"panel","toolbar":[row],"items":[]}),
    );
    paint(&mut app, 80, 24);
    app.pstate
        .get_mut("p")
        .unwrap()
        .composers
        .get_mut("session-a")
        .unwrap()
        .editor = Editor::new("keep", None, None);
    let mut next = row;
    next["args"]["inventory"] = json!("new");
    app.on_event_record(&json!({"epoch":"e","seq":1,"type":"view.content","data":{"view":"p","content":{"toolbar":[next]}}}));
    assert_eq!(
        app.pstate["p"].composers["session-a"].editor.string(),
        "keep"
    );
    paint(&mut app, 80, 24);
    app.composer_command(
        &json!({"panel":"p","row":"session-a","action":"send"}),
        &json!({}),
    );
    assert_eq!(app.command_submissions.len(), 1);
    assert_eq!(app.command_submissions[0].1["inventory"], "new");
    next["id"] = json!("session-b");
    next["prefill"] = json!("fresh");
    app.on_event_record(&json!({"epoch":"e","seq":2,"type":"view.content","data":{"view":"p","content":{"toolbar":[next]}}}));
    paint(&mut app, 80, 24);
    assert_eq!(app.pstate["p"].retired_composers.len(), 1);
    assert_eq!(
        app.pstate["p"].retired_composers[0]
            .input
            .lock()
            .unwrap()
            .editor
            .string(),
        "keep"
    );
    assert_eq!(
        app.pstate["p"].composers["session-b"].editor.string(),
        "fresh"
    );
    assert!(!app.retired_input_rows().is_empty());
}

#[tokio::test]
async fn exchanging_toolbar_composers_never_exchanges_their_drafts() {
    let mut app = setup(json!({"view":"p"}));
    let a = json!({"id":"a","type":"composer","text":"A","command":"send"});
    let b = json!({"id":"b","type":"composer","text":"B","command":"send"});
    app.ws.entries.insert(
        "view/p".into(),
        json!({"kind":"panel","toolbar":[a,b],"items":[]}),
    );
    paint(&mut app, 80, 24);
    for (id, text) in [("a", "alpha"), ("b", "beta")] {
        app.pstate
            .get_mut("p")
            .unwrap()
            .composers
            .get_mut(id)
            .unwrap()
            .editor = Editor::new(text, None, None);
    }
    app.on_event_record(&json!({"epoch":"e","seq":1,"type":"view.content","data":{"view":"p","content":{"toolbar":[b,a]}}}));
    paint(&mut app, 80, 24);
    assert_eq!(app.pstate["p"].composers["a"].editor.string(), "alpha");
    assert_eq!(app.pstate["p"].composers["b"].editor.string(), "beta");
    assert!(app.pstate["p"].retired_composers.is_empty());
}

#[tokio::test]
async fn every_nonleaf_child_title_is_structural_even_with_one_descendant() {
    for node in [
        json!({"split":"h","children":[{"view":"p"}]}),
        json!({"tabs":[{"title":"One","node":{"view":"p"}}],"active":0}),
        json!({"presentation":"stack","id":"inner","title":"Inner","tabs":[{"id":"i","title":"Leaf","node":{"view":"p"}}]}),
    ] {
        let mut app = setup(
            json!({"presentation":"stack","id":"outer","title":"Outer","tabs":[{"id":"o","title":"Subtree","node":node}]}),
        );
        paint(&mut app, 80, 30);
        tests::panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Right), 5, 1);
        let Some(Overlay::Menu { ctx, .. }) = &app.overlay else {
            panic!("menu")
        };
        assert_eq!(ctx["occurrence"], Value::Null);
        assert_eq!(ctx["path"], json!([0]));
        assert!(ctx.get("resource").is_none());
        let context = ctx.clone();
        app.overlay = None;
        app.run_command("client.zoom", json!({}), context, None);
        assert!(app.zoomed.is_none());
        assert!(matches!(app.overlay, Some(Overlay::Menu { .. })));
    }
}

#[tokio::test]
async fn status_strips_one_leading_dot_only_and_reserves_narrow_status_space() {
    for (input, wanted) in [("●● wait ●", "● wait ●"), ("wait ● later", "wait ● later")]
    {
        let mut app = setup(
            json!({"presentation":"stack","id":"s","title":"Stack","tabs":[{"id":"a","title":"NAME","size":{"cells":4},"node":{"view":"p"}}]}),
        );
        app.ws.entries.insert(
            "view/p".into(),
            json!({"kind":"panel","title_right":input,"title_right_style":"warn","items":[]}),
        );
        let screen = paint(&mut app, 50, 12);
        let row: String = (0..50).map(|x| screen[(x, 1)].symbol()).collect();
        assert!(
            row.split("NAME")
                .nth(1)
                .unwrap()
                .trim()
                .trim_start_matches('·')
                .trim_start()
                .starts_with(wanted),
            "{row}"
        );
    }
}

#[tokio::test]
async fn a_narrow_long_name_preserves_the_fixed_dot_and_textual_status() {
    let mut app = setup(
        json!({"presentation":"stack","id":"s","title":"Stack","tabs":[{"id":"a","title":"a very long child name that must yield to status","size":{"cells":4},"node":{"view":"p"}}]}),
    );
    app.ws.entries.insert(
        "view/p".into(),
        json!({"kind":"panel","title_right":"1 question","title_right_style":"warn","items":[]}),
    );
    // Preserve the original 18-cell title allocation inside the new pane frame.
    let screen = paint(&mut app, 20, 12);
    let title = app.hit.stacks[0].entries[0].title;
    assert_eq!(title.width, 18);
    let row: String = (title.x..title.right()).map(|x| screen[(x, title.y)].symbol()).collect();
    assert!(row.contains("●") && row.contains("1 question"), "{row}");
}

#[tokio::test]
async fn compact_tail_budget_is_group_local_in_wrapped_follow_and_manual_views() {
    let mut app = setup(json!({"view":"p"}));
    let value = json!({"kind":"panel","follow":true,"adaptive":{"below_rows":100,"tail_group":"history","tail_rows":3},"items":[{"id":"other","type":"text","text":"other\n".repeat(80),"wrap":true},{"id":"history","type":"text","group":"history","text":"GROUP wrapped content lines \n".repeat(30),"wrap":true},{"id":"draft","type":"composer","text":"Target","command":"send","autofocus":true,"pin":"bottom"}]});
    app.ws.entries.insert("view/p".into(), value);
    for manual in [false, true] {
        if manual {
            let state = app.pstate.get_mut("p").unwrap();
            state.manual_scroll = true;
            state.top = 90;
        }
        paint(&mut app, 32, 22);
        let state = &app.pstate["p"];
        let rows = &state.prepared.as_ref().unwrap().rows;
        let shown: u16 = app.hit.panels["p"]
            .rows
            .iter()
            .filter(|(_, i)| rows[*i].item["group"] == "history")
            .map(|(r, _)| r.height)
            .sum();
        assert!(shown > 0 && shown <= 3, "manual={manual}: {shown}");
        assert_eq!(
            app.panel_source("p")["items"].as_array().unwrap().len(),
            3,
            "fit never truncates source"
        );
    }
}
