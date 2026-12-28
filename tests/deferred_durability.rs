//! Deferred workspace state still uses fully durable, ordered atomic replacement.
//! Every server, child and file belongs to a private fixture; no execution backend is started.
#![cfg(unix)]
use std::{path::PathBuf, sync::{Arc,Condvar,Mutex,atomic::{AtomicBool,Ordering}}, time::Duration};
use serde_json::{json,Value};
use vqro::{client,core::Shared,rpc::Peer,server::{self,Backend},store};

const DEADLINE:Duration=Duration::from_secs(10);
const INDEX:&str="doc/vqro/extension-names";
fn names()->Value {json!({"version":1,"entries":[{"id":"public-agent","backing":"old-agent","aliases":["old-agent"]}]})}
fn declaration(extra:i64)->Value {json!({"argv":["never-run-fixture"],"enabled":false,"extra":extra})}
fn set(key:&str,value:Value)->Value {json!({"op":"set","key":key,"value":value})}
struct Gate {entered:tokio::sync::Notify,persisted:tokio::sync::Notify,released:Mutex<bool>,wake:Condvar,armed:AtomicBool}
impl Gate {
    fn new()->Arc<Self> {Arc::new(Self {entered:tokio::sync::Notify::new(),persisted:tokio::sync::Notify::new(),released:Mutex::new(false),wake:Condvar::new(),armed:AtomicBool::new(true)})}
    fn writer(self:&Arc<Self>)->store::DurableWriter {
        let gate=self.clone();Arc::new(move|path,bytes| {
            let result=store::write_atomic_with_file_sync(path,bytes,|file| {
                if gate.armed.swap(false,Ordering::SeqCst) {
                    gate.entered.notify_one();let mut open=gate.released.lock().unwrap();
                    while !*open {open=gate.wake.wait(open).unwrap();}
                }
                file.sync_all()
            });
            // The replacement, including parent-directory sync, is complete before this signal.
            if result.is_ok() {gate.persisted.notify_one();}result
        })
    }
    fn release(&self) {*self.released.lock().unwrap()=true;self.wake.notify_all();}
}
struct Fixture {core:Shared,peer:Peer,events:vqro::rpc::IncomingReceiver,gate:Arc<Gate>,path:PathBuf,_root:tempfile::TempDir}
impl Fixture {
    async fn new()->Self {
        let root=tempfile::Builder::new().prefix("vd").tempdir().unwrap();
        let path=root.path().join("state/workspace.json");let socket=root.path().join("s");
        let core=server::start(socket.clone(),root.path().join("state"),true,Backend::Fake,None).unwrap();
        let gate=Gate::new();core.lock().unwrap().configure_workspace_writer(gate.writer()).unwrap();
        let(peer,events,_)=client::connect_as(&socket,"deferred-test","owner").await.unwrap();
        Self {core,peer,events,gate,path,_root:root}
    }
    async fn apply(&self,key:&str,value:i64,durability:&str)->Value {
        tokio::time::timeout(DEADLINE,self.peer.call("workspace.apply",change(key,value,durability))).await.expect("apply stalled").unwrap()
    }
    async fn stop(&self) {tokio::time::timeout(DEADLINE,server::shutdown(&self.core)).await.expect("shutdown stalled");}
    fn reload(&self)->store::Store {store::Store::open(self.path.clone()).unwrap()}
}
impl Drop for Fixture {fn drop(&mut self) {self.gate.release();}}
fn change(key:&str,value:i64,durability:&str)->Value {json!({"durability":durability,"ops":[{"op":"set","key":key,"value":value}],"note":"private durability regression"})}
async fn indexed_fixture()->Fixture {
    let f=Fixture::new().await;f.gate.armed.store(false,Ordering::SeqCst);
    f.peer.call("workspace.apply",json!({"ops":[set("extension/old-agent",declaration(0)),set(INDEX,names())]})).await.unwrap();
    f.gate.armed.store(true,Ordering::SeqCst);f
}
async fn canonical_peer(f:&Fixture)->Peer {
    client::connect_with(&f._root.path().join("s"),json!({"client":"canonical-durability-test","identity":vqro::principal::Identity::Principal {principal:"owner".into()},"features":["extension-names@1"]})).await.unwrap().0
}

