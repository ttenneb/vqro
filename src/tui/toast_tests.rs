//! Notifications use fresh pane-body geometry, never chrome, input or an overlay.
use super::*;

const MESSAGE: &str = "Waiting to send.";

fn fixture(top_input: bool) -> App {
    let (mut app, _) = tests::app();
    let input = json!({"type":"composer","id":"draft","prefill":"draft stays visible",
        "command":"fixture.send","rows":3,"pin":if top_input {"top"} else {"bottom"},"essential":true});
    let mut items = vec![json!({"type":"text","text":"Conversation body"})];
    if top_input { items.insert(0, input); } else { items.push(input); }
    app.load(&json!({"epoch":"toast","seq":1,"entries":{
        "layout/main":{"value":{"tabs":[{"id":"tab","title":"Pi tab","node":{"view":"p"}}],"active":0}},
        "view/p":{"value":{"kind":"panel","title":"Focused pane title","list_footer":false,"items":items}}
    },"commands":[],"resources":[],"live":{}}));
    app
}

fn paint(app: &mut App, width: u16, height: u16) -> Buffer {
    let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(width,height)).unwrap();
    terminal.draw(|frame| app.draw(frame)).unwrap();terminal.backend().buffer().clone()
}

fn rows(buffer: &Buffer) -> Vec<String> {
    buffer.content.chunks(usize::from(buffer.area.width))
        .map(|row|row.iter().map(|cell|cell.symbol()).collect()).collect()
}

fn notify(app: &mut App, text: &str) -> std::time::Instant {
    let until = std::time::Instant::now() + std::time::Duration::from_secs(4);
    app.toast = Some((text.into(),Some("warn".into()),until));until
}

fn unchanged(before: &Buffer, after: &Buffer, rect: Rect) {
    for y in rect.y..rect.bottom() { for x in rect.x..rect.right() {
        assert_eq!(before[(x,y)],after[(x,y)],"protected cell {x},{y} in {rect:?}");
    }}
}

fn assert_pane_body(width: u16) {
    let mut app = fixture(false);
    let before = paint(&mut app,width,24);
    let (_,outer,body) = app.hit.leaves[app.focus].clone();
    let drafts = app.hit.panels["p"].composers.clone();assert!(!drafts.is_empty());
    let until = notify(&mut app,MESSAGE);
    let after = paint(&mut app,width,24);
    unchanged(&before,&after,Rect::new(outer.x,outer.y,outer.width,1));
    unchanged(&before,&after,Rect::new(outer.x,outer.bottom()-1,outer.width,1));
    unchanged(&before,&after,Rect::new(outer.x,outer.y,1,outer.height));
    unchanged(&before,&after,Rect::new(outer.right()-1,outer.y,1,outer.height));
    for (draft,_,_) in drafts { unchanged(&before,&after,draft); }
    unchanged(&before,&after,app.hit.status);
    let text_rows = rows(&after);
    let y = text_rows.iter().position(|row|row.contains(MESSAGE)).expect("fitting toast is painted");
    assert_eq!(y,usize::from(body.y+1),"box starts on first body row, below the frame title");
    let byte = text_rows[y].find(MESSAGE).unwrap();
    assert_eq!(icons::width(&text_rows[y][..byte]),body.right()-icons::width(MESSAGE)-3,"right aligned in terminal cells, not UTF-8 bytes");
    assert_eq!(app.toast,Some((MESSAGE.into(),Some("warn".into()),until)),"painting changes no timer/payload semantics");
}

#[tokio::test]
async fn toast_body_at_80_keeps_title_borders_and_composer() { assert_pane_body(80); }
#[tokio::test]
async fn toast_body_at_40_keeps_title_borders_and_composer() { assert_pane_body(40); }

#[tokio::test]
async fn toast_anchors_to_the_focused_pane_body_at_80_and_40() {
    for width in [80,40] {
        let mut app = fixture(false);
        app.ws.entries.insert("layout/main".into(),json!({"split":"v","children":[{"view":"p"},{"view":"q"}]}));
        app.ws.entries.insert("view/q".into(),json!({"kind":"panel","title":"Second pane","list_footer":false,
            "items":[{"type":"text","text":"Second body"}]}));
        paint(&mut app,width,30);app.focus=1;
        let before=paint(&mut app,width,30);let body=app.hit.leaves[1].2;
        notify(&mut app,MESSAGE);let after=paint(&mut app,width,30);
        let text_rows=rows(&after);
        assert_eq!(text_rows.iter().position(|row|row.contains(MESSAGE)),Some(usize::from(body.y+1)));
        let first=app.hit.leaves[0].1;unchanged(&before,&after,first);
    }
}

#[tokio::test]
async fn toast_refuses_to_cover_top_composer_input_at_80_and_40() {
    for width in [80,40] {
        let mut app=fixture(true);let before=paint(&mut app,width,16);
        assert!(!app.hit.panels["p"].composers.is_empty());
        let until=notify(&mut app,MESSAGE);let after=paint(&mut app,width,16);
        assert_eq!(before,after,"no box may cover an input row");
        assert_eq!(app.toast.as_ref().unwrap().2,until);
    }
}

#[tokio::test]
async fn toast_is_not_painted_over_open_overlay_at_80_and_40() {
    for width in [80,40] {
        let mut app=fixture(false);paint(&mut app,width,24);
        app.on_event(Event::Key(KeyEvent::new(KeyCode::Char('g'),KeyModifiers::CONTROL)));
        assert!(app.overlay.is_some());let before=paint(&mut app,width,24);
        let until=notify(&mut app,MESSAGE);let after=paint(&mut app,width,24);
        assert_eq!(before,after);assert_eq!(app.toast.as_ref().unwrap().2,until);
        app.toast.as_mut().unwrap().2=std::time::Instant::now()-std::time::Duration::from_secs(1);
        paint(&mut app,width,24);assert!(app.toast.is_none(),"expiry still runs while an overlay suppresses paint");
    }
}

#[tokio::test]
async fn toast_refuses_partial_box_in_tiny_or_narrow_body() {
    for width in [80,40] {
        let mut app=fixture(false);let before=paint(&mut app,width,6);
        notify(&mut app,MESSAGE);assert_eq!(before,paint(&mut app,width,6),"height must fit the whole box");
        let mut app=fixture(false);let before=paint(&mut app,width,24);
        notify(&mut app,&"long notice ".repeat(12));
        assert_eq!(before,paint(&mut app,width,24),"width must fit the whole box, not a truncated fragment");
    }
}
