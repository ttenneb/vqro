//! relay-119: a child owns its pane menu and local history never sizes its input.
use super::*;

fn text(buffer: &Buffer) -> String {
    (0..buffer.area.height).map(|y| (0..buffer.area.width)
        .map(|x| buffer[(x,y)].symbol()).collect::<String>()).collect::<Vec<_>>().join("\n")
}

fn menu_app(expanded: bool, node: Value) -> App {
    let mut app = setup(json!({"presentation":"stack","id":"helpers","title":"Helpers","tabs":[
        {"id":"a","title":"Target","expanded":expanded,"size":{"cells":12},"node":node}]}));
    app.ws.entries.insert("view/p".into(),json!({"kind":"panel","resource":"r","menu_context":{"agent_queued":true},"items":[{"text":"body"}]}));
    app.ws.resources.insert("r".into(),json!({"kind":"agent","state":"live"}));
    for command in ["fixture.first","fixture.restart","fixture.queue","fixture.child","fixture.only"] {
        app.ws.commands.insert(command.into(),json!({"name":command,"available":true}));
    }
    for (key, value) in [
        ("pane-first",json!({"where":"pane","order":10,"label":"Pane first","command":"fixture.first"})),
        ("zoom",json!({"where":"pane","order":15,"label":"Zoom","command":"client.zoom","when":{"zoomed":false}})),
        ("restart",json!({"where":"pane","order":20,"label":"Restart agent…","command":"fixture.restart","args":{"target":"p"},"when":{"resource":"r","live":true}})),
        ("queue",json!({"where":"pane","order":30,"label":"Clear queue","command":"fixture.queue","when":{"menu.agent_queued":true}})),
        ("child",json!({"where":"stack_child","order":10,"label":"Child action","command":"fixture.child"})),
        ("child-only",json!({"where":"stack_child","order":11,"label":"Child only","command":"fixture.only"})),
        ("duplicate",json!({"where":"pane","order":40,"label":"Child action","command":"fixture.child"})),
    ] { app.ws.entries.insert(format!("menu/{key}"),value); }
    app
}

#[tokio::test]
async fn relay119_leaf_child_menu_keeps_pane_order_flags_and_exact_execution_context() {
    for expanded in [false,true] { for gesture in ["mouse","menu","shift-f10","command"] {
        let mut app=menu_app(expanded,json!({"view":"p"}));
        paint(&mut app,100,30);
        if gesture=="mouse" {
            tests::panel_mouse(&mut app,MouseEventKind::Down(MouseButton::Right),6,1);
        } else {
            tests::panel_mouse(&mut app,MouseEventKind::Down(MouseButton::Left),6,1);
            if gesture=="command" {
                let ctx=app.ctx_leaf(0);app.run_command("client.menu",json!({}),ctx,None);
            } else {
                app.on_key(KeyEvent::new(if gesture=="menu" {KeyCode::Menu} else {KeyCode::F(10)},
                    if gesture=="menu" {KeyModifiers::NONE} else {KeyModifiers::SHIFT}));
            }
        }
        let Some(Overlay::Menu {items,ctx,..})=&app.overlay else {panic!("{expanded}/{gesture}: menu")};
        let labels:Vec<_>=items.iter().map(|item|item.label.as_str()).collect();
        assert_eq!(&labels[..labels.len().min(5)], ["Pane first","Zoom","Restart agent…","Clear queue","Child action"],"{expanded}/{gesture}: {labels:?}");
        assert_eq!(items.iter().filter(|item|item.command=="client.zoom").count(),1,"pane Zoom and child Zoom are the same action");
        assert!(items.iter().any(|item|item.command=="fixture.only"),"child block follows pane block: {gesture}");
        assert!(items.iter().any(|item|item.command=="client.stack"&&item.args["action"]=="choose"));
        assert_eq!(labels.iter().filter(|label|**label=="Restart agent…").count(),1);
        assert_eq!(labels.iter().filter(|label|**label=="Child action").count(),1,"dedupe across pane/child blocks");
        assert_eq!(ctx["layout"],"main");assert_eq!(ctx["layout_version"],7);assert_eq!(ctx["path"],json!([0]));
        assert_eq!(ctx["view"],"p");assert_eq!(ctx["resource"],"r");assert_eq!(ctx["menu.agent_queued"],true);
        assert_eq!(ctx["stack_path"],json!([]));assert_eq!(ctx["stack_id"],"helpers");assert_eq!(ctx["stack_entry_id"],"a");
        assert_eq!(ctx["occurrence"]["view"],"p");assert_eq!(ctx["occurrence"]["entries"],selector("helpers","a","p")["entries"]);
        let action=items.iter().find(|item|item.command=="fixture.restart").unwrap().clone();let context=ctx.clone();
        app.overlay=None;app.activate_item(action,context,None);
        let (name,args)=app.command_submissions.last().expect("pane action invoked");
        assert_eq!(name,"fixture.restart");assert_eq!(args["target"],"p");
        assert_eq!(args["context"]["view"],"p");assert_eq!(args["context"]["path"],json!([0]));
        assert_eq!(args["context"]["occurrence"]["entries"],selector("helpers","a","p")["entries"]);
        assert!(app.zoomed.is_none(),"opening/invoking a pane menu never zooms");
    }}
}

