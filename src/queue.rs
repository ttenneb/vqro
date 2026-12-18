//! Byte-bounded in-process queues. A queued item's permit stays charged while its consumer
//! handles it, not just until dequeue. Small messages have a floor charge to bound metadata too.

use std::sync::Arc;
use tokio::sync::{mpsc, OwnedSemaphorePermit, Semaphore};

const MIN_CHARGE: usize = 64;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum QueueError { Full, Closed, Oversized }

impl std::fmt::Display for QueueError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result { write!(f, "queue {self:?}") }
}
impl std::error::Error for QueueError {}

pub struct Item<T> {
    pub value: T,
    pub(crate) charge: Charge,
}
pub(crate) struct Charge {
    permit: OwnedSemaphorePermit,
    budget: Arc<Semaphore>,
    cap: usize,
    bytes: usize,
    minimum: usize,
}
impl Charge {
    pub(crate) fn reserve(budget:Arc<Semaphore>,cap:usize,bytes:usize)->Result<Self,QueueError> {
        let wanted=bytes.max(MIN_CHARGE);if wanted>cap {return Err(QueueError::Oversized);}
        let permit=budget.clone().try_acquire_many_owned(wanted as u32).map_err(|error|match error {tokio::sync::TryAcquireError::Closed=>QueueError::Closed,tokio::sync::TryAcquireError::NoPermits=>QueueError::Full})?;
        Ok(Self {permit,budget,cap,bytes,minimum:MIN_CHARGE})
    }
    /// Re-account expanded work before copying/dispatch. Never wait behind queued work that
    /// this consumer itself must drain: rejection is definite and leaves the old lease intact.
    pub(crate) fn try_resize(&mut self, bytes:usize)->Result<(),QueueError> {
        let wanted=bytes.max(self.minimum);
        if wanted>self.cap {return Err(QueueError::Oversized);}
        let held=self.permit.num_permits();
        if wanted>held {
            let extra=self.budget.clone().try_acquire_many_owned((wanted-held)as u32).map_err(|error|match error {
                tokio::sync::TryAcquireError::Closed=>QueueError::Closed,
                tokio::sync::TryAcquireError::NoPermits=>QueueError::Full,
            })?;
            self.permit.merge(extra);
        } else if wanted<held {drop(self.permit.split(held-wanted).unwrap());}
        self.bytes=bytes;
        Ok(())
    }
}
impl<T> Item<T> {
    pub(crate) fn payload_bytes(&self) -> usize { self.charge.bytes }
}

pub struct Sender<T> {
    tx: mpsc::Sender<Item<T>>,
    budget: Arc<Semaphore>,
    cap: usize,
    minimum: usize,
}

impl<T> Clone for Sender<T> {
    fn clone(&self) -> Self { Self { tx: self.tx.clone(), budget: self.budget.clone(), cap: self.cap, minimum: self.minimum } }
}

pub struct Receiver<T> {
    rx: mpsc::Receiver<Item<T>>,
    budget: Arc<Semaphore>,
    cap: usize,
    owns_budget: bool,
    #[cfg(test)]
    before_recv: Option<Box<dyn FnOnce() + Send>>,
}

pub fn channel<T>(cap: usize) -> (Sender<T>, Receiver<T>) {
    channel_with_minimum(cap, MIN_CHARGE)
}

/// Legacy decoded-byte credit has no per-frame floor. Keep the same independent
/// frame-count bound as a floor-charged queue, but account its payload exactly.
pub(crate) fn payload_channel<T>(cap: usize) -> (Sender<T>, Receiver<T>) {
    channel_with_minimum(cap, 1)
}

/// Separate queues share one aggregate byte/metadata budget. Dropping one reader
/// must not close that budget for the connection's other streams.
pub(crate) fn shared_channel<T>(cap: usize, budget: Arc<Semaphore>) -> (Sender<T>, Receiver<T>) {
    channel_from_budget(cap, MIN_CHARGE, budget, false)
}

fn channel_with_minimum<T>(cap: usize, minimum: usize) -> (Sender<T>, Receiver<T>) {
    channel_from_budget(cap, minimum, Arc::new(Semaphore::new(cap)), true)
}

