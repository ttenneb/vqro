//! Generic UI actions against an inert peer, not an agent/backend integration.
use super::*;

pub(super) fn draw(app: &mut App, width: u16) -> Buffer {
    let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(width, 24)).unwrap();
    terminal.draw(|frame| app.draw(frame)).unwrap();
    terminal.backend().buffer().clone()
}
pub(super) fn position(buffer: &Buffer, text: &str) -> Position {
    for y in 0..buffer.area.height {
        let line = (0..buffer.area.width).map(|x| buffer[(x,y)].symbol()).collect::<String>();
        if let Some(at) = line.find(text) {
            return Position::new(icons::width(&line[..at]) as u16, y);
        }
    }
    panic!("{text} must be visibly drawn");
}
pub(super) fn click(app: &mut App, at: Position) {
    for kind in [MouseEventKind::Down(MouseButton::Left), MouseEventKind::Up(MouseButton::Left)] {
        app.on_mouse(MouseEvent { kind, column: at.x, row: at.y, modifiers: KeyModifiers::NONE });
    }
}
pub(super) fn key(code: KeyCode, kind: KeyEventKind) -> KeyEvent {
    KeyEvent { kind, ..KeyEvent::new(code, KeyModifiers::NONE) }
}
pub(super) fn app(width: u16, popup: bool) -> App {
    let (mut app, _) = super::tests::app();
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
    draw(&mut app,width);
    app
}
fn reply(app: &App, result: crate::rpc::RpcResult) -> Msg {
    Msg::CommandReply { connection:app.connection, name:"fixture.count".into(),
        ctx:json!({"panel":"@popup","panel_view":"choices"}), composer:None, resize:None, result }
}

#[tokio::test]
async fn six_counting_paths_submit_once_at_80_and_40() {
    for width in [80,40] {
        for scenario in 0..6 {
            let mut app=app(width,scenario<4);
            if scenario==4 {
                app.open_over(Overlay::Menu { items:vec![Item::from_entry(&json!({"label":"Pick Luna","command":"fixture.count"}))],
                    ctx:json!({}),sel:0,at:Position::new(2,2),query:String::new(),mouse:false,title:None,description:None });
            }
            let buffer=draw(&mut app,width);
            match scenario {
                0 => click(&mut app,position(&buffer,"Luna")),
                1 => app.on_key(key(KeyCode::Enter,KeyEventKind::Press)),
                2 => {
                    app.on_key(key(KeyCode::Enter,KeyEventKind::Press));
                    app.on_key(key(KeyCode::Enter,KeyEventKind::Repeat));
                }
                3 => {
                    click(&mut app,position(&buffer,"Luna"));
                    app.on_key(key(KeyCode::Enter,KeyEventKind::Press));
                }
                4 => click(&mut app,position(&buffer,"Pick Luna")),
                5 => click(&mut app,position(&buffer,"Count chip")),
                _ => unreachable!(),
            }
            assert_eq!(app.command_submissions.len(),1,"width={width} scenario={scenario}");
        }
    }
}

#[tokio::test]
async fn repeats_navigate_but_never_activate_rows_options_or_chips() {
    for width in [80,40] {
        let mut app=app(width,true);
        app.on_key(key(KeyCode::Down,KeyEventKind::Repeat));
        assert_eq!(app.pstate["@popup"].sel,1,"repeat still navigates");
        app.on_key(key(KeyCode::Enter,KeyEventKind::Repeat));
        app.on_key(key(KeyCode::Char(' '),KeyEventKind::Repeat));
        app.on_key(key(KeyCode::Enter,KeyEventKind::Release));
        assert!(app.command_submissions.is_empty());
        app.on_key(key(KeyCode::Enter,KeyEventKind::Press));
        assert_eq!(app.command_submissions.len(),1);
        assert_eq!(app.command_submissions[0].1["choice"],"other");

        app.set_overlay(None);
        app.popup_command=None;
        draw(&mut app,width);
        app.on_key(key(KeyCode::Enter,KeyEventKind::Repeat));
        app.on_key(key(KeyCode::Char(' '),KeyEventKind::Repeat));
        assert_eq!(app.command_submissions.len(),1,"a repeat never presses the background chip");
        app.open_over(Overlay::Menu {items:vec![Item::from_entry(&json!({"label":"A","command":"fixture.count"})),
            Item::from_entry(&json!({"label":"B","command":"fixture.count"}))],ctx:json!({}),sel:0,
            at:Position::default(),query:String::new(),mouse:false,title:None,description:None});
        app.on_key(key(KeyCode::Down,KeyEventKind::Repeat));
        assert_eq!(app.overlay_sel().map(|sel| *sel),Some(1));
        app.on_key(key(KeyCode::Enter,KeyEventKind::Repeat));
        assert_eq!(app.command_submissions.len(),1,"menu Repeat is navigation only");
        app.set_overlay(Some(Overlay::Prefix {sel:0}));
        assert!(app.repeated_activation(&key(KeyCode::Char('a'),KeyEventKind::Repeat)),"prefix shortcuts also require Press");
        assert!(!app.repeated_activation(&key(KeyCode::Down,KeyEventKind::Repeat)),"prefix navigation still repeats");
    }
}

#[tokio::test]
async fn popup_title_context_and_body_share_one_fence() {
    let mut app=app(40,true);
    app.title_action("choices",&json!({"text":"Run","command":"fixture.count"}),json!({}),None);
    app.on_key(key(KeyCode::Enter,KeyEventKind::Press));
    assert_eq!(app.command_submissions.len(),1,"a title button and Enter cannot invoke two choices in one popup");
    app.open_over(Overlay::Menu {items:vec![],ctx:json!({}),sel:0,at:Position::default(),query:String::new(),
        mouse:false,title:None,description:None});
    assert!(matches!(app.overlay,Some(Overlay::Popup {..})),"another choice cannot replace a pending popup");
}

