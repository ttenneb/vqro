//! Bounded, lossy metadata-only flight recorder. Never wait for storage on a core path.
//! No raw event bodies, arbitrary strings, formatting or filesystem work cross admission.
use serde_json::{json, Value};
use sha2::{Digest as _, Sha256};
use std::{collections::VecDeque, fs::File, io::{self, BufRead, Read, Seek, Write}, path::Path, sync::{Arc, Condvar, Mutex, Weak, atomic::{AtomicBool, AtomicU64, Ordering}}, time::{Duration, Instant, SystemTime, UNIX_EPOCH}};

pub const ABILITY: &str = "ability/vqro.logs.emit@1";
pub const MAX_LINE_BYTES: usize = 2048;
pub const QUEUE_CAP: usize = 128;
const RESERVED: usize = 8;
const GENERATIONS: usize = 4;
const FILE_BYTES: u64 = 16*1024*1024;
const RETENTION_MS: u64 = 7*24*60*60*1000;
const MAINTENANCE: Duration = Duration::from_secs(60);

pub fn now_ms() -> u64 {SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_millis().min(u64::MAX as u128) as u64}
fn next_sequence(counter:&AtomicU64)->u64 {counter.fetch_update(Ordering::Relaxed,Ordering::Relaxed,|v|Some(v.saturating_add(1))).unwrap_or(u64::MAX).saturating_add(1)}
pub(crate) fn increment(counter:&AtomicU64,n:u64) {let _=counter.fetch_update(Ordering::Relaxed,Ordering::Relaxed,|v|Some(v.saturating_add(n)));}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Hash([u8;32]);
impl Hash {pub fn text(self)->String {let mut s=String::with_capacity(66);s.push_str("h:");for b in self.0 {use std::fmt::Write;let _=write!(s,"{b:02x}");}s}}
pub fn digest(raw:&str)->Option<Hash> {(!raw.is_empty()&&raw.len()<=256).then(||Hash(Sha256::digest(raw.as_bytes()).into()))}
#[derive(Clone, Copy, Debug)]
pub struct Epoch([u8;32]);
impl Epoch {
    pub fn parse(raw:&str)->Option<Self> {(raw.len()==32 && raw.bytes().all(|b|b.is_ascii_digit()||(b'a'..=b'f').contains(&b))).then(||Self(raw.as_bytes().try_into().unwrap()))}
    fn text(&self)->&str {std::str::from_utf8(&self.0).unwrap()}
}

