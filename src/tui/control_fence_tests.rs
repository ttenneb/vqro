//! Actual drawn controls against the inert sink Peer; no agent/backend effects.
use super::*;

fn draw(app: &mut App, width: u16) {
    let mut term = ratatui::Terminal::new(ratatui::backend::TestBackend::new(width,24)).unwrap();
    term.draw(|frame| app.draw(frame)).unwrap();
}
fn click(app: &mut App, at: Position) {
    for kind in [MouseEventKind::Down(MouseButton::Left),MouseEventKind::Up(MouseButton::Left)] {
        app.on_mouse(MouseEvent {kind,column:at.x,row:at.y,modifiers:KeyModifiers::NONE});
    }
}
fn press(app: &mut App, kind: KeyEventKind) {
    app.on_key(KeyEvent {kind,..KeyEvent::new(KeyCode::Enter,KeyModifiers::NONE)});
}
fn fixture(width: u16, surface: &str) -> (App, Position) {
    let (mut app,_) = super::tests::app();
    let command=json!({"text":"Go","command":"fixture.count"});
    let mut panel=json!({"kind":"panel","title":"Controls","items":[]});
    panel["items"] = match surface {
        "chip" => json!([{"id":"go","type":"chips","text":"Actions","chips":[command]}]),
        "inline" => json!([{"id":"go","text":"Host","actions":[command]}]),
        "cell" => {panel["columns"]=json!([{"width":20}]);json!([{"id":"go","text":"Host","columns":["Go"],"column_actions":[command]}])},
        "composer" => json!([{"id":"go","type":"composer","text":"Draft","prefill":"kept draft","command":"fixture.count"}]),
        "title" => {panel["title_actions"]=json!([command]);json!([{"text":"Host"}])},
        "tabbar"|"status" => json!([{"text":"Host"}]),
        _ => json!([{"id":"go","text":"Go","command":"fixture.count"},{"id":"other","text":"Other","command":"fixture.count"}]),
    };
    let mut entries=json!({
        "workspace/active":{"value":{"layout":"main"}},
        "layout/main":{"value":{"tabs":[{"title":"Controls","node":{"view":"controls"}}],"active":0}},
        "view/controls":{"value":panel}
    });
    if matches!(surface,"tabbar"|"status") {
        entries["menu/go"]=json!({"value":{"where":surface,"label":"Go","command":"fixture.count"}});
    }
    app.load(&json!({"epoch":"control-fence","seq":1,"entries":entries,
        "commands":[{"name":"fixture.count","available":true}]}));
    if surface=="popup" {app.open_popup("controls".into(),72,json!({}),None);}
    draw(&mut app,width);
    let key=if surface=="popup" {"@popup"} else {"controls"};
    let rect=match surface {
        "tabbar"|"status" => app.hit.buttons.iter().find(|(_,item,_)|item.command=="fixture.count").expect("drawn contributed control").0,
        "title" => app.hit.title_actions.iter().find(|(_,_,action)|action["command"]=="fixture.count").expect("drawn title control").0,
        "chip" => app.hit.panels[key].chips[0].0,
        "composer" => app.hit.panels[key].chips.iter().find(|(_,_,chip)|*chip==1).expect("drawn Send control").0,
        "inline" => app.hit.panels[key].actions[0].0,
        "cell" => app.hit.panels[key].column_actions[0].0,
        _ => app.hit.panels[key].rows[0].0,
    };
    assert!(rect.width>0 && rect.height>0,"surface={surface} width={width}");
    (app,Position::new(rect.x,rect.y))
}

fn assert_drawn_control(surface: &str) {
    for width in [80,40] {
            for second in ["click","enter","repeat"] {
                let (mut app,at)=fixture(width,surface);
                click(&mut app,at);
                assert_eq!(app.command_submissions.len(),1,"initial control: {surface} width={width}");
                match second {"click"=>click(&mut app,at),"enter"=>press(&mut app,KeyEventKind::Press),_=>press(&mut app,KeyEventKind::Repeat)};
                assert_eq!(app.command_submissions.len(),1,"pending {surface} second={second} width={width}");
                if surface=="composer" {
                    assert_eq!(app.pstate["controls"].composers["go"].editor.string(),"kept draft");
                }
                // Tab/status/title/inline/cell controls have no implicit Enter focus. Their Enter checks
                // assert no fall-through; double-click above proves their actual activation path.
            }
    }
}
macro_rules! control_case { ($name:ident,$surface:literal) => {
    #[tokio::test] async fn $name() { assert_drawn_control($surface); }
}; }
control_case!(audit5_popup_pending,"popup");
control_case!(audit5_tabbar_pending,"tabbar");
control_case!(audit5_status_pending,"status");
control_case!(audit5_chip_pending,"chip");
control_case!(audit5_title_pending,"title");
control_case!(audit5_row_pending,"row");
control_case!(audit5_inline_pending,"inline");
control_case!(audit5_cell_pending,"cell");
control_case!(audit5_composer_pending,"composer");

