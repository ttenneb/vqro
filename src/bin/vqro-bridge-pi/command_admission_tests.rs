//! Explicit command outcomes at held writer/ACK boundaries. Private Python fixtures only, no sleeps.
use super::*;

#[tokio::test]
async fn prompt_command_expired_behind_held_writer_reports_rejected_without_a_prompt_write() {
    let root=tempfile::tempdir().unwrap();
    let script=r#"
import json,pathlib,socket,sys
root=pathlib.Path(sys.argv[1])
control=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
control.bind(str(root/'control.sock'));control.listen(1)
def emit(value): print(json.dumps(value),flush=True)
def response(row): emit({'type':'response','id':row['id'],'command':row['type'],'success':True,'data':{}})
def record(row):
 with (root/'ledger').open('a') as out: out.write(json.dumps(row)+'\n')
emit({'type':'fixture_ready'})
first=sys.stdin.buffer.read(1)
emit({'type':'fixture_write_started'})
connection,_=control.accept();connection.recv(1);connection.close()
row=json.loads(first+sys.stdin.buffer.readline());record(row);response(row)
for line in sys.stdin.buffer:
 row=json.loads(line);record(row);response(row)
"#;
    let (stage,mut observed)=tokio::sync::watch::channel(0u8);
    let observe=Arc::new(move |event:native::Event| {
        if let native::Event::Record(row)=event {
            if row["type"]=="fixture_ready" {stage.send_replace(1);}
            if row["type"]=="fixture_write_started" {stage.send_replace(2);}
        }
    });
    let argv=vec!["/usr/bin/python3".into(),"-u".into(),"-c".into(),script.into(),root.path().to_string_lossy().into_owned()];
    let (shared,provider,_core)=fixture_native_observed(root.path(),&argv,Some(observe)).await;
    tokio::time::timeout(Duration::from_secs(3),observed.wait_for(|stage|*stage>=1)).await.unwrap().unwrap();
    let native=shared.native.get().unwrap();
    let mut filler=native.submit("fixture_filler",json!({"padding":"x".repeat(512*1024)}),Instant::now()+Duration::from_secs(30)).await.unwrap();
    tokio::time::timeout(Duration::from_secs(3),observed.wait_for(|stage|*stage>=2)).await.unwrap().unwrap();
    assert!(filler.write_begun(),"the native fixture observed an actual first byte");
    assert!(!filler.written(),"the fixture must still hold the actual native writer");
    shared.agent.lock().unwrap().commands.observe(&json!({"commands":[{"name":"example"}]}));
    tokio::time::pause();
    let outcome=command(&shared,&provider,&json!({"name":"example"}),Instant::now()+Duration::from_secs(1)).await.unwrap();
    let Outcome::Dispatched(Some(data))=outcome else {panic!("local command admission")};
    let operation=data["operation"].as_str().unwrap().to_owned();
    tokio::time::advance(Duration::from_secs(2)).await;
    tokio::time::resume();
    let mut release=tokio::net::UnixStream::connect(root.path().join("control.sock")).await.unwrap();
    release.write_all(b"go").await.unwrap();drop(release);
    filler.reply().await.unwrap();
    native.call("fixture_barrier",json!({}),Duration::from_secs(2)).await.unwrap();
    until(&shared,"the correlated command expiry",|s|s.agent.lock().unwrap().journal.entity("_control",&operation).is_some()).await;
    let value=shared.agent.lock().unwrap().journal.entity("_control",&operation).unwrap().1.clone();
    let rows:Vec<Value>=std::fs::read_to_string(root.path().join("ledger")).unwrap().lines()
        .map(|line|serde_json::from_str(line).unwrap()).collect();
    dispose(&shared,&provider).await;
    assert_eq!(value["outcome"],"rejected");
    assert!(!rows.iter().any(|row|row["type"]=="prompt"));
}

#[tokio::test]
async fn queued_new_session_keeps_its_operation_when_native_readback_fails() {
    let root=tempfile::tempdir().unwrap();
    let script=r#"
import json,pathlib,sys,threading
root=pathlib.Path(sys.argv[1]);release=threading.Event();output=threading.Lock()
def emit(value):
 with output: print(json.dumps(value),flush=True)
def response(row,success=True): emit({'type':'response','id':row['id'],'command':row['type'],'success':success,'data':{},'error':None if success else 'fixture readback refused'})
def finish(row): release.wait();response(row)
for line in sys.stdin:
 row=json.loads(line)
 with (root/'ledger').open('a') as out: out.write(json.dumps(row)+'\n')
 if row['type']=='new_session': threading.Thread(target=finish,args=(row,),daemon=True).start()
 elif row['type']=='get_state': response(row,False)
 elif row['type']=='fixture_release': release.set();response(row)
 else: response(row)
"#;
    let argv=vec!["/usr/bin/python3".into(),"-u".into(),"-c".into(),script.into(),root.path().to_string_lossy().into_owned()];
    let (shared,provider,_core)=fixture_native(root.path(),&argv).await;
    let source_epoch=shared.agent.lock().unwrap().epoch().to_owned();
    let outcome=command(&shared,&provider,&json!({"name":"new_session"}),Instant::now()+Duration::from_secs(3)).await.unwrap();
    let Outcome::Dispatched(Some(data))=outcome else {panic!("local new_session admission")};
    let operation=data["operation"].as_str().unwrap().to_owned();
    let native=shared.native.get().unwrap();
    native.call("fixture_barrier",json!({}),Duration::from_secs(2)).await.unwrap();
    assert!(shared.agent.lock().unwrap().journal.entity("_control",&operation).is_none(),"ACK is still held");
    native.call("fixture_release",json!({}),Duration::from_secs(2)).await.unwrap();
    let result=tokio::time::timeout(Duration::from_secs(3),async {
        loop {
            let changed=shared.changed.notified();tokio::pin!(changed);changed.as_mut().enable();
            if let Some((_,value))=shared.agent.lock().unwrap().journal.entity("_control",&operation) {break value.clone();}
            changed.await;
        }
    }).await;
    let rows:Vec<Value>=std::fs::read_to_string(root.path().join("ledger")).unwrap().lines()
        .map(|line|serde_json::from_str(line).unwrap()).collect();
    dispose(&shared,&provider).await;
    let value=result.expect("admitted operation must publish its qualified readback failure");
    assert_eq!(value["source_epoch"],source_epoch);
    assert_eq!(value["native_success"],true);
    assert_eq!(value["value_evidence"],"unknown");
    assert_ne!(value["session_changed"],true);
    assert_eq!(rows.iter().filter(|row|row["type"]=="new_session").count(),1);
}
