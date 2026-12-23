//! Shared tiny-pane wording, recovery action and actually visible narrow footer.
use super::*;
const HEADLINE:&str="Pane too small — zoom to use";
fn setup()->App {
    let (mut app,_)=tests::app();
    app.ws.entries.insert("layout/main".into(),json!({"presentation":"stack","id":"s","title":"Helpers","tabs":[{"id":"a","title":"Agent","size":{"cells":3},"node":{"view":"p"}}]}));
    app.ws.entries.insert("view/p".into(),json!({"kind":"panel","adaptive":{"below_rows":18,"below_cols":72},"items":[{"id":"draft","type":"composer","text":"Exact target","prefill":"retained draft","command":"send","pin":"bottom","autofocus":true}]}));
    // Fill the normal status bar: the refusal headline must not be pushed offscreen.
    app.ws.entries.insert("menu/status".into(),json!({"items":[{"label":"ordinary status segment that consumes the footer","command":"client.palette"}]}));
    app
}
fn paint(app:&mut App)->Buffer {
    let mut terminal=ratatui::Terminal::new(ratatui::backend::TestBackend::new(50,12)).unwrap();
    terminal.draw(|f|app.draw(f)).unwrap();terminal.backend().buffer().clone()
}
fn line(buf:&Buffer,y:u16)->String {(0..buf.area.width).map(|x|buf[(x,y)].symbol()).collect()}
#[tokio::test]
async fn framed_two_row_body_keeps_tiny_zoom_reachable_with_conversation() {
    for width in [40,80] {for height in [4,3] {
        let mut app=setup();
        app.ws.entries.insert("layout/main".into(),json!({"split":"v","sizes":[{"cells":height},1],"children":[{"view":"p"},{"view":"other"}]}));
        app.ws.entries.insert("view/other".into(),json!({"kind":"panel","title":"Companion","items":[{"type":"text","text":"Other pane"}]}));
        app.ws.entries.insert("view/p".into(),json!({"kind":"panel","title":"Agent","title_right":"● running","adaptive":{"below_rows":18,"below_cols":72,"tail_group":"agent-output","tail_rows":10},"follow":true,"items":[
            {"id":"reply","type":"text","text":"I checked the draft. I have not changed the setup.","wrap":true,"fold":1,"expanded":true,"group":"agent-output"},
            {"id":"tests","text":"Tests unavailable","short":"Tests unavail.","display_hint":"status","style":"warn","command":"testing.show"},
            {"id":"queue","text":"Queue · 3","pin":"bottom","children":[{"text":"Queued message"}]},
            {"id":"draft","type":"composer","text":"Message","command":"send","pin":"bottom","autofocus":true,"prefill":"retained draft"},
            {"type":"text","text":"Metadata","pin":"bottom","compact":"omit"}]}));
        let mut terminal=ratatui::Terminal::new(ratatui::backend::TestBackend::new(width,12)).unwrap();
        terminal.draw(|f|app.draw(f)).unwrap();let key=app.leaves[0].clone();
        let zoom=app.hit.panels[&key].zooms.first().copied().or_else(||app.hit.title_actions.iter().find(|(_,v,a)|v==&key&&a["command"]=="client.zoom").map(|(r,_,_)|*r));
        let all=(0..12).map(|y|line(terminal.backend().buffer(),y)).collect::<Vec<_>>().join("\n");
        let zoom=zoom.unwrap_or_else(||panic!("Zoom must remain painted/clickable at {width}x{height}: {all}"));
        assert!(all.contains("Zoom"),"{all}");
        assert_eq!(app.pstate[&key].composers["draft"].editor.string(),"retained draft");
        tests::panel_mouse(&mut app,MouseEventKind::Down(MouseButton::Left),zoom.x,zoom.y);
        tests::panel_mouse(&mut app,MouseEventKind::Up(MouseButton::Left),zoom.x,zoom.y);
        assert_eq!(app.zoomed.as_deref(),Some(key.as_str()));assert!(app.command_submissions.is_empty());
        assert_eq!(app.pstate[&key].composers["draft"].editor.string(),"retained draft");
    }}
}

