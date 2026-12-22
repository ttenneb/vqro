//! Pi's native envelopes over the shared backend-owned bounded JSONL process mechanism.
use std::collections::HashMap;
use std::ops::Deref;
use std::sync::Arc;
use serde_json::{Value, json};
use vqro::native_process::{Codec, Process, RecordOmission};
// Compatibility exports are used by the binary and independent path-based integration tests.
#[allow(unused_imports)]
pub use vqro::native_process::{Error, Event, Exit, MAX_RECORD, Observe, Reply, Ticket};

/// Read only the envelope type from a bounded prefix; never infer a response id or
/// parse/reconstruct its discarded payload. Reordered/incomplete envelopes remain unknown.
fn envelope_type(prefix:&[u8])->Option<String> {
    struct Type<'a>(&'a mut Option<String>);
    impl<'de> serde::de::Visitor<'de> for Type<'_> {
        type Value=();
        fn expecting(&self,f:&mut std::fmt::Formatter)->std::fmt::Result {f.write_str("native envelope")}
        fn visit_map<M:serde::de::MapAccess<'de>>(self,mut map:M)->Result<(),M::Error> {
            while let Some(key)=map.next_key::<String>()? {
                if key=="type" {
                    *self.0=Some(map.next_value()?);
                    // Stop before the payload: the complete outer object intentionally is unavailable.
                    return Err(serde::de::Error::custom("envelope type captured"));
                }
                map.next_value::<serde::de::IgnoredAny>()?;
            }
            Ok(())
        }
    }
    let mut kind=None;
    let _=serde::Deserializer::deserialize_map(&mut serde_json::Deserializer::from_slice(prefix),Type(&mut kind));
    kind
}

/// Recognized content/aggregate loss is not evidence that native activity changed.
pub fn omission_keeps_activity(record:&Value)->bool{
    matches!(record["record_type"].as_str(),Some("agent_end"|"message_start"|"message_update"|"message_end"|"tool_execution_start"|"tool_execution_update"|"tool_execution_end"))
}

#[path="omission.rs"] mod omission;
pub(super) struct PiCodec;
impl Codec for PiCodec {
    fn name(&self) -> &'static str { "Pi" }
    fn oversized_record(&self, prefix:&[u8], bytes:u64) -> Option<RecordOmission> {
        // agent_end repeats a whole turn; its aggregate is unbounded even when every
        // message_end fits. All frame types use this bounded, explicitly lossy fallback.
        let kind=envelope_type(prefix).filter(|kind|kind.len()<=64);
        let retained=omission::project(prefix,kind.as_deref(),bytes);
        Some(RecordOmission {record:json!({"type":"native_record_omitted","bytes":bytes,"limit":MAX_RECORD,"record_type":kind,"retained":retained}),
            may_be_reply:kind.as_deref().is_none_or(|kind|kind=="response")})
    }
    fn request(&self, command: &str, id: &str, args: Value) -> Result<Value, String> {
        let Some(mut params) = args.as_object().cloned() else { return Err("native arguments must be an object".into()); };
        params.insert("type".into(), json!(command));
        params.insert("id".into(), json!(id));
        Ok(Value::Object(params))
    }
    fn reply_id(&self, record: &Value) -> Result<Option<String>, String> {
        if record["type"] != "response" { return Ok(None); }
        record["id"].as_str().map(|id| Some(id.into()))
            .ok_or_else(|| "native response has no id".into())
    }
    fn reply(&self, record: &Value, command: &str) -> Result<Reply, String> {
        if record["command"] != command || !record["success"].is_boolean() {
            return Err("native response command/type mismatch".into());
        }
        Ok(Reply { success:record["success"] == true,
            data:record.get("data").cloned().unwrap_or(Value::Null),
            error:record.get("error").cloned().unwrap_or(Value::Null) })
    }
}

