//! Prefix-only, explicitly incomplete display projection. Never native settlement or reply evidence.
use serde::de::{DeserializeSeed,IgnoredAny,MapAccess,Visitor};
use serde_json::{json,Value};

const PREVIEW_BYTES:usize=16*1024;

struct Scalar;
impl<'de> DeserializeSeed<'de> for Scalar {
    type Value=Option<Value>;
    fn deserialize<D:serde::Deserializer<'de>>(self,de:D)->Result<Self::Value,D::Error>{de.deserialize_any(self)}
}
impl<'de> Visitor<'de> for Scalar {
    type Value=Option<Value>;
    fn expecting(&self,f:&mut std::fmt::Formatter)->std::fmt::Result{f.write_str("small metadata scalar")}
    fn visit_str<E:serde::de::Error>(self,text:&str)->Result<Self::Value,E>{Ok((text.len()<=256).then(||json!(text)))}
    fn visit_bool<E:serde::de::Error>(self,value:bool)->Result<Self::Value,E>{Ok(Some(json!(value)))}
    fn visit_u64<E:serde::de::Error>(self,value:u64)->Result<Self::Value,E>{Ok(Some(json!(value)))}
    fn visit_i64<E:serde::de::Error>(self,_value:i64)->Result<Self::Value,E>{Ok(None)}
    fn visit_f64<E:serde::de::Error>(self,_value:f64)->Result<Self::Value,E>{Ok(None)}
    fn visit_unit<E:serde::de::Error>(self)->Result<Self::Value,E>{Ok(None)}
    fn visit_seq<A:serde::de::SeqAccess<'de>>(self,mut seq:A)->Result<Self::Value,A::Error>{while seq.next_element::<IgnoredAny>()?.is_some(){}Ok(None)}
    fn visit_map<M:MapAccess<'de>>(self,mut map:M)->Result<Self::Value,M::Error>{while map.next_key::<IgnoredAny>()?.is_some(){map.next_value::<IgnoredAny>()?;}Ok(None)}
}
struct Headers<'a>{value:&'a mut Value,nested:bool,content:bool}
impl<'de> DeserializeSeed<'de> for Headers<'_> {
    type Value=();
    fn deserialize<D:serde::Deserializer<'de>>(self,de:D)->Result<(),D::Error>{de.deserialize_map(self)}
}
impl<'de> Visitor<'de> for Headers<'_> {
    type Value=();
    fn expecting(&self,f:&mut std::fmt::Formatter)->std::fmt::Result{f.write_str("native object prefix")}
    fn visit_map<M:MapAccess<'de>>(self,mut map:M)->Result<(),M::Error>{
        while let Some(key)=map.next_key::<String>()? {
            if self.nested && matches!(key.as_str(),"message"|"assistantMessageEvent") {
                self.value[&key]=json!({});
                map.next_value_seed(Headers{value:&mut self.value[&key],nested:false,content:self.content})?;
            }else if self.content && key=="content"{
                // Used only with the small display window: a complete small
                // body is not missing merely because later metadata is huge.
                let content=map.next_value::<Value>()?;
                self.value[&key]=content;
            }else if matches!(key.as_str(),"type"|"id"|"role"|"toolCallId"|"toolName"|"messageId"|"turnId"|"timestamp"|"durationMs"|"stopReason"|"isError"|"aborted"|"willRetry"|"contentIndex") {
                // Only complete, small scalar tokens become metadata. EOF during a token captures nothing.
                if let Some(value)=map.next_value_seed(Scalar)?{self.value[&key]=value;}
            }else{map.next_value::<IgnoredAny>()?;}
        }
        Ok(())
    }
}

fn display_prefix(prefix:&[u8])->Option<Value>{
    // Closing a cut string is display-only: only content from this value is used,
    // never ids, flags, stop reasons or lifecycle evidence. All metadata above
    // comes from complete tokens parsed independently from the original prefix.
    let maximum=prefix.len().min(PREVIEW_BYTES);
    for back in 0..=16 {
        let cut=maximum.saturating_sub(back);
        let (mut quoted,mut escaped)=(false,false);
        let mut stack=Vec::new();
        for &byte in &prefix[..cut] {
            if quoted {
                if escaped{escaped=false;}else if byte==b'\\'{escaped=true;}else if byte==b'"'{quoted=false;}
            }else{match byte{
                b'"'=>quoted=true,b'{'=>stack.push(b'}'),b'['=>stack.push(b']'),
                b'}'|b']'=>{if stack.pop()!=Some(byte){return None;}},_=>{}
            }}
            if stack.len()>64{return None;}
        }
        if !quoted || escaped{continue;}
        let mut bytes=prefix[..cut].to_vec();
        // Close only the display prefix. Role-specific omission metadata/notes
        // are added by the adapter, never spliced into native tool output.
        bytes.push(b'"');
        bytes.extend(stack.iter().rev());
        if let Ok(value)=serde_json::from_slice(&bytes){return Some(value);}
    }
    None
}

fn text_preview(source:&Value)->Option<Value>{
    if let Some(text)=source.as_str(){return Some(json!([{"type":"text","text":text}]));}
    let parts:Vec<_>=source.as_array()?.iter().filter_map(|part|{
        let kind=part["type"].as_str()?;
        let field=match kind{"text"|"thought"=>"text","thinking"=>"thinking",_=>return None};
        let text=part[field].as_str()?;
        // Repair is display text only: never a partial image or tool-call object/id.
        let mut value=json!({"type":kind});value[field]=json!(text);Some(value)
    }).collect();
    (!parts.is_empty()).then_some(Value::Array(parts))
}

pub fn project(prefix:&[u8],kind:Option<&str>,bytes:u64)->Value{
    let mut retained=json!({});
    let _=Headers{value:&mut retained,nested:true,content:false}.deserialize(&mut serde_json::Deserializer::from_slice(prefix));
    retained["_record_omitted"]=json!(true);retained["_record_bytes"]=json!(bytes);
    if let Some(kind)=kind{retained["type"]=json!(kind);}
    if matches!(kind,Some("message_start"|"message_update"|"message_end"|"tool_execution_update"|"tool_execution_end")) {
        if let Some(display)=display_prefix(prefix){
            let (source,destination)=if kind.is_some_and(|kind|kind.starts_with("message_")) {
                (&display["message"]["content"],"message")
            }else{(display.get("result").or_else(||display.get("partialResult")).unwrap_or(&Value::Null).get("content").unwrap_or(&Value::Null),"result")};
            if let Some(content)=text_preview(source){
                if !retained[destination].is_object(){retained[destination]=json!({});}
                retained[destination]["content"]=content;
            }
        }
    }
    if kind.is_some_and(|kind|kind.starts_with("message_")){
        let mut complete=json!({});
        let _=Headers{value:&mut complete,nested:true,content:true}.deserialize(&mut serde_json::Deserializer::from_slice(&prefix[..prefix.len().min(PREVIEW_BYTES)]));
        if let Some(content)=complete["message"].get("content").filter(|content|content.is_string()
            || content.as_array().is_some_and(|parts|parts.iter().all(|part|matches!(part["type"].as_str(),Some("text"|"thought"|"thinking"))))){
            retained["message"]["content"]=text_preview(content).unwrap_or_else(||json!([]));
            retained["message"]["_record_body_complete"]=json!(true);
        }
    }
    retained
}