#[tokio::test]
async fn framed_two_row_recovery_details_remain_clickable_below_status_title() {
    let mut app=setup();
    app.ws.entries.insert("layout/main".into(),json!({"split":"v","sizes":[{"cells":4},1],"children":[{"view":"p"},{"view":"other"}]}));
    app.ws.entries.insert("view/other".into(),json!({"kind":"panel","items":[]}));
    let composer=app.ws.entries["view/p"]["items"][0].clone();
    app.ws.entries.insert("view/p".into(),json!({"kind":"panel","title_right":"● running","adaptive":{"below_rows":18,"below_cols":72},"items":[
        {"type":"text","text":"Conversation must not displace recovery.","wrap":true},
        {"text":"Tests unavailable","short":"Tests unavail.","display_hint":"status","command":"testing.show"},
        {"text":"Queue · 3","pin":"bottom"},composer]}));
    let paint40=|app:&mut App|{let mut terminal=ratatui::Terminal::new(ratatui::backend::TestBackend::new(40,12)).unwrap();terminal.draw(|f|app.draw(f)).unwrap();terminal.backend().buffer().clone()};
    let buf=paint40(&mut app);let key=app.leaves[0].clone();let rect=app.hit.panels[&key].tiny_details[0];
    assert!(line(&buf,1).contains(HEADLINE));assert!(line(&buf,2).contains("[Zoom] [Details]"));
    let ctx=app.ctx_leaf(0);assert!(app.panel_click(&key,&key,Position::new(rect.x,rect.y),MouseButton::Left,ctx));
    assert!(matches!(app.overlay,Some(Overlay::Popup{..})));let buf=paint40(&mut app);
    assert!((0..12).any(|y|line(&buf,y).contains("More room needed")));
    app.on_key(KeyEvent::new(KeyCode::Esc,KeyModifiers::NONE));assert!(app.overlay.is_none());
    assert_eq!(app.pstate[&key].composers["draft"].editor.string(),"retained draft");assert!(app.command_submissions.is_empty());
}

#[tokio::test]
async fn tiny_refused_key_enter_and_paste_paint_the_same_warn_headline_at_50_columns() {
    for (action,safe) in [("key",false),("enter",false),("paste",false),("key",true),("enter",true),("paste",true)] {
        let mut app=setup();app.ws.safe_mode=safe;let buf=paint(&mut app);
        let headline_row=(0..11).find(|y|line(&buf,*y).contains(HEADLINE)).expect("body headline");
        let headline_x=(0..50).find(|x|buf[(*x,headline_row)].symbol()=="P").unwrap();
        assert_eq!(buf[(headline_x,headline_row)].fg,Palette::default().warn);
        let key=app.leaves[0].clone();
        match action {
            "key"=>app.on_key(KeyEvent::new(KeyCode::Char('x'),KeyModifiers::NONE)),
            "enter"=>app.on_key(KeyEvent::new(KeyCode::Enter,KeyModifiers::NONE)),
            _=>{assert!(app.paste_text("not retained"));}
        }
        assert_eq!(app.message,HEADLINE,"{action}");
        let buf=paint(&mut app);let footer=line(&buf,11);
        assert!(footer.contains(HEADLINE),"{action}: {footer}");
        assert_eq!(footer.contains("SAFE MODE"),safe,"recovery mode stays visible: {footer}");
        let x=(0..50).find(|x|buf[(*x,11)].symbol()=="P").unwrap();
        assert_eq!(buf[(x,11)].fg,Palette::default().warn);
        assert_eq!(app.pstate[&key].composers["draft"].editor.string(),"retained draft");
        assert!(app.command_submissions.is_empty());
    }
}
#[tokio::test]
async fn tiny_details_title_and_stack_fallback_keep_draft_and_recovery() {
    for stacked in [false,true] {
        let mut app=setup();
        if !stacked { app.ws.entries.insert("layout/main".into(),json!({"split":"v","sizes":[{"cells":6},1],"children":[{"view":"p"},{"view":"other"}]}));
            app.ws.entries.insert("view/other".into(),json!({"kind":"panel","items":[]})); }
        let buf=paint(&mut app);let key=app.leaves[0].clone();
        if !stacked {
            assert!(line(&buf,0).contains("[Zoom] [Details]"),"{}",line(&buf,0));
            let rect=app.hit.title_actions.iter().find(|(_,_,a)|a["args"]["action"]=="size_details").unwrap().0;
            tests::panel_mouse(&mut app,MouseEventKind::Down(MouseButton::Left),rect.x,rect.y);
        } else {
            assert!((0..5).any(|y|line(&buf,y).contains("Agent")),"Stack child title is unchanged");
            let rect=app.hit.panels[&key].tiny_details[0];
            let ctx=app.ctx_leaf(0);assert!(app.panel_click(&key,&key,Position::new(rect.x,rect.y),MouseButton::Left,ctx));
        }
        assert!(matches!(app.overlay,Some(Overlay::Popup{..})));
        let buf=paint(&mut app);let all=(0..12).map(|y|line(&buf,y)).collect::<Vec<_>>().join("\n");
        for text in ["More room needed","Your draft is kept.","Choose Zoom to continue.","Or make this pane taller.","Esc close"] {assert!(all.contains(text),"{text}: {all}");}
        app.on_key(KeyEvent::new(KeyCode::Esc,KeyModifiers::NONE));assert!(app.overlay.is_none());
        assert_eq!(app.pstate[&key].composers["draft"].editor.string(),"retained draft");assert!(app.command_submissions.is_empty());
    }
}

