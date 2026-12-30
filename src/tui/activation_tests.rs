//! Generic UI actions against an inert peer, not an agent/backend integration.
use super::*;

pub(super) fn draw(app: &mut App, width: u16) -> Buffer {
    let mut terminal=ratatui::Terminal::new(ratatui::backend::TestBackend::new(width,24)).unwrap();
    terminal.draw(|frame|app.draw(frame)).unwrap();
    terminal.backend().buffer().clone()
}
pub(super) fn position(buffer:&Buffer,text:&str)->Position {
    for y in 0..buffer.area.height {
        let line=(0..buffer.area.width).map(|x|buffer[(x,y)].symbol()).collect::<String>();
        if let Some(at)=line.find(text) { return Position::new(icons::width(&line[..at]) as u16,y); }
    }
    panic!("{text} must be visibly drawn");
}
pub(super) fn click(app:&mut App,at:Position) {
    for kind in [MouseEventKind::Down(MouseButton::Left),MouseEventKind::Up(MouseButton::Left)] {
        app.on_mouse(MouseEvent {kind,column:at.x,row:at.y,modifiers:KeyModifiers::NONE});
    }
}
pub(super) fn key(code:KeyCode,kind:KeyEventKind)->KeyEvent { KeyEvent {kind,..KeyEvent::new(code,KeyModifiers::NONE)} }
pub(super) fn app(width:u16,popup:bool)->App {
    let (mut app,_)=super::tests::app();
    app.load(&json!({"epoch":"activation","seq":1,"entries":{
        "workspace/active":{"value":{"layout":"main"}},
        "layout/main":{"value":{"view":"background"}},
        "view/background":{"value":{"kind":"panel","items":[
            {"type":"chips","text":"Actions","chips":[{"text":"Count chip","command":"fixture.count"}]}]}},
        "view/choices":{"value":{"kind":"panel","title":"Choices","requires":["menu"],"items":[
            {"id":"luna","text":"Luna","command":"fixture.count","args":{"choice":"luna"}},
            {"id":"other","text":"Other","command":"fixture.count","args":{"choice":"other"}}]}}
    }}));
    if popup { app.open_popup("choices".into(),72,json!({}),None); }
    draw(&mut app,width);app
}
fn reply(app:&App,result:crate::rpc::RpcResult)->Msg {
    Msg::CommandReply {connection:app.connection,name:"fixture.count".into(),ctx:json!({"panel":"@popup","panel_view":"choices"}),composer:None,resize:None,result}
}
pub(super) fn reconnect(app:&mut App) {
    let entries=app.ws.entries.iter().map(|(key,value)|(key.clone(),json!({"value":value}))).collect::<serde_json::Map<_,_>>();
    let commands=app.ws.commands.values().cloned().collect::<Vec<_>>();
    let snapshot=json!({"epoch":app.ws.epoch,"seq":app.ws.seq,"entries":entries,"commands":commands});
    app.disconnected();
    let peer=app.peer.clone();app.reconnected(peer,&snapshot);
}