#[tokio::test(flavor="multi_thread",worker_threads=2)]
async fn deferred_returns_and_publishes_while_fsync_blocks_but_durable_waits() {
    let mut f=Fixture::new().await;
    f.peer.call("events.subscribe",json!({"types":["entries"]})).await.unwrap();
    let receipt=tokio::time::timeout(DEADLINE,f.apply("doc/a",1,"deferred")).await.expect("deferred caller waited for fsync");
    assert_eq!(receipt["durability"],"deferred");
    tokio::time::timeout(DEADLINE,f.gate.entered.notified()).await.unwrap();
    let snapshot=f.peer.call("workspace.snapshot",json!({})).await.unwrap();
    assert_eq!(snapshot["entries"]["doc/a"]["value"],1);
    let published=tokio::time::timeout(DEADLINE,async {loop {
        if let Some(vqro::rpc::Incoming::Notification {method,params})=f.events.recv().await {
            if method=="event" && params["type"]=="entries" {break params["data"]["txn"].clone();}
        }
    }}).await.expect("deferred publication waited for storage");
    assert_eq!(published,receipt["txn"]);
    let history=f.peer.call("workspace.history",json!({"limit":1})).await.unwrap();
    assert_eq!(history["txns"][0]["id"],receipt["txn"]);
    assert!(!f.reload().entries().contains_key("doc/a"),"unflushed state is not durable");
    // Another deferred transaction must not queue behind an in-flight background fsync.
    f.apply("doc/c",3,"deferred").await;
    let peer=f.peer.clone();let durable=tokio::spawn(async move {peer.call("workspace.apply",change("doc/b",2,"durable")).await});
    tokio::time::timeout(DEADLINE,async {while f.core.lock().unwrap().workspace_pending_commits()!=1 {tokio::task::yield_now().await;}}).await.unwrap();
    assert!(!durable.is_finished(),"queued durable reply preceded release of the earlier fsync");
    f.gate.release();let reply=durable.await.unwrap().unwrap();assert_eq!(reply["durability"],"durable");
    f.stop().await;
    let state=f.reload();for(key,value)in [("doc/a",1),("doc/b",2),("doc/c",3)] {assert_eq!(state.entries()[key].value,value);}
}

#[tokio::test(flavor="multi_thread",worker_threads=2)]
async fn invalid_cas_rejects_while_background_writer_is_held() {
    let f=Fixture::new().await;f.apply("doc/validation",1,"deferred").await;
    tokio::time::timeout(DEADLINE,f.gate.entered.notified()).await.unwrap();
    // core-protocol.md:764-787 and c's owner contract: pure candidate validation is
    // not a physical write. This is an ordering proof, not a machine-speed threshold.
    let error=tokio::time::timeout(DEADLINE,f.peer.call("workspace.apply",json!({"ops":[
        {"op":"set","key":"doc/validation","value":2,"expect":0}
    ]}))).await.expect("invalid CAS waited for held background IO").unwrap_err();
    assert_eq!(error.kind(),"conflict");assert!(!*f.gate.released.lock().unwrap());
    assert_eq!(f.peer.call("workspace.get",json!({"key":"doc/validation"})).await.unwrap()["value"],1);
    f.gate.release();f.stop().await;
}

#[tokio::test(flavor="multi_thread",worker_threads=2)]
async fn default_durable_receipt_waits_at_the_injected_file_sync_barrier() {
    let f=Fixture::new().await;let peer=f.peer.clone();
    let durable=tokio::spawn(async move {
        let mut p=change("doc/default",1,"durable");p.as_object_mut().unwrap().remove("durability");
        peer.call("workspace.apply",p).await
    });
    // Unlike a negative timeout, this rendezvous proves the durable request actually entered
    // the blocked file-sync stage before inspecting its receipt and unpublished candidate.
    tokio::time::timeout(DEADLINE,f.gate.entered.notified()).await.unwrap();
    assert!(!durable.is_finished());
    assert!(f.peer.call("workspace.get",json!({"key":"doc/default"})).await.unwrap().is_null());
    f.gate.release();assert_eq!(durable.await.unwrap().unwrap()["durability"],"durable");f.stop().await;
}

