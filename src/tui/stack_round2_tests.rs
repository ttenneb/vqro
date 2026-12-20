use super::*;

pub(super) async fn message(app: &mut App, messages: &mut mpsc::UnboundedReceiver<Msg>) {
    app.on_msg(
        tokio::time::timeout(std::time::Duration::from_secs(3), messages.recv())
            .await
            .unwrap()
            .unwrap(),
    );
}
pub(super) async fn resize_request(incoming: &mut crate::rpc::IncomingReceiver) -> Value {
    match tokio::time::timeout(std::time::Duration::from_secs(3), incoming.recv())
        .await
        .unwrap()
        .unwrap()
    {
        Incoming::Request { id, method, params } => {
            assert_eq!(method, "stream.resize");
            json!({"id":id,"params":params})
        }
        other => panic!("resize must return an explicit outcome, not notify: {other:?}"),
    }
}
async fn refused_input(app: &mut App, incoming: &mut crate::rpc::IncomingReceiver) {
    app.on_key(KeyEvent::new(KeyCode::Char('x'), KeyModifiers::NONE));
    app.paste("held paste");
    tests::panel_mouse(app, MouseEventKind::Down(MouseButton::Left), 5, 4);
    assert!(barrier(app, incoming).await.is_empty());
}

#[tokio::test]
async fn resize_requires_current_dispatched_result_and_paint_for_every_input_class() {
    for outcome in ["dispatched", "refused", "unknown", "timeout"] {
        let (mut app, server, mut incoming, mut messages) = terminal_app_full();
        barrier(&app, &mut incoming).await;
        let key = app.leaves[0].clone();
        app.terms
            .get_mut(&key)
            .unwrap()
            .feed(b"\x1b[?1003h\x1b[?1006h");
        paint(&mut app, 42, 12);
        let request = resize_request(&mut incoming).await;
        paint(&mut app, 42, 12);
        refused_input(&mut app, &mut incoming).await;
        server.respond(
            request["id"].clone(),
            match outcome {
                "dispatched" => Ok(json!({"outcome":"dispatched"})),
                "refused" => Err(crate::rpc::RpcError::new(
                    "unsupported",
                    "no resize capability",
                )),
                "timeout" => Err(crate::rpc::RpcError::new(
                    "timeout",
                    "dispatch outcome unknown",
                )),
                _ => Ok(json!({"outcome":"unknown"})),
            },
        );
        message(&mut app, &mut messages).await;
        if outcome == "dispatched" {
            app.on_key(KeyEvent::new(KeyCode::Char('z'), KeyModifiers::NONE));
            let sent = barrier(&app, &mut incoming).await;
            assert_eq!(sent.len(), 1);
            assert_eq!(
                B64.decode(sent[0].1["data"].as_str().unwrap()).unwrap(),
                b"z"
            );
        } else {
            paint(&mut app, 42, 12);
            refused_input(&mut app, &mut incoming).await;
            assert!(app.message.contains("paused"));
            assert!(
                barrier(&app, &mut incoming).await.is_empty(),
                "no blind retry"
            );
        }
    }
}

#[tokio::test]
async fn superseded_resize_result_never_qualifies_or_rejects_a_newer_assignment() {
    for newer_first in [false, true] {
        let (mut app, server, mut incoming, mut messages) = terminal_app_full();
        barrier(&app, &mut incoming).await;
        paint(&mut app, 42, 12);
        let a = resize_request(&mut incoming).await;
        paint(&mut app, 44, 12);
        let b = resize_request(&mut incoming).await;
        if newer_first {
            server.respond(b["id"].clone(), Ok(json!({"outcome":"dispatched"})));
            message(&mut app, &mut messages).await;
            server.respond(
                a["id"].clone(),
                Err(crate::rpc::RpcError::new("unsupported", "old request")),
            );
            message(&mut app, &mut messages).await;
            app.on_key(KeyEvent::new(KeyCode::Char('z'), KeyModifiers::NONE));
            assert_eq!(barrier(&app, &mut incoming).await.len(), 1);
        } else {
            server.respond(a["id"].clone(), Ok(json!({"outcome":"dispatched"})));
            message(&mut app, &mut messages).await;
            refused_input(&mut app, &mut incoming).await;
            server.respond(b["id"].clone(), Ok(json!({})));
            message(&mut app, &mut messages).await;
            paint(&mut app, 44, 12);
            refused_input(&mut app, &mut incoming).await;
        }
    }
}

#[tokio::test]
async fn old_connection_or_stream_resize_result_cannot_qualify_input() {
    for change in ["connection", "stream"] {
        let (mut app, server, mut incoming, mut messages) = terminal_app_full();
        barrier(&app, &mut incoming).await;
        let key = app.leaves[0].clone();
        paint(&mut app, 42, 12);
        let request = resize_request(&mut incoming).await;
        if change == "connection" {
            app.connection += 1;
        } else {
            app.terms.get_mut(&key).unwrap().stream = Some(18);
            app.stream_view.insert(18, key.clone());
            app.view_streams.lock().unwrap().insert(key, 18);
        }
        server.respond(request["id"].clone(), Ok(json!({"outcome":"dispatched"})));
        message(&mut app, &mut messages).await;
        paint(&mut app, 42, 12);
        refused_input(&mut app, &mut incoming).await;
    }
}

