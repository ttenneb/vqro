//! Relay-133/141: one named tail glyph; phase and activity labels have frame-invariant styles.
use super::*;
use ratatui::buffer::{Buffer, Cell};

fn labels(buf: &Buffer, wanted: &str) -> Vec<(u16, u16, Vec<Cell>)> {
    let chars: Vec<_> = wanted.chars().map(|c| c.to_string()).collect();
    let mut found = Vec::new();
    for y in buf.area.y..buf.area.bottom() {
        for x in buf.area.x..=buf.area.right().saturating_sub(chars.len() as u16) {
            if chars.iter().enumerate().all(|(i,c)| buf[(x+i as u16,y)].symbol()==c.as_str()) {
                found.push((x,y,(0..chars.len()).map(|i|buf[(x+i as u16,y)].clone()).collect()));
            }
        }
    }
    found
}
fn label(buf: &Buffer, wanted: &str, bottom: bool) -> (u16, u16, Vec<Cell>) {
    let mut found=labels(buf,wanted);
    assert!(!found.is_empty(),"missing {wanted:?} label");
    if bottom {found.pop().unwrap()} else {found.remove(0)}
}

#[test]
fn working_bottom_only_and_phase_label_colour_stable_across_timer_and_full_frames() {
    for activity in ["Working","Thinking","Writing","Tool Use · bash","Compacting…"] {
        for width in [80,40] {
            for message_thinking in [false,true] {
                for focused in [false,true] {
                    let thinking = if message_thinking {
                        json!({"id":"th:one","type":"message","title":"Thinking","body":"Native reasoning","style":"dim"})
                    } else { json!({"id":"thinking:one","text":"Thinking","style":"dim"}) };
                    // Producer selection is independently checked by test_agent_activity and real Pi proof.
                    let value=Arc::new(json!({"follow":true,"items":[
                        {"id":"turn:u","type":"message","title":"Pi","body":"","style":"agent"},
                        thinking,{"id":"g:one","text":"Tool Use","style":"dim"},
                        {"id":"working:u","text":activity,"style":"dim","spinner":true},
                        {"id":"input","type":"composer","text":"Message","command":"example.send","pin":"bottom"}
                    ]}));
                    let area=Rect::new(0,0,width,24);
                    let mut state=panel::State::default();let mut buf=Buffer::empty(area);
                    let pal=Palette::default();let icons=Icons::default();
                    let mut hits=panel::render(&mut buf,area,&value,&mut state,focused,&pal,&icons,None);
                    assert_eq!(labels(&buf,"Thinking").len(),if activity=="Thinking"{2}else{1});
                    assert_eq!(labels(&buf,"Tool Use").len(),if activity.starts_with("Tool Use"){2}else{1});
                    let thinking=label(&buf,"Thinking",false);let tools=label(&buf,"Tool Use",false);
                    let heading=label(&buf,"Pi",false);let tail=label(&buf,activity,true);let input=label(&buf,"Message",false);
                    assert_eq!(hits.spinners.len(),1,"no phase or agent heading may acquire another spinner");
                    let glyph=hits.spinners[0];assert_eq!(glyph.1,tail.1);
                    assert!(glyph.1>thinking.1&&glyph.1>tools.1&&glyph.1>heading.1&&glyph.1<input.1);
                    assert!(tail.2.iter().all(|cell|cell.fg==tail.2[0].fg&&cell.modifier==tail.2[0].modifier));
                    for frame in 1..4 {
                        let before=buf.clone();
                        assert_eq!(hits.paint_spinners(&mut buf,crate::ui_model::spinner::FRAMES[frame-1],frame),1);
                        assert_eq!(before.diff(&buf).len(),1,"timer ticks change only the bottom glyph cell");
                        assert_eq!(label(&buf,activity,true),tail,"activity label text and full cell styles never animate");
                        assert_eq!(label(&buf,"Thinking",false),thinking);
                        assert_eq!(label(&buf,"Tool Use",false),tools);
                        assert_eq!(label(&buf,"Pi",false),heading);
                        let mut published=(*value).clone();published["revision"]=json!(frame);
                        let mut full=Buffer::empty(area);state.spinner_frame=frame;
                        hits=panel::render(&mut full,area,&Arc::new(published),&mut state,focused,&pal,&icons,None);
                        assert_eq!(hits.spinners,vec![glyph]);
                        assert_eq!(full[glyph].symbol(),crate::ui_model::spinner::FRAMES[frame]);
                        assert_eq!(label(&full,activity,true),tail,"named bottom label is stable across full publication frames");
                        assert_eq!(label(&full,"Thinking",false),thinking);
                        assert_eq!(label(&full,"Tool Use",false),tools);
                        assert_eq!(label(&full,"Pi",false),heading);
                        buf=full;
                    }
                }
            }
        }
    }
}
