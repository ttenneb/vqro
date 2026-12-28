//! Public provider reads must never consume the construction slots reserved for ordinary recovery.
use super::*;

pub(super) fn connection(id:u64,peer:Peer,wire:crate::provider_wire::Connection)->Arc<Conn> {
 Arc::new(Conn {id,peer,author:Mutex::new(format!("client:{id}")),actual_author:format!("client:test:{id}"),principal:Mutex::new(None),extension:Mutex::new(None),supervised:Mutex::new(None),host_context:Mutex::new(None),name_projection:AtomicU8::new(0),observation_mode:AtomicU8::new(0),observation:Mutex::new(None),streams:Mutex::new(HashMap::new()),next_stream:AtomicU64::new(1),subscribed:Mutex::new(false),requests:Arc::new(tokio::sync::Semaphore::new(crate::rpc::MAX_PENDING_CALLS)),control_requests:Arc::new(tokio::sync::Semaphore::new(crate::commit::CONTROL_REQUESTS)),mutations:Arc::new(tokio::sync::Semaphore::new(MUTATION_SLOTS)),wire,diagnostics:crate::event_log::Ingress::new(crate::event_log::Recorder::open(None,"0123456789abcdef0123456789abcdef",false))})
}
#[tokio::test]
async fn held_image_hash_keeps_hello_and_snapshot_responsive_with_unknown_build(){
 let(entered,started)=std::sync::mpsc::channel();let(release,gate)=std::sync::mpsc::channel();
 let pending=crate::build_identity::Pending::spawn(move||{entered.send(()).unwrap();gate.recv().unwrap();Ok("b".repeat(64))});
 started.recv_timeout(std::time::Duration::from_secs(1)).unwrap();
 let c=Core::with_build(crate::store::Store::in_memory(),None,"unused".into(),false,pending.clone()).unwrap();let core=Arc::new(Mutex::new(c));
 let(socket,_remote)=tokio::io::duplex(4096);let(reader,writer)=tokio::io::split(socket);let(peer,incoming)=Peer::spawn(reader,writer);
 let conn=connection(19,peer.clone(),crate::provider_wire::Connection::new(19,peer.clone()));
 for method in ["hello","workspace.snapshot"]{
  let reply=tokio::time::timeout(std::time::Duration::from_millis(250),dispatch(&core,&conn,method,json!({}))).await.unwrap().unwrap();
  let DispatchReply::Json(reply)=reply else{panic!("expected JSON")};assert!(reply.get("build").is_none());
 }
 release.send(()).unwrap();tokio::time::timeout(std::time::Duration::from_secs(1),async{while pending.known().is_none(){tokio::task::yield_now().await;}}).await.unwrap();
 for method in ["hello","workspace.snapshot"]{let DispatchReply::Json(reply)=dispatch(&core,&conn,method,json!({})).await.unwrap()else{panic!("expected JSON")};assert_eq!(reply["build"]["sha256"],"b".repeat(64));}
 peer.close();drop(incoming);
}

#[tokio::test]
async fn idle_connection_task_does_not_retain_the_large_ordered_dispatch_frame(){
 let core=Arc::new(Mutex::new(Core::new(crate::store::Store::in_memory(),None,"unused".into(),false).unwrap()));
 let(socket,_remote)=tokio::io::duplex(4096);let(reader,writer)=tokio::io::split(socket);let(peer,incoming)=Peer::spawn(reader,writer);
 let conn=connection(18,peer.clone(),crate::provider_wire::Connection::new(18,peer.clone()));
 let work=super::connection(core,conn,incoming);let bytes=std::mem::size_of_val(&work);
 eprintln!("long-lived connection task frame bytes={bytes}");
 // d66 was 50,448 bytes on 64-bit Linux. Inline durable-await dispatch grew
 // to 89,912 bytes per idle connection: about 23.7 MB at 600 providers.
 // This is a local frame guard, not a relaxed RSS or protocol limit.
 assert!(bytes<64*1024,"ordered dispatch must be boxed, not retained by every idle connection: {bytes} bytes");
 drop(work);peer.close();
}

