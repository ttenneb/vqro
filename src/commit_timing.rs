//! Bounded, best-effort slow-commit and snapshot-admission diagnostics. No payloads or workspace locks.
use std::{cell::Cell, fmt, io::Write, sync::{mpsc, OnceLock}, time::{Duration, Instant, SystemTime, UNIX_EPOCH}};
use sha2::{Digest,Sha256};

const THRESHOLD: Duration = Duration::from_secs(1);
const INTERVAL: Duration = Duration::from_secs(1);
const MAX_LINE_BYTES:usize=400;

#[derive(Clone,Copy,Default)]
enum RequestId { #[default] None, Unsigned(u64), Signed(i64), Float(f64), Hash(u32) }
impl fmt::Display for RequestId {
    fn fmt(&self,f:&mut fmt::Formatter<'_>)->fmt::Result {
        match self { Self::None=>f.write_str("none"),Self::Unsigned(n)=>write!(f,"{n}"),Self::Signed(n)=>write!(f,"{n}"),
            Self::Float(n)=>write!(f,"{n:e}"),Self::Hash(n)=>write!(f,"h:{n:08x}") }
    }
}
/// Existing wire identity only; never retain arbitrary string ids or request data.
#[derive(Clone,Copy,Default)]
pub(crate) struct Identity { connection:Option<u64>, request:RequestId }
impl Identity {
    pub(crate) fn rpc(connection:u64,id:&serde_json::Value)->Self {
        let request=match id {
            serde_json::Value::Number(n)=>n.as_u64().map(RequestId::Unsigned).or_else(||n.as_i64().map(RequestId::Signed))
                .or_else(||n.as_f64().map(RequestId::Float)).unwrap_or_default(),
            serde_json::Value::String(id)=>{let hash=Sha256::digest(id.as_bytes());RequestId::Hash(u32::from_be_bytes([hash[0],hash[1],hash[2],hash[3]]))},
            _=>RequestId::None,
        };
        Self {connection:Some(connection),request}
    }
}
#[derive(Clone,Copy,Default)]
pub(crate) struct Context { submitted_unix_ms:u64, identity:Identity }
impl Context {
    pub(crate) fn diagnostic(self)->serde_json::Value {
        serde_json::json!({"connection":self.identity.connection,"request":self.identity.request.to_string(),"ts_unix_ms":self.submitted_unix_ms})
    }
    pub(crate) fn submit(identity:Identity)->Self {
        // Sample once before Core locking/admission; only the detached writer formats it.
        let submitted_unix_ms=SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default()
            .as_millis().min(u64::MAX as u128) as u64;
        Self {submitted_unix_ms,identity}
    }
}

#[derive(Clone, Copy, Default, Debug)]
pub(crate) struct IoTimes {
    pub temp_sync: Duration,
    pub rename: Duration,
    pub dir_sync: Duration,
}
#[derive(Clone, Copy)]
pub(crate) enum IoStage {
    TempSync,
    Rename,
    #[cfg(unix)]
    DirSync,
}
thread_local! { static IO: Cell<Option<IoTimes>> = const { Cell::new(None) }; }

/// Merge fixed-size spans returned by the physical I/O owner into its waiting caller's
/// existing diagnostic scope. A caller without a capture scope has nothing to record.
pub(crate) fn merge_io(times:IoTimes) {
    if let Some(mut current)=IO.get() {
        current.temp_sync=current.temp_sync.saturating_add(times.temp_sync);
        current.rename=current.rename.saturating_add(times.rename);
        current.dir_sync=current.dir_sync.saturating_add(times.dir_sync);
        IO.set(Some(current));
    }
}

/// Only the dispatched physical writer collects these values. Restore previous
/// state even on panic, so a reused worker cannot leak another commit's times.
pub(crate) fn capture_io<T>(work: impl FnOnce() -> T) -> (T, IoTimes) {
    struct Restore(Option<IoTimes>);
    impl Drop for Restore {
        fn drop(&mut self) { IO.set(self.0); }
    }
    let restore = Restore(IO.replace(Some(IoTimes::default())));
    let result = work();
    let times = IO.get().unwrap_or_default();
    drop(restore);
    (result, times)
}

pub(crate) fn io<T>(stage: IoStage, work: impl FnOnce() -> T) -> T {
    if IO.get().is_none() { return work(); }
    let start = Instant::now();
    let result = work();
    let elapsed = start.elapsed();
    if let Some(mut times) = IO.get() {
        let field = match stage {
            IoStage::TempSync => &mut times.temp_sync,
            IoStage::Rename => &mut times.rename,
            #[cfg(unix)]
            IoStage::DirSync => &mut times.dir_sync,
        };
        *field = field.saturating_add(elapsed);
        IO.set(Some(times));
    }
    result
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Stage { Persist, Adopt, Hook, Receipt }
impl Stage {
    fn name(self) -> &'static str {
        match self { Self::Persist=>"persist",Self::Adopt=>"adopt",Self::Hook=>"hook",Self::Receipt=>"receipt" }
    }
}

#[derive(Clone, Copy, Default)]
pub(crate) struct Times {
    pub queue: Duration,
    pub persist: Duration,
    pub io: IoTimes,
    pub adopt: Duration,
    pub hook: Duration,
    pub receipt: Duration,
    /// Members sharing one physical workspace barrier (zero for the singleton path).
    pub group: u32,
    pub active: Option<Stage>,
}
impl Times {
    fn set(&mut self, stage: Stage, elapsed: Duration) {
        match stage {
            Stage::Persist=>self.persist=elapsed, Stage::Adopt=>self.adopt=elapsed,
            Stage::Hook=>self.hook=elapsed, Stage::Receipt=>self.receipt=elapsed,
        }
    }
    fn other(&self, total: Duration) -> Duration {
        total.saturating_sub(self.queue.saturating_add(self.persist).saturating_add(self.adopt)
                            .saturating_add(self.hook).saturating_add(self.receipt))
    }
    fn slowest(&self, total: Duration) -> &'static str {
        if let Some(active)=self.active {return active.name();}
        let io = self.io.temp_sync.saturating_add(self.io.rename).saturating_add(self.io.dir_sync);
        [("queue", self.queue), ("persist", self.persist.saturating_sub(io)),
         ("temp_sync", self.io.temp_sync), ("rename", self.io.rename), ("dir_sync", self.io.dir_sync),
         ("adopt", self.adopt), ("hook", self.hook), ("receipt", self.receipt), ("other", self.other(total))]
            .into_iter().max_by_key(|(_, elapsed)| *elapsed).unwrap().0
    }
}

