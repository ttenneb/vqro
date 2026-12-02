//! Bounded, best-effort slow-commit diagnostics. No payloads or workspace locks.
use std::{cell::Cell, io::Write, time::{Duration, Instant}};

const THRESHOLD: Duration = Duration::from_secs(1);
const INTERVAL: Duration = Duration::from_secs(1);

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

/// Only the dispatched blocking writer collects these values. Restore previous
/// state even on panic, so a reused blocking thread cannot leak another commit's times.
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

#[derive(Default)]
pub(crate) struct Times {
    pub queue: Duration,
    pub persist: Duration,
    pub io: IoTimes,
    pub adopt: Duration,
    pub hook: Duration,
    pub receipt: Duration,
}
impl Times {
    fn other(&self, total: Duration) -> Duration {
        total.saturating_sub(self.queue.saturating_add(self.persist).saturating_add(self.adopt)
                            .saturating_add(self.hook).saturating_add(self.receipt))
    }
    fn slowest(&self, total: Duration) -> &'static str {
        let io = self.io.temp_sync.saturating_add(self.io.rename).saturating_add(self.io.dir_sync);
        [("queue", self.queue), ("persist", self.persist.saturating_sub(io)),
         ("temp_sync", self.io.temp_sync), ("rename", self.io.rename), ("dir_sync", self.io.dir_sync),
         ("adopt", self.adopt), ("hook", self.hook), ("receipt", self.receipt), ("other", self.other(total))]
            .into_iter().max_by_key(|(_, elapsed)| *elapsed).unwrap().0
    }
}

/// Owned by the one committer worker. `now` is an injected monotonic clock sample;
/// no global limiter, lock, timer task or await is needed. Milliseconds saturate at
/// u32::MAX to keep even pathological durations within a single 300-byte line.
#[derive(Default)]
pub(crate) struct Reporter { last: Option<Instant>, suppressed: u64 }
impl Reporter {
    pub(crate) fn line(&mut self, now: Instant, total: Duration, times: &Times) -> Option<String> {
        if total <= THRESHOLD { return None; }
        if self.last.is_some_and(|last| now.saturating_duration_since(last) < INTERVAL) {
            self.suppressed = self.suppressed.saturating_add(1);
            return None;
        }
        let ms = |time: Duration| time.as_millis().min(u32::MAX as u128) as u32;
        let line = format!("vqro: slow_commit total_ms={} queue_ms={} persist_ms={} temp_sync_ms={} rename_ms={} dir_sync_ms={} adopt_ms={} hook_ms={} receipt_ms={} other_ms={} slow={} suppressed={}",
            ms(total), ms(times.queue), ms(times.persist), ms(times.io.temp_sync), ms(times.io.rename),
            ms(times.io.dir_sync), ms(times.adopt), ms(times.hook), ms(times.receipt), ms(times.other(total)), times.slowest(total), self.suppressed);
        self.last = Some(now);
        self.suppressed = 0;
        Some(line)
    }
}

/// Covers early error/retirement paths as well as successful receipt completion.
/// Dropped outside the core mutex; logging failure never changes the commit result.
pub(crate) struct Trace<'a> {
    started: Instant,
    reporter: &'a mut Reporter,
    pub times: Times,
}
impl<'a> Trace<'a> {
    pub(crate) fn new(started: Instant, reporter: &'a mut Reporter) -> Self {
        Self { started, reporter, times: Times { queue: started.elapsed(), ..Times::default() } }
    }
}
impl Drop for Trace<'_> {
    fn drop(&mut self) {
        let now = Instant::now();
        if let Some(line) = self.reporter.line(now, now.saturating_duration_since(self.started), &self.times) {
            let _ = writeln!(std::io::stderr(), "{line}");
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fast_commit_and_exact_threshold_emit_nothing() {
        let mut log = Reporter::default();
        let clock = Instant::now();
        let mut store = crate::store::Store::in_memory();
        store.apply("fixture", None, vec![crate::store::Op::Set {
            key: "doc/fixture".into(), value: serde_json::json!(1), expect: None,
        }]).unwrap();
        assert!(log.line(clock, Duration::ZERO, &Times::default()).is_none());
        assert!(log.line(clock, THRESHOLD, &Times::default()).is_none());
        assert_eq!(log.suppressed, 0);
    }

    #[test]
    fn injected_clock_controls_rate_limit_and_suppressed_count() {
        let clock = Instant::now();
        let slow = Duration::from_millis(1001);
        let times = Times { persist: slow, ..Times::default() };
        let mut log = Reporter::default();
        assert!(log.line(clock, slow, &times).unwrap().ends_with("slow=persist suppressed=0"));
        assert!(log.line(clock, slow, &times).is_none());
        assert!(log.line(clock + INTERVAL - Duration::from_nanos(1), slow, &times).is_none());
        // A fast request neither emits nor clears the count.
        assert!(log.line(clock + INTERVAL, Duration::ZERO, &times).is_none());
        assert!(log.line(clock + INTERVAL, slow, &times).unwrap().ends_with("suppressed=2"));
        assert!(log.line(clock + INTERVAL * 2, slow, &times).unwrap().ends_with("suppressed=0"));
    }

    #[test]
    fn formatter_is_bounded_fixed_fields_and_labels_fsync() {
        let mut log = Reporter { last: None, suppressed: u64::MAX };
        let huge = Duration::MAX;
        let times = Times { queue: huge, persist: huge, adopt: huge, hook: huge, receipt: huge,
                            io: IoTimes { temp_sync: huge, rename: huge, dir_sync: huge } };
        let line = log.line(Instant::now(), huge, &times).unwrap();
        assert!(line.len() + 1 <= 300, "{} bytes: {line}", line.len() + 1);
        assert!(!line.contains('\n'));
        assert_eq!(line.split_whitespace().count(), 14);
        let times = Times { persist: Duration::from_secs(2), io: IoTimes { temp_sync: Duration::from_millis(1900), ..IoTimes::default() }, ..Times::default() };
        assert_eq!(times.slowest(Duration::from_secs(2)), "temp_sync");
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
        let mut log = Reporter::default();
        let lines: Vec<_> = [log.line(clock, times.persist, &times), log.line(clock, times.persist, &times)]
            .into_iter().flatten().collect();
        assert_eq!(lines.len(), 1);
        assert!(lines[0].contains("persist_ms="));
        assert!(lines[0].contains("slow=persist"));
        assert!(lines[0].len() + 1 <= 300);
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
