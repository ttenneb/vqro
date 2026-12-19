//! Nonblocking SDK helper for logs.emit on a dedicated diagnostic connection.
use crate::event_log::{self,Epoch,Event,Source,MAX_LINE_BYTES,ABILITY};
use serde_json::{json,Value};
use std::{collections::VecDeque,path::PathBuf,sync::{Arc,Condvar,Mutex,Weak,atomic::{AtomicU64,Ordering}},time::{Duration,Instant}};
const CAP:usize=4;
#[derive(Clone,Copy)] struct Wire {bytes:[u8;MAX_LINE_BYTES],len:usize}
fn wire(mut value:Value,source:Source,epoch:Epoch,seq:u64)->Result<Wire,&'static str> {
    if !value.is_object()||crate::limits::json_depth(&value,4).is_err()||!event_log::encoded_fits(&value,MAX_LINE_BYTES-1) {return Err("invalid diagnostic");}
    value["source"]=json!(source.name());value["source_instance"]=json!(epoch.text());value["source_seq"]=json!(seq);value["ts_unix_ms"]=json!(event_log::now_ms());
    if value.get("level").is_none(){value["level"]=json!("info");}
    let event=Event::parse(&value)?;
    // Parsing is also the category redaction boundary, not just a shape check. Keep original
    // opaque references for the core to hash, but never queue unknown enum/error text verbatim.
    for (key,category) in [("stage",event.stage),("outcome",event.outcome),("error_kind",event.error_kind),("provenance",event.provenance)] {if let Some(category)=category {value[key]=json!(category);}}
    if let Some(parent)=event.parent {value["parent"]["kind"]=json!(parent.kind);value["parent"]["provenance"]=json!(parent.provenance);}
    let bytes=serde_json::to_vec(&value).map_err(|_|"invalid diagnostic")?;
    if bytes.len()+1>MAX_LINE_BYTES{return Err("diagnostic cap");}
    let mut r=Wire{bytes:[0;MAX_LINE_BYTES],len:bytes.len()+1};r.bytes[..bytes.len()].copy_from_slice(&bytes);r.bytes[bytes.len()]=b'\n';Ok(r)
}
struct Queue {records:VecDeque<Wire>,closed:bool}
struct Inner {queue:Mutex<Queue>,wake:Condvar,dropped:AtomicU64,#[cfg(test)] handled:(Mutex<u64>,Condvar)}
struct Lifetime(Weak<Inner>);
impl Drop for Lifetime {
    fn drop(&mut self) {if let Some(i)=self.0.upgrade() {if let Ok(mut q)=i.queue.lock() {q.closed=true;i.wake.notify_one();}}}
}
#[derive(Clone)]
pub struct Emitter {inner:Arc<Inner>,_lifetime:Arc<Lifetime>,source:Source,epoch:Option<Epoch>,seq:Arc<AtomicU64>}
impl Emitter {
    pub fn new(endpoint:PathBuf,hello:Value,source:Source)->Self {
        let mut boot=[0u8;16];
        let epoch=if getrandom::fill(&mut boot).is_ok() {let text=boot.iter().map(|b|format!("{b:02x}")).collect::<String>();Epoch::parse(&text)}else{None};
        let runtime=tokio::runtime::Builder::new_current_thread().enable_all().build().ok();
        if runtime.is_none() {let mut emitter=Self::spawn(None,|_|false);emitter.source=source;return emitter;}
        let mut peer=None;let mut next=Instant::now();let mut unsupported=false;
        let mut emitter=Self::spawn(epoch,move |bytes| {
            let endpoint=&endpoint;
            let Some(rt)=runtime.as_ref() else{return false;};
            if peer.as_ref().is_some_and(|p:&crate::rpc::Peer|p.is_closed()){peer=None;}
            if peer.is_none() {
                if unsupported||Instant::now()<next{return false;}
                let connected=rt.block_on(async {tokio::time::timeout(Duration::from_millis(200),crate::client::connect_with(endpoint,hello.clone())).await});
                match connected {
                    Ok(Ok((connection,_,reply)))=>{
                        if !reply["provides"].as_array().is_some_and(|a|a.iter().any(|v|v==ABILITY)){connection.close();unsupported=true;return false;}
                        peer=Some(connection);
                    }
                    _=>{next=Instant::now()+Duration::from_secs(1);return false;}
                }
            }
            let current=peer.as_ref().unwrap();let value=serde_json::from_slice::<Value>(&bytes.bytes[..bytes.len]).unwrap_or(Value::Null);
            current.notify("logs.emit",value);
            let flushed=rt.block_on(async {tokio::time::timeout(Duration::from_millis(200),current.flush_control()).await});
            if !matches!(flushed,Ok(true)){current.close();peer=None;next=Instant::now()+Duration::from_secs(1);return false;}
            true
        });
        emitter.source=source;emitter
    }
    fn spawn(epoch:Option<Epoch>,mut send:impl FnMut(&Wire)->bool+Send+'static)->Self {
        let inner=Arc::new(Inner {queue:Mutex::new(Queue{records:VecDeque::with_capacity(CAP),closed:epoch.is_none()}),wake:Condvar::new(),dropped:AtomicU64::new(0),#[cfg(test)] handled:(Mutex::new(0),Condvar::new())});
        let worker=inner.clone();
        let result=std::thread::Builder::new().name("vqro-log-client".into()).spawn(move || {
            loop {
                let record={
                    let mut q=worker.queue.lock().unwrap_or_else(|e|e.into_inner());
                    while q.records.is_empty()&&!q.closed {q=worker.wake.wait(q).unwrap_or_else(|e|e.into_inner());}
                    if q.closed{return;}
                    q.records.pop_front().unwrap()
                };
                if !send(&record) {
                    event_log::increment(&worker.dropped,1);let mut q=worker.queue.lock().unwrap_or_else(|e|e.into_inner());event_log::increment(&worker.dropped,q.records.len() as u64);q.records.clear();
                }
                // Test-only event barrier: a record (and any failure cleanup) is fully handled.
                #[cfg(test)] {let mut n=worker.handled.0.lock().unwrap();*n+=1;worker.handled.1.notify_all();}
            }
        });
        if result.is_err(){inner.queue.lock().unwrap().closed=true;}
        Self{inner:inner.clone(),_lifetime:Arc::new(Lifetime(Arc::downgrade(&inner))),source:Source::Client,epoch,seq:Arc::new(AtomicU64::new(0))}
    }
    pub fn try_emit(&self,value:Value)->bool {
        let seq=self.seq.fetch_add(1,Ordering::Relaxed).saturating_add(1);let Some(epoch)=self.epoch else{return false;};
        let Ok(record)=wire(value,self.source,epoch,seq) else{event_log::increment(&self.inner.dropped,1);return false;};
        let Ok(mut q)=self.inner.queue.try_lock() else{event_log::increment(&self.inner.dropped,1);return false;};
        if q.closed||q.records.len()>=CAP{event_log::increment(&self.inner.dropped,1);return false;}
        q.records.push_back(record);drop(q);self.inner.wake.notify_one();true
    }
    pub fn dropped(&self)->u64{self.inner.dropped.load(Ordering::Relaxed)}
    pub fn queued(&self)->usize{self.inner.queue.try_lock().map(|q|q.records.len()).unwrap_or(CAP)}
    #[cfg(test)] fn test_worker(send:impl FnMut(&Wire)->bool+Send+'static)->Self{Self::spawn(Epoch::parse("0123456789abcdef0123456789abcdef"),send)}
    /// Test-only enqueue that waits for the queue lock instead of dropping on contention, so a
    /// test that is not about contention cannot race the worker's own queue lock.
    #[cfg(test)] fn emit_waiting(&self,value:Value)->bool {
        let seq=self.seq.fetch_add(1,Ordering::Relaxed).saturating_add(1);let Some(epoch)=self.epoch else{return false;};
        let Ok(record)=wire(value,self.source,epoch,seq) else{return false;};
        let mut q=self.inner.queue.lock().unwrap();if q.closed||q.records.len()>=CAP{return false;}
        q.records.push_back(record);drop(q);self.inner.wake.notify_one();true
    }
    /// Test-only barrier: wait until the worker has fully handled `count` records.
    #[cfg(test)] fn wait_handled(&self,count:u64) {
        let (lock,cv)=&self.inner.handled;let mut n=lock.lock().unwrap();while *n<count {n=cv.wait(n).unwrap();}
    }
}
#[cfg(test)] #[path="log_client_tests.rs"] mod tests;
