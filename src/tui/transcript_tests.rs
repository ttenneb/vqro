//! Source fixtures for the generic passive transcript, never a native terminal/agent.
use super::*;
use base64::Engine;

fn fixture() -> Value {
    serde_json::from_str::<Value>(include_str!("../../tests/fixtures/client/terminal-transcript.json")).unwrap()["panel"].clone()
}
fn draw(app: &mut App, width: u16) -> Buffer {
    let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(width, 24)).unwrap();
    terminal.draw(|frame| app.draw(frame)).unwrap();
    terminal.backend().buffer().clone()
}
fn text(buffer: &Buffer) -> String {
    (0..buffer.area.height).map(|y| (0..buffer.area.width).map(|x| buffer[(x,y)].symbol()).collect::<String>()).collect::<Vec<_>>().join("\n")
}
fn app(width: u16) -> App {
    let (mut app, _) = super::tests::app();
    let mut panel = fixture(); panel["kind"] = json!("panel");
    app.load(&json!({"epoch":"transcript-test","seq":1,"entries":{
        "workspace/active":{"value":{"layout":"main"}}, "layout/main":{"value":{"view":"background"}},
        "view/background":{"value":{"kind":"panel","items":[{"type":"text","text":"Background"}]}},
        "view/transcript":{"value":panel}, "view/other":{"value":{"kind":"panel","items":[{"text":"Other"}]}}
    }}));
    app.open_popup("transcript".into(), 72, json!({}), None);
    draw(&mut app, width);
    app
}
fn copied(app: &App) -> String {
    let encoded = app.copied.strip_prefix(b"\x1b]52;c;").unwrap().strip_suffix(b"\x07").unwrap();
    String::from_utf8(base64::engine::general_purpose::STANDARD.decode(encoded).unwrap()).unwrap()
}
fn context() -> Value { json!({"panel":"@popup","panel_view":"transcript","row":"captured-output","panel_pane":"list"}) }

#[tokio::test]
async fn readonly_popup_footer_reports_only_existing_reader_keys_at_80_and_40() {
    for width in [80,40] {
        let mut app=app(width);let frame=text(&draw(&mut app,width));
        assert!(frame.contains("↑↓ scroll"));assert!(!frame.contains("Enter select"));assert!(!frame.contains("/ filter"));
        let copied=app.copied.clone();let submitted=app.command_submissions.clone();
        app.on_key(KeyEvent::new(KeyCode::Enter,KeyModifiers::NONE));
        assert!(matches!(app.overlay,Some(Overlay::Popup {..})),"Enter does not pretend to select readonly output");
        assert_eq!(app.copied,copied);assert_eq!(app.command_submissions,submitted);
    }
}

#[test]
fn popup_footer_uses_declared_enter_mechanisms_not_display_names() {
    for (row,enter) in [
        (json!({"type":"text","text":"Read only","focusable":true}),false),
        (json!({"text":"Enter select","actions":[{"text":"Copy","command":"client.copy"}]}),false),
        (json!({"text":"Command","command":"fixture.choose"}),true),
        (json!({"text":"Disabled","command":"fixture.choose","disabled":true}),false),
        (json!({"type":"chips","chips":[{"text":"Copy","command":"client.copy"}]}),true),
        (json!({"text":"Tree","children":[{"type":"text","text":"Body"}]}),true),
        (json!({"type":"text","text":"Body\\nMore","fold":1}),true),
        (json!({"type":"header","focusable":false,"expanded":true,"text":"Structure","children":[{"type":"text","text":"Body"}]}),false),
    ] {
        let value=json!({"items":[row]});let state=panel::State::default();
        for width in [80,40] {assert_eq!(panel::popup_footer(&value,&state,width).contains("Enter select"),enter,"{value}");}
    }
    assert_eq!(panel::popup_footer(&json!({"items":[]}),&panel::State::default(),40)," Esc close ");
}