#[tokio::test]
async fn audit5_popup_rows_are_independent_even_for_identical_commands_and_args() {
    for width in [80,40] {
        let (mut app,_)=fixture(width,"popup");
        press(&mut app,KeyEventKind::Press);
        app.on_key(KeyEvent::new(KeyCode::Down,KeyModifiers::NONE));
        press(&mut app,KeyEventKind::Press);
        assert_eq!(app.command_submissions.len(),2,"different row controls are independent at width={width}");
        press(&mut app,KeyEventKind::Press);
        assert_eq!(app.command_submissions.len(),2,"only the same pending row is refused");
    }
}

fn complete(app:&mut App,request:u64,surface:&str,result:crate::rpc::RpcResult) {
    let composer=if surface=="composer" {
        let c=&app.pstate["controls"].composers["go"];
        Some(ComposerSend {key:"controls".into(),row:"go".into(),text:"kept draft".into(),send_id:c.send_id,detail_for:None,queued:false})
    } else {None};
    let reply=Msg::CommandReply {connection:app.connection,name:"fixture.count".into(),ctx:app.command_submissions[0].1["context"].clone(),composer,resize:None,result};
    app.on_msg(Msg::ControlCommandReply {command:request,reply:Box::new(reply)});
}
#[tokio::test]
async fn audit5_own_reply_reenables_every_control_at_80_and_40() {
    for width in [80,40] {for surface in ["popup","tabbar","status","chip","title","row","inline","cell","composer"] {
        eprintln!("own-reply matrix: width={width} surface={surface}");
        let (mut app,at)=fixture(width,surface);click(&mut app,at);
        let request=app.next_control_command;
        assert_eq!(app.pending_controls.len(),1);
        complete(&mut app,request,surface,Ok(json!({})));
        assert!(app.pending_controls.is_empty(),"{surface} reply owns its entry");
        if surface=="composer" {
            assert_eq!(app.pstate["controls"].composers["go"].editor.string(),"");
            app.pstate.get_mut("controls").unwrap().composers.get_mut("go").unwrap().insert("kept draft");
        }
        // A later deliberate click, not text's separate double-click selection gesture.
        app.input_clock=app.input_clock.map(|now|now+std::time::Duration::from_secs(1));
        draw(&mut app,width);click(&mut app,at);
        assert_eq!(app.command_submissions.len(),2,"own reply reenables {surface} width={width}");
        let a=&app.command_submissions[0].1["context"]["action_id"];
        let b=&app.command_submissions[1].1["context"]["action_id"];
        assert_ne!(a,b,"later activation is a new action");
    }}
}
#[tokio::test]
async fn audit5_reconnect_clears_every_control_without_replay_at_80_and_40() {
    for width in [80,40] {for surface in ["popup","tabbar","status","chip","title","row","inline","cell","composer"] {
        eprintln!("reconnect matrix: width={width} surface={surface}");
        let (mut app,at)=fixture(width,surface);click(&mut app,at);
        super::activation_tests::reconnect(&mut app);
        assert!(app.pending_controls.is_empty(),"reconnect releases {surface} width={width}");
        assert_eq!(app.command_submissions.len(),1,"reconnect never resends {surface}");
        assert!(app.message.contains("replies lost"));
        if surface=="composer" {
            assert!(!app.pstate["controls"].composers["go"].read_only());
            assert_eq!(app.pstate["controls"].composers["go"].editor.string(),"kept draft");
        }
    }}
}
#[tokio::test]
async fn audit5_reply_only_releases_its_control_and_timeout_never_rearms_it() {
    let (mut app,_)=fixture(40,"popup");press(&mut app,KeyEventKind::Press);let first=app.next_control_command;
    app.on_key(KeyEvent::new(KeyCode::Down,KeyModifiers::NONE));press(&mut app,KeyEventKind::Press);let second=app.next_control_command;
    complete(&mut app,first,"popup",Ok(json!({})));
    assert!(!app.pending_controls.contains_key(&first) && app.pending_controls.contains_key(&second));
    press(&mut app,KeyEventKind::Press);assert_eq!(app.command_submissions.len(),2,"another control's reply cannot release this one");
    complete(&mut app,second,"popup",Err(crate::rpc::RpcError::new("timeout","reply lost")));
    press(&mut app,KeyEventKind::Press);assert_eq!(app.command_submissions.len(),2,"timeout never re-mints or replays");
    app.on_key(KeyEvent::new(KeyCode::Up,KeyModifiers::NONE));press(&mut app,KeyEventKind::Press);
    assert_eq!(app.command_submissions.len(),3,"acknowledged independent control remains usable");
}
#[tokio::test]
async fn audit5_composer_read_only_is_owned_by_the_control_fence_not_sending_metadata() {
    let (mut app,at)=fixture(40,"composer");click(&mut app,at);let request=app.next_control_command;
    {
        let c=app.pstate.get_mut("controls").unwrap().composers.get_mut("go").unwrap();
        assert!(c.read_only());c.sending=None;
        assert_eq!(c.insert("new edit"),Outcome::Refused);
        assert_eq!(c.key("Up"),Outcome::Refused);
        assert!(c.edit_text("replacement").is_err());
    }
    app.composer_command(&json!({"panel":"controls","action":"send"}),&json!({}));
    assert_eq!(app.command_submissions.len(),1,"metadata removal cannot bypass the fence");
    complete(&mut app,request,"composer",Err(crate::rpc::RpcError::new("timeout","reply lost")));
    assert!(app.pstate["controls"].composers["go"].read_only(),"timeout cannot release the editor lease");
    assert_eq!(app.command_submissions.len(),1);
    super::activation_tests::reconnect(&mut app);
    assert!(!app.pstate["controls"].composers["go"].read_only());
    assert_eq!(app.pstate["controls"].composers["go"].editor.string(),"kept draft");
}
#[tokio::test]
async fn audit5_identical_status_declarations_are_independent_controls() {
    for width in [80,40] {
        let (mut app,_)=fixture(width,"status");
        app.ws.entries.insert("menu/go2".into(),app.ws.entries["menu/go"].clone());draw(&mut app,width);
        let controls=app.hit.buttons.iter().filter(|(_,item,_)|item.command=="fixture.count").map(|(rect,_,_)|Position::new(rect.x,rect.y)).collect::<Vec<_>>();
        assert_eq!(controls.len(),2);
        click(&mut app,controls[0]);click(&mut app,controls[1]);click(&mut app,controls[0]);
        assert_eq!(app.command_submissions.len(),2,"declaration IDs, not shared command/args, own controls at {width}");
    }
}

