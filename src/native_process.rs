//! Backend-owned process and bounded native JSONL. No retry, replay or workspace policy here.
//! Runtime adapters supply envelope codecs; process, framing and write-phase mechanics are shared.
use std::collections::{HashMap, VecDeque};
use std::sync::{Arc, Mutex, Weak};
use std::sync::atomic::{AtomicBool, AtomicU8, AtomicU64, Ordering};
use std::time::Duration;

use serde_json::{json, Value};
use tokio::io::{AsyncBufReadExt, AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt, BufReader};
use tokio::process::Command;
use tokio::sync::{mpsc, oneshot, watch, OwnedSemaphorePermit, Semaphore};
use tokio::time::Instant;

pub const MAX_RECORD: usize = 1024 * 1024;
const QUEUED: u8 = 0;
const WRITING: u8 = 1;
const WRITTEN: u8 = 2;
const REPLIED: u8 = 3;
const CANCELLED: u8 = 4;

/// No-effect failures must win the SAME atomic boundary as the byte writer, not pre-read it.
/// An already cancelled write is safe; every other observed phase remains potentially acted.
fn revoke_unwritten(phase: &AtomicU8) -> bool {
    matches!(phase.compare_exchange(QUEUED, CANCELLED, Ordering::SeqCst, Ordering::SeqCst), Ok(_) | Err(CANCELLED))
}

