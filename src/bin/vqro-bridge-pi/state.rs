//! Pi event normalization. ItemJournal owns published entities; one separately bounded native draft serves typed deltas.
use std::collections::{BTreeMap,BTreeSet,HashMap,VecDeque};
use std::sync::Arc;
use serde_json::{json,Map,Value};
use vqro::provider_client::items::{Coverage,ItemJournal,JournalConfig};
use vqro::provider_client::text_chunks::{self,Plan as TextPlan};
use super::admission::Signals;
use super::native::{Event,Exit};
#[path="content.rs"] mod content;
#[path="draft.rs"] mod draft;
#[path="custom_status.rs"] mod custom_status;
#[path="saved_session_facts.rs"] pub(super) mod saved_facts;

/// One serialized RPC command; native start/end witnesses do not complete its request ticket.
pub struct Pending {pub name:String,pub operation:String,pub epoch:String,pub phase:&'static str,pub settled:bool,pub reporting_expired:bool}

pub const ENTITY_BYTES:usize=60*1024; // Room for the whole snapshot/put envelope within64KiB.
pub const ENTITY_COUNT:usize=512;
const TOOL_INPUT_BYTES:usize=8*1024; // Preserve small native arguments even when a large result is omitted.
const OPEN_MESSAGES:usize=8; // concurrently open native messages tracked; Pi streams one at a time
pub const ENTITY_TOTAL:usize=512*1024;
// Optional, noninteractive native UI observations may use at most one eighth of the
// journal. They replace natural keys and may evict only each other, never conversation.
const PRIVATE_UI_COUNT:usize=ENTITY_COUNT/8;
const PRIVATE_UI_BYTES:usize=ENTITY_TOTAL/8;
fn project_content(content:&Value)->Value{
    if let Some(text)=content.as_str(){return json!([{"type":"text","text":text}]);}
    if let Some(blocks)=content.as_array(){return Value::Array(blocks.iter().map(|block|{
        let mut block=block.clone();
        if block["type"]=="thinking"{let text=block["thinking"].clone();block.as_object_mut().unwrap().remove("thinking");block["type"]=json!("thought");block["text"]=text;}
        if block["type"]=="image"{if let Some(mime)=block.get("mimeType").cloned(){block.as_object_mut().unwrap().remove("mimeType");block["mime"]=mime;}}
        block
    }).collect());}Value::Null
}
/// Pi `notify` (pi-coding-agent rpc-types.d.ts: `{method:"notify", message: string, notifyType?: "info"|"warning"|"error"}`)
/// as a standard `notice {text, severity?}`. Severity only when Pi gives a known one (`warning` → `warn`, as in agent-v0's
/// notice example); the native fields stay under `native`. No text, no notice: the row stays private `_ui` state.
fn notify_notice(row:&Value)->Option<Value>{
    if row["method"]!="notify" {return None;}
    let text=row["message"].as_str()?;
    let mut notice=json!({"text":text,"native":{"method":"notify"}});
    if let Some(kind)=row.get("notifyType"){notice["native"]["notifyType"]=kind.clone();}
    if let Some(severity)=match row["notifyType"].as_str(){Some("info")=>Some("info"),Some("warning")=>Some("warn"),Some("error")=>Some("error"),_=>None}{notice["severity"]=json!(severity);}
    Some(notice)
}
fn count(value:&Value)->Option<u64>{value.as_u64().filter(|n|*n<(1u64<<53))}
fn project_usage(data:&Value,metadata:&Value)->Option<Value>{
    let mut usage=json!({});
    if let Some(window)=count(&data["contextUsage"]["contextWindow"]).or_else(||count(&metadata["model"]["contextWindow"])).filter(|n|*n>0){
        usage["context"]=json!({"window":window});
        if let Some(used)=count(&data["contextUsage"]["tokens"]){usage["context"]["used"]=json!(used);}
    }
    if let (Some(input),Some(output))=(count(&data["tokens"]["input"]),count(&data["tokens"]["output"])){
        usage["tokens"]=json!({"input":input,"output":output});
        for (native,standard) in [("cacheRead","cache_read"),("cacheWrite","cache_write")]{if let Some(n)=count(&data["tokens"][native]){usage["tokens"][standard]=json!(n);}}
    }
    // Pi's aggregate is a bare number: neither currency nor reported/estimated basis survives aggregation.
    // Omit standard cost rather than invent its denomination or billing basis. No private cost-shaped mirror.
    if usage.as_object().unwrap().is_empty(){None}else{Some(usage)}
}
pub struct Agent {
    pub journal:ItemJournal,
    pub signals:Arc<Signals>,
    pub saved_session:Option<Value>,saved_report:Option<Value>,
    pub incomplete:BTreeSet<String>,
    pub receipts:BTreeMap<String,Value>,
    pub queue:Option<Value>,pub queue_version:u64,
    pub account:Option<Value>,pub account_model_provider:Option<String>,
    pub testing_plugin:Option<super::testing::Plugin>,
    pub tool_principal_env:bool,pub view:Option<String>,pub view_error:Option<String>,
    pub configuration:super::configuration::Configuration,pub commands:super::commands::Commands,
    pending_command:Option<Pending>,
    // A correlated origin is bound to the one message entity its user message_start created (origins.rs): a later
    // entity, even one created by a standalone native message_end, never inherits it.
    // agent-v0 7 availability: blocked only between Pi's own auto_retry_start and auto_retry_end (its native clear).
    availability:Option<Value>,
    pub origins:super::origins::Origins,start_origin:Option<super::origins::Entry>,current_origin:Option<(String,super::origins::Entry,Value)>,
    pub requests:super::requests::Requests,ui_cancels:Vec<(String,Value)>,ui_unconfirmed:BTreeSet<String>,pub ui_overflow:bool,
    receipt_order:VecDeque<String>,
    history:VecDeque<(String,String)>,
    private_ui:VecDeque<(String,usize)>, // bounded age/size index, never a second copy of native UI bodies
    tools:HashMap<String,String>,
    // Open message entities by native identity (role, creation timestamp), oldest first, bounded: a record for one
    // message never writes into another's entity, and an interleaved stray record does not lose an open message.
    open:Vec<(Value,Value,String)>,starting:bool,
    // Identity-free RPC deltas belong only to the current native start, never an older retained open row.
    // A core-link reconnect does not restart Pi: keep this draft until a native terminal/session boundary.
    current_assistant:Option<String>,native_draft:Option<(String,draft::Draft)>,ignored_message_updates:u64,
    // Some(false): observed terminal settlement; Some(true): its late-delta notice was already published.
    settled_deltas:Option<bool>,
    position:u64,serial:u64,epoch_number:u64,instance:String,boot:String,
    pub session:Option<Value>,pub session_pending:bool,pub run:Option<String>,pub completion:Option<Value>,
    // One observation at the existing native settlement seam; consumers never reconstruct idle from status.
    settled:Option<Value>,settled_seq:u64,
    reason:String,error:Option<String>,native_error:Option<Value>,exit:Option<Exit>,caps:Value,
    launch_cwd:Option<String>,usage:Option<Value>,usage_revision:u64,
    startup:super::startup::Startup,
    /// Whether Pi may run input expanders/transformers (extensions, prompt templates). Always true for a bridge launch:
    /// the argv (possibly through a wrapper) cannot prove what Pi itself parsed, so only `may` is reported; false is a
    /// test seam for a runtime fact the bridge cannot observe today.
    pub expanders_on:bool,
}
impl Agent {
    pub fn new(instance:String,signals:Arc<Signals>)->Self {
        let mut bytes=[0u8;16];getrandom::fill(&mut bytes).expect("fresh observation epoch");
        let boot=bytes.iter().map(|byte|format!("{byte:02x}")).collect::<String>();
        let mut journal=ItemJournal::new(format!("{boot}.e1"),JournalConfig {max_entities:ENTITY_COUNT,max_entity_bytes:ENTITY_TOTAL,snapshot_buffer_bytes:1024*1024,..Default::default()});
        journal.set_coverage(Coverage::Tail);
        let mut agent=Self {journal,signals,saved_session:None,saved_report:None,incomplete:BTreeSet::new(),receipts:BTreeMap::new(),queue:None,queue_version:0,account:None,account_model_provider:None,testing_plugin:None,tool_principal_env:false,view:None,view_error:None,configuration:Default::default(),commands:Default::default(),pending_command:None,availability:None,origins:Default::default(),start_origin:None,current_origin:None,requests:Default::default(),ui_cancels:Vec::new(),ui_unconfirmed:BTreeSet::new(),ui_overflow:false,receipt_order:VecDeque::new(),history:VecDeque::new(),private_ui:VecDeque::new(),tools:HashMap::new(),open:Vec::new(),starting:false,
            current_assistant:None,native_draft:None,ignored_message_updates:0,settled_deltas:None,position:0,serial:0,epoch_number:1,instance,boot,session:None,session_pending:false,run:None,completion:None,settled:None,settled_seq:0,reason:"unknown".into(),error:None,native_error:None,exit:None,caps:Value::Null,launch_cwd:None,startup:Default::default(),expanders_on:true,usage:None,usage_revision:0};
        agent.refresh();agent
    }
    pub fn with_cwd(instance:String,signals:Arc<Signals>,cwd:String)->Self{let mut agent=Self::new(instance,signals);agent.startup.cwd(&cwd);agent.publish_startup();if cwd.len()<=4096{agent.launch_cwd=Some(cwd);}else{agent.incomplete.insert("session.cwd".into());}agent}
    /// One bridge owns one native launch; reconnect/session changes retain this
    /// opaque boot identity, independently of the caller's provider instance.
    pub fn incarnation(&self)->&str{&self.boot}
    pub fn usage_revision(&self)->u64{self.usage_revision}
    fn invalidate_usage(&mut self){self.usage_revision=self.usage_revision.wrapping_add(1);self.usage=None;}
    pub fn usage_result(&mut self,epoch:&str,revision:u64,data:Option<&Value>){
        self.usage_result_with_clock(epoch,revision,data,vqro::store::now_ms);
    }
    /// Inject the adapter observation clock; never consulted for rejected or unavailable samples.
    pub fn usage_result_with_clock(&mut self,epoch:&str,revision:u64,data:Option<&Value>,clock:impl FnOnce()->u64){
        if self.epoch()!=epoch || self.usage_revision!=revision{return;}
        self.usage=None;self.incomplete.insert("usage".into());
        if self.configuration.pending || self.session_pending{return;}
        if let Some(data)=data.filter(|data|self.session.as_ref().is_some_and(|s|data["sessionId"].is_string() && s["id"]==data["sessionId"])){
            self.usage=project_usage(data,&self.signals.current().metadata);
            if let Some(usage)=self.usage.as_mut(){
                // Adapter observation time, not native token-generation time. Working/tool events never refresh it.
                usage["at_ms"]=json!(clock());
                usage["source"]=json!("pi.get_session_stats");
                self.incomplete.remove("usage");
            }
            self.incomplete.insert("usage.cost".into());
        }
    }
    fn next(&mut self,prefix:&str)->String {self.serial+=1;format!("{prefix}{}",self.serial)}
    pub fn epoch(&self)->&str {self.journal.epoch()}
    pub fn caps(&self)->&Value {&self.caps}
    pub fn state(&self)->&'static str {
        let current=self.signals.current();
        if self.exit.is_some() {"unknown"}
        else if self.requests.ids().iter().any(|id|self.journal.entity("request",id).is_some_and(|(_,value)|value["status"]=="pending")){"requires_action"}
        else if current.run_active || current.streaming==Some(true) || current.compacting==Some(true)
            || self.pending_command.as_ref().is_some_and(|p|p.epoch==self.epoch() && matches!(p.phase,"running"|"finishing")) {"running"}
        else if self.requests.has_unconfirmed() || !self.ui_unconfirmed.is_empty() || self.configuration.pending{"unknown"}
        else if current.idle() {"idle"} else {"unknown"}
    }
    fn declarations(&self)->Value {
        let current=self.signals.current();
        let images=!self.configuration.pending && current.metadata["model"]["input"].as_array().is_some_and(|types|types.iter().any(|v|v=="image"));
        let mut modes=json!({"start":{"busy":"reject","preflight":"serialized"},"admit":{}});
        for (mode,field,point) in [("boundary","steeringMode","after_tool_calls"),("settle","followUpMode","would_stop")] {
            if self.configuration.pending{continue;}
            if let Some(batch)=match current.metadata[field].as_str() {Some("one-at-a-time")=>Some("one"),Some("all")=>Some("all"),_=>None} {
                modes[mode]=json!({"point":point,"batch":batch,"batch_at":"consume","idle":"start"});
            }
        }
        let mut caps=json!({"agent":{"v":0,"modules":{"queue":{"v":0},"stop":{"v":0},"config":{"v":0},"sessions":{"v":0}}},"host":{"kind":"process","endpoints":"one"},
            "agent.send":{"modes":modes,"content":{"types":if images {vec!["text","image"]} else {vec!["text"]},"shape":"text_then_media","max_bytes":super::contract::input_bytes()},
                "literal":if self.expanders_on{"none"}else{"controlled_launch"},"origin":[{"as":"attributed_user","role":"user","frame":"sender_header"}],
                "correlation":"none","handled":"none","keys":null,"guards":{"session":"adapter","run":"none"},"receipts":{"retain":256}},
            "agent.interrupt":{"pending":"unknown","scope":"foreground","waits":"none"},"agent.receipt":{},
            "agent.respond":{"ack":"dispatched","methods":["choice","confirm","text"],"scopes":["operation"],"background_requests":false,"native_timeout":"unrepresentable_positive","max_pending":super::requests::MAX_PENDING,"request_bytes":super::requests::MAX_REQUEST_BYTES},
            "agent.configure":{},"agent.command":{},"agent.session":{"actions":["new"]},
            "agent.stop":{"covers":["foreground","queued"],"waits":"exit"},
            "agent.availability":{"reasons":["_retrying"]},"agent.settled":{"v":0},
            // Declaration only (slice 1): Pi lists these over RPC (get_commands) as loaded at launch.
            "agent.customize":{"skill":{"ops":["list"],"effective":"now"},"template":{"ops":["list"],"effective":"now"},"extension":{"ops":["list"],"effective":"now"}},
            "agent.queue":{"actions":["list","clear"],"ids":"none","removed":{"content":["text"],"media":"unknown"}},
            "items.stream":{"retain_bytes":131072,"entities":ENTITY_COUNT,"entity_bytes":ENTITY_TOTAL,"snapshot_buffer_bytes":1048576,"max_viewers":4}});
        if self.tool_principal_env{caps["agent"]["tool_principal"]=json!("env");}caps
    }
    pub fn provider_capabilities(&self)->Map<String,Value> {
        fn bound(value:Value)->Value {match value {
            Value::String(s)=>json!([s]),Value::Object(object)=>Value::Object(object.into_iter().filter(|(key,_)|key!="rev").map(|(key,value)|(key,bound(value))).collect()),
            Value::Array(values)=>Value::Array(values.into_iter().map(|v|if v.is_object(){bound(v)}else{v}).collect()),other=>other,
        }}
        let mut caps=self.declarations();caps["agent"]["tool_principal"]=json!("env");
        // Registration covers either consume-time batch setting and either native model input class.
        for (mode,point) in [("boundary","after_tool_calls"),("settle","would_stop")] {
            // idle: start, as the resource declares since #114 (an idle Pi starts a run for these modes).
            caps["agent.send"]["modes"][mode]=json!({"point":point,"batch":["one","all"],"batch_at":"consume","idle":"start"});
        }
        caps["agent.send"]["content"]["types"]=json!(["text","image"]);
        bound(caps).as_object().unwrap().clone()
    }
    pub fn facts(&self,provider:&str,cwd:&str)->Value {
        let phase=match self.state() {"running"=>Some("working"),"requires_action"=>Some("blocked"),"idle" if self.completion.as_ref().is_some_and(|c|c["reason"]=="error")=>Some("error"),"idle"=>Some("idle"),_=>None};
        let mut facts=json!({"ref":"agent","incarnation":self.incarnation(),"kind":"agent","state":if self.exit.is_some(){"finished"}else{"live"},"name":"Pi","cwd":cwd,"exit":self.exit.as_ref().map(|exit|json!({"code":exit.code,"success":exit.success})),
            "status":phase.map(|phase|json!({"state":phase,"app":"pi"})),
            "data":{"agent":{"v":0,"state":self.state(),"lifecycle":if self.exit.is_some(){"ended"}else{"live"},
                "availability":if self.exit.is_some(){None}else{self.availability.as_ref()},
                // agent-v0 7: extensions may transform input, but Pi's command inventory does not report hooks.
                // Keep the conservative "may" without guessing names; controlled launches without them use "none".
                "input_transform":if self.expanders_on{json!({"state":"may","names_complete":false})}else{json!({"state":"none"})},
                "host":{"id":format!("{}.child",self.boot),"provider":provider,"instance":self.instance,"incarnation":self.incarnation(),"kind":"process","owns_lifecycle":true},
                "session":if self.session_pending {None}else{self.session.as_ref()},
                "tool_principal":if self.tool_principal_env{std::env::var("VQRO_PRINCIPAL").ok()}else{None},"epoch":self.epoch(),"caps":self.caps,"completion":self.completion,"settled":self.settled,"queue":self.queue,"requests":self.request_summaries(),"background":null,
                "config":self.configuration.options(),"commands":self.commands.facts(),"usage":if self.session_pending || self.configuration.pending{None}else{self.usage.as_ref()},"incomplete":self.incomplete,
                "items":{"retain_bytes":131072,"entities":ENTITY_COUNT,"entity_bytes":ENTITY_TOTAL,"snapshot_buffer_bytes":1048576,"coverage":self.journal.coverage().as_str()}},"views":self.view.iter().collect::<Vec<_>>(),"view_error":self.view_error}});
        if self.ignored_message_updates>0 {
            facts["data"]["agent"]["diagnostics"]=json!({"ignored_message_updates":self.ignored_message_updates});
        }
        if let Some(fact)=&self.saved_session{facts["data"]["agent"]["native"]=json!({"saved_session":fact});}
        if let Some(account)=&self.account{facts["data"]["agent"]["account"]=account.clone();}
        if let Some(plugin)=&self.testing_plugin{facts["data"]["agent"]["testing_plugin"]=plugin.fact();}
        if self.commands.slash_names().is_none(){facts["data"]["agent"]["incomplete"].as_array_mut().unwrap().push(json!("commands"));}
        if self.configuration.incomplete {facts["data"]["agent"]["incomplete"].as_array_mut().unwrap().push(json!("config.models_or_levels"));}
        // Budget the complete publication, retaining the model's exact omission disclosure.
        super::configuration::fit_facts(&mut facts["data"],self.model_provider_binding());
        facts
    }
    /// The startup entity (agent-v0 4): one per epoch, updated in place as Pi's own reports arrive.
    pub fn publish_startup(&mut self){
        if let Some(plugin)=self.testing_plugin.as_ref(){
            if let Some(path)=plugin.path.to_str(){
                let description=plugin.loaded_path().map(|_|"vqro testing checks: adds vqro's setup-policy notes to Pi's instructions");
                self.startup.describe_extension(path,description);
            }
        }
        self.startup.fit(ENTITY_BYTES);let value=self.startup.value();self.store("startup","current",value,false);
    }
    pub fn startup_version(&mut self,output:&str){self.startup.version(output);self.publish_startup();}
    pub fn startup_failed(&mut self,fields:&[&str]){self.startup.failed(fields);self.publish_startup();}
    pub fn new_session_epoch(&mut self){
        self.invalidate_usage();self.pending_command=None;
        self.cancel_requests("epoch_changed");self.epoch_number+=1;self.journal.new_epoch(format!("{}.e{}",self.boot,self.epoch_number));self.journal.set_coverage(Coverage::Tail);self.history.clear();self.private_ui.clear();self.tools.clear();self.availability=None;self.open.clear();self.current_assistant=None;self.native_draft=None;self.settled_deltas=None;self.origins.reset();self.start_origin=None;self.current_origin=None;self.run=None;self.completion=None;self.settled=None;self.settled_seq=0;self.native_error=None;
        self.publish_startup(); // same process, same native reports: the new epoch carries them again
    }
    pub fn ensure_session_epoch(&mut self,prior:&str){if self.epoch()==prior{self.new_session_epoch();if let Some(session)=self.session.clone(){self.store("session","current",session,false);}self.refresh();}}
    pub fn model_provider_binding(&self)->Option<&str>{self.account_model_provider.as_deref().or_else(||self.account.as_ref().map(|_|""))}
    pub fn configuration_pending(&mut self,pending:bool){if pending{self.invalidate_usage();}self.configuration.pending=pending;if !pending{self.session_pending=false;}self.configuration.rebuild(&self.signals.current().metadata);self.refresh();}
    pub fn transcript(&self)->Value{
        let entities=self.history.iter().filter(|(kind,_)|matches!(kind.as_str(),"message"|"tool"|"notice")).filter_map(|(kind,id)|self.journal.entity(kind,id).map(|(_,value)|(kind.as_str(),value))).collect();
        super::panel::transcript(entities,self.incomplete.contains("items") || self.incomplete.contains("native"))
    }
    fn runtime_notice(&mut self,record:&Value){
        self.position+=1;let id=self.next("notice");let kind=record["type"].as_str().unwrap_or("native notice");
        let detail=record["errorMessage"].as_str().or_else(||record["finalError"].as_str()).unwrap_or("");
        let mut text=match kind{"auto_retry_start"=>"Native retry scheduled","auto_retry_end"=>"Native retry ended","auto_compaction_start"=>"Native compaction started","auto_compaction_end"=>"Native compaction ended",_=>"Native notice"}.to_string();
        if let Some(attempt)=record["attempt"].as_u64(){text+=&format!(" (attempt {attempt})");}if let Some(delay)=record["delayMs"].as_u64(){text+=&format!(" after {delay}ms");}
        if let Some(success)=record["success"].as_bool(){text+=if success{"; success"}else{"; failed"};}if !detail.is_empty(){text+=&format!(": {}",detail.chars().take(1024).collect::<String>());}
        self.store("message",&id,json!({"position":self.position,"role":"system","content":[{"type":"text","text":text}],"final":true,"native":{"type":kind,"attempt":record["attempt"],"delayMs":record["delayMs"],"success":record["success"]}}),true);
    }
    pub fn refresh(&mut self) {
        // A later get_state, view reload, epoch or a forged clear cannot release
        // the native process-lifetime fence. Old binding callbacks are not authority.
        if !saved_facts::fenced(self.saved_session.as_ref()) {
            if let Some(fact)=self.saved_report.as_ref().filter(|fact|saved_facts::matches(fact,&self.signals.current().metadata)){
                self.saved_session=Some(fact.clone());
            }
        }
        let mut caps=self.declarations();
        let rev=self.caps["rev"].as_u64().unwrap_or(0);
        let mut prior=self.caps.clone();if let Some(object)=prior.as_object_mut(){object.remove("rev");}
        caps["rev"]=json!(if prior==caps {rev}else{rev+1});self.caps=caps;
        let value=json!({"state":self.state(),"run":self.run,"completion":self.completion,"background":null,"_session_pending":self.session_pending});
        self.store("state","current",value,false);
    }
    pub fn receipt(&mut self,delivery:&str,mut value:Value) {
        // A late ACK may win the race with the provider-deadline dispatched reply; never downgrade it.
        if self.receipts.get(delivery).is_some_and(|old| !matches!(old["stage"].as_str(),Some("recorded"|"dispatched"))
            && matches!(value["stage"].as_str(),Some("recorded"|"dispatched"))) {return;}
        value["delivery"]=json!(delivery);
        // Native has at most32 unresolved calls. Keep those in addition to256 completed receipts.
        if !matches!(value["stage"].as_str(),Some("recorded"|"dispatched")) && !self.receipt_order.iter().any(|id|id==delivery) {self.receipt_order.push_back(delivery.into());}
        self.receipts.insert(delivery.into(),value.clone());
        while self.receipt_order.len()>256 {if let Some(old)=self.receipt_order.pop_front(){self.receipts.remove(&old);}}
        self.store("receipt",delivery,value,true);
    }
    pub fn request_summaries(&self)->Vec<Value>{
        self.requests.ids().iter().filter_map(|id|self.journal.entity("request",id).map(|(_,value)|value)).filter(|value|value["status"]=="pending").map(|value|{
            let mut summary=json!({"request":value["request"],"revision":value["revision"],"method":value["method"],"title":value["title"],"status":value["status"],"incomplete":value["incomplete"]});
            if let Some(choices)=value.get("choices"){summary["choices"]=choices.clone();}
            if vqro::limits::encoded_bytes(&value["params"])<=2048{summary["params"]=value["params"].clone();}else{summary["incomplete"]=json!(["params"]);}
            summary
        }).collect()
    }
    fn queue_ui_cancel(&mut self,id:String,native:Value){if self.ui_unconfirmed.len()>=16{self.ui_overflow=true;self.incomplete.insert("native_ui".into());return;}self.ui_unconfirmed.insert(id.clone());self.ui_cancels.push((id,native));}
    pub fn take_ui_cancels(&mut self)->Vec<(String,Value)>{std::mem::take(&mut self.ui_cancels)}
    fn make_prunable(&mut self,kind:&str,id:&str){if !self.history.iter().any(|(k,i)|k==kind && i==id){self.history.push_back((kind.into(),id.into()));}}
    pub fn answer_written(&mut self,id:&str,cancelled:bool){
        if let Some((_,value))=self.journal.entity("request",id){let mut value=value.clone();value["status"]=json!(if cancelled{"cancelled"}else{"answered"});value["native"]["response"]=json!("dispatched");value["native"]["waiting"]=json!("unknown");self.store("request",id,value,false);}
        self.refresh();
    }
    pub fn answer_fenced(&mut self,id:&str){
        self.requests.finish(id);self.ui_unconfirmed.remove(id);
        if let Some((_,value))=self.journal.entity("request",id){let mut value=value.clone();value["native"]["waiting"]=json!("not_waiting");self.store("request",id,value,false);self.make_prunable("request",id);}
        self.refresh();
    }
    pub fn cancel_requests(&mut self,reason:&str){
        for (id,native) in self.requests.cancel_all(){
            if let Some((_,value))=self.journal.entity("request",&id){let mut value=value.clone();value["status"]=json!("cancelled");value["native"]["reason"]=json!(reason);value["native"]["waiting"]=json!("unknown");self.store("request",&id,value,false);self.make_prunable("request",&id);}
            self.queue_ui_cancel(id,native);
        }
    }
    fn ui(&mut self,record:&Value){
        match self.requests.observe(record){
            super::requests::Incoming::Dialog {id,value,replaced}=>{
                if let Some(old)=replaced{if let Some((_,value))=self.journal.entity("request",&old){let mut value=value.clone();value["status"]=json!("expired");self.store("request",&old,value,false);self.make_prunable("request",&old);}}
                self.store("request",&id,value,false);
                if self.journal.entity("request",&id).is_none(){
                    if let Some(native)=self.requests.cancel_one(&id){self.queue_ui_cancel(id,native);}self.incomplete.insert("requests".into());
                }
            }
            super::requests::Incoming::Cancel {id,native,reason,replaced}=>{
                if let Some(old)=replaced{if let Some((_,value))=self.journal.entity("request",&old){let mut value=value.clone();value["status"]=json!("expired");self.store("request",&old,value,false);self.make_prunable("request",&old);}}
                self.store("request",&id,json!({"request":id,"revision":1,"method":"_unrepresentable","title":reason,"scope":{"operation":format!("ui-{id}")},"status":"cancelled","incomplete":true}),true);
                self.queue_ui_cancel(id,native);self.incomplete.insert("native_ui".into());
            }
            super::requests::Incoming::Notice {id,value}=>{
                // notify is human-facing text: a standard `notice` entity the Agents pane shows. The other
                // fire-and-forget methods (status, widget, title, editor text) stay private `_ui` state.
                let (kind,mut value)=match notify_notice(&value){Some(notice)=>("notice",notice),None=>("_ui",value)};
                self.position+=1;value["position"]=json!(self.position);
                if kind=="notice" && content::fit_text(&mut value,"Notice",ENTITY_BYTES){self.incomplete.insert("native_ui".into());}
                if vqro::limits::encoded_bytes(&value)>ENTITY_BYTES {self.incomplete.insert("native_ui".into());}
                else if kind=="_ui" {self.store_private_ui(&id,value);}
                else {self.store(kind,&id,value,true);}
            }
        }
    }
    pub fn invalidate_queue(&mut self) {self.queue=None;self.queue_version=self.queue_version.wrapping_add(1);}
    pub fn control_result(&mut self,id:&str,value:Value) {
        if value["native_success"].is_boolean(){if let Some(p)=self.pending_command.as_mut().filter(|p|p.operation==id){p.settled=true;p.phase="finishing";}}
        self.store("_control",id,value,true);
    }
    pub fn begin_command(&mut self,name:&str,operation:&str,epoch:&str){
        self.pending_command=Some(Pending{name:name.into(),operation:operation.into(),epoch:epoch.into(),phase:"dispatched",settled:false,reporting_expired:false});
        self.control_result(operation,json!({"command":name,"source_epoch":epoch,"phase":"dispatched"}));
    }
    pub fn finish_command(&mut self,operation:&str){
        if self.pending_command.as_ref().is_some_and(|p|p.operation==operation){self.pending_command=None;}
    }
    pub fn command_reporting_deadline(&mut self,name:&str,operation:&str,epoch:&str){
        // A reporting deadline neither cancels a started effect nor erases an actual reply.
        if self.journal.entity("_control",operation).is_some_and(|(_,v)|v["native_success"].is_boolean() || v["outcome"]=="rejected"){return;}
        if let Some(p)=self.pending_command.as_mut().filter(|p|p.operation==operation){p.reporting_expired=true;p.phase="unconfirmed";}
        self.control_result(operation,json!({"command":name,"source_epoch":epoch,"outcome":"unknown","reporting_deadline":true,
            "error":{"message":"No answer from Pi yet."}}));
    }
    fn lose_command(&mut self,message:&str){
        if let Some(p)=self.pending_command.take(){if !p.settled{
            self.control_result(&p.operation,json!({"command":p.name,"source_epoch":p.epoch,"outcome":"unknown","error":{"message":message}}));
        }}
    }
    fn compaction_notice(&mut self,record:&Value){
        let start=matches!(record["type"].as_str(),Some("compaction_start"|"auto_compaction_start"));
        let manual=matches!(record["type"].as_str(),Some("compaction_start"|"compaction_end")) && record["reason"]=="manual";
        if let Some(p)=self.pending_command.as_mut().filter(|p|p.name=="compact" && manual){
            if p.settled || p.reporting_expired{return;}
            p.phase=if start{"running"}else{"finishing"};
            let (name,operation,epoch,phase)=(p.name.clone(),p.operation.clone(),p.epoch.clone(),p.phase);
            self.control_result(&operation,json!({"command":name,"source_epoch":epoch,"phase":phase}));
            return; // The submitting composer row owns this result; never add a second notice.
        }
        let error=record["errorMessage"].as_str();
        let noop=error.is_some_and(|s|matches!(s,"Already compacted"|"Compaction failed: Already compacted"|"Nothing to compact (session too small)"|"Compaction failed: Nothing to compact (session too small)"));
        let text=if start{"Compacting…".to_string()}else if noop{"/compact: nothing new to compact".into()}
            else if record["aborted"]==true{"Compaction cancelled".into()}
            else if let Some(error)=error{let reason=error.strip_prefix("Compaction failed: ").unwrap_or(error);let short:String=reason.chars().take(100).collect();
                format!("Compaction failed: {short}{}",if reason.chars().count()>100{"… — next: review Details."}else{""})}
            else if super::commands::observed_result("compact",&record["result"]){"Compacted".into()}
            else{"Compaction ended; result not reported — next: check Pi.".into()};
        let mut details=Vec::new();
        if let Some(error)=error{details.push(json!({"type":"text","text":error.chars().take(300).collect::<String>()}));}
        if let Some(reason)=record["reason"].as_str(){details.push(json!({"type":"text","text":format!("Pi compaction mode: {}.",reason.chars().take(64).collect::<String>())}));}
        if let Some(tokens)=record["result"]["tokensBefore"].as_u64(){details.push(json!({"type":"text","text":format!("Pi reported {tokens} tokens before compaction.")}));}
        self.store("notice","native-compaction",json!({"text":text,"content":details,"display_hint":"status",
            "severity":if !noop && (error.is_some() || record["aborted"]==true){"warn"}else{"info"},
            "native":{"kind":"compaction","type":record["type"],"reason":record["reason"],"aborted":record["aborted"],
                "errorMessage":error.map(|text|text.chars().take(300).collect::<String>())}}),true);
    }
    fn prune_private_ui(&mut self,except:&str)->bool {
        while let Some(index)=self.private_ui.iter().position(|(id,_)|id!=except) {
            let (id,_)=self.private_ui.remove(index).unwrap();
            if self.journal.entity("_ui",&id).is_some() {return self.journal.remove("_ui",&id).is_ok();}
        }
        false
    }
    fn store_private_ui(&mut self,id:&str,value:Value) {
        let size=vqro::limits::encoded_bytes(&value);
        if size>PRIVATE_UI_BYTES {self.incomplete.insert("native_ui".into());return;}
        let existed=self.journal.entity("_ui",id).is_some();
        loop {
            let count=self.private_ui.iter().filter(|(key,_)|key!=id).count()+1;
            let bytes=self.private_ui.iter().filter(|(key,_)|key!=id).map(|(_,size)|size).sum::<usize>()+size;
            if count<=PRIVATE_UI_COUNT && bytes<=PRIVATE_UI_BYTES && (existed || self.journal.len()<ENTITY_COUNT) {break;}
            if !self.prune_private_ui(id) {self.incomplete.insert("native_ui".into());return;}
        }
        loop {
            match self.journal.put("_ui",id,value.clone()) {
                Ok(_)=>{self.private_ui.retain(|(key,_)|key!=id);self.private_ui.push_back((id.into(),size));break;},
                Err(error) if error.kind=="overloaded" && self.prune_private_ui(id)=>{},
                Err(_)=>{self.incomplete.insert("native_ui".into());break;},
            }
        }
    }
    fn history_evictable(&self,kind:&str,id:&str,except:(&str,&str))->bool {
        let active=self.open.iter().any(|(_,_,open)|open==id)
            || (except.0!="request" && self.tools.values().any(|tool|tool==id))
            || (kind=="receipt" && self.receipts.get(id).is_some_and(|receipt|matches!(receipt["stage"].as_str(),Some("recorded"|"dispatched"))));
        (kind,id)!=except && !active
    }
    fn prune(&mut self,except:(&str,&str))->bool {
        // Incoming conversation/native controls have priority over optional UI mirrors.
        if self.prune_private_ui("") {return true;}
        let count=self.history.len();
        for _ in 0..count {
            let Some((kind,id))=self.history.pop_front() else {break;};
            if !self.history_evictable(&kind,&id,except) {self.history.push_back((kind,id));continue;}
            if let Some((_,value))=self.journal.entity(&kind,&id) {
                let chunks=text_chunks::keys(&self.journal,&kind,&id,value);
                for chunk in chunks {let _=self.journal.remove(text_chunks::KIND,&chunk);}
                let _=self.journal.remove(&kind,&id);self.journal.set_coverage(Coverage::Tail);return true;
            }
        }
        false
    }
    fn store(&mut self,kind:&str,id:&str,mut value:Value,prunable:bool) {
        if kind=="message" {
            let thinking=value["role"]=="thought" || value["content"].as_array().is_some_and(|parts|parts.iter().any(|p|matches!(p["type"].as_str(),Some("thought"|"thinking"))));
            if let Some(mut plan)=TextPlan::prepare(&self.journal,kind,id,&value) {
                if thinking && content::fit(&mut plan.value,ENTITY_BYTES) {plan.limited=true;}
                plan.retain_referenced();
                // Use exactly prune's eligibility, including optional UI mirrors and whole owned groups.
                // If even reclaiming every candidate cannot admit this group, fall back BEFORE pruning.
                let candidates=self.private_ui.iter().filter(|(id,_)|!id.is_empty()).map(|(id,_)|("_ui",id.as_str()))
                    .chain(self.history.iter().filter(|(k,i)|self.history_evictable(k,i,(kind,id))).map(|(k,i)|(k.as_str(),i.as_str())))
                    .collect::<BTreeSet<_>>();
                let reclaim=candidates.into_iter().map(|(k,i)|text_chunks::owner_usage(&self.journal,k,i))
                    .fold((0,0),|(bytes,count),(b,c)|(bytes+b,count+c));
                let possible=|plan:&TextPlan|plan.fits_reclaiming(&self.journal,kind,id,ENTITY_TOTAL,ENTITY_COUNT,ENTITY_BYTES,None,reclaim);
                if !possible(&plan) {
                    plan.fallback();
                    if !possible(&plan) {self.incomplete.insert("items".into());self.journal.set_coverage(Coverage::Tail);return;}
                }
                for _ in 0..=ENTITY_COUNT {
                    if plan.fits(&self.journal,kind,id,ENTITY_TOTAL,ENTITY_COUNT,ENTITY_BYTES,None) {break;}
                    if !self.prune((kind,id)) {plan.fallback();break;}
                }
                if !plan.fits(&self.journal,kind,id,ENTITY_TOTAL,ENTITY_COUNT,ENTITY_BYTES,None) {self.incomplete.insert("items".into());return;}
                for chunk in plan.retired() {let _=self.journal.remove(text_chunks::KIND,&chunk);}
                for (chunk,data) in &plan.chunks {
                    if self.journal.entity(text_chunks::KIND,chunk).is_some_and(|(_,old)|old==data) {continue;}
                    if self.journal.put(text_chunks::KIND,chunk,data.clone()).is_err() {self.incomplete.insert("items".into());return;}
                }
                if plan.limited {self.incomplete.insert("items".into());self.journal.set_coverage(Coverage::Tail);}
                value=plan.value;
            } else if thinking && content::fit(&mut value,ENTITY_BYTES) {self.incomplete.insert("items".into());self.journal.set_coverage(Coverage::Tail);}
        }
        if self.journal.entity(kind,id).is_some_and(|(_,old)|old==&value) {return;}
        let existed=self.journal.entity(kind,id).is_some();
        while !existed && self.journal.len()>=ENTITY_COUNT {if !self.prune((kind,id)){self.incomplete.insert("items".into());self.journal.set_coverage(Coverage::Tail);return;}}
        loop {
            match self.journal.put(kind,id,value.clone()) {
                Ok(_)=>{if !existed && prunable {self.history.push_back((kind.into(),id.into()));}break;},
                Err(error) if error.kind=="overloaded" && self.prune((kind,id))=>{},
                Err(_)=>{self.incomplete.insert("items".into());self.journal.set_coverage(Coverage::Tail);break;},
            }
        }
    }
    /// Fit parts only after reserving the complete envelope, including any correlated origin/delivery.
    fn message_value(&mut self,message:&Value,final_value:bool,position:u64,extra:Option<&Value>)->Value {
        let merge=|value:&mut Value|{if let Some(fields)=extra.and_then(Value::as_object){for (key,field) in fields {value[key]=field.clone();}}};
        let content=project_content(&message["content"]);
        let thinking=message["role"]=="thought" || content.as_array().is_some_and(|parts|parts.iter().any(|p|matches!(p["type"].as_str(),Some("thought"|"thinking"))));
        let mut native=message.as_object().cloned().unwrap_or_default();native.remove("role");native.remove("content");native.remove("_stream_refused");
        // Custom details are extension-owned private data, not native metadata to mirror.
        if message["role"]=="custom"{native.remove("details");}
        let mut value=json!({"position":position,"role":message["role"],"content":content,"final":final_value,"native":native});
        if message["role"]=="custom"{if let Some(status)=custom_status::project(&message["details"]){value["vqro_status"]=status;}}
        if message["_stream_refused"]==true{value["incomplete"]=json!(["content"]);self.incomplete.insert("items".into());self.journal.set_coverage(Coverage::Tail);}
        let at_ms=count(&message["timestamp"]);
        if let Some(at_ms)=at_ms{value["at_ms"]=json!(at_ms);}
        merge(&mut value);
        // Only thinking defers fitting until the backing-group plan exists. Tool results lose their
        // message role before store(), so preserve their established metadata/correlation fitting here.
        if !thinking && content::fit(&mut value,ENTITY_BYTES) {
            self.incomplete.insert("items".into());self.journal.set_coverage(Coverage::Tail);
        }
        value
    }
    pub fn historical_notice(&mut self,reason:&str) {
        self.incomplete.insert("history".into());
        // Position zero is before every restored/live timeline item, even when
        // the notice is created after projecting the bounded history.
        self.store("notice","history",json!({"position":0,"text":"Earlier messages not shown","severity":"info","display_hint":"conversation_gap","native":{"reason":reason}}),true);
    }