#[tokio::test]
async fn provider_operational_list_and_snapshot_preserve_ordinary_recovery_pool() {
 let root=tempfile::tempdir().unwrap();let store=crate::store::Store::open_locked(root.path().join("workspace.json")).unwrap();
 let core=Arc::new(Mutex::new(Core::new(store,Some(root.path().into()),root.path().join("p"),false).unwrap()));
 {let mut c=core.lock().unwrap();let mut domain=c.operational.prepare("state","owner",None).unwrap();domain.register(crate::operational::Attribution {author:"ext:owner".into(),on_behalf_of:None,context:crate::principal::Attribution::default(),epoch:c.epoch.clone(),generation:1}).unwrap();c.operational.adopt(domain);}
 let(socket,_remote)=tokio::io::duplex(65536);let(reader,writer)=tokio::io::split(socket);let(peer,_incoming)=Peer::spawn(reader,writer);
 let wire=crate::provider_wire::Connection::new(17,peer.clone());wire.hello().unwrap();
 let registration=wire.register(&core,json!({"name":"pool-provider","role":"backend","instance":"pool-test","software":{"name":"pool-test","version":"0"},"provider_version":"0","capabilities":{},"limits":{"max_streams":1,"stream_window_bytes":65536}}),None).await.unwrap();
 let provider=connection(17,peer.clone(),wire);
 let ordinary=connection(18,peer.clone(),crate::provider_wire::Connection::new(18,peer.clone()));
 let(ordinary_slots,provider_slots)={let c=core.lock().unwrap();(c.snapshot_slots.clone(),c.provider_snapshot_slots.clone())};
 let held=ordinary_slots.clone().acquire_many_owned(2).await.unwrap();
 assert!(dispatch(&core,&provider,"workspace.snapshot",json!({"generation":registration["generation"]})).await.is_ok());
 for method in ["operational.list","operational.snapshot"] {
  let result=dispatch(&core,&provider,method,json!({"domain":"state","generation":registration["generation"]})).await;
  assert!(result.is_ok(),"{method} must route provider reads away from occupied ordinary slots: {result:?}");
 }
 drop(held);
 for method in ["workspace.snapshot","operational.list","operational.snapshot"] {
  let held=provider_slots.clone().acquire_many_owned(2).await.unwrap();
  let mut waiting=Box::pin(dispatch(&core,&provider,method,json!({"domain":"state","generation":registration["generation"]})));
  assert!(poll_once(waiting.as_mut()).await.is_pending());
  assert_eq!(ordinary_slots.available_permits(),2,"provider wait must not hold an ordinary recovery slot");
  assert!(dispatch(&core,&ordinary,method,json!({"domain":"state"})).await.is_ok(),"ordinary recovery must remain available");
  drop(held);assert!(waiting.await.is_ok());
 }
 peer.close();
}

async fn poll_once<F:std::future::Future+?Sized>(mut future:std::pin::Pin<&mut F>)->std::task::Poll<F::Output> {
 std::future::poll_fn(|cx|std::task::Poll::Ready(future.as_mut().poll(cx))).await
}

