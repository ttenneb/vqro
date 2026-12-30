//! Actual registration admission, without a native process or external backend.
use super::*;
use super::qa2_tests::{fixture, fixture_at};
use std::time::Duration;

fn connection(id:u64)->(Arc<Connection>,tokio::io::DuplexStream,crate::rpc::IncomingReceiver) {
    let (a,b)=tokio::io::duplex(4096);
    let (r,w)=tokio::io::split(a);let(peer,incoming)=Peer::spawn(r,w);
    let c=Arc::new(Connection::new(id,peer));c.hello().unwrap();(c,b,incoming)
}
fn registration(name:&str)->Value {
    json!({"name":name,"role":"backend","instance":"i","software":{"name":"fixture","version":"1"},
        "provider_version":"0","capabilities":{}})
}
async fn queued(core:&Shared,count:usize) {
    let requests=core.lock().unwrap().registration_requests.clone();
    tokio::time::timeout(Duration::from_secs(2),async {
        while requests.available_permits()!=REGISTRATION_REQUESTS-count {tokio::task::yield_now().await;}
    }).await.expect("request did not enter bounded queue");
}
fn released(core:&Shared) {
    let c=core.lock().unwrap();
    assert_eq!(c.registration_slots.available_permits(),8);
    assert_eq!(c.registration_requests.available_permits(),REGISTRATION_REQUESTS);
    assert_eq!(c.registration_pending_bytes.available_permits(),REGISTRATION_PENDING_BYTES);
}

#[tokio::test]
async fn slot_wait_is_fifo_and_does_not_start_registration_while_queued() {
    let(core,_provider,remote,_incoming)=fixture().await;
    let gate=core.lock().unwrap().registration_slots.clone();
    let mut held=gate.acquire_many_owned(8).await.unwrap();
    let mut keep=Vec::new();let mut tasks=Vec::new();
    let(tx,mut rx)=mpsc::unbounded_channel();
    for i in 0..3 {
        let(c,b,incoming)=connection(10+i);keep.push((b,incoming));
        let(request_core,tx)=(core.clone(),tx.clone());
        tasks.push(tokio::spawn(async move {
            let(lease,_)=admit_registration(&request_core,&c.peer,registration(&format!("fifo-{i}"))).await.unwrap();
            let(done,wait)=oneshot::channel();tx.send((i,done)).unwrap();let _=wait.await;drop(lease);
        }));
        queued(&core,(i+1)as usize).await;
        assert!(!core.lock().unwrap().providers.contains_key(&format!("fifo-{i}")));
    }
    drop(held.split(1).unwrap()); // exactly one active position, so completion cannot disguise overtaking
    for i in 0..3 {let(actual,done)=rx.recv().await.unwrap();assert_eq!(actual,i);done.send(()).unwrap();}
    for task in tasks {task.await.unwrap();}
    drop(held);released(&core);remote.close();
}

#[tokio::test]
async fn wait_deadline_is_definite_preclaim_unavailable_and_releases_all_charges() {
    let(core,_provider,remote,_incoming)=fixture().await;
    let gate=core.lock().unwrap().registration_slots.clone();let held=gate.acquire_many_owned(8).await.unwrap();
    let(c,_b,_incoming2)=connection(2);
    let mut p=registration("runtime-not-claimed");p["role"]=json!("runtime");p["token"]=json!("invalid-not-claimed");
    let began=std::time::Instant::now();
    let error=c.register(&core,p.clone(),None).await.unwrap_err();
    assert!(began.elapsed()>=REGISTRATION_WAIT,"slot pressure must actually wait, not refuse immediately");
    assert_eq!(error.kind(),"unavailable");assert_eq!(error.data.unwrap()["outcome"],"rejected");
    assert!(!c.is_provider());assert!(!core.lock().unwrap().providers.contains_key("runtime-not-claimed"));
    drop(held);released(&core);
    // With a slot, the exact same actual path reaches the unchanged authority refusal, not retryable admission.
    assert_eq!(c.register(&core,p,None).await.unwrap_err().kind(),"forbidden");
    released(&core);remote.close();
}