    /// One replaceable, bounded saved-file view snapshot, not native model context.
    pub fn saved_history_snapshot(&mut self,data:&Value,omitted:Option<u64>){
        let header="Saved history — view only. Pi's active context and send fence are unchanged.\n";
        let mut text=String::from(header);
        for message in data["messages"].as_array().into_iter().flatten().take(128){
            let role=match message["role"].as_str(){Some(role @ ("user"|"assistant"|"system"|"toolResult"|"custom"))=>role,_=>"native"};
            let body=if let Some(body)=message["content"].as_str(){body.to_owned()}else{
                message["content"].as_array().into_iter().flatten().filter(|block|block["type"]=="text")
                    .filter_map(|block|block["text"].as_str()).collect::<Vec<_>>().join("\n")};
            text.push_str(&format!("\n{role}> {body}\n"));
        }
        if omitted!=Some(0){text.push_str("\nEarlier saved history is omitted (bounded current branch only).");}
        // Keep the newest excerpt BEFORE the normal prefix fitter. Reserve six
        // encoded bytes per raw byte plus envelope room, including control escapes.
        let budget=ENTITY_BYTES.saturating_sub(2048)/6;
        if text.len()>budget{
            let mut start=text.len()-budget;
            while !text.is_char_boundary(start){start+=1;}
            text=format!("{header}[Earlier snapshot text omitted]\n{}",&text[start..]);
        }
        self.position+=1;
        let mut value=json!({"position":self.position,"text":text,"historical":true,"severity":"info","native":{"view_only":true}});
        if content::fit_text(&mut value,"Saved history snapshot",ENTITY_BYTES){value["incomplete"]=json!(["saved_history"]);}
        self.store("notice","saved-history-view",value,true);
    }

