//! JSON-RPC 2.0, one message per line, in both directions on one connection.
//!
//! Every vqro connection (client, extension, CLI) is symmetric: either side may send requests and
//! notifications. The core uses this to forward `command.invoke` to the extension that owns a command.

use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, AtomicU8, AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use tokio::io::{AsyncBufRead, AsyncBufReadExt, AsyncRead, AsyncWrite, AsyncWriteExt, BufReader};
use tokio::sync::{mpsc, oneshot, watch, OwnedSemaphorePermit, Semaphore};
use std::time::Duration;
use crate::queue;

mod envelope;
#[cfg(test)]
mod admission_tests;

pub const OUTBOUND_BYTES: usize = 5 * 1024 * 1024;
pub const STREAM_OUTBOUND_BYTES: usize = 1024 * 1024;
pub const CONTROL_BYTES: usize = OUTBOUND_BYTES - STREAM_OUTBOUND_BYTES;
pub const INBOUND_BYTES: usize = 4 * 1024 * 1024;
pub const MAX_PENDING_CALLS: usize = 128;
/// Recovery envelope: 16 MiB entries + 8 MiB live + 32 MiB resource allowance + 8 MiB metadata.
/// Larger legacy/external state gets an explicit too_large reply, never a transport disconnect.
pub const LARGE_REPLY_BYTES: usize = crate::limits::SNAPSHOT_BYTES;
pub const DEFAULT_CALL_TIMEOUT: Duration = Duration::from_secs(60);

/// An error with a stable `kind` (in `data.kind`), as herdr-core does.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RpcError {
    pub code: i64,
    pub message: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub data: Option<Value>,
}

impl RpcError {
    pub fn new(kind: &str, message: impl Into<String>) -> Self {
        RpcError { code: -32000, message: message.into(), data: Some(json!({ "kind": kind })) }
    }
    pub fn kind(&self) -> &str {
        self.data.as_ref().and_then(|d| d.get("kind")).and_then(|k| k.as_str()).unwrap_or("error")
    }
    pub fn method_not_found(method: &str) -> Self {
        RpcError { code: -32601, message: format!("unknown method {method}"), data: Some(json!({"kind": "unknown_method"})) }
    }
    pub fn invalid(message: impl Into<String>) -> Self {
        Self::new("invalid", message)
    }
}

impl std::fmt::Display for RpcError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{} ({})", self.message, self.kind())
    }
}

impl std::error::Error for RpcError {}

pub type RpcResult = Result<Value, RpcError>;

/// Something the other side sent us.
#[derive(Debug)]
pub enum Incoming {
    Request { id: Value, method: String, params: Value },
    Notification { method: String, params: Value },
}

struct PendingReply { result: RpcResult, _permit: Option<OwnedSemaphorePermit> }
/// Pending calls by id; `true` marks a reserved call (admitted by its caller's own budget, e.g. stream opens).
type Pending = Arc<Mutex<HashMap<u64, (oneshot::Sender<PendingReply>, bool)>>>;

/// Byte-bounded application ingress. Dequeue releases its charge; at most one additional record
/// may be in the consumer's hands. Overflow closes the connection rather than dropping messages.
pub struct IncomingReceiver { rx: queue::Receiver<Incoming>, limit: Arc<AtomicUsize>, shutdown: watch::Sender<bool>, closed: bool }
impl IncomingReceiver {
    fn accept(&mut self, item: &queue::Item<Incoming>) -> bool {
        // Registration can tighten a limit after the reader already queued a complete record.
        // Recheck its original byte charge, not reserialized params (which lose whitespace).
        if item.payload_bytes() > self.limit.load(Ordering::Acquire) {
            self.closed = true; self.shutdown.send_replace(true); false
        } else { true }
    }
    pub async fn recv(&mut self) -> Option<Incoming> {
        if self.closed { return None; }
        let item = self.rx.recv().await?;
        self.accept(&item).then_some(item.value)
    }
    pub fn try_recv(&mut self) -> Result<Incoming, mpsc::error::TryRecvError> {
        if self.closed { return Err(mpsc::error::TryRecvError::Disconnected); }
        let item = self.rx.try_recv()?;
        if self.accept(&item) { Ok(item.value) } else { Err(mpsc::error::TryRecvError::Disconnected) }
    }
    pub fn len(&self) -> usize { self.rx.len() }
    pub fn is_empty(&self) -> bool { self.rx.is_empty() }
    pub fn queued_bytes(&self) -> usize { self.rx.used_bytes() }
}

/// One side of a connection. Cheap to clone.
#[derive(Clone)]
pub struct Peer {
    control: queue::Sender<Outbound>,
    data: queue::Sender<Outbound>,
    large: queue::Sender<Outbound>,
    large_bytes: Arc<AtomicUsize>,
    record_limit: Arc<AtomicUsize>,
    read_ended: Arc<AtomicBool>,
    shutdown: watch::Sender<bool>,
    pending: Pending,
    next_id: Arc<AtomicU64>,
    admission: Arc<tokio::sync::RwLock<()>>,
    optional_request: Arc<Mutex<Option<u64>>>,
    optional_loading: Arc<AtomicBool>,
    recover_optional: Arc<AtomicBool>,
    label:Option<Arc<str>>,
}

struct Outbound {
    line: String,
    active: Option<Arc<AtomicBool>>,
    _large: Option<LargeCharge>,
    flushed: Option<oneshot::Sender<()>>,
    /// Normal stream end must follow the already-admitted control FIFO prefix.
    after_control: Option<oneshot::Receiver<()>>,
    request_write: Option<Arc<RequestWrite>>,
}
struct LargeCharge { bytes: usize, used: Arc<AtomicUsize> }
impl Drop for LargeCharge { fn drop(&mut self) { self.used.fetch_sub(self.bytes, Ordering::AcqRel); } }

/// A per-stream cancellation flag lets the writer discard bounded queued data after a gap,
/// without ever splicing or replaying a partially written JSON line.
pub struct StreamWriter {
    peer: Peer,
    id: u64,
    active: Arc<AtomicBool>,
}

impl StreamWriter {
    pub fn send(&self, data: String) -> bool {
        if self.peer.enqueue_stream(self.id, data, self.active.clone()) { true }
        else { self.active.store(false, Ordering::Relaxed); false }
    }

    pub fn close(&self, reason: Value) {
        self.active.store(false, Ordering::Relaxed);
        self.peer.notify("stream.closed", json!({"stream": self.id, "reason": reason}));
    }

    /// Normal backend closure follows all accepted bytes in the data queue. If even that marker
    /// cannot fit, report a gap instead of silently losing the final output.
    pub fn finish(&self, reason: Value) {
        self.finish_as("stream.closed", json!({"reason": reason}));
    }

    /// An ordered end/gap marker follows all accepted bytes, unlike control-priority notify.
    pub fn finish_as(&self, method: &str, params: Value) {
        let mut params = params.as_object().cloned().unwrap_or_default();
        params.insert("stream".into(), json!(self.id));
        let line = json!({"jsonrpc": "2.0", "method": method, "params": params}).to_string();
        let bytes = line.len() + 1;
        // Reuse the local control barrier, but NEVER wait here for socket flushing.
        // The bounded writer drains this finite prerequisite before writing the end.
        let (done, prerequisite) = oneshot::channel();
        if self.peer.control.try_send(Outbound { line: String::new(), active: None, _large: None,
            flushed: Some(done), after_control: None, request_write: None }, 64).is_err() {
            self.peer.close(); // Control exhaustion is a connection failure, as elsewhere.
            return;
        }
        if self.peer.data.try_send(Outbound { line, active: Some(self.active.clone()), _large: None,
            flushed: None, after_control: Some(prerequisite), request_write: None }, bytes).is_err() {
            self.close(json!({"reason": "slow_consumer"}));
        }
    }
}

// Cancellation, timeout and late replies must not leave an ever-growing pending-call map.
struct PendingCall { id: u64, pending: Pending }
impl Drop for PendingCall {
    fn drop(&mut self) { self.pending.lock().unwrap().remove(&self.id); }
}