#[tokio::test]
async fn count_and_byte_bounds_are_unavailable_without_registration() {
    let(core,_provider,remote,_incoming)=fixture().await;
    let(c,_b,_incoming2)=connection(2);
    let requests=core.lock().unwrap().registration_requests.clone();
    let held=requests.acquire_many_owned(REGISTRATION_REQUESTS as u32).await.unwrap();
    let error=c.register(&core,registration("count-full"),None).await.unwrap_err();
    assert_eq!(error.kind(),"unavailable");assert_eq!(error.data.unwrap()["outcome"],"rejected");
    assert!(!c.is_provider());drop(held);released(&core);
    let budget=core.lock().unwrap().registration_pending_bytes.clone();
    let held=budget.acquire_many_owned((REGISTRATION_PENDING_BYTES-REGISTRATION_FRAME_CHARGE)as u32).await.unwrap();
    let error=c.register(&core,registration("bytes-full"),None).await.unwrap_err();
    assert_eq!(error.kind(),"unavailable");assert_eq!(error.data.unwrap()["outcome"],"rejected");
    assert!(!c.is_provider());assert!(!core.lock().unwrap().providers.contains_key("bytes-full"));
    drop(held);released(&core);remote.close();
}

#[tokio::test]
async fn cancellation_eof_and_shutdown_drop_queued_permits_without_claims() {
    for mode in ["cancel","eof","shutdown"] {
        let(core,_provider,remote,_incoming)=fixture().await;
        let gate=core.lock().unwrap().registration_slots.clone();let held=gate.acquire_many_owned(8).await.unwrap();
        let(c,b,_incoming2)=connection(2);let request_core=core.clone();let request=c.clone();
        let task=tokio::spawn(async move {request.register(&request_core,registration("not-admitted"),None).await});
        queued(&core,1).await;
        match mode {
            "cancel"=>{task.abort();assert!(task.await.unwrap_err().is_cancelled());drop(b);},
            "eof"=>{drop(b);let e=tokio::time::timeout(Duration::from_millis(500),task).await.expect("EOF must cancel before slot timeout").unwrap().unwrap_err();assert_eq!(e.kind(),"unavailable");assert_eq!(e.data.unwrap()["outcome"],"rejected");},
            _=>{core.lock().unwrap().shutdown.request();let e=tokio::time::timeout(Duration::from_millis(500),task).await.expect("shutdown must cancel before slot timeout").unwrap().unwrap_err();assert_eq!(e.kind(),"unavailable");assert_eq!(e.data.unwrap()["outcome"],"rejected");drop(b);},
        }
        assert!(!c.is_provider());assert!(!core.lock().unwrap().providers.contains_key("not-admitted"));
        drop(held);released(&core);remote.close();
    }
}

#[tokio::test]
async fn oversized_and_invalid_registrations_keep_their_existing_refusals() {
    let(core,_provider,remote,_incoming)=fixture().await;let(c,_b,_incoming2)=connection(2);
    let mut p=registration("too-large");p["padding"]=json!("x".repeat(MAX_REGISTRATION_BYTES));
    assert_eq!(c.register(&core,p,None).await.unwrap_err().kind(),"overloaded");
    let mut p=registration("invalid");p["capabilities"]=json!({"agent":false});
    assert_eq!(c.register(&core,p,None).await.unwrap_err().kind(),"invalid");
    assert!(!c.is_provider());released(&core);remote.close();
}

#[tokio::test]
async fn queued_frame_fits_charged_metadata_floor() {
    let(core,_provider,remote,_incoming)=fixture().await;let(c,_b,_incoming2)=connection(2);
    let future=c.register(&core,registration("measured-frame"),None);
    assert!(std::mem::size_of_val(&future)<=REGISTRATION_FRAME_CHARGE,
        "registration future frame exceeds reserved metadata charge");
    drop(future);released(&core);remote.close();
}

