use super::*;

#[tokio::test]
async fn protected_message_card_look_requires_new_paint_and_full_fit() {
    for body_rows in [7, 8, 9, 26] {
        let mut app = setup(
            json!({"presentation":"stack","id":"s","title":"Stack","tabs":[{"id":"a","title":"Target","size":{"cells":body_rows},"node":{"view":"p"}}]}),
        );
        let warning = json!({"id":"warning","type":"message","text":"Context","body":"warning","style":"warn"});
        let composer = json!({"id":"draft","type":"composer","text":"Target","command":"send","prefill":"keep","pin":"bottom","autofocus":true});
        app.ws.entries.insert(
            "view/p".into(),
            json!({"kind":"panel","items":[warning,composer]}),
        );
        paint(&mut app, 80, 40);
        let key = app.leaves[0].clone();
        assert!(
            app.composer_input_allowed(&key, "draft", None),
            "old framed warning fits at {body_rows}"
        );
        let mut card = warning;
        card["look"] = json!("card");
        app.on_event_record(&json!({"epoch":"e","seq":1,"type":"view.content","data":{"view":"p","content":{"items":[card,composer]}}}));
        app.composer_command(
            &json!({"panel":key,"row":"draft","action":"send"}),
            &json!({}),
        );
        assert!(
            app.command_submissions.is_empty(),
            "look changed before paint"
        );
        assert_eq!(app.pstate[&key].composers["draft"].editor.string(), "keep");
        paint(&mut app, 80, 40);
        app.composer_command(
            &json!({"panel":key,"row":"draft","action":"send"}),
            &json!({}),
        );
        assert_eq!(
            app.command_submissions.len(),
            usize::from(body_rows > 8),
            "card fit boundary {body_rows}"
        );
    }
}

#[tokio::test]
async fn nested_outer_collapse_stays_stale_across_palette_open_close_until_real_paint() {
    let root = json!({"presentation":"stack","id":"outer","title":"Outer","tabs":[{"id":"o","title":"Nested","size":{"cells":14},"node":{"presentation":"stack","id":"inner","title":"Inner","tabs":[{"id":"i","title":"Terminal","size":{"cells":4},"node":{"view":"t"}}]}}]});
    let (mut app, _server, mut incoming, _messages) = terminal_app_at(root, 40, 24);
    assert!(barrier(&app, &mut incoming).await.is_empty());
    let key = app.leaves[0].clone();
    assert!(app.current_terminal_input(&key));
    app.stack_command(
        &json!({"action":"collapse","stack_id":"outer","entry_id":"o"}),
        &json!({}),
    );
    assert!(!app.input_paint_current(&key));
    app.run_command("client.palette", json!({}), json!({}), None);
    app.on_key(KeyEvent::new(KeyCode::Esc, KeyModifiers::NONE));
    assert!(app.overlay.is_none());
    assert!(
        !app.input_paint_current(&key),
        "overlay transitions cannot manufacture paint evidence"
    );
    app.on_key(KeyEvent::new(KeyCode::Char('x'), KeyModifiers::NONE));
    app.paste("old paste");
    assert!(barrier(&app, &mut incoming).await.is_empty());
    paint(&mut app, 40, 24);
    app.stack_command(
        &json!({"action":"expand","stack_id":"outer","entry_id":"o"}),
        &json!({}),
    );
    app.stack_command(
        &json!({"action":"enter","stack_id":"outer","entry_id":"o"}),
        &json!({}),
    );
    paint(&mut app, 40, 24);
    app.on_key(KeyEvent::new(KeyCode::Char('z'), KeyModifiers::NONE));
    let events = barrier(&app, &mut incoming).await;
    assert_eq!(events.len(), 1);
    assert_eq!(
        B64.decode(events[0].1["data"].as_str().unwrap()).unwrap(),
        b"z"
    );
}

#[tokio::test]
async fn ordinary_palette_refuses_program_capture_but_prefix_cancels_locally() {
    let (mut app, _server, mut incoming) = terminal_app();
    barrier(&app, &mut incoming).await;
    let key = app.leaves[0].clone();
    app.terms
        .get_mut(&key)
        .unwrap()
        .feed(b"\x1b[?1003h\x1b[?1006h");
    tests::panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), 5, 4);
    assert_eq!(barrier(&app, &mut incoming).await.len(), 1);
    assert_eq!(app.mouse_owner.as_deref(), Some(key.as_str()));
    let epoch = app.input_epoch(&key);
    app.run_command("client.palette", json!({}), json!({}), None);
    assert!(
        app.overlay.is_none(),
        "ordinary palette cannot hide captured context"
    );
    assert_eq!(app.mouse_owner.as_deref(), Some(key.as_str()));
    assert_eq!(app.input_epoch(&key), epoch);
    assert!(barrier(&app, &mut incoming).await.is_empty());
    tests::panel_mouse(&mut app, MouseEventKind::Drag(MouseButton::Left), 6, 4);
    tests::panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), 6, 4);
    assert_eq!(barrier(&app, &mut incoming).await.len(), 2);
    assert!(app.mouse_owner.is_none());
    tests::panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), 5, 4);
    assert_eq!(barrier(&app, &mut incoming).await.len(), 1);
    app.run_command("client.prefix", json!({}), json!({}), None);
    assert!(matches!(app.overlay, Some(Overlay::Prefix { .. })));
    assert!(app.mouse_owner.is_none());
    assert!(
        barrier(&app, &mut incoming).await.is_empty(),
        "recovery synthesizes no release"
    );
}