#[tokio::test(flavor="multi_thread",worker_threads=2)]
async fn undo_of_a_pending_deferred_transaction_cannot_be_overwritten_by_its_flush() {
    let f=Fixture::new().await;let a=f.apply("doc/a",1,"deferred").await;
    tokio::time::timeout(DEADLINE,f.gate.entered.notified()).await.unwrap();
    let peer=f.peer.clone();let undo=tokio::spawn(async move {peer.call("workspace.revert",json!({"txn":a["txn"]})).await});
    tokio::time::timeout(DEADLINE,async {while f.core.lock().unwrap().workspace_pending_commits()!=1 {tokio::task::yield_now().await;}}).await.unwrap();
    f.gate.release();undo.await.unwrap().unwrap();f.stop().await;
    assert!(!f.reload().entries().contains_key("doc/a"));
}

#[tokio::test(flavor="multi_thread",worker_threads=2)]
async fn deferred_then_durable_reload_includes_both_and_undo_works() {
    let f=Fixture::new().await;f.gate.release();
    let a=f.apply("doc/a",1,"deferred").await;
    f.apply("doc/b",2,"durable").await;
    assert_eq!(f.reload().entries()["doc/a"].value,1);assert_eq!(f.reload().entries()["doc/b"].value,2);
    let undo=f.peer.call("workspace.revert",json!({"txn":a["txn"]})).await.unwrap();
    assert!(undo["txn"].as_u64().unwrap()>a["txn"].as_u64().unwrap());
    let state=f.reload();assert!(!state.entries().contains_key("doc/a"));assert_eq!(state.entries()["doc/b"].value,2);
    f.stop().await;
}

#[tokio::test(flavor="multi_thread",worker_threads=2)]
async fn shutdown_flushes_latest_coalesced_deferred_state() {
    let f=Fixture::new().await;
    f.apply("doc/a",1,"deferred").await;
    tokio::time::timeout(DEADLINE,f.gate.entered.notified()).await.unwrap();
    f.apply("doc/a",2,"deferred").await;
    let lifetime=f.core.lock().unwrap().shutdown.clone();
    let core=f.core.clone();let stopping=tokio::spawn(async move {server::shutdown(&core).await});
    tokio::time::timeout(DEADLINE,lifetime.requested()).await.unwrap();
    assert!(!stopping.is_finished(),"shutdown finished with a blocked deferred fsync");
    f.gate.release();tokio::time::timeout(DEADLINE,stopping).await.unwrap().unwrap();
    assert_eq!(f.reload().entries()["doc/a"].value,2);
}

#[tokio::test(flavor="multi_thread",worker_threads=2)]
async fn unknown_durability_is_invalid_and_default_reports_durable() {
    let f=Fixture::new().await;f.gate.release();
    for invalid in [json!("later"),json!(null),json!(false),json!(42)] {
        let mut p=change("doc/rejected",1,"durable");p["durability"]=invalid;
        assert_eq!(f.peer.call("workspace.apply",p).await.unwrap_err().kind(),"invalid");
    }
    assert!(f.peer.call("workspace.get",json!({"key":"doc/rejected"})).await.unwrap().is_null());
    let mut p=change("doc/default",2,"durable");p.as_object_mut().unwrap().remove("durability");
    assert_eq!(f.peer.call("workspace.apply",p).await.unwrap()["durability"],"durable");f.stop().await;
}

#[tokio::test(flavor="multi_thread",worker_threads=2)]
async fn failed_background_flush_notifies_client_and_next_durable_change_includes_state() {
    let mut f=Fixture::new().await;
    let fail=Arc::new(AtomicBool::new(true));
    f.core.lock().unwrap().configure_workspace_writer(Arc::new({let fail=fail.clone();move|path,bytes| {
        if fail.load(Ordering::SeqCst) {return Err(std::io::Error::other("injected view-state write failure").into());}
        store::write_atomic(path,bytes)
    }})).unwrap();
    f.peer.call("events.subscribe",json!({"types":["notify"]})).await.unwrap();
    f.apply("doc/a",1,"deferred").await;
    let notice=tokio::time::timeout(DEADLINE,async {loop {
        if let Some(vqro::rpc::Incoming::Notification {method,params})=f.events.recv().await {
            if method=="event" && params["type"]=="notify" {break params;}
        }
    }}).await.expect("background flush failure was not reported to the client");
    assert!(notice["data"]["text"].as_str().unwrap().contains("could not save view state"));
    assert_eq!(notice["data"]["style"],"warn");assert!(!f.reload().entries().contains_key("doc/a"));
    fail.store(false,Ordering::SeqCst);f.apply("doc/b",2,"durable").await;
    assert_eq!(f.reload().entries()["doc/a"].value,1);assert_eq!(f.reload().entries()["doc/b"].value,2);f.stop().await;
}

