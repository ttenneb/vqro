//! plan-3: retained popup content must not overflow client geometry in debug or release.
use super::*;
use serde_json::json;

fn fixture() -> Value {
    // Original diagnostic panel; only the chips' required text field was added.
    serde_json::from_str(include_str!("../../tests/fixtures/plan_3_panel_height_64k.json")).unwrap()
}

fn popup(value: Value, width: u16) -> App {
    let (mut app, _rx) = tests::app();
    app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":value}}}));
    app.open_popup("p".into(), width, json!({}), None);
    app
}

fn draw(app: &mut App, width: u16) {
    let mut terminal=ratatui::Terminal::new(ratatui::backend::TestBackend::new(width,24)).unwrap();
    terminal.draw(|f|app.draw_popup(f,Rect::new(0,0,width,24),&Palette::default(),&Icons::new(None,false),"p",width)).unwrap();
}

#[tokio::test]
async fn exact_64k_popup_expands_measures_and_end_reaches_the_actual_tail_at_40_and_80() {
    let _fixture=crate::ui_model::panel_body::large_fixture();
    let mut value=fixture();
    value["kind"]=json!("panel");
    let body=value["items"][3]["children"][0]["text"].as_str().unwrap();
    assert_eq!(body.len(),65536);
    assert!(body.is_ascii());
    assert_eq!(body.split_whitespace().map(str::len).collect::<Vec<_>>(),vec![5,8,7,65513]);
    for width in [40,80] {
        let mut app=popup(value.clone(),width);
        // Use the resolved popup's real Details identity, not a fixture-only expansion rule.
        let resolved=app.panel_value_for("@popup","p");
        let closed=panel::rows(&resolved,&panel::State::default());
        let details=closed.iter().find(|r|r.item["text"]==value["items"][3]["text"]).unwrap();
        app.pstate.entry("@popup".into()).or_default().open.insert(details.id.clone(),true);
        let rows=panel::rows(&resolved,&app.pstate["@popup"]);
        let long=rows.iter().find(|r|r.item["text"].as_str()==Some(body)).unwrap();
        let measured=panel::height(&resolved,&app.pstate["@popup"],width.saturating_sub(6),&Icons::new(None,false));
        assert!(measured>24 && measured<u16::MAX,"exact fixture is tall, not 65535 lines");
        draw(&mut app,width);
        app.on_event(Event::Key(KeyEvent::new(KeyCode::End,KeyModifiers::NONE)));
        assert_eq!(app.pstate["@popup"].sel,panel::last(&rows),"actual popup End handler");
        draw(&mut app,width);
        assert!(app.pstate["@popup"].top>0);
        let tail=app.hit.panels["@popup"].text.lines.iter().filter(|line|line.row==long.id).max_by_key(|line|line.part).expect("long body remains visible at End");
        let expected=panel::wrap_text(body,tail.rect.width);
        assert_eq!(usize::from(tail.part),expected.len()-1,"visible line identity proves the actual tail, not any repeated filler line");
        assert_eq!(tail.cells.iter().map(|(_,s)|s.as_str()).collect::<String>(),*expected.last().unwrap());
        assert_eq!(app.hit.overlay.unwrap().0.height,24,"popup clamps to viewport");
    }
}

#[tokio::test]
async fn popup_height_and_chrome_clamp_at_u16_max_instead_of_wrapping() {
    let _fixture=crate::ui_model::panel_body::large_fixture();
    for lines in [u16::MAX as usize-1,u16::MAX as usize,u16::MAX as usize+1] {
        let value=json!({"kind":"panel","items":[{"type":"text","text":"x\n".repeat(lines-1)+"TAIL","wrap":true}]});
        for width in [40,80] {
            let mut app=popup(value.clone(),width);
            let measured=panel::height(&value,&panel::State::default(),width.saturating_sub(6),&Icons::new(None,false));
            assert_eq!(measured,lines.min(u16::MAX as usize) as u16);
            // MAX-height rows plus popup chrome used to panic before viewport min.
            draw(&mut app,width);
            assert_eq!(app.hit.overlay.unwrap().0.height,24);
        }
    }
}
