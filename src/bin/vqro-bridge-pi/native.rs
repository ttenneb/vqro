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

struct PiCodec;
impl Codec for PiCodec {
    fn name(&self) -> &'static str { "Pi" }
    fn oversized_record(&self, prefix:&[u8], bytes:u64) -> Option<RecordOmission> {
        // agent_end repeats a whole turn; its aggregate is unbounded even when every
        // message_end fits. All frame types use this bounded, explicitly lossy fallback.
        let kind=envelope_type(prefix);
        Some(RecordOmission {record:json!({"type":"native_record_omitted","bytes":bytes,"limit":MAX_RECORD}),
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

#[derive(Clone)]
pub struct Native(Process);
/// Pi alone admits the two dedicated selectors; the shared/Codex default remains unchanged.
pub fn native_env(command:&mut tokio::process::Command,env:&HashMap<String,String>) {
    vqro::native_process::native_env(command,env);
    for key in ["VQRO_TESTING_SOCKET", "VQRO_TESTING_STATE_DIR"] {
        if let Some(value)=env.get(key) { command.env(key,value); }
    }
}
impl Native {
    pub async fn spawn(argv: &[String], cwd: &std::path::Path, env: &HashMap<String,String>, observe: Observe) -> Result<Self, Error> {
        Process::spawn_with_env(argv, cwd, env, Arc::new(PiCodec), observe, native_env).await.map(Self)
    }
}
impl Deref for Native {
    type Target = Process;
    fn deref(&self) -> &Self::Target { &self.0 }
}