#[tokio::test]
async fn transcript_popup_wraps_colors_scrolls_end_back_and_esc_closes_at_80_and_40() {
    for width in [80,40] {
        let mut app = app(width);
        let buffer = draw(&mut app, width);
        let frame = text(&buffer);
        assert!(frame.contains("Copy command") && frame.contains("Copy output"));
        assert!(frame.contains("$ ./check-example"));
        let red_y = (0..buffer.area.height).find(|y| (0..width).map(|x|buffer[(x,*y)].symbol()).collect::<String>().contains("error: fixture")).unwrap();
        let red_line = (0..width).map(|x| buffer[(x,red_y)].symbol()).collect::<String>();
        let red_x = super::icons::width(&red_line[..red_line.find("error: fixture").unwrap()]);
        assert_eq!(buffer[(red_x,red_y)].fg, Palette::default().style(Some("error")).fg.unwrap());
        assert!(!app.quit && app.copied.is_empty());
        app.on_popup_key(KeyEvent::new(KeyCode::End, KeyModifiers::NONE));
        let end = text(&draw(&mut app, width));
        assert!(end.contains("END OF RECORDED OUTPUT"), "{width}: {end}");
        assert!(app.pstate["@popup"].top > 0);
        app.on_popup_key(KeyEvent::new(KeyCode::Home, KeyModifiers::NONE));
        assert!(text(&draw(&mut app, width)).contains("$ ./check-example"));
        app.run_command("client.panel", json!({"action":"end"}), context(), None);
        assert!(text(&draw(&mut app, width)).contains("END OF RECORDED OUTPUT"));
        app.run_command("client.panel", json!({"action":"first"}), context(), None);
        assert!(text(&draw(&mut app, width)).contains("$ ./check-example"));
        app.on_popup_key(KeyEvent::new(KeyCode::Esc, KeyModifiers::NONE));
        assert!(app.overlay.is_none());
    }
}

#[tokio::test]
async fn transcript_copy_buttons_and_keyboard_menu_copy_exact_scoped_plain_parts() {
    for width in [80,40] {
        let mut app = app(width);
        let row = fixture()["items"][0].clone();
        let parsed = crate::ui_model::transcript::Parsed::new(crate::ui_model::transcript::input(&row).unwrap());
        app.run_command("client.copy", json!({"part":"command"}), context(), None);
        assert_eq!(copied(&app), parsed.command.unwrap());
        app.run_command("client.copy", json!({"part":"output"}), context(), None);
        assert_eq!(copied(&app), parsed.output);
        assert!(!copied(&app).contains('\x1b'));
        app.copied.clear();
        let rect = app.hit.panels["@popup"].actions[0].0;
        app.panel_click("@popup", "transcript", Position{x:rect.x,y:rect.y}, MouseButton::Left, json!({}));
        assert_eq!(copied(&app), row["transcript"]["command"].as_str().unwrap());
        app.copied.clear();
        app.on_popup_key(KeyEvent::new(KeyCode::Char('m'), KeyModifiers::NONE));
        let Some(Overlay::Menu{items,ctx,..}) = app.overlay.take() else { panic!("copy menu missing") };
        assert_eq!(items.len(),2);
        app.restore_under();
        app.activate_item(items[1].clone(),ctx,None);
        assert!(copied(&app).ends_with("END OF RECORDED OUTPUT"));
        assert!(!app.quit);
    }
}

#[tokio::test]
async fn transcript_copy_refuses_replaced_popup_and_invalid_selectors_without_fallback() {
    let mut app = app(80);
    let ctx = context();
    for args in [json!({"part":"not-a-part"}),json!({"part":"output","text":"wrong literal"})] {
        app.run_command("client.copy",args,ctx.clone(),None);
        assert!(app.copied.is_empty());
    }
    app.open_popup("other".into(),40,json!({}),None);
    draw(&mut app,80);
    app.run_command("client.copy",json!({"part":"output"}),ctx,None);
    assert!(app.copied.is_empty());
    assert!(app.message.contains("unavailable"));
}

