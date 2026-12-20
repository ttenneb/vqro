#[allow(dead_code)] #[path="../src/bin/vqro-bridge-pi/native.rs"] mod native;
#[allow(dead_code)] #[path="../src/bin/vqro-bridge-pi/admission.rs"] mod admission;
#[allow(dead_code)] #[path="../src/bin/vqro-bridge-pi/contract.rs"] mod contract;
#[path="../src/bin/vqro-bridge-pi/configuration.rs"] mod configuration;
use configuration::Configuration;
use serde_json::{json,Value};
fn state()->Value{json!({"model":{"provider":"custom/provider","id":"model/one","name":"Native name"},"thinkingLevel":"low","steeringMode":"one-at-a-time","followUpMode":"all","autoCompactionEnabled":true})}
fn make()->Configuration{let mut c=Configuration::default();c.observe_models(&json!({"models":[state()["model"].clone(),{"provider":"p","id":"second","name":"Second"}]}));c.observe_levels(&json!({"levels":["off","low","high"]}));c.rebuild(&state());c}
fn option<'a>(c:&'a Configuration,id:&str)->&'a Value{c.options().iter().find(|row|row["id"]==id).unwrap()}
#[test]
fn real_array_and_container_metadata_keep_native_ids_unambiguous(){
    let c=make();let o=option(&c,"model");let change=c.prepare("model",&o["value"],Some(&o["rev"]),&state()).unwrap();
    assert_eq!(change.command,"set_model");assert_eq!(change.args,json!({"provider":"custom/provider","modelId":"model/one"}));assert_eq!(change.id,"model");assert!(c.matches(&change));
    let mut array=Configuration::default();array.observe_models(&json!([state()["model"].clone()]));array.observe_levels(&json!(["low"]));array.rebuild(&state());assert_eq!(option(&array,"thinking_level")["choices"],json!([{"value":"low","label":"low"}]));
}
#[test]
fn stale_revision_and_unoffered_or_wrong_type_values_reject_before_transport(){
    let c=make();
    assert_eq!(c.prepare("model",&json!("made-up"),None,&state()).err().unwrap().kind,"invalid");
    assert_eq!(c.prepare("steering_mode",&json!("all"),Some(&json!(99)),&state()).err().unwrap().kind,"stale");
    assert_eq!(c.prepare("auto_compaction",&json!(0),None,&state()).err().unwrap().kind,"invalid");
    assert_eq!(c.prepare("unknown",&Value::Null,None,&state()).err().unwrap().kind,"unsupported");
    assert_eq!(c.prepare("thinking_level",&json!("xhigh"),None,&state()).err().unwrap().kind,"invalid");
}
#[test]
fn option_revisions_change_only_with_reported_value_or_descriptor(){
    let mut c=make();let before=option(&c,"steering_mode")["rev"].clone();c.rebuild(&state());assert_eq!(option(&c,"steering_mode")["rev"],before);
    let change=c.prepare("steering_mode",&json!("all"),None,&state()).unwrap();assert!(!c.matches(&change));
    let mut next=state();next["steeringMode"]=json!("all");c.rebuild(&next);assert!(c.matches(&change));assert!(option(&c,"steering_mode")["rev"].as_u64()>before.as_u64());
}
#[test]
fn publication_projection_uses_explicit_account_metadata_and_real_envelope(){
    let c=make();let mut data=json!({"agent":{"v":0,"config":c.options(),"commands":[],"account":{"id":"named","native_provider":"custom/provider"}},"queues":["界\\\"".repeat(9000)]});
    configuration::fit_facts(&mut data,Some("custom/provider"));
    assert!(configuration::facts_bytes(&data)<=configuration::MAX_FACTS_BYTES);
    assert_eq!(data["agent"]["account"]["native_provider"],"custom/provider");
    assert!(configuration::ACCOUNT_REFUSAL.contains("new input would be refused"));
}
#[test]
fn unresolved_setter_masks_old_values_and_prevents_another_claim(){
    let mut c=make();c.pending=true;c.rebuild(&state());assert!(option(&c,"model")["value"].is_null());assert!(option(&c,"model")["incomplete"].is_array());
    assert_eq!(c.prepare("steering_mode",&json!("all"),None,&state()).err().unwrap().kind,"busy");
    c.pending=false;c.rebuild(&state());assert!(!option(&c,"model")["value"].is_null());
}
#[test]
fn recorded_catalogue_keeps_every_provider_and_late_model_switchable(){
    let recorded:Value=serde_json::from_str(include_str!("fixtures/pi_metadata_1.5.2.json")).unwrap();
    let rows=recorded["get_available_models"]["models"].as_array().unwrap();
    let mut c=Configuration::default();c.observe_models(&recorded["get_available_models"]);c.rebuild(&recorded["get_state"]);
    let choices=option(&c,"model")["choices"].as_array().unwrap();
    assert_eq!(choices.len(),rows.len());assert!(!c.incomplete);
    for row in rows {
        let value=json!(json!([row["provider"],row["id"]]).to_string());
        let change=c.prepare("model",&value,None,&recorded["get_state"]).unwrap();
        assert_eq!(change.args,json!({"provider":row["provider"],"modelId":row["id"]}));
    }
    assert!(serde_json::to_vec(c.options()).unwrap().len()<56*1024);
    assert_eq!(option(&c,"model")["choice_status"],"switchable_now");
    assert!(choices.iter().all(|choice|choice["group"].is_string()));
}
#[test]
fn current_model_outside_native_availability_is_display_only(){
    let mut c=Configuration::default();c.observe_models(&json!({"models":[{"provider":"other-account","id":"new"}]}));c.rebuild(&state());
    let value=option(&c,"model")["value"].clone();
    assert!(c.prepare("model",&value,None,&state()).is_err(),"a current model is not evidence of native set_model availability");
}
#[test]
fn catalog_limits_disclose_omissions_and_never_promote_unoffered_current(){
    let mut c=Configuration::default();let count=configuration::MAX_MODELS+1;
    let rows:Vec<_>=(0..count).map(|n|json!({"provider":"p","id":format!("model-{n}"),"name":"bounded"})).collect();c.observe_models(&json!({"models":rows}));c.rebuild(&state());
    let shown=option(&c,"model")["choices"].as_array().unwrap().len();
    assert!(c.incomplete);assert!(shown<count);assert!(shown<=configuration::MAX_MODELS);
    assert!(serde_json::to_vec(&option(&c,"model")["choices"]).unwrap().len()<=configuration::MODEL_CHOICES_BYTES);
    assert!(option(&c,"model")["description"].as_str().unwrap().contains(&format!("{} more models not shown",count-shown)));
    assert!(c.prepare("model",&option(&c,"model")["value"],None,&state()).is_err());
    let mut unknown=Configuration::default();unknown.observe_models(&json!({"wrong":[]}));unknown.observe_levels(&json!({"wrong":[]}));unknown.rebuild(&json!({}));assert!(unknown.options().is_empty());assert!(unknown.incomplete);
}
