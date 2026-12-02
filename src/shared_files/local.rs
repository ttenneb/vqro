//! Caller-bounded local IO. One lease spans setup through cleanup, so a stuck
//! filesystem cannot create unbounded workers or challenges on reconnect.
use super::{FileChallenge, SharedFiles, SetupError, diagnostic, Diagnostic};
use std::{io, path::Path, sync::{Arc, atomic::{AtomicBool, Ordering}, mpsc}, time::Duration};
use tokio::sync::oneshot;
const STEP: Duration = Duration::from_secs(1);
type Job = Box<dyn FnOnce() + Send>;

struct Lease(Arc<AtomicBool>);
impl Drop for Lease { fn drop(&mut self) { self.0.store(false, Ordering::Release); } }

pub struct BoundedFiles {
    queue: mpsc::SyncSender<Job>, busy: Arc<AtomicBool>,
    setup: fn(&Path, &str) -> Result<FileChallenge, SetupError>,
    finish: fn(FileChallenge, Option<&str>, &str) -> (SharedFiles, bool),
}
impl BoundedFiles {
    pub fn new() -> io::Result<Arc<Self>> {
        super::diagnostics::initialize();
        let (queue, receiver) = mpsc::sync_channel::<Job>(1);
        // Deliberately not spawn_blocking: runtime shutdown must not join a
        // filesystem syscall that cannot be safely cancelled.
        std::thread::Builder::new().name("vqro-files-probe".into()).spawn(move || {
            while let Ok(job) = receiver.recv() { job(); }
        })?;
        Ok(Arc::new(Self { queue, busy: Arc::new(AtomicBool::new(false)), setup: FileChallenge::new, finish: FileChallenge::finish }))
    }
    #[cfg(test)]
    pub(crate) fn is_busy(&self) -> bool { self.busy.load(Ordering::Acquire) }
    fn submit(&self, job: Job) -> bool {
        match self.queue.try_send(job) {
            Ok(()) => true,
            Err(error) => {
                // This cannot be a normal full queue: a single lease owns the
                // only challenge. If the worker is lost, do NOT run FileChallenge
                // destructors on the caller. Retain the one job/lease, disable
                // new setup and report unconfirmed cleanup, rather than block.
                std::mem::forget(error);
                diagnostic(Diagnostic::Queue);
                false
            }
        }
    }
    pub async fn create(self: &Arc<Self>, root: &Path, epoch: &str) -> Option<Challenge> {
        if self.busy.compare_exchange(false, true, Ordering::AcqRel, Ordering::Acquire).is_err() { return None; }
        let lease = Lease(self.busy.clone());
        let (root, epoch) = (root.to_owned(), epoch.to_string());
        let worker = self.clone();
        let (reply, result) = oneshot::channel();
        if !self.submit(Box::new(move || {
            if reply.is_closed() { return; } // no stale deferred create after timeout
            let challenge = match (worker.setup)(&root, &epoch) {
                Ok(file) => Some(Challenge { file: Some(file), lease: Some(lease), worker }),
                Err(error) => {
                    diagnostic(Diagnostic::Setup);
                    // A returned setup error may still leave a nonce behind.
                    // Disable this adapter's new challenges unless removal was confirmed.
                    if !error.removed { std::mem::forget(lease); }
                    None
                }
            };
            // If the caller timed out during a syscall, dropping the late guard
            // queues cleanup on this same worker; no stale proof can escape.
            let _ = reply.send(challenge);
        })) { return None; }
        match tokio::time::timeout(STEP, result).await {
            Ok(Ok(challenge)) => challenge,
            _ => { diagnostic(Diagnostic::Setup); None }
        }
    }
}

