//! Pi policy for adapter-owned UNSENT requests. Native/WRITING work is never revoked.
use std::{fs::{File,OpenOptions},io::{Read,Seek,SeekFrom},sync::{Arc,Mutex}};
use serde_json::Value;
use sha2::{Digest,Sha256};
use vqro::native_process::{Error,Event,WriteGuard,WriteToken};
#[derive(Clone,Debug,PartialEq,Eq)]
struct Binding{id:String,file:Option<String>}
#[derive(Clone,Debug,PartialEq,Eq)]
enum Sample{Missing,Bytes{size:u64,digest:String}}
#[derive(Clone)]
struct Report{binding:Binding,state:String,sample:Option<Sample>}
#[derive(Default)]
struct State{binding:Option<Binding>,report:Option<Report>,sample:Option<Sample>,seen:bool,ready:bool,validated:bool,latched:bool,adapter_reason:Option<&'static str>,revision:u64,tokens:Vec<WriteToken>,waiting:std::collections::VecDeque<u64>,next_order:u64}
type Sampler=Arc<dyn Fn(&Binding)->Option<Sample>+Send+Sync>;
pub(super) struct Guard{required:bool,state:Mutex<State>,sampler:Sampler,flights:Arc<tokio::sync::Semaphore>,changed:tokio::sync::Notify}
fn error(kind:&'static str,message:&str)->Error{Error{kind,message:message.into(),may_have_acted:false}}
fn starting()->Error{error("starting","Not sent: Pi was still starting. Send again.")}
fn checking()->Error{error("busy","Not sent: checking… — next: try again when checking finishes")}
const FENCED:&str="Not sent: the saved conversation changed — next: restart safely; the conversation is kept";
/// Adapter-owned pre-admission only: no shared writer slot or background task.
/// Drop removes the FIFO entry, cancels its UNSENT token and wakes later waiters.
pub(super) struct Prepared{write:Option<WriteGuard>,owner:Arc<Guard>,order:u64,expected:Option<Binding>,until:tokio::time::Instant}
impl std::ops::Deref for Prepared{type Target=WriteGuard;fn deref(&self)->&WriteGuard{self.write.as_ref().unwrap()}}
impl Prepared{
    pub async fn ready(&self,deadline:tokio::time::Instant)->Result<(),Error>{
        let deadline=deadline.min(self.until);
        loop{
            let changed=self.owner.changed.notified();tokio::pin!(changed);changed.as_mut().enable();
            {
                let state=self.owner.state.lock().unwrap();
                if state.latched{return Err(error("conflict",FENCED));}
                if self.expected!=state.binding{return Err(error("conflict","native binding changed before admission"));}
                if !self.token.pending(){return Err(error("cancelled","native request cancelled before admission"));}
                if state.waiting.front()==Some(&self.order) && (state.ready || !self.owner.required && !state.seen){return Ok(());}
            }
            if tokio::time::timeout_at(deadline,changed).await.is_err(){
                return Err(if self.owner.state.lock().unwrap().validated{checking()}else{starting()});
            }
        }
    }
    pub fn submit<T>(mut self,action:impl FnOnce(WriteGuard)->Result<T,Error>)->Result<T,Error>{
        let write=self.write.take().unwrap();let token=write.token.clone();
        // Keep FIFO ownership THROUGH the synchronous bounded shared admission.
        let result=action(write);if result.is_err(){token.cancel_before_write();}result
    }
}
impl Drop for Prepared{
    fn drop(&mut self){
        if let Some(write)=&self.write{write.token.cancel_before_write();}
        let mut state=self.owner.state.lock().unwrap();state.waiting.retain(|order|*order!=self.order);state.tokens.retain(WriteToken::pending);
        drop(state);self.owner.changed.notify_waiters();
    }
}
fn text(value:&Value,limit:usize)->Option<String>{value.as_str().filter(|s|!s.is_empty() && s.len()<=limit).map(str::to_owned)}
fn safe(command:&str,args:&Value)->bool{
    matches!(command,"get_state"|"get_commands"|"get_available_models"|"get_available_thinking_levels"|"get_session_stats"|"abort")
        || command=="prompt" && args["message"].as_str().is_some_and(|message|
            message.starts_with("/vqro-restart-quiesce ") || message.starts_with("/vqro-account-quiesce ")
            || message=="/vqro-saved-session-check-v1")
}
fn revoke(state:&mut State){
    // Revoke each token before exposing the latch/binding change. The writer's
    // same QUEUED->WRITING CAS decides which side won; writing work stays unknown.
    for token in &state.tokens{token.cancel_before_write();}
    state.tokens.retain(WriteToken::pending);
}
impl Guard{
    pub fn new(required:bool)->Arc<Self>{Arc::new(Self{required,state:Mutex::new(State::default()),sampler:Arc::new(sample_file),flights:Arc::new(tokio::sync::Semaphore::new(1)),changed:tokio::sync::Notify::new()})}
    pub fn fact(&self)->Option<Value>{
        let state=self.state.lock().unwrap();if state.latched{return None;}let reason=state.adapter_reason?;let binding=state.binding.as_ref()?;
        Some(serde_json::json!({"v":1,"source":"adapter.saved_session_guard","session":binding.id,"file":binding.file,
            "state":"pending","reason":reason,"queued_before_change":null,"pending_at_observation":null}))
    }
    fn unavailable(&self,reason:&'static str)->Error{
        let mut state=self.state.lock().unwrap();
        if !state.latched{state.adapter_reason=Some(reason);} // Never replace a positive native fence.
        // A failed/occupied sampler proves nothing changed. Keep its IO permit,
        // refuse this unwritten request, and let an explicit new send revalidate.
        checking()
    }
    pub fn observe(&self,event:&Event){
        let Event::Record(record)=event else{return;};
        let mut state=self.state.lock().unwrap();
        if record["type"]=="response" && record["command"]=="get_state" && record["success"]==true{
            let binding=text(&record["data"]["sessionId"],256).and_then(|id|{
                let file=if record["data"]["sessionFile"].is_null(){None}else{Some(text(&record["data"]["sessionFile"],4096)?)};
                Some(Binding{id,file})
            });
            if binding!=state.binding{revoke(&mut state);state.binding=binding;state.sample=None;state.ready=false;state.validated=false;state.revision=state.revision.wrapping_add(1);}
        }else if record["type"]=="extension_ui_request" && record["method"]=="setStatus" && record["statusKey"]=="vqro.saved-session.v1"{
            let Some(raw)=record["statusText"].as_str().filter(|raw|raw.len()<=8192)else{return;};
            let Ok(value)=serde_json::from_str::<Value>(raw)else{return;};
            if value["v"]!=1{return;}
            let Some(id)=text(&value["session"],256)else{return;};
            let binding=Binding{id,file:text(&value["file"],4096)};
            let sample=if value["saved_sample"]["missing"]==true{Some(Sample::Missing)}else{
                value["saved_sample"]["bytes"].as_u64().zip(value["saved_sample"]["digest"].as_str()
                    .filter(|s|s.len()==64 && s.bytes().all(|b|b.is_ascii_hexdigit())))
                    .map(|(size,digest)|Sample::Bytes{size,digest:digest.to_owned()})};
            state.report=Some(Report{binding,state:value["state"].as_str().unwrap_or("unconfirmed").into(),sample});
        }
        let Some(report)=state.report.clone().filter(|r|Some(&r.binding)==state.binding.as_ref())else{self.changed.notify_waiters();return;};
        state.seen=true;
        if report.state!="current" && report.state!="pending"{
            revoke(&mut state);state.latched=true;state.adapter_reason=None;state.revision=state.revision.wrapping_add(1);
        }else if !state.latched && report.state=="current"{
            state.ready=true;state.validated=true;
            if self.flights.available_permits()>0{state.adapter_reason=None;}
            if state.sample!=report.sample{state.sample=report.sample;state.revision=state.revision.wrapping_add(1);}
        }else if report.state=="pending" && state.ready{
            // A previous current report cannot authorize input while unproven.
            state.ready=false;state.revision=state.revision.wrapping_add(1);
        }
        self.changed.notify_waiters();
    }
    pub fn prepare(self:&Arc<Self>,command:&str,args:&Value)->Result<Option<Prepared>,Error>{
        if safe(command,args){return Ok(None);}
        let mut state=self.state.lock().unwrap();
        if state.latched{return Err(error("conflict",FENCED));}
        state.tokens.retain(WriteToken::pending);
        if state.tokens.len()>=32{return Err(error("overloaded","Not sent: Pi has too many waiting sends. Try again."));}
        let order=state.next_order;state.next_order=order.checked_add(1).ok_or_else(||error("overloaded","native admission sequence exhausted; nothing written"))?;
        state.waiting.push_back(order);
        let token=WriteToken::new();state.tokens.push(token.clone());
        let binding=state.binding.clone();let expected=binding.clone();let guard=self.clone();
        // Ordinary native inputs have their own final public input hook. Slash
        // commands/setters/session/compact bypass it and need the fresh file cut.
        let input=matches!(command,"steer"|"follow_up") || command=="prompt" && args["message"].as_str().is_some_and(|text|!text.starts_with('/'));
        let write=WriteGuard{token,check:Arc::new(move||{
            let guard=guard.clone();let binding=binding.clone();Box::pin(async move{guard.check(binding,!input).await})
        })};
        Ok(Some(Prepared{write:Some(write),owner:self.clone(),order,expected,until:tokio::time::Instant::now()+std::time::Duration::from_secs(1)}))
    }
    async fn check(&self,expected:Option<Binding>,fresh:bool)->Result<(),Error>{
        // The next writer request includes ordinary inputs: their native hook
        // does not authorize bypassing an adapter read left behind by a deadline.
        if self.flights.available_permits()==0{return Err(self.unavailable("saved_read_in_flight"));}
        let (binding,sample,revision)={
            let state=self.state.lock().unwrap();
            if state.latched{return Err(error("conflict",FENCED));}
            if !self.required && !state.seen{return Ok(());} // No feature claimed for an old/unmanaged integration.
            if expected!=state.binding{return Err(error("conflict","native binding changed before write"));}
            if !state.ready{return Err(if state.validated{checking()}else{starting()});} // Never wait inside the sole writer.
            let binding=state.binding.clone().ok_or_else(||error("unavailable","native session identity not yet observed"))?;
            if self.required && !state.seen{return Err(error("unavailable","managed native saved-session guard is not yet observed; nothing written"));}
            if binding.file.is_none(){return Ok(());}
            if !fresh && state.seen{return Ok(());}
            let sample=state.sample.clone().ok_or_else(||error("unavailable","native saved-session validation is not ready; nothing written"))?;
            (binding,sample,state.revision)
        };
        let permit=self.flights.clone().try_acquire_owned().map_err(|_|self.unavailable("saved_read_in_flight"))?;
        let selected=binding.clone();let sampler=self.sampler.clone();
        let size=match &sample{Sample::Bytes{size,..}=>*size,Sample::Missing=>0};
        let budget=750+size.div_ceil(1024*1024).saturating_mul(50).min(7250);
        let observed=tokio::time::timeout(std::time::Duration::from_millis(budget),tokio::task::spawn_blocking(move||{
            // The IO owns its permit. Dropping/timing out the awaiting request does
            // NOT release this flight while a filesystem operation is still blocked.
            let _permit=permit;sampler(&selected)
        })).await.ok().and_then(Result::ok).flatten().ok_or_else(||self.unavailable("saved_read_unavailable"))?;
        let mut state=self.state.lock().unwrap();
        if state.latched{return Err(error("conflict",FENCED));}
        if state.revision!=revision || state.binding.as_ref()!=Some(&binding) || observed!=sample{
            return Err(error("busy","saved file changed since native validation; nothing written"));
        }
        state.adapter_reason=None;
        Ok(())
    }
}
fn sample_file(binding:&Binding)->Option<Sample>{
    let path=binding.file.as_ref()?;
    let info=match std::fs::metadata(path){Ok(info)=>info,Err(e) if e.kind()==std::io::ErrorKind::NotFound=>return Some(Sample::Missing),_=>return None};
    if !info.is_file(){return None;}
    let mut options=OpenOptions::new();options.read(true);
    #[cfg(unix)]{use std::os::unix::fs::OpenOptionsExt;options.custom_flags(libc::O_NONBLOCK);}
    let mut file:File=options.open(path).ok()?;let before=file.metadata().ok()?;
    if !before.is_file() || before.len()!=info.len() || before.modified().ok()!=info.modified().ok(){return None;}
    let size=before.len();let mut header=Vec::new();(&mut file).take(4096).read_to_end(&mut header).ok()?;
    let meta:Value=serde_json::from_slice(header.split(|b|*b==b'\n').next()?).ok()?;
    if meta["type"]!="session" || meta["version"]!=3 || meta["id"]!=binding.id{return None;}
    let start=size.saturating_sub(512*1024);file.seek(SeekFrom::Start(start)).ok()?;
    let mut tail=Vec::new();(&mut file).take(size-start).read_to_end(&mut tail).ok()?;
    if tail.len() as u64!=size-start{return None;}
    let after=file.metadata().ok()?;let current=std::fs::metadata(path).ok()?;
    if after.len()!=size || current.len()!=size || after.modified().ok()!=before.modified().ok() || current.modified().ok()!=before.modified().ok(){return None;}
    let mut hash=Sha256::new();hash.update(format!("{size}\n"));hash.update(header);hash.update(tail);
    Some(Sample::Bytes{size,digest:format!("{:x}",hash.finalize())})
}

#[cfg(test)]mod tests{
    use super::*;use serde_json::json;
    fn fixture()->(tempfile::TempDir,Arc<Guard>,Binding){
        let root=tempfile::tempdir().unwrap();let path=root.path().join("saved.jsonl");
        let id="00000000-0000-4000-8000-000000000112";
        std::fs::write(&path,format!("{{\"type\":\"session\",\"version\":3,\"id\":\"{id}\"}}\n")).unwrap();
        let binding=Binding{id:id.into(),file:Some(path.to_string_lossy().into_owned())};
        let guard=Guard::new(true);
        guard.observe(&Event::Record(json!({"type":"response","command":"get_state","success":true,
            "data":{"sessionId":id,"sessionFile":binding.file}})));
        current(&guard,&binding);(root,guard,binding)
    }
    fn current(guard:&Guard,binding:&Binding){
        let Sample::Bytes{size,digest}=sample_file(binding).unwrap()else{panic!("synthetic file missing")};
        status(guard,binding,"current",json!({"bytes":size,"digest":digest}));
    }
    fn status(guard:&Guard,binding:&Binding,state:&str,sample:Value){
        guard.observe(&Event::Record(json!({"type":"extension_ui_request","method":"setStatus","statusKey":"vqro.saved-session.v1",
            "statusText":json!({"v":1,"session":binding.id,"file":binding.file,"state":state,"saved_sample":sample}).to_string()})));
    }
    #[tokio::test]async fn delayed_noninput_mutations_and_slash_commands_recheck_the_latch(){
        for (command,args) in [("set_model",json!({})),("set_thinking_level",json!({})),("new_session",json!({})),
            ("compact",json!({})),("prompt",json!({"message":"/extension-command"}))]{
            let (_root,guard,binding)=fixture();let pending=guard.prepare(command,&args).unwrap().unwrap();
            assert!((pending.check)().await.is_ok());
            status(&guard,&binding,"stale",Value::Null);
            assert!(!pending.token.pending());
            let error=(pending.check)().await.unwrap_err();assert!(!error.may_have_acted);assert_eq!(error.kind,"conflict");
        }
    }
    #[tokio::test]async fn changed_file_is_rejected_even_before_periodic_native_notice(){
        use std::io::Write;
        let (_root,guard,binding)=fixture();let request=guard.prepare("compact",&json!({})).unwrap().unwrap();
        let mut file=OpenOptions::new().append(true).open(binding.file.as_ref().unwrap()).unwrap();
        file.write_all(b"{\"type\":\"custom_message\",\"id\":\"foreign\",\"parentId\":null}\n").unwrap();
        let before=std::fs::read(binding.file.as_ref().unwrap()).unwrap();
        let error=(request.check)().await.unwrap_err();assert_eq!(error.kind,"busy");assert!(!error.may_have_acted);
        assert_eq!(std::fs::read(binding.file.as_ref().unwrap()).unwrap(),before);
        current(&guard,&binding); // Native validation, not this adapter's read, supplies a new baseline.
        assert!((request.check)().await.is_ok());
    }
    #[tokio::test]async fn first_ordinary_send_waits_for_positive_status_not_just_rpc_metadata(){
        let guard=Guard::new(true);let binding=Binding{id:"starting-session".into(),file:None};
        guard.observe(&Event::Record(json!({"type":"response","command":"get_state","success":true,"data":{"sessionId":binding.id}})));
        let request=guard.prepare("prompt",&json!({"message":"first ordinary message"})).unwrap().unwrap();
        let mut check=Box::pin(request.ready(tokio::time::Instant::now()+std::time::Duration::from_secs(2)));
        let poll=std::future::poll_fn(|cx|std::task::Poll::Ready(check.as_mut().poll(cx))).await;
        assert!(poll.is_pending(),"RPC metadata alone cannot reject or admit a legitimate warm-up send");
        status(&guard,&binding,"pending",Value::Null);
        let poll=std::future::poll_fn(|cx|std::task::Poll::Ready(check.as_mut().poll(cx))).await;
        assert!(poll.is_pending(),"pending status is not positive readiness");
        status(&guard,&binding,"current",Value::Null);
        assert!((check).await.is_ok());assert!(request.token.pending(),"validation cannot start native writing");
    }
    #[tokio::test]async fn binding_or_unconfirmed_notice_during_startup_cannot_admit_or_reset_the_fence(){
        for change in ["binding","unconfirmed"]{
            let guard=Guard::new(true);let binding=Binding{id:"starting-session".into(),file:None};
            guard.observe(&Event::Record(json!({"type":"response","command":"get_state","success":true,"data":{"sessionId":binding.id}})));
            let request=guard.prepare("prompt",&json!({"message":"one original input"})).unwrap().unwrap();let mut check=Box::pin(request.ready(tokio::time::Instant::now()+std::time::Duration::from_secs(2)));
            assert!(std::future::poll_fn(|cx|std::task::Poll::Ready(check.as_mut().poll(cx))).await.is_pending());
            if change=="binding"{guard.observe(&Event::Record(json!({"type":"response","command":"get_state","success":true,"data":{"sessionId":"different-session"}})));}
            else{status(&guard,&binding,"unconfirmed",Value::Null);}
            assert_eq!(tokio::time::timeout(std::time::Duration::from_millis(200),check).await.unwrap().unwrap_err().kind,"conflict");
            assert!(!request.token.pending(),"the queued write was revoked, not started");
            status(&guard,&binding,"current",Value::Null);
            if change=="unconfirmed"{assert!(guard.state.lock().unwrap().latched,"late readiness cannot clear a real fence");}
        }
    }
    #[tokio::test]async fn unavailable_initial_status_has_bounded_plain_retryable_no_write_reason(){
        let guard=Guard::new(true);let binding=Binding{id:"unsupported-session".into(),file:None};
        guard.observe(&Event::Record(json!({"type":"response","command":"get_state","success":true,"data":{"sessionId":binding.id}})));
        let request=guard.prepare("prompt",&json!({"message":"first ordinary message"})).unwrap().unwrap();
        let error=tokio::time::timeout(std::time::Duration::from_secs(2),request.ready(tokio::time::Instant::now()+std::time::Duration::from_secs(2))).await.unwrap().unwrap_err();
        assert_eq!(error.kind,"starting");assert_eq!(error.message,"Not sent: Pi was still starting. Send again.");assert!(!error.may_have_acted);
        assert!(guard.prepare("get_state",&json!({})).unwrap().is_none());assert!(guard.prepare("abort",&json!({})).unwrap().is_none());
        assert!(!guard.state.lock().unwrap().latched,"missing readiness is not a fabricated saved-file-change latch");
    }
    #[tokio::test]async fn managed_mutation_requires_positive_native_guard_even_without_a_saved_path(){
        let guard=Guard::new(true);
        guard.observe(&Event::Record(json!({"type":"response","command":"get_state","success":true,"data":{"sessionId":"memory-session"}})));
        let request=guard.prepare("set_model",&json!({})).unwrap().unwrap();
        assert_eq!((request.check)().await.unwrap_err().kind,"starting");
        let binding=Binding{id:"memory-session".into(),file:None};
        status(&guard,&binding,"current",Value::Null);
        assert!((request.check)().await.is_ok(),"positive native no-saved-file observation, not argv inference");
    }
    #[tokio::test]async fn pending_after_current_holds_admission_until_fresh_positive_status(){
        let (_root,guard,binding)=fixture();
        status(&guard,&binding,"pending",Value::Null);
        let request=guard.prepare("prompt",&json!({"message":"not yet observed"})).unwrap().unwrap();
        assert_eq!((request.check)().await.unwrap_err().kind,"busy");
        assert!(!guard.state.lock().unwrap().latched);
        current(&guard,&binding);
        assert!((request.check)().await.is_ok());
    }
    #[tokio::test]async fn unavailable_sample_is_retryable_without_opening_unproven_admission(){
        let (_root,mut guard,_binding)=fixture();
        let failed=Arc::new(std::sync::atomic::AtomicBool::new(true));let selected=failed.clone();
        Arc::get_mut(&mut guard).unwrap().sampler=Arc::new(move|binding|{
            if selected.load(std::sync::atomic::Ordering::SeqCst){None}else{sample_file(binding)}
        });
        let request=guard.prepare("compact",&json!({})).unwrap().unwrap();
        let error=(request.check)().await.unwrap_err();assert!(!error.may_have_acted);
        assert!(!guard.state.lock().unwrap().latched,"unavailable sample is not a positive change");
        assert_eq!(guard.fact().unwrap()["state"],"pending");
        failed.store(false,std::sync::atomic::Ordering::SeqCst);
        assert!((request.check)().await.is_ok());assert!(guard.fact().is_none());
    }
    #[tokio::test]async fn sampler_deadline_then_fast_observation_does_not_latch(){
        use std::sync::atomic::{AtomicUsize,Ordering};
        let (_root,mut guard,_binding)=fixture();
        let calls=Arc::new(AtomicUsize::new(0));let selected=calls.clone();
        Arc::get_mut(&mut guard).unwrap().sampler=Arc::new(move|binding|{
            if selected.fetch_add(1,Ordering::SeqCst)==0{std::thread::sleep(std::time::Duration::from_millis(900));}
            sample_file(binding)
        });
        let request=guard.prepare("compact",&json!({})).unwrap().unwrap();
        assert_eq!((request.check)().await.unwrap_err().kind,"busy");
        assert!(!guard.state.lock().unwrap().latched);assert_eq!(calls.load(Ordering::SeqCst),1);
        drop(request);
        let permit=tokio::time::timeout(std::time::Duration::from_secs(2),guard.flights.clone().acquire_owned()).await.unwrap().unwrap();drop(permit);
        let retry=guard.prepare("compact",&json!({})).unwrap().unwrap();
        assert!((retry.check)().await.is_ok());assert!(guard.fact().is_none());
    }
    #[tokio::test]async fn positive_fence_cannot_be_hidden_by_an_earlier_transient_sampler_fact(){
        let (_root,mut guard,binding)=fixture();
        Arc::get_mut(&mut guard).unwrap().sampler=Arc::new(|_|None);
        let request=guard.prepare("compact",&json!({})).unwrap().unwrap();
        assert!((request.check)().await.is_err());assert!(guard.fact().is_some());
        status(&guard,&binding,"stale",Value::Null);
        assert!(guard.fact().is_none(),"public native stale must win over adapter pending");
        assert!(!request.token.pending());assert!(guard.state.lock().unwrap().latched);
    }
    #[tokio::test]async fn cancelled_short_deadlines_cannot_accumulate_detached_sampler_flights(){
        use std::sync::{Condvar,atomic::{AtomicUsize,Ordering}};
        let (_root,mut guard,binding)=fixture();
        let blocked=Arc::new((Mutex::new(false),Condvar::new()));let release=blocked.clone();
        let calls=Arc::new(AtomicUsize::new(0));let started=calls.clone();
        let (entered,mut entries)=tokio::sync::mpsc::unbounded_channel();
        let (finished,mut finishes)=tokio::sync::mpsc::unbounded_channel();
        Arc::get_mut(&mut guard).unwrap().sampler=Arc::new(move|binding|{
            started.fetch_add(1,Ordering::SeqCst);entered.send(()).unwrap();
            let (lock,ready)=&*blocked;let mut released=lock.lock().unwrap();
            while !*released{released=ready.wait(released).unwrap();}drop(released);
            let result=sample_file(binding);finished.send(()).unwrap();result
        });
        let mut admitted=false;
        for command in ["compact","prompt","compact"]{
            let request=match guard.prepare(command,&json!({"message":"new ordinary input"})){Ok(Some(request))=>request,Err(error)=>{assert!(!error.may_have_acted);continue;},_=>panic!("mutation bypassed guard")};
            let mut check=(request.check)();
            tokio::select!{
                result=&mut check=>admitted|=result.is_ok(),
                value=entries.recv()=>{
                    assert!(value.is_some());
                    assert!(tokio::time::timeout(std::time::Duration::ZERO,check).await.is_err(),"outer native request deadline cancels the check, not its IO worker");
                }
            }
        }
        let count=calls.load(Ordering::SeqCst);
        let available=guard.flights.available_permits();let fact=guard.fact();
        // Reap every test worker even on the old unbounded implementation, before RED assertion.
        {let mut value=release.0.lock().unwrap();*value=true;release.1.notify_all();}
        for _ in 0..count{tokio::time::timeout(std::time::Duration::from_secs(2),finishes.recv()).await.unwrap().unwrap();}
        assert!(!admitted,"ordinary input also fails closed while a detached sampler is blocked");
        assert_eq!(count,1,"caller timeout must not release the actual blocking-read flight");
        assert_eq!(available,0,"cancelled caller must not free the blocked worker's permit");
        let fact=fact.expect("busy read is an adapter observation, not a native cache claim");
        assert_eq!(fact["source"],"adapter.saved_session_guard");assert_eq!(fact["state"],"pending");
        let permit=tokio::time::timeout(std::time::Duration::from_secs(2),guard.flights.clone().acquire_owned()).await.unwrap().unwrap();drop(permit);
        current(&guard,&binding);
        assert!(guard.fact().is_none(),"finishing IO plus a positive native current check clears only checking");
        let retry=guard.prepare("prompt",&json!({"message":"new input"})).unwrap().unwrap();
        assert!((retry.check)().await.is_ok(),"an explicit new send may proceed; no input was replayed");
        assert!(guard.prepare("get_state",&json!({})).unwrap().is_none());
    }
    #[test]fn read_controls_and_guarded_shutdown_remain_available_while_latched(){
        let (_root,guard,binding)=fixture();status(&guard,&binding,"unconfirmed",Value::Null);
        for command in ["get_state","get_session_stats","abort"]{assert!(guard.prepare(command,&json!({})).unwrap().is_none());}
        assert!(guard.prepare("prompt",&json!({"message":"/vqro-restart-quiesce {}"})).unwrap().is_none());
        assert!(guard.prepare("compact",&json!({})).is_err());
        assert!(guard.prepare("clear_queue",&json!({})).is_err());
    }
}
