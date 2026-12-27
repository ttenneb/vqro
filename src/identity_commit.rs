//! Bounded identity bookkeeping, using the workspace committer's queue/receipt/write/adopt
//! pattern. Receipts do not own effects. A batch prepares in order against one candidate,
//! coalesces its replacements, and adopts every renamed file even if its caller has gone.
use crate::{
    bridge_tokens::Tokens,
    core::{Core, Shared},
    provider::IdentityMap,
    queue,
    rpc::{RpcError, RpcResult},
};
use std::sync::{Arc, Mutex, Weak};
use tokio::sync::{OwnedSemaphorePermit, Semaphore, oneshot, watch};

#[cfg(test)]
#[path = "identity_commit_tests.rs"]
mod tests;

const REQUESTS: usize = 128;
const BYTES: usize = crate::resource_admission::MAX_RESOURCE_BYTES;
pub(crate) type Finish = Box<dyn FnOnce(&mut Core, &Outcome) -> RpcResult + Send>;
type Prepare =
    Box<dyn FnOnce(&mut Core, &mut IdentityMap, &mut Tokens) -> Result<Finish, RpcError> + Send>;
pub(crate) struct Outcome {
    pub identities: Result<Option<RpcError>, RpcError>,
    pub tokens: Result<(), RpcError>,
}
impl Outcome {
    pub fn identity_result(&self) -> Result<(), RpcError> {
        self.identities
            .clone()
            .and_then(|uncertain| uncertain.map_or(Ok(()), Err))
    }
    pub fn adopted(&self) -> bool {
        self.identities.is_ok()
    }
}
pub(crate) type Receipt = oneshot::Receiver<(RpcResult, crate::identity_timing::Times)>;
struct Request {
    prepare: Prepare,
    receipt: oneshot::Sender<(RpcResult, crate::identity_timing::Times)>,
    _slot: Slot,
}
struct Slot {
    permit: Option<OwnedSemaphorePermit>,
    progress: watch::Sender<()>,
}
impl Drop for Slot {
    fn drop(&mut self) {
        drop(self.permit.take());
        self.progress.send_replace(());
    }
}
type Receiver = Arc<tokio::sync::Mutex<queue::Receiver<Request>>>;
pub(crate) struct Committer {
    sender: queue::Sender<Request>,
    receiver: Receiver,
    start: Mutex<bool>,
    slots: Arc<Semaphore>,
    progress: watch::Sender<()>,
    stop: watch::Sender<bool>,
}
impl Committer {
    pub fn new() -> Self {
        let (sender, receiver) = queue::channel(BYTES);
        Self {
            sender,
            receiver: Arc::new(tokio::sync::Mutex::new(receiver)),
            start: Mutex::new(false),
            slots: Arc::new(Semaphore::new(REQUESTS)),
            progress: watch::channel(()).0,
            stop: watch::channel(false).0,
        }
    }
    pub(crate) fn started(&self) -> bool {
        *self.start.lock().unwrap()
    }
    pub(crate) fn pending(&self) -> usize {
        REQUESTS - self.slots.available_permits()
    }
    fn enqueue(&self, core: &Shared, bytes: usize, prepare: Prepare) -> Result<Receipt, RpcError> {
        let permit = self.slots.clone().try_acquire_owned().map_err(|error| {
            crate::provider::rejected(
                if matches!(error, tokio::sync::TryAcquireError::Closed) {
                    "unavailable"
                } else {
                    "overloaded"
                },
                "identity writer unavailable or full; not admitted",
            )
        })?;
        let (receipt, received) = oneshot::channel();
        let mut started = self.start.lock().unwrap();
        if !*started {
            let (core, receiver, stop, slots) = (
                Arc::downgrade(core),
                self.receiver.clone(),
                self.stop.subscribe(),
                self.slots.clone(),
            );
            let runtime = tokio::runtime::Handle::current();
            // One execution context owns candidate allocation, persistence and adoption.
            // Migrating full-map allocation between async/blocking workers retained an
            // allocator arena per worker at the 600-provider scale target.
            std::thread::Builder::new()
                .name("vqro-identities".into())
                .spawn(move || runtime.block_on(run(core, receiver, stop, slots)))
                .map_err(|error| {
                    crate::provider::rejected(
                        "io",
                        format!("identity writer thread not started: {error}"),
                    )
                })?;
            *started = true;
        }
        self.sender
            .try_send(
                Request {
                    prepare,
                    receipt,
                    _slot: Slot {
                        permit: Some(permit),
                        progress: self.progress.clone(),
                    },
                },
                bytes.max(256),
            )
            .map_err(|e| {
                crate::provider::rejected(
                    if e == queue::QueueError::Closed {
                        "unavailable"
                    } else {
                        "overloaded"
                    },
                    format!("identity bookkeeping not admitted: {e}"),
                )
            })?;
        Ok(received)
    }
}
pub(crate) fn enqueue(
    core: &Shared,
    bytes: usize,
    prepare: impl FnOnce(&mut Core, &mut IdentityMap, &mut Tokens) -> Result<Finish, RpcError>
    + Send
    + 'static,
) -> Result<Receipt, RpcError> {
    let c = core.lock().unwrap();
    if c.shutdown.is_requested() {
        return Err(crate::provider::rejected(
            "unavailable",
            "core stopping; identity bookkeeping not admitted",
        ));
    }
    c.identity_committer.enqueue(core, bytes, Box::new(prepare))
}
pub(crate) async fn wait(receipt: Receipt) -> RpcResult {
    let (result, times) = receipt.await.map_err(|_| {
        RpcError::new(
            "indeterminate",
            "identity writer stopped after admission; inspect state, never replay",
        )
    })?;
    crate::identity_timing::record(times);
    result
}
pub(crate) async fn submit(
    core: &Shared,
    bytes: usize,
    prepare: impl FnOnce(&mut Core, &mut IdentityMap, &mut Tokens) -> Result<Finish, RpcError>
    + Send
    + 'static,
) -> RpcResult {
    wait(enqueue(core, bytes, prepare)?).await
}
/// Native work has already happened. Refusing its bookkeeping is not a clean
/// rejection of that native effect, even when the bounded queue did not admit it.
pub(crate) async fn submit_observed(
    core: &Shared,
    bytes: usize,
    prepare: impl FnOnce(&mut Core, &mut IdentityMap, &mut Tokens) -> Result<Finish, RpcError>
    + Send
    + 'static,
) -> RpcResult {
    submit(core, bytes, prepare).await.map_err(|mut error| {
        if let Some(data) = &mut error.data {
            data["outcome"] = "indeterminate".into();
            data["backend_outcome"] = "observed".into();
        }
        error
    })
}