#[tokio::test]
async fn a_reply_waiting_for_its_replacement_view_keeps_the_old_choice_consumed() {
    let mut app=app(40,true);
    app.on_key(key(KeyCode::Enter,KeyEventKind::Press));
    let command=app.next_popup_command;
    let update=reply(&app,Ok(json!({"client":{"popup":{"view":"later"}}})));
    app.on_msg(Msg::PopupCommandReply {command,reply:Box::new(update)});
    assert!(app.pending_popup.is_some() && app.popup_command.is_some());
    app.on_key(key(KeyCode::Enter,KeyEventKind::Press));
    assert_eq!(app.command_submissions.len(),1);
    app.ws.entries.insert("view/later".into(),json!({"kind":"panel","items":[{"text":"Later"}]}));
    app.settle_pending_popup();
    assert!(matches!(&app.overlay,Some(Overlay::Popup {view,..}) if view=="later"));
    assert!(app.popup_command.is_none());
}

#[tokio::test]
async fn acknowledged_popup_update_allows_a_deliberate_later_action() {
    let mut app=app(80,true);
    app.on_key(key(KeyCode::Enter,KeyEventKind::Press));
    let first=app.next_popup_command;
    let update=reply(&app,Ok(json!({"client":{"popup":{"view":"choices","width":72}}})));
    app.on_msg(Msg::PopupCommandReply {command:first,reply:Box::new(update)});
    assert!(app.popup_command.is_none() && matches!(app.overlay,Some(Overlay::Popup {..})));
    draw(&mut app,80);
    app.on_key(key(KeyCode::Enter,KeyEventKind::Press));
    assert_eq!(app.command_submissions.len(),2);
    assert_ne!(app.next_popup_command,first);
}

#[tokio::test]
async fn popup_reply_releases_only_its_own_occurrence_and_timeout_never_replays() {
    let mut app=app(80,true);
    app.on_key(key(KeyCode::Enter,KeyEventKind::Press));
    let first=app.next_popup_command;
    let timeout=reply(&app,Err(crate::rpc::RpcError::new("timeout","counting reply unconfirmed")));
    app.on_msg(Msg::PopupCommandReply { command:first,reply:Box::new(timeout) });
    assert!(app.popup_command.is_some());
    app.on_key(key(KeyCode::Enter,KeyEventKind::Press));
    assert_eq!(app.command_submissions.len(),1,"unknown effects never authorize a fresh send");
    app.on_key(key(KeyCode::Esc,KeyEventKind::Press));
    assert!(app.overlay.is_none(),"recovery/closing is never blocked");
    app.open_popup("choices".into(),72,json!({}),None);
    draw(&mut app,80);
    app.on_key(key(KeyCode::Enter,KeyEventKind::Press));
    let second=app.next_popup_command;
    assert_ne!(first,second,"an explicitly reopened popup is a deliberate new action");
    let late=reply(&app,Ok(json!({"client":{"close":true}})));
    app.on_msg(Msg::PopupCommandReply {command:first,reply:Box::new(late)});
    assert!(matches!(app.overlay,Some(Overlay::Popup {..})),"old close hint never touches the new popup");
    assert!(app.popup_command.is_some());
    let done=reply(&app,Ok(json!({"client":{"close":true}})));
    app.on_msg(Msg::PopupCommandReply {command:second,reply:Box::new(done)});
    assert!(app.overlay.is_none() && app.popup_command.is_none());
    assert_eq!(app.command_submissions.len(),2);
}

#[tokio::test]
async fn repeated_spaces_still_edit_a_draft_without_submitting() {
    let (mut app,_)=super::tests::app();
    app.load(&json!({"epoch":"typing-repeat","seq":1,"entries":{
        "workspace/active":{"value":{"layout":"main"}},"layout/main":{"value":{"view":"draft"}},
        "view/draft":{"value":{"kind":"panel","items":[
            {"type":"composer","id":"c","text":"Draft","command":"fixture.count"}]}}
    }}));
    draw(&mut app,80);
    app.on_key(key(KeyCode::Enter,KeyEventKind::Press));
    assert_eq!(app.pstate["draft"].editing.as_deref(),Some("c"));
    app.on_key(key(KeyCode::Char('x'),KeyEventKind::Press));
    app.on_key(key(KeyCode::Char(' '),KeyEventKind::Repeat));
    assert_eq!(app.pstate["draft"].composers["c"].editor.string(),"x ");
    app.on_key(key(KeyCode::Enter,KeyEventKind::Repeat));
    assert!(app.command_submissions.is_empty());
}

#[tokio::test]
async fn old_connection_reply_cannot_clear_the_popup_fence() {
    let mut app=app(40,true);
    app.on_key(key(KeyCode::Enter,KeyEventKind::Press));
    let command=app.next_popup_command;
    let old=reply(&app,Ok(json!({"client":{"close":true}})));
    app.disconnected();
    app.connected=true;
    app.on_msg(Msg::PopupCommandReply {command,reply:Box::new(old)});
    assert!(app.popup_command.is_some());
    assert!(matches!(app.overlay,Some(Overlay::Popup {..})));
    app.on_key(key(KeyCode::Enter,KeyEventKind::Press));
    assert_eq!(app.command_submissions.len(),1,"reconnect never resends an unknown choice");
}