// This exact test is launched as a disposable child by crash_before_flush below.
#[tokio::test(flavor="multi_thread",worker_threads=2)]
async fn crash_fixture_child() {
    let Some(root)=std::env::var_os("VQRO_DEFERRED_CRASH_ROOT") else {return;};let root=PathBuf::from(root);
    let socket=root.join("s");let core=server::start(socket.clone(),root.join("state"),true,Backend::Fake,None).unwrap();
    let armed=Arc::new(AtomicBool::new(false));
    core.lock().unwrap().configure_workspace_writer(Arc::new({let root=root.clone();let armed=armed.clone();move|path,bytes|store::write_atomic_with_file_sync(path,bytes,|file| {
        if armed.load(Ordering::SeqCst) {
            std::fs::write(root.join("in-sync"),b"blocked before file sync").unwrap();
            loop {std::thread::park();}
        }
        file.sync_all()
    })})).unwrap();
    let(peer,_incoming,_)=client::connect_as(&socket,"crash-test","owner").await.unwrap();
    if std::env::var("VQRO_DEFERRED_CRASH_NAMES").as_deref()==Ok("1") {
        peer.call("workspace.apply",json!({"ops":[set("extension/old-agent",declaration(0)),set(INDEX,names())]})).await.unwrap();
    }
    peer.call("workspace.apply",change("doc/durable",1,"durable")).await.unwrap();
    std::fs::write(root.join("before-deferred"),std::fs::read(root.join("state/workspace.json")).unwrap()).unwrap();
    armed.store(true,Ordering::SeqCst);
    let reply=peer.call("workspace.apply",change("doc/deferred",2,"deferred")).await.unwrap();assert_eq!(reply["durability"],"deferred");
    tokio::time::timeout(DEADLINE,async {while !root.join("in-sync").exists() {tokio::task::yield_now().await;}}).await.unwrap();
    std::fs::write(root.join("ack"),b"deferred transaction acknowledged while fsync blocked").unwrap();
    std::future::pending::<()>().await;
}

#[test]
fn crash_before_flush_loses_only_deferred_changes() {check_crash_before_flush(false);}
#[test]
fn crash_before_flush_preserves_durable_name_index_and_declaration() {check_crash_before_flush(true);}
fn check_crash_before_flush(indexed:bool) {
    let root=tempfile::Builder::new().prefix("vdc").tempdir().unwrap();
    let mut child=std::process::Command::new(std::env::current_exe().unwrap()).args(["--exact","crash_fixture_child","--nocapture"])
        .env("VQRO_DEFERRED_CRASH_ROOT",root.path()).env("VQRO_DEFERRED_CRASH_NAMES",if indexed {"1"}else{"0"}).stdout(std::process::Stdio::null()).stderr(std::process::Stdio::null()).spawn().unwrap();
    struct Kill<'a> {process:&'a mut std::process::Child,reaped:bool}
    impl Drop for Kill<'_> {fn drop(&mut self) {if !self.reaped {let _=self.process.kill();let _=self.process.wait();}}}
    let mut child=Kill {process:&mut child,reaped:false};let until=std::time::Instant::now()+DEADLINE;
    while !root.path().join("ack").exists() {
        assert!(std::time::Instant::now()<until,"child never acknowledged deferred state");
        assert!(child.process.try_wait().unwrap().is_none(),"child exited before crash");std::thread::sleep(Duration::from_millis(5));
    }
    child.process.kill().unwrap();child.process.wait().unwrap();child.reaped=true;
    let state=store::Store::open(root.path().join("state/workspace.json")).unwrap();
    assert_eq!(state.entries()["doc/durable"].value,1);assert!(!state.entries().contains_key("doc/deferred"));
    assert_eq!(state.history(10).iter().filter(|txn|txn.note.as_deref()==Some("private durability regression")).count(),1);
    assert_eq!(std::fs::read(root.path().join("state/workspace.json")).unwrap(),std::fs::read(root.path().join("before-deferred")).unwrap(),"crash must retain the exact last durable snapshot, including index versions/history");
    if indexed {
        assert_eq!(state.entries()[INDEX].value,names());
        assert_eq!(state.entries()["extension/old-agent"].value,declaration(0));
        assert!(!state.entries().contains_key("extension/public-agent"));
        assert_eq!(vqro::extension_names::Index::read(state.entries()).unwrap().key("extension/public-agent"),"extension/old-agent");
    }
}