    /// Pi's default custom-message renderer: [customType] plus text blocks only.
    /// Native extension renderers cannot be reconstructed here; media and all details except validated status stay out.
    fn historical_custom(&mut self,message:&Value) {
        if message["display"].as_bool()!=Some(true){return;}
        let label:String=message["customType"].as_str().unwrap_or("custom").chars().filter(|c|!c.is_control()).take(64).collect();
        let content=if let Some(text)=message["content"].as_str(){text.to_owned()}else{
            message["content"].as_array().into_iter().flatten().filter(|block|block["type"]=="text")
                .filter_map(|block|block["text"].as_str()).collect::<Vec<_>>().join("\n")
        };
        self.position+=1;let id=self.next("history");
        let mut value=json!({"position":self.position,"text":format!("[{label}] {content}"),"historical":true});
        if let Some(status)=custom_status::project(&message["details"]){value["vqro_status"]=status;}
        if content::fit_text(&mut value,"Custom message",ENTITY_BYTES) {
            self.incomplete.insert("items".into());self.journal.set_coverage(Coverage::Tail);
        }
        self.store("notice",&id,value,true);
    }

    /// Project only the bounded tail selected by the read-only session-file loader.
    pub fn historical_messages(&mut self,data:&Value) {
        let Some(messages)=data["messages"].as_array() else {self.incomplete.insert("history".into());return;};
        let messages=&messages[messages.len().saturating_sub(ENTITY_COUNT / 2)..];
        // Correlate only exact, unambiguous ids inside this retained tail. Borrow the native input until a result
        // needs it; never infer arguments from output/details, nor retain an unbounded second history document.
        let mut calls:BTreeMap<&str,Option<(usize,&str,&Value)>>=BTreeMap::new();
        for (index,message) in messages.iter().enumerate().filter(|(_,m)|m["role"]=="assistant") {
            for block in message["content"].as_array().into_iter().flatten().filter(|b|b["type"]=="toolCall") {
                let Some(id)=block["id"].as_str().filter(|id|!id.is_empty() && id.len()<=128) else{continue;};
                if calls.contains_key(id) {calls.insert(id,None);continue;}
                if calls.len()>=ENTITY_COUNT {continue;}
                let call=block["name"].as_str().filter(|name|name.len()<=256).and_then(|name|
                    block.get("arguments").filter(|args|!args.is_null() && vqro::limits::encoded_bytes(args)<=TOOL_INPUT_BYTES)
                        .map(|args|(index,name,args)));
                calls.insert(id,call);
            }
        }
        for (index,message) in messages.iter().enumerate() {
            if message["role"]=="custom" {self.historical_custom(message);continue;}
            if !matches!(message["role"].as_str(),Some("user"|"assistant"|"system"|"toolResult")){continue;}
            self.position+=1;
            let id=self.next("history");
            let mut value=self.message_value(message,true,self.position,Some(&json!({"historical":true})));
            if message["role"]=="toolResult" {
                value.as_object_mut().unwrap().remove("role");
                value.as_object_mut().unwrap().remove("final");
                value["title"]=message["toolName"].as_str().unwrap_or("Native tool result").into();
                value["status"]=json!(if message["isError"]==true{"failed"}else{"completed"});
                if let Some(Some((call_index,name,args)))=message["toolCallId"].as_str().and_then(|id|calls.get(id)) {
                    if *call_index<index && message["toolName"]==*name {
                        value["input"]=(*args).clone();
                    }
                }
                // Reserve title/status and the joined input before refitting output.
                if content::fit(&mut value,ENTITY_BYTES){self.incomplete.insert("items".into());}
                self.store("tool",&id,value,true);
            } else {
                self.store("message",&id,value,true);
            }
        }
    }