#[derive(Debug, Clone)]
pub struct Error {
    pub kind: &'static str,
    pub message: String,
    /// A native write began; the caller must not turn this failure into a no-effect rejection.
    pub may_have_acted: bool,
}
impl Error {
    fn new(kind: &'static str, message: impl Into<String>) -> Self { Self { kind, message: message.into(), may_have_acted:false } }
    fn unknown(kind: &'static str, message: impl Into<String>) -> Self { Self { kind, message:message.into(),may_have_acted:true } }
}
impl std::fmt::Display for Error {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result { write!(f,"{} ({})",self.message,self.kind) }
}
impl std::error::Error for Error {}

#[derive(Debug, Clone)]
pub struct Reply { pub success: bool, pub data: Value, pub error: Value }
#[derive(Debug, Clone)]
pub struct Exit {
    pub code: Option<i32>, pub success: bool,
    /// True ONLY when the owned child's wait returned a status (including signal termination).
    /// A wait error or lost observation is unknown, never permission to start a replacement.
    pub observed: bool,
}
#[derive(Debug, Clone)]
pub enum Event { Record(Value), ProtocolError(String), Exited(Exit) }

/// Adapter observation clock, never a native runtime timestamp or an elapsed-time measurement.
/// A clock before the Unix epoch or outside JSON's safe integer range remains unavailable.
pub fn observed_ms() -> Option<u64> {
    let ms = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).ok()?.as_millis();
    (ms <= 9_007_199_254_740_991).then_some(ms as u64)
}
pub type Observe = Arc<dyn Fn(Event) + Send + Sync>;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Drain { Eof, Cutoff, Protocol }

/// Revocable until the existing writer commits QUEUED -> WRITING. After that point a
/// cancellation cannot promise no effect. The native adapter owns the token's scope.
#[derive(Clone)]
pub struct WriteToken { phase: Arc<AtomicU8>, enqueued: Arc<AtomicBool> }
impl Default for WriteToken { fn default() -> Self { Self::new() } }
impl WriteToken {
    pub fn new() -> Self { Self { phase:Arc::new(AtomicU8::new(QUEUED)),enqueued:Arc::new(AtomicBool::new(false)) } }
    pub fn cancel_before_write(&self) -> bool { self.phase.compare_exchange(QUEUED,CANCELLED,Ordering::SeqCst,Ordering::SeqCst).is_ok() }
    pub fn write_begun(&self) -> bool { matches!(self.phase.load(Ordering::SeqCst),WRITING|WRITTEN|REPLIED) }
    pub fn pending(&self) -> bool { self.phase.load(Ordering::SeqCst)==QUEUED }
}

/// Optional adapter-owned, read-only validation at the final writer cut. Policy
/// stays with the adapter; the default path has no check and unchanged semantics.
pub type WriteCheck = Arc<dyn Fn()->std::pin::Pin<Box<dyn std::future::Future<Output=Result<(),Error>>+Send>>+Send+Sync>;
pub struct WriteGuard {pub token:WriteToken,pub check:WriteCheck}

/// Adapter-owned loss observation; a missing/ambiguous reply envelope retires retained
/// requests as unknown rather than leaving detached Tickets and admission guards waiting forever.
pub struct RecordOmission { pub record:Value, pub may_be_reply:bool }

/// A native runtime's request/reply envelope, without process or admission policy.
/// Unknown reply ids are still observed, never attached to a different request.
pub trait Codec: Send + Sync {
    fn name(&self) -> &'static str;
    fn request(&self, command: &str, id: &str, args: Value) -> Result<Value, String>;
    fn reply_id(&self, record: &Value) -> Result<Option<String>, String>;
    fn reply(&self, record: &Value, command: &str) -> Result<Reply, String>;
    /// Opt-in lossy observation for an oversized frame. The reader retains at most MAX_RECORD,
    /// drains to LF without parsing the discarded JSON, then emits this adapter-owned notice.
    /// No reply is fabricated: may_be_reply retires all retained requests as unknown because
    /// a matching id cannot be established. Other runtimes retain the strict default.
    /// The bounded prefix is only for envelope classification, never guessing a reply id.
    fn oversized_record(&self, _prefix: &[u8], _bytes: u64) -> Option<RecordOmission> { None }
}

/// Exclusive monotonic intervals for an opt-in native ticket. No request/output data retained.
#[derive(Clone, Copy, Debug, Default)]
pub struct SendTimes { pub queued: Duration, pub write: Duration, pub ack: Duration }
struct NativeTiming {
    started: std::time::Instant,
    write_started: AtomicU64,
    write_done: AtomicU64,
}
impl NativeTiming {
    fn at(started: std::time::Instant) -> Self {
        Self { started, write_started: AtomicU64::new(0), write_done: AtomicU64::new(0) }
    }
    fn stamp(&self, field: &AtomicU64) {
        field.store(self.started.elapsed().as_nanos().min(u64::MAX as u128).max(1) as u64, Ordering::Release);
    }
    fn sample(&self, now: std::time::Instant) -> SendTimes {
        let elapsed = now.saturating_duration_since(self.started);
        let begin = self.write_started.load(Ordering::Acquire);
        if begin == 0 { return SendTimes { queued: elapsed, ..SendTimes::default() }; }
        let begin = Duration::from_nanos(begin).min(elapsed);
        let done = self.write_done.load(Ordering::Acquire);
        let end = if done == 0 { elapsed } else { Duration::from_nanos(done).min(elapsed).max(begin) };
        SendTimes { queued: begin, write: end.saturating_sub(begin), ack: elapsed.saturating_sub(end) }
    }
}

struct Pending {
    command: String,
    result: oneshot::Sender<Result<Reply, Error>>,
    phase: Arc<AtomicU8>,
}
struct Write {
    id: Option<String>,
    line: Vec<u8>,
    deadline: Instant,
    phase: Arc<AtomicU8>,
    _permit: OwnedSemaphorePermit,
    timing: Option<Arc<NativeTiming>>,
    completion: Option<oneshot::Sender<Result<(), Error>>>,
    check: Option<WriteCheck>,
}
struct Inner {
    pending: Mutex<HashMap<String, Pending>>,
    writes: mpsc::Sender<Write>,
    budget: Arc<Semaphore>,
    serial: AtomicU64,
    dead: AtomicBool,
    broken: AtomicBool,
    stopping: AtomicBool,
    stop: watch::Sender<bool>,
    exit: watch::Sender<Option<Exit>>,
    drained: watch::Sender<Option<Drain>>,
    stderr: Mutex<VecDeque<u8>>,
    stderr_total: AtomicU64,
    observe: Observe,
    codec: Arc<dyn Codec>,
}
fn exit_from_wait(status: std::io::Result<std::process::ExitStatus>) -> Exit {
    status.map(|s| Exit { code:s.code(),success:s.success(),observed:true }).unwrap_or(Exit { code:None,success:false,observed:false })
}
fn publish_exit(state:&Inner,status:std::io::Result<std::process::ExitStatus>){
    state.dead.store(true,Ordering::SeqCst);
    let exit=exit_from_wait(status);
    (state.observe)(Event::Exited(exit.clone()));
    state.exit.send_replace(Some(exit));
}

#[cfg(test)]
#[path="native_process_exit_tests.rs"]
mod exit_tests;
#[cfg(test)]
#[path="native_process_timing_tests.rs"]
mod timing_tests;
#[cfg(test)]
#[path="native_process_admission_tests.rs"]
mod admission_tests;

impl Inner {
    fn fail_pending(&self, message: &str) { self.fail_pending_kind("unavailable",message); }
    fn fail_pending_kind(&self, kind: &'static str, message: &str) {
        for (_, pending) in self.pending.lock().unwrap().drain() {
            let error = if revoke_unwritten(&pending.phase) {
                Error::new(kind,message)
            } else { Error::unknown(kind,message) };
            let _ = pending.result.send(Err(error));
        }
    }
    fn protocol_error(&self, message: impl Into<String>) {
        let message = message.into();
        if !self.broken.swap(true, Ordering::SeqCst) {
            (self.observe)(Event::ProtocolError(message.clone()));
            self.fail_pending(&message);
            self.stopping.store(true, Ordering::SeqCst);
            let _ = self.stop.send(true);
        }
    }
}

/// Dropping an unwritten ticket cancels it; a write already begun is never represented as rejected.
pub struct Ticket {
    pub id: String,
    result: Option<oneshot::Receiver<Result<Reply, Error>>>,
    phase: Arc<AtomicU8>,
    inner: Weak<Inner>,
    timing: Option<Arc<NativeTiming>>,
}
impl Ticket {
    pub fn cancel_before_write(&self) -> bool {
        if self.phase.compare_exchange(QUEUED, CANCELLED, Ordering::SeqCst, Ordering::SeqCst).is_err() { return false; }
        if let Some(inner) = self.inner.upgrade() {
            if let Some(pending) = inner.pending.lock().unwrap().remove(&self.id) {
                let _ = pending.result.send(Err(Error::new("timeout", "deadline before native dispatch")));
            }
        }
        true
    }
    pub fn write_begun(&self) -> bool { matches!(self.phase.load(Ordering::SeqCst), WRITING | WRITTEN | REPLIED) }
    pub fn written(&self) -> bool { matches!(self.phase.load(Ordering::SeqCst), WRITTEN | REPLIED) }
    /// Measured wait through the caller's current reply/deadline cut, not a native acceptance assertion.
    pub fn send_times(&self) -> Option<SendTimes> { self.timing.as_ref().map(|timing|timing.sample(std::time::Instant::now())) }
    pub async fn reply(&mut self) -> Result<Reply, Error> {
        let Some(result) = self.result.as_mut() else { return Err(Error::new("invalid", "native result already taken")); };
        let result = result.await.map_err(|_| if revoke_unwritten(&self.phase) { Error::new("unavailable", "native response channel closed") }
            else { Error::unknown("unavailable", "native response channel closed") })?;
        self.result = None;
        result
    }
}
impl Drop for Ticket {
    fn drop(&mut self) {
        self.cancel_before_write();
        if let Some(inner) = self.inner.upgrade() { inner.pending.lock().unwrap().remove(&self.id); }
    }
}

/// One bounded native writer admission, not an acknowledgement from the runtime.
/// Retain it for flush or a known-before-write/uncertain-after-start failure; never replay it.
pub struct Notification {
    result: Option<oneshot::Receiver<Result<(), Error>>>,
    token: WriteToken,
}
impl Notification {
    pub fn phase(&self) -> &'static str {
        match self.token.phase.load(Ordering::SeqCst) {
            QUEUED => "recorded", WRITTEN | REPLIED => "dispatched", CANCELLED => "rejected", _ => "unknown",
        }
    }
    pub async fn done(mut self) -> Result<(), Error> {
        let result = self.result.as_mut().expect("one completion per notification").await
            .unwrap_or_else(|_| Err(if revoke_unwritten(&self.token.phase) {
                Error::new("unavailable", "native notification ended before dispatch")
            } else { Error::unknown("unavailable", "native notification write outcome unknown") }));
        self.result = None;
        result
    }
}
impl Drop for Notification { fn drop(&mut self) { self.token.cancel_before_write(); } }