const REQUEST_QUEUED:u8=0;
const REQUEST_WRITING:u8=1;
const REQUEST_WRITTEN:u8=2;
const REQUEST_CANCELLED:u8=3;
pub type RequestGuard = Arc<dyn Fn() -> Result<(), RpcError> + Send + Sync>;
struct RequestWrite {phase:AtomicU8,deadline:tokio::time::Instant,pending:Pending,id:u64,guard:Option<RequestGuard>}
impl RequestWrite {
    fn cancel_before_write(&self)->bool {
        matches!(self.phase.compare_exchange(REQUEST_QUEUED,REQUEST_CANCELLED,Ordering::SeqCst,Ordering::SeqCst),Ok(_)|Err(REQUEST_CANCELLED))
    }
    fn reject(&self,error:RpcError) {
        self.phase.store(REQUEST_CANCELLED,Ordering::SeqCst);
        if let Some((done,_))=self.pending.lock().unwrap().remove(&self.id) {
            let _=done.send(PendingReply {result:Err(error),_permit:None});
        }
    }
    fn expire(&self) {self.reject(RpcError::new("timeout","deadline before native dispatch"));}
}
/// A single bounded writer admission with a separately observed response. Dropping it never replays input.
/// Used by native adapters; ordinary symmetric RPC callers keep `call_with_timeout` semantics.
pub struct RequestTicket {
    receiver:oneshot::Receiver<PendingReply>,write:Arc<RequestWrite>,method:String,
    _pending:PendingCall,_admission:tokio::sync::OwnedRwLockReadGuard<()>,
}
impl RequestTicket {
    pub fn cancel_before_write(&self)->bool {self.write.cancel_before_write()}
    pub async fn reply(&mut self,limit:Duration)->RpcResult {
        with_deadline(&self.method,limit,async {
            (&mut self.receiver).await.map(|reply|reply.result)
                .unwrap_or_else(|_|Err(RpcError::new("disconnected","native response channel closed")))
        }).await
    }
}
impl Drop for RequestTicket {fn drop(&mut self){self.write.cancel_before_write();}}

struct OptionalRead { request: Arc<Mutex<Option<u64>>>, loading: Arc<AtomicBool> }
impl Drop for OptionalRead {
    fn drop(&mut self) {
        *self.request.lock().unwrap() = None;
        self.loading.store(false, Ordering::Release);
    }
}

enum Record { Data(Vec<u8>), Discarded(u64) }

async fn write_outbound<W: AsyncWrite + Unpin>(writer: &mut W, item: queue::Item<Outbound>) -> std::io::Result<()> {
    // Local FIFO barriers never emit an empty JSON record on the wire.
    if item.value.line.is_empty() {
        if let Some(done) = item.value.flushed { let _ = done.send(()); }
        return Ok(());
    }
    if item.value.active.as_ref().is_some_and(|a| !a.load(Ordering::Relaxed)) { return Ok(()); }
    if let Some(request)=&item.value.request_write {
        if tokio::time::Instant::now()>=request.deadline {request.expire();return Ok(());}
        if let Some(guard)=&request.guard {
            if let Err(error)=guard() {request.reject(error);return Ok(());}
        }
        if tokio::time::Instant::now()>=request.deadline
            || request.phase.compare_exchange(REQUEST_QUEUED,REQUEST_WRITING,Ordering::SeqCst,Ordering::SeqCst).is_err() {
            request.expire();return Ok(());
        }
    }
    // Permits stay charged through write/flush, including prerequisite controls.
    // An in-flight JSON line still finishes before control can overtake it.
    writer.write_all(item.value.line.as_bytes()).await?;
    writer.write_all(b"\n").await?;
    writer.flush().await?;
    if let Some(request)=&item.value.request_write {request.phase.store(REQUEST_WRITTEN,Ordering::SeqCst);}
    if let Some(done) = item.value.flushed { let _ = done.send(()); }
    Ok(())
}

async fn read_record<R: AsyncBufRead + Unpin>(reader: &mut R, limit: &AtomicUsize,
    recover: impl Fn() -> Option<u64>) -> std::io::Result<Option<Record>> {
    let mut line = Vec::new();
    let mut discarded: Option<(u64, envelope::Envelope)> = None;
    loop {
        let buf = reader.fill_buf().await?;
        if buf.is_empty() {
            if discarded.is_some() { return Err(std::io::Error::other("EOF in oversized record")); }
            return Ok(if line.is_empty() { None } else { Some(Record::Data(line)) });
        }
        let end = buf.iter().position(|b| *b == b'\n').map(|i| i + 1);
        let count = if discarded.is_some() { end.unwrap_or(buf.len()) } else {
            end.unwrap_or(buf.len()).min(limit.load(Ordering::Acquire).saturating_sub(line.len()) + 1)
        };
        if let Some((_, envelope)) = &mut discarded {
            if !envelope.feed(&buf[..count]) { return Err(std::io::Error::other("invalid oversized envelope")); }
        } else { line.extend_from_slice(&buf[..count]); }
        reader.consume(count);
        if discarded.is_none() && line.len() > limit.load(Ordering::Acquire) {
            let id = recover().ok_or_else(|| std::io::Error::other("record exceeds framing limit"))?;
            let mut envelope = envelope::Envelope::new();
            if !envelope.feed(&line) { return Err(std::io::Error::other("invalid oversized envelope")); }
            discarded = Some((id, envelope));
            // No content decoding, and no growth while draining subsequent chunks.
            line.clear();
        }
        if end == Some(count) {
            let record = if let Some((id, envelope)) = discarded {
                if envelope.response_id() != Some(id) { return Err(std::io::Error::other("oversized record does not identify optional reply")); }
                Record::Discarded(id)
            } else { Record::Data(line) };
            return Ok(Some(record));
        }
    }
}

impl Peer {
    /// Start reader and writer tasks. Incoming requests and notifications arrive on the receiver;
    /// it closes when the connection ends.
    pub fn spawn<R, W>(reader: R, writer: W) -> (Peer, IncomingReceiver)
    where
        R: AsyncRead + Unpin + Send + 'static,
        W: AsyncWrite + Unpin + Send + 'static,
    {
        Self::spawn_transport(reader,writer,false)
    }

    /// A serving application drains already-read requests and explicitly closes after flushing replies.
    /// Clean read EOF alone does not revoke its still-writable response half.
    pub(crate) fn spawn_serving<R,W>(reader:R,writer:W)->(Peer,IncomingReceiver)
    where R:AsyncRead+Unpin+Send+'static,W:AsyncWrite+Unpin+Send+'static {
        Self::spawn_transport(reader,writer,true)
    }

    fn spawn_transport<R,W>(reader:R,writer:W,drain_read_eof:bool)->(Peer,IncomingReceiver)
    where R:AsyncRead+Unpin+Send+'static,W:AsyncWrite+Unpin+Send+'static {
        Self::spawn_queues(reader, writer, drain_read_eof,
            queue::channel(OUTBOUND_BYTES - STREAM_OUTBOUND_BYTES), queue::channel(STREAM_OUTBOUND_BYTES))
    }

