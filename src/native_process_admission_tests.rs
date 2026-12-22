//! The real bounded native writer seam with held writer admission; no child or timing sleeps.
use super::*;
use std::future::{Future, poll_fn};
use std::task::Poll;

struct Stub;
impl Codec for Stub {
    fn name(&self) -> &'static str { "fixture" }
    fn request(&self, _: &str, _: &str, args: Value) -> Result<Value, String> { Ok(args) }
    fn reply_id(&self, _: &Value) -> Result<Option<String>, String> { Ok(None) }
    fn reply(&self, _: &Value, _: &str) -> Result<Reply, String> { unreachable!() }
}
fn fixture() -> (Process, mpsc::Receiver<Write>) {
    let (writes, receiver) = mpsc::channel(2);
    let (stop, _) = watch::channel(false);
    let (exit, _) = watch::channel(None);
    let (drained, _) = watch::channel(None);
    (Process { inner: Arc::new(Inner {
        pending: Mutex::new(HashMap::new()), writes, budget: Arc::new(Semaphore::new(1024)),
        serial: AtomicU64::new(1), dead: AtomicBool::new(false), broken: AtomicBool::new(false),
        stopping: AtomicBool::new(false), stop, exit, drained, stderr: Mutex::new(VecDeque::new()),
        stderr_total: AtomicU64::new(0), observe: Arc::new(|_| {}), codec: Arc::new(Stub),
    }) }, receiver)
}
async fn stop(process: &Process, writer: tokio::task::JoinHandle<()>) {
    process.inner.exit.send_replace(Some(Exit {code:Some(0), success:true, observed:true}));
    writer.await.unwrap();
}

#[tokio::test]
async fn request_guard_rechecks_after_queue_delay_without_writing_or_touching_native_work() {
    for (command,args) in [("set_model",json!({"modelId":"m"})),("new_session",json!({})),
        ("compact",json!({})),("prompt",json!({"message":"/extension-command"}))] {
        let (process,receiver)=fixture();
        let closed=Arc::new(AtomicBool::new(false));let observed=closed.clone();
        let token=WriteToken::new();
        let guard=WriteGuard {token:token.clone(),check:Arc::new(move||{
            let observed=observed.clone();Box::pin(async move {
                if observed.load(Ordering::SeqCst){Err(Error::new("conflict","adapter fence closed before native write"))}else{Ok(())}
            })
        })};
        let mut queued=process.submit_guarded(command,args,Instant::now()+Duration::from_secs(5),guard,false).unwrap();
        closed.store(true,Ordering::SeqCst); // It was admitted, but the writer has not started.
        let (writer,mut reader)=tokio::io::duplex(128);
        let running=tokio::spawn(write_native(writer,receiver,process.inner.clone()));
        let error=queued.reply().await.unwrap_err();assert!(!error.may_have_acted);
        assert_eq!(error.kind,"conflict");assert!(!token.write_begun());
        stop(&process,running).await;let mut bytes=Vec::new();reader.read_to_end(&mut bytes).await.unwrap();
        assert!(bytes.is_empty(),"delayed {command} must not reach native stdin");
    }
}
#[tokio::test]
async fn request_guard_revocation_wins_while_fresh_validation_is_waiting() {
    let (process,receiver)=fixture();let token=WriteToken::new();
    let checking=Arc::new(tokio::sync::Notify::new());let release=Arc::new(tokio::sync::Notify::new());
    let (began,resume)=(checking.clone(),release.clone());
    let guard=WriteGuard {token:token.clone(),check:Arc::new(move||{
        let (began,resume)=(began.clone(),resume.clone());Box::pin(async move{began.notify_one();resume.notified().await;Ok(())})
    })};
    let mut queued=process.submit_guarded("compact",json!({}),Instant::now()+Duration::from_secs(5),guard,false).unwrap();
    let (writer,mut reader)=tokio::io::duplex(128);
    let running=tokio::spawn(write_native(writer,receiver,process.inner.clone()));
    checking.notified().await;assert!(token.cancel_before_write());release.notify_one();
    assert!(!queued.reply().await.unwrap_err().may_have_acted);
    stop(&process,running).await;let mut bytes=Vec::new();reader.read_to_end(&mut bytes).await.unwrap();assert!(bytes.is_empty());
}
#[tokio::test]
async fn request_guard_never_revokes_a_write_that_already_began() {
    let (process,receiver)=fixture();let token=WriteToken::new();
    let guard=WriteGuard{token:token.clone(),check:Arc::new(||Box::pin(async{Ok(())}))};
    let mut request=process.submit_guarded("compact",json!({"text":"x".repeat(256)}),Instant::now()+Duration::from_secs(5),guard,false).unwrap();
    let (writer,mut reader)=tokio::io::duplex(1);
    let running=tokio::spawn(write_native(writer,receiver,process.inner.clone()));
    let mut byte=[0];reader.read_exact(&mut byte).await.unwrap();
    assert!(token.write_begun());assert!(!token.cancel_before_write(),"WRITING is already potentially acted");
    drop(reader);assert!(request.reply().await.unwrap_err().may_have_acted);running.await.unwrap();
}
#[tokio::test]
async fn notify_admission_returns_without_a_writer_and_completion_waits_for_flush() {
    let (process, receiver) = fixture();
    let first = process.enqueue_notify("user", json!({"text":"first"}), Instant::now()+Duration::from_secs(5)).unwrap();
    let second = process.enqueue_notify("user", json!({"text":"second"}), Instant::now()+Duration::from_secs(5)).unwrap();
    assert!(matches!(process.enqueue_notify("user", json!({}), Instant::now()+Duration::from_secs(5)), Err(Error{kind:"overloaded",may_have_acted:false,..})));
    assert_eq!(first.phase(), "recorded");
    let mut completion = Box::pin(first.done());
    assert!(poll_fn(|cx| Poll::Ready(completion.as_mut().poll(cx).is_pending())).await);
    let writer = tokio::spawn(write_native(tokio::io::sink(), receiver, process.inner.clone()));
    completion.await.unwrap();
    second.done().await.unwrap();
    stop(&process, writer).await;
}

#[tokio::test(start_paused = true)]
async fn queued_expiry_is_rejected_before_the_same_writer_boundary() {
    let (process, receiver) = fixture();
    let queued = process.enqueue_notify("user", json!({"text":"never write"}), Instant::now()+Duration::from_secs(1)).unwrap();
    tokio::time::advance(Duration::from_secs(2)).await;
    let (writer, mut reader) = tokio::io::duplex(128);
    let running = tokio::spawn(write_native(writer, receiver, process.inner.clone()));
    let error = queued.done().await.unwrap_err();
    assert!(!error.may_have_acted);
    assert_eq!(error.kind, "timeout");
    stop(&process, running).await;
    let mut bytes = Vec::new();
    reader.read_to_end(&mut bytes).await.unwrap();
    assert!(bytes.is_empty());
}

#[tokio::test]
async fn started_failed_write_is_unknown_and_never_replayed() {
    let (process, receiver) = fixture();
    let queued = process.enqueue_notify("user", json!({"text":"uncertain"}), Instant::now()+Duration::from_secs(5)).unwrap();
    let (writer, reader) = tokio::io::duplex(1);
    drop(reader);
    let running = tokio::spawn(write_native(writer, receiver, process.inner.clone()));
    assert!(queued.done().await.unwrap_err().may_have_acted);
    running.await.unwrap();
    assert!(!process.alive());
}
