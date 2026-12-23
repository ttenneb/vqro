//! Captured resizing shares one latest-point pipeline and one guarded preview lifetime.
use super::*;

fn cases() -> Vec<(&'static str, Value)> {
    let split = json!({"split":"h","sizes":[{"cells":20},1],"children":[{"view":"a"},{"view":"b"}]});
    let tab = |view: &str| json!({"tabs":[{"title":view,"node":{"view":view}}],"active":0});
    let mut grouped = split.clone();
    grouped["children"] = json!([tab("a"),tab("b")]);
    let mut sidebar = split.clone();
    sidebar["children"][1] = tab("b");
    sidebar["resize"] = json!({"command":"example.resize"});
    vec![("pane", split), ("tab", grouped),
        ("sidebar", sidebar), ("collection", mixed())]
}

fn pointer(kind: MouseEventKind, column: u16, row: u16) -> Event {
    Event::Mouse(MouseEvent { kind, column, row, modifiers:KeyModifiers::NONE })
}
fn start(app: &mut App, collection: bool) -> (u16, u16) {
    let (x,y) = if collection {
        let handle = app.hit.stacks[0].entries[0].handle;
        (handle.x, handle.y)
    } else {
        let first = app.hit.dividers[0].children[0];
        (first.right()-1, first.y+2)
    };
    app.on_event(pointer(MouseEventKind::Down(MouseButton::Left), x, y));
    assert!(app.drag.is_some() || app.stack_drag.is_some());
    (x,y)
}
fn extent(app: &App, collection: bool) -> u16 {
    if collection { app.hit.stacks[0].entries[0].body_rows }
    else { app.hit.dividers[0].children[0].width }
}

#[test]
fn latest_resize_packet_preserves_release_key_and_modifier_boundaries() {
    let drag = |x| pointer(MouseEventKind::Drag(MouseButton::Left),x,3);
    for boundary in [pointer(MouseEventKind::Up(MouseButton::Left),40,3),
        Event::Key(KeyEvent::new(KeyCode::Esc,KeyModifiers::NONE)),
        Event::Mouse(MouseEvent { kind:MouseEventKind::Drag(MouseButton::Left),column:40,row:3,modifiers:KeyModifiers::SHIFT })] {
        let (tx,mut keys) = mpsc::unbounded_channel();
        for x in 1..40 { tx.send(drag(x)).unwrap(); }
        tx.send(boundary.clone()).unwrap();
        tx.send(drag(99)).unwrap();
        let mut pending = None;
        assert_eq!(resize_drag_latest(drag(0),&mut keys,&mut pending),drag(39));
        assert_eq!(pending,Some(boundary));
        assert_eq!(keys.try_recv().unwrap(),drag(99));
    }
}