/// Fixed-size handoff: no formatting or sink access on committer progress.
#[derive(Clone, Copy)]
struct Record { total: Duration, times: Times, suppressed: u64, context:Context, snapshot:Option<SnapshotRecord>, identity:Option<crate::identity_timing::Times> }
#[derive(Clone,Copy)]
pub(crate) enum SnapshotMethod {Workspace,Operational,Page}
impl SnapshotMethod {
    fn name(self)->&'static str {match self {Self::Workspace=>"workspace.snapshot",Self::Operational=>"operational.snapshot",Self::Page=>"operational.list"}}
}
#[derive(Clone,Copy)]
enum SnapshotState {Waiting,Granted,Cancelled,Stopped}
impl SnapshotState {
    fn name(self)->&'static str {match self {Self::Waiting=>"waiting",Self::Granted=>"granted",Self::Cancelled=>"cancelled",Self::Stopped=>"stopped"}}
}
#[derive(Clone,Copy)]
struct SnapshotRecord {method:SnapshotMethod,provider:bool,state:SnapshotState}
impl Record {
    fn line(&self) -> String {
        let (total, times) = (self.total, &self.times);
        let ms = |time: Duration| time.as_millis().min(u32::MAX as u128) as u32;
        if let Some(identity)=self.identity {
            let line=format!("vqro: slow_identity total_ms={} persist_ms={} temp_sync_ms={} rename_ms={} dir_sync_ms={} core_lock_ms={} core_wait_ms={} writes={} suppressed={} ts_unix_ms={} conn={} req={}",
                ms(total),ms(identity.persist),ms(identity.io.temp_sync),ms(identity.io.rename),ms(identity.io.dir_sync),ms(identity.lock_hold),ms(identity.lock_wait),identity.writes,self.suppressed,
                self.context.submitted_unix_ms,self.context.identity.connection.map(|id|id.to_string()).unwrap_or_else(||"none".into()),self.context.identity.request);
            debug_assert!(line.len()+1<=MAX_LINE_BYTES);return line;
        }
        if let Some(snapshot)=self.snapshot {
            let line=format!("vqro: slow_snapshot_admission wait_ms={} method={} pool={} state={} suppressed={} ts_unix_ms={} conn={} req={}",
                ms(total),snapshot.method.name(),if snapshot.provider {"provider"}else{"ordinary"},snapshot.state.name(),self.suppressed,
                self.context.submitted_unix_ms,self.context.identity.connection.map(|id|id.to_string()).unwrap_or_else(||"none".into()),self.context.identity.request);
            debug_assert!(line.len()+1<=MAX_LINE_BYTES);return line;
        }
        let line=format!("vqro: slow_commit total_ms={} queue_ms={} persist_ms={} temp_sync_ms={} rename_ms={} dir_sync_ms={} adopt_ms={} hook_ms={} receipt_ms={} other_ms={} group={} active={} slow={} suppressed={} ts_unix_ms={} conn={} req={}",
            ms(total), ms(times.queue), ms(times.persist), ms(times.io.temp_sync), ms(times.io.rename),
            ms(times.io.dir_sync), ms(times.adopt), ms(times.hook), ms(times.receipt), ms(times.other(total)),times.group,
            times.active.map_or("none",Stage::name), times.slowest(total), self.suppressed,
            self.context.submitted_unix_ms,self.context.identity.connection.map(|id|id.to_string()).unwrap_or_else(||"none".into()),self.context.identity.request);
        debug_assert!(line.len()+1<=MAX_LINE_BYTES);
        line
    }
}

