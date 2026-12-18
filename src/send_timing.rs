//! Best-effort, bounded slow-send spans. Never carry prompt, result, or raw identity into a sink.
use sha2::{Digest, Sha256};
use std::{sync::{mpsc, Mutex, OnceLock}, time::{Duration, Instant}};
#[path="send_timing_file.rs"]
mod private_file;

const THRESHOLD: Duration = Duration::from_secs(1);
const INTERVAL: Duration = Duration::from_secs(1);
const MAX_LINE_BYTES: usize = 512;

#[derive(Clone, Copy)]
pub enum Layer { Client, Pi }
#[derive(Clone, Copy)]
pub enum Stage { Reply, Owner, Preflight, Write, Ack }
impl Stage {
    fn index(self) -> usize { self as usize }
    fn name(self) -> &'static str {
        match self { Self::Reply=>"reply", Self::Owner=>"owner", Self::Preflight=>"preflight", Self::Write=>"write", Self::Ack=>"ack" }
    }
}
const STAGES: [Stage; 5] = [Stage::Reply, Stage::Owner, Stage::Preflight, Stage::Write, Stage::Ack];

#[derive(Clone, Copy)]
struct Record { ts_unix_ms: u64, layer: Layer, id: [u8; 8], invalid_id: bool, delivery: Option<[u8; 8]>, total: Duration, times: [Duration; 5], suppressed: u64 }
impl Record {
    fn line(&self) -> String {
        let ms = |d: Duration| d.as_millis().min(u32::MAX as u128) as u32;
        let id = if self.invalid_id { "invalid".into() } else {
            format!("h:{}", self.id.iter().map(|b| format!("{b:02x}")).collect::<String>())
        };
        let (layer, stages): (&str, &[Stage]) = match self.layer {
            Layer::Client=>("client", &STAGES[..1]), Layer::Pi=>("pi", &STAGES[1..]),
        };
        let mut line = format!("vqro: slow_send_{layer} send={id}");
        if matches!(self.layer, Layer::Pi) {
            let delivery = self.delivery.map(|digest|format!("h:{}", digest.iter().map(|b|format!("{b:02x}")).collect::<String>())).unwrap_or_else(||"none".into());
            line.push_str(&format!(" delivery={delivery}"));
        }
        line.push_str(&format!(" total_ms={}", ms(self.total)));
        let mut other = self.total;
        let mut slow = ("other", Duration::ZERO);
        for stage in stages {
            let elapsed = self.times[stage.index()];
            other = other.saturating_sub(elapsed);
            line.push_str(&format!(" {}_ms={}", stage.name(), ms(elapsed)));
            if elapsed > slow.1 { slow = (stage.name(), elapsed); }
        }
        if other > slow.1 { slow = ("other", other); }
        line.push_str(&format!(" other_ms={} slow={} suppressed={}", ms(other), slow.0, self.suppressed));
        line.push_str(&format!(" ts_unix_ms={}", self.ts_unix_ms));
        debug_assert!(line.len()+1 <= MAX_LINE_BYTES);
        line
    }
}

struct Sink(Option<mpsc::SyncSender<Record>>);
impl Sink {
    fn spawn(mut write: impl FnMut(&str)->std::io::Result<()> + Send + 'static) -> Self {
        let (sender, receiver) = mpsc::sync_channel::<Record>(1);
        let spawned = std::thread::Builder::new().name("vqro-send-log".into()).spawn(move || {
            while let Ok(record) = receiver.recv() { let _ = write(&record.line()); }
        });
        Self(spawned.ok().map(|_| sender))
    }
    fn for_layer(layer: Layer) -> Self {
        // Unit tests run with the real HOME; neither global destination may write there.
        #[cfg(test)]
        { let _ = layer; return Self(None); }
        #[cfg(not(test))]
        let mut warned=false;
        #[cfg(not(test))]
        let mut bridge=None;
        #[cfg(not(test))]
        Self::spawn(move |line| {
            // Resolve on this execution host, on the detached worker. A core-host state override
            // is NOT evidence of a shared filesystem. No stderr tee into the repainting bridge PTY.
            let path = match layer {
                Layer::Client=>crate::paths::state_dir().ok().map(|p|p.join("client-timing.log")),
                Layer::Pi=>std::env::var_os("VQRO_BRIDGE_TIMING_DIR").filter(|p|!p.is_empty())
                    .map(std::path::PathBuf::from).or_else(||crate::paths::user_state_dir().ok())
                    .map(|p|p.join("bridge-timing.log")),
            };
            let Some(path) = path else { return Ok(()); };
            let result=match layer {
                Layer::Client=>write_client(&path,line),
                Layer::Pi=>(|| {
                    if bridge.is_none(){bridge=Some(private_file::Directory::new(&path)?);}
                    write_bridge_directory(bridge.as_ref().unwrap(),line)
                })(),
            };
            if matches!(layer,Layer::Pi) && !warned && result.is_err() {
                // One fixed warning on this detached worker, never path/exception contents or a timing tee.
                warned=true;eprintln!("vqro: bridge timing unavailable; diagnostic path or storage refused");
            }
            result
        })
    }
}
fn write_client(path:&std::path::Path,line:&str)->std::io::Result<()> {
    // Like the existing hook/store file-lock convention, a stable lock file fences separate processes even
    // when the data file is rotated. ext_log's existing process mutex still serializes in-process appends.
    let lock=std::fs::OpenOptions::new().create(true).truncate(false).write(true).open(path.with_extension("log.lock"))?;
    lock.lock()?;
    crate::ext_log::append(path,format!("{line}\n").as_bytes())
}
#[cfg(test)]
fn write_bridge(path:&std::path::Path,line:&str)->std::io::Result<()> {write_bridge_after_prepare(path,line,||{})}
#[cfg(test)]
fn write_bridge_after_prepare(path:&std::path::Path,line:&str,prepared:impl FnOnce())->std::io::Result<()> {
    let directory=private_file::Directory::new(path)?;prepared();write_bridge_directory(&directory,line)
}
fn write_bridge_directory(directory:&private_file::Directory,line:&str)->std::io::Result<()> {
    directory.validate()?;
    let lock=directory.lock_file()?;lock.lock()?;
    directory.validate()?;
    crate::ext_log::append_to(directory,format!("{line}\n").as_bytes())
}
struct Reporter { last: Option<Instant>, suppressed: u64, sink: Sink }
impl Reporter {
    fn new(sink: Sink) -> Self { Self { last: None, suppressed: 0, sink } }
    fn offer_at(&mut self, mut record: Record, now: Instant) -> bool {
        if record.total <= THRESHOLD { return false; }
        if self.last.is_some_and(|last| now.saturating_duration_since(last) < INTERVAL) {
            self.suppressed = self.suppressed.saturating_add(1); return false;
        }
        record.suppressed = self.suppressed;
        if !self.sink.0.as_ref().is_some_and(|sink| sink.try_send(record).is_ok()) {
            self.suppressed = self.suppressed.saturating_add(1); return false;
        }
        self.last = Some(now); self.suppressed = 0; true
    }
}