#[derive(Clone)]
pub struct Process { inner: Arc<Inner> }
/// The environment a backend-owned native child gets: the bridge's environment
/// cleared, with no Herdr control identity and no vqro bootstrap credential; only the public VQRO_SOCKET and
/// VQRO_PRINCIPAL pass.
pub fn native_env(command:&mut Command,env:&HashMap<String,String>) {
    command.env_clear();
    for (key,value) in env {
        if !key.starts_with("HERDR_") && (!key.starts_with("VQRO_") || matches!(key.as_str(),"VQRO_SOCKET"|"VQRO_PRINCIPAL")) { command.env(key,value); }
    }
}

impl Process {
    pub async fn spawn(argv: &[String], cwd: &std::path::Path, env: &HashMap<String,String>, codec: Arc<dyn Codec>, observe: Observe) -> Result<Self, Error> {
        Self::spawn_with_env(argv,cwd,env,codec,observe,native_env).await
    }
    /// Adapter-owned environment setup; the default spawn keeps the shared strict filter. The process,
    /// background flags, bounded pipes and lifetime mechanism stay shared rather than copied by an adapter.
    pub async fn spawn_with_env(argv: &[String], cwd: &std::path::Path, env: &HashMap<String,String>, codec: Arc<dyn Codec>, observe: Observe,
                            setup_env: fn(&mut Command,&HashMap<String,String>)) -> Result<Self, Error> {
        let Some(program) = argv.first() else { return Err(Error::new("invalid", format!("explicit {} argv is required", codec.name()))); };
        let mut command = crate::program::background_command(program);
        command.args(&argv[1..]).current_dir(cwd);
        setup_env(&mut command,env);
        command.stdin(std::process::Stdio::piped()).stdout(std::process::Stdio::piped()).stderr(std::process::Stdio::piped()).kill_on_drop(true);
        let mut child = command.spawn().map_err(|e| Error::new("backend",format!("start native {}: {e}", codec.name())))?;
        let stdin = child.stdin.take().unwrap();
        let stdout = child.stdout.take().unwrap();
        let stderr = child.stderr.take().unwrap();
        let (writes, receiver) = mpsc::channel(32);
        let (stop, mut stopping) = watch::channel(false);
        let (exit, _) = watch::channel(None);
        let (drained, _) = watch::channel(None);
        let inner = Arc::new(Inner { pending:Mutex::new(HashMap::new()), writes, budget:Arc::new(Semaphore::new(MAX_RECORD)),
            serial:AtomicU64::new(1),dead:AtomicBool::new(false),broken:AtomicBool::new(false),stopping:AtomicBool::new(false),
            stop,exit,drained,stderr:Mutex::new(VecDeque::new()),stderr_total:AtomicU64::new(0),observe,codec });
        tokio::spawn(write_native(stdin, receiver, inner.clone()));
        tokio::spawn(read_native(stdout, inner.clone()));
        tokio::spawn(read_stderr(stderr, inner.clone()));
        let state = inner.clone();
        tokio::spawn(async move {
            let status = tokio::select! {
                result = child.wait() => result,
                _ = async { let _ = stopping.wait_for(|stop| *stop).await; } => {
                    let _ = child.start_kill();
                    child.wait().await
                }
            };
            publish_exit(&state,status);
        });
        Ok(Self { inner })
    }
    pub fn alive(&self) -> bool { !self.inner.dead.load(Ordering::SeqCst) && !self.inner.broken.load(Ordering::SeqCst) }
    pub fn pending(&self) -> usize { self.inner.pending.lock().unwrap().len() }
    pub fn stderr_tail(&self) -> (Vec<u8>, u64) {
        (self.inner.stderr.lock().unwrap().iter().copied().collect(),self.inner.stderr_total.load(Ordering::Relaxed))
    }
    pub fn stop(&self) {
        if !self.inner.stopping.swap(true,Ordering::SeqCst) { let _ = self.inner.stop.send(true); }
    }
    pub async fn exited(&self) -> Exit {
        let mut exit = self.inner.exit.subscribe();
        loop {
            if let Some(result) = exit.borrow().clone() { return result; }
            if exit.changed().await.is_err() { return Exit { code:None,success:false,observed:false }; }
        }
    }
    /// Reader termination, explicitly distinguishing observed EOF from cutoff/protocol failure.
    /// Distinct from process exit: adapters must not call an unconfirmed tail complete.
    pub async fn drained(&self) -> Drain {
        let mut drained = self.inner.drained.subscribe();
        loop {
            if let Some(result)=*drained.borrow(){return result;}
            if drained.changed().await.is_err(){return Drain::Protocol;}
        }
    }
    pub fn submit(&self, command: &str, args: Value, deadline: Instant) -> Result<Ticket, Error> {
        self.submit_inner(command,args,deadline,None,None)
    }
    /// Opt-in diagnostics only; queueing, deadlines and irreversible writer admission are identical to submit.
    pub fn submit_timed(&self, command: &str, args: Value, deadline: Instant) -> Result<Ticket, Error> {
        let timing = Arc::new(NativeTiming::at(std::time::Instant::now()));
        self.submit_inner(command,args,deadline,Some(timing),None)
    }
    /// Revocable requests use the SAME phase CAS as ordinary requests/notifications.
    pub fn submit_guarded(&self,command:&str,args:Value,deadline:Instant,guard:WriteGuard,timed:bool)->Result<Ticket,Error>{
        if guard.token.enqueued.swap(true,Ordering::SeqCst){return Err(Error::new("invalid","native write token already submitted"));}
        if !guard.token.pending(){return Err(Error::new("stale","native request withdrawn before dispatch"));}
        let timing=timed.then(||Arc::new(NativeTiming::at(std::time::Instant::now())));
        self.submit_inner(command,args,deadline,timing,Some(guard))
    }
    fn submit_inner(&self, command: &str, args: Value, deadline: Instant, timing: Option<Arc<NativeTiming>>, guard:Option<WriteGuard>) -> Result<Ticket, Error> {
        if !self.alive() { return Err(Error::new("unavailable", format!("native {} is not available", self.inner.codec.name()))); }
        if deadline <= Instant::now() { return Err(Error::new("timeout", "deadline before native dispatch")); }
        if !args.is_object() { return Err(Error::new("invalid", "native arguments must be an object")); }
        let id = format!("n{}",self.inner.serial.fetch_add(1,Ordering::Relaxed));
        let request = self.inner.codec.request(command, &id, args).map_err(|e| Error::new("invalid", e))?;
        let mut line = serde_json::to_vec(&request).map_err(|e|Error::new("invalid",e.to_string()))?;
        line.push(b'\n');
        if line.len() > MAX_RECORD { return Err(Error::new("too_large", "native record exceeds byte limit; not sent")); }
        let permit = self.inner.budget.clone().try_acquire_many_owned(line.len().max(64) as u32).map_err(|_|Error::new("overloaded","native output budget full; not sent"))?;
        let (tx,rx) = oneshot::channel();
        let (phase,check)=match guard{Some(guard)=>(guard.token.phase,Some(guard.check)),None=>(Arc::new(AtomicU8::new(QUEUED)),None)};
        {
            let mut pending = self.inner.pending.lock().unwrap();
            if pending.len() >= 32 { return Err(Error::new("overloaded","native pending limit; not sent")); }
            pending.insert(id.clone(),Pending { command:command.into(),result:tx,phase:phase.clone() });
        }
        let write = Write { id:Some(id.clone()),line,deadline,phase:phase.clone(),_permit:permit,timing:timing.clone(),completion:None,check };
        if self.inner.writes.try_send(write).is_err() {
            self.inner.pending.lock().unwrap().remove(&id);
            return Err(Error::new("overloaded","native write queue full; not sent"));
        }
        Ok(Ticket { id,result:Some(rx),phase,inner:Arc::downgrade(&self.inner),timing })
    }
    /// Metadata convenience. Input admission keeps its Ticket for a late receipt instead of using this timeout.
    pub async fn call(&self, command: &str, args: Value, timeout: Duration) -> Result<Reply, Error> {
        let mut ticket = self.submit(command,args,Instant::now()+timeout)?;
        match tokio::time::timeout(timeout,ticket.reply()).await {
            Ok(reply) => reply,
            Err(_) => {
                if ticket.cancel_before_write() || !ticket.write_begun() { Err(Error::new("timeout","native deadline before dispatch")) }
                else { Err(Error::unknown("timeout","native response deadline; outcome unknown after a write, never resent")) }
            }
        }
    }
    /// Send an uncorrelated typed record. Success means the whole line was written, not acknowledged.
    pub async fn notify(&self, command: &str, args: Value, deadline: Instant) -> Result<(), Error> {
        self.notify_guarded(command,args,deadline,WriteToken::new()).await
    }
    pub async fn notify_guarded(&self, command: &str, args: Value, deadline: Instant, token: WriteToken) -> Result<(), Error> {
        let phase=token.phase.clone();
        let queued=self.enqueue_notify_guarded(command,args,deadline,token)?;
        match tokio::time::timeout_at(deadline,queued.done()).await {
            Ok(result)=>result,
            Err(_) if revoke_unwritten(&phase)=>Err(Error::new("timeout","native notice expired before dispatch")),
            Err(_)=>Err(Error::unknown("timeout","native notice write outcome unknown")),
        }
    }
    /// Return at bounded writer admission, even when native input is blocked. Only `done` confirms a write.
    pub fn enqueue_notify(&self, command: &str, args: Value, deadline: Instant) -> Result<Notification, Error> {
        self.enqueue_notify_guarded(command,args,deadline,WriteToken::new())
    }
    fn enqueue_notify_guarded(&self, command: &str, args: Value, deadline: Instant, token: WriteToken) -> Result<Notification, Error> {
        if deadline<=Instant::now(){return Err(Error::new("timeout","deadline before native dispatch"));}
        if token.enqueued.swap(true,Ordering::SeqCst){return Err(Error::new("invalid","native write token already submitted"));}
        if token.phase.load(Ordering::SeqCst)==CANCELLED{return Err(Error::new("stale","native notice withdrawn before dispatch"));}
        if !self.alive() { return Err(Error::new("unavailable",format!("native {} is not available",self.inner.codec.name()))); }
        let Some(mut params) = args.as_object().cloned() else { return Err(Error::new("invalid","native arguments must be an object")); };
        params.insert("type".into(),json!(command));
        let mut line = serde_json::to_vec(&params).map_err(|e|Error::new("invalid",e.to_string()))?;
        line.push(b'\n');
        if line.len() > MAX_RECORD { return Err(Error::new("too_large","native record exceeds byte limit; not sent")); }
        let permit = self.inner.budget.clone().try_acquire_many_owned(line.len().max(64) as u32).map_err(|_|Error::new("overloaded","native output budget full; not sent"))?;
        let (done,result)=oneshot::channel();
        self.inner.writes.try_send(Write { id:None,line,deadline,phase:token.phase.clone(),_permit:permit,timing:None,completion:Some(done),check:None })
            .map_err(|_|Error::new("overloaded","native write queue full; not sent"))?;
        Ok(Notification {result:Some(result),token})
    }
}