/// One process-wide detached writer, one queued record and one in flight. Never
/// joined by commit or shutdown. Failed spawn/closed/full queue is diagnostic loss,
/// not a commit dependency. Blocking stdio and formatting live only on this thread.
#[derive(Clone)]
pub(crate) struct Sink(Option<mpsc::SyncSender<Record>>);
impl Sink {
    pub(crate) fn global() -> Self {
        static SINK: OnceLock<Sink> = OnceLock::new();
        SINK.get_or_init(|| Self::spawn(|line| writeln!(std::io::stderr(), "{line}"))).clone()
    }
    fn spawn(mut write: impl FnMut(&str) -> std::io::Result<()> + Send + 'static) -> Self {
        let (sender, receiver) = mpsc::sync_channel::<Record>(1);
        let spawned = std::thread::Builder::new().name("vqro-diagnostics".into()).spawn(move || {
            let mut last: Option<Instant> = None;
            while let Ok(record) = receiver.recv() {
                // A blocked sink cannot turn the one-record backlog into a burst.
                if let Some(last) = last {
                    std::thread::sleep(INTERVAL.saturating_sub(last.elapsed()));
                }
                let _ = write(&record.line());
                last = Some(Instant::now());
            }
        });
        if spawned.is_ok() { Self(Some(sender)) } else { Self(None) }
    }
    pub(crate) fn identity(&self,context:Context,total:Duration,identity:crate::identity_timing::Times,suppressed:u64)->bool {
        self.try_send(Record {total,times:Times::default(),suppressed,context,snapshot:None,identity:Some(identity)})
    }
    fn try_send(&self, record: Record) -> bool {
        self.0.as_ref().is_some_and(|sender| sender.try_send(record).is_ok())
    }
    #[cfg(test)]
    pub(crate) fn test_writer(write: impl FnMut(&str) -> std::io::Result<()> + Send + 'static) -> Self {
        Self::spawn(write)
    }
}

