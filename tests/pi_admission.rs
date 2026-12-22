//! Native-preflight regression. Private fixture controls are files, never product effects.
#[path = "support/python.rs"] mod test_python;
#[allow(dead_code)] // This test compiles only the admission slice of the private binary modules.
#[path="../src/bin/vqro-bridge-pi/native.rs"] mod native;
#[path="../src/bin/vqro-bridge-pi/admission.rs"] mod admission;
use std::collections::HashMap;
use std::sync::{Arc,Mutex};
use std::time::Duration;
use admission::{Admission,Signals,Starts};
use native::Native;
use serde_json::{json,Value};
use tokio::time::Instant;

const CHILD:&str=r#"
import json,os,pathlib,sys,threading,time
lock=threading.Lock()
streaming=False
pending=False
queue_release=threading.Event()
def emit(v):
    with lock: print(json.dumps(v),flush=True)
def response(row,data=None): emit({'type':'response','id':row['id'],'command':row['type'],'success':True,'data':data})
def released(row):
    global streaming,pending
    release=pathlib.Path(os.environ['PI_FIXTURE_RELEASE'])
    end=time.monotonic()+30
    while not release.exists() and release.parent.exists() and time.monotonic()<end: time.sleep(.01)
    if not release.exists(): return
    streaming=True
    emit({'type':'agent_start'})
    response(row,{'text':'PRIVATE RESULT /session token=SECRET'})
    pending=False
emit({'type':'fixture_ready'})
for line in sys.stdin:
    row=json.loads(line)
    with open(os.environ['PI_FIXTURE_LEDGER'],'a') as f: f.write(json.dumps(row)+'\n')
    kind=row['type']
    if kind=='get_state': response(row,{'sessionId':'s1','isStreaming':streaming,'isCompacting':False})
    elif kind=='abort':
        emit({'type':'agent_settled','aborted':True})
        response(row)
    elif kind=='fixture_release':
        queue_release.set()
        response(row)
    elif kind=='prompt':
        if row.get('message')=='queued-barrier':
            def queued_reply(row=row):
                queue_release.wait()
                response(row,{'disposition':'started'})
            threading.Thread(target=queued_reply,daemon=True).start()
        elif row.get('message')=='gated':
            pending=True
            threading.Thread(target=released,args=(row,),daemon=True).start()
        elif row.get('message')=='oversized-ack': response(row,{'text':'x'*1100000})
        elif row.get('message')=='broken': print('{broken',flush=True)
        else: response(row)
"#;
struct Fixture {
    root:tempfile::TempDir,native:Native,signals:Arc<Signals>,starts:Starts,
    receipts:Arc<Mutex<Vec<(String,Result<native::Reply,native::Error>)>>>,
}
impl Fixture {
    async fn new() -> Self {
        let root=tempfile::tempdir().unwrap();
        let env=HashMap::from([
            ("HOME".into(),root.path().to_string_lossy().into_owned()),("PATH".into(),"/usr/bin:/bin".into()),
            ("PI_FIXTURE_RELEASE".into(),root.path().join("release").to_string_lossy().into_owned()),
            ("PI_FIXTURE_LEDGER".into(),root.path().join("ledger").to_string_lossy().into_owned()),
        ]);
        let signals=Signals::new();let observed=signals.clone();
        let (ready,mut readiness)=tokio::sync::watch::channel(false);
        let native=Native::spawn(&[test_python::python().into(),"-u".into(),"-c".into(),CHILD.into()],root.path(),&env,Arc::new(move|event| {
            if matches!(&event,native::Event::Record(row) if row["type"]=="fixture_ready") {
                ready.send_replace(true);
            } else { observed.observe(&event); }
        })).await.unwrap();
        // Process spawn is not interpreter readiness. Keep startup outside the
        // measured RPC budget, without installing a synthetic idle observation.
        tokio::time::timeout(Duration::from_secs(30),readiness.wait_for(|ready|*ready))
            .await.expect("fixture startup hung").expect("fixture readiness channel closed");
        let starts=Starts::new(native.clone(),signals.clone());
        Self {root,native,signals,starts,receipts:Arc::new(Mutex::new(Vec::new()))}
    }
    async fn idle(&self) {
        assert!(self.native.call("get_state",json!({}),Duration::from_secs(2)).await.unwrap().success);
        assert!(self.signals.current().idle(),"observation must be installed before RPC caller wakes");
    }
    async fn send(&self,message:&str,ms:u64) -> Admission {
        let receipts=self.receipts.clone();
        static NEXT:std::sync::atomic::AtomicU64=std::sync::atomic::AtomicU64::new(0);
        let diagnostic=format!("fixture-{}",NEXT.fetch_add(1,std::sync::atomic::Ordering::Relaxed));
        let correlation=std::env::var_os("PI_TIMING_FIXTURE").map(|_|format!("vqro-send:{}","ab".repeat(32)));
        let mut timing=vqro::send_timing::Trace::for_pi(&diagnostic,correlation.as_deref());
        let result=self.starts.start_traced(json!({"message":message}),Instant::now()+Duration::from_millis(ms),Arc::new(move|id,result|receipts.lock().unwrap().push((id,result))),Box::new(||{}),&mut timing).await;
        // Ordinary admission tests only measure; they must never append to the real host's log.
        // The isolated persistence fixture below explicitly owns a diagnostic destination.
        if std::env::var_os("PI_TIMING_FIXTURE").is_some() { timing.finish(); }
        result
    }
    async fn fence(&self) {
        let mut changed=self.signals.changes();
        tokio::time::timeout(Duration::from_secs(3),async {
            loop { if self.signals.current().preflights==0 {break;} changed.changed().await.unwrap(); }
        }).await.unwrap();
    }
    fn prompts(&self) -> usize {
        std::fs::read_to_string(self.root.path().join("ledger")).unwrap_or_default().lines().map(|line|serde_json::from_str::<Value>(line).unwrap()).filter(|row|row["type"]=="prompt").count()
    }
    async fn close(&self) {
        self.native.stop();tokio::time::timeout(Duration::from_secs(2),self.native.exited()).await.unwrap();
    }
}
fn busy(result:Admission) {
    let Admission::Refused(refusal)=result else {panic!("expected no-write busy refusal");};
    assert_eq!(refusal.kind,"busy");assert!(!refusal.message.is_empty());
}

