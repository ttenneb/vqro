//! Diagnostic-only resource identity observations. Scopes publish after guards/writes end.
use std::{cell::Cell, ops::{Deref,DerefMut}, sync::{MutexGuard,atomic::{AtomicU64,Ordering}}, time::{Duration,Instant}};
use crate::{commit_timing::{Context,Identity,IoTimes,Sink},core::{Core,Shared}};

#[derive(Clone,Copy,Default,Debug)]
pub(crate) struct Times {
    pub persist:Duration,
    pub io:IoTimes,
    pub lock_hold:Duration,
    pub lock_wait:Duration,
    pub writes:u32,
}
impl Times {
    pub(crate) fn add(&mut self, other: Self) {
        self.persist += other.persist; self.io.temp_sync += other.io.temp_sync;
        self.io.rename += other.io.rename; self.io.dir_sync += other.io.dir_sync;
        self.lock_hold += other.lock_hold; self.lock_wait += other.lock_wait;
        self.writes = self.writes.saturating_add(other.writes);
    }
}
tokio::task_local! {static CURRENT:Cell<Times>;}
pub(crate) fn capture<T>(work: impl FnOnce() -> T) -> (T, Times) {
    CURRENT.sync_scope(Cell::new(Times::default()), || { let result = work(); (result, CURRENT.with(Cell::get)) })
}
pub(crate) fn record(times: Times) {
    let _ = CURRENT.try_with(|current| { let mut total = current.get(); total.add(times); current.set(total); });
}

/// The existing detached sink is initialized before any observed core lock.
pub(crate) async fn scope<T>(identity:Identity,work:impl std::future::Future<Output=T>)->T {
    let context=Context::submit(identity);let sink=Sink::global();let started=Instant::now();
    let(result,times)=CURRENT.scope(Cell::new(Times::default()),async {let result=work.await;(result,CURRENT.with(Cell::get))}).await;
    report(&sink,context,started.elapsed(),times);result
}
fn report(sink:&Sink,context:Context,total:Duration,times:Times) {
    if times.writes==0 || total<Duration::from_secs(1) {return;}
    static LOST:AtomicU64=AtomicU64::new(0);
    let lost=LOST.swap(0,Ordering::Relaxed);
    if !sink.identity(context,total,times,lost) {LOST.fetch_add(lost.saturating_add(1),Ordering::Relaxed);}
}

pub(crate) fn write<T>(work:impl FnOnce()->T)->T {
    if CURRENT.try_with(|_|()).is_err() {return work();}
    let started=Instant::now();let(result,io)=crate::commit_timing::capture_io(work);
    let _=CURRENT.try_with(|current|{let mut times=current.get();times.persist+=started.elapsed();times.io.temp_sync+=io.temp_sync;
        times.io.rename+=io.rename;times.io.dir_sync+=io.dir_sync;times.writes=times.writes.saturating_add(1);current.set(times);});
    result
}

/// No formatting, sink access or disk work in Drop; the enclosing scope reports later.
pub(crate) struct Guard<'a> {guard:MutexGuard<'a,Core>,started:Instant}
impl Deref for Guard<'_> {type Target=Core;fn deref(&self)->&Core {&self.guard}}
impl DerefMut for Guard<'_> {fn deref_mut(&mut self)->&mut Core {&mut self.guard}}
impl Drop for Guard<'_> {fn drop(&mut self) {let elapsed=self.started.elapsed();let _=CURRENT.try_with(|current|{
    let mut times=current.get();times.lock_hold+=elapsed;current.set(times);});}}
pub(crate) fn lock(core:&Shared)->Guard<'_> {
    let started=Instant::now();let guard=core.lock().unwrap();let acquired=Instant::now();
    let _=CURRENT.try_with(|current|{let mut times=current.get();times.lock_wait+=acquired.saturating_duration_since(started);current.set(times);});
    Guard {guard,started:acquired}
}

#[cfg(test)]
mod tests {
    use super::*;
    #[tokio::test]
    async fn scope_survives_yield_and_restores_nested_io_capture() {
        CURRENT.scope(Cell::new(Times::default()),async {
            tokio::task::yield_now().await;
            let(result,outer)=crate::commit_timing::capture_io(||write(||crate::commit_timing::io(
                crate::commit_timing::IoStage::TempSync,||17)));
            assert_eq!(result,17);assert!(outer.temp_sync.is_zero());
            assert_eq!(CURRENT.with(Cell::get).writes,1);assert!(CURRENT.with(Cell::get).persist>=CURRENT.with(Cell::get).io.temp_sync);
        }).await;
        assert!(CURRENT.try_with(|_|()).is_err());
    }
    #[test]
    fn core_hold_is_measured_and_sink_only_runs_after_unlock() {
        let core=std::sync::Arc::new(std::sync::Mutex::new(Core::new(crate::store::Store::in_memory(),None,"unused".into(),false).unwrap()));
        let times=CURRENT.sync_scope(Cell::new(Times::default()),||{
            let guard=lock(&core);write(||17);assert!(core.try_lock().is_err());drop(guard);
            CURRENT.with(Cell::get)
        });
        assert!(times.lock_hold>Duration::ZERO);assert_eq!(times.writes,1);
        let(tx,rx)=std::sync::mpsc::sync_channel(1);
        let sink=Sink::test_writer(move |_|{tx.send(core.try_lock().is_ok()).unwrap();Ok(())});
        report(&sink,Context::submit(Identity::default()),Duration::from_secs(2),times);
        assert!(rx.recv_timeout(Duration::from_secs(2)).unwrap());
    }
    #[test]
    fn failed_writes_are_observed_without_changing_result() {
        CURRENT.sync_scope(Cell::new(Times::default()),||{
            let result:Result<(),&str>=write(||Err("injected"));assert_eq!(result,Err("injected"));
            assert_eq!(CURRENT.with(Cell::get).writes,1);
        });
    }
}