/// Owned by the one committer worker; clock samples are injectable. Full or
/// unavailable handoffs count with rate-suppressed attempts in the next record.
pub(crate) struct Reporter { last: Option<Instant>, suppressed: u64, sink: Sink }
impl Reporter {
    pub(crate) fn new(sink: Sink) -> Self { Self { last: None, suppressed: 0, sink } }
    #[cfg(test)]
    fn record(&mut self, now: Instant, total: Duration, times: Times) -> bool {
        self.record_context(now,total,times,Context::default())
    }
    pub(crate) fn completed(&mut self,started:Instant,context:Context,times:Times){
        let now=Instant::now();self.record_context(now,now.saturating_duration_since(started),times,context);
    }
    fn record_context(&mut self, now: Instant, total: Duration, times: Times, context:Context) -> bool {
        if total <= THRESHOLD { return false; }
        self.send(now,Record {total,times,suppressed:0,context,snapshot:None,identity:None})
    }
    fn record_snapshot(&mut self,now:Instant,total:Duration,context:Context,snapshot:SnapshotRecord)->bool {
        if total < THRESHOLD {return false;}
        self.send(now,Record {total,times:Times::default(),suppressed:0,context,snapshot:Some(snapshot),identity:None})
    }
    fn send(&mut self,now:Instant,mut record:Record)->bool {
        if self.last.is_some_and(|last| now.saturating_duration_since(last) < INTERVAL) {
            self.suppressed = self.suppressed.saturating_add(1);
            return false;
        }
        record.suppressed=self.suppressed;
        if !self.sink.try_send(record) {
            self.suppressed = self.suppressed.saturating_add(1);
            return false;
        }
        self.last = Some(now);
        self.suppressed = 0;
        true
    }
}

/// One threshold observation while queued, then its actual result (including future
/// cancellation). Shared bounded sink/rate limiter: never blocks admission on logging.
pub(crate) struct SnapshotWait {started:tokio::time::Instant,context:Context,record:SnapshotRecord}
impl SnapshotWait {
    pub(crate) fn new(identity:Identity,method:SnapshotMethod,provider:bool)->Self {
        Self {started:tokio::time::Instant::now(),context:Context::submit(identity),record:SnapshotRecord {method,provider,state:SnapshotState::Cancelled}}
    }
    fn report(&self,state:SnapshotState) {
        let elapsed=self.started.elapsed();if elapsed<THRESHOLD {return;}
        static REPORTER:OnceLock<std::sync::Mutex<Reporter>>=OnceLock::new();
        let reporter=REPORTER.get_or_init(||std::sync::Mutex::new(Reporter::new(Sink::global())));
        if let Ok(mut reporter)=reporter.try_lock() {
            reporter.record_snapshot(Instant::now(),elapsed,self.context,SnapshotRecord {state,..self.record});
        }
    }
    pub(crate) fn waiting(&self) {self.report(SnapshotState::Waiting);}
    pub(crate) fn finish(&mut self,result:&Result<tokio::sync::OwnedSemaphorePermit,crate::rpc::RpcError>) {
        self.record.state=match result {Ok(_)=>SnapshotState::Granted,Err(error) if error.kind()=="disconnected"=>SnapshotState::Cancelled,Err(_)=>SnapshotState::Stopped};
    }
}
impl Drop for SnapshotWait {fn drop(&mut self){self.report(self.record.state);}}

