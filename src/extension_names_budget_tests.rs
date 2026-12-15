//! Review R6: a held broadcast receiver must not retain index generations beyond log accounting.
use super::*;
#[tokio::test]
async fn held_broadcast_receiver_does_not_retain_evicted_fence_allocations() {
    let mut core=Core::new(Store::in_memory(),None,"unused".into(),true).unwrap();let mut receiver=core.events.subscribe();
    let aliases=(0..16).map(|n|format!("alias{n:02}{}","x".repeat(118))).collect::<Vec<_>>();
    for n in 0..3000 {
        core.extension_names=Arc::new(crate::extension_names::Index::parse(&json!({"version":1,"entries":[{"id":format!("public-{n}"),"backing":"old-agent","aliases":aliases}]})).unwrap());
        core.emit("extension",json!({"name":"old-agent","state":{"status":"disabled"}}));
    }
    let(mut retained,mut seen,mut evicted)=(0,0,0);
    while let Ok((_,event))=receiver.try_recv() {seen+=1;if let Some(index)=event.retained_index(){retained+=index.retained_bytes();}else{evicted+=1;}}
    assert_eq!(seen,3000);assert!(evicted>0);
    assert!(retained<=LOG_BYTES,"broadcast retains {retained} fence bytes outside the {LOG_BYTES}-byte log budget");
    assert!(core.log_bytes<=LOG_BYTES);
}
#[test]
fn a_non_transition_broadcast_event_reports_eviction_instead_of_reinterpreting_it() {
    let raw=json!({"type":"extension","data":{"name":"old-agent"}});
    let broadcast={let index=Arc::new(crate::extension_names::Index::default());crate::extension_names::BroadcastEvent::from(&crate::extension_names::Event{raw:raw.clone(),index,transition:false})};
    assert_eq!(broadcast.project(true).unwrap_err(),"extension_name_fence_evicted");assert_eq!(broadcast.project(false).unwrap(),raw);
}