    fn ignored_message_update(&mut self) {
        self.ignored_message_updates=self.ignored_message_updates.saturating_add(1);
        self.incomplete.insert("items".into());
    }

    /// Typed native indices address the bounded native draft, never the fitted display list or its notes.
    #[cfg(test)]
    #[allow(dead_code)] // Used by the separately compiled fixture integration tests.
    pub fn native_draft_stats(&self)->Option<(usize,usize)>{self.native_draft.as_ref().map(|(_,draft)|draft.stats())}
    fn message_delta(&mut self,record:&Value) {
        if let Some(reported)=self.settled_deltas{
            self.ignored_message_update();
            if !reported{
                self.settled_deltas=Some(true);self.position+=1;let id=self.next("notice");
                self.store("notice",&id,json!({"position":self.position,"severity":"info","text":"Late updates to a finished message are not shown here; see Pi."}),true);
            }
            return;
        }
        let normalized=(||->Option<(String,Value,bool)> {
            let current=self.current_assistant.as_ref()?;
            let (_,timestamp,id)=self.open.iter().find(|(role,_,id)|role=="assistant" && id==current)?;
            let (_,old)=self.journal.entity("message",id)?;
            if old["role"]!="assistant" || old["final"]!=false || old["native"]["timestamp"]!=*timestamp{return None;}
            let (draft_id,draft)=self.native_draft.as_mut()?;
            if draft_id!=id || draft.timestamp()!=timestamp{return None;}
            let usage_changed=record.get("usage").is_some_and(|usage|draft.usage()!=Some(usage));
            if !draft.apply(&record["assistantMessageEvent"],record.get("usage")){return None;}
            Some((id.clone(),draft.projection(),usage_changed))
        })();
        let Some((id,message,usage_changed))=normalized else{self.ignored_message_update();return;};
        // Reuse bounds/text appends but bind the exact start ID, even when native timestamps are absent.
        // A usage change needs a put, not a text-only append.
        self.message_at(&json!({"message":message,"assistantMessageEvent":if usage_changed{Value::Null}else{record["assistantMessageEvent"].clone()}}),false,Some(&id));
    }