macro_rules! names {
    ($name:ident {$($variant:ident => $text:literal),+ $(,)?})=>{
        #[derive(Clone,Copy,Debug,PartialEq,Eq)] pub enum $name {$($variant),+}
        impl $name {pub fn name(self)->&'static str {match self {$(Self::$variant=>$text),+}} pub fn parse(raw:&str)->Option<Self> {match raw {$($text=>Some(Self::$variant),)+_=>None}}}
    }
}
names!(Kind {ClientAction=>"client.action",TransactionCommit=>"transaction.commit",TransactionReject=>"transaction.reject",EffectResult=>"effect.result",MessageSend=>"message.send",MessageAdmit=>"message.admit",MessageDeliver=>"message.deliver",MessageReport=>"message.report",LaunchRequest=>"launch.request",LaunchResult=>"launch.result",AgentIdle=>"agent.idle",AgentDone=>"agent.done",CoreStart=>"core.start",CoreStop=>"core.stop",AgentEpoch=>"agent.epoch",ExtensionStart=>"extension.start",ExtensionExit=>"extension.exit",ExtensionRestart=>"extension.restart",ProviderConnect=>"provider.connect",ProviderDisconnect=>"provider.disconnect",SlowStep=>"slow.step",RecorderLoss=>"recorder.loss",RecorderHealth=>"recorder.health"});
impl Kind {
    fn reserved(self)->bool {matches!(self,Self::CoreStart|Self::CoreStop|Self::AgentEpoch|Self::ExtensionStart|Self::ExtensionExit|Self::ExtensionRestart|Self::ProviderConnect|Self::ProviderDisconnect|Self::RecorderLoss|Self::RecorderHealth)}
    fn producer(self)->bool {!matches!(self,Self::TransactionCommit|Self::TransactionReject|Self::EffectResult|Self::CoreStart|Self::CoreStop|Self::ExtensionStart|Self::ExtensionExit|Self::ExtensionRestart|Self::ProviderConnect|Self::ProviderDisconnect|Self::RecorderLoss|Self::RecorderHealth)}
    fn message(self)->bool {matches!(self,Self::MessageSend|Self::MessageAdmit|Self::MessageDeliver|Self::MessageReport)}
}
names!(Source {Core=>"core",Client=>"client",Extension=>"extension",Bridge=>"bridge"});
names!(Level {Info=>"info",Warn=>"warn",Error=>"error",Debug=>"debug"});
names!(Id {Workspace=>"workspace",Agent=>"agent",Resource=>"resource",Provider=>"provider",Author=>"author",Actor=>"actor",Principal=>"principal",Initiator=>"initiator",Effect=>"effect",Operation=>"operation",Delivery=>"delivery",Run=>"run",Trace=>"trace",Parent=>"parent",AgentEpoch=>"agent_epoch",Extension=>"extension"});
const IDS:[Id;16]=[Id::Workspace,Id::Agent,Id::Resource,Id::Provider,Id::Author,Id::Actor,Id::Principal,Id::Initiator,Id::Effect,Id::Operation,Id::Delivery,Id::Run,Id::Trace,Id::Parent,Id::AgentEpoch,Id::Extension];

/// Qualified causal reference. Core projections ignore arbitrary cause extras rather than clone them.
#[derive(Clone,Copy,Debug)]
pub struct Parent {kind:&'static str,id:Hash,epoch:Option<Hash>,endpoint:Option<Hash>,boot:Option<Hash>,provenance:&'static str}
impl Parent {
    fn parse(value:&Value,strict:bool)->Result<Self,&'static str> {
        let obj=value.as_object().ok_or("parent must be a qualified object")?;
        if strict&&obj.keys().any(|k|!matches!(k.as_str(),"kind"|"id"|"epoch"|"endpoint"|"boot"|"provenance")) {return Err("unknown parent field");}
        let text=|key:&str|value[key].as_str().filter(|s|!s.is_empty()&&s.len()<=256).ok_or("invalid parent field");
        let kind=category(text("kind")?,&["unknown","entity","request","effect"]);
        let optional=|key:&str|if obj.contains_key(key) {text(key).and_then(|s|digest(s).ok_or("invalid parent id")).map(Some)}else {Ok(None)};
        let p=Self {kind,id:digest(text("id")?).ok_or("invalid parent id")?,epoch:optional("epoch")?,endpoint:optional("endpoint")?,boot:optional("boot")?,provenance:category(text("provenance")?,&["unknown","asserted","adapter","native"])};
        if (matches!(kind,"entity"|"request")&&(p.epoch.is_none()||p.endpoint.is_none()))||(kind=="effect"&&p.boot.is_none()) {return Err("unqualified parent");}Ok(p)
    }
    fn value(self)->Value {let mut v=json!({"kind":self.kind,"id":self.id.text(),"provenance":self.provenance});for (key,value) in [("epoch",self.epoch),("endpoint",self.endpoint),("boot",self.boot)] {if let Some(hash)=value {v[key]=json!(hash.text());}}v}
}

