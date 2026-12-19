//! Native ACK is held by an explicit peer barrier; delivery is never inferred from caller completion.
use super::*;
use std::future::{Future, poll_fn};
use std::task::Poll;

#[tokio::test]
async fn send_returns_recorded_before_native_ack_and_retains_its_admission_guard() {
    let (a,b)=tokio::io::duplex(65536);
    let (ar,aw)=tokio::io::split(a);let(br,bw)=tokio::io::split(b);
    let (peer,_)=Peer::spawn(ar,aw);let(server,mut incoming)=Peer::spawn(br,bw);
    let runtime=Runtime::new(peer,1,"inc".into(),None);
    runtime.slots[0].endpoint.lock().unwrap().set_session(
        &json!({"id":"thread-a","status":{"type":"idle"}}),"epoch-a".into()).unwrap();
    let mut call=Box::pin(runtime.invoke("endpoint-1","inc","agent.send",
        json!({"v":0,"mode":"admit","delivery":"queue-1","origin":{"principal":"p:test","actor":"actor:test","kind":"tool"},"content":[{"type":"text","text":"held ACK"}]}),
        Instant::now()+Duration::from_secs(5)));
    let result=poll_fn(|cx|Poll::Ready(call.as_mut().poll(cx))).await;
    let Poll::Ready(Ok(Outcome::Dispatched(Some(data))))=result else {
        panic!("bounded native writer admission must return without polling a native reply")
    };
    assert_eq!(data["receipt"]["stage"],"recorded");
    assert!(runtime.slots[0].admission.try_lock().is_err());
    let mut changes=runtime.changed.subscribe();
    let request=tokio::time::timeout(Duration::from_secs(5),incoming.recv()).await.unwrap().unwrap();
    let Incoming::Request{id,method,..}=request else {panic!("native request")};
    assert_eq!(method,"turn/start");
    assert_eq!(runtime.slots[0].endpoint.lock().unwrap().receipt("queue-1")["stage"],"recorded");
    server.respond(id,Ok(json!({"turn":{"id":"turn-a"}})));
    tokio::time::timeout(Duration::from_secs(5),async {
        loop {
            if runtime.slots[0].endpoint.lock().unwrap().receipt("queue-1")["stage"]=="admitted" {break;}
            changes.changed().await.unwrap();
        }
    }).await.unwrap();
    assert!(incoming.try_recv().is_err(),"ACK does not cause another input write");
    runtime.native.close();server.close();
}