#[tokio::test]
async fn audit5_status40_keeps_recovery_badge_drawn_and_clickable_with_contributions() {
    for pending in [false,true] {
        let (mut app,at)=fixture(40,"status");
        let buffer=super::activation_tests::draw(&mut app,40);
        let y=app.hit.status.y;
        let line=(0..40).map(|x|buffer[(x,y)].symbol()).collect::<String>();
        assert!(line.starts_with(" vqro ▾ ") && line.contains("Go"),"pending={pending}: {line:?}");
        let badge=app.hit.badge;
        assert!(badge.width>0 && badge.right()<=40 && badge.y==y);
        if pending {click(&mut app,at);}
        let submitted=app.command_submissions.len();
        click(&mut app,Position::new(badge.x+2,badge.y));
        assert!(matches!(app.overlay,Some(Overlay::Prefix {..})),"badge reaches built-in recovery, pending={pending}");
        assert_eq!(app.command_submissions.len(),submitted,"recovery is local even during another control's pending invocation");
    }
}
#[tokio::test]
async fn audit5_status40_without_contributions_preserves_exact_compact_footer_bytes() {
    let (mut app,_)=fixture(40,"row");
    assert!(app.menu_items("status",&json!({})).is_empty());
    let buffer=super::activation_tests::draw(&mut app,40);
    let y=app.hit.status.y;
    let actual=(0..40).map(|x|buffer[(x,y)].symbol()).collect::<String>();
    // Exact ad2 compact branch: the eight-cell recovery badge, Ctrl-g menu, then untouched spaces.
    let before=format!("{:<40}"," vqro ▾ Ctrl-g menu");
    assert_eq!(actual.as_bytes(),before.as_bytes(),"no-contribution compact line must remain byte-identical");
}
