//! C5 real client geometry: one boundary and fresh, non-overlapping picker ownership.
use super::*;

fn composer() -> Value {
    json!({"id":"draft","type":"composer","pin":"bottom","essential":true,"rows":3,"command":"fixture.send","send_button":false,
        "controls":[{"type":"select","arg":"mode","text":"When","value":"auto","options":[
            {"label":"Auto","value":"auto","hint":"now or after work"},
            {"label":"After","value":"after","hint":"after current work"}]}]})
}
fn paint(app: &mut App, width: u16, height: u16) -> Buffer {
    let mut terminal=ratatui::Terminal::new(ratatui::backend::TestBackend::new(width,height)).unwrap();
    terminal.draw(|frame|app.draw(frame)).unwrap();terminal.backend().buffer().clone()
}
fn menu_paint(app: &mut App, width: u16, height: u16) {
    let mut terminal=ratatui::Terminal::new(ratatui::backend::TestBackend::new(width,height)).unwrap();
    terminal.draw(|frame|app.draw_menu_overlay(frame,Rect::new(0,0,width,height),&Palette::default(),&Icons::default())).unwrap();
}
fn clear(app: &App, anchor: &picker::Anchor) {
    let owner=app.picker_surface(anchor).expect("fresh complete composer surface");
    let menu=app.hit.overlay.expect("painted picker").0;
    assert!(!app.picker_blocked);
    assert!(menu.bottom().saturating_add(2)<=owner.y || menu.y>=owner.bottom().saturating_add(2),"menu {menu:?}, owner {owner:?}");
}
fn declaration() -> Value {
    json!({"command":"fixture.pick","options":[{"label":"Auto","value":"auto","input":"confirm"},{"label":"After","value":"after","input":"confirm"}]})
}

#[tokio::test]
async fn composer_picker_keyboard_keeps_clearance_and_exact_value_after_resize() {
    for width in [80,40] {
        let (mut app,_)=tests::app();
        app.ws.entries.insert("layout/main".into(),json!({"view":"p"}));
        app.ws.entries.insert("view/p".into(),json!({"kind":"panel","list_footer":false,"items":[{"type":"text","text":"Conversation"},composer()]}));
        paint(&mut app,width,28);
        let key=app.leaves[0].clone();let view=app.panel_view_for(&key);
        let row=*app.hit.panels[&key].row_ids.iter().find(|(_,id)|id.as_str()=="draft").unwrap().0;
        let state=app.pstate.get_mut(&key).unwrap();state.sel=row;state.chip=1;state.editing=None;
        assert!(app.panel_key(&key,&view,KeyEvent::new(KeyCode::Enter,KeyModifiers::NONE),json!({})));
        let anchor=match &app.overlay {Some(Overlay::Menu {items,..})=>items[0].option_anchor.clone().expect("composer factory binds logical owner"),_=>panic!("picker")};
        paint(&mut app,width,28);clear(&app,&anchor);
        let before=app.picker_surface(&anchor).unwrap();
        paint(&mut app,width,22);clear(&app,&anchor);
        assert_ne!(app.picker_surface(&anchor).unwrap().y,before.y,"resize uses fresh owner pixels");
        app.on_overlay_key(KeyEvent::new(KeyCode::Down,KeyModifiers::NONE));
        app.on_overlay_key(KeyEvent::new(KeyCode::Enter,KeyModifiers::NONE));
        assert!(app.overlay.is_none());
        assert_eq!(app.pstate[&key].composers["draft"].values["mode"],"after");
        assert!(!app.command_submissions.iter().any(|(command,_)|command=="fixture.send"),"choosing never sends a draft");
    }
}

#[tokio::test]
async fn stack_normal_and_compact_composers_share_boundary_and_fresh_picker_anchor() {
    for width in [80,40] {
        let (mut app,_)=tests::app();
        app.ws.entries.insert("layout/main".into(),json!({"presentation":"stack","id":"helpers","title":"Helpers","tabs":[
            {"id":"agent","title":"Agent","size":{"cells":28},"node":{"view":"p"}}]}));
        app.ws.entries.insert("view/p".into(),json!({"kind":"panel","list_footer":false,"adaptive":{"below_cols":72,"below_rows":18},
            "items":[{"type":"text","text":"Conversation"},composer()]}));
        let buffer=paint(&mut app,width+2,48);
        assert_eq!(buffer.content.iter().filter(|cell|cell.symbol()=="╶").count(),1,"one input boundary");
        let key=app.leaves[0].clone();let anchor=Arc::new(picker::Anchor {panel:key,row:"draft".into(),detail:None});
        app.options_menu_anchored(&declaration(),json!({}),None,Some(anchor.clone()));
        paint(&mut app,width+2,48);clear(&app,&anchor);
        paint(&mut app,width+2,42);clear(&app,&anchor);
        assert!(app.command_submissions.is_empty());
    }
}

#[tokio::test]
async fn no_clear_viewport_never_chooses_and_resize_recovers_without_replay() {
    let (mut app,_)=tests::app();app.pstate.insert("p".into(),panel::State::default());
    let mut hits=panel::Hits::default();hits.row_ids.insert(0,"draft".into());hits.surfaces.push((Rect::new(0,2,40,4),0,true));app.hit.panels.insert("p".into(),hits);
    let anchor=Arc::new(picker::Anchor {panel:"p".into(),row:"draft".into(),detail:None});
    app.options_menu_anchored(&declaration(),json!({}),None,Some(anchor.clone()));
    assert!(app.picker_blocked,"an anchored choice needs a positive painted viewport first");
    app.on_overlay_key(KeyEvent::new(KeyCode::Enter,KeyModifiers::NONE));
    assert!(matches!(app.overlay,Some(Overlay::Menu {..})),"no blind Enter before first paint");
    menu_paint(&mut app,40,8);assert!(app.picker_blocked);
    app.on_overlay_key(KeyEvent::new(KeyCode::Enter,KeyModifiers::NONE));
    assert!(matches!(app.overlay,Some(Overlay::Menu {..})),"unpainted choices never activate");
    menu_paint(&mut app,40,24);clear(&app,&anchor);
    assert!(matches!(app.overlay,Some(Overlay::Menu {..})),"resize never replays Enter");
    app.on_overlay_key(KeyEvent::new(KeyCode::Enter,KeyModifiers::NONE));
    assert!(matches!(&app.overlay,Some(Overlay::Input {item,..}) if item.args["value"]=="auto"));
}

#[tokio::test]
async fn retired_detail_owner_cannot_activate_a_stale_picker() {
    let (mut app,_)=tests::app();let mut state=panel::State::default();state.detail_for="first".into();app.pstate.insert("p".into(),state);
    let mut detail=panel::Hits::default();detail.row_ids.insert(0,"draft".into());detail.surfaces.push((Rect::new(0,16,40,4),0,true));
    let mut hits=panel::Hits::default();hits.detail=Some(Box::new(detail));app.hit.panels.insert("p".into(),hits);
    let anchor=Arc::new(picker::Anchor {panel:"p".into(),row:"draft".into(),detail:Some("first".into())});
    app.options_menu_anchored(&declaration(),json!({}),None,Some(anchor.clone()));menu_paint(&mut app,40,28);clear(&app,&anchor);
    app.pstate.get_mut("p").unwrap().detail_for="replacement".into();menu_paint(&mut app,40,28);
    assert!(app.picker_blocked);app.on_overlay_key(KeyEvent::new(KeyCode::Enter,KeyModifiers::NONE));
    assert!(matches!(app.overlay,Some(Overlay::Menu {..})));assert!(app.command_submissions.is_empty());
}
