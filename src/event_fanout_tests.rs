//! Count deep payload copies, not time: uninterested extensions must not clone agent panels.
use super::*;
use std::sync::atomic::Ordering;

fn panel(index:&Arc<crate::extension_names::Index>)->crate::extension_names::BroadcastEvent {
    crate::extension_names::BroadcastEvent::from(crate::extension_names::Event {
        raw:json!({"epoch":"fixture","seq":1,"type":"view.content","data":{"view":"agent-fixture","content":{"text":"x".repeat(960*1024)}}}),
        index:index.clone(),transition:false,
    })
}

#[tokio::test]
async fn nonmatching_subscribers_make_zero_deep_panel_copies() {
    let index=Arc::new(crate::extension_names::Index::default());
    let event=panel(&index);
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

#[tokio::test]
async fn matching_panels_share_the_ring_payload_even_for_canonical_partial_clients() {
    let index=Arc::new(crate::extension_names::Index::default());
    let event=panel(&index);
    let allocation=event.raw["data"]["content"]["text"].as_str().unwrap().as_ptr();
    let counter=event.deep_clone_counter();
    let (sender,mut receiver)=broadcast::channel(4);
    sender.send((1,event)).unwrap();
    let (_,received)=receiver.recv().await.unwrap();
    let mut filter=crate::events::EventFilter::new(&serde_json::from_value(json!({"partial_resources":true})).unwrap());
    let shaped=subscriber_event(&received,&mut filter,true).unwrap().unwrap();
    assert!(matches!(&shaped,std::borrow::Cow::Borrowed(_)));
    assert_eq!(shaped["data"]["content"]["text"].as_str().unwrap().as_ptr(),allocation);
    assert_eq!(counter.load(Ordering::Relaxed),0);
}

#[test]
fn namespace_recovery_is_not_hidden_by_an_empty_filter() {
    let index=Arc::new(crate::extension_names::Index::default());
    let event=panel(&index);
    drop(index);
    let mut filter=crate::events::EventFilter::new(&serde_json::from_value(json!({"types":[]})).unwrap());
    assert_eq!(subscriber_event(&event,&mut filter,true).unwrap_err(),"extension_name_fence_evicted");
    assert!(subscriber_event(&event,&mut filter,false).unwrap().is_none());
}

#[test]
fn filtered_live_removals_still_retire_partial_resource_bases() {
    let index=Arc::new(crate::extension_names::Index::default());
    let mut filter=crate::events::EventFilter::new(&serde_json::from_value(json!({"types":["resource"],"partial_resources":true})).unwrap());
    for ty in ["resource","resource.removed","resource"] {
        let event=crate::extension_names::BroadcastEvent::from(crate::extension_names::Event {
            raw:json!({"type":ty,"data":{"id":"fixture","status":"same"}}),index:index.clone(),transition:false,
        });
        let shaped=subscriber_event(&event,&mut filter,true).unwrap();
        if ty=="resource.removed" {assert!(shaped.is_none());}
        else {assert!(shaped.unwrap().get("partial").is_none());}
    }
}