async fn write_native(mut stdin: impl AsyncWrite + Unpin, mut writes: mpsc::Receiver<Write>, state: Arc<Inner>) {
    let mut exit = state.exit.subscribe();
    loop {
        let write = tokio::select! { value = writes.recv() => value, _ = exit.wait_for(|value|value.is_some()) => None };
        let Some(write) = write else { break; };
        // Validation can wait on bounded host IO, but never on native RPC through
        // this same writer. Revocation still wins QUEUED -> CANCELLED while it waits.
        if Instant::now()<write.deadline && write.phase.load(Ordering::SeqCst)==QUEUED {
            if let Some(check)=&write.check {
                let checked=tokio::time::timeout_at(write.deadline,check()).await
                    .unwrap_or_else(|_|Err(Error::new("timeout","validation deadline before native dispatch")));
                if let Err(mut error)=checked {
                    error.may_have_acted=false;revoke_unwritten(&write.phase);
                    if let Some(id)=write.id{if let Some(pending)=state.pending.lock().unwrap().remove(&id){let _=pending.result.send(Err(error.clone()));}}
                    if let Some(done)=write.completion{let _=done.send(Err(error));}
                    continue;
                }
            }
        }
        let expired=Instant::now()>=write.deadline;
        if expired || write.phase.compare_exchange(QUEUED,WRITING,Ordering::SeqCst,Ordering::SeqCst).is_err() {
            write.phase.store(CANCELLED,Ordering::SeqCst);
            let error=if expired{Error::new("timeout","deadline before native dispatch")}else{Error::new("stale","native write withdrawn before dispatch")};
            if let Some(id) = write.id {
                if let Some(pending) = state.pending.lock().unwrap().remove(&id) { let _ = pending.result.send(Err(error.clone())); }
            }
            if let Some(done)=write.completion {let _=done.send(Err(error));}
            continue;
        }
        if let Some(timing) = &write.timing { timing.stamp(&timing.write_started); }
        let result = tokio::time::timeout(Duration::from_secs(5),async { stdin.write_all(&write.line).await?; stdin.flush().await }).await;
        if !matches!(result,Ok(Ok(()))) {
            if let Some(done)=write.completion {let _=done.send(Err(Error::unknown("io","native write failed/blocked; outcome unknown")));}
            state.protocol_error("native write failed/blocked; outcomes unknown"); break;
        }
        if let Some(timing) = &write.timing { timing.stamp(&timing.write_done); }
        let _ = write.phase.compare_exchange(WRITING,WRITTEN,Ordering::SeqCst,Ordering::SeqCst);
        if let Some(done)=write.completion {let _=done.send(Ok(()));}
    }
}

