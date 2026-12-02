//! Caller-bounded local IO. One lease spans setup through cleanup, so a stuck
//! filesystem cannot create unbounded workers or challenges on reconnect.
use super::{FileChallenge, SharedFiles};
use std::{io, path::Path, sync::{Arc, atomic::{AtomicBool, Ordering}, mpsc}, time::Duration};
use tokio::sync::oneshot;
const STEP: Duration = Duration::from_secs(1);
type Job = Box<dyn FnOnce() + Send>;

struct Lease(Arc<AtomicBool>);
impl Drop for Lease { fn drop(&mut self) { self.0.store(false, Ordering::Release); } }

pub struct BoundedFiles { queue: mpsc::SyncSender<Job>, busy: Arc<AtomicBool> }
impl BoundedFiles {
    pub fn new() -> io::Result<Arc<Self>> {
        let (queue, receiver) = mpsc::sync_channel::<Job>(1);
        // Deliberately not spawn_blocking: runtime shutdown must not join a
        // filesystem syscall that cannot be safely cancelled.
        std::thread::Builder::new().name("vqro-files-probe".into()).spawn(move || {
            while let Ok(job) = receiver.recv() { job(); }
        })?;
        Ok(Arc::new(Self { queue, busy: Arc::new(AtomicBool::new(false)) }))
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
                eprintln!("vqro: local nonce worker unavailable; cleanup unconfirmed");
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
            let challenge = FileChallenge::new(&root, &epoch).map_err(|_| eprintln!("vqro: local nonce setup failed; result unknown")).ok().map(|file| Challenge {
                file: Some(file), lease: Some(lease), worker,
            });
            // If the caller timed out during a syscall, dropping the late guard
            // queues cleanup on this same worker; no stale proof can escape.
            let _ = reply.send(challenge);
        })) { return None; }
        match tokio::time::timeout(STEP, result).await {
            Ok(Ok(challenge)) => challenge,
            _ => { eprintln!("vqro: local nonce setup failed or timed out; result unknown"); None }
        }
    }
}

pub struct Challenge { file: Option<FileChallenge>, lease: Option<Lease>, worker: Arc<BoundedFiles> }
impl Challenge {
    pub fn path(&self) -> &Path { self.file.as_ref().expect("live challenge").path() }
    fn cleanup(&mut self, observed: Option<String>, family: String, reply: Option<oneshot::Sender<SharedFiles>>) -> bool {
        let Some(file) = self.file.take() else { return false; };
        let lease = self.lease.take();
        self.worker.submit(Box::new(move || {
            let result = file.finish(observed.as_deref(), &family);
            drop(lease); // cleanup completed before a new connection may set up
            if let Some(reply) = reply { let _ = reply.send(result); }
        }))
    }
    pub async fn finish(mut self, observed: Option<&str>, family: &str) -> SharedFiles {
        let (reply, result) = oneshot::channel();
        if !self.cleanup(observed.map(str::to_owned), family.into(), Some(reply)) { return SharedFiles::default(); }
        match tokio::time::timeout(STEP, result).await {
            Ok(Ok(result)) => result,
            _ => {
                eprintln!("vqro: local nonce cleanup timed out; result unknown");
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
