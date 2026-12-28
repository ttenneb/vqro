//! Physical I/O ownership for the existing persistence lane. One active job, one waiting
//! durable job, and the newest pending deferred snapshot; no timer, retry or caller-held IO gate.
use super::*;

impl Persistence {
    pub(in crate::store) fn execute<T:Send+'static>(self:&Arc<Self>,work:impl FnOnce(&mut WriterState)->T+Send+'static)->Result<T,RpcError> {
        self.healthy()?;
        let (sent,received)=std::sync::mpsc::sync_channel(1);
        let job=Job {on_panic:None,work:Box::new(move |order| {
            let (value,times)=crate::commit_timing::capture_io(||work(order));
            Box::new(move || {let _=sent.send((value,times));})
        })};
        let mut pending=self.pending.lock().unwrap();
        while pending.durable.is_some() {
            self.healthy()?;pending=self.idle.wait(pending).unwrap();
        }
        self.healthy()?;pending.durable=Some(job);self.idle.notify_all();
        if let Err(error)=self.start(&mut pending) {
            let job=pending.durable.take();let deferred=pending.snapshot.take();self.idle.notify_all();
            drop(pending);drop(job);
            if let Some(deferred)=deferred {(deferred.on_error)(RpcError::new("io",format!("could not start workspace IO writer: {error}")));}
            return Err(RpcError::new("io",format!("could not start workspace IO writer: {error}")));
        }
        drop(pending);
        // A dispatched owner panic is not a clean I/O refusal. Resume failure on the
        // blocking caller so the existing committer's fail-closed panic path still runs.
        let (value,times)=received.recv().unwrap_or_else(|_|panic!("workspace IO writer stopped; restart required, inspect state, never replay"));
        crate::commit_timing::merge_io(times);
        Ok(value)
    }
    /// Operational domains share physical ownership, not the workspace sequence/history.
    pub(crate) fn external<T:Send+'static>(self:&Arc<Self>,work:impl FnOnce()->T+Send+'static)->Result<T,RpcError> {
        self.execute(move |_|work())
    }
    pub(super) fn start(self:&Arc<Self>,pending:&mut Pending)->std::io::Result<()> {
        if pending.running {return Ok(());}
        pending.running=true;let owner=self.clone();
        if let Err(error)=std::thread::Builder::new().name("vqro-store-io".into()).spawn(move ||owner.run()) {
            pending.running=false;return Err(error);
        }
        Ok(())
    }
    fn fail(&self,report:Option<Report>) {
        self.poisoned.store(true,Ordering::Release);
        let (durable,deferred)={let mut pending=self.pending.lock().unwrap();
            let retired=(pending.durable.take(),pending.snapshot.take());pending.running=false;self.idle.notify_all();retired};
        drop(durable);drop(deferred);
        if let Some(report)=report {
            let _=std::panic::catch_unwind(std::panic::AssertUnwindSafe(||report(RpcError::new("indeterminate","workspace background writer panicked; restart required; do not replay"))));
        }
    }
    fn run(self:Arc<Self>) {
        loop {
            let job={
                let mut pending=self.pending.lock().unwrap();
                if let Some(job)=pending.durable.take() {self.idle.notify_all();job}
                else if let Some(deferred)=pending.snapshot.take() {
                    let Deferred {snapshot,on_error}=deferred;
                    Job {on_panic:Some(on_error.clone()),work:Box::new(move |order| {
                        let result=snapshot.persist_on_owner(order);drop(snapshot);
                        Box::new(move || {if let Err(error)=result {on_error(error);}})
                    })}
                }else{pending.running=false;self.idle.notify_all();return;}
            };
            let Job {work,on_panic}=job;
            let result=std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                let mut order=self.writer.lock().unwrap();
                let finish=work(&mut order);(finish,order.published)
            }));
            let (finish,published)=match result {Ok(result)=>result,Err(_)=>{self.fail(on_panic);return;}};
            // Coverage follows actual main publication, not job admission. A clean failed
            // durable write must leave an uncovered adopted deferred snapshot available.
            let retired={let mut pending=self.pending.lock().unwrap();
                if pending.snapshot.as_ref().is_some_and(|deferred|deferred.snapshot.next_txn.saturating_sub(1)<=published) {
                    pending.snapshot.take()
                }else{None}};
            drop(retired); // State fences and IO guards end BEFORE any waiter/callback resumes.
            if std::panic::catch_unwind(std::panic::AssertUnwindSafe(finish)).is_err() {self.fail(on_panic);return;}
        }
    }
}