/// Monotonic measurement only: no waits, timeouts, retry or acceptance changes.
/// The fixed record hashes a diagnostic or existing delivery id, never message contents.
pub struct Trace { started: Instant, previous: Instant, record: Record }
impl Trace {
    pub fn new(layer: Layer, id: &str) -> Self { Self::at(layer, id, Instant::now()) }
    /// Agents carries a full diagnostic hash through the existing causal envelope. It is untrusted wire
    /// material, not proof of prior hashing: validate shape, then hash again at this logging boundary.
    /// Delivery identity stays independent; absent hints correlate by the existing delivery id.
    pub fn for_pi(delivery: &str, correlation: Option<&str>) -> Self {
        let mut trace = Self::new(Layer::Pi, delivery);
        trace.record.delivery = Some(trace.record.id);
        if let Some(correlation) = correlation {
            let valid = correlation.strip_prefix("vqro-send:")
                .is_some_and(|s|s.len()==64 && s.bytes().all(|b|b.is_ascii_digit() || (b'a'..=b'f').contains(&b)));
            if valid { trace.record.id = Sha256::digest(correlation.as_bytes())[..8].try_into().unwrap(); }
            else { trace.record.invalid_id = true; }
        }
        trace
    }
    fn at(layer: Layer, id: &str, now: Instant) -> Self {
        let digest = Sha256::digest(id.as_bytes());
        let digest = match layer {
            Layer::Client=>Sha256::digest(format!("vqro-send:{digest:x}").as_bytes()),
            Layer::Pi=>digest,
        };
        Self { started: now, previous: now, record: Record { ts_unix_ms: 0, layer, id: digest[..8].try_into().unwrap(), invalid_id: false, delivery: None, total: Duration::ZERO, times: [Duration::ZERO; 5], suppressed: 0 } }
    }
    /// Charge elapsed time since the previous mark to this stage.
    pub fn mark(&mut self, stage: Stage) { self.mark_at(stage, Instant::now()); }
    fn mark_at(&mut self, stage: Stage, now: Instant) {
        self.add(stage, now.saturating_duration_since(self.previous)); self.previous = now;
    }
    pub fn add(&mut self, stage: Stage, elapsed: Duration) {
        self.record.times[stage.index()] = self.record.times[stage.index()].saturating_add(elapsed);
    }
    fn record_at(&self, now: Instant) -> Record {
        // Producer observation time, never the eventual detached writer time. Durations stay monotonic.
        let ts_unix_ms = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap_or_default()
            .as_millis().min(u64::MAX as u128) as u64;
        Record { ts_unix_ms, total: now.saturating_duration_since(self.started), ..self.record }
    }
    pub fn finish(self) {
        let now = Instant::now(); let record = self.record_at(now);
        if record.total <= THRESHOLD { return; }
        static CLIENT: OnceLock<Mutex<Reporter>> = OnceLock::new();
        static PI: OnceLock<Mutex<Reporter>> = OnceLock::new();
        let reporter = match record.layer { Layer::Client=>&CLIENT, Layer::Pi=>&PI }
            .get_or_init(|| Mutex::new(Reporter::new(Sink::for_layer(record.layer))));
        // Contention is diagnostic loss, not another send-stage wait.
        if let Ok(mut reporter) = reporter.try_lock() { reporter.offer_at(record, now); }
    }
}

/// Generic composer diagnostic correlation. It is neither invocation proof nor native idempotency key.
pub fn new_send_id() -> Option<String> {
    let mut bytes = [0u8; 16]; getrandom::fill(&mut bytes).ok()?;
    Some(format!("d:{}", bytes.iter().map(|b|format!("{b:02x}")).collect::<String>()))
}

#[cfg(test)]
pub(crate) fn unit_global_client_sink_disabled() -> bool { Sink::for_layer(Layer::Client).0.is_none() }

#[cfg(test)]
#[path="send_timing_tests.rs"]
mod tests;