/// Fixed record: only digests, validated epochs, finite categories and integers survive redaction.
#[derive(Clone,Copy,Debug)]
pub struct Event {
    pub kind:Kind,pub level:Level,pub source:Source,pub source_instance:Option<Epoch>,pub source_seq:u64,pub ts_unix_ms:u64,
    ids:[Option<Hash>;16],pub txn:Option<u64>,pub reverts:Option<u64>,pub changes:Option<u64>,pub provider_generation:Option<u64>,pub generation:Option<u64>,pub duration_ms:Option<u64>,pub suppressed:Option<u64>,pub dropped:Option<u64>,
    stage:Option<&'static str>,outcome:Option<&'static str>,error_kind:Option<&'static str>,pub provenance:Option<&'static str>,pub parent:Option<Parent>,writer_category:Option<&'static str>,durations:[Option<u32>;16],
}
const DURATION_STAGES:[&str;16]=["queue","persist","temp_sync","rename","dir_sync","adopt","hook","receipt","snapshot","inventory","invoke","notify","owner","preflight","write","ack"];
const STAGES:&[&str]=&["unknown","command","submit","focus_workspace","requested","admitted","inserted","delivered","reported","idle","done","start","stop","restart","exit","connect","disconnect","queue","persist","adopt","hook","receipt","snapshot","inventory","lock_wait","lock_hold","second_snapshot","invoke","notify","owner","preflight","write","ack","reply","other","spawn","registration","setup"];
const OUTCOMES:&[&str]=&["unknown","requested","recorded","dispatched","accepted","observed","indeterminate","rejected","failed","unconfirmed","durability_unconfirmed","deferred","running","stopped","restarting","connected","disconnected","enabled","disabled","previous_tail_may_be_incomplete"];
const ERRORS:&[&str]=&["unknown","invalid","conflict","not_found","unavailable","forbidden","backend","disconnected","io","durability_unconfirmed","timeout","overloaded","unsupported","stale_generation","too_large","startup","crash_budget","shutdown"];
fn category(raw:&str,allowed:&[&'static str])->&'static str {allowed.iter().copied().find(|s|*s==raw).unwrap_or("unknown")}
impl Event {
    pub fn new(kind:Kind)->Self {Self {kind,level:Level::Info,source:Source::Core,source_instance:None,source_seq:0,ts_unix_ms:now_ms(),ids:[None;16],txn:None,reverts:None,changes:None,provider_generation:None,generation:None,duration_ms:None,suppressed:None,dropped:None,stage:None,outcome:None,error_kind:None,provenance:None,parent:None,writer_category:None,durations:[None;16]}}
    pub fn id(mut self,field:Id,raw:&str)->Self {self.ids[field as usize]=digest(raw);self}
    pub fn attributed(mut self,author:&str,a:&crate::principal::Attribution)->Self {
        self=self.id(Id::Author,author);
        for (field,value) in [(Id::Actor,a.actor.as_deref()),(Id::Principal,a.principal.as_deref()),(Id::Initiator,a.initiator.as_deref()),(Id::Trace,a.causality.correlation.as_deref())] {if let Some(raw)=value {self=self.id(field,raw);}}
        self.parent=a.causality.cause.as_ref().and_then(|v|Parent::parse(v,false).ok());self
    }
    pub fn stage(mut self,raw:&str)->Self {self.stage=Some(category(raw,STAGES));self}
    pub fn outcome(mut self,raw:&str)->Self {self.outcome=Some(category(raw,OUTCOMES));self}
    pub fn error(mut self,raw:&str)->Self {self.error_kind=Some(category(raw,ERRORS));self}
    /// No arbitrary data payload. Unknown/secret fields are rejected, never hashed.
    pub fn parse(value:&Value)->Result<Self,&'static str> {
        let obj=value.as_object().ok_or("object required")?;
        if obj.len()>32 {return Err("too many fields");}
        let kind=Kind::parse(value["kind"].as_str().ok_or("kind required")?).filter(|k|k.producer()).ok_or("unsupported kind")?;
        let mut e=Self::new(kind);e.level=Level::parse(value["level"].as_str().ok_or("level required")?).ok_or("invalid level")?;
        e.source=Source::parse(value["source"].as_str().ok_or("source required")?).filter(|s|*s!=Source::Core).ok_or("invalid source")?;
        e.source_instance=Some(Epoch::parse(value["source_instance"].as_str().ok_or("source_instance required")?).ok_or("invalid source_instance")?);
        e.source_seq=value["source_seq"].as_u64().ok_or("source_seq required")?;e.ts_unix_ms=value["ts_unix_ms"].as_u64().ok_or("ts_unix_ms required")?;
        let mut wire_bytes=0usize;
        for (key,value) in obj {
            // Bound work before encoding/retaining even a caller's huge identifier or denied value.
            if let Some(s)=value.as_str() {if s.len()>256 {return Err("string exceeds 256 bytes");}wire_bytes+=s.len();}
            wire_bytes=wire_bytes.saturating_add(key.len()+24);if wire_bytes>MAX_LINE_BYTES {return Err("event too large");}
            if matches!(key.as_str(),"kind"|"level"|"source"|"source_instance"|"source_seq"|"ts_unix_ms") {continue;}
            if key=="parent" {e.parent=Some(Parent::parse(value,true)?);continue;}
            if key=="durations"&&kind==Kind::SlowStep {let values=value.as_object().filter(|o|o.len()<=16).ok_or("invalid durations")?;for (stage,n) in values {let index=DURATION_STAGES.iter().position(|s|*s==stage).ok_or("invalid duration stage")?;e.durations[index]=Some(n.as_u64().and_then(|n|u32::try_from(n).ok()).ok_or("invalid stage duration")?);}continue;}
            if let Some(field)=Id::parse(key) {
                if matches!(field,Id::Author|Id::Actor|Id::Principal|Id::Initiator) {return Err("attribution is core supplied");}
                if matches!(field,Id::Delivery)&&!kind.message() {return Err("field not allowed for kind");}
                if matches!(field,Id::Run)&&!(kind.message()||matches!(kind,Kind::AgentIdle|Kind::AgentDone|Kind::AgentEpoch)) {return Err("field not allowed for kind");}
                let raw=value.as_str().ok_or("identifier must be string")?;e.ids[field as usize]=Some(digest(raw).ok_or("invalid identifier")?);continue;
            }
            match key.as_str() {
                "stage"=>e.stage=Some(category(value.as_str().ok_or("invalid stage")?,STAGES)),
                "outcome"=>e.outcome=Some(category(value.as_str().ok_or("invalid outcome")?,OUTCOMES)),
                "error_kind"=>e.error_kind=Some(category(value.as_str().ok_or("invalid error_kind")?,ERRORS)),
                "provenance"=>e.provenance=Some(category(value.as_str().ok_or("invalid provenance")?,&["unknown","asserted","adapter","native"])),
                "provider_generation"=>e.provider_generation=Some(value.as_u64().ok_or("invalid generation")?),
                "duration_ms" if kind==Kind::SlowStep=>e.duration_ms=Some(value.as_u64().ok_or("invalid duration")?),
                "suppressed" if kind==Kind::SlowStep=>e.suppressed=Some(value.as_u64().ok_or("invalid suppressed count")?),
                _=>return Err("field not allowed for kind"),
            }
        }
        if !encoded_fits(value,MAX_LINE_BYTES-1) {return Err("event too large");}
        Ok(e)
    }
}
/// Count encoded bytes into a bounded sink, never retain/format a second payload copy.
pub(crate) fn encoded_fits(value:&Value,cap:usize)->bool {
    struct Budget(usize);impl Write for Budget {fn write(&mut self,bytes:&[u8])->io::Result<usize>{if bytes.len()>self.0 {return Err(io::Error::other("diagnostic cap"));}self.0-=bytes.len();Ok(bytes.len())}fn flush(&mut self)->io::Result<()>{Ok(())}}
    serde_json::to_writer(Budget(cap),value).is_ok()
}

#[derive(Clone,Copy)]
struct Record {event:Event,epoch:Epoch,seq:u64,received:u64,writer:Option<Hash>,writer_category:&'static str}
impl Record {
    fn new(mut event:Event,epoch:Epoch,seq:u64,received:u64,writer:&str,actor:&str)->Self {
        event.ids[Id::Actor as usize]=digest(actor);
        Self {event,epoch,seq,received,writer:digest(writer),writer_category:event.writer_category.unwrap_or(if writer=="core" {"core"}else if writer.starts_with("ext:")||actor.starts_with("extension:") {"extension"}else {"client"})}
    }
    // Upper bound, no formatting on admission. Includes maximum-width counter/epoch attribution.
    fn encoded_bound(&self)->usize {
        let e=&self.event;
        650+usize::from(e.parent.is_some())*500+e.durations.iter().filter(|v|v.is_some()).count()*32+IDS.iter().filter(|id|e.ids[**id as usize].is_some()).map(|id|id.name().len()+73).sum::<usize>()
            +[e.txn,e.reverts,e.changes,e.provider_generation,e.generation,e.duration_ms,e.suppressed,e.dropped].iter().filter(|n|n.is_some()).count()*45
            +[e.stage,e.outcome,e.error_kind,e.provenance].into_iter().flatten().map(|v|v.len()+20).sum::<usize>()
    }
    fn line(&self)->Result<Vec<u8>,&'static str> {
        let e=&self.event;
        let mut v=json!({"v":1,"kind":e.kind.name(),"level":e.level.name(),"ts_unix_ms":e.ts_unix_ms,"received_unix_ms":self.received,"core_epoch":self.epoch.text(),"source":e.source.name(),"source_instance":e.source_instance.unwrap_or(self.epoch).text(),"source_seq":e.source_seq,"event_id":format!("{}:{}",self.epoch.text(),self.seq),"writer_category":self.writer_category});
        let obj=v.as_object_mut().unwrap();
        if let Some(parent)=e.parent {obj.insert("parent".into(),parent.value());}
        if e.durations.iter().any(Option::is_some) {let mut durations=serde_json::Map::new();for (stage,value) in DURATION_STAGES.iter().zip(e.durations) {if let Some(value)=value {durations.insert((*stage).into(),json!(value));}}obj.insert("durations".into(),Value::Object(durations));}
        if let Some(writer)=self.writer {obj.insert("writer".into(),json!(writer.text()));}
        for field in IDS {if let Some(hash)=e.ids[field as usize] {obj.insert(field.name().into(),json!(hash.text()));}}
        for (key,value) in [("txn",e.txn),("reverts",e.reverts),("changes",e.changes),("provider_generation",e.provider_generation),("generation",e.generation),("duration_ms",e.duration_ms),("suppressed",e.suppressed),("dropped",e.dropped)] {if let Some(value)=value {obj.insert(key.into(),json!(value));}}
        for (key,value) in [("stage",e.stage),("outcome",e.outcome),("error_kind",e.error_kind),("provenance",e.provenance)] {if let Some(value)=value {obj.insert(key.into(),json!(value));}}
        let mut bytes=serde_json::to_vec(&v).map_err(|_|"encoding failed")?;bytes.push(b'\n');if bytes.len()>MAX_LINE_BYTES {return Err("event too large");}Ok(bytes)
    }
}

/// Connection-local diagnostic admission, independent of command paths and their peer locks.
pub struct Ingress {recorder:Recorder,rate:Mutex<Rate>}
impl Ingress {
    pub fn new(recorder:Recorder)->Self {Self {recorder,rate:Mutex::new(Rate::new(20,Instant::now()))}}
    pub fn emit(&self,value:&Value,writer:&str,actor:&str,writer_category:&'static str,live:bool)->bool {
        if !live {self.recorder.discard();return false;}
        {let Ok(mut rate)=self.rate.try_lock() else {self.recorder.discard();return false;};if !rate.take(Instant::now(),1){self.recorder.discard();return false;}}
        let Ok(mut event)=Event::parse(value) else {self.recorder.discard();return false;};
        event.writer_category=Some(writer_category);self.recorder.offer(event,writer,actor)
    }
}

/// Monotonic token budget. A rollback neither refills nor changes event ordering.
pub struct Rate {last:Instant,tokens:f64,rate:u32}
impl Rate {
    pub fn new(rate:u32,now:Instant)->Self {Self {last:now,tokens:rate as f64,rate}}
    pub fn take(&mut self,now:Instant,amount:usize)->bool {self.tokens=(self.tokens+now.saturating_duration_since(self.last).as_secs_f64()*self.rate as f64).min(self.rate as f64);self.last=self.last.max(now);if self.tokens<(amount as f64) {false}else {self.tokens-=amount as f64;true}}
}
struct Queue {records:VecDeque<Record>,records_rate:Rate,bytes_rate:Rate}
struct Inner {queue:Mutex<Queue>,wake:Condvar,epoch:Epoch,seq:AtomicU64,source_seq:AtomicU64,dropped:AtomicU64,suppressed:AtomicU64,queued:AtomicU64,disabled:AtomicBool,closed:AtomicBool,#[cfg(test)] handled:(Mutex<u64>,Condvar)}
struct Lifetime(Weak<Inner>);
impl Drop for Lifetime {fn drop(&mut self) {if let Some(inner)=self.0.upgrade() {inner.closed.store(true,Ordering::Release);inner.wake.notify_one();}}}
#[derive(Clone)]
pub struct Recorder {inner:Arc<Inner>,_lifetime:Arc<Lifetime>}
#[derive(Clone,Copy,Debug)]
pub struct Stats {pub dropped:u64,pub suppressed:u64,pub queued:usize,pub disabled:bool}
impl Recorder {
    /// Called before accepting operations; the worker alone opens/locks/writes the state root.
    pub fn open(root:Option<&Path>,epoch:&str,enabled:bool)->Self {
        let path=root.map(Path::to_path_buf);
        let log=Self::spawn(epoch,enabled&&path.is_some(),move || {
            let mut disk=Disk::open(path.as_deref().ok_or_else(||io::Error::other("no state root"))?,FILE_BYTES,now_ms())?;
            Ok(Box::new(move |bytes:&[u8]| {disk.maintain_if_due(now_ms())?;if !bytes.is_empty(){let received=serde_json::from_slice::<Value>(bytes).ok().and_then(|v|v["received_unix_ms"].as_u64()).unwrap_or_else(now_ms);disk.append(bytes,received)?;}Ok(())}) as Writer)
        });
        if enabled {log.offer(Event::new(Kind::CoreStart).outcome("previous_tail_may_be_incomplete"),"core","system");}log
    }
    fn spawn(epoch:&str,enabled:bool,init:impl FnOnce()->io::Result<Writer>+Send+'static)->Self {Self::spawn_with_idle(epoch,enabled,MAINTENANCE,init)}
    fn spawn_with_idle(epoch:&str,enabled:bool,idle:Duration,init:impl FnOnce()->io::Result<Writer>+Send+'static)->Self {
        let now=Instant::now();let inner=Arc::new(Inner {queue:Mutex::new(Queue {records:VecDeque::with_capacity(QUEUE_CAP),records_rate:Rate::new(128,now),bytes_rate:Rate::new(256*1024,now)}),wake:Condvar::new(),epoch:Epoch::parse(epoch).expect("core generated epoch"),seq:AtomicU64::new(0),source_seq:AtomicU64::new(0),dropped:AtomicU64::new(0),suppressed:AtomicU64::new(0),queued:AtomicU64::new(0),disabled:AtomicBool::new(!enabled),closed:AtomicBool::new(false),#[cfg(test)] handled:(Mutex::new(0),Condvar::new())});
        let log=Self {inner:inner.clone(),_lifetime:Arc::new(Lifetime(Arc::downgrade(&inner)))};
        if enabled {
            let worker=inner.clone();if std::thread::Builder::new().name("vqro-events".into()).spawn(move ||run(worker,init,idle)).is_err() {inner.disabled.store(true,Ordering::Release);}
        }log
    }
    pub fn stats(&self)->Stats {let disabled=self.inner.disabled.load(Ordering::Acquire);Stats {dropped:self.inner.dropped.load(Ordering::Relaxed),suppressed:self.inner.suppressed.load(Ordering::Relaxed),queued:self.inner.queued.load(Ordering::Relaxed) as usize,disabled}}
    pub fn discard(&self) {increment(&self.inner.dropped,1);}
    pub fn offer(&self,event:Event,writer:&str,actor:&str)->bool {self.admit(event,writer,actor,false)}
    /// Test-only admission that waits for the queue lock instead of dropping on contention, so a
    /// test that is not about ingress contention cannot race the worker's own queue lock.
    #[cfg(test)] pub(crate) fn offer_waiting(&self,event:Event,writer:&str,actor:&str)->bool {self.admit(event,writer,actor,true)}
    /// Test-only barrier: wait until the worker has handled `count` loop iterations (a record, a
    /// maintenance tick, or a failure that disabled the recorder).
    #[cfg(test)] pub(crate) fn wait_handled(&self,count:u64) {let (lock,cv)=&self.inner.handled;let mut n=lock.lock().unwrap();while *n<count {n=cv.wait(n).unwrap();}}
    /// Test-only barrier: wait until the worker has disabled the recorder (the flag is published
    /// before the worker signals, so checking it under the barrier lock cannot miss the wakeup).
    #[cfg(test)] pub(crate) fn wait_disabled(&self) {let (lock,cv)=&self.inner.handled;let mut n=lock.lock().unwrap();while !self.inner.disabled.load(Ordering::Acquire) {n=cv.wait(n).unwrap();}}
    fn admit(&self,mut event:Event,writer:&str,actor:&str,wait:bool)->bool {
        let i=&self.inner;let seq=next_sequence(&i.seq);
        if event.source==Source::Core {event.source_seq=next_sequence(&i.source_seq);}
        if i.disabled.load(Ordering::Relaxed)||i.closed.load(Ordering::Relaxed) {self.discard();return false;}
        let record=Record::new(event,i.epoch,seq,now_ms(),writer,actor);let bytes=record.encoded_bound();
        if bytes>MAX_LINE_BYTES||record.writer.is_none() {self.discard();return false;}
        let mut queue=if wait {i.queue.lock().unwrap_or_else(|e|e.into_inner())} else {let Ok(queue)=i.queue.try_lock() else {self.discard();return false;};queue};
        // Failure publishes while owning this same lock. An offer that raced the precheck is
        // either included in that failure's pending count or refused here, never orphaned.
        if i.disabled.load(Ordering::Acquire)||i.closed.load(Ordering::Acquire) {self.discard();return false;}
        let cap=if event.source==Source::Core&&event.kind.reserved() {QUEUE_CAP}else {QUEUE_CAP-RESERVED};
        if queue.records.len()>=cap {self.discard();return false;}
        let now=Instant::now();
        // Initial burst 128, refill 100/s; bytes charged conservatively at encoded upper bound.
        let elapsed=now.saturating_duration_since(queue.records_rate.last).as_secs_f64();
        queue.records_rate.tokens=(queue.records_rate.tokens+elapsed*100.0).min(128.0);queue.records_rate.last=now;
        let elapsed=now.saturating_duration_since(queue.bytes_rate.last).as_secs_f64();
        queue.bytes_rate.tokens=(queue.bytes_rate.tokens+elapsed*200.0*1024.0).min((256*1024) as f64);queue.bytes_rate.last=now;
        if queue.records_rate.tokens<1.0||queue.bytes_rate.tokens<(bytes as f64) {increment(&i.suppressed,1);return false;}
        queue.records_rate.tokens-=1.0;queue.bytes_rate.tokens-=bytes as f64;
        queue.records.push_back(record);i.queued.store(queue.records.len() as u64,Ordering::Relaxed);drop(queue);i.wake.notify_one();true
    }
    #[cfg(test)] pub(crate) fn test_paused_disk(root:&Path,epoch:&str,start:std::sync::mpsc::Receiver<()>,written:std::sync::mpsc::Sender<Value>)->Self {
        let root=root.to_path_buf();
        Self::spawn(epoch,true,move || {
            start.recv().map_err(|_|io::Error::other("fixture cancelled"))?;
            let mut disk=Disk::open(&root,FILE_BYTES,now_ms())?;
            Ok(Box::new(move |bytes:&[u8]| {
                if bytes.is_empty(){return disk.maintain_if_due(now_ms());}
                let record:Value=serde_json::from_slice(bytes)?;
                disk.append(bytes,record["received_unix_ms"].as_u64().unwrap())?;
                let _=written.send(record);Ok(())
            }) as Writer)
        })
    }
    #[cfg(test)] pub(crate) fn test_writer(epoch:&str,write:impl FnMut(&[u8])->io::Result<()>+Send+'static)->Self {Self::spawn(epoch,true,move ||Ok(Box::new(write)))}
    #[cfg(test)] pub(crate) fn test_paused_writer(epoch:&str,start:std::sync::mpsc::Receiver<()>,write:impl FnMut(&[u8])->io::Result<()>+Send+'static)->Self {
        Self::spawn(epoch,true,move || {start.recv().map_err(|_|io::Error::other("fixture cancelled"))?;Ok(Box::new(write))})
    }
}
type Writer=Box<dyn FnMut(&[u8])->io::Result<()>+Send>;
fn disable(inner:&Inner,inflight:bool) {
    let mut queue=inner.queue.lock().unwrap_or_else(|e|e.into_inner());
    let lost=(queue.records.len() as u64).saturating_add(u64::from(inflight));
    queue.records.clear();inner.queued.store(0,Ordering::Relaxed);increment(&inner.dropped,lost);
    inner.disabled.store(true,Ordering::Release); // Publish only after every accepted record is accounted.
}
fn run(inner:Arc<Inner>,init:impl FnOnce()->io::Result<Writer>,idle:Duration) {
    let Ok(mut write)=init() else {disable(&inner,false);handled(&inner);return;};
    let mut reported=(0u64,0u64);
    loop {
        let record={
            let mut q=inner.queue.lock().unwrap_or_else(|e|e.into_inner());
            if q.records.is_empty()&&!inner.closed.load(Ordering::Acquire) {q=inner.wake.wait_timeout(q,idle).unwrap_or_else(|e|e.into_inner()).0;}
            if inner.closed.load(Ordering::Acquire) {return;}
            let r=q.records.pop_front();inner.queued.store(q.records.len() as u64,Ordering::Relaxed);r
        };
        let result=if let Some(record)=record {match record.line() {Ok(bytes)=>write(&bytes),Err(_)=>{increment(&inner.dropped,1);Ok(())}}}else {write(&[])};
        if result.is_err() {disable(&inner,record.is_some());handled(&inner);return;}
        let totals=(inner.dropped.load(Ordering::Relaxed),inner.suppressed.load(Ordering::Relaxed));
        if totals!=reported {
            let mut e=Event::new(Kind::RecorderLoss);e.dropped=Some(totals.0.saturating_sub(reported.0));e.suppressed=Some(totals.1.saturating_sub(reported.1));
            // Loss summaries use the same bounded/rate-limited admission, never a second spool.
            let log=Recorder {inner:inner.clone(),_lifetime:Arc::new(Lifetime(Weak::new()))};
            if log.offer(e,"core","system") {reported=totals;}
        }
        handled(&inner);
    }
}
#[cfg(test)] fn handled(inner:&Inner) {let mut n=inner.handled.0.lock().unwrap();*n+=1;inner.handled.1.notify_all();}
#[cfg(not(test))] fn handled(_:&Inner) {}

/// One worker owns all file handles. Close before rename (including Windows); never rotate serve.log.
#[cfg(test)] use std::path::PathBuf;
struct Disk {directory:crate::diagnostic_files::Directory,#[cfg(test)] root:PathBuf,cap:u64,_lock:File,oldest:[Option<u64>;GENERATIONS],last_maintenance:Instant}
const FILE_NAMES:[&str;5]=[".events.lock","events.jsonl","events.jsonl.1","events.jsonl.2","events.jsonl.3"];
impl Disk {
    #[cfg(test)] fn path(&self,n:usize)->PathBuf {self.root.join(if n==0 {"events.jsonl".into()}else {format!("events.jsonl.{n}")})}
    fn open(root:&Path,cap:u64,now:u64)->io::Result<Self> {
        let directory=crate::diagnostic_files::Directory::new(root,&FILE_NAMES)?;
        let lock=directory.open_file(".events.lock",true,false)?;lock.try_lock().map_err(|_|io::Error::other("recorder root already owned"))?;
        let mut disk=Self {directory,#[cfg(test)] root:root.into(),cap,_lock:lock,oldest:[None;GENERATIONS],last_maintenance:Instant::now()};
        for n in 0..GENERATIONS {
            let name=FILE_NAMES[n+1];
            let existing=match disk.directory.open_file(name,false,false){Ok(file)=>file,Err(e) if e.kind()==io::ErrorKind::NotFound=>continue,Err(e)=>return Err(e)};
            drop(existing);
            // Apply the helper's tightening-only legacy policy to every retained generation,
            // not just the active file or an oversized backup. Existing Windows ACLs stay unchanged.
            let mut file=disk.directory.open_file(name,true,false)?;
            if file.metadata()?.len()>cap {file.set_len(cap)?;}
            let mut reader=std::io::BufReader::new((&mut file).take(MAX_LINE_BYTES as u64));let mut first=Vec::new();reader.read_until(b'\n',&mut first)?;
            disk.oldest[n]=serde_json::from_slice::<Value>(&first).ok().and_then(|v|v["received_unix_ms"].as_u64());
            // Unknown/crash/legacy bytes cannot establish retention; discard rather than append onto a partial line.
            if disk.oldest[n].is_none() {drop(reader);drop(file);disk.directory.remove_file(name)?;}
        }
        // An incomplete active tail is not joined with a new JSON object.
        match disk.directory.open_file("events.jsonl",false,false) {
            Ok(mut file)=>{let len=file.metadata()?.len();if len>0 {file.seek(io::SeekFrom::End(-1))?;let mut last=[0];file.read_exact(&mut last)?;if last[0]!=b'\n' {drop(file);disk.rotate()?;}}},
            Err(e) if e.kind()==io::ErrorKind::NotFound=>{},Err(e)=>return Err(e),
        }
        disk.maintain(now)?;Ok(disk)
    }
    fn rotate(&mut self)->io::Result<()> {
        self.directory.validate()?;
        remove_entry(&self.directory,FILE_NAMES[GENERATIONS])?;
        for n in (1..GENERATIONS).rev() {match self.directory.rename_file(FILE_NAMES[n],FILE_NAMES[n+1]){Ok(())=>{},Err(e) if e.kind()==io::ErrorKind::NotFound=>{},Err(e)=>return Err(e)}self.oldest[n]=self.oldest[n-1];}
        self.oldest[0]=None;Ok(())
    }
    fn append(&mut self,bytes:&[u8],received:u64)->io::Result<()> {
        if bytes.len()>MAX_LINE_BYTES||bytes.len() as u64>self.cap {return Err(io::Error::other("oversize diagnostic record"));}
        self.directory.validate()?;
        let len=match self.directory.open_file("events.jsonl",false,false){Ok(file)=>file.metadata()?.len(),Err(e) if e.kind()==io::ErrorKind::NotFound=>0,Err(e)=>return Err(e)};
        if len.saturating_add(bytes.len() as u64)>self.cap {self.rotate()?;}
        let mut file=self.directory.open_file("events.jsonl",true,false)?;file.seek(io::SeekFrom::End(0))?;file.write_all(bytes)?;
        self.oldest[0].get_or_insert(received);Ok(())
    }
    fn maintain_if_due(&mut self,now:u64)->io::Result<()> {if self.last_maintenance.elapsed()>=MAINTENANCE {self.maintain(now)?;}Ok(())}
    fn maintain(&mut self,now:u64)->io::Result<()> {
        self.directory.validate()?;
        for n in 0..GENERATIONS {if self.oldest[n].is_some_and(|oldest|now.saturating_sub(oldest)>RETENTION_MS) {remove_entry(&self.directory,FILE_NAMES[n+1])?;self.oldest[n]=None;}}
        self.last_maintenance=Instant::now();Ok(())
    }
}
fn remove_entry(directory:&crate::diagnostic_files::Directory,name:&str)->io::Result<()> {match directory.remove_file(name){Err(e) if e.kind()==io::ErrorKind::NotFound=>Ok(()),r=>r}}

#[path="log_client.rs"]
pub mod client;

#[cfg(test)]
#[path="event_log_tests.rs"]
mod tests;
#[cfg(test)]
#[path="event_log_failure_tests.rs"]
mod failure_tests;
#[cfg(test)]
#[path="event_log_storage_tests.rs"]
mod storage_tests;
#[cfg(test)]
#[path="event_log_core_tests.rs"]
mod core_tests;
#[cfg(test)]
#[path="../tests/flight_recorder/worker.rs"]
mod integrated_worker_tests;