#[tokio::test(flavor="multi_thread",worker_threads=2)]
async fn queued_admission_returns_before_ack_and_keeps_the_guard_until_evidence() {
    let f=Fixture::new().await;f.idle().await;
    let receipts=f.receipts.clone();
    let mut timing=vqro::send_timing::Trace::for_pi("queued-fixture",None);
    let result=f.starts.start_queued_traced(json!({"message":"queued-barrier"}),
        Instant::now()+Duration::from_secs(5),Arc::new(move|id,result|receipts.lock().unwrap().push((id,result))),
        Box::new(||{}),&mut timing).await;
    let Admission::Queued{native}=result else {panic!("must return local admission, not wait for runtime ACK")};
    assert!(f.starts.session_guard().is_err());
    // A control response is an event barrier proving the prompt is held in the native fixture.
    f.native.call("get_state",json!({}),Duration::from_secs(2)).await.unwrap();
    assert_eq!(f.prompts(),1);
    assert!(f.receipts.lock().unwrap().is_empty());
    busy(f.send("must-not-write",500).await);
    f.native.call("fixture_release",json!({}),Duration::from_secs(2)).await.unwrap();
    f.fence().await;
    let receipts=f.receipts.lock().unwrap();
    assert_eq!(receipts.len(),1);
    assert_eq!(receipts[0].0,native);
    assert!(receipts[0].1.as_ref().unwrap().success);
    drop(receipts);
    assert_eq!(f.prompts(),1,"late ACK must not replay input");
    f.close().await;
}

#[tokio::test(flavor="multi_thread",worker_threads=2)]
async fn omitted_prompt_ack_releases_queued_admission_as_unknown() {
    let f=Fixture::new().await;f.idle().await;
    let receipts=f.receipts.clone();let mut timing=vqro::send_timing::Trace::for_pi("omitted-ack",None);
    let (done,completed)=tokio::sync::oneshot::channel();let done=Mutex::new(Some(done));
    assert!(matches!(f.starts.start_queued_traced(json!({"message":"oversized-ack"}),
        Instant::now()+Duration::from_secs(2),Arc::new(move|id,result|{
            receipts.lock().unwrap().push((id,result));
            if let Some(done)=done.lock().unwrap().take(){let _=done.send(());}
        }),Box::new(||{}),&mut timing).await,Admission::Queued{..}));
    // The receipt is the event barrier. An unclassified reply retires all retained
    // requests, so do not race an unrelated metadata request into that conservative cut.
    tokio::time::timeout(Duration::from_secs(2),completed).await.expect("omitted prompt ACK did not resolve").unwrap();
    assert!(f.native.call("get_state",json!({}),Duration::from_secs(2)).await.unwrap().success);
    assert_eq!(f.native.pending(),0,"an omitted ACK must not leave an immortal Ticket");
    f.fence().await;
    assert!(f.starts.session_guard().is_ok());
    let receipts=f.receipts.lock().unwrap();assert_eq!(receipts.len(),1);
    let error=receipts[0].1.as_ref().unwrap_err();assert!(error.may_have_acted);assert_eq!(error.kind,"incomplete");drop(receipts);
    assert!(f.signals.current().idle());assert_eq!(f.prompts(),1);assert!(f.native.alive());
    f.close().await;
}