#[tokio::test]
async fn cancelled_caller_keeps_active_and_request_permits_until_identity_job_finishes() {
    let root=tempfile::tempdir().unwrap();
    let(core,provider,remote,_incoming)=fixture_at(Some(root.path().into())).await;
    crate::identity_commit::wait(provider.sync(&core,json!({"generation":provider.generation,
        "resources":[{"ref":"pane","incarnation":"A","kind":"terminal","state":"live"}],"final":true})).unwrap()).await.unwrap();
    remote.close();
    core.lock().unwrap().on_adapter_event("qa2",adapter::AdapterEvent::Connected(false,Some("fixture disconnected".into())));
    let(entered,arrived)=oneshot::channel();let entered=Arc::new(Mutex::new(Some(entered)));
    let(release,wait)=std::sync::mpsc::channel();let wait=Arc::new(Mutex::new(wait));
    core.lock().unwrap().set_identity_writer(Arc::new(move|path,data| {
        if let Some(entered)=entered.lock().unwrap().take(){let _=entered.send(());}
        wait.lock().unwrap().recv_timeout(Duration::from_secs(4)).expect("writer release missing");
        crate::store::write_atomic(path,data)
    }));
    let(c,_b,_incoming2)=connection(2);let request_core=core.clone();let request=c.clone();
    let task=tokio::spawn(async move {
        let mut p=registration("qa2");p["instance"]=json!("replacement");
        request.register(&request_core,p,None).await
    });
    tokio::time::timeout(Duration::from_secs(2),arrived).await.unwrap().unwrap();
    task.abort();assert!(task.await.unwrap_err().is_cancelled());
    let during={let c=core.lock().unwrap();
        (c.registration_slots.available_permits(),c.registration_requests.available_permits())};
    // Always finish actual I/O before the assertion, including on the expected RED source.
    release.send(()).unwrap();
    tokio::time::timeout(Duration::from_secs(2),async {
        while core.lock().unwrap().identity_pending_commits()!=0 {tokio::task::yield_now().await;}
    }).await.expect("identity job did not finish after writer release");
    core.lock().unwrap().set_identity_writer(Arc::new(crate::store::write_atomic));
    released(&core);
    assert_eq!(during,(7,REGISTRATION_REQUESTS-1),
        "caller cancellation released registration admission before its independent identity job finished");
}

#[tokio::test]
async fn post_admission_partial_identity_failure_is_never_relabelled_as_queue_unavailable() {
    let root=tempfile::tempdir().unwrap();
    let(core,provider,remote,_incoming)=fixture_at(Some(root.path().into())).await;
    // Give the real fixture provider a retained identity. Replacement registration must then
    // perform actual retirement persistence, not a no-change registration with no writer call.
    crate::identity_commit::wait(provider.sync(&core,json!({"generation":provider.generation,
        "resources":[{"ref":"pane","incarnation":"A","kind":"terminal","state":"live"}],"final":true})).unwrap()).await.unwrap();
    remote.close();
    core.lock().unwrap().on_adapter_event("qa2",adapter::AdapterEvent::Connected(false,Some("fixture disconnected".into())));
    let(entered,arrived)=oneshot::channel();let entered=Arc::new(Mutex::new(Some(entered)));
    let(release,wait)=std::sync::mpsc::channel();let wait=Arc::new(Mutex::new(wait));
    core.lock().unwrap().set_identity_writer(Arc::new(move|_,_| {
        if let Some(entered)=entered.lock().unwrap().take(){let _=entered.send(());}
        wait.lock().unwrap().recv_timeout(Duration::from_secs(4)).expect("writer release missing");
        Err(std::io::Error::other("admitted identity write failed before rename").into())
    }));
    let(c,_b,_incoming2)=connection(2);let request_core=core.clone();
    let task=tokio::spawn(async move {
        let mut p=registration("qa2");p["instance"]=json!("replacement");
        c.register(&request_core,p,None).await
    });
    tokio::time::timeout(Duration::from_secs(2),arrived).await.unwrap().unwrap();
    // The actual registration already entered identity preparation/I/O. Its result is not covered
    // by the earlier admission-only deadline, even when that duration elapses while I/O is pending.
    tokio::time::sleep(REGISTRATION_WAIT+Duration::from_millis(30)).await;
    assert!(!task.is_finished(),"partial work must not return a false not-admitted result");
    release.send(()).unwrap();
    let error=task.await.unwrap().unwrap_err();assert_eq!(error.kind(),"io");
    core.lock().unwrap().set_identity_writer(Arc::new(crate::store::write_atomic));
    released(&core);remote.close();
}