#[tokio::test(flavor="multi_thread",worker_threads=2)]
async fn deferred_rejects_identity_writes_atomically_without_upgrading() {
    let f=indexed_fixture().await;f.gate.release();let canonical=canonical_peer(&f).await;
    let before=f.peer.call("workspace.snapshot",json!({})).await.unwrap()["entries"].clone();
    let history=f.peer.call("workspace.history",json!({"limit":20})).await.unwrap();
    let disk=std::fs::read(&f.path).unwrap();let mut renamed=names();renamed["entries"][0]["id"]=json!("renamed-agent");
    for peer in [&f.peer,&canonical] {
        for ops in [
            vec![set(INDEX,renamed.clone())],vec![json!({"op":"delete","key":INDEX})],
            vec![set("extension/public-agent",declaration(1))],vec![json!({"op":"delete","key":"extension/old-agent"})],
            vec![set("extension/new-agent",declaration(2))],
            vec![set("doc/navigation/active",json!(1)),set("extension/public-agent",declaration(3))],
        ] {
            let error=peer.call("workspace.apply",json!({"durability":"deferred","ops":ops})).await.unwrap_err();
            assert_eq!(error.kind(),"invalid");assert!(error.message.contains("extension declarations and names are always durable"),"{error:?}");
            assert_eq!(f.peer.call("workspace.snapshot",json!({})).await.unwrap()["entries"],before);
            assert_eq!(f.peer.call("workspace.history",json!({"limit":20})).await.unwrap(),history);
            assert_eq!(std::fs::read(&f.path).unwrap(),disk,"rejection must not silently persist or adopt");
        }
    }
    f.stop().await;
}

#[tokio::test(flavor="multi_thread",worker_threads=2)]
async fn alias_preconditions_cas_and_result_validation_are_shared_by_both_lanes() {
    let f=indexed_fixture().await;f.gate.release();let canonical=canonical_peer(&f).await;
    let entry=canonical.call("workspace.get",json!({"key":"extension/public-agent"})).await.unwrap();
    for durability in ["durable","deferred"] {
        let mut request=change("doc/navigation/active",1,durability);
        request["preconditions"]=json!([{"key":"extension/public-agent","expect":0}]);
        assert_eq!(canonical.call("workspace.apply",request.clone()).await.unwrap_err().kind(),"conflict");
        request["preconditions"]=json!([{"key":"extension/public-agent","expect":entry["version"]},{"key":"extension/old-agent","expect":0}]);
        assert_eq!(canonical.call("workspace.apply",request.clone()).await.unwrap_err().kind(),"invalid");
        assert!(canonical.call("workspace.get",json!({"key":"doc/navigation/active"})).await.unwrap().is_null());
        // Duplicated aliases and invalid resulting indexes reject before adoption in either lane.
        assert_eq!(canonical.call("workspace.apply",json!({"durability":durability,"ops":[set("extension/old-agent",declaration(2)),set("extension/public-agent",declaration(3))]})).await.unwrap_err().kind(),"invalid");
        assert_eq!(canonical.call("workspace.apply",json!({"durability":durability,"ops":[set(INDEX,json!({"version":99,"entries":[]}))]})).await.unwrap_err().kind(),"invalid");
        request["preconditions"]=json!([{"key":"extension/public-agent","expect":entry["version"]}]);
        let reply=canonical.call("workspace.apply",request.clone()).await.unwrap();
        assert_eq!(reply["durability"],durability);assert_eq!(reply["changes"][0]["key"],"doc/navigation/active");
        let snapshot=canonical.call("workspace.snapshot",json!({})).await.unwrap();
        assert_eq!(snapshot["entries"]["extension/public-agent"],entry);assert!(snapshot["entries"].get("extension/old-agent").is_none());
        let current=canonical.call("workspace.get",json!({"key":"doc/navigation/active"})).await.unwrap();
        request["ops"][0]["expect"]=json!(0);
        assert_eq!(canonical.call("workspace.apply",request).await.unwrap_err().kind(),"conflict");
        assert_eq!(canonical.call("workspace.get",json!({"key":"doc/navigation/active"})).await.unwrap(),current);
        canonical.call("workspace.revert",json!({"txn":reply["txn"]})).await.unwrap();
    }
    // The durable lane also reports the canonical key for a real identity mutation.
    let reply=canonical.call("workspace.apply",json!({"ops":[set("extension/public-agent",declaration(4))]})).await.unwrap();
    assert_eq!(reply["durability"],"durable");assert_eq!(reply["changes"][0]["key"],"extension/public-agent");
    let undo=canonical.call("workspace.revert",json!({"txn":reply["txn"]})).await.unwrap();
    assert_eq!(undo["changes"][0]["key"],"extension/public-agent");
    assert_eq!(f.reload().entries()["extension/old-agent"].value,declaration(0));assert_eq!(f.reload().entries()[INDEX].value,names());
    f.stop().await;
}