#[tokio::test]
async fn cancelled_snapshot_waiters_leave_fifo_without_leaking_a_permit() {
 let root=tempfile::tempdir().unwrap();let store=crate::store::Store::open_locked(root.path().join("workspace.json")).unwrap();
 let core=Arc::new(Mutex::new(Core::new(store,Some(root.path().into()),root.path().join("p"),false).unwrap()));
 {let mut c=core.lock().unwrap();let mut domain=c.operational.prepare("state","owner",None).unwrap();domain.register(crate::operational::Attribution {author:"ext:owner".into(),on_behalf_of:None,context:crate::principal::Attribution::default(),epoch:c.epoch.clone(),generation:1}).unwrap();c.operational.adopt(domain);}
 let(socket,_remote)=tokio::io::duplex(65536);let(reader,writer)=tokio::io::split(socket);let(peer,_incoming)=Peer::spawn(reader,writer);
 let ordinary=connection(18,peer.clone(),crate::provider_wire::Connection::new(18,peer.clone()));
 let slots=core.lock().unwrap().snapshot_slots.clone();
 for method in ["workspace.snapshot","operational.snapshot","operational.list"] {
  let held_one=slots.clone().acquire_owned().await.unwrap();let held_two=slots.clone().acquire_owned().await.unwrap();
  let(socket,_closed_remote)=tokio::io::duplex(65536);let(reader,writer)=tokio::io::split(socket);let(closed_peer,_closed_incoming)=Peer::spawn(reader,writer);
  let closing=connection(19,closed_peer.clone(),crate::provider_wire::Connection::new(19,closed_peer.clone()));
  let mut first=Box::pin(dispatch(&core,&ordinary,method,json!({"domain":"state"})));
  let mut cancelled=Box::pin(dispatch(&core,&ordinary,method,json!({"domain":"state"})));
  let mut disconnected=Box::pin(dispatch(&core,&closing,method,json!({"domain":"state"})));
  let mut last=Box::pin(dispatch(&core,&ordinary,method,json!({"domain":"state"})));
  // Explicit polling establishes the exact FIFO order without timing or scheduler assumptions.
  for call in [&mut first,&mut cancelled,&mut disconnected,&mut last] {assert!(poll_once(call.as_mut()).await.is_pending());}
  tokio::time::pause();tokio::time::advance(std::time::Duration::from_millis(1100)).await;
  // Crossing the slow-diagnostic threshold must not requeue anyone at the tail.
  for call in [&mut first,&mut cancelled,&mut disconnected,&mut last] {assert!(poll_once(call.as_mut()).await.is_pending());}
  tokio::time::resume();
  drop(cancelled);closed_peer.close();
  let result=poll_once(disconnected.as_mut()).await;
  assert!(matches!(result,std::task::Poll::Ready(Err(ref error)) if error.kind()=="disconnected"),"closed connection must cancel its queued {method}: {result:?}");
  drop(disconnected);drop(held_one);
  assert!(poll_once(last.as_mut()).await.is_pending(),"a later caller cannot bypass the first queued waiter");
  assert!(first.await.is_ok());assert!(last.await.is_ok());
  assert_eq!(slots.available_permits(),1,"cancelled middle waiters must neither consume nor leak a permit");
  drop(held_two);assert_eq!(slots.available_permits(),2);
 }
 peer.close();
}

#[tokio::test]
async fn queued_operational_reads_validate_revision_and_capture_only_after_admission() {
 let root=tempfile::tempdir().unwrap();let store=crate::store::Store::open_locked(root.path().join("workspace.json")).unwrap();
 let core=Arc::new(Mutex::new(Core::new(store,Some(root.path().into()),root.path().join("p"),false).unwrap()));
 let register=|c:&mut Core| {
  let mut domain=c.operational.prepare("state","owner",None).unwrap();
  domain.register(crate::operational::Attribution {author:"ext:owner".into(),on_behalf_of:None,context:crate::principal::Attribution::default(),epoch:c.epoch.clone(),generation:1}).unwrap();c.operational.adopt(domain);
 };
 register(&mut core.lock().unwrap());
 let(socket,_remote)=tokio::io::duplex(65536);let(reader,writer)=tokio::io::split(socket);let(peer,_incoming)=Peer::spawn(reader,writer);
 let ordinary=connection(18,peer.clone(),crate::provider_wire::Connection::new(18,peer.clone()));
 let slots=core.lock().unwrap().snapshot_slots.clone();let held=slots.acquire_many_owned(2).await.unwrap();
 let mut snapshot=Box::pin(dispatch(&core,&ordinary,"operational.snapshot",json!({"domain":"state","revision":0})));
 let mut page=Box::pin(dispatch(&core,&ordinary,"operational.list",json!({"domain":"state","revision":0})));
 let mut latest=Box::pin(dispatch(&core,&ordinary,"operational.snapshot",json!({"domain":"state"})));
 for call in [&mut snapshot,&mut page,&mut latest] {assert!(poll_once(call.as_mut()).await.is_pending());}
 let seq={let mut c=core.lock().unwrap();register(&mut c);c.emit("fixture",Value::Null);c.seq};
 drop(held);
 assert_eq!(snapshot.await.unwrap_err().kind(),"conflict");assert_eq!(page.await.unwrap_err().kind(),"conflict");
 let DispatchReply::Snapshot(snapshot)=latest.await.unwrap() else {panic!("snapshot reply")};
 let value=serde_json::to_value(snapshot).unwrap();assert_eq!(value["revision"],1);assert_eq!(value["seq"],seq);
 peer.close();
}

/// Unblocks workers even if an assertion fails; no sleeping worker can hang runtime teardown.
struct EncodeRelease(Arc<(Mutex<bool>,std::sync::Condvar)>);
impl EncodeRelease {
 fn release(&self) {let(lock,wake)=&*self.0;*lock.lock().unwrap()=true;wake.notify_all();}
}
impl Drop for EncodeRelease {fn drop(&mut self){self.release();}}