#[tokio::test]
async fn four_kinds_batch_motion_budget_frames_and_submit_one_durable_release() {
    for (kind,root) in cases() {
        let collection = kind=="collection";
        let mut app = setup(root.clone());
        let (a,b) = tokio::io::duplex(1<<16);
        let (ar,aw) = tokio::io::split(a); let (br,bw) = tokio::io::split(b);
        let (peer,_) = Peer::spawn(ar,aw); let (server,mut incoming) = Peer::spawn(br,bw);
        let (tx,mut replies) = mpsc::unbounded_channel();
        app.peer=peer;app.tx=tx;
        app.ws.commands.insert("example.resize".into(),json!({"available":true}));
        paint(&mut app,80,30);
        let original = extent(&app,collection);
        let (x,y) = start(&mut app,collection);
        let at = std::time::Instant::now();
        let mut budget = frame_budget::FrameBudget::new();budget.drawn(at);
        for ms in 1..16 {
            assert!(!budget.ready(true, !(app.drag.is_some()||app.stack_drag.is_some()),
                at+std::time::Duration::from_millis(ms)),"{kind}: captured input cannot bypass the frame budget");
        }
        let motion = |n:u16| pointer(MouseEventKind::Drag(MouseButton::Left),
            x+if collection {0}else{n/10}, y+if collection {n/10}else{0});
        let (tx,mut keys) = mpsc::unbounded_channel();
        for n in 2..=40 { tx.send(motion(n)).unwrap(); }
        tx.send(pointer(MouseEventKind::Up(MouseButton::Left),x+if collection{0}else{4},y+if collection{4}else{0})).unwrap();
        let mut pending=None;
        let latest=resize_drag_latest(motion(1),&mut keys,&mut pending);
        assert_eq!(latest,motion(40));
        assert!(app.on_event(latest));
        assert!(keys.is_empty(),"{kind}: all 40 motion packets became one dispatched event; release is pending");
        paint(&mut app,80,30);
        let wanted=extent(&app,collection);
        assert_eq!(wanted,original+4,"{kind}");
        assert!(incoming.try_recv().is_err(),"{kind}: zero requests during motion");
        app.on_event(pending.take().unwrap());
        let request=tokio::time::timeout(std::time::Duration::from_secs(2),incoming.recv()).await.unwrap().unwrap();
        let Incoming::Request{id,method,params}=request else{panic!("release request")};
        let committed=if kind=="sidebar" {
            assert_eq!(method,"command.invoke");
            let mut committed=root.clone();
            committed["sizes"]=params["args"]["sizes"].clone();committed
        } else {
            assert_eq!(method,"workspace.apply");assert_eq!(params["durability"],"durable");
            assert_eq!(params["ops"].as_array().unwrap().len(),1);
            params["ops"][0]["value"].clone()
        };
        for _ in 0..3 {
            paint(&mut app,80,30);
            assert_eq!(extent(&app,collection),wanted,"{kind}: preview survives a delayed release reply");
            assert!(incoming.try_recv().is_err(),"{kind}: exactly one release request");
            tokio::task::yield_now().await;
        }
        app.on_event_record(&json!({"epoch":"e","seq":1,"type":"entries","data":{"txn":1,
            "changes":[{"key":"layout/main","value":committed,"version":8}]}}));
        server.respond(id,Ok(json!({"txn":1,"changes":[{"key":"layout/main","version":8}]})));
        let reply=tokio::time::timeout(std::time::Duration::from_secs(2),replies.recv()).await.unwrap().unwrap();
        app.on_msg(reply);
        paint(&mut app,80,30);
        assert_eq!(extent(&app,collection),wanted,"{kind}: saved geometry replaces preview");
        assert!(app.overrides.is_empty()&&app.collection_overrides.is_empty());
        assert!(incoming.try_recv().is_err());
    }
}

#[tokio::test]
async fn content_selection_and_size_are_fresh_on_the_next_drag_frame() {
    for (kind,root) in cases() {
        let mut app=setup(root.clone());
        let view=views_of(&root).last().unwrap().to_string();
        app.ws.entries.insert(format!("view/{view}"),json!({"kind":"panel","items":[{"id":"old","type":"text","text":"OLD-CONTENT"}]}));
        paint(&mut app,80,30);
        let key=app.leaves.last().unwrap().clone();
        let before=app.pstate[&key].prepared.clone().unwrap();
        let old_width=app.hit.panels[&key].area.width;
        start(&mut app,kind=="collection");
        app.on_event_record(&json!({"epoch":"e","seq":1,"type":"view.content","data":{"view":view,"content":{
            "kind":"panel","items":[{"id":"new0","type":"text","text":"NEW-CONTENT-0","focusable":true},
            {"id":"new1","type":"text","text":"NEW-CONTENT-1","focusable":true}]}}}));
        app.pstate.get_mut(&key).unwrap().sel=1;
        let screen=paint(&mut app,96,32);
        let text=screen.content.iter().map(|c|c.symbol()).collect::<String>();
        assert!(text.contains("NEW-CONTENT-1"),"{kind}: new published content is visible on the NEXT frame");
        assert!(!text.contains("OLD-CONTENT"),"{kind}: never reuse a stale content projection");
        assert!(!Arc::ptr_eq(&before,app.pstate[&key].prepared.as_ref().unwrap()));
        assert_eq!(app.pstate[&key].sel,1);
        assert!(app.hit.panels[&key].area.width>old_width,"{kind}: size is read fresh, not cached paint geometry");
        assert!(app.drag.is_some()||app.stack_drag.is_some(),"fixture must still be dragging");
    }
}

