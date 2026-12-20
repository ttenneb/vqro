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

#[derive(Clone, Copy, Debug)]
enum BeforeWriteChange { HooksInventory, SendDeclaration, ModelIntent, Epoch, Session, Run, Lifecycle, Auth, Quota }

// A current-thread executor holds the real Peer writer at its queue boundary: polling invoke once
// records admission without letting the queued native write run. No sleep or scheduler speed assumption.
async fn send_across_writer_boundary(change: BeforeWriteChange) -> (Value, usize, bool) {
    let (a, b) = tokio::io::duplex(65536);
    let (ar, aw) = tokio::io::split(a);
    let (br, bw) = tokio::io::split(b);
    let (peer, _) = Peer::spawn(ar, aw);
    let (server, mut incoming) = Peer::spawn(br, bw);
    let runtime = Runtime::new(peer, 1, "inc".into(), None);
    {
        let mut endpoint = runtime.slots[0].endpoint.lock().unwrap();
        endpoint.set_session(&json!({"id":"thread-a","status":{"type":"idle"}}), "epoch-a".into()).unwrap();
        endpoint.capture_startup(&json!({"cwd":"/native","model":"native"}), "rpc:thread/start");
        if matches!(change, BeforeWriteChange::Run) { endpoint.run = Some("run-a".into()); }
    }
    let mut changed = runtime.changes();
    let admitted_caps = runtime.slots[0].endpoint.lock().unwrap().effective_caps_rev();
    let mut args = json!({"v":0,"mode":"admit","delivery":"boundary","origin":{"principal":"p:test","actor":"actor:test","kind":"tool"},"content":[{"type":"text","text":"synthetic boundary input"}]});
    if matches!(change, BeforeWriteChange::Run) { args["guard"] = json!({"run":"run-a"}); }
    let mut call = Box::pin(runtime.invoke("endpoint-1", "inc", "agent.send", args, Instant::now() + Duration::from_secs(5)));
    let result = poll_fn(|cx| Poll::Ready(call.as_mut().poll(cx))).await;
    assert!(matches!(result, Poll::Ready(Ok(Outcome::Dispatched(_)))));
    assert_eq!(runtime.slots[0].endpoint.lock().unwrap().receipt("boundary")["stage"], "recorded");
    let caps_changed = {
        let mut endpoint = runtime.slots[0].endpoint.lock().unwrap();
        match change {
            BeforeWriteChange::HooksInventory => {
                endpoint.finish_startup_inventory("thread-a", "epoch-a", "hooks", Some(&json!({"data":[{"cwd":"/native","hooks":[],"warnings":[],"errors":[]}]})));
            }
            BeforeWriteChange::SendDeclaration => endpoint.bind_included_usage(Instant::now() + Duration::from_secs(60), 60000, 0, 0),
            BeforeWriteChange::ModelIntent => endpoint.config_rev += 1,
            BeforeWriteChange::Epoch => endpoint.epoch = "epoch-b".into(),
            BeforeWriteChange::Session => endpoint.session = Some("thread-b".into()),
            BeforeWriteChange::Run => endpoint.run = Some("run-b".into()),
            BeforeWriteChange::Lifecycle => endpoint.lifecycle = "ended".into(),
            BeforeWriteChange::Auth => { runtime.auth_revision.fetch_add(1, Ordering::AcqRel); }
            BeforeWriteChange::Quota => { runtime.account_revision.fetch_add(1, Ordering::AcqRel); }
        }
        let changed = endpoint.effective_caps_rev() != admitted_caps;
        if changed {
            assert!(endpoint.validate(&json!({"v":0,"caps_rev":admitted_caps})).unwrap_err().message.contains("capability revision changed"),
                "caller-supplied stale caps_rev remains invalid at admission");
        }
        changed
    };
    let (receipt, native_writes) = tokio::time::timeout(Duration::from_secs(3), async {
        let mut writes = 0;
        loop {
            let receipt = runtime.slots[0].endpoint.lock().unwrap().receipt("boundary");
            if receipt["stage"] != "recorded" { break (receipt, writes); }
            tokio::select! {
                request = incoming.recv() => {
                    let Incoming::Request { id, method, .. } = request.unwrap() else { panic!("native request") };
                    assert!(matches!(method.as_str(), "turn/start" | "turn/steer"));
                    writes += 1;
                    server.respond(id, Ok(json!({"turn":{"id":"turn-a"}})));
                }
                result = changed.changed() => { result.unwrap(); }
            }
        }
    }).await.unwrap();
    assert!(incoming.try_recv().is_err(), "no duplicate/replayed native input");
    runtime.native.close();
    server.close();
    (receipt, native_writes, caps_changed)
}

#[tokio::test(start_paused = true)]
async fn unrelated_hooks_inventory_does_not_reject_an_admitted_send() {
    let (receipt, native_writes, caps_changed) = send_across_writer_boundary(BeforeWriteChange::HooksInventory).await;
    assert!(caps_changed, "the full endpoint capability revision really changed");
    assert_eq!(receipt["stage"], "admitted", "unrelated extension-list discovery must not reject queued input");
    assert_eq!(native_writes, 1);
}

#[tokio::test(start_paused = true)]
async fn send_relevant_changes_still_reject_before_native_write() {
    for change in [BeforeWriteChange::SendDeclaration, BeforeWriteChange::ModelIntent,
        BeforeWriteChange::Epoch, BeforeWriteChange::Session, BeforeWriteChange::Run,
        BeforeWriteChange::Lifecycle, BeforeWriteChange::Auth, BeforeWriteChange::Quota] {
        let (receipt, native_writes, _) = send_across_writer_boundary(change).await;
        assert_eq!(receipt["stage"], "rejected", "{change:?}");
        assert_eq!(native_writes, 0, "{change:?}");
    }
}