#[tokio::test]
async fn startup_operational_reads_queue_behind_slow_workspace_encodes_without_busy_crashes() {
 let root=tempfile::tempdir().unwrap();let store=crate::store::Store::open_locked(root.path().join("workspace.json")).unwrap();
 let core=Arc::new(Mutex::new(Core::new(store,Some(root.path().into()),root.path().join("p"),false).unwrap()));
 let entered=Arc::new(tokio::sync::Semaphore::new(0));
 let release=EncodeRelease(Arc::new((Mutex::new(false),std::sync::Condvar::new())));
 {
  let mut c=core.lock().unwrap();
  for name in ["restore","agent-restore"] {
   let mut domain=c.operational.prepare(name,name,None).unwrap();
   domain.register(crate::operational::Attribution {author:format!("ext:{name}"),on_behalf_of:None,context:crate::principal::Attribution::default(),epoch:c.epoch.clone(),generation:1}).unwrap();c.operational.adopt(domain);
  }
  let(entered,gate)=(entered.clone(),release.0.clone());
  c.snapshot_encode_hook=Some(Arc::new(move|| {
   entered.add_permits(1);
   let(lock,wake)=&*gate;let mut ready=lock.lock().unwrap();while !*ready {ready=wake.wait(ready).unwrap();}
  }));
 }
 let(socket,_remote)=tokio::io::duplex(65536);let(reader,writer)=tokio::io::split(socket);let(peer,_incoming)=Peer::spawn(reader,writer);
 let ordinary=connection(18,peer.clone(),crate::provider_wire::Connection::new(18,peer.clone()));
 let mut workers=Vec::new();
 for _ in 0..2 {
  let(core,conn)=(core.clone(),ordinary.clone());workers.push(tokio::spawn(async move {dispatch(&core,&conn,"workspace.snapshot",json!({})).await}));
 }
 // Both real dispatch workers own a permit and are inside their injected slow encode.
 tokio::time::timeout(std::time::Duration::from_secs(5),entered.acquire_many(2)).await.unwrap().unwrap().forget();
 let slots=core.lock().unwrap().snapshot_slots.clone();assert_eq!(slots.available_permits(),0);
 let cancelled_worker=workers.remove(0);cancelled_worker.abort();assert!(cancelled_worker.await.unwrap_err().is_cancelled());
 assert_eq!(slots.available_permits(),0,"cancelling a receipt cannot release its still-running blocking encode");
 let mut startup=Vec::new();
 for name in ["restore","agent-restore"] {
  startup.push(Box::pin(dispatch(&core,&ordinary,"operational.snapshot",json!({"domain":name}))));
 }
 let mut list=Box::pin(dispatch(&core,&ordinary,"operational.list",json!({"domain":"restore"})));
 let mut resyncs=Vec::new();
 for _ in 0..8 {resyncs.push(Box::pin(dispatch(&core,&ordinary,"workspace.snapshot",json!({}))));}
 // Each dispatch's first suspension is construction admission. Polling every future
 // to Pending is an explicit per-request queue barrier, not a scheduler-progress guess.
 for call in startup.iter_mut().chain([&mut list]).chain(resyncs.iter_mut()) {
  assert!(poll_once(call.as_mut()).await.is_pending(),"every reader must enter construction admission before clock advance");
 }
 tokio::time::pause();tokio::time::advance(std::time::Duration::from_millis(300)).await;
 for call in &mut startup {assert!(poll_once(call.as_mut()).await.is_pending(),"startup operational.snapshot must wait its turn, not throw construction busy after 250 ms");}
 assert!(poll_once(list.as_mut()).await.is_pending(),"operational pages share the same admission contract");
 for call in &mut resyncs {assert!(poll_once(call.as_mut()).await.is_pending(),"client/extension resyncs must queue rather than amplify the startup burst");}
 assert_eq!(slots.available_permits(),0,"slow encode workers retain both construction permits");
 tokio::time::resume();release.release();
 for call in workers {assert!(tokio::time::timeout(std::time::Duration::from_secs(5),call).await.unwrap().unwrap().is_ok());}
 for call in startup.into_iter().chain([list]).chain(resyncs) {
  assert!(tokio::time::timeout(std::time::Duration::from_secs(5),call).await.unwrap().is_ok());
 }
 assert_eq!(slots.available_permits(),2);peer.close();
}