#[tokio::test]
async fn an_old_same_size_resize_result_cannot_qualify_an_aba_assignment() {
    let (mut app, server, mut incoming, mut messages) = terminal_app_full();
    barrier(&app, &mut incoming).await;
    paint(&mut app, 42, 12);
    let a = resize_request(&mut incoming).await;
    paint(&mut app, 44, 12);
    let b = resize_request(&mut incoming).await;
    paint(&mut app, 42, 12);
    let current = resize_request(&mut incoming).await;
    server.respond(a["id"].clone(), Ok(json!({"outcome":"dispatched"})));
    message(&mut app, &mut messages).await;
    refused_input(&mut app, &mut incoming).await;
    server.respond(current["id"].clone(), Ok(json!({"outcome":"dispatched"})));
    message(&mut app, &mut messages).await;
    server.respond(
        b["id"].clone(),
        Err(crate::rpc::RpcError::new("unsupported", "superseded")),
    );
    message(&mut app, &mut messages).await;
    app.on_key(KeyEvent::new(KeyCode::Char('z'), KeyModifiers::NONE));
    assert_eq!(barrier(&app, &mut incoming).await.len(), 1);
}

#[tokio::test]
async fn public_palette_open_and_close_retires_held_paste_and_queued_key() {
    for retry in [false, true] {
        let (mut app, server, mut incoming, mut messages) = terminal_app_full();
        barrier(&app, &mut incoming).await;
        let key = app.leaves[0].clone();
        let before = app.input_epoch(&key);
        app.paste(&"p".repeat(PASTE_CHUNK * 2));
        let Incoming::Request { id, method, .. } = incoming.recv().await.unwrap() else {
            panic!("paste request")
        };
        assert_eq!(method, "stream.input");
        app.on_key(KeyEvent::new(KeyCode::Char('k'), KeyModifiers::NONE));
        let held = if retry {
            server.respond(
                id,
                Err(crate::rpc::RpcError::new("overloaded", "not dispatched")),
            );
            match tokio::time::timeout(std::time::Duration::from_secs(3), incoming.recv())
                .await
                .unwrap()
                .unwrap()
            {
                Incoming::Request { id, method, .. } => {
                    assert_eq!(method, "stream.input");
                    id
                }
                other => panic!("retry barrier: {other:?}"),
            }
        } else {
            id
        };
        app.run_command("client.palette", json!({}), json!({}), None);
        let opened = app.input_epoch(&key);
        assert!(opened > before);
        assert!(!app.input_queues.contains_key(&key));
        app.on_key(KeyEvent::new(KeyCode::Esc, KeyModifiers::NONE));
        assert!(app.overlay.is_none());
        assert!(app.input_epoch(&key) > opened);
        server.respond(
            held,
            if retry {
                Err(crate::rpc::RpcError::new("overloaded", "not dispatched"))
            } else {
                Ok(json!({}))
            },
        );
        tokio::time::timeout(std::time::Duration::from_secs(3), async {
            loop {
                let m = messages.recv().await.unwrap();
                let joined = matches!(m, Msg::InputIdle { done: 0, .. });
                app.on_msg(m);
                if joined {
                    break;
                }
            }
        })
        .await
        .unwrap();
        assert!(barrier(&app, &mut incoming).await.is_empty());
        app.on_key(KeyEvent::new(KeyCode::Char('z'), KeyModifiers::NONE));
        let sent = barrier(&app, &mut incoming).await;
        assert_eq!(sent.len(), 1);
        assert_eq!(
            B64.decode(sent[0].1["data"].as_str().unwrap()).unwrap(),
            b"z"
        );
    }
}

#[tokio::test]
async fn protected_message_body_changes_revoke_old_paint_without_retiring_draft() {
    for protection in ["warn", "error", "essential"] {
        for detail in [false, true] {
            for long in [false, true] {
                let mut app = setup(
                    json!({"presentation":"stack","id":"s","title":"Stack","tabs":[{"id":"a","title":"Target","size":{"cells":26},"node":{"view":"p"}}]}),
                );
                let warning = if protection == "essential" {
                    json!({"id":"warning","type":"message","text":"Context","body":"old warning","essential":true})
                } else {
                    json!({"id":"warning","type":"message","text":"Context","body":"old warning","style":protection})
                };
                let composer = json!({"id":"draft","type":"composer","text":"Target","command":"send","prefill":"keep","pin":"bottom","autofocus":true});
                let make = |w: Value| {
                    if detail {
                        json!({"kind":"panel","list_detail":true,"items":[{"id":"owner","text":"Owner","detail_panel":{"items":[w,composer]}}]})
                    } else {
                        json!({"kind":"panel","items":[w,composer]})
                    }
                };
                app.ws
                    .entries
                    .insert("view/p".into(), make(warning.clone()));
                paint(&mut app, 120, 40);
                let key = app.leaves[0].clone();
                if detail {
                    let root = app.pstate.get_mut(&key).unwrap();
                    root.detail_focus = true;
                    root.detail.as_deref_mut().unwrap().editing = Some("draft".into());
                    paint(&mut app, 120, 40);
                }
                let mut changed = warning;
                changed["body"] = json!(if long {
                    "new warning\n".repeat(100)
                } else {
                    "new warning".into()
                });
                let next = make(changed);
                app.on_event_record(&json!({"epoch":"e","seq":1,"type":"view.content","data":{"view":"p","content":next}}));
                app.composer_command(
                    &json!({"panel":key,"row":"draft","action":"send"}),
                    &json!({}),
                );
                assert!(
                    app.command_submissions.is_empty(),
                    "{protection} detail={detail} long={long}: stale warning was accepted"
                );
                let root = &app.pstate[&key];
                let state = if detail {
                    root.detail.as_deref().unwrap()
                } else {
                    root
                };
                assert_eq!(state.composers["draft"].editor.string(), "keep");
                assert!(root.retired_composers.is_empty());
                paint(&mut app, 120, 40);
                app.composer_command(
                    &json!({"panel":key,"row":"draft","action":"send"}),
                    &json!({}),
                );
                assert_eq!(
                    app.command_submissions.len(),
                    usize::from(!long),
                    "{protection} detail={detail} long={long}"
                );
            }
        }
    }
}