#[tokio::test(flavor="multi_thread",worker_threads=2)]
async fn durable_index_is_in_deferred_snapshot_and_durable_undo_beats_pending_flush() {
    let f=indexed_fixture().await;let canonical=canonical_peer(&f).await;
    let reply=canonical.call("workspace.apply",change("doc/navigation/active",1,"deferred")).await.unwrap();
    assert_eq!(reply["durability"],"deferred");assert_eq!(reply["changes"][0]["key"],"doc/navigation/active");
    tokio::time::timeout(DEADLINE,f.gate.entered.notified()).await.unwrap();
    assert_eq!(f.reload().entries()[INDEX].value,names());assert!(!f.reload().entries().contains_key("doc/navigation/active"));
    let snapshot=canonical.call("workspace.snapshot",json!({})).await.unwrap();
    assert_eq!(snapshot["entries"][INDEX]["value"],names());assert_eq!(snapshot["entries"]["extension/public-agent"]["value"],declaration(0));
    assert_eq!(snapshot["entries"]["doc/navigation/active"]["value"],1);
    let undo=tokio::spawn(async move {canonical.call("workspace.revert",json!({"txn":reply["txn"]})).await});
    tokio::time::timeout(DEADLINE,async {while f.core.lock().unwrap().workspace_pending_commits()!=1 {tokio::task::yield_now().await;}}).await.unwrap();
    assert!(!undo.is_finished(),"undo must wait for the shared durable writer gate");f.gate.release();
    let reverted=tokio::time::timeout(DEADLINE,undo).await.unwrap().unwrap().unwrap();assert_eq!(reverted["changes"][0]["key"],"doc/navigation/active");
    let state=f.reload();assert_eq!(state.entries()[INDEX].value,names());assert_eq!(state.entries()["extension/old-agent"].value,declaration(0));
    assert!(!state.entries().contains_key("doc/navigation/active"));assert!(!state.entries().contains_key("extension/public-agent"));
    f.stop().await;
}

#[tokio::test(flavor="multi_thread",worker_threads=2)]
async fn deferred_flush_contains_the_preceding_durable_index_without_undo_repair() {
    let f=indexed_fixture().await;let canonical=canonical_peer(&f).await;
    // Consume the setup write's completion, not the upcoming navigation flush's signal.
    tokio::time::timeout(DEADLINE,f.gate.persisted.notified()).await.unwrap();
    let reply=canonical.call("workspace.apply",change("doc/navigation/active",1,"deferred")).await.unwrap();
    assert_eq!(reply["durability"],"deferred");assert_eq!(reply["changes"][0]["key"],"doc/navigation/active");
    tokio::time::timeout(DEADLINE,f.gate.entered.notified()).await.unwrap();f.gate.release();
    tokio::time::timeout(DEADLINE,f.gate.persisted.notified()).await.expect("background replacement never completed");
    {
        // Check BEFORE shutdown: its final flush must not repair a skipped/broken background snapshot.
        let flushed=f.reload();assert_eq!(flushed.entries()[INDEX].value,names());
        assert_eq!(flushed.entries()["extension/old-agent"].value,declaration(0));
        assert_eq!(flushed.entries()["doc/navigation/active"].value,1);assert!(!flushed.entries().contains_key("extension/public-agent"));
    }
    f.stop().await;
    let state=f.reload();assert_eq!(state.entries()[INDEX].value,names());assert_eq!(state.entries()["extension/old-agent"].value,declaration(0));
    assert_eq!(state.entries()["doc/navigation/active"].value,1);assert!(!state.entries().contains_key("extension/public-agent"));
}
