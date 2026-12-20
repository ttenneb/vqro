//! Bounded native working input for the current started assistant only. No display notes are retained here.
use serde_json::{json,Value};
use unicode_segmentation::UnicodeSegmentation;
use vqro::limits::encoded_bytes;
pub const MAX_BYTES:usize=512*1024;
pub const MAX_PARTS:usize=4096;
const PREFIX_BYTES:usize=48*1024;

fn prefix(text:&str,limit:usize)->&str{
    let end=text.grapheme_indices(true).map(|(at,g)|at+g.len()).take_while(|end|*end<=limit).last().unwrap_or(0);&text[..end]
}
/// Source prefixes have byte counts, not generated suffixes. Their native slots never disappear.
fn compact(block:&Value,limit:usize)->Value{
    if encoded_bytes(block)<=limit{return block.clone();}
    let tool=block["type"]=="toolCall";
    let text=if block.get("_source_bytes").is_some(){block["text"].as_str().unwrap_or("").to_owned()}
        else if tool{block["arguments"].to_string()}
        else if let Some(text)=block["text"].as_str(){text.to_owned()}
        else{block.to_string()};
    let bytes=block["_source_bytes"].as_u64().unwrap_or(text.len() as u64);
    let mut out=if tool{
        let mut value=json!({"type":"toolCall","id":block["id"],"name":block["name"],"arguments":null});
        if let Some(status)=block.get("status"){value["status"]=status.clone();}value
    }else{json!({"type":if block["type"]=="thought"{"thought"}else{"text"}})};
    let kept=prefix(&text,limit);
    out["text"]=json!(kept);
    // Dropping opaque metadata alone must not turn subsequent deltas into count-only updates.
    if (kept.len() as u64)<bytes{out["_source_bytes"]=json!(bytes);}
    if encoded_bytes(&out)<encoded_bytes(block){out}else{block.clone()}
}
fn fit_source(message:&mut Value)->bool{
    if encoded_bytes(message)<=MAX_BYTES{return true;}
    // Make room for later native slots by reducing source prefixes, never by flattening the list.
    for limit in [64,0]{
        if let Some(parts)=message["content"].as_array_mut(){for part in parts{*part=compact(part,limit);}}
        if encoded_bytes(message)<=MAX_BYTES{return true;}
    }
    false
}
pub struct Draft {message:Value,refused:bool}
impl Draft {
    /// Caller supplies normalized native blocks, not journal/display blocks.
    pub fn new(mut message:Value)->Self{
        let mut refused=false;
        if !message["content"].is_array(){message["content"]=json!([]);}
        let parts=message["content"].as_array_mut().unwrap();
        if parts.len()>MAX_PARTS{parts.truncate(MAX_PARTS);refused=true;}
        for part in parts{*part=compact(part,if part["type"]=="thought"{MAX_BYTES}else{PREFIX_BYTES});}
        if !fit_source(&mut message){
            refused=true;
            // A native header/identity can itself exceed the cap. Keep only its bounded identity witness.
            let stamp=message["timestamp"].as_u64().filter(|n|*n<(1u64<<53));
            let mut parts=message["content"].as_array_mut().unwrap().split_off(0);
            message=json!({"role":"assistant","content":[]});if let Some(stamp)=stamp{message["timestamp"]=json!(stamp);}
            while !parts.is_empty(){message["content"]=json!(parts);if fit_source(&mut message){break;}parts=message["content"].as_array_mut().unwrap().split_off(0);parts.pop();}
        }
        debug_assert!(encoded_bytes(&message)<=MAX_BYTES);Self {message,refused}
    }
    pub fn timestamp(&self)->&Value{&self.message["timestamp"]}
    pub fn usage(&self)->Option<&Value>{self.message.get("usage")}
    #[cfg(test)]
    pub fn stats(&self)->(usize,usize){(encoded_bytes(&self.message),self.message["content"].as_array().unwrap().len())}
    /// Returns false only for an invalid native delta. Capacity refusal freezes this draft visibly.
    pub fn apply(&mut self,event:&Value,usage:Option<&Value>)->bool{
        if self.refused{return true;}
        let Some(index)=event["contentIndex"].as_u64().and_then(|n|usize::try_from(n).ok())else{return false;};
        let Some(kind)=event["type"].as_str()else{return false;};
        let (block_kind,field)=match kind{
            "text_start"|"text_delta"|"text_end"=>("text","text"),
            "thinking_start"|"thinking_delta"|"thinking_end"=>("thought","text"),
            "toolcall_start"|"toolcall_delta"|"toolcall_end"=>("toolCall","arguments"),_=>return false,
        };
        let mut candidate=self.message.clone();let parts=candidate["content"].as_array_mut().unwrap();
        if index>parts.len(){return false;}
        if kind.ends_with("_start") && index==parts.len(){
            if index==MAX_PARTS{self.refused=true;return true;}
            parts.push(if block_kind=="toolCall"{
                let (Some(id),Some(name))=(event["id"].as_str(),event["toolName"].as_str())else{return false;};
                json!({"type":"toolCall","id":id,"name":name,"arguments":null})
            }else{json!({"type":block_kind,field:""})});
        }
        let Some(block)=parts.get_mut(index)else{return false;};if block["type"]!=block_kind{return false;}
        match kind{
            "text_delta"|"thinking_delta"=>{
                let Some(delta)=event["delta"].as_str()else{return false;};
                if let Some(bytes)=block["_source_bytes"].as_u64(){block["_source_bytes"]=json!(bytes.saturating_add(delta.len() as u64));}
                else{let Some(text)=block[field].as_str()else{return false;};block[field]=json!(text.to_owned()+delta);}
            },
            "text_end"|"thinking_end"=>{
                let Some(text)=event["content"].as_str()else{return false;};
                block[field]=json!(text);block.as_object_mut().unwrap().remove("_source_bytes");
            },
            "toolcall_end"=>{
                let tool=&event["toolCall"];
                if tool["type"]!="toolCall" || tool["id"]!=block["id"] || tool["name"]!=block["name"]{return false;}
                *block=tool.clone();
            },_=>{}, // Native argument fragments remain unknown until toolcall_end.
        }
        *block=compact(block,if block_kind=="thought"{MAX_BYTES}else{PREFIX_BYTES});
        if let Some(usage)=usage{candidate["usage"]=usage.clone();}
        if !fit_source(&mut candidate){self.refused=true;return true;}
        self.message=candidate;true
    }
    /// Projection copy only. Never feed the generated refusal note back into this draft.
    pub fn projection(&self)->Value{
        let mut message=self.message.clone();
        if self.refused{
            message["_stream_refused"]=json!(true);
            message["content"].as_array_mut().unwrap().push(json!({"type":"text","_stream_limit":true,"_display_note":true,
                "text":"This message is too large to keep updating here; see Pi."}));
        }
        message
    }
}
