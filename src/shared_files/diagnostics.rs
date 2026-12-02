//! Best-effort diagnostics: fixed coalesced categories, never caller-side IO.
use std::sync::{Arc, OnceLock, atomic::{AtomicBool, AtomicU8, Ordering}};
use std::thread::Thread;

#[derive(Clone, Copy)]
#[repr(u8)]
pub(crate) enum Diagnostic { Setup, Cleanup, Queue, Worker, RemovalRetry, RemovalUnknown }
const KINDS: [Diagnostic; 6] = [Diagnostic::Setup, Diagnostic::Cleanup, Diagnostic::Queue, Diagnostic::Worker, Diagnostic::RemovalRetry, Diagnostic::RemovalUnknown];
impl Diagnostic {
    fn message(self) -> &'static str {
        match self {
            Self::Setup => "vqro: local nonce setup failed or timed out; result unknown",
            Self::Cleanup => "vqro: local nonce cleanup timed out; result unknown",
            Self::Queue => "vqro: local nonce worker unavailable; cleanup unconfirmed",
            Self::Worker => "vqro: local nonce worker could not start; result unknown",
            Self::RemovalRetry => "vqro: local nonce removal failed; retrying once",
            Self::RemovalUnknown => "vqro: local nonce removal remains unconfirmed",
        }
    }
}
struct State { flags: AtomicU8, closed: AtomicBool }
struct Diagnostics { state: Arc<State>, wake: Option<Thread> }
impl Diagnostics {
    fn new(mut sink: impl FnMut(Diagnostic) + Send + 'static) -> Self {
        let state = Arc::new(State {flags: AtomicU8::new(0), closed: AtomicBool::new(false)});
        let pending = state.clone();
        let worker = std::thread::Builder::new().name("vqro-probe-log".into()).spawn(move || {
            while !pending.closed.load(Ordering::Acquire) {
                let flags = pending.flags.swap(0, Ordering::AcqRel);
                if flags == 0 { std::thread::park(); continue; }
                for kind in KINDS { if flags & (1 << kind as u8) != 0 { sink(kind); } }
            }
        }).ok();
        Self { state, wake: worker.map(|worker| worker.thread().clone()) }
    }
    fn note(&self, kind: Diagnostic) {
        self.state.flags.fetch_or(1 << kind as u8, Ordering::Release);
        if let Some(worker) = &self.wake { worker.unpark(); }
    }
}
impl Drop for Diagnostics {
    fn drop(&mut self) {
        self.state.closed.store(true, Ordering::Release);
        if let Some(worker) = &self.wake { worker.unpark(); }
    }
}
static LOGGER: OnceLock<Diagnostics> = OnceLock::new();
pub(super) fn initialize() {
    LOGGER.get_or_init(|| Diagnostics::new(|kind| {
        use std::io::Write;
        // Only this dedicated logger may wait on a blocked stderr sink. No join
        // on caller/runtime shutdown; no dynamic payload or per-event tasks.
        let _ = writeln!(std::io::stderr(), "{}", kind.message());
    }));
}
pub(crate) fn note(kind: Diagnostic) {
    // Initialization happens before nonce work starts. Lost/unavailable logging
    // is best effort, never grounds to block a caller or upgrade a result.
    if let Some(logger) = LOGGER.get() { logger.note(kind); }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn blocked_sink_never_blocks_error_categories_or_grows_a_backlog() {
        let (entered, ready) = std::sync::mpsc::channel();
        let (release, wait) = std::sync::mpsc::channel();
        let mut first = true;
        let logger = Diagnostics::new(move |_| {
            if first { first = false; let _ = entered.send(()); let _ = wait.recv(); }
        });
        logger.note(Diagnostic::Setup);
        ready.recv_timeout(std::time::Duration::from_secs(1)).unwrap();
        let start = std::time::Instant::now();
        for _ in 0..10_000 { for kind in KINDS { logger.note(kind); } }
        assert!(start.elapsed() < std::time::Duration::from_millis(500));
        assert_eq!(logger.state.flags.load(Ordering::Acquire), 0b11_1111); // six bits, not 60,000 queued tasks
        release.send(()).unwrap();
    }
}