#[tokio::test(flavor="multi_thread",worker_threads=2)]
async fn unresolved_preflight_is_busy_despite_idle_and_abort_ack() {
    let f=Fixture::new().await;f.idle().await;
    let Admission::Dispatched {native}=f.send("gated",80).await else {panic!("long admission must dispatch, not fabricate acceptance");};
    assert!(!native.is_empty());
    assert_eq!(f.signals.current().preflights,1);
    assert_eq!(f.signals.current().streaming,Some(false));
    busy(f.send("must-not-write",500).await);
    assert!(f.starts.session_guard().is_err(),"session changes share the unresolved prompt guard; controls do not");
    busy(f.starts.admit(json!({"message":"also-must-not-write","streamingBehavior":"followUp"}),Instant::now()+Duration::from_millis(500),Arc::new(|_,_|{})).await);
    assert!(f.native.call("abort",json!({}),Duration::from_secs(2)).await.unwrap().success);
    busy(f.send("still-must-not-write",500).await);
    assert_eq!(f.prompts(),1,"both later starts rejected before native writes");
    std::fs::write(f.root.path().join("release"),b"release").unwrap();
    f.fence().await;
    assert_eq!(f.signals.current().starts,1);
    assert!(!f.signals.current().idle());
    assert_eq!(f.receipts.lock().unwrap().len(),1);
    assert!(f.receipts.lock().unwrap()[0].1.as_ref().unwrap().success);
    assert_eq!(f.prompts(),1,"late ACK never causes replay");
    let admitted=f.starts.admit(json!({"message":"native-admission","streamingBehavior":"followUp"}),Instant::now()+Duration::from_millis(500),Arc::new(|_,_|{})).await;
    assert!(matches!(admitted,Admission::Acknowledged {..}));f.fence().await;
    busy(f.send("busy-run-start",500).await);
    assert_eq!(f.prompts(),2,"admit uses the same preflight gate without holding it for the native run");
    f.close().await;
}

#[tokio::test(flavor="multi_thread",worker_threads=2)]
async fn ack_without_a_run_uses_fresh_idle_cut_and_never_infers_insertion() {
    let f=Fixture::new().await;f.idle().await;
    for _ in 0..32 {
        let Admission::Acknowledged {native,reply}=f.send("handled-or-queued-unknown",500).await else {panic!("ACK");};
        assert!(!native.is_empty());assert!(reply.success);assert!(reply.data.is_null());
        f.fence().await;
        assert_eq!(f.signals.current().starts,0);
        assert!(f.signals.current().idle());
    }
    assert_eq!(f.prompts(),32);assert_eq!(f.receipts.lock().unwrap().len(),32);
    f.close().await;
}

#[tokio::test]
async fn unknown_idle_and_expired_start_refuse_before_native_write() {
    let f=Fixture::new().await;
    busy(f.send("unknown-state",200).await);
    f.idle().await;
    let Admission::Refused(refusal)=f.starts.start(json!({"message":"expired"}),Instant::now(),Arc::new(|_,_|{})).await else {panic!("expired");};
    assert_eq!(refusal.kind,"timeout");assert_eq!(f.signals.current().preflights,0);
    assert_eq!(f.prompts(),0);
    f.close().await;
}

