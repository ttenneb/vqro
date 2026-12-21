//! The only extension-owned custom-message details allowed into public items.
use serde_json::{json,Value};

pub fn project(details:&Value)->Option<Value>{
    let status=details.get("vqro_status")?.as_object()?;
    let id=status.get("id")?.as_str()?;
    if id.is_empty() || id.len()>64 || !id.bytes().all(|b|b.is_ascii_alphanumeric() || matches!(b,b'_'|b'.'|b'-')){return None;}
    let state=status.get("state")?.as_str()?;
    if !matches!(state,"out_of_date"|"unavailable"|"failed"|"ok"){return None;}
    // Reconstruct rather than clone: future/unknown fields and all other details stay private.
    let value=json!({"id":id,"state":state});
    (vqro::limits::encoded_bytes(&value)<=128).then_some(value)
}
