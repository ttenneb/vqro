//! Generic composition must preserve the latest reply, complete queue and owned composer.
use super::*;
use ratatui::{backend::TestBackend, buffer::Buffer, Terminal};

fn draw(app:&mut App,width:u16)->Buffer {
    let area=Rect::new(0,0,width,40);
    let mut terminal=Terminal::new(TestBackend::new(width,40)).unwrap();
    app.hit.leaves=vec![("root".into(),area,area)];
    terminal.draw(|f|{app.draw_view(f,"root",area,true,&Palette::default(),&Icons::new(None,false));}).unwrap();
    terminal.backend().buffer().clone()
}
fn lines(buffer:&Buffer)->Vec<String>{(0..buffer.area.height).map(|y|(0..buffer.area.width).map(|x|buffer[(x,y)].symbol()).collect::<String>()).collect()}
fn fixture()->Value {
    let mut history=(0..compose::ROW_LIMIT+30).map(|i|json!({"id":format!("old-{i}"),"text":format!("Earlier retained row {i}")})).collect::<Vec<_>>();
    history.push(json!({"id":"latest","text":"NEWEST REPLY"}));
    json!({"epoch":"test","seq":1,"entries":{
        "view/root":{"value":{"kind":"panel","title":"Tail regression","follow":true,"requires":["embedded_views"],"items":[
            {"id":"early-error","text":"Agent error: review target","style":"error","essential":true},
            {"type":"view","view":"history","readonly":true},
            {"id":"queue","text":"Queue","pin":"bottom","expanded":true,"children":[{"type":"view","view":"queued","readonly":true}]},
            {"id":"compose","type":"composer","placeholder":"Message","command":"fixture.send","pin":"bottom","essential":true}]}},
        "view/history":{"value":{"kind":"panel","items":history}},
        "view/queued":{"value":{"kind":"panel","items":(1..=5).map(|i|json!({"id":format!("queued-{i}"),"text":format!("Queued {i}")})).collect::<Vec<_>>()}}
    }})
}

#[tokio::test]
async fn composed_long_tail_queue_and_composer_are_visible_at_80_and_40_columns() {
    for width in [80,40] {
        let(mut app,_)=tests::app();app.load(&fixture());app.leaves=vec!["root".into()];
        let screen=lines(&draw(&mut app,width));
        let find=|text:&str|screen.iter().position(|line|line.contains(text)).unwrap_or_else(||panic!("{text} absent at width{width}: {screen:#?}"));
        let latest=find("NEWEST REPLY");let composer=find("Message");
        let positions=(1..=5).map(|i|find(&format!("Queued {i}"))).collect::<Vec<_>>();
        assert!(latest<positions[0]&&positions[4]<composer,"tail order at width{width}: {screen:#?}");
        assert!(positions.windows(2).all(|w|w[0]<w[1]));
        assert!(!screen.iter().any(|line|line.contains("Composed panel row limit")));
        let model=app.panel_source("root");
        assert!(model["items"].as_array().unwrap().iter().any(|row|row["id"]=="early-error"&&row["essential"]==true));
        assert_eq!(model["items"].as_array().unwrap().last().unwrap()["essential"],true);
        assert_eq!(model["items"].as_array().unwrap().last().unwrap()["command"],"fixture.send");
        assert!(app.pstate["root"].composers.contains_key("compose"));
        // A real source invalidation must rebuild the retained tail, not freeze the first resolved pixels.
        app.ws.live.insert("history".into(),json!({"items":[{"id":"latest","text":"UPDATED NEWEST REPLY"}]}));
        app.invalidate_panel("history");
        let fresh=lines(&draw(&mut app,width));
        assert!(fresh.iter().any(|line|line.contains("UPDATED NEWEST REPLY")),"{fresh:#?}");
        for i in 1..=5{assert!(fresh.iter().any(|line|line.contains(&format!("Queued {i}"))));}
        assert!(fresh.iter().any(|line|line.contains("Message")));
    }
}
