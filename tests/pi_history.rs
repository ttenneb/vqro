//! A real private native process would emit >cap history if asked. No model/runtime/login.
#[path="support/python.rs"] mod test_python;
#[allow(dead_code)] #[path="../src/bin/vqro-bridge-pi/native.rs"] mod native;
#[path="../src/bin/vqro-bridge-pi/history.rs"] mod history;
use std::{collections::HashMap,sync::Arc,time::Duration};
use serde_json::{json,Value};

const CHILD:&str=r#"
import json,os,sys
for line in sys.stdin:
 r=json.loads(line)
 with open(os.environ['LEDGER'],'a') as f:f.write(r['type']+'\n')
 data={'sessionId':'history-test','sessionFile':os.environ['SESSION'],'messageCount':1024,'isStreaming':False}
 if r['type']=='get_messages':data={'messages':[{'role':'user','content':'x'*1100} for _ in range(1024)]}
 print(json.dumps({'type':'response','id':r['id'],'command':r['type'],'success':True,'data':data}),flush=True)
"#;

fn header()->Value {json!({"type":"session","version":3,"id":"history-test"})}
fn message(id:&str,parent:Value,text:&str)->Value {json!({"type":"message","id":id,"parentId":parent,"message":{"role":"user","content":text}})}
fn saved(rows:&[Value],count:u64)->(tempfile::TempDir,Value) {
    let root=tempfile::tempdir().unwrap();let file=root.path().join("session.jsonl");
    std::fs::write(&file,rows.iter().map(|r|serde_json::to_string(r).unwrap()+"\n").collect::<String>()).unwrap();
    let metadata=json!({"sessionFile":file,"sessionId":"history-test","messageCount":count});
    (root,metadata)
}

#[test]
fn bounded_tail_follows_only_the_last_parent_chain() {
    let (_root,state)=saved(&[header(),message("root",Value::Null,"root"),message("abandoned",json!("root"),"abandoned"),message("current",json!("root"),"current")],2);
    let tail=history::load(&state).unwrap();
    assert_eq!(tail.messages["messages"].as_array().unwrap().iter().map(|r|r["content"].as_str().unwrap()).collect::<Vec<_>>(),vec!["root","current"]);
    assert_eq!(tail.omitted,Some(0));
}

#[test]
fn relay63_custom_messages_are_not_missing_earlier_conversation() {
    let mut rows=vec![header()];
    for n in 0..48 {rows.push(message(&format!("m{n}"),if n==0{Value::Null}else{json!(format!("m{}",n-1))},"saved"));}
    for n in 0..4 {rows.push(json!({"type":"custom_message","id":format!("c{n}"),"parentId":if n==0{json!("m47")}else{json!(format!("c{}",n-1))},"content":"custom"}));}
    let (_root,state)=saved(&rows,52);
    let tail=history::load(&state).unwrap();
    assert_eq!(tail.messages["messages"].as_array().unwrap().len(),48);
    assert_eq!(tail.omitted,Some(0),"native custom records are not truncated standard messages");
}

#[test]
fn relay63_count_limit_counts_only_observed_standard_messages() {
    let mut rows=vec![header()];
    for n in 0..130 {rows.push(message(&format!("m{n}"),if n==0{Value::Null}else{json!(format!("m{}",n-1))},"saved"));}
    rows.push(json!({"type":"custom_message","id":"custom","parentId":"m129"}));
    let (_root,state)=saved(&rows,131);
    let tail=history::load(&state).unwrap();
    assert_eq!(tail.messages["messages"].as_array().unwrap().len(),128);
    assert_eq!(tail.omitted,Some(2));
}

#[test]
fn unknown_unreadable_or_single_oversized_record_skips_history() {
    let mut unknown=header();unknown["version"]=json!(99);
    let (_root,state)=saved(&[unknown],1);assert!(history::load(&state).is_none());
    assert!(history::load(&json!({"sessionFile":"/missing/pi-test-session"})).is_none());
    let (_root,state)=saved(&[header(),message("huge",Value::Null,&"x".repeat(history::TAIL_BYTES as usize+1))],1);
    assert!(history::load(&state).is_none());
}

#[test]
fn compaction_boundary_counts_only_observed_standard_messages_without_native_total() {
    let (_root,mut state)=saved(&[header(),message("old",Value::Null,"old"),json!({"type":"compaction","id":"cut","parentId":"old"}),message("new",json!("cut"),"new")],2);
    let tail=history::load(&state).unwrap();assert_eq!(tail.omitted,Some(1));
    assert_eq!(tail.messages["messages"].as_array().unwrap().len(),1);
    state.as_object_mut().unwrap().remove("messageCount");assert_eq!(history::load(&state).unwrap().omitted,Some(1));
}

#[tokio::test]
async fn long_resumed_history_never_closes_native_rpc() {
    let root=tempfile::tempdir().unwrap();
    let file=root.path().join("session.jsonl");
    let mut body=serde_json::to_string(&json!({"type":"session","version":3,"id":"history-test"})).unwrap()+"\n";
    for n in 0..1024 {body+=&(serde_json::to_string(&json!({"type":"message","id":format!("m{n}"),"parentId":if n==0{Value::Null}else{json!(format!("m{}",n-1))},"message":{"role":"user","content":"x".repeat(1100)}})).unwrap()+"\n");}
    std::fs::write(&file,body).unwrap();
    assert!(std::fs::metadata(&file).unwrap().len()>native::MAX_RECORD as u64);
    let env=HashMap::from([("HOME".into(),root.path().to_string_lossy().into_owned()),("PATH".into(),"/usr/bin:/bin".into()),("SESSION".into(),file.to_string_lossy().into_owned()),("LEDGER".into(),root.path().join("ledger").to_string_lossy().into_owned())]);
    let process=native::Native::spawn(&[test_python::python().into(),"-u".into(),"-c".into(),CHILD.into()],root.path(),&env,Arc::new(|_|{})).await.unwrap();
    let state=process.call("get_state",json!({}),Duration::from_secs(2)).await.unwrap();
    let tail=history::load(&state.data).expect("bounded native tail");
    assert_eq!(tail.messages["messages"].as_array().unwrap().len(),128);
    assert_eq!(tail.omitted,None,"unseen ancestors cannot be counted using native totals");
    let survived=process.call("get_state",json!({}),Duration::from_secs(2)).await;
    let alive=process.alive();
    process.stop();let _=tokio::time::timeout(Duration::from_secs(2),process.exited()).await;
    assert!(alive && survived.is_ok(),"history retrieval killed/disconnected resumed native RPC: {survived:?}");
    assert_eq!(state.data["messageCount"],1024);
    assert_eq!(std::fs::read_to_string(root.path().join("ledger")).unwrap(),"get_state\nget_state\n");
}