    fn tool_result_clock(&mut self,message:&Value) {
        let (Some(native),Some(name),Some(stamp))=(message["toolCallId"].as_str(),message["toolName"].as_str(),count(&message["timestamp"])) else{return;};
        // tool_execution_end has already released the active-call slot. Resolve only one retained live entity by
        // exact native id AND name; absent/ambiguous/pruned calls never borrow the nearest tool's clock.
        let matches:Vec<_>=self.history.iter().filter(|(kind,_)|kind=="tool").filter_map(|(_,id)|
            self.journal.entity("tool",id).filter(|(_,v)|v["historical"]!=true && v["native"]["toolCallId"]==native && v["title"]==name)
                .map(|(_,v)|(id.clone(),v.clone()))).take(2).collect();
        if matches.len()!=1 {return;}
        let (id,mut value)=matches.into_iter().next().unwrap();
        if value.get("at_ms").is_some() {return;} // message_start/end duplicate the same completion witness
        value["at_ms"]=json!(stamp);
        value["native"]["timestamp"]=json!(stamp);
        if vqro::limits::encoded_bytes(&value)<=ENTITY_BYTES {self.store("tool",&id,value,true);}
    }
    fn message(&mut self,record:&Value,final_value:bool) {self.message_at(record,final_value,None);}
    fn message_at(&mut self,record:&Value,final_value:bool,started:Option<&str>) {
        let message=&record["message"];
        // Display intent applies before retaining any live custom content/details.
        // Consume an ignored start so it cannot split the next assistant update/end.
        if message["role"]=="custom" && message["display"].as_bool()!=Some(true){self.starting=false;return;}
        if message["role"]=="toolResult" {self.tool_result_clock(message);return;}
        // Pi keeps a message's role and creation timestamp from start to end: an update/end continues the open entity
        // with that identity (the latest one, if timestamps are missing and only the role can tell). A start, or a
        // record matching no open message, gets a new entity; nothing is ever written into another message's entity.
        let identity=(message["role"].clone(),message["timestamp"].clone());
        let starting=std::mem::take(&mut self.starting);
        // An exact identity (same role and the same valid timestamp) wins; only without one may a missing timestamp match.
        let found=if let Some(started)=started {
            let Some(index)=self.open.iter().position(|(role,_,id)|role=="assistant" && id==started) else{self.ignored_message_update();return;};
            Some(index)
        }else if starting {None} else {
            self.open.iter().rposition(|(role,timestamp,_)|*role==identity.0 && count(timestamp).is_some() && *timestamp==identity.1)
                .or_else(||self.open.iter().rposition(|(role,timestamp,_)|*role==identity.0
                    && (*timestamp==identity.1 || count(timestamp).is_none() || count(&identity.1).is_none())))
        };
        let id=if let Some(index)=found {self.open[index].2.clone()}else{
            self.position+=1;let id=self.next("m");
            self.open.push((identity.0.clone(),identity.1.clone(),id.clone()));if self.open.len()>OPEN_MESSAGES{self.open.remove(0);}
            // Only the entity a correlated user message_start creates gets that origin; any other new entity gets none.
            // A new entity never replaces another open message's binding unless it is itself a correlated start.
            if let Some(entry)=self.start_origin.take().filter(|_|message["role"]=="user" && count(&message["timestamp"]).is_some()){
                self.current_origin=Some((id.clone(),entry,message["timestamp"].clone()));
            }
            id
        };
        if starting && message["role"]=="assistant"{self.current_assistant=Some(id.clone());}
        self.start_origin=None;
        let position=self.journal.entity("message",&id).and_then(|(_,value)|value["position"].as_u64()).unwrap_or(self.position);
        // A correlated bridge send keeps its core-bound origin/delivery only while this entity still holds exactly what
        // the bridge wrote: other content merged into the open message (a stray native end) loses it for good.
        // Same message too: Pi's user message keeps its creation timestamp from start to end (a stray identical text has its own).
        let bound=self.current_origin.as_ref().is_some_and(|(bound,_,_)|*bound==id);
        // Fail closed: no valid native timestamp is no identity evidence (start binding requires one too).
        let dropped=bound && !(message["role"]=="user" && count(&message["timestamp"]).is_some() && self.current_origin.as_ref().is_some_and(|(_,entry,timestamp)|entry.matches(message) && message["timestamp"]==*timestamp));
        if dropped {self.current_origin=None;}
        let extra=self.current_origin.as_ref().filter(|(bound,_,_)|*bound==id).map(|(_,entry,_)|super::origins::fields(entry));
        let working=if !final_value && started.is_none() && message["role"]=="assistant" && self.current_assistant.as_ref()==Some(&id){
            let mut source=message.clone();source["content"]=project_content(&message["content"]);
            let draft=draft::Draft::new(source);let projection=draft.projection();
            self.native_draft=Some((id.clone(),draft));Some(projection)
        }else{None};
        let value=self.message_value(working.as_ref().unwrap_or(message),final_value,position,extra.as_ref());
        let event=&record["assistantMessageEvent"];
        let field=event["contentIndex"].as_u64().map(|index|format!("/content/{index}/text"));
        let thinking=value["content"].as_array().is_some_and(|parts|parts.iter().any(|part|matches!(part["type"].as_str(),Some("thought"|"thinking"))));
        let appended=if thinking {false} else if let (Some(field),Some(delta))=(field,event["delta"].as_str()) {
            let same=self.journal.entity("message",&id).and_then(|(_,old)|old.pointer(&field)).and_then(Value::as_str)
                .zip(value.pointer(&field).and_then(Value::as_str)).is_some_and(|(old,new)|new.len()==old.len()+delta.len() && new.starts_with(old) && new.ends_with(delta));
            // A dropped binding must re-put the whole entity: an append keeps the old origin/delivery/role.
            // Nor may an append keep an origin already published on this entity that no live binding backs any more.
            let stale=extra.is_none() && self.journal.entity("message",&id).is_some_and(|(_,old)|old.get("origin").is_some());
            same && value.get("incomplete").is_none() && !final_value && !dropped && !stale && self.journal.append_text("message",&id,&field,delta).is_ok()
        }else{false};
        if !appended {self.store("message",&id,value,true);}
        if final_value {
            if message["role"]=="assistant" {
                self.reason=match message["stopReason"].as_str().unwrap_or("unknown") {"stop"=>"end_turn","length"=>"max_tokens","aborted"=>"cancelled",other=>other}.into();
                self.error=message["errorMessage"].as_str().map(|s|s.chars().take(1024).collect());
                // Factual native error witness only. NO quota/rate classification:
                // the Pi policy extension owns the human-approved inference table.
                self.native_error=if message["stopReason"]=="error" {
                    message["timestamp"].as_u64().filter(|stamp|*stamp<=9_007_199_254_740_991).map(|stamp|json!({
                        "stopReason":"error","timestamp":stamp,
                        "error_message_complete":message["errorMessage"].as_str().is_some_and(|text|text.chars().count()<=1024)
                    }))
                }else{None};
            }
            // End the exact current witness. An ambiguous timestamp-free assistant end also revokes
            // it conservatively; a known end for another retained assistant cannot steal it.
            if self.current_assistant.as_ref()==Some(&id) || (message["role"]=="assistant" && count(&message["timestamp"]).is_none()) {
                self.current_assistant=None;self.native_draft=None;
            }
            self.open.retain(|(_,_,open)|*open!=id);
            if self.current_origin.as_ref().is_some_and(|(bound,_,_)|*bound==id){self.current_origin=None;}
        }
    }
    fn tool(&mut self,record:&Value,status:&str) {
        let Some(native)=record["toolCallId"].as_str().filter(|id|id.len()<=128) else{self.incomplete.insert("items".into());return;};
        let id=if let Some(id)=self.tools.get(native){id.clone()}else{
            if self.tools.len()>=32 {self.incomplete.insert("items".into());return;}
            self.position+=1;let id=self.next("t");self.tools.insert(native.into(),id.clone());id
        };
        let mut value=self.journal.entity("tool",&id).map(|(_,value)|value.clone()).unwrap_or_else(||{
            let mut value=json!({"position":self.position,"title":record["toolName"],"input":record["args"],"native":{"toolCallId":native}});
            if record["type"]=="tool_execution_start" {
                if let Some(seen)=vqro::native_process::observed_ms(){value["seen_ms"]=json!(seen);}
            }
            value
        });
        value["status"]=json!(status);
        // Pi's own elapsed time (tool_execution_end.durationMs, monotonic; pi-agent-core types.d.ts). Nothing else is timed.
        if let Some(duration)=count(&record["durationMs"]) {value["duration_ms"]=json!(duration);}
        if let Some(result)=record.get("result").or_else(||record.get("partialResult")){
            value["content"]=project_content(&result["content"]);
            let mut extras=result.as_object().cloned().unwrap_or_default();extras.remove("content");
            extras.insert("toolCallId".into(),json!(native));
            if let Some(stamp)=value.get("at_ms").cloned(){extras.insert("timestamp".into(),stamp);}
            value["native"]=json!(extras);
        }
        if vqro::limits::encoded_bytes(&value)>ENTITY_BYTES {
            self.incomplete.insert("items".into());
            let at=value.get("at_ms").cloned(); // native toolResult completion, not execution start/end
            let seen=value.get("seen_ms").cloned(); // observation provenance survives omission, never native time
            let duration=value.get("duration_ms").cloned(); // small native metadata survives the omission, like status
            let input=value.get("input").filter(|args|!args.is_null() && vqro::limits::encoded_bytes(args)<=TOOL_INPUT_BYTES).cloned();
            let incomplete=if input.is_some(){json!(["content"])}else{json!(["input","content"])};
            value=json!({"position":value["position"],"title":record["toolName"],"status":status,"incomplete":incomplete,"native":{"toolCallId":native}});
            if let Some(at)=at {value["at_ms"]=at.clone();value["native"]["timestamp"]=at;}
            if let Some(input)=input {value["input"]=input;}
            if let Some(seen)=seen {value["seen_ms"]=seen;}
            if let Some(duration)=duration {value["duration_ms"]=duration;}
        }
        if record["_record_omitted"]==true{
            value["incomplete"]=if record.get("isError").is_none(){json!(["content","result_status"])}else{json!(["content"])};
            value["native"]["record_bytes"]=record["_record_bytes"].clone();
            if !value["content"].is_array(){value["content"]=json!([{"type":"text","text":format!("{} bytes in Pi",record["_record_bytes"])}]);}
        }
        self.store("tool",&id,value,true);
        if matches!(status,"completed"|"failed"|"cancelled"){self.tools.remove(native);}
    }
    fn annotate_retained_tool_message(&mut self,message:&Value,bytes:u64)->bool{
        let Some(native)=message["toolCallId"].as_str() else{return false;};
        let matches:Vec<_>=self.history.iter().filter(|(kind,_)|kind=="tool").filter_map(|(_,id)|
            self.journal.entity("tool",id).filter(|(_,value)|value["native"]["toolCallId"]==native
                && message["toolName"].as_str().is_none_or(|name|value["title"]==name))
                .map(|(_,value)|(id.clone(),value.clone()))).take(2).collect();
        if matches.is_empty(){return false;}
        // Never replace an existing fuller result or known completion with a repeated prefix.
        // Ambiguous reused native ids are not guessed, nor turned into another call.
        if matches.len()==1{
            let (id,mut value)=matches.into_iter().next().unwrap();
            if vqro::limits::encoded_bytes(&value)>ENTITY_BYTES-128{content::fit(&mut value,ENTITY_BYTES-128);}
            if !value["native"].is_object(){value["native"]=json!({"toolCallId":native});}
            value["native"]["record_bytes"]=json!(bytes);
            if !value["incomplete"].is_array(){value["incomplete"]=json!([]);}
            let incomplete=value["incomplete"].as_array_mut().unwrap();
            if !incomplete.iter().any(|field|field=="native_record"){incomplete.push(json!("native_record"));}
            self.store("tool",&id,value,true);
        }
        true
    }
    fn omitted_record(&mut self,record:&Value){
        self.incomplete.insert("native".into());self.incomplete.insert("items".into());
        let known=super::native::omission_keeps_activity(record);
        if !known{self.run=None;self.lose_command("Native activity evidence was omitted; check Pi before trying again.");}
        self.current_assistant=None;self.native_draft=None;self.invalidate_queue();self.invalidate_usage();
        let bytes=record["bytes"].as_u64().unwrap_or(0);
        let kind=record["record_type"].as_str().unwrap_or("");
        // The aggregate repeats messages already observed. Keep relay-114's
        // activity/metadata recovery above, but it is not a missing view item.
        if kind=="agent_end"{return;}
        if known {
            if let Some(mut retained)=record.get("retained").filter(|value|value.is_object()).cloned(){
                retained["_record_omitted"]=json!(true);retained["_record_bytes"]=json!(bytes);
                if kind.starts_with("message_") && matches!(retained["message"]["role"].as_str(),Some("user"|"assistant"|"system"|"thought"|"toolResult"|"custom")){
                    let message=&mut retained["message"];
                    if !message["content"].is_array(){message["content"]=json!([]);}
                    if message["role"]=="assistant" && message["_record_body_complete"]!=true{
                        message["content"].as_array_mut().unwrap().push(json!({"type":"text","_display_note":true,"text":"Reply continues in Pi"}));
                    }
                    message["_stream_refused"]=json!(message["_record_body_complete"]!=true);message["native_record_bytes"]=json!(bytes);
                    if message["role"]=="toolResult"{
                        if !self.annotate_retained_tool_message(message,bytes){
                            let mut tool=json!({"type":"tool_execution_end","toolCallId":message["toolCallId"],"toolName":message["toolName"],
                                "result":{"content":message["content"]},"_record_omitted":true,"_record_bytes":bytes});
                            if let Some(error)=message.get("isError"){tool["isError"]=error.clone();}
                            self.tool(&tool,match tool["isError"].as_bool(){Some(true)=>"failed",Some(false)=>"completed",None=>"unknown"});
                        }
                        self.tool_result_clock(&retained["message"]);
                    }else{self.message(&retained,kind=="message_end");}
                }else if kind.starts_with("tool_execution_"){
                    if !retained["result"].is_object(){retained["result"]=json!({});}
                    if !retained["result"]["content"].is_array(){retained["result"]["content"]=json!([]);}
                    let status=if kind!="tool_execution_end"{"running"}else{match retained["isError"].as_bool(){Some(true)=>"failed",Some(false)=>"completed",None=>"unknown"}};
                    self.tool(&retained,status);
                }
            }
        }
        let count=self.journal.entity("notice","native-record-size").and_then(|(_,value)|value["native"]["count"].as_u64()).unwrap_or(0).saturating_add(1);
        self.store("notice","native-record-size",json!({"display_hint":"status","severity":"warn","text":format!("{count} large {}",if count==1{"record"}else{"records"}),
            "native":{"kind":"oversized_record","count":count,"bytes":bytes,"limit":record["limit"],"record_type":record["record_type"]}}),true);
    }
    pub fn observe(&mut self,event:&Event) {
        match event {
            Event::Exited(exit)=>{self.exit=Some(exit.clone());self.lose_command("Pi exited before the command result was confirmed; check Pi before trying again.");self.run=None;self.current_assistant=None;self.native_draft=None;self.settled_deltas=None;self.ui_unconfirmed.clear();
                for id in self.requests.ids(){self.requests.finish(&id);if let Some((_,value))=self.journal.entity("request",&id){let mut value=value.clone();value["status"]=json!("expired");self.store("request",&id,value,false);self.make_prunable("request",&id);}}
            },
            Event::ProtocolError(_)=>{self.lose_command("Native connection failed before the command result was confirmed; check Pi before trying again.");self.incomplete.insert("native".into());self.journal.set_coverage(Coverage::Tail);},
            Event::Record(record)=>{
              if !(record["type"]=="message_start" && record["message"]["role"]=="user") {self.origins.other_record();}
              match record["type"].as_str() {
                Some("native_record_omitted")=>self.omitted_record(record),
                Some("extension_ui_request") if record["method"]=="setStatus" && record["statusKey"]==saved_facts::KEY=>{
                    if let Some(fact)=saved_facts::parse(record){self.saved_report=Some(fact);}
                },
                Some("extension_ui_request")=>self.ui(record),
                Some("auto_retry_start"|"auto_retry_end"|"compaction_start"|"compaction_end"|"auto_compaction_start"|"auto_compaction_end")=>{
                    // Pi's own retry class (pi-ai isRetryableAssistantError): blocked until its auto_retry_end.
                    if record["type"]=="auto_retry_start" {
                        let mut value=json!({"state":"blocked","reason":"_retrying","native":{"attempt":record["attempt"],"maxAttempts":record["maxAttempts"],
                            "errorMessage":record["errorMessage"].as_str().map(|text|text.chars().take(1024).collect::<String>())}});
                        if let Some(delay)=count(&record["delayMs"]){value["retry_after_ms"]=json!(delay);}
                        self.availability=Some(value);
                    } else if record["type"]=="auto_retry_end" {self.availability=Some(json!({"state":"available"}));}
                    if matches!(record["type"].as_str(),Some("compaction_start"|"compaction_end"|"auto_compaction_start"|"auto_compaction_end")){
                        self.invalidate_usage();self.compaction_notice(record);
                    }else{self.runtime_notice(record);}},
                Some("queue_update")=>{
                    self.origins.queue_update(record);
                    self.queue=super::queue::summary(record);self.queue_version=self.queue_version.wrapping_add(1);
                    if self.queue.is_none(){self.incomplete.insert("queue".into());}else{self.incomplete.remove("queue");}
                }
                Some("response") if record["command"]=="prompt"=>self.origins.prompt_response(record),
                Some("response") if record["command"]=="get_commands" && record["success"]!=true=>{
                    if let Some(plugin)=&mut self.testing_plugin { plugin.observe(None); }
                    self.startup_failed(&["skills","prompts","commands"]);
                }
                Some("response") if record["command"]=="get_commands" && record["success"]==true=>{
                    self.commands.observe(&record["data"]);
                    if let Some(plugin)=&mut self.testing_plugin { plugin.observe(super::contract::rows(&record["data"],"commands")); }
                    match super::contract::rows(&record["data"],"commands") {Some(rows)=>{let rows=rows.clone();self.startup.commands(&rows);self.publish_startup();},None=>self.startup_failed(&["skills","prompts","commands"])}
                },
                Some("response") if record["command"]=="get_available_models" && record["success"]==true=>{self.configuration.observe_models(&record["data"]);self.configuration.rebuild(&self.signals.current().metadata);},
                Some("response") if record["command"]=="get_available_thinking_levels" && record["success"]==true=>{self.configuration.observe_levels(&record["data"]);self.configuration.rebuild(&self.signals.current().metadata);},
                Some("response") if record["command"]=="get_state" && record["success"]==true=>{
                    if record["data"].get("model").is_some(){self.startup.state(&record["data"]);self.publish_startup();}
                    self.configuration.rebuild(&self.signals.current().metadata);
                    if let Some(count)=record["data"]["pendingMessageCount"].as_u64(){
                        if count==0 {self.queue=Some(json!([]));self.queue_version=self.queue_version.wrapping_add(1);}
                        else if self.queue.as_ref().and_then(Value::as_array).is_some_and(|rows|rows.len() as u64!=count){self.invalidate_queue();}
                    }
                    if let Some(id)=record["data"]["sessionId"].as_str().filter(|id|!id.is_empty() && id.len()<=128) {
                        let new_session=self.session.as_ref().is_none_or(|session|session["id"]!=id);
                        if self.session.as_ref().is_some_and(|session|session["id"]!=id) {self.new_session_epoch();}
                        if new_session && record["data"]["messageCount"].as_u64()==Some(0){self.incomplete.remove("items");self.journal.set_coverage(Coverage::AllRetained);}
                        let mut session=json!({"id":id});
                        if let Some(file)=record["data"]["sessionFile"].as_str().filter(|file|!file.is_empty() && file.len()<=4096 && !file.chars().any(char::is_control)) {
                            session["native"]=json!({"file":file});
                        }
                        if let Some(title)=record["data"]["sessionName"].as_str().filter(|s|s.len()<=512){session["title"]=json!(title);}
                        else if !record["data"]["sessionName"].is_null(){self.incomplete.insert("session.title".into());}
                        if let Some(model)=record["data"]["model"]["id"].as_str().filter(|s|s.len()<=256){
                            session["model"]=json!({"id":model});
                            let mut native_model=serde_json::Map::new();
                            for field in ["provider","api"] {
                                if let Some(value)=record["data"]["model"][field].as_str().filter(|value|!value.is_empty() && value.len()<=128) {
                                    native_model.insert(field.into(),json!(value));
                                }
                            }
                            if !native_model.is_empty(){session["model"]["native"]=Value::Object(native_model);}
                            if let Some(label)=record["data"]["model"]["name"].as_str().filter(|s|s.len()<=512){session["model"]["label"]=json!(label);}
                            if let Some(effort)=record["data"]["thinkingLevel"].as_str().filter(|s|s.len()<=64){session["model"]["effort"]=json!(effort);}
                        }
                        if let Some(cwd)=record["data"]["cwd"].as_str().filter(|s|!s.is_empty() && s.len()<=4096).or(self.launch_cwd.as_deref()){session["cwd"]=json!(cwd);}
                        if self.session.as_ref().is_some_and(|prior|prior["model"]!=session["model"]){self.invalidate_usage();}
                        self.session=Some(session);
                        self.store("session","current",self.session.clone().unwrap(),false);
                    }else{self.incomplete.insert("session".into());}
                }
                Some("agent_start") if self.exit.is_none()=>{if self.run.is_none(){self.run=Some(self.next("run"));self.reason="unknown".into();self.error=None;self.native_error=None;}},
                Some("agent_settled") if self.exit.is_none()=>{
                    // Terminal settlement (including abort) revokes typed updates even if message_end was lost.
                    self.current_assistant=None;self.native_draft=None;self.settled_deltas.get_or_insert(false);
                    // A successful completion is also a native clear.
                    if record["aborted"]!=true && self.reason=="end_turn" && self.availability.as_ref().is_some_and(|a|a["state"]=="blocked"){self.availability=Some(json!({"state":"available"}));}
                    if let Some(run)=self.run.take(){let reason=if record["aborted"]==true{"cancelled"}else{&self.reason};self.completion=Some(json!({"id":run,"reason":reason,"error":self.error.as_ref().map(|message|json!({"message":message})),
                        "native":if reason=="error"{self.native_error.as_ref()}else{None}}));
                        // Metadata-only seam shared by notices and recorder consumers. Consuming run above is
                        // the dedupe fence: duplicate settlement, get_state and reconnect cannot emit it again.
                        // Unknown native reasons remain in completion; this finite diagnostic projection is unknown.
                        if let Some(seq)=self.settled_seq.checked_add(1){
                            self.settled_seq=seq;
                            let reason=match self.completion.as_ref().and_then(|c|c["reason"].as_str()){
                                Some(reason @ ("end_turn"|"cancelled"|"error"|"max_tokens"))=>reason,_=>"unknown"};
                            let value=json!({"seq":seq,"run":run,"session":self.session.as_ref().and_then(|s|s["id"].as_str()),
                                "state":self.state(),"reason":reason,"native":"agent_settled"});
                            self.settled=Some(value.clone());self.store("settled",&run,value,true);
                        }
                    }
                }
                Some("message_start")=>{
                    if record["message"]["role"]=="assistant"{self.current_assistant=None;self.native_draft=None;self.settled_deltas=None;}
                    // An ignored toolResult start must not mark the next record as a start.
                    self.starting=record["message"]["role"]!="toolResult";
                    // Only a user message the bridge sent, under the evidence rules in origins.rs; never inferred.
                    self.start_origin=if record["message"]["role"]=="user"{self.origins.user_message(&record["message"])}else{None};
                    self.message(record,false);
                },
                Some("message_update") if record["message"].is_null()=>self.message_delta(record),
                Some("message_update")=>self.message(record,false),Some("message_end")=>self.message(record,true),
                Some("tool_execution_start")=>self.tool(record,"running"),Some("tool_execution_update")=>self.tool(record,"running"),
                Some("tool_execution_end")=>self.tool(record,if record["isError"]==true{"failed"}else{"completed"}),
                _=>{}
              }
            },
        }
        if self.incomplete.contains("items"){self.journal.set_coverage(Coverage::Tail);}
        self.refresh();
    }
}
