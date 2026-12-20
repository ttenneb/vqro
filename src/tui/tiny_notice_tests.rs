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
async fn tiny_refused_key_enter_and_paste_paint_the_same_warn_headline_at_50_columns() {
    for action in ["key","enter","paste"] {
        let mut app=setup();let buf=paint(&mut app);
        let headline_row=(0..11).find(|y|line(&buf,*y).contains(HEADLINE)).expect("body headline");
        assert_eq!(buf[(0,headline_row)].fg,Palette::default().warn);
        let key=app.leaves[0].clone();
        match action {
            "key"=>app.on_key(KeyEvent::new(KeyCode::Char('x'),KeyModifiers::NONE)),
            "enter"=>app.on_key(KeyEvent::new(KeyCode::Enter,KeyModifiers::NONE)),
            _=>{assert!(app.paste_text("not retained"));}
        }
        assert_eq!(app.message,HEADLINE,"{action}");
        let buf=paint(&mut app);let footer=line(&buf,11);
        assert!(footer.contains(HEADLINE),"{action}: {footer}");
        let x=(0..50).find(|x|buf[(*x,11)].symbol()=="P").unwrap();
        assert_eq!(buf[(x,11)].fg,Palette::default().warn);
        assert_eq!(app.pstate[&key].composers["draft"].editor.string(),"retained draft");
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
