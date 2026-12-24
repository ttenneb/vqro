//! Resolution metadata must preserve live fallback authority and ordinary painting.
use super::*;
use serde_json::json;

// The pre-fix resolver is an equivalence oracle, not a new runtime path/cache.
fn full_value_oracle(app:&App,view:&str)->(Option<String>,Vec<String>) {
    let view=app.real_view(view);
    let (entries,live)=(&app.ws.entries,&app.ws.live);
    let stored=|id:&str|entries.get(&format!("view/{id}")).cloned();
    let renders=|v:&Value|crate::ui_model::view::renders(v,&["terminal","panel"],panel::SUPPORTED);
    let persisted=crate::ui_model::view::shown(view,&stored,&renders);
    if persisted.0.as_deref().and_then(&stored).is_some_and(|v|v["kind"]=="terminal") {return persisted;}
    let presentation=|id:&str| {let v=stored(id)?;if v["kind"]=="terminal"{Some(v)}else{crate::ui_model::view::merged(id,entries,live)}};
    let candidate=crate::ui_model::view::shown(view,&presentation,&renders);
    if candidate.0.as_deref().and_then(&presentation).is_some_and(|v|v["kind"]=="terminal"){persisted}else{candidate}
}

fn publish(app:&mut App,seq:&mut u64,view:&str,content:Value) {
    *seq+=1;
    app.on_event_record(&json!({"epoch":"e","seq":*seq,"type":"view.content","data":{"view":view,"content":content}}));
}

#[tokio::test]
async fn metadata_resolution_matches_old_authority_through_dynamic_events() {
    let (mut app,_rx)=tests::app();
    let items:Vec<_>=(0..8000).map(|i|json!({"text":format!("retained {i}")})).collect();
    app.load(&json!({"epoch":"e","seq":1,"entries":{
        "view/root":{"value":{"kind":"unknown","fallback":"p1","items":items}},
        "view/p1":{"value":{"kind":"panel","items":[{"text":"one"}]}},
        "view/p2":{"value":{"kind":"panel","items":[{"text":"two"}]}},
        "view/term":{"value":{"kind":"terminal","resource":"r"}}}}));
    let mut seq=1;
    assert_eq!(app.shown_view("root"),full_value_oracle(&app,"root"));
    for content in [json!({"fallback":"p2"}),json!({"kind":"panel","requires":null,"fallback":null}),
        json!({"kind":"panel","requires":["x.unsupported"],"fallback":"p1"}),
        json!({"fallback":"term"}),json!({"requires":["vqro.items"],"fallback":"p2"}),Value::Null] {
        publish(&mut app,&mut seq,"root",content);
        assert_eq!(app.shown_view("root"),full_value_oracle(&app,"root"));
        assert!(!app.terms.contains_key("root"),"resolution alone cannot attach a terminal");
    }
    seq+=1;
    app.on_event_record(&json!({"epoch":"e","seq":seq,"type":"entries","data":{"changes":[{"key":"view/root","version":2,"value":{"kind":"unknown","fallback":"term"}}]}}));
    publish(&mut app,&mut seq,"root",json!({"kind":"panel","fallback":"p2","requires":[]}));
    assert_eq!(app.shown_view("root"),full_value_oracle(&app,"root"));
    assert_eq!(app.shown_view("root").0.as_deref(),Some("term"),"persisted terminal path stays pinned despite live displacement");
}

fn painted(app:&mut App,width:u16)->String {
    let mut terminal=ratatui::Terminal::new(ratatui::backend::TestBackend::new(width,12)).unwrap();
    terminal.draw(|f|{app.draw_view(f,"p",Rect::new(0,0,width,12),true,&Palette::default(),&Icons::new(None,false));}).unwrap();
    terminal.backend().buffer().content.iter().map(|c|c.symbol()).collect()
}

#[tokio::test]
async fn metadata_painter_keeps_body_titles_and_publication_invalidation_at_40_80() {
    for width in [40,80] {
        let (mut app,_rx)=tests::app();
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","title":"Original","items":[{"text":"OLD CONTENT"}]}}}}));
        let first=painted(&mut app,width);assert!(first.contains("Original")&&first.contains("OLD CONTENT"));
        let mut seq=1;
        publish(&mut app,&mut seq,"p",json!({"title":"Fresh","requires":["items"],"items":[{"text":"NEW CONTENT"}]}));
        let live=painted(&mut app,width);assert!(live.contains("Fresh")&&live.contains("NEW CONTENT")&&!live.contains("OLD CONTENT"));
        seq+=1;
        app.on_event_record(&json!({"epoch":"e","seq":seq,"type":"entries","data":{"changes":[{"key":"view/p","version":2,"value":{"kind":"panel","title":"Stored two","items":[{"text":"REVISED BODY"}]}}]}}));
        publish(&mut app,&mut seq,"p",Value::Null);
        let stored=painted(&mut app,width);assert!(stored.contains("Stored two")&&stored.contains("REVISED BODY")&&!stored.contains("NEW CONTENT"));
    }
}
