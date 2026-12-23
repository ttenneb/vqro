//! Relay-133: native Working is a single tail glyph; phase-label palette is frame invariant.
use super::*;
use ratatui::buffer::{Buffer, Cell};

fn label(buf: &Buffer, wanted: &str) -> (u16, u16, Vec<Cell>) {
    let chars: Vec<_> = wanted.chars().map(|c| c.to_string()).collect();
    let mut found = Vec::new();
    for y in buf.area.y..buf.area.bottom() {
        for x in buf.area.x..=buf.area.right().saturating_sub(chars.len() as u16) {
            if chars.iter().enumerate().all(|(i,c)| buf[(x+i as u16,y)].symbol()==c.as_str()) {
                found.push((x,y,(0..chars.len()).map(|i|buf[(x+i as u16,y)].clone()).collect()));
            }
        }
    }
    assert_eq!(found.len(),1,"expected one {wanted:?} label");
    found.remove(0)
}

#[test]
fn working_bottom_only_and_phase_label_colour_stable_across_timer_and_full_frames() {
    for message_thinking in [false,true] {
        for focused in [false,true] {
            let thinking = if message_thinking {
                json!({"id":"th:one","type":"message","title":"Thinking","body":"Native reasoning","style":"dim"})
            } else { json!({"id":"thinking:one","text":"Thinking","style":"dim"}) };
            // Producer policy is independently checked by test_agent_activity and the real-panel contract tests.
            let value=Arc::new(json!({"follow":true,"items":[
                {"id":"turn:u","type":"message","title":"Pi","body":"","style":"agent"},
                thinking,{"id":"g:one","text":"Tool Use","style":"dim"},
                {"id":"working:u","text":"Working","style":"dim","spinner":true},
                {"id":"input","type":"composer","text":"Message","command":"example.send","pin":"bottom"}
            ]}));
            let area=Rect::new(0,0,72,24);
            let mut state=panel::State::default();
            let mut buf=Buffer::empty(area);
            let pal=Palette::default();let icons=Icons::default();
            let mut hits=panel::render(&mut buf,area,&value,&mut state,focused,&pal,&icons,None);
            let thinking=label(&buf,"Thinking");let tools=label(&buf,"Tool Use");
            let heading=label(&buf,"Pi");let working=label(&buf,"Working");let input=label(&buf,"Message");
            assert_eq!(hits.spinners.len(),1,"a phase or agent heading must not acquire another spinner");
            let glyph=hits.spinners[0];
            assert_eq!(glyph.1,working.1);
            assert!(glyph.1>thinking.1&&glyph.1>tools.1&&glyph.1>heading.1&&glyph.1<input.1);
            for frame in 1..4 {
                let before=buf.clone();
                assert_eq!(hits.paint_spinners(&mut buf,crate::ui_model::spinner::FRAMES[frame-1],frame),1);
                assert_eq!(before.diff(&buf).len(),1,"timer ticks change only the bottom glyph cell");
                assert_eq!(label(&buf,"Thinking"),thinking);
                assert_eq!(label(&buf,"Tool Use"),tools);
                assert_eq!(label(&buf,"Pi"),heading);
                // A fresh publication forces the full renderer, not just the timer fast path.
                let mut published=(*value).clone();published["revision"]=json!(frame);
                let mut full=Buffer::empty(area);state.spinner_frame=frame;
                hits=panel::render(&mut full,area,&Arc::new(published),&mut state,focused,&pal,&icons,None);
                assert_eq!(hits.spinners,vec![glyph]);
                assert_eq!(full[glyph].symbol(),crate::ui_model::spinner::FRAMES[frame]);
                assert_eq!(label(&full,"Thinking"),thinking,"Thinking cells keep their complete palette style");
                assert_eq!(label(&full,"Tool Use"),tools,"Tool Use cells keep their complete palette style");
                assert_eq!(label(&full,"Pi"),heading,"the agent heading is static on full redraws too");
                buf=full;
            }
        }
    }
}