async fn run(
    core: Weak<Mutex<Core>>,
    receiver: Receiver,
    mut stop: watch::Receiver<bool>,
    slots: Arc<Semaphore>,
) {
    loop {
        if *stop.borrow() {
            break;
        }
        let items = {
            let mut queue = receiver.lock().await;
            let first = tokio::select! {biased;_ = stop.changed()=>break,item=queue.recv()=>item};
            let Some(first) = first else {
                break;
            };
            let mut items = vec![first];
            while items.len() < REQUESTS {
                match queue.try_recv() {
                    Ok(item) => items.push(item),
                    Err(_) => break,
                }
            }
            items
        };
        let Some(core) = core.upgrade() else { break };
        let ((mut identities, mut tokens, lifetime), mut times) =
            crate::identity_timing::capture(|| {
                let c = crate::identity_timing::lock(&core);
                (
                    c.identities.staged_copy(),
                    c.bridge_tokens.staged_copy(),
                    c.store.durable_context().1,
                )
            });
        let mut prepared = Vec::new();
        for item in items {
            // Clone private checkpoints off the global lock. Rejections cannot leak
            // partial candidates; unrelated traffic can run between request preparations.
            let checkpoint = (identities.clone(), tokens.clone());
            let (result, prepare_times) = crate::identity_timing::capture(|| {
                let mut c = crate::identity_timing::lock(&core);
                (item.value.prepare)(&mut c, &mut identities, &mut tokens)
            });
            times.add(prepare_times);
            if result.is_err() {
                (identities, tokens) = checkpoint;
            }
            prepared.push((result, item.value.receipt, item.value._slot, item.charge));
        }
        let (recovery, recovery_times) = crate::identity_timing::capture(|| {
            let mut c = crate::identity_timing::lock(&core);
            if prepared.iter().any(|(result, _, _, _)| result.is_ok()) {
                c.stage_pending_identities(&mut identities, &mut tokens)
            } else {
                Vec::new()
            }
        });
        times.add(recovery_times);
        let prepared = (prepared, recovery);
        let written = std::panic::catch_unwind(std::panic::AssertUnwindSafe(move || {
            let _lifetime = lifetime;
            let (outcome, times) = crate::identity_timing::capture(|| {
                let identities = identities.persist_staged();
                // Revocations depend on the identity tombstone. Never persist a credential
                // rotation/removal computed from a candidate that did not replace its file.
                let token_result = if identities.is_ok() {
                    tokens.persist_staged()
                } else if tokens.staged_changed() {
                    Err(RpcError::new(
                        "io",
                        "identity candidate failed before credential persistence",
                    ))
                } else {
                    Ok(())
                };
                Outcome {
                    identities,
                    tokens: token_result,
                }
            });
            (identities, tokens, outcome, times)
        }));
        let Ok((identities, tokens, outcome, write_times)) = written else {
            // A panicked dispatched writer is unknown. Close the lane, never replay it.
            slots.close();
            let mut receiver = receiver.lock().await;
            receiver.close();
            while receiver.try_recv().is_ok() {}
            break;
        };
        times.add(write_times);
        let (results, adopt_times) = crate::identity_timing::capture(|| {
            let mut c = crate::identity_timing::lock(&core);
            if outcome.adopted() {
                c.identities = identities;
            } else {
                c.identities.require_sync();
            }
            if outcome.tokens.is_ok()
                || outcome
                    .tokens
                    .as_ref()
                    .is_err_and(|e| e.kind() == "durability_unconfirmed")
            {
                c.bridge_tokens.adopt(tokens);
            } else if outcome.adopted() {
                c.bridge_tokens.adopt_revocations(&tokens);
            }
            if let Err(error) = &outcome.tokens {
                c.emit(
                    "persistence.error",
                    serde_json::json!({"scope":"runtime_tokens","message":error.message}),
                );
            }
            let (prepared, recovery) = prepared;
            let results = prepared
                .into_iter()
                .map(|(prepared, receipt, slot, charge)| {
                    let result = prepared.and_then(|finish| finish(&mut c, &outcome));
                    (result, receipt, slot, charge)
                })
                .collect::<Vec<_>>();
            for finish in recovery {
                let _ = finish(&mut c, &outcome);
            }
            results
        });
        times.add(adopt_times);
        for (result, receipt, slot, charge) in results {
            let _ = receipt.send((result, times));
            drop(charge);
            drop(slot);
        }
    }
}
pub(crate) async fn shutdown(core: &Shared, grace: std::time::Duration) {
    let (slots, mut progress, receiver, stop) = {
        let c = core.lock().unwrap();
        c.identity_committer.slots.close();
        (
            c.identity_committer.slots.clone(),
            c.identity_committer.progress.subscribe(),
            c.identity_committer.receiver.clone(),
            c.identity_committer.stop.clone(),
        )
    };
    let drained = tokio::time::timeout(grace, async {
        while slots.available_permits() != REQUESTS {
            if progress.changed().await.is_err() {
                break;
            }
        }
    })
    .await
    .is_ok();
    // Wake an idle receiver too; the writer is a detached owned thread, never a
    // blocking-pool job that could prevent an embedding runtime from dropping.
    stop.send_replace(true);
    {
        let mut receiver = receiver.lock().await;
        receiver.close();
        while let Ok(item) = receiver.try_recv() {
            let _ = item.value.receipt.send((
                Err(crate::provider::rejected(
                    "unavailable",
                    "shutdown before identity write; no effect",
                )),
                Default::default(),
            ));
        }
    }
    if !drained {
        eprintln!("vqro: identity shutdown deadline; active write indeterminate, never replay");
    }
}
