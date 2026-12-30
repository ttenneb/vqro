//! Keymap dispatch is deliberate input, not a pending on-screen control.
use super::*;

async fn next(incoming:&mut crate::rpc::IncomingReceiver)->Incoming {
    tokio::time::timeout(std::time::Duration::from_secs(2),incoming.recv()).await.unwrap().unwrap()
}

#[tokio::test]
async fn audit5_keymap_prefix_and_repeat_dispatch_before_any_reply() {
    for kind in [KeyEventKind::Press,KeyEventKind::Repeat] {
        let mut app=super::activation_tests::app(80,false);
        app.ws.commands.insert("fixture.resize".into(),json!({"available":true}));
        app.ws.entries.insert("binding/resize-left".into(),json!({
            "key":"C-Left","scope":"prefix","command":"fixture.resize",
            "args":{"dir":"left","by":2},"repeat":true}));
        app.on_key(KeyEvent::new(KeyCode::Char('g'),KeyModifiers::CONTROL));
        assert!(matches!(app.overlay,Some(Overlay::Prefix {..})));
        app.on_key(KeyEvent::new(KeyCode::Left,KeyModifiers::CONTROL));
        assert_eq!(app.command_submissions.len(),1,"prefix dispatch starts without a reply");
        app.on_key(KeyEvent {kind,..KeyEvent::new(KeyCode::Left,KeyModifiers::CONTROL)});
        assert_eq!(app.command_submissions.len(),2,"repeat-window {kind:?} is a second deliberate keymap action");
        let first=&app.command_submissions[0].1["context"]["action_id"];
        let second=&app.command_submissions[1].1["context"]["action_id"];
        assert!(first.as_str().is_some_and(|id|!id.is_empty()));
        assert!(second.as_str().is_some_and(|id|!id.is_empty()));
        assert_ne!(first,second,"each key press has its own action identity");
        assert!(app.pending_controls.is_empty(),"keymap invocations never own a control-fence entry");
    }
}

#[tokio::test]
async fn audit5_pending_binding_repeats_then_expired_window_forwards_unbound_key_to_program() {
    let (mut app,mut messages,server,mut incoming)=super::tests::terminal_input_app();
    super::activation_tests::draw(&mut app,80);
    let Incoming::Request {id,method,..}=next(&mut incoming).await else {panic!("attach request")};
    assert_eq!(method,"resource.attach");
    server.respond(id,Ok(json!({"stream":17})));app.on_msg(messages.recv().await.unwrap());
    super::activation_tests::draw(&mut app,80);
    app.ws.commands.insert("fixture.resize".into(),json!({"available":true}));
    app.ws.entries.insert("binding/resize".into(),json!({"key":"C-Left","scope":"prefix",
        "command":"fixture.resize","args":{"dir":"left","by":5},"repeat":true}));
    app.on_key(KeyEvent::new(KeyCode::Char('g'),KeyModifiers::CONTROL));
    app.on_key(KeyEvent::new(KeyCode::Left,KeyModifiers::CONTROL));
    let Incoming::Request {method,params,..}=next(&mut incoming).await else {panic!("first invocation")};
    assert_eq!(method,"command.invoke");assert_eq!(params["name"],"fixture.resize");
    let first=params["args"]["context"]["action_id"].clone();
    // Deliberately DO NOT reply to the first invoke before pressing the repeat key.
    app.on_key(KeyEvent::new(KeyCode::Left,KeyModifiers::CONTROL));
    let Incoming::Request {method,params,..}=next(&mut incoming).await else {panic!("repeat invocation")};
    assert_eq!(method,"command.invoke");assert_eq!(params["name"],"fixture.resize");
    assert_ne!(first,params["args"]["context"]["action_id"]);
    assert_eq!(app.command_submissions.len(),2);
    app.repeat_until=Some(std::time::Instant::now()-std::time::Duration::from_secs(1));
    app.on_key(KeyEvent::new(KeyCode::Char('x'),KeyModifiers::NONE));
    let Incoming::Notification {method,params}=next(&mut incoming).await else {panic!("unbound input forwarded")};
    assert_eq!(method,"stream.input");assert_eq!(params["stream"],17);
    assert_eq!(params["data"],B64.encode("x"));
    assert_eq!(app.command_submissions.len(),2,"expired repeat must not invoke or swallow the unbound key");
    assert!(app.repeat_until.is_none());
    app.peer.close();server.close();
}

#[tokio::test]
async fn audit5_keymap_redispatch_to_an_on_screen_row_keeps_its_control_fence() {
    let mut app=super::activation_tests::app(40,false);
    app.ws.entries.insert("binding/activate".into(),json!({"key":"C-Left","scope":"prefix",
        "command":"client.panel","args":{"action":"activate"},"repeat":true}));
    app.on_key(KeyEvent::new(KeyCode::Char('g'),KeyModifiers::CONTROL));
    app.on_key(KeyEvent::new(KeyCode::Left,KeyModifiers::CONTROL));
    app.on_key(KeyEvent::new(KeyCode::Left,KeyModifiers::CONTROL));
    assert_eq!(app.command_submissions.len(),1,"local keymap routing cannot bypass an on-screen row's fence");
    assert_eq!(app.pending_controls.len(),1);
    assert!(!app.keymap_dispatch,"dispatch provenance never leaks past its call");
}

#[tokio::test]
async fn audit5_binding_backed_prefix_menu_choices_remain_on_screen_controls() {
    let mut app=super::activation_tests::app(40,false);
    app.ws.commands.insert("fixture.resize".into(),json!({"available":true}));
    app.ws.entries.insert("binding/resize".into(),json!({"key":"C-Left","scope":"prefix",
        "command":"fixture.resize","label":"Resize","args":{"dir":"left"},"repeat":true}));
    for _ in 0..2 {
        app.on_key(KeyEvent::new(KeyCode::Char('g'),KeyModifiers::CONTROL));
        let at=app.prefix_items().iter().position(|row|row.binding["command"]=="fixture.resize").unwrap();
        let Some(Overlay::Prefix {sel})=app.overlay.as_mut() else {panic!("prefix menu")};
        *sel=at;
        app.on_key(KeyEvent::new(KeyCode::Enter,KeyModifiers::NONE));
    }
    assert_eq!(app.command_submissions.len(),1,"same pending menu choice is still a control");
    assert_eq!(app.pending_controls.len(),1);
}