#[tokio::test]
async fn collection_raw_and_delegated_refusal_or_noop_restore_saved_geometry() {
    for delegated in [false,true] {
        for refused in [false,true] {
            let mut root=mixed();
            if delegated { root["resize"]=json!({"command":"example.resize"}); }
            let mut app=setup(root);
            let (a,b)=tokio::io::duplex(8192);
            let (ar,aw)=tokio::io::split(a);let (br,bw)=tokio::io::split(b);
            let (peer,_)=Peer::spawn(ar,aw);let (server,mut incoming)=Peer::spawn(br,bw);
            let (tx,mut replies)=mpsc::unbounded_channel();app.peer=peer;app.tx=tx;
            paint(&mut app,80,30);start(&mut app,true);
            app.stack_drag.as_mut().unwrap().rows=8;
            app.on_event(pointer(MouseEventKind::Up(MouseButton::Left),0,0));
            let request=tokio::time::timeout(std::time::Duration::from_secs(2),incoming.recv()).await.unwrap().unwrap();
            let Incoming::Request{id,method,params}=request else{panic!("release request")};
            assert_eq!(method,if delegated{"command.invoke"}else{"workspace.apply"});
            if !delegated { assert_eq!(params["durability"],"durable"); }
            paint(&mut app,80,30);assert_eq!(extent(&app,true),8);
            server.respond(id,if refused {Err(crate::rpc::RpcError::new("refused","fixture refused\ntry again"))}
                else {Ok(json!({"changes":[]}))});
            let reply=tokio::time::timeout(std::time::Duration::from_secs(2),replies.recv()).await.unwrap().unwrap();
            app.on_msg(reply);paint(&mut app,80,30);
            assert_eq!(extent(&app,true),4);
            assert!(app.collection_overrides.is_empty());
            assert!(incoming.try_recv().is_err());
            if refused {assert!(app.message.contains("fixture refused"));assert!(!app.message.contains('\n'));}
        }
    }
}

#[tokio::test]
async fn collection_source_version_change_refuses_release_without_a_save() {
    let mut app=setup(mixed());paint(&mut app,80,30);start(&mut app,true);
    app.stack_drag.as_mut().unwrap().rows=8;
    app.on_event_record(&json!({"epoch":"e","seq":1,"type":"entries","data":{"changes":[
        {"key":"layout/main","value":mixed(),"version":8}]}}));
    app.on_event(pointer(MouseEventKind::Up(MouseButton::Left),0,0));
    assert!(app.collection_overrides.is_empty());
    assert!(app.command_submissions.is_empty());
    assert!(app.message.contains("Layout changed"));
}

#[tokio::test]
async fn generic_preview_guards_reject_late_generations_windows_and_connections() {
    let mut app=setup(mixed());paint(&mut app,80,30);
    let stack=app.hit.stacks[0].key.clone();let entry="a".to_string();
    app.begin_resize();
    let preview=ResizePreview{generation:app.resize_generation,layout:"main".into(),
        target:ResizeTarget::Collection(stack.clone(),entry.clone()),await_layout:false};
    app.collection_overrides.insert((stack.clone(),entry.clone()),8);
    app.begin_resize();app.collection_overrides.insert((stack.clone(),entry.clone()),10);
    app.finish_resize_preview(&preview);
    assert_eq!(app.collection_overrides[&(stack.clone(),entry.clone())],10);
    let current=ResizePreview{generation:app.resize_generation,layout:"other".into(),
        target:preview.target.clone(),await_layout:false};
    app.finish_resize_preview(&current);
    assert_eq!(app.collection_overrides[&(stack.clone(),entry.clone())],10);
    let connection=app.connection.wrapping_sub(1);
    let current=ResizePreview{generation:app.resize_generation,layout:"main".into(),
        target:preview.target.clone(),await_layout:false};
    app.on_msg(Msg::CommandReply{connection,name:"resize".into(),ctx:Value::Null,composer:None,resize:Some(current),result:Ok(json!({}))});
    assert_eq!(app.collection_overrides[&(stack,entry)],10);
    app.disconnected();assert!(app.collection_overrides.is_empty());
}