struct StopOnDrop(Native);
impl Drop for StopOnDrop { fn drop(&mut self) { self.0.stop(); } }
struct ReleaseOnDrop(std::path::PathBuf);
impl Drop for ReleaseOnDrop {
    fn drop(&mut self) { let _=std::fs::write(&self.0,b"release"); }
}
#[test]
fn failed_timing_workflow_always_releases_its_private_native_fixture() {
    let root=tempfile::tempdir().unwrap();let path=root.path().join("release");
    let failed=std::panic::catch_unwind(|| {
        let _release=ReleaseOnDrop(path.clone());
        panic!("injected fixture workflow failure");
    });
    assert!(failed.is_err());assert_eq!(std::fs::read(path).unwrap(),b"release");
}
#[tokio::test]
async fn timed_native_preflight_delay_is_measured_until_ack() {
    let f=Fixture::new().await;
    let _stop_on_exit=StopOnDrop(f.native.clone());
    let release=f.root.path().join("release");let ledger=f.root.path().join("ledger");
    let _release_on_exit=ReleaseOnDrop(release.clone());
    f.idle().await;
    let mut ticket=f.native.submit_timed("prompt",json!({"message":"gated"}),Instant::now()+Duration::from_secs(15)).await.unwrap();
    // No detached releaser can panic while an unbounded reply wait hides its failure. Cancellation/unwind
    // drops the release guard; every ordinary error reaches close() before it is asserted.
    let workflow=tokio::time::timeout(Duration::from_secs(20),async {
        let dispatched=tokio::time::timeout(Duration::from_secs(10),async {
            // The child ledger does not fence the parent's flush completion (notably on Windows).
            // This gated prompt cannot ACK before release, so written() here witnesses WRITTEN after write_done.
            while !ticket.written() || !std::fs::read_to_string(&ledger).unwrap_or_default().contains("gated") {
                tokio::time::sleep(Duration::from_millis(10)).await;
            }
        }).await;
        if dispatched.is_ok() { tokio::time::sleep(Duration::from_millis(1100)).await; }
        let released=std::fs::write(&release,b"release");
        let reply=tokio::time::timeout(Duration::from_secs(5),ticket.reply()).await;
        (dispatched,released,reply)
    }).await;
    let times=ticket.send_times();let prompts=f.prompts();
    f.close().await;
    let (dispatched,released,reply)=workflow.expect("bounded timing workflow expired");
    dispatched.expect("prompt was not dispatched");released.expect("fixture release failed");
    assert!(reply.expect("bounded native ACK wait expired").unwrap().success);
    assert!(times.unwrap().ack>=Duration::from_secs(1),"{times:?}");
    // NativeTiming's injected clock-boundary unit test proves stage separation without scheduler upper bounds.
    assert_eq!(prompts,1);
}

async fn retained_timing_line(path:&std::path::Path)->String {
    let until=std::time::Instant::now()+Duration::from_secs(3);
    loop {
        if let Ok(line)=std::fs::read_to_string(path) {
            if line.starts_with("vqro: slow_send_pi ") && line.ends_with('\n') && line.contains("ts_unix_ms=") {return line;}
        }
        assert!(std::time::Instant::now()<until,"complete timing append not retained before fixture deadline");
        // Fixture-only bounded content fence, not a sleep or product hot-path wait. Existence alone
        // is insufficient: the detached worker can be descheduled after create and before write_all.
        tokio::task::yield_now().await;
    }
}

#[tokio::test]
async fn timing_wait_requires_complete_append_not_file_creation() {
    let root=tempfile::tempdir().unwrap();let path=root.path().join("line");std::fs::write(&path,b"").unwrap();
    let output=path.clone();
    let writer=tokio::spawn(async move {
        tokio::task::yield_now().await;
        std::fs::write(&output,b"vqro: slow_send_pi partial").unwrap();
        tokio::task::yield_now().await;
        std::fs::write(output,b"vqro: slow_send_pi complete ts_unix_ms=1\n").unwrap();
    });
    let line=retained_timing_line(&path).await;writer.await.unwrap();
    assert_eq!(line,"vqro: slow_send_pi complete ts_unix_ms=1\n");
}