#[tokio::test]
async fn terminal_row_is_read_only_even_if_a_root_action_is_mistakenly_supplied() {
    let mut app = app(80);
    app.ws.entries.get_mut("view/transcript").unwrap()["items"][0]["command"] = json!("client.quit");
    app.invalidate_panel("transcript");
    draw(&mut app,80);
    app.on_popup_key(KeyEvent::new(KeyCode::Enter,KeyModifiers::NONE));
    assert!(!app.quit);
    let rows=panel::rows(&app.panel_value("transcript"),&panel::State::default());
    assert!(rows[0].item["command"].is_null());
    assert_eq!(rows[0].item["actions"][0]["args"],json!({"part":"command"}));
    let future=Arc::new(json!({"items":[{"id":"future","type":"future-widget","text":"Legacy caption","command":"client.quit"}]}));
    assert_eq!(panel::rows(&future,&panel::State::default())[0].item["command"],"client.quit","other unknown rows keep their existing contract");
}

/// Extend relay158's generic control regression with the new passive body, copy button and row menu.
#[tokio::test]
async fn terminal_clicks_keep_the_scrolled_reader_and_typing_at_80_and_40() {
    for width in [80,40] { for typing in [false,true] { for target in ["body","copy","menu"] {
        let (mut app, _) = super::tests::app();
        let items = |count| {
            let mut rows = (0..count).map(|i| json!({"id":format!("m{i}"),"type":"text","focusable":true,
                "text":format!("message {i:02}")})).collect::<Vec<_>>();
            rows.insert(20,json!({"id":"transcript","type":"terminal","text":"Saved output",
                "transcript":{"command":"echo fixture","shell":true,"output":"terminal output\nsecond line"}}));
            rows.push(json!({"id":"c","type":"composer","pin":"bottom","text":"Message","command":"fixture.send"}));
            rows
        };
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","follow":true,"items":items(60)}}}}));
        app.leaves=vec!["p".into()];
        let mut terminal=ratatui::Terminal::new(ratatui::backend::TestBackend::new(width,18)).unwrap();
        let mut paint=|app:&mut App| {
            terminal.draw(|f| { app.draw_view(f,"p",Rect::new(0,0,width,18),true,&Palette::default(),&Icons::new(None,false)); }).unwrap();
            text(terminal.backend().buffer())
        };
        paint(&mut app);
        if typing { app.pstate.get_mut("p").unwrap().editing=Some("c".into()); paint(&mut app); }
        let before=(0..80).find_map(|_| {
            app.panel_scroll("p","p",Position::new(3,4),true,json!({}));
            let frame=paint(&mut app);
            frame.lines().position(|line|line.contains("Copy command")).is_some_and(|y|(2..6).contains(&y))
                .then_some(frame)
        }).expect("terminal actions and body are in view");
        let top=app.pstate["p"].top;
        let first=|s:&str| s.lines().find_map(|line|line.find("message ").map(|at|line[at..at+10].to_string()));
        let pos=if target=="copy" {
            let rows=panel::rows(&app.panel_value("p"),&app.pstate["p"]);
            let index=rows.iter().position(|r|r.id=="transcript").unwrap();
            let rect=app.hit.panels["p"].actions.iter().find(|(_,row,action)|*row==index&&*action==0).unwrap().0;
            Position::new(rect.x,rect.y)
        } else {
            let y=before.lines().position(|line|line.contains("terminal output")).unwrap();
            Position::new(3,y as u16)
        };
        let button=if target=="menu" {MouseButton::Right}else{MouseButton::Left};
        app.panel_click("p","p",pos,button,json!({}));
        if target=="copy" {assert_eq!(copied(&app),"echo fixture");}
        if target=="menu" {assert!(matches!(app.overlay,Some(Overlay::Menu{..}))); app.overlay=None;}
        let after=paint(&mut app);
        let case=format!("{target} typing={typing} width={width}");
        assert!(app.pstate["p"].manual_scroll,"{case}");
        assert_eq!(app.pstate["p"].top,top,"{case}");
        assert_eq!(first(&after),first(&before),"{case}");
        assert_eq!(app.pstate["p"].editing.as_deref(),typing.then_some("c"),"{case}");
        app.on_event_record(&json!({"epoch":"e","seq":2,"type":"view.content","data":{"view":"p",
            "content":{"kind":"panel","follow":true,"items":items(64)}}}));
        assert_eq!(first(&paint(&mut app)),first(&before),"new output: {case}");
    } } }
}