#[tokio::test]
async fn relay119_structural_child_menu_does_not_guess_a_pane() {
    for node in [json!({"split":"h","children":[{"view":"p"}]}),json!({"tabs":[{"title":"One","node":{"view":"p"}}],"active":0})] {
        let mut app=menu_app(true,node);paint(&mut app,100,30);
        tests::panel_mouse(&mut app,MouseEventKind::Down(MouseButton::Right),6,1);
        let Some(Overlay::Menu {items,ctx,..})=&app.overlay else {panic!("menu")};
        assert!(!items.iter().any(|item|item.command=="fixture.first"||item.command=="fixture.restart"));
        assert_eq!(ctx["occurrence"],Value::Null);assert!(ctx.get("view").is_none());
        assert!(items.iter().any(|item|item.command=="fixture.child"));
    }
}

#[tokio::test]
async fn relay119_fixed_child_history_scroll_keeps_input_across_partial_and_hidden_notices() {
    for style in ["warn","error"] {
        let mut app=setup(json!({"presentation":"stack","id":"helpers","title":"Helpers","tabs":[
            {"id":"a","title":"Target","size":{"cells":32},"node":{"view":"p"}}]}));
        app.ws.entries.insert("view/p".into(),json!({"kind":"panel","follow":true,"items":[
            {"id":"before","text":"Old history notice","style":style},
            {"id":"reply","type":"message","text":"Reply","body":(0..100).map(|i|format!("Transcript line {i}")).collect::<Vec<_>>().join("\n")},
            {"id":"after","text":"Notice 1\nNotice 2\nNotice 3\nNotice 4\nNotice 5","style":style,"wrap":true},
            {"id":"draft","type":"composer","text":"Message","pin":"bottom","essential":true,"autofocus":true,"command":"fixture.send","send_button":false}
        ]}));
        let initial=paint(&mut app,120,48);let key=app.leaves[0].clone();
        let logical=app.hit.viewports[&key].logical;
        assert!(text(&initial).contains("Message"));assert!(app.hit.viewports[&key].fits);
        for step in 0..36 {
            tests::panel_mouse(&mut app,MouseEventKind::ScrollUp,12,10);
            let frame=paint(&mut app,120,48);
            assert_eq!(app.hit.viewports[&key].logical,logical,"scroll never changes child size");
            assert!(app.hit.viewports[&key].fits,"{style} scroll step{step}: {}",text(&frame));
            assert!(!text(&frame).contains(panel::PANE_TOO_SMALL),"{style} scroll step{step}: {}",text(&frame));
            assert!(!app.hit.panels[&key].composers.is_empty(),"editable input stays painted");
        }
        let latest=app.hit.panels[&key].latest.expect("history exposes its latest jump");
        tests::panel_mouse(&mut app,MouseEventKind::Down(MouseButton::Left),latest.x,latest.y);
        let back=paint(&mut app,120,48);assert!(app.hit.panels[&key].latest.is_none());
        assert!(!text(&back).contains(panel::PANE_TOO_SMALL));assert!(app.hit.viewports[&key].fits);
        tests::panel_mouse(&mut app,MouseEventKind::ScrollUp,12,10);paint(&mut app,120,48);
        app.on_key(KeyEvent::new(KeyCode::Char('x'),KeyModifiers::NONE));
        assert_eq!(app.pstate[&key].composers["draft"].editor.string(),"x","local typing while history is scrolled");
        assert!(app.command_submissions.is_empty(),"typing and scrolling never submit");
    }
}

#[tokio::test]
async fn relay119_body_pane_menu_never_uses_a_previously_focused_sibling_title() {
    let mut app=setup(json!({"presentation":"stack","id":"helpers","title":"Helpers","tabs":[
        {"id":"a","title":"First","size":{"cells":8},"node":{"view":"p"}},
        {"id":"b","title":"Second","size":{"cells":8},"node":{"view":"q"}}]}));
    app.ws.entries.insert("binding/pane-menu".into(),json!({"key":"mouse.right","where":"pane","command":"client.menu"}));
    for (view,resource) in [("p","r1"),("q","r2")] {
        app.ws.entries.insert(format!("view/{view}"),json!({"kind":"panel","resource":resource,"items":[]}));
        app.ws.resources.insert(resource.into(),json!({"kind":"agent","state":"live"}));
    }
    app.ws.commands.insert("fixture.restart".into(),json!({"name":"fixture.restart","available":true}));
    app.ws.entries.insert("menu/restart".into(),json!({"where":"pane","label":"Restart agent…","command":"fixture.restart"}));
    paint(&mut app,100,30);
    let first=app.hit.stacks[0].entries[0].title;let second=app.hit.stacks[0].entries[1].title;
    tests::panel_mouse(&mut app,MouseEventKind::Down(MouseButton::Left),first.x+6,first.y);
    assert!(app.stack_title.is_some());
    tests::panel_mouse(&mut app,MouseEventKind::Down(MouseButton::Right),second.x+6,second.y+2);
    let Some(Overlay::Menu {items,ctx,..})=&app.overlay else {panic!("pane menu")};
    assert_eq!(ctx["view"],"q","the body under the pointer owns the menu");
    assert_eq!(ctx["resource"],"r2");assert_eq!(ctx["stack_entry_id"],"b");
    let action=items.iter().find(|item|item.command=="fixture.restart").unwrap().clone();let ctx=ctx.clone();
    app.overlay=None;app.activate_item(action,ctx,None);
    let (_,args)=app.command_submissions.last().unwrap();
    assert_eq!(args["context"]["view"],"q");assert_eq!(args["context"]["resource"],"r2");
}