pub struct Challenge { file: Option<FileChallenge>, lease: Option<Lease>, worker: Arc<BoundedFiles> }
impl Challenge {
    pub fn path(&self) -> &Path { self.file.as_ref().expect("live challenge").path() }
    fn cleanup(&mut self, observed: Option<String>, family: String, reply: Option<oneshot::Sender<SharedFiles>>) -> bool {
        let Some(file) = self.file.take() else { return false; };
        let lease = self.lease.take();
        let finish = self.worker.finish;
        self.worker.submit(Box::new(move || {
            let (result, removed) = finish(file, observed.as_deref(), &family);
            if removed { drop(lease); }
            else { std::mem::forget(lease); } // no reconnect growth while a nonce may remain
            if let Some(reply) = reply { let _ = reply.send(result); }
        }))
    }
    pub async fn finish(mut self, observed: Option<&str>, family: &str) -> SharedFiles {
        let (reply, result) = oneshot::channel();
        if !self.cleanup(observed.map(str::to_owned), family.into(), Some(reply)) { return SharedFiles::default(); }
        match tokio::time::timeout(STEP, result).await {
            Ok(Ok(result)) => result,
            _ => {
                diagnostic(Diagnostic::Cleanup);
                SharedFiles::default()
            }
        }
    }
}
impl Drop for Challenge {
    fn drop(&mut self) {
        if self.file.is_some() {
            self.cleanup(None, "unknown".into(), None); // nonblocking cancellation
        }
    }
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;
    use std::path::PathBuf;
    fn unblock_later(worker: &Arc<BoundedFiles>) -> (oneshot::Receiver<()>, mpsc::Sender<()>) {
        let (entered, ready) = oneshot::channel();
        let (release, wait) = mpsc::channel();
        assert!(worker.submit(Box::new(move || { let _ = entered.send(()); let _ = wait.recv(); })));
        (ready, release)
    }
    async fn wait_idle(worker: &BoundedFiles) {
        for _ in 0..1000 {
            if !worker.busy.load(Ordering::Acquire) { return; }
            std::thread::sleep(Duration::from_millis(1)); // bounded test-only worker drain
            tokio::task::yield_now().await;
        }
        panic!("test worker did not drain");
    }
    fn failed_removal(file: FileChallenge, observed: Option<&str>, family: &str) -> (SharedFiles, bool) {
        file.finish_with(observed, family, |file| {
            let (_handle, _path) = file.keep().unwrap(); // retain exactly this real fixture file
            super::super::remove_attempts(|| Err(io::Error::new(io::ErrorKind::PermissionDenied, "injected unlink failure")))
        })
    }
    fn failed_setup(root: &Path, epoch: &str) -> Result<FileChallenge, SetupError> {
        let file = FileChallenge::new(root, epoch)?;
        let (_, removed) = failed_removal(file, None, "unknown");
        Err(SetupError { removed })
    }
    #[tokio::test]
    async fn returned_unlink_errors_cannot_accumulate_files_on_reconnect() {
        for setup_failure in [false, true] {
            let mut worker = BoundedFiles::new().unwrap();
            let root = tempfile::tempdir().unwrap();
            let configure = Arc::get_mut(&mut worker).unwrap();
            configure.finish = failed_removal;
            if setup_failure { configure.setup = failed_setup; }
            for _ in 0..3 {
                if let Some(challenge) = worker.create(root.path(), "epoch").await {
                    assert_eq!(challenge.finish(None, "unknown").await.state, "unknown");
                }
            }
            assert_eq!(std::fs::read_dir(root.path()).unwrap().count(), 1);
            assert!(worker.busy.load(Ordering::Acquire));
        }
    }
    #[tokio::test]
    async fn lost_worker_submit_finish_and_drop_return_without_sink_io() {
        super::super::diagnostics::initialize();
        for finish in [true, false] {
            let (queue, receiver) = mpsc::sync_channel::<Job>(1);
            drop(receiver);
            let busy = Arc::new(AtomicBool::new(true));
            let worker = Arc::new(BoundedFiles { queue, busy: busy.clone(), setup: FileChallenge::new, finish: FileChallenge::finish });
            assert!(!worker.submit(Box::new(|| {})));
            let root = tempfile::tempdir().unwrap();
            let file = FileChallenge::new(root.path(), "epoch").unwrap();
            let challenge = Challenge { file: Some(file), lease: Some(Lease(busy.clone())), worker };
            let start = std::time::Instant::now();
            if finish { assert_eq!(challenge.finish(None, "unknown").await.state, "unknown"); }
            else { drop(challenge); }
            assert!(start.elapsed() < Duration::from_millis(500));
            assert!(busy.load(Ordering::Acquire)); // failed worker cannot create more challenges
        }
    }
    #[tokio::test(start_paused = true)]
    async fn blocked_setup_is_unknown_and_does_not_grow_work_on_reconnect() {
        let worker = BoundedFiles::new().unwrap();
        let root = tempfile::tempdir().unwrap();
        let (entered, release) = unblock_later(&worker);
        entered.await.unwrap();
        let setup = tokio::time::timeout(Duration::from_millis(1500), worker.create(root.path(), "epoch")).await.expect("startup must be bounded");
        assert!(setup.is_none());
        assert!(worker.create(root.path(), "next-connection").await.is_none());
        assert_eq!(std::fs::read_dir(root.path()).unwrap().count(), 0);
        release.send(()).unwrap();
        wait_idle(&worker).await;
        assert_eq!(std::fs::read_dir(root.path()).unwrap().count(), 0);
    }
    #[tokio::test]
    async fn blocked_cleanup_never_publishes_yes_and_finishes_off_caller() {
        let worker = BoundedFiles::new().unwrap();
        let root = tempfile::tempdir().unwrap();
        let challenge = worker.create(root.path(), "epoch").await.unwrap();
        let path: PathBuf = challenge.path().into();
        let content = std::fs::read_to_string(&path).unwrap();
        let (entered, release) = unblock_later(&worker);
        entered.await.unwrap();
        let result = tokio::time::timeout(Duration::from_millis(1500), challenge.finish(Some(&content), "posix")).await.expect("cleanup caller must be bounded");
        assert_eq!(result.state, "unknown");
        assert!(worker.create(root.path(), "reconnect").await.is_none());
        release.send(()).unwrap();
        wait_idle(&worker).await;
        assert!(!path.exists());
    }
}
