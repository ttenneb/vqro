//! Pure, bounded native facts shared by state and independent source fixtures.
use serde_json::{json,Value};
pub const KEY:&str="vqro.saved-session.v1";
pub fn parse(record:&Value)->Option<Value>{
    if record["type"]!="extension_ui_request" || record["method"]!="setStatus" || record["statusKey"]!=KEY{return None;}
    let text=record["statusText"].as_str().filter(|text|text.len()<=8192)?;
    let value:Value=serde_json::from_str(text).ok()?;
    if value["v"]!=1 || !matches!(value["state"].as_str(),Some("current"|"pending"|"stale"|"unconfirmed")){return None;}
    let session=value["session"].as_str().filter(|id|!id.is_empty() && id.len()<=256)?;
    let file=value["file"].as_str().filter(|file|!file.is_empty() && file.len()<=4096 && !file.chars().any(char::is_control))?;
    let reason=match value["reason"].as_str(){
        Some(reason @ ("native_identity_unavailable"|"not_saved"|"not_persisted"|"saved_file_missing"|"saved_observation_unavailable"|
            "native_observation_unavailable"|"observation_budget"|"binding_changed"|"file_racing"|"header_mismatch"|
            "file_replaced"|"file_truncated"|"saved_file_rewritten"|"unchanged"|"saved_records_not_loaded"|"native_cut_unconfirmed"|
            "membership_unavailable"|"sample_loaded"|"baseline_only"|"prior_binding_fence"))=>reason,_=>"unconfirmed",
    };
    let state=if value["state"]=="stale" && reason!="saved_records_not_loaded"{"unconfirmed"}else{value["state"].as_str().unwrap()};
    let mut fact=json!({"v":1,"session":session,"file":file,"state":state,"reason":reason,"source":"native.input_guard"});
    // Current pending state cannot prove a historical queue count before a file change.
    if matches!(value["state"].as_str(),Some("stale"|"unconfirmed")){
        fact["queued_before_change"]=Value::Null;
        fact["pending_at_observation"]=value["pending_at_observation"].as_bool().map_or(Value::Null,Value::Bool);
    }
    Some(fact)
}
pub fn matches(fact:&Value,metadata:&Value)->bool{
    fact["session"].is_string() && fact["file"].is_string()
        && fact["session"]==metadata["sessionId"] && fact["file"]==metadata["sessionFile"]
}
pub fn fenced(fact:Option<&Value>)->bool{fact.is_some_and(|fact|matches!(fact["state"].as_str(),Some("stale"|"unconfirmed")))}

#[cfg(test)]mod tests{
    use super::*;
    fn record(value:Value)->Value{json!({"type":"extension_ui_request","method":"setStatus","statusKey":KEY,"statusText":value.to_string()})}
    #[test]fn bounded_projection_never_fabricates_native_queue_counts(){
        for count in [json!(0),json!(3),json!(true),Value::Null]{
            let fact=parse(&record(json!({"v":1,"session":"s","file":"/saved","state":"stale","reason":"saved_records_not_loaded","queued_before_change":count,"credential":"not projected"}))).unwrap();
            assert!(fact.get("credential").is_none());assert_eq!(fact["queued_before_change"],Value::Null);
            assert!(fenced(Some(&fact)));assert!(matches(&fact,&json!({"sessionId":"s","sessionFile":"/saved"})));
            assert!(!matches(&fact,&json!({"sessionId":"new","sessionFile":"/saved"})));
        }
    }
    #[test]fn malformed_or_unsupported_native_status_is_not_authority(){
        for value in [json!({"v":2,"state":"stale"}),json!({"v":1,"session":"s","file":"/saved","state":"other"})]{assert!(parse(&record(value)).is_none());}
        assert!(!fenced(Some(&json!({"state":"current"}))));
    }
}