fn channel_from_budget<T>(cap: usize, minimum: usize, budget: Arc<Semaphore>, owns_budget: bool) -> (Sender<T>, Receiver<T>) {
    assert!(cap >= MIN_CHARGE && cap <= u32::MAX as usize);
    let (tx, rx) = mpsc::channel(cap / MIN_CHARGE);
    (Sender { tx, budget: budget.clone(), cap, minimum }, Receiver { rx, budget, cap, owns_budget, #[cfg(test)] before_recv: None })
}

impl<T> Sender<T> {
    fn charge(&self, bytes: usize) -> Result<u32, QueueError> {
        let charge = bytes.max(self.minimum);
        if charge > self.cap { Err(QueueError::Oversized) } else { Ok(charge as u32) }
    }

    pub fn try_send(&self, value: T, bytes: usize) -> Result<(), QueueError> {
        let charge = self.charge(bytes)?;
        let permit = self.budget.clone().try_acquire_many_owned(charge).map_err(|e| match e {
            tokio::sync::TryAcquireError::Closed => QueueError::Closed,
            tokio::sync::TryAcquireError::NoPermits => QueueError::Full,
        })?;
        self.tx.try_send(Item { value, charge:Charge {permit,budget:self.budget.clone(),cap:self.cap,bytes,minimum:self.minimum} }).map_err(|e| match e {
            mpsc::error::TrySendError::Full(_) => QueueError::Full,
            mpsc::error::TrySendError::Closed(_) => QueueError::Closed,
        })
    }

    pub async fn send(&self, value: T, bytes: usize) -> Result<(), QueueError> {
        let charge = self.charge(bytes)?;
        let permit = tokio::select! {
            biased;
            _ = self.tx.closed() => return Err(QueueError::Closed),
            permit = self.budget.clone().acquire_many_owned(charge) => permit.map_err(|_| QueueError::Closed)?,
        };
        self.tx.send(Item { value, charge:Charge {permit,budget:self.budget.clone(),cap:self.cap,bytes,minimum:self.minimum} }).await.map_err(|_| QueueError::Closed)
    }

    pub fn is_closed(&self) -> bool { self.tx.is_closed() }
    pub fn used_bytes(&self) -> usize { self.cap - self.budget.available_permits() }
}

impl<T> Receiver<T> {
    /// Stop new sends while allowing the owner to drain/reject already accepted items.
    pub fn close(&mut self) { self.rx.close(); if self.owns_budget { self.budget.close(); } }
    #[cfg(test)]
    pub(crate) fn before_next_recv(&mut self, hook: impl FnOnce() + Send + 'static) {
        self.before_recv = Some(Box::new(hook));
    }
    pub async fn recv(&mut self) -> Option<Item<T>> {
        #[cfg(test)]
        if let Some(hook) = self.before_recv.take() { hook(); }
        self.rx.recv().await
    }
    pub fn try_recv(&mut self) -> Result<Item<T>, mpsc::error::TryRecvError> { self.rx.try_recv() }
    pub fn len(&self) -> usize { self.rx.len() }
    pub fn is_empty(&self) -> bool { self.rx.is_empty() }
    pub fn used_bytes(&self) -> usize { self.cap - self.budget.available_permits() }
}

impl<T> Drop for Receiver<T> {
    fn drop(&mut self) { if self.owns_budget { self.budget.close(); } }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn shared_headroom_is_aggregate_and_one_reader_close_does_not_poison_others() {
        let budget = Arc::new(Semaphore::new(256));
        let (first, first_rx) = shared_channel(256, budget.clone());
        let (second, second_rx) = shared_channel(256, budget.clone());
        first.try_send(1, 128).unwrap();
        second.try_send(2, 128).unwrap();
        assert_eq!(second.try_send(3, 1), Err(QueueError::Full));
        drop(first_rx);
        assert_eq!(budget.available_permits(), 128);
        second.try_send(3, 128).unwrap();
        assert_eq!(first.send(4, 1).await, Err(QueueError::Closed));
        let mut waiting = Box::pin(second.send(4, 1));
        let blocked = std::future::poll_fn(|cx| {
            std::task::Poll::Ready(std::future::Future::poll(waiting.as_mut(), cx).is_pending())
        }).await;
        assert!(blocked, "the sender has actually polled and blocked before close");
        drop(second_rx);
        assert_eq!(tokio::time::timeout(std::time::Duration::from_secs(2), waiting).await.unwrap(), Err(QueueError::Closed));
        assert_eq!(budget.available_permits(), 256);
        let (third, _third_rx) = shared_channel(256, budget);
        third.try_send(5, 256).unwrap();
    }
    #[tokio::test]
    async fn payload_credit_counts_exact_bytes_but_keeps_the_frame_bound() {
        let (tx, mut rx) = payload_channel(256);
        for n in 0..4 { tx.try_send(n, 1).unwrap(); }
        assert_eq!(tx.used_bytes(), 4);
        assert_eq!(tx.try_send(5, 1), Err(QueueError::Full), "metadata has an independent frame cap");
        let held = rx.recv().await.unwrap();
        tx.try_send(5, 252).unwrap();
        assert_eq!(tx.used_bytes(), 256, "a full decoded window fits exactly, short tails included");
        drop(held);
        assert_eq!(tx.used_bytes(), 255);
    }
    #[tokio::test]
    async fn expansion_is_charged_atomically_without_waiting_and_shrink_releases_bytes() {
        let (tx,mut rx)=channel(256);
        tx.try_send(1,64).unwrap();tx.try_send(2,128).unwrap();
        let mut first=rx.recv().await.unwrap();
        assert_eq!(first.charge.try_resize(192),Err(QueueError::Full));
        assert_eq!(tx.used_bytes(),192,"failed growth keeps the original lease");
        let second=rx.recv().await.unwrap();drop(second);
        first.charge.try_resize(200).unwrap();assert_eq!(tx.used_bytes(),200);
        first.charge.try_resize(64).unwrap();assert_eq!(tx.used_bytes(),64);
        drop(first);assert_eq!(tx.used_bytes(),0);
    }
    #[tokio::test]
    async fn bytes_remain_charged_until_consumed_and_waiters_wake_on_close() {
        let (tx, mut rx) = channel(128);
        tx.try_send(vec![0; 100], 100).unwrap();
        let item = rx.recv().await.unwrap();
        assert_eq!(tx.used_bytes(), 100);
        assert_eq!(tx.try_send(vec![0; 1], 1), Err(QueueError::Full));
        drop(item);
        tx.try_send(vec![0; 128], 128).unwrap();
        let waiting = tokio::spawn({ let tx = tx.clone(); async move { tx.send(vec![0], 1).await } });
        drop(rx);
        assert_eq!(waiting.await.unwrap(), Err(QueueError::Closed));
        assert_eq!(tx.try_send(vec![0; 129], 129), Err(QueueError::Oversized));
    }
}
