//! Count deep payload copies, not time: uninterested extensions must not clone agent panels.
use super::*;
use std::sync::atomic::Ordering;

#[tokio::test]
async fn nonmatching_subscribers_make_zero_deep_panel_copies() {
    let index=Arc::new(crate::extension_names::Index::default());
    let event=crate::extension_names::BroadcastEvent::from(crate::extension_names::Event {
        raw:json!({"epoch":"fixture","seq":1,"type":"view.content","data":{"view":"agent-fixture","content":{"text":"x".repeat(960*1024)}}}),
        index:index.clone(),transition:false,
    });
    let counter=event.deep_clone_counter();
    let (sender,first)=broadcast::channel(4);
    let mut receivers=vec![first];
    for _ in 1..24 {receivers.push(sender.subscribe());}
    sender.send((1,event)).unwrap();
    for (position,mut receiver) in receivers.into_iter().enumerate() {
        let options=match position%3 {
            0=>json!({"types":["entries"]}),
            1=>json!({"types":[]}),
            _=>json!({"types":["view.content"],"view_content":{"names":["themes"]}}),
        };
        let mut filter=crate::events::EventFilter::new(&serde_json::from_value(options).unwrap());
        let before=counter.load(Ordering::Relaxed);
        let (_,received)=receiver.recv().await.unwrap();
        assert!(subscriber_event(&received,&mut filter,position%2==0).unwrap().is_none());
        assert_eq!(counter.load(Ordering::Relaxed)-before,0,"subscriber {position}: nonmatching panel deep copies");
    }
}