    #[cfg(test)]
    pub(crate) fn spawn_at_writer_poll_boundary<R,W>(reader:R,writer:W,hook:impl FnOnce()+Send+'static)->(Peer,IncomingReceiver)
    where R:AsyncRead+Unpin+Send+'static,W:AsyncWrite+Unpin+Send+'static {
        let (control, mut control_rx) = queue::channel(OUTBOUND_BYTES - STREAM_OUTBOUND_BYTES);
        let (data, mut data_rx) = queue::channel(STREAM_OUTBOUND_BYTES);
        let polled = Arc::new(AtomicBool::new(false));
        let first = polled.clone();
        control_rx.before_next_recv(move || { first.store(true, Ordering::SeqCst); });
        data_rx.before_next_recv(move || { assert!(polled.load(Ordering::SeqCst)); hook(); });
        Self::spawn_queues(reader, writer, false, (control, control_rx), (data, data_rx))
    }

    fn spawn_queues<R,W>(reader:R,writer:W,drain_read_eof:bool,
        (control, mut control_rx):(queue::Sender<Outbound>,queue::Receiver<Outbound>),
        (data, mut data_rx):(queue::Sender<Outbound>,queue::Receiver<Outbound>))->(Peer,IncomingReceiver)
    where R:AsyncRead+Unpin+Send+'static,W:AsyncWrite+Unpin+Send+'static {
        // The large slot charges one item, with actual bytes tracked separately through writing.
        let (large, mut large_rx) = queue::channel::<Outbound>(64);
        let large_bytes = Arc::new(AtomicUsize::new(0));
        let record_limit = Arc::new(AtomicUsize::new(LARGE_REPLY_BYTES));
        let read_ended=Arc::new(AtomicBool::new(false));
        let (in_tx, in_rx) = queue::channel::<Incoming>(INBOUND_BYTES);
        let response_budget = Arc::new(Semaphore::new(INBOUND_BYTES));
        let large_response = Arc::new(Semaphore::new(1));
        let pending: Pending = Arc::new(Mutex::new(HashMap::new()));
        let optional_request = Arc::new(Mutex::new(None));
        let optional_loading = Arc::new(AtomicBool::new(false));
        let recover_optional = Arc::new(AtomicBool::new(false));
        let (shutdown, _) = watch::channel(false);
        let (stop, mut stopped) = (shutdown.clone(), shutdown.subscribe());
        tokio::spawn(async move {
            let write = async {
                let mut writer = writer;
                let (mut large_done, mut control_done, mut data_done) = (false, false, false);
                loop {
                    let item = tokio::select! {
                        biased;
                        item = large_rx.recv(), if !large_done => { if item.is_none() { large_done = true; continue; } item },
                        item = control_rx.recv(), if !control_done => { if item.is_none() { control_done = true; continue; } item },
                        item = data_rx.recv(), if !data_done => { if item.is_none() { data_done = true; continue; } item },
                        else => break,
                    };
                    let mut item = item.unwrap();
                    if let Some(mut prerequisite) = item.value.after_control.take() {
                        loop {
                            match prerequisite.try_recv() {
                                Ok(()) => break,
                                Err(oneshot::error::TryRecvError::Closed) => return Err(std::io::Error::other("stream end control prerequisite closed")),
                                Err(oneshot::error::TryRecvError::Empty) => {}
                            }
                            let control = control_rx.recv().await.ok_or_else(|| std::io::Error::other("control queue closed before stream end"))?;
                            write_outbound(&mut writer, control).await?;
                        }
                    }
                    write_outbound(&mut writer, item).await?;
                }
                Ok::<(), std::io::Error>(())
            };
            tokio::select! { _ = write => {}, _ = stopped.changed() => {} }
            stop.send_replace(true);
        });

        let pend = pending.clone();
        let limit = record_limit.clone();
        let ended=read_ended.clone();
        let optional = optional_request.clone();
        let recover_enabled = recover_optional.clone();
        let (stop, mut stopped) = (shutdown.clone(), shutdown.subscribe());
        tokio::spawn(async move {
            let mut reader = BufReader::new(reader);
            let mut clean_eof=false;
            loop {
                let line = tokio::select! {
                    line = read_record(&mut reader, &limit, || {
                        if drain_read_eof || !recover_enabled.load(Ordering::Acquire) { return None; }
                        let pending = pend.lock().unwrap();
                        let id = (*optional.lock().unwrap())?;
                        (pending.len() == 1 && pending.contains_key(&id)).then_some(id)
                    }) => match line {
                        Ok(Some(Record::Data(line))) => line,
                        Ok(Some(Record::Discarded(id))) => {
                            let mut pending = pend.lock().unwrap();
                            if pending.len() != 1 || *optional.lock().unwrap() != Some(id) { break; }
                            let Some((tx, _)) = pending.remove(&id) else { break; };
                            let _ = tx.send(PendingReply { result: Err(RpcError::new("too_large", "optional native reply exceeds record limit; discarded")), _permit: None });
                            continue;
                        }
                        Ok(None)=>{clean_eof=true;break}, Err(_)=>break
                    },
                    _ = stopped.changed() => break,
                };
                let bytes = line.len();
                if bytes > limit.load(Ordering::Acquire) { break; }
                let Ok(mut msg) = serde_json::from_slice::<Value>(&line) else { continue };
                if let Some(method) = msg.get("method").and_then(Value::as_str).map(str::to_owned) {
                    if bytes > INBOUND_BYTES { break; }
                    let params = msg.get_mut("params").map(std::mem::take).unwrap_or(Value::Null);
                    let incoming = match msg.get_mut("id").map(std::mem::take) {
                        Some(id) if !id.is_null() => Incoming::Request { id, method, params },
                        _ => Incoming::Notification { method, params },
                    };
                    if drain_read_eof {
                        // Serving (the core): a peer that outruns its bounded ingress is cut off.
                        if in_tx.try_send(incoming, bytes).is_err() { break; }
                    } else {
                        // A client reading from the core: wait for room instead of hanging up. The core
                        // then sees a slow viewer (bounded queues, slow_consumer stream closure) rather
                        // than this client dropping the whole connection under an output flood.
                        let sent = tokio::select! { sent = in_tx.send(incoming, bytes) => sent, _ = stopped.changed() => break };
                        if sent.is_err() { break; }
                    }
                } else if let Some(id) = msg.get("id").and_then(Value::as_u64) {
                    // Leave envelope headroom when opaque provider/extension replies are audited
                    // or forwarded; a malformed peer does not get to poison retained events.
                    if crate::limits::json_depth(&msg,crate::limits::MESSAGE_DEPTH).is_err() {break;}
                    let Some((tx, _)) = pend.lock().unwrap().remove(&id) else { continue };
                    let permit = if bytes > INBOUND_BYTES {
                        large_response.clone().try_acquire_owned()
                    } else { response_budget.clone().try_acquire_many_owned(bytes.max(64) as u32) };
                    let Ok(permit) = permit else { break; };
                    let result = match msg.get_mut("error").map(std::mem::take) {
                        Some(e) => Err(serde_json::from_value(e.clone()).unwrap_or_else(|_| RpcError::new("error", e.to_string()))),
                        None => Ok(msg.get_mut("result").map(std::mem::take).unwrap_or(Value::Null)),
                    };
                    let _ = tx.send(PendingReply { result, _permit: Some(permit) });
                }
            }
            ended.store(true,Ordering::Release);
            if !drain_read_eof || !clean_eof {stop.send_replace(true);}
            // No further response can arrive, even if the serving side can still send replies.
            for (_, (tx, _)) in pend.lock().unwrap().drain() {
                let _ = tx.send(PendingReply { result: Err(RpcError::new("disconnected", "connection closed")), _permit: None });
            }
        });

        let incoming = IncomingReceiver { rx: in_rx, limit: record_limit.clone(), shutdown: shutdown.clone(), closed: false };
        (Peer { control, data, large, large_bytes, record_limit, read_ended, shutdown, pending, next_id: Arc::new(AtomicU64::new(1)), admission: Arc::new(tokio::sync::RwLock::new(())), optional_request, optional_loading, recover_optional, label:None }, incoming)
    }

    /// A per-call diagnostic label, never a connection identity or authority.
    pub fn with_label(mut self,label:impl Into<Arc<str>>)->Self {self.label=Some(label.into());self}
    fn declare(&self,mut params:Value)->Value {
        if let(Some(label),Some(object))=(&self.label,params.as_object_mut()) {
            object.entry("label").or_insert_with(||json!(label.as_ref()));
        }
        params
    }
    pub async fn call(&self, method: &str, params: Value) -> RpcResult {
        self.call_with_timeout(method, params, DEFAULT_CALL_TIMEOUT).await
    }

    pub async fn call_with_timeout(&self, method: &str, params: Value, deadline: Duration) -> RpcResult {
        self.call_admitted(method, params, deadline, false).await
    }

    /// Nonblocking admission to the existing bounded control writer. Original expiry is checked at
    /// its actual QUEUED -> WRITING boundary; runtime replies can outlive the caller's provider reply.
    pub fn submit_call(&self,method:&str,params:Value,deadline:tokio::time::Instant)->Result<RequestTicket,RpcError> {
        self.submit_guarded_call(method,params,deadline,None)
    }
    /// An adapter-owned, nonblocking validation runs just before the writer's start boundary.
    pub fn submit_guarded_call(&self,method:&str,params:Value,deadline:tokio::time::Instant,guard:Option<RequestGuard>)->Result<RequestTicket,RpcError> {
        if deadline<=tokio::time::Instant::now(){return Err(RpcError::new("timeout","deadline before native admission"));}
        let admission=self.admission.clone().try_read_owned().map_err(|_|RpcError::new("busy","native link has an exclusive read; nothing queued"))?;
        let params=self.declare(params);
        let id=self.next_id.fetch_add(1,Ordering::Relaxed);
        let (done,receiver)=oneshot::channel();
        {
            let mut pending=self.pending.lock().unwrap();
            if self.read_ended.load(Ordering::Acquire) || self.is_closed(){return Err(RpcError::new("disconnected","native link closed before admission"));}
            if pending.values().filter(|(_,reserved)|!*reserved).count()>=MAX_PENDING_CALLS {
                return Err(RpcError::new("overloaded","native pending call limit; nothing queued"));
            }
            pending.insert(id,(done,false));
        }
        let pending=PendingCall{id,pending:self.pending.clone()};
        let message=json!({"jsonrpc":"2.0","id":id,"method":method,"params":params});
        crate::limits::json_depth(&message,crate::limits::MESSAGE_DEPTH)?;
        let line=message.to_string();let bytes=line.len()+1;
        if bytes>INBOUND_BYTES.min(self.record_limit.load(Ordering::Acquire)) {
            return Err(RpcError::new("too_large","native request exceeds record limit; nothing queued"));
        }
        let write=Arc::new(RequestWrite{phase:AtomicU8::new(REQUEST_QUEUED),deadline,pending:self.pending.clone(),id,guard});
        self.control.try_send(Outbound{line,active:None,_large:None,flushed:None,after_control:None,request_write:Some(write.clone())},bytes)
            .map_err(|_|RpcError::new("overloaded","native control writer full; nothing queued"))?;
        Ok(RequestTicket{receiver,write,method:method.into(),_pending:pending,_admission:admission})
    }

    /// CLI hello has no implicit wall-clock deadline once connected. Retain ordinary admission,
    /// disconnect handling and cancellation cleanup; callers can still impose an explicit timeout.
    pub(crate) async fn call_until_closed(&self, method: &str, params: Value) -> RpcResult {
        let _admission = self.admission.read().await;
        self.call_admitted_raw(method, params, None, false, false).await
    }

    /// A call admitted by the caller's own bounded budget (stream opens): it neither counts against
    /// nor is refused by MAX_PENDING_CALLS, so a burst of opens cannot starve effects or vice versa.
    /// It has **no bound of its own**: callers must hold a permit from their own semaphore.
    pub async fn call_reserved(&self, method: &str, params: Value, deadline: Duration) -> RpcResult {
        self.call_admitted(method, params, deadline, true).await
    }

    /// Opt in only for a native RPC link whose optional calls use exclusive admission.
    /// Core/server connections retain their fail-closed framing behavior.
    pub fn enable_optional_record_discard(&self) { self.recover_optional.store(true, Ordering::Release); }

    /// Bounded caller wait; the worker retains a single-flight tombstone until
    /// the native record drains (including after caller timeout/cancellation).
    /// Native close/process stop is independent of this admission gate.
    pub async fn call_optional_singleflight(&self, method: &str, params: Value, deadline: Duration) -> RpcResult {
        if !self.recover_optional.load(Ordering::Acquire) {
            return Err(RpcError::new("unsupported", "optional record discard is not enabled"));
        }
        let started = tokio::time::Instant::now();
        let exclusive = tokio::time::timeout(deadline, self.admission.clone().write_owned()).await
            .map_err(|_| RpcError::new("busy", "native link busy; earlier messages could not be shown"))?;
        if self.is_closed() { return Err(RpcError::new("disconnected", "connection closed")); }
        self.optional_loading.store(true, Ordering::Release);
        let peer = self.clone();
        let method = method.to_owned();
        let (done, result) = oneshot::channel();
        tokio::spawn(async move {
            let _exclusive = exclusive;
            let _loading = OptionalRead { request: peer.optional_request.clone(), loading: peer.optional_loading.clone() };
            let reply = peer.call_admitted_raw(&method, params, None, false, true).await;
            let _ = done.send(reply);
        });
        match tokio::time::timeout(deadline.saturating_sub(started.elapsed()), result).await {
            Ok(Ok(result)) => result,
            Ok(Err(_)) => Err(RpcError::new("disconnected", "optional native read ended")),
            Err(_) => Err(RpcError::new("timeout", "still loading earlier messages")),
        }
    }

    async fn call_admitted(&self, method: &str, params: Value, deadline: Duration, reserved: bool) -> RpcResult {
        let started = tokio::time::Instant::now();
        let _admission = tokio::time::timeout(deadline, self.admission.read()).await.map_err(|_| {
            if self.optional_loading.load(Ordering::Acquire) { RpcError::new("busy", "still loading earlier messages") }
            else { RpcError::new("timeout", "native admission deadline elapsed") }
        })?;
        self.call_admitted_raw(method, params, Some(deadline.saturating_sub(started.elapsed())), reserved, false).await
    }

    async fn call_admitted_raw(&self, method: &str, params: Value, deadline: Option<Duration>, reserved: bool, optional: bool) -> RpcResult {
        let params=self.declare(params);
        let id = self.next_id.fetch_add(1, Ordering::Relaxed);
        let (tx, rx) = oneshot::channel();
        {
            let mut pending = self.pending.lock().unwrap();
            if self.read_ended.load(Ordering::Acquire) {return Err(RpcError::new("disconnected","request input ended; peer cannot answer a new call"));}
            // Ordinary calls are counted directly: a reserved entry leaves the map with its reply, so the
            // count can never under-state ordinary calls in flight.
            if !reserved && pending.values().filter(|(_, r)| !*r).count() >= MAX_PENDING_CALLS { return Err(RpcError::new("overloaded", "pending call limit; request not sent")); }
            pending.insert(id, (tx, reserved));
            if optional { *self.optional_request.lock().unwrap() = Some(id); }
        }
        let _guard = PendingCall { id, pending: self.pending.clone() };
        let msg = json!({"jsonrpc": "2.0", "id": id, "method": method, "params": params});
        crate::limits::json_depth(&msg,crate::limits::MESSAGE_DEPTH)?;
        let line = msg.to_string();
        if line.len() + 1 > INBOUND_BYTES.min(self.record_limit.load(Ordering::Acquire)) {
            return Err(RpcError::new("too_large", "request exceeds record limit; not sent"));
        }
        if !self.send_control(line) {
            return Err(RpcError::new("disconnected", "connection closed or outbound control queue full"));
        }
        let reply = async {
            rx.await.map(|reply| reply.result).unwrap_or_else(|_| Err(RpcError::new("disconnected", "connection closed")))
        };
        match deadline {
            Some(deadline) => with_deadline(method, deadline, reply).await,
            None => reply.await,
        }
    }

    fn send_control(&self, line: String) -> bool {
        let bytes = line.len() + 1;
        if self.is_closed() || bytes > self.record_limit.load(Ordering::Acquire) || self.control.try_send(Outbound { line, active: None, _large: None, flushed: None, after_control: None, request_write: None }, bytes).is_err() {
            // No room even for recovery/control: disconnect rather than silently dropping replies
            // or events. Stream data has a smaller budget, leaving room for explicit stream closure.
            self.shutdown.send_replace(true);
            false
        } else { true }
    }

    pub fn stream_writer(&self, id: u64) -> StreamWriter {
        StreamWriter { peer: self.clone(), id, active: Arc::new(AtomicBool::new(true)) }
    }

    fn enqueue_stream(&self, stream: u64, data: String, active: Arc<AtomicBool>) -> bool {
        let line = json!({"jsonrpc": "2.0", "method": "stream.data", "params": {"stream": stream, "data": data}}).to_string();
        let bytes = line.len() + 1;
        if self.is_closed() || bytes > STREAM_OUTBOUND_BYTES { return false; }
        if !active.load(Ordering::Relaxed) { return false; }
        self.data.try_send(Outbound { line, active: Some(active), _large: None, flushed: None, after_control: None, request_write: None }, bytes).is_ok()
    }

    pub fn outbound_bytes(&self) -> usize { self.control.used_bytes() + self.data.used_bytes() + self.large_bytes.load(Ordering::Acquire) }

    pub fn close(&self) { self.shutdown.send_replace(true); }
    pub async fn closed(&self) {
        let mut stopped = self.shutdown.subscribe();
        if !*stopped.borrow() { let _ = stopped.changed().await; }
    }
    /// Framing cap, including replies; lowering it also affects a record currently being read.
    pub fn set_max_record_bytes(&self, bytes: usize) -> Result<(), RpcError> {
        if bytes == 0 || bytes > LARGE_REPLY_BYTES { return Err(RpcError::invalid("record limit outside transport envelope")); }
        self.record_limit.store(bytes, Ordering::Release);
        Ok(())
    }

    pub fn notify(&self, method: &str, params: Value) {
        let params=self.declare(params);
        if crate::limits::json_depth(&params,crate::limits::MESSAGE_DEPTH-1).is_err() {self.close();return;}
        self.send_control(json!({"jsonrpc": "2.0", "method": method, "params": params}).to_string());
    }

    /// Serialize a shared notification without constructing another owned Value envelope.
    /// The ordinary queue/depth/label rules are unchanged.
    pub(crate) fn notify_borrowed(&self, method:&str, params:&Value) {
        if self.label.is_some() {self.notify(method,params.clone());return;}
        if crate::limits::json_depth(params,crate::limits::MESSAGE_DEPTH-1).is_err() {self.close();return;}
        #[derive(Serialize)] struct Notification<'a> {jsonrpc:&'static str,method:&'a str,params:&'a Value}
        let message=Notification {jsonrpc:"2.0",method,params};
        self.send_control(serde_json::to_string(&message).expect("Value notification JSON"));
    }

    /// Barrier behind already queued control replies (large replies have higher priority).
    /// This confirms local transport flushing, not that the remote application read a reply.
    pub async fn flush_control(&self) -> bool {
        if self.is_closed() { return false; }
        let (done,flushed)=oneshot::channel();
        if self.control.send(Outbound { line:String::new(),active:None,_large:None,flushed:Some(done),after_control:None,request_write:None },64).await.is_err() { return false; }
        flushed.await.is_ok()
    }

    /// A small reply with a completion barrier, used before the caller can tear down this peer.
    /// Completion means local write/flush only, not that the other process read it.
    pub async fn respond_flushed(&self, id: Value, result: RpcResult) -> Result<(), RpcError> {
        let message=Self::reply_message(&id,result);
        let line = serde_json::to_string(&message).map_err(|_| RpcError::invalid("reply encoding failed"))?;
        let bytes = line.len() + 1;
        let (done, flushed) = oneshot::channel();
        if self.is_closed() || bytes > self.record_limit.load(Ordering::Acquire) || self.control.try_send(Outbound { line, active: None, _large: None, flushed: Some(done), after_control: None, request_write: None }, bytes).is_err() {
            self.close(); return Err(RpcError::new("disconnected", "reply could not be queued"));
        }
        match tokio::time::timeout(Duration::from_secs(1), flushed).await {
            Ok(Ok(())) => Ok(()),
            _ => { self.close(); Err(RpcError::new("disconnected", "reply flush unconfirmed")) }
        }
    }

    fn reply_message(id:&Value,result:RpcResult)->Value {
        let msg=match result {Ok(value)=>json!({"jsonrpc":"2.0","id":id,"result":value}),Err(error)=>json!({"jsonrpc":"2.0","id":id,"error":error})};
        if crate::limits::json_depth(&msg,crate::limits::MESSAGE_DEPTH).is_ok() {return msg;}
        // Execution may already have happened. Preserve that uncertainty on both ordinary
        // and completion-barrier replies, including malformed over-deep request ids.
        let (id,error)=Self::reply_depth_error(id);
        json!({"jsonrpc":"2.0","id":id,"error":error})
    }

    fn reply_depth_error(id:&Value)->(Value,RpcError) {
        let mut error=RpcError::new("too_large","reply JSON nesting exceeds recovery envelope; inspect state, do not replay");
        error.data.as_mut().unwrap()["outcome"]=json!("indeterminate");
        (if id.is_array()||id.is_object() {Value::Null}else{id.clone()},error)
    }

    /// Serialize immutable cached fragments straight into ONE wire line, not a Value tree and
    /// then another full JSON copy. Identical depth, envelope, queue and large-flight fences.
    pub(crate) fn respond_serialized(&self,id:Value,value:&impl Serialize) {
        #[derive(Serialize)] struct Reply<'a,T:Serialize> {id:&'a Value,jsonrpc:&'static str,result:&'a T}
        let message=Reply {id:&id,jsonrpc:"2.0",result:value};
        if !crate::limits::serialized_depth_within(&message,crate::limits::MESSAGE_DEPTH) {
            let (id,error)=Self::reply_depth_error(&id);self.respond(id,Err(error));return;
        }
        let bytes=crate::limits::encoded_bytes(&message).saturating_add(1);
        if bytes>self.record_limit.load(Ordering::Acquire) {
            self.send_control(json!({"jsonrpc":"2.0","id":id,"error":RpcError::new("too_large","reply exceeds recovery envelope; use recovery commands to revert/delete state")}).to_string());return;
        }
        match serde_json::to_string(&message) {
            Ok(line)=>self.enqueue_reply_line(&id,line,bytes),
            Err(_)=>self.respond(id,Err(RpcError::invalid("reply encoding failed"))),
        }
    }

    pub fn respond(&self, id: Value, result: RpcResult) {
        let msg=Self::reply_message(&id,result);
        let id=&msg["id"];
        let bytes = crate::limits::encoded_bytes(&msg).saturating_add(1);
        if bytes > self.record_limit.load(Ordering::Acquire) {
            let error = RpcError::new("too_large", "reply exceeds recovery envelope; use recovery commands to revert/delete state");
            self.send_control(json!({"jsonrpc":"2.0", "id":id, "error":error}).to_string());
            return;
        }
        let line = msg.to_string();
        self.enqueue_reply_line(id,line,bytes);
    }

    fn enqueue_reply_line(&self,id:&Value,line:String,bytes:usize) {
        debug_assert_eq!(line.len().saturating_add(1),bytes);
        let error = if bytes > CONTROL_BYTES {
            if self.large_bytes.compare_exchange(0, bytes, Ordering::AcqRel, Ordering::Acquire).is_err() {
                Some(RpcError::new("overloaded", "one large reply is already in flight"))
            } else {
                let charge = LargeCharge { bytes, used: self.large_bytes.clone() };
                if self.large.try_send(Outbound { line, active: None, _large: Some(charge), flushed: None, after_control: None, request_write: None }, 64).is_ok() { return; }
                Some(RpcError::new("disconnected", "large reply writer closed"))
            }
        } else { self.send_control(line); return; };
        self.send_control(json!({"jsonrpc":"2.0", "id":id, "error":error.unwrap()}).to_string());
    }

    pub fn is_closed(&self) -> bool {
        *self.shutdown.borrow() || self.control.is_closed() || self.data.is_closed()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::io::AsyncBufReadExt;

    async fn read_wire(reader:&mut(impl AsyncBufRead+Unpin))->Value {
        let mut line=String::new();
        let count=tokio::time::timeout(Duration::from_secs(5),reader.read_line(&mut line)).await.unwrap().unwrap();
        assert!(count>0);assert!(line.ends_with('\n'));
        serde_json::from_str(&line).unwrap()
    }

    async fn read_wire_bytes(reader:&mut(impl AsyncBufRead+Unpin))->Vec<u8> {
        let mut line=Vec::new();
        let count=tokio::time::timeout(Duration::from_secs(5),reader.read_until(b'\n',&mut line)).await.unwrap().unwrap();
        assert!(count>0);assert_eq!(line.last(),Some(&b'\n'));line
    }

    #[tokio::test]
    async fn borrowed_notifications_match_owned_payload_and_label_rules() {
        let (reader,_hold)=tokio::io::duplex(64);let(writer,remote)=tokio::io::duplex(4096);
        let(peer,_)=Peer::spawn(reader,writer);let mut remote=BufReader::new(remote);
        for label in [None,Some("fixture")] {
            let peer=label.map(|label|peer.clone().with_label(label)).unwrap_or_else(||peer.clone());
            for value in [json!({"text":"escaped κ [ ] { }","array":[[1]]}),json!({"label":"preserved","type":"view.content"}),Value::Null] {
                peer.notify("event",value.clone());let expected=read_wire_bytes(&mut remote).await;
                peer.notify_borrowed("event",&value);let actual=read_wire_bytes(&mut remote).await;
                assert_eq!(actual,expected);
            }
        }
        peer.close();
    }

    #[tokio::test]
    async fn borrowed_notifications_match_bytes_at_accepted_depth_and_record_boundaries() {
        let deep=(0..crate::limits::MESSAGE_DEPTH-1).fold(json!(0),|value,_|json!([value]));
        for value in [deep,json!({"text":"x".repeat(512)})] {
            let(reader,_hold)=tokio::io::duplex(64);let(writer,remote)=tokio::io::duplex(4096);
            let(peer,_)=Peer::spawn(reader,writer);let mut remote=BufReader::new(remote);
            let bytes=json!({"jsonrpc":"2.0","method":"event","params":value}).to_string().len()+1;
            peer.set_max_record_bytes(bytes).unwrap();
            peer.notify("event",value.clone());let expected=read_wire_bytes(&mut remote).await;
            peer.notify_borrowed("event",&value);let actual=read_wire_bytes(&mut remote).await;
            assert_eq!(actual,expected);assert_eq!(actual.len(),bytes);assert!(!peer.is_closed());
            peer.close();
        }
    }

    #[tokio::test]
    async fn borrowed_notifications_preserve_depth_and_record_refusals() {
        let deep=(0..crate::limits::MESSAGE_DEPTH).fold(json!(0),|value,_|json!([value]));
        for value in [deep,json!("x".repeat(2048))] {
            for borrowed in [false,true] {
                let(reader,_hold)=tokio::io::duplex(64);let(writer,_remote)=tokio::io::duplex(64);
                let(peer,_)=Peer::spawn(reader,writer);peer.set_max_record_bytes(1024).unwrap();
                if borrowed {peer.notify_borrowed("event",&value);} else {peer.notify("event",value.clone());}
                assert!(peer.is_closed(),"borrowed={borrowed}");
            }
        }
    }

    #[tokio::test]
    async fn serialized_replies_match_value_depth_and_record_fences() {
        let (reader,_hold)=tokio::io::duplex(64);let(writer,remote)=tokio::io::duplex(4096);
        let(peer,_)=Peer::spawn(reader,writer);let mut remote=BufReader::new(remote);
        peer.set_max_record_bytes(1024).unwrap();
        let deep=(0..crate::limits::MESSAGE_DEPTH).fold(json!("x".repeat(2048)),|value,_|json!([value]));
        for value in [json!({"text":"escaped \\\" \\\\ [ ] { } κ","array":[[1]]}),json!("x".repeat(2048)),deep] {
            let id=json!({"echo":[1]});
            peer.respond(id.clone(),Ok(value.clone()));let expected=read_wire(&mut remote).await;
            let fragment=serde_json::value::to_raw_value(&value).unwrap();
            peer.respond_serialized(id,&fragment);let actual=read_wire(&mut remote).await;
            assert_eq!(actual,expected);
            assert!(!peer.is_closed());
        }
        peer.close();
    }

    #[tokio::test]
    async fn serialized_large_reply_holds_charge_until_complete_and_never_splices_control() {
        let(reader,_hold)=tokio::io::duplex(64);let(writer,remote)=tokio::io::duplex(64*1024);
        let(peer,_)=Peer::spawn(reader,writer);let mut remote=BufReader::new(remote);
        let fragment=serde_json::value::to_raw_value(&"x".repeat(6*1024*1024)).unwrap();
        peer.respond_serialized(json!(1),&fragment);tokio::task::yield_now().await;
        let charged=peer.large_bytes.load(Ordering::Acquire);assert!(charged>6*1024*1024);
        peer.respond_serialized(json!(2),&fragment);
        assert_eq!(peer.large_bytes.load(Ordering::Acquire),charged);
        peer.respond(json!(3),Ok(json!("control")));
        let first=read_wire(&mut remote).await;assert_eq!(first["id"],1);assert_eq!(first["result"].as_str().unwrap().len(),6*1024*1024);
        let second=read_wire(&mut remote).await;assert_eq!(second["id"],2);assert_eq!(second["error"]["data"]["kind"],"overloaded");
        let third=read_wire(&mut remote).await;assert_eq!(third["id"],3);assert_eq!(third["result"],"control");
        assert_eq!(peer.large_bytes.load(Ordering::Acquire),0);assert!(!peer.is_closed());peer.close();
    }

    #[tokio::test]
    async fn serving_read_eof_keeps_replies_writable_but_refuses_new_callbacks() {
        let(raw,serving)=tokio::io::duplex(4096);let(r,w)=tokio::io::split(serving);
        let(peer,mut incoming)=Peer::spawn_serving(r,w);let(r,mut w)=tokio::io::split(raw);
        w.write_all(b"{\"jsonrpc\":\"2.0\",\"id\":7,\"method\":\"work\"}\n").await.unwrap();w.shutdown().await.unwrap();
        let Some(Incoming::Request{id,..})=incoming.recv().await else{panic!("missing request")};
        assert!(incoming.recv().await.is_none());assert!(!peer.is_closed());
        assert_eq!(peer.call("callback",Value::Null).await.unwrap_err().kind(),"disconnected");
        peer.respond_flushed(id,Ok(json!(42))).await.unwrap();
        let mut r=BufReader::new(r);let mut line=String::new();r.read_line(&mut line).await.unwrap();
        assert_eq!(serde_json::from_str::<Value>(&line).unwrap()["result"],42);peer.close();
    }

    #[tokio::test]
    async fn depth_fences_reject_unsent_calls_and_mark_unpublishable_replies_indeterminate() {
        fn nested(depth:usize)->Value {(0..depth).fold(Value::Null,|value,_|json!([value]))}
        let (a,b)=tokio::io::duplex(4096);let (r,w)=tokio::io::split(a);let(peer,_incoming)=Peer::spawn(r,w);
        let (r,w)=tokio::io::split(b);let(remote,mut requests)=Peer::spawn(r,w);
        let error=peer.call("too-deep",nested(crate::limits::MESSAGE_DEPTH)).await.unwrap_err();
        assert_eq!(error.data.unwrap()["outcome"],"rejected");assert!(peer.pending.lock().unwrap().is_empty());assert!(requests.try_recv().is_err());
        let p=peer.clone();let waiting=tokio::spawn(async move {p.call("effect",Value::Null).await});
        let id=match requests.recv().await.unwrap() {Incoming::Request {id,..}=>id,_=>panic!("request")};
        remote.respond(id,Ok(nested(crate::limits::MESSAGE_DEPTH)));
        let error=waiting.await.unwrap().unwrap_err();assert_eq!(error.kind(),"too_large");assert_eq!(error.data.unwrap()["outcome"],"indeterminate");
        let p=peer.clone();let waiting=tokio::spawn(async move {p.call("boundary",Value::Null).await});
        let id=match requests.recv().await.unwrap() {Incoming::Request {id,..}=>id,_=>panic!("request")};
        remote.respond(id,Ok(nested(crate::limits::MESSAGE_DEPTH-1)));
        assert_eq!(waiting.await.unwrap().unwrap(),nested(crate::limits::MESSAGE_DEPTH-1));
        let p=peer.clone();let waiting=tokio::spawn(async move {p.call("flushed-depth",Value::Null).await});
        let id=match requests.recv().await.unwrap() {Incoming::Request {id,..}=>id,_=>panic!("request")};
        remote.respond_flushed(id,Ok(nested(crate::limits::MESSAGE_DEPTH))).await.unwrap();
        let error=waiting.await.unwrap().unwrap_err();assert_eq!(error.data.unwrap()["outcome"],"indeterminate");
        peer.close();remote.close();
    }

    #[tokio::test]
    async fn normal_end_with_full_control_budget_disconnects_without_a_flush_wait() {
        let (socket, _unread_client) = tokio::io::duplex(64);
        let (r, w) = tokio::io::split(socket);
        let (peer, _incoming) = Peer::spawn(r, w);
        peer.control.try_send(Outbound { line:"x".repeat(CONTROL_BYTES), active:None, _large:None,
            flushed:None, after_control:None, request_write:None }, CONTROL_BYTES).unwrap();
        assert!(!peer.is_closed());
        peer.stream_writer(7).finish(json!({"reason":"closed"}));
        assert!(peer.is_closed(), "a control prerequisite that cannot fit is an explicit connection failure");
        assert!(peer.outbound_bytes() <= OUTBOUND_BYTES);
    }
    #[tokio::test]
    async fn stalled_writer_is_byte_bounded_and_keeps_room_for_explicit_close() {
        let (socket, client) = tokio::io::duplex(64);
        let (r, w) = tokio::io::split(socket);
        let (peer, _incoming) = Peer::spawn(r, w);
        let data = "x".repeat(64 * 1024);
        let mut sent = 0;
        let stream = peer.stream_writer(7);
        while stream.send(data.clone()) {
            sent += 1;
            assert!(peer.outbound_bytes() <= STREAM_OUTBOUND_BYTES);
        }
        assert!(sent > 0 && sent < 20);
        stream.close(json!({"reason": "slow_consumer"}));
        assert!(!peer.is_closed(), "data overflow leaves control capacity");
        assert!(peer.outbound_bytes() <= OUTBOUND_BYTES);
        let mut lines = BufReader::new(client).lines();
        for _ in 0..=sent {
            let line = tokio::time::timeout(Duration::from_secs(2), lines.next_line()).await.unwrap().unwrap().unwrap();
            let msg: Value = serde_json::from_str(&line).unwrap();
            if msg["method"] == "stream.closed" {
                assert_eq!(msg["params"]["reason"]["reason"], "slow_consumer");
                return;
            }
        }
        panic!("explicit close was lost behind the stalled writer");
    }

    #[tokio::test]
    async fn aggregate_reply_larger_than_backlog_budget_remains_recoverable() {
        let (a, b) = tokio::io::duplex(65536);
        let (ar, aw) = tokio::io::split(a);
        let (br, bw) = tokio::io::split(b);
        let (client, _) = Peer::spawn(ar, aw);
        let (server, mut incoming) = Peer::spawn(br, bw);
        let task = tokio::spawn(async move {
            let Some(Incoming::Request { id, .. }) = incoming.recv().await else { panic!("missing request") };
            server.respond(id, Ok(json!({"entries": "x".repeat(6 * 1024 * 1024)})));
            server
        });
        let reply = client.call("workspace.snapshot", Value::Null).await.expect("aggregate state must not be locked out by a backlog cap");
        assert_eq!(reply["entries"].as_str().unwrap().len(), 6 * 1024 * 1024);
        assert!(!task.await.unwrap().is_closed());
    }

    #[tokio::test]
    async fn undrained_incoming_queue_is_bounded_and_overflow_is_explicit() {
        // Serving side (the core): a peer that outruns its bounded ingress is cut off.
        let (reader, mut writer) = tokio::io::duplex(65536);
        let (peer, incoming) = Peer::spawn_serving(reader, tokio::io::sink());
        let line = format!("{}\n", json!({"jsonrpc":"2.0","method":"stream.data","params":{"data":"x".repeat(1024)}}));
        for _ in 0..20_000 {
            if writer.write_all(line.as_bytes()).await.is_err() { break; }
        }
        tokio::time::sleep(Duration::from_millis(50)).await;
        assert!(incoming.len() <= 4096, "undrained application queue retained {} records", incoming.len());
        assert!(peer.is_closed(), "overflow must close rather than silently lose records");
    }

    #[tokio::test]
    async fn a_client_behind_on_its_ingress_waits_instead_of_dropping_the_connection() {
        // A viewer that can't keep up with a flood stops reading: the core sees a slow viewer
        // (bounded queues, slow_consumer) instead of the client hanging up and reconnecting.
        let (reader, mut writer) = tokio::io::duplex(65536);
        let (peer, mut incoming) = Peer::spawn(reader, tokio::io::sink());
        let total = 8_000; // about 8 MiB: twice the ingress budget
        let flood = tokio::spawn(async move {
            for i in 0..total {
                let line = format!("{}\n", json!({"jsonrpc":"2.0","method":"stream.data","params":{"stream":i,"data":"x".repeat(1024)}}));
                writer.write_all(line.as_bytes()).await.unwrap();
            }
            writer
        });
        tokio::time::sleep(Duration::from_millis(100)).await;
        assert!(incoming.queued_bytes() <= INBOUND_BYTES, "ingress stays bounded");
        assert!(!flood.is_finished(), "the sender is held back, not buffered without bound");
        assert!(!peer.is_closed(), "a client behind on its ingress keeps its connection");
        for i in 0..total {
            let Some(Incoming::Notification { params, .. }) = incoming.recv().await else { panic!("record {i} lost") };
            assert_eq!(params["stream"], i, "in order, none dropped");
        }
        let _writer = flood.await.unwrap();
        assert!(!peer.is_closed());
    }

    #[tokio::test]
    async fn optional_oversized_reply_is_discarded_without_closing_native_pipe() {
        let (a, b) = tokio::io::duplex(256);
        let (ar, aw) = tokio::io::split(a); let (br, bw) = tokio::io::split(b);
        let (client, _) = Peer::spawn(ar, aw); let (server, mut incoming) = Peer::spawn(br, bw);
        client.set_max_record_bytes(512).unwrap();
        client.enable_optional_record_discard();
        let native = tokio::spawn(async move {
            while let Some(Incoming::Request { id, method, .. }) = incoming.recv().await {
                server.respond(id, Ok(if method == "history" { json!("x".repeat(4096)) } else { json!("alive") }));
            }
        });
        let error = client.call_optional_singleflight("history", Value::Null, Duration::from_secs(1)).await.unwrap_err();
        assert_eq!(error.kind(), "too_large");
        assert!(!client.is_closed());
        assert_eq!(client.call("control", Value::Null).await.unwrap(), "alive");
        client.close(); native.abort();
    }

    #[tokio::test]
    async fn timed_out_history_keeps_tombstone_until_late_oversized_record_drains() {
        let (a, b) = tokio::io::duplex(256);
        let (ar, aw) = tokio::io::split(a); let (br, bw) = tokio::io::split(b);
        let (client, _) = Peer::spawn(ar, aw); let (server, mut incoming) = Peer::spawn(br, bw);
        client.set_max_record_bytes(512).unwrap(); client.enable_optional_record_discard();
        let native = tokio::spawn(async move {
            while let Some(Incoming::Request { id, method, .. }) = incoming.recv().await {
                if method == "history" { tokio::time::sleep(Duration::from_millis(120)).await; }
                server.respond(id, Ok(if method == "history" { json!("x".repeat(4096)) } else { json!("alive") }));
            }
        });
        let error = client.call_optional_singleflight("history", Value::Null, Duration::from_millis(20)).await.unwrap_err();
        assert!(error.message.contains("still loading earlier messages"));
        let blocked = client.call_with_timeout("control", Value::Null, Duration::from_millis(20)).await.unwrap_err();
        assert!(blocked.message.contains("still loading earlier messages"));
        assert_eq!(client.call_with_timeout("control", Value::Null, Duration::from_secs(1)).await.unwrap(), "alive");
        assert!(!client.is_closed()); client.close(); native.abort();
    }

    #[tokio::test]
    async fn native_close_bypasses_hung_history_tombstone() {
        let (a, b) = tokio::io::duplex(256);
        let (ar, aw) = tokio::io::split(a); let (br, bw) = tokio::io::split(b);
        let (client, _) = Peer::spawn(ar, aw); let (_server, mut incoming) = Peer::spawn(br, bw);
        client.enable_optional_record_discard();
        let call = client.clone();
        let history = tokio::spawn(async move { call.call_optional_singleflight("history", Value::Null, Duration::from_millis(20)).await });
        assert!(matches!(incoming.recv().await, Some(Incoming::Request { .. })));
        client.close();
        tokio::time::timeout(Duration::from_secs(1), client.closed()).await.unwrap();
        assert_eq!(history.await.unwrap().unwrap_err().kind(), "disconnected");
        assert!(client.call_with_timeout("control", Value::Null, Duration::from_secs(1)).await.is_err());
    }

    #[tokio::test]
    async fn concurrent_nonoptional_requests_still_fail_closed_on_oversized_reply() {
        let (a, b) = tokio::io::duplex(256);
        let (ar, aw) = tokio::io::split(a); let (br, bw) = tokio::io::split(b);
        let (client, _) = Peer::spawn(ar, aw); let (server, mut incoming) = Peer::spawn(br, bw);
        client.set_max_record_bytes(512).unwrap(); client.enable_optional_record_discard();
        let first = client.clone(); let second = client.clone();
        let a = tokio::spawn(async move { first.call("one", Value::Null).await });
        let b = tokio::spawn(async move { second.call("two", Value::Null).await });
        let Some(Incoming::Request { id, .. }) = incoming.recv().await else { panic!() };
        assert!(matches!(incoming.recv().await, Some(Incoming::Request { .. })));
        server.respond(id, Ok(json!("x".repeat(4096))));
        assert!(a.await.unwrap().is_err()); assert!(b.await.unwrap().is_err());
        assert!(client.is_closed());
    }

    #[tokio::test]
    async fn record_limit_catches_unterminated_records_and_replies() {
        let (reader, mut raw) = tokio::io::duplex(4096);
        let (peer, _) = Peer::spawn(reader, tokio::io::sink());
        peer.set_max_record_bytes(128).unwrap();
        raw.write_all(&vec![b'x'; 129]).await.unwrap();
        tokio::time::timeout(Duration::from_secs(1), peer.closed()).await.unwrap();
        assert!(peer.is_closed());

        let (a, b) = tokio::io::duplex(4096);
        let (ar, aw) = tokio::io::split(a); let (br, bw) = tokio::io::split(b);
        let (client, _) = Peer::spawn(ar, aw); let (server, mut incoming) = Peer::spawn(br, bw);
        client.set_max_record_bytes(1024).unwrap();
        tokio::spawn(async move {
            if let Some(Incoming::Request { id, .. }) = incoming.recv().await { server.respond(id, Ok(json!("x".repeat(2048)))); }
            server.closed().await;
        });
        assert!(client.call("small_request", Value::Null).await.is_err());
        assert!(client.is_closed(), "registered-provider limit includes response records");
    }

    #[tokio::test]
    async fn large_slot_is_charged_through_write_and_exclusive() {
        let (reader, _hold) = tokio::io::duplex(64);
        let (writer, _stalled_reader) = tokio::io::duplex(64);
        let (peer, _) = Peer::spawn(reader, writer);
        peer.respond(json!(1), Ok(json!("x".repeat(6 * 1024 * 1024))));
        tokio::task::yield_now().await;
        assert!(peer.large_bytes.load(Ordering::Acquire) >= 6 * 1024 * 1024);
        peer.respond(json!(2), Ok(json!("x".repeat(6 * 1024 * 1024))));
        assert!(!peer.is_closed(), "busy large slot reports overload without disconnecting recovery");
        assert!(peer.outbound_bytes() < 7 * 1024 * 1024);
        peer.close();
    }

    #[tokio::test]
    async fn pending_calls_are_count_bounded_and_cancel_cleanly() {
        let (reader, _hold) = tokio::io::duplex(64);
        let (peer, _) = Peer::spawn(reader, tokio::io::sink());
        let tasks: Vec<_> = (0..MAX_PENDING_CALLS).map(|_| {
            let p = peer.clone(); tokio::spawn(async move { p.call("held", Value::Null).await })
        }).collect();
        tokio::time::timeout(Duration::from_secs(1), async {
            while peer.pending.lock().unwrap().len() != MAX_PENDING_CALLS { tokio::task::yield_now().await; }
        }).await.unwrap();
        assert_eq!(peer.call("not_sent", Value::Null).await.unwrap_err().kind(), "overloaded");
        for task in tasks { task.abort(); let _ = task.await; }
        assert!(peer.pending.lock().unwrap().is_empty());
    }

    #[tokio::test]
    async fn reserved_calls_neither_count_against_nor_are_refused_by_the_pending_limit() {
        let (reader, _hold) = tokio::io::duplex(64);
        let (peer, _) = Peer::spawn(reader, tokio::io::sink());
        // More reserved calls (stream opens) than MAX_PENDING_CALLS are admitted...
        let opens: Vec<_> = (0..MAX_PENDING_CALLS + 72).map(|_| {
            let p = peer.clone(); tokio::spawn(async move { p.call_reserved("stream.open", Value::Null, Duration::from_secs(30)).await })
        }).collect();
        tokio::time::timeout(Duration::from_secs(1), async {
            while peer.pending.lock().unwrap().len() != MAX_PENDING_CALLS + 72 { tokio::task::yield_now().await; }
        }).await.unwrap();
        // ...and ordinary calls still get all MAX_PENDING_CALLS slots of their own.
        let calls: Vec<_> = (0..MAX_PENDING_CALLS).map(|_| {
            let p = peer.clone(); tokio::spawn(async move { p.call("held", Value::Null).await })
        }).collect();
        tokio::time::timeout(Duration::from_secs(1), async {
            while peer.pending.lock().unwrap().len() != 2 * MAX_PENDING_CALLS + 72 { tokio::task::yield_now().await; }
        }).await.unwrap();
        assert_eq!(peer.call("not_sent", Value::Null).await.unwrap_err().kind(), "overloaded");
        for task in opens.into_iter().chain(calls) { task.abort(); let _ = task.await; }
        assert!(peer.pending.lock().unwrap().is_empty());
    }

    #[tokio::test]
    async fn tightening_a_record_limit_also_checks_already_queued_records() {
        let (a, b) = tokio::io::duplex(4096);
        let (r, w) = tokio::io::split(a);
        let (peer, mut incoming) = Peer::spawn(r, w);
        let (r, w) = tokio::io::split(b);
        let (sender, _rx) = Peer::spawn(r, w);
        sender.notify("queued", json!({"payload":"x".repeat(512)}));
        tokio::time::timeout(Duration::from_secs(1), async { while incoming.is_empty() { tokio::task::yield_now().await; } }).await.unwrap();
        peer.set_max_record_bytes(128).unwrap();
        assert!(incoming.recv().await.is_none());
        assert!(peer.is_closed());
    }

    #[tokio::test]
    async fn normal_close_preserves_final_output_order() {
        let (socket, client) = tokio::io::duplex(64);
        let (r, w) = tokio::io::split(socket);
        let (peer, _incoming) = Peer::spawn(r, w);
        let stream = peer.stream_writer(3);
        assert!(stream.send("YWJj".into()));
        stream.finish(json!({"reason": "finished"}));
        let mut lines = BufReader::new(client).lines();
        let first: Value = serde_json::from_str(&lines.next_line().await.unwrap().unwrap()).unwrap();
        let last: Value = serde_json::from_str(&lines.next_line().await.unwrap().unwrap()).unwrap();
        assert_eq!(first["method"], "stream.data");
        assert_eq!(first["params"]["data"], "YWJj");
        assert_eq!(last["method"], "stream.closed");
        assert_eq!(last["params"]["reason"]["reason"], "finished");
    }

    #[tokio::test]
    async fn gap_marker_follows_all_accepted_data() {
        let (a, b) = tokio::io::duplex(64);
        let (r, w) = tokio::io::split(a);
        let (peer, _) = Peer::spawn(r, w);
        let stream = peer.stream_writer(3);
        assert!(stream.send("YWJj".into()));
        stream.finish_as("stream.gap", json!({"reason":"paused"}));
        let mut lines = BufReader::new(b).lines();
        let data: Value = serde_json::from_str(&lines.next_line().await.unwrap().unwrap()).unwrap();
        let gap: Value = serde_json::from_str(&lines.next_line().await.unwrap().unwrap()).unwrap();
        assert_eq!(data["method"], "stream.data");
        assert_eq!(gap["method"], "stream.gap");
        assert_eq!(gap["params"]["stream"], 3);
    }

    #[tokio::test(start_paused = true)]
    async fn hello_until_closed_has_no_default_deadline_and_keeps_explicit_timeout_cleanup() {
        let (a, b) = tokio::io::duplex(4096);
        let (r, w) = tokio::io::split(a);
        let (peer, _) = Peer::spawn(r, w);
        let (r, w) = tokio::io::split(b);
        let (other, mut incoming) = Peer::spawn(r, w);
        let call = tokio::spawn({ let p = peer.clone(); async move { p.call_until_closed("hello", Value::Null).await } });
        let Some(Incoming::Request { id, .. }) = incoming.recv().await else { panic!("missing hello") };
        tokio::time::advance(DEFAULT_CALL_TIMEOUT * 2).await;
        assert!(!call.is_finished(), "no hidden default RPC deadline");
        other.respond(id, Ok(json!({"server":"private"})));
        assert_eq!(call.await.unwrap().unwrap()["server"], "private");
        assert!(peer.pending.lock().unwrap().is_empty());

        let explicit = tokio::spawn({ let p = peer.clone(); async move {
            tokio::time::timeout(Duration::from_secs(1), p.call_until_closed("hello", Value::Null)).await
        } });
        assert!(matches!(incoming.recv().await, Some(Incoming::Request { .. })));
        tokio::time::advance(Duration::from_secs(1)).await;
        assert!(explicit.await.unwrap().is_err());
        assert!(peer.pending.lock().unwrap().is_empty(), "explicit timeout cancels without replay");

        let call = tokio::spawn({ let p = peer.clone(); async move { p.call_until_closed("hello", Value::Null).await } });
        assert!(matches!(incoming.recv().await, Some(Incoming::Request { .. })));
        other.close();
        assert_eq!(call.await.unwrap().unwrap_err().kind(), "disconnected");
        assert!(peer.pending.lock().unwrap().is_empty());
    }

    #[tokio::test]
    async fn timed_out_and_cancelled_calls_remove_pending_entries_and_ignore_late_replies() {
        let (a, b) = tokio::io::duplex(4096);
        let (r, w) = tokio::io::split(a);
        let (peer, _) = Peer::spawn(r, w);
        let (r, w) = tokio::io::split(b);
        let (other, mut incoming) = Peer::spawn(r, w);
        let result = peer.call_with_timeout("hang", Value::Null, Duration::from_millis(10)).await.unwrap_err();
        assert_eq!(result.kind(), "timeout");
        assert_eq!(result.data.unwrap()["outcome"], "indeterminate");
        assert!(peer.pending.lock().unwrap().is_empty());
        let Some(Incoming::Request { id, .. }) = incoming.recv().await else { panic!("missing request") };
        other.respond(id, Ok(json!("late")));
        let task = tokio::spawn({ let p = peer.clone(); async move { p.call("cancel", Value::Null).await } });
        let Some(Incoming::Request { .. }) = incoming.recv().await else { panic!("missing request") };
        task.abort();
        let _ = task.await;
        assert!(peer.pending.lock().unwrap().is_empty());
    }
}

/// Shared effect deadline: expiry says nothing about whether the layer below already ran it.
pub async fn with_deadline<T>(method: &str, deadline: Duration, work: impl std::future::Future<Output = Result<T, RpcError>>) -> Result<T, RpcError> {
    match tokio::time::timeout(deadline, work).await {
        Ok(result) => result,
        Err(_) => {
            let mut error = RpcError::new("timeout", format!("{method} deadline expired; outcome indeterminate, do not resend automatically"));
            error.data.as_mut().unwrap()["outcome"] = json!("indeterminate");
            Err(error)
        }
    }
}

/// Parse params into a type, as an `invalid` error on failure.
pub fn params<T: serde::de::DeserializeOwned>(v: Value) -> Result<T, RpcError> {
    let v = if v.is_null() { json!({}) } else { v };
    serde_json::from_value(v).map_err(|e| RpcError::invalid(format!("bad params: {e}")))
}