#[tokio::test]
async fn tiny_history_command_keeps_the_draft_and_cursor_without_sending() {
    let mut app=setup(); paint(&mut app);
    let key=app.leaves[0].clone();
    let c=app.pstate.get_mut(&key).unwrap().composers.get_mut("draft").unwrap();
    c.record_submission("old submission");
    let cursor=c.editor.cursor;
    app.composer_command(&json!({"panel":key,"row":"draft","action":"previous"}),&json!({}));
    assert_eq!(app.pstate[&key].composers["draft"].editor.string(),"retained draft");
    assert_eq!(app.pstate[&key].composers["draft"].editor.cursor,cursor);
    assert!(app.command_submissions.is_empty());
}
#[tokio::test]
async fn tiny_zoom_recovery_hit_targets_the_clicked_unfocused_pane() {
    // These are body widths, not pane widths; also retain the new 1/2-cell edge cases.
    for width in [1u16,2,3,4,5,6,24] {
        let mut app=setup();
        let tiny=app.ws.entries["layout/main"].clone();
        app.ws.entries.insert("layout/main".into(),json!({"split":"h","sizes":[1,{"cells":width+2}],"children":[{"view":"other"},tiny]}));
        app.ws.entries.insert("view/other".into(),json!({"kind":"panel","items":[{"text":"Focused other pane"}]}));
        let buf=paint(&mut app);
        app.focus=0;
        let focused=app.leaves[0].clone();
        let clicked=app.leaves[1].clone();
        let zoom=app.hit.panels[&clicked].zooms[0];
        assert_eq!(zoom.width,width.min(6));
        let label=if width>=6{"[Zoom]"}else{"Zoom"};
        let expected:String=label.chars().take(width as usize).collect();
        let painted:String=(zoom.x..zoom.right()).map(|x|buf[(x,zoom.y)].symbol()).collect();
        assert!(painted.starts_with(&expected),"width={width}: {painted:?}");
        assert_eq!(buf[(zoom.x,zoom.y)].fg,Palette::default().control);
        let ctx=app.ctx_leaf(1);
        // Exercise the location-based recovery handler without relying on a mouse
        // dispatcher's focus side effect (the command itself must target the hit).
        assert!(app.panel_click(&clicked,&clicked,Position::new(zoom.x,zoom.y),MouseButton::Left,ctx));
        assert_ne!(clicked,focused);
        assert_eq!(app.zoomed.as_deref(),Some(clicked.as_str()));
        assert_eq!(app.pstate[&clicked].composers["draft"].editor.string(),"retained draft");
        assert!(app.command_submissions.is_empty());
    }
}

#[tokio::test]
async fn tiny_second_row_zoom_is_visible_and_uses_public_zoom_without_submitting() {
    let mut app=setup();let buf=paint(&mut app);let key=app.leaves[0].clone();
    let (x,y)=(0..11).find_map(|y|line(&buf,y).find("Zoom").map(|x|(x as u16,y))).expect("visible Zoom action");
    let headline_row=(0..11).find(|y|line(&buf,*y).contains(HEADLINE)).unwrap();
    assert_eq!(y,headline_row+1,"Zoom occupies the second row");
    assert_eq!(buf[(x,y)].fg,Palette::default().control);
    tests::panel_mouse(&mut app,MouseEventKind::Down(MouseButton::Left),x,y);
    tests::panel_mouse(&mut app,MouseEventKind::Up(MouseButton::Left),x,y);
    assert_eq!(app.zoomed.as_deref(),Some(key.as_str()));
    assert_eq!(app.pstate[&key].composers["draft"].editor.string(),"retained draft");
    assert!(app.command_submissions.is_empty());
}