#[cfg(test)]
mod relay114_tests {
    use super::*;
    #[test]
    fn relay114_display_preview_does_not_publish_partial_images_or_tool_calls(){
        for content in [format!(r#"[{{"type":"image","data":"{}"}}]"#,"A".repeat(MAX_RECORD+2048)),
                        format!(r#"[{{"type":"toolCall","id":"call-7","arguments":{{"command":"{}"}}}}]"#,"x".repeat(MAX_RECORD+2048))]{
            let wire=format!(r#"{{"type":"message_end","message":{{"role":"assistant","content":{content}}}}}"#);
            let omitted=PiCodec.oversized_record(&wire.as_bytes()[..MAX_RECORD],wire.len() as u64).unwrap();
            let parts=omitted.record["retained"]["message"]["content"].as_array();
            assert!(parts.is_none_or(|parts|parts.iter().all(|part|matches!(part["type"].as_str(),Some("text"|"thinking"|"thought")))),
                "repaired display data is never a tool-call identity or binary attachment");
        }
    }
    #[test]
    fn relay114_plain_string_body_keeps_a_text_beginning(){
        let wire=format!(r#"{{"type":"message_end","message":{{"role":"assistant","content":"{}"}}}}"#,"beginning ".repeat(MAX_RECORD/4));
        let omitted=PiCodec.oversized_record(&wire.as_bytes()[..MAX_RECORD],wire.len() as u64).unwrap();
        assert!(omitted.record["retained"]["message"]["content"][0]["text"].as_str().is_some_and(|text|text.starts_with("beginning ")));
    }
    #[test]
    fn relay114_prefix_preserves_tool_identity_and_bounded_preview_not_unseen_flags(){
        let wire=format!(r#"{{"type":"tool_execution_end","toolCallId":"call-7","toolName":"read","result":{{"content":[{{"type":"text","text":"{}"}}]}},"isError":false}}"#, "x".repeat(MAX_RECORD+2048));
        let omitted=PiCodec.oversized_record(&wire.as_bytes()[..MAX_RECORD],wire.len() as u64).unwrap();
        assert_eq!(omitted.record["record_type"],"tool_execution_end");
        assert_eq!(omitted.record["retained"]["toolCallId"],"call-7");
        assert!(omitted.record["retained"].get("isError").is_none(),"flag beyond the prefix is unknown");
        assert!(omitted.record["retained"]["result"]["content"][0]["text"].as_str().unwrap().starts_with("xxxx"));
        assert!(serde_json::to_vec(&omitted.record).unwrap().len()<20*1024);
        assert!(!omitted.may_be_reply);
        assert!(omission_keeps_activity(&omitted.record));
    }
}

#[derive(Clone)]
pub struct Native(Process,Arc<final_guard::Guard>);
#[path="native_guard.rs"] mod final_guard;
/// Pi alone admits the two dedicated selectors; the shared/Codex default remains unchanged.
pub fn native_env(command:&mut tokio::process::Command,env:&HashMap<String,String>) {
    vqro::native_process::native_env(command,env);
    for key in ["VQRO_TESTING_SOCKET", "VQRO_TESTING_STATE_DIR"] {
        if let Some(value)=env.get(key) { command.env(key,value); }
    }
}
impl Native {
    #[allow(dead_code)] // Public compatibility entry for independent native transport/admission fixtures.
    pub async fn spawn(argv: &[String], cwd: &std::path::Path, env: &HashMap<String,String>, observe: Observe) -> Result<Self, Error> {
        Self::spawn_guarded(argv,cwd,env,observe,false).await
    }
    pub async fn spawn_guarded(argv:&[String],cwd:&std::path::Path,env:&HashMap<String,String>,observe:Observe,required:bool)->Result<Self,Error>{
        let guard=final_guard::Guard::new(required);let watched=guard.clone();
        let observer=Arc::new(move|event|{watched.observe(&event);observe(event);});
        Process::spawn_with_env(argv,cwd,env,Arc::new(PiCodec),observer,native_env).await.map(|process|Self(process,guard))
    }
    #[cfg_attr(test,allow(dead_code))] // Independent native path fixtures do not publish resource facts.
    pub fn saved_guard_fact(&self)->Option<Value>{self.1.fact()}
    async fn submit_checked(&self,command:&str,args:Value,deadline:tokio::time::Instant,timed:bool)->Result<Ticket,Error>{
        let Some(guard)=self.1.prepare(command,&args)? else{return if timed{self.0.submit_timed(command,args,deadline)}else{self.0.submit(command,args,deadline)};};
        // Pre-admission FIFO: no native writer slot, RPC, detached task or replay.
        // Dropping this future drops Prepared, revokes its UNSENT token and wakes
        // the next waiter. Metadata/abort never enter this queue.
        guard.ready(deadline).await?;
        guard.submit(|write|self.0.submit_guarded(command,args,deadline,write,timed))
    }
    pub async fn submit(&self,command:&str,args:Value,deadline:tokio::time::Instant)->Result<Ticket,Error>{self.submit_checked(command,args,deadline,false).await}
    #[cfg_attr(test,allow(dead_code))] // Production timed dispatch uses this; independent path fixtures omit diagnostics.
    pub async fn submit_timed(&self,command:&str,args:Value,deadline:tokio::time::Instant)->Result<Ticket,Error>{self.submit_checked(command,args,deadline,true).await}
    pub async fn call(&self,command:&str,args:Value,timeout:std::time::Duration)->Result<Reply,Error>{
        let deadline=tokio::time::Instant::now()+timeout;
        let mut ticket=self.submit(command,args,deadline).await?;
        match tokio::time::timeout_at(deadline,ticket.reply()).await{
            Ok(reply)=>reply,
            Err(_) if ticket.cancel_before_write() || !ticket.write_begun()=>Err(Error{kind:"timeout",message:"native deadline before dispatch".into(),may_have_acted:false}),
            Err(_)=>Err(Error{kind:"timeout",message:"native response deadline; outcome unknown after a write, never resent".into(),may_have_acted:true}),
        }
    }
}
impl Deref for Native {
    type Target = Process;
    fn deref(&self) -> &Self::Target { &self.0 }
}