async fn read_native(stdout: impl AsyncRead + Unpin, state: Arc<Inner>) {
    let mut stdout = BufReader::new(stdout);
    let mut exit = state.exit.subscribe();
    let mut drain_deadline = None;
    let mut outcome=Drain::Eof;
    // Keep partial framing across cancellation by the child-exit arm below.
    let mut line = Vec::new();
    let mut record_bytes=0u64;
    let mut oversized=false;
    loop {
        if drain_deadline.is_none() && exit.borrow().is_some() { drain_deadline = Some(Instant::now()+Duration::from_secs(1)); }
        let read = async {
            loop {
                let bytes = stdout.fill_buf().await.map_err(|e|e.to_string())?;
                if bytes.is_empty() { return if record_bytes==0 { Ok::<bool,String>(false) } else { Err("native stdout ended mid-record".into()) }; }
                let end = bytes.iter().position(|b|*b == b'\n');
                let take = end.map(|at|at+1).unwrap_or(bytes.len());
                record_bytes=record_bytes.saturating_add(take as u64);
                if record_bytes>MAX_RECORD as u64 {
                    if !oversized && state.codec.oversized_record(&line,record_bytes).is_none() { return Err("native stdout record exceeds byte limit".into()); }
                    oversized=true; // Keep only the already-bounded envelope prefix, never append payload.
                } else { line.extend_from_slice(&bytes[..take]); }
                stdout.consume(take);
                if end.is_some() { return Ok(true); }
            }
        };
        let result = tokio::select! {
            result = read => result,
            _ = exit.changed(), if drain_deadline.is_none() => { drain_deadline = Some(Instant::now()+Duration::from_secs(1)); continue; },
            _ = async { if let Some(deadline) = drain_deadline { tokio::time::sleep_until(deadline).await; } else { std::future::pending::<()>().await; } } => {outcome=Drain::Cutoff;break;},
        };
        match result {
            Ok(false) => break,
            Err(error) => { state.protocol_error(error); break; }
            Ok(true) => {}
        }
        if oversized {
            // Partial framing/count/discard state lives outside the cancellable read future above.
            if let Some(omitted)=state.codec.oversized_record(&line,record_bytes) {
                (state.observe)(Event::Record(omitted.record));
                if omitted.may_be_reply { state.fail_pending_kind("incomplete","native reply unobserved after oversized record; outcome unknown, never resent"); }
            }
            oversized=false;record_bytes=0;line.clear();continue;
        }
        record_bytes=0;
        if line.iter().all(u8::is_ascii_whitespace) { line.clear(); continue; }
        let record: Value = match serde_json::from_slice(&line) { Ok(record) => record, Err(error) => { state.protocol_error(format!("invalid native JSON: {error}")); break; } };
        line.clear();
        if record["type"].as_str().is_none() { state.protocol_error("native record is not a typed object"); break; }
        let id = match state.codec.reply_id(&record) {
            Ok(id) => id,
            Err(error) => { state.protocol_error(error); break; }
        };
        if let Some(id) = id {
            let pending = state.pending.lock().unwrap().remove(&id);
            if let Some(pending) = pending {
                let reply = match state.codec.reply(&record, &pending.command) {
                    Ok(reply) => reply,
                    Err(error) => {
                        let _ = pending.result.send(Err(Error::unknown("protocol", error.clone())));
                        state.protocol_error(error); break;
                    }
                };
                pending.phase.store(REPLIED,Ordering::SeqCst);
                // Normalize observations before waking an effect/config caller on another thread.
                (state.observe)(Event::Record(record));
                let _ = pending.result.send(Ok(reply));
                continue;
            }
        }
        (state.observe)(Event::Record(record));
    }
    state.fail_pending("native stdout closed; pending outcomes unknown");
    // EOF may race normal process exit. Do not leave an owned process alive with no usable RPC.
    if !state.dead.load(Ordering::SeqCst) {
        let _ = tokio::time::timeout(Duration::from_millis(100),exit.wait_for(|value|value.is_some())).await;
        if !state.dead.load(Ordering::SeqCst) { state.protocol_error("native stdout closed while process remains alive"); }
    }
    if state.broken.load(Ordering::SeqCst){outcome=Drain::Protocol;}
    state.drained.send_replace(Some(outcome));
}

#[cfg(test)]
#[path = "native_process_failure_tests.rs"]
mod failure_tests;

async fn read_stderr(mut stderr: tokio::process::ChildStderr, state: Arc<Inner>) {
    let mut exit = state.exit.subscribe();
    let mut buf = [0;4096];
    loop {
        let read = tokio::select! { value = stderr.read(&mut buf) => value, _ = exit.wait_for(|value|value.is_some()) => break };
        let Ok(n) = read else { break; };
        if n == 0 { break; }
        state.stderr_total.fetch_add(n as u64,Ordering::Relaxed);
        let mut tail = state.stderr.lock().unwrap();
        tail.extend(&buf[..n]);
        while tail.len() > 65_536 { tail.pop_front(); }
    }
}

#[cfg(test)]
#[path="native_process_tests.rs"]
mod tests;