#[tokio::test]
async fn six_counting_paths_submit_once_at_80_and_40() {
    for width in [80,40] {for scenario in 0..6 {
        let mut app=app(width,scenario<4);
        if scenario==4 {app.open_over(Overlay::Menu {items:vec![Item::from_entry(&json!({"label":"Pick Luna","command":"fixture.count"}))],ctx:json!({}),sel:0,at:Position::new(2,2),query:String::new(),mouse:false,title:None,description:None});}
        let buffer=draw(&mut app,width);
        match scenario {
            0=>click(&mut app,position(&buffer,"Luna")),
            1=>app.on_key(key(KeyCode::Enter,KeyEventKind::Press)),
            2=>{app.on_key(key(KeyCode::Enter,KeyEventKind::Press));app.on_key(key(KeyCode::Enter,KeyEventKind::Repeat));},
            3=>{click(&mut app,position(&buffer,"Luna"));app.on_key(key(KeyCode::Enter,KeyEventKind::Press));},
            4=>click(&mut app,position(&buffer,"Pick Luna")),
            5=>click(&mut app,position(&buffer,"Count chip")),_=>unreachable!(),
        }
        assert_eq!(app.command_submissions.len(),1,"width={width} scenario={scenario}");
    }}
}
#[tokio::test]
async fn repeats_navigate_but_never_activate_rows_options_or_chips() {
    for width in [80,40] {
        let mut app=app(width,true);
        app.on_key(key(KeyCode::Down,KeyEventKind::Repeat));assert_eq!(app.pstate["@popup"].sel,1,"repeat still navigates");
        for (code,kind) in [(KeyCode::Enter,KeyEventKind::Repeat),(KeyCode::Char(' '),KeyEventKind::Repeat),(KeyCode::Enter,KeyEventKind::Release)] {app.on_key(key(code,kind));}
        assert!(app.command_submissions.is_empty());
        app.on_key(key(KeyCode::Enter,KeyEventKind::Press));assert_eq!(app.command_submissions.len(),1);
        assert_eq!(app.command_submissions[0].1["choice"],"other");
        app.set_overlay(None);app.pending_controls.clear();draw(&mut app,width);
        app.on_key(key(KeyCode::Enter,KeyEventKind::Repeat));app.on_key(key(KeyCode::Char(' '),KeyEventKind::Repeat));
        assert_eq!(app.command_submissions.len(),1,"a repeat never presses the background chip");
        app.open_over(Overlay::Menu {items:vec![Item::from_entry(&json!({"label":"A","command":"fixture.count"})),Item::from_entry(&json!({"label":"B","command":"fixture.count"}))],ctx:json!({}),sel:0,at:Position::default(),query:String::new(),mouse:false,title:None,description:None});
        app.on_key(key(KeyCode::Down,KeyEventKind::Repeat));assert_eq!(app.overlay_sel().map(|sel|*sel),Some(1));
        app.on_key(key(KeyCode::Enter,KeyEventKind::Repeat));assert_eq!(app.command_submissions.len(),1,"menu Repeat is navigation only");
        app.set_overlay(Some(Overlay::Prefix {sel:0}));
        assert!(app.repeated_activation(&key(KeyCode::Char('a'),KeyEventKind::Repeat)),"prefix shortcuts also require Press");
        assert!(!app.repeated_activation(&key(KeyCode::Down,KeyEventKind::Repeat)),"prefix navigation still repeats");
    }
}
#[tokio::test]
async fn popup_title_and_body_have_independent_controls_and_local_menus_still_work() {
    let mut app=app(40,true);
    app.title_action("choices",&json!({"text":"Run","command":"fixture.count"}),json!({}),None);
    app.on_key(key(KeyCode::Enter,KeyEventKind::Press));
    assert_eq!(app.command_submissions.len(),2,"different controls are independent");
    app.on_key(key(KeyCode::Enter,KeyEventKind::Press));assert_eq!(app.command_submissions.len(),2,"same row stays fenced");
    app.open_over(Overlay::Menu {items:vec![],ctx:json!({}),sel:0,at:Position::default(),query:String::new(),mouse:false,title:None,description:None});
    assert!(matches!(app.overlay,Some(Overlay::Menu {..})),"local menus are never fenced");
}
#[tokio::test]
async fn a_reply_releases_its_control_even_when_replacement_view_arrives_later() {
    let mut app=app(40,true);app.on_key(key(KeyCode::Enter,KeyEventKind::Press));
    let command=app.next_control_command;
    let update=reply(&app,Ok(json!({"client":{"popup":{"view":"later"}}})));
    app.on_msg(Msg::ControlCommandReply {command,reply:Box::new(update)});
    assert!(app.pending_popup.is_some() && !app.pending_controls.contains_key(&command));
    app.on_key(key(KeyCode::Enter,KeyEventKind::Press));assert_eq!(app.command_submissions.len(),2,"an observed reply allows a later deliberate action");
    let next=app.next_control_command;
    app.ws.entries.insert("view/later".into(),json!({"kind":"panel","items":[{"text":"Later"}]}));app.settle_pending_popup();
    assert!(matches!(&app.overlay,Some(Overlay::Popup {view,..}) if view=="later"));
    assert!(app.pending_controls.contains_key(&next),"navigation never releases another request");
}
#[tokio::test]
async fn acknowledged_popup_update_allows_a_deliberate_later_action() {
    let mut app=app(80,true);app.on_key(key(KeyCode::Enter,KeyEventKind::Press));let first=app.next_control_command;
    let update=reply(&app,Ok(json!({"client":{"popup":{"view":"choices","width":72}}})));
    app.on_msg(Msg::ControlCommandReply {command:first,reply:Box::new(update)});
    assert!(app.pending_controls.is_empty() && matches!(app.overlay,Some(Overlay::Popup {..})));
    draw(&mut app,80);app.on_key(key(KeyCode::Enter,KeyEventKind::Press));assert_eq!(app.command_submissions.len(),2);
    assert_ne!(app.next_control_command,first);
}
#[tokio::test]
async fn popup_reply_releases_only_its_own_occurrence_and_timeout_never_replays() {
    let mut app=app(80,true);app.on_key(key(KeyCode::Enter,KeyEventKind::Press));let first=app.next_control_command;
    let timeout=reply(&app,Err(crate::rpc::RpcError::new("timeout","counting reply unconfirmed")));
    app.on_msg(Msg::ControlCommandReply {command:first,reply:Box::new(timeout)});assert!(app.pending_controls.contains_key(&first));
    app.on_key(key(KeyCode::Enter,KeyEventKind::Press));assert_eq!(app.command_submissions.len(),1,"unknown effects never authorize a fresh send");
    app.on_key(key(KeyCode::Esc,KeyEventKind::Press));assert!(app.overlay.is_none(),"recovery/closing is never blocked");
    app.open_popup("choices".into(),72,json!({}),None);draw(&mut app,80);app.on_key(key(KeyCode::Enter,KeyEventKind::Press));let second=app.next_control_command;
    assert_ne!(first,second,"an explicitly reopened popup is a deliberate new action");
    let late=reply(&app,Ok(json!({"client":{"close":true}})));app.on_msg(Msg::ControlCommandReply {command:first,reply:Box::new(late)});
    assert!(matches!(app.overlay,Some(Overlay::Popup {..})),"old close hint never touches the new popup");assert!(app.pending_controls.contains_key(&second));
    let done=reply(&app,Ok(json!({"client":{"close":true}})));app.on_msg(Msg::ControlCommandReply {command:second,reply:Box::new(done)});
    assert!(app.overlay.is_none() && app.pending_controls.is_empty());assert_eq!(app.command_submissions.len(),2);
}
#[tokio::test]
async fn repeated_spaces_still_edit_a_draft_without_submitting() {
    let (mut app,_)=super::tests::app();app.load(&json!({"epoch":"typing-repeat","seq":1,"entries":{
        "workspace/active":{"value":{"layout":"main"}},"layout/main":{"value":{"view":"draft"}},
        "view/draft":{"value":{"kind":"panel","items":[{"type":"composer","id":"c","text":"Draft","command":"fixture.count"}]}}
    }}));
    draw(&mut app,80);app.on_key(key(KeyCode::Enter,KeyEventKind::Press));assert_eq!(app.pstate["draft"].editing.as_deref(),Some("c"));
    app.on_key(key(KeyCode::Char('x'),KeyEventKind::Press));app.on_key(key(KeyCode::Char(' '),KeyEventKind::Repeat));
    assert_eq!(app.pstate["draft"].composers["c"].editor.string(),"x ");app.on_key(key(KeyCode::Enter,KeyEventKind::Repeat));assert!(app.command_submissions.is_empty());
}
#[tokio::test]
async fn old_connection_reply_cannot_clear_a_reconnected_controls_new_fence() {
    let mut app=app(40,true);app.on_key(key(KeyCode::Enter,KeyEventKind::Press));let command=app.next_control_command;
    let old=reply(&app,Ok(json!({"client":{"close":true}})));reconnect(&mut app);
    assert!(app.pending_controls.is_empty());assert_eq!(app.command_submissions.len(),1,"reconnect never resends");assert!(app.message.contains("replies lost"));
    draw(&mut app,40);app.on_key(key(KeyCode::Enter,KeyEventKind::Press));let next=app.next_control_command;
    app.on_msg(Msg::ControlCommandReply {command,reply:Box::new(old)});
    assert!(app.pending_controls.contains_key(&next));assert!(matches!(app.overlay,Some(Overlay::Popup {..})));
    assert_eq!(app.command_submissions.len(),2,"only the new deliberate activation submitted");
}