#[tokio::test]
#[ignore = "subprocess-only private diagnostic fixture"]
async fn bridge_timing_fixture() {
    assert!(std::env::var_os("PI_TIMING_FIXTURE").is_some());
    let f=Fixture::new().await;
    let _stop=StopOnDrop(f.native.clone());
    let _release=ReleaseOnDrop(f.root.path().join("release"));
    f.idle().await;
    let release=f.root.path().join("release");
    let repaint=tokio::spawn(async move {
        use std::io::Write;
        for _ in 0..120 {
            print!("\x1b[2J\x1b[Hrepainting fixture\r");
            std::io::stdout().flush().unwrap();
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
        std::fs::write(release,b"release").unwrap();
    });
    let result=f.send("gated",10000).await;
    assert!(matches!(result,Admission::Acknowledged {..}));
    repaint.await.unwrap();
    assert_eq!(f.prompts(),1,"diagnostics cannot replay native input");
    let path=std::path::PathBuf::from(std::env::var_os("PI_TIMING_EXPECTED_DIR").unwrap()).join("bridge-timing.log");
    if std::env::var_os("PI_TIMING_STORAGE_UNAVAILABLE").is_some() {
        // The native ACK and one-write assertions above still hold with a permanently blocked/failed sink.
        assert!(!path.exists());f.close().await;return;
    }
    let line=retained_timing_line(&path).await;
    f.close().await;
    for field in ["slow_send_pi", "send=h:", "delivery=h:", "owner_ms=", "preflight_ms=", "write_ms=", "ack_ms=", "ts_unix_ms="] {
        assert!(line.contains(field),"missing {field}: {line}");
    }
    use sha2::{Digest,Sha256};
    let digest=Sha256::digest(format!("vqro-send:{}","ab".repeat(32)).as_bytes());
    let expected:String=digest[..8].iter().map(|byte|format!("{byte:02x}")).collect();
    assert!(line.contains(&format!("send=h:{expected}")),"{line}");
    for secret in ["gated", "fixture-", "repainting", "PRIVATE", "SECRET", "/session", "abababab"] { assert!(!line.contains(secret),"{line}"); }
}

#[test]
fn private_repainting_bridge_persists_timing_while_core_is_absent() {
    for (explicit_override,storage) in [(true,"ok"),(false,"ok"),(true,"locked"),(true,"not-directory")] {
    let root=tempfile::tempdir().unwrap();
    let expected=if explicit_override {root.path().join("diagnostics")} else {
        #[cfg(unix)] {root.path().join("state").join("vqro")}
        #[cfg(windows)] {root.path().join("local").join("vqro/state")}
    };
    let mut child=std::process::Command::new(std::env::current_exe().unwrap());
    child.env_clear().env("HOME",root.path()).env("PATH",std::env::var_os("PATH").unwrap())
        .env("XDG_STATE_HOME",root.path().join("state")).env("LOCALAPPDATA",root.path().join("local"))
        .env("PI_TIMING_FIXTURE","1").env("PI_TIMING_EXPECTED_DIR",expected)
        // A core-host state path must not choose the execution-host timing destination.
        .env("VQRO_STATE_DIR",root.path().join("wrong-core-host"))
        .args(["--exact","bridge_timing_fixture","--ignored","--nocapture"]);
    let _lock=if storage=="locked" {
        let directory=root.path().join("diagnostics");std::fs::create_dir(&directory).unwrap();
        let lock=std::fs::OpenOptions::new().create(true).truncate(false).read(true).write(true)
            .open(directory.join("bridge-timing.log.lock")).unwrap();lock.lock().unwrap();Some(lock)
    } else {None};
    if storage=="not-directory" {std::fs::write(root.path().join("diagnostics"),b"blocked storage").unwrap();}
    if storage!="ok" {child.env("PI_TIMING_STORAGE_UNAVAILABLE","1");}
    if explicit_override {child.env("VQRO_BRIDGE_TIMING_DIR",root.path().join("diagnostics"));}
    if let Some(python)=std::env::var_os("VQRO_PYTHON") {child.env("VQRO_PYTHON",python);}
    #[cfg(unix)]
    let _pty= {
        use std::os::fd::FromRawFd;
        let (mut master,mut slave)=(0,0);
        // SAFETY: openpty initializes two owned descriptors; no optional termios/winsize pointers.
        assert_eq!(unsafe {libc::openpty(&mut master,&mut slave,std::ptr::null_mut(),std::ptr::null(),std::ptr::null())},0);
        let master=unsafe {std::fs::File::from_raw_fd(master)};
        let slave=unsafe {std::fs::File::from_raw_fd(slave)};
        child.stdout(slave.try_clone().unwrap()).stderr(slave);
        // Drain bytes only to prevent PTY backpressure; never inspect history to find the timing line.
        std::thread::spawn(move || {let _=std::io::copy(&mut &master,&mut std::io::sink());})
    };
    #[cfg(not(unix))]
    child.stdout(std::process::Stdio::null()).stderr(std::process::Stdio::null());
    let mut child=child.spawn().unwrap();
    let until=std::time::Instant::now()+Duration::from_secs(30);
    let status=loop {
        if let Some(status)=child.try_wait().unwrap() {break status;}
        if std::time::Instant::now()>until {let _=child.kill();let _=child.wait();panic!("fixture hung");}
        std::thread::sleep(Duration::from_millis(10));
    };
    assert!(status.success(),"private bridge fixture failed: {status}");
    assert!(!root.path().join("wrong-core-host").exists());
    }
}

#[tokio::test]
async fn post_write_protocol_failure_is_unknown_not_rejected() {
    let f=Fixture::new().await;f.idle().await;
    let Admission::Unknown(error)=f.send("broken",500).await else {panic!("unknown after native write");};
    assert!(error.may_have_acted);
    tokio::time::timeout(Duration::from_secs(2),f.native.exited()).await.unwrap();
    assert!(f.signals.current().ended);
    assert_eq!(f.prompts(),1);
}