/// Completion owner explicitly finishes this only after receipt and permit release.
pub(crate) struct Trace<'a> {
    started: Instant,
    reporter: &'a mut Reporter,
    active: Option<(Stage, Instant)>,
    context:Context,
    pub times: Times,
}
impl<'a> Trace<'a> {
    pub(crate) fn new(started: Instant, context:Context, reporter: &'a mut Reporter) -> Self {
        Self { started, reporter, active:None, context, times: Times { queue: started.elapsed(), ..Times::default() } }
    }
    pub(crate) fn begin(&mut self, stage: Stage) { self.begin_at(stage,Instant::now()); }
    fn begin_at(&mut self, stage: Stage, now: Instant) { self.active=Some((stage,now)); }
    pub(crate) fn end(&mut self, stage: Stage, elapsed: Duration) {
        self.times.set(stage,elapsed);
        self.active=None;
    }
    pub(crate) fn abandon(&mut self) { self.abandon_at(Instant::now()); }
    fn abandon_at(&mut self, now: Instant) {
        if let Some((stage,started))=self.active.take() {
            self.times.set(stage,now.saturating_duration_since(started));
            self.times.active=Some(stage);
        }
    }
    pub(crate) fn finish(&mut self) { self.finish_at(Instant::now()); }
    fn finish_at(&mut self, now: Instant) {
        self.abandon_at(now);
        self.reporter.record_context(now, now.saturating_duration_since(self.started), self.times,self.context);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn reporter() -> (Reporter, mpsc::Receiver<Record>) {
        let (sender, receiver)=mpsc::sync_channel(1);
        (Reporter::new(Sink(Some(sender))),receiver)
    }

    #[test]
    fn identity_line_is_bounded_and_keeps_sanitized_request_locator() {
        let context=Context {submitted_unix_ms:17,identity:Identity::rpc(42,&serde_json::json!("PRIVATE_REQUEST_SECRET"))};
        let line=Record {total:Duration::MAX,times:Times::default(),suppressed:u64::MAX,context,snapshot:None,
            identity:Some(crate::identity_timing::Times {persist:Duration::MAX,io:IoTimes {temp_sync:Duration::MAX,rename:Duration::MAX,dir_sync:Duration::MAX},lock_hold:Duration::MAX,lock_wait:Duration::MAX,writes:u32::MAX})}.line();
        assert!(line.len()+1<=MAX_LINE_BYTES);assert!(line.contains("slow_identity"));assert!(line.contains("conn=42 req=h:"));
        assert!(!line.contains("PRIVATE_REQUEST_SECRET"));assert_eq!(context.diagnostic()["connection"],42);
    }

    #[test]
    fn slow_line_has_submit_wall_milliseconds() {
        let (mut log,receiver)=reporter();
        log.record(Instant::now(),Duration::from_secs(2),Times::default());
        let line=receiver.try_recv().unwrap().line();
        let timestamp=line.split_whitespace().find_map(|part|part.strip_prefix("ts_unix_ms=")).expect("submit timestamp missing");
        assert_eq!(timestamp.parse::<u64>().unwrap(),0);
    }

    #[test]
    fn request_identity_is_numeric_or_hashed_never_raw_string() {
        for (id,expected) in [(serde_json::json!(u64::MAX),"18446744073709551615"),
                              (serde_json::json!(i64::MIN),"-9223372036854775808"),
                              (serde_json::json!(1.5),"1.5e0"),
                              (serde_json::json!("abc"),"h:ba7816bf")] {
            let context=Context {submitted_unix_ms:1709251199123,identity:Identity::rpc(42,&id)};
            let line=Record {total:Duration::from_secs(2),times:Times::default(),suppressed:0,context,snapshot:None,identity:None}.line();
            assert!(line.contains(&format!("conn=42 req={expected}")),"{line}");
            assert!(line.contains("ts_unix_ms=1709251199123"),"{line}");
            assert!(!line.contains("abc"));
            assert!(line.len()+1<=MAX_LINE_BYTES);
        }
        let secret="private-string-id\\nnot-a-log-line";
        let identity=Identity::rpc(7,&serde_json::json!(secret));
        let text=identity.request.to_string();
        assert_eq!(text.len(),10);assert!(text.starts_with("h:"));assert!(!text.contains(secret));
    }

    #[test]
    fn queued_record_keeps_captured_submit_time_not_later_writer_time() {
        let (mut log,receiver)=reporter();
        let context=Context {submitted_unix_ms:1709251199123,identity:Identity::rpc(9,&serde_json::json!(71))};
        let now=Instant::now();
        for elapsed in [0,60] {
            log.record_context(now+Duration::from_secs(elapsed),Duration::from_secs(2),Times::default(),context);
            let line=receiver.try_recv().unwrap().line();
            assert!(line.contains("ts_unix_ms=1709251199123 conn=9 req=71"),"{line}");
        }
    }

    #[test]
    fn slow_line_explicitly_identifies_internal_request_absence() {
        let (mut log,receiver)=reporter();
        log.record(Instant::now(),Duration::from_secs(2),Times::default());
        let line=receiver.try_recv().unwrap().line();
        assert!(line.contains("conn=none req=none"),"{line}");
    }

    #[test]
    fn fast_commit_and_exact_threshold_emit_nothing() {
        let (mut log, receiver) = reporter();
        let clock = Instant::now();
        let mut store = crate::store::Store::in_memory();
        store.apply("fixture", None, vec![crate::store::Op::Set {
            key: "doc/fixture".into(), value: serde_json::json!(1), expect: None,
        }]).unwrap();
        assert!(!log.record(clock, Duration::ZERO, Times::default()));
        assert!(!log.record(clock, THRESHOLD, Times::default()));
        assert_eq!(log.suppressed, 0);
        assert!(matches!(receiver.try_recv(),Err(mpsc::TryRecvError::Empty)));
    }

    #[test]
    fn injected_clock_controls_rate_limit_and_suppressed_count() {
        let clock = Instant::now();
        let slow = Duration::from_millis(1001);
        let times = Times { persist: slow, ..Times::default() };
        let (mut log, receiver) = reporter();
        assert!(log.record(clock, slow, times));
        assert!(receiver.try_recv().unwrap().line().contains("slow=persist suppressed=0"));
        assert!(!log.record(clock, slow, times));
        assert!(!log.record(clock + INTERVAL - Duration::from_nanos(1), slow, times));
        // A fast request neither emits nor clears the count.
        assert!(!log.record(clock + INTERVAL, Duration::ZERO, times));
        assert!(log.record(clock + INTERVAL, slow, times));
        assert_eq!(receiver.try_recv().unwrap().suppressed,2);
        assert!(log.record(clock + INTERVAL * 2, slow, times));
        assert_eq!(receiver.try_recv().unwrap().suppressed,0);
    }

    #[test]
    fn formatter_is_bounded_fixed_fields_and_labels_fsync() {
        let huge = Duration::from_millis(u32::MAX as u64);
        let times = Times { queue: huge, persist: huge, adopt: huge, hook: huge, receipt: huge, group:u32::MAX, active:Some(Stage::Receipt),
                            io: IoTimes { temp_sync: huge, rename: huge, dir_sync: huge } };
        let line = Record {total:Duration::MAX,times,suppressed:u64::MAX,context:Context {submitted_unix_ms:u64::MAX,identity:Identity {connection:Some(u64::MAX),request:RequestId::Float(-f64::MIN_POSITIVE)}},snapshot:None,identity:None}.line();
        assert!(line.len() + 1 <= MAX_LINE_BYTES, "{} bytes: {line}", line.len() + 1);
        assert!(!line.contains('\n'));
        assert_eq!(line.split_whitespace().count(), 19);
        let times = Times { persist: Duration::from_secs(2), io: IoTimes { temp_sync: Duration::from_millis(1900), ..IoTimes::default() }, ..Times::default() };
        assert_eq!(times.slowest(Duration::from_secs(2)), "temp_sync");
    }

    #[test]
    fn abandoned_stages_book_the_live_interval_instead_of_other() {
        for stage in [Stage::Persist,Stage::Adopt,Stage::Hook,Stage::Receipt] {
            let (mut log,receiver)=reporter();
            let clock=Instant::now();
            let mut trace=Trace {started:clock,reporter:&mut log,active:None,context:Context::default(),times:Times::default()};
            trace.begin_at(stage,clock);
            trace.abandon_at(clock+Duration::from_secs(15));
            trace.abandon_at(clock+Duration::from_secs(15)); // Must not book twice.
            trace.finish_at(clock+Duration::from_secs(15));
            drop(trace);
            let record=receiver.try_recv().unwrap();
            assert_eq!(record.times.active,Some(stage));
            assert_eq!(record.times.other(record.total),Duration::ZERO);
            let line=record.line();
            assert!(line.contains(&format!("{}_ms=15000",stage.name())),"{line}");
            assert!(line.contains(&format!("active={}",stage.name())),"{line}");
            assert!(line.contains(&format!("slow={}",stage.name())),"{line}");
        }
    }

    #[test]
    fn completed_stage_keeps_exact_duration_and_no_active_marker() {
        let (mut log,receiver)=reporter();let clock=Instant::now();
        let mut trace=Trace {started:clock,reporter:&mut log,active:None,context:Context::default(),times:Times::default()};
        trace.begin_at(Stage::Persist,clock);
        trace.end(Stage::Persist,Duration::from_millis(7));
        trace.finish_at(clock+Duration::from_secs(2));
        drop(trace);
        let record=receiver.try_recv().unwrap();
        assert_eq!(record.times.persist,Duration::from_millis(7));
        assert_eq!(record.times.active,None);
        assert!(record.line().contains("active=none"));
    }

    #[test]
    fn slow_injected_persist_logs_one_line_without_changing_result() {
        let directory = tempfile::tempdir().unwrap();
        let mut store = crate::store::Store::open(directory.path().join("workspace.json")).unwrap();
        store.set_writer(std::sync::Arc::new(|_, _| {
            std::thread::sleep(Duration::from_millis(1010));
            Ok(())
        }));
        let persist_started=Instant::now();
        let (result, io) = capture_io(|| store.apply("fixture", None, vec![crate::store::Op::Set {
            key: "doc/fixture".into(), value: serde_json::json!(1), expect: None,
        }]));
        assert!(result.is_ok());
        let persist=persist_started.elapsed();
        assert!(persist > THRESHOLD);
        let clock = Instant::now();
        let times = Times { persist, io, ..Times::default() };
        let (mut log, receiver) = reporter();
        assert!(log.record(clock, times.persist, times));
        assert!(!log.record(clock, times.persist, times));
        let lines: Vec<_> = receiver.try_iter().map(|record| record.line()).collect();
        assert_eq!(lines.len(), 1);
        assert!(lines[0].contains("persist_ms="));
        assert!(lines[0].contains("slow=persist"));
        assert!(lines[0].len() + 1 <= MAX_LINE_BYTES);
    }

    #[test]
    fn full_and_unavailable_handoffs_are_counted_without_waiting() {
        let (mut log, receiver)=reporter();
        let clock=Instant::now();
        let slow=Duration::from_secs(2);
        assert!(log.record(clock,slow,Times::default()));
        assert!(!log.record(clock+INTERVAL,slow,Times::default()));
        assert!(!log.record(clock+INTERVAL*2,slow,Times::default()));
        assert_eq!(log.suppressed,2);
        receiver.try_recv().unwrap();
        assert!(log.record(clock+INTERVAL*3,slow,Times::default()));
        assert_eq!(receiver.try_recv().unwrap().suppressed,2);
        drop(receiver);
        assert!(!log.record(clock+INTERVAL*4,slow,Times::default()));
        assert_eq!(log.suppressed,1);
        let (sender, receiver)=mpsc::sync_channel(1);
        log.sink=Sink(Some(sender));
        assert!(log.record(clock+INTERVAL*5,slow,Times::default()));
        assert_eq!(receiver.try_recv().unwrap().suppressed,1);
        log.sink=Sink(None);
        assert!(!log.record(clock+INTERVAL*6,slow,Times::default()));
        assert_eq!(log.suppressed,1);
    }

    #[test]
    fn blocked_writer_has_only_one_queued_record_and_counts_full_drops() {
        let (entered,waiting)=mpsc::channel();
        let (release,blocked)=mpsc::channel::<()>();
        let sink=Sink::test_writer(move |_| {
            let _=entered.send(());
            let _=blocked.recv();
            Ok(())
        });
        let mut log=Reporter::new(sink);
        let clock=Instant::now();
        let slow=Duration::from_secs(2);
        assert!(log.record(clock,slow,Times::default()));
        waiting.recv_timeout(Duration::from_secs(2)).unwrap();
        assert!(log.record(clock+INTERVAL,slow,Times::default()));
        assert!(!log.record(clock+INTERVAL*2,slow,Times::default()));
        assert!(!log.record(clock+INTERVAL*3,slow,Times::default()));
        assert_eq!(log.suppressed,2);
        assert!(matches!(waiting.try_recv(),Err(mpsc::TryRecvError::Empty)));
        drop(release); // Unblock the test-only sink only after all assertions.
    }

    #[test]
    fn snapshot_wait_diagnostics_share_bounded_sink_rate_limit_and_fixed_fields() {
        let (mut log,receiver)=reporter();let clock=Instant::now();
        let context=Context {submitted_unix_ms:1709251199123,identity:Identity::rpc(42,&serde_json::json!("private-request"))};
        let waiting=SnapshotRecord {method:SnapshotMethod::Operational,provider:false,state:SnapshotState::Waiting};
        assert!(!log.record_snapshot(clock,THRESHOLD-Duration::from_nanos(1),context,waiting));
        assert!(log.record_snapshot(clock,THRESHOLD,context,waiting));
        let line=receiver.try_recv().unwrap().line();
        assert!(line.contains("slow_snapshot_admission wait_ms=1000 method=operational.snapshot pool=ordinary state=waiting suppressed=0 ts_unix_ms=1709251199123 conn=42 req=h:"),"{line}");
        assert!(!line.contains("private-request"));assert!(line.len()+1<=MAX_LINE_BYTES);
        let cancelled=SnapshotRecord {state:SnapshotState::Cancelled,..waiting};
        assert!(!log.record_snapshot(clock,THRESHOLD,context,cancelled));
        assert!(log.record_snapshot(clock+INTERVAL,THRESHOLD,context,cancelled));
        assert!(receiver.try_recv().unwrap().line().contains("state=cancelled suppressed=1"));
        // A busy or broken sink cannot block snapshot admission, and loss is counted.
        assert!(log.record_snapshot(clock+INTERVAL*2,THRESHOLD,context,waiting));
        assert!(!log.record_snapshot(clock+INTERVAL*3,THRESHOLD,context,waiting));
        receiver.try_recv().unwrap();
        for (n,method,state) in [(4,SnapshotMethod::Workspace,SnapshotState::Granted),(5,SnapshotMethod::Page,SnapshotState::Stopped)] {
            assert!(log.record_snapshot(clock+INTERVAL*n,Duration::MAX,context,SnapshotRecord {method,provider:true,state}));
            let line=receiver.try_recv().unwrap().line();assert!(line.contains("pool=provider"));assert!(line.len()+1<=MAX_LINE_BYTES);
        }
    }

    #[test]
    fn io_capture_is_scoped_nested_and_restored_after_panic() {
        let (_, outer) = capture_io(|| {
            io(IoStage::TempSync, || ());
            let (_, inner) = capture_io(|| io(IoStage::Rename, || ()));
            assert_eq!(inner.temp_sync, Duration::ZERO);
        });
        assert_eq!(outer.rename, Duration::ZERO);
        let _ = std::panic::catch_unwind(|| capture_io(|| panic!("injected writer failure")));
        assert!(IO.get().is_none());
    }
}
