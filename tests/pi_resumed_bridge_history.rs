#![cfg(unix)] // Private Unix-socket provider-wire fixture, like codex_provider.rs.
//! Actual production Pi bridge startup, not an imported Native/loader component.
//! No installed runtime, real core/backend, login or model call.
#[path="support/python.rs"] mod test_python;
use std::{process::Stdio,sync::{Arc,Mutex},time::Duration};
use base64::Engine;
use serde_json::{json,Value};
use tokio::{net::UnixListener,process::Command,sync::watch};
use vqro::{provider_client::items::ItemView,rpc::{Incoming,Peer}};

const NATIVE:&str=r#"
import json,os,sys
if '--version' in sys.argv:
 print('1.5.2');sys.exit(0)
file=sys.argv[sys.argv.index('--session')+1]
auto=True
for line in sys.stdin:
 row=json.loads(line);kind=row['type']
 with open(os.environ['PI_STARTUP_LEDGER'],'a') as f:f.write(json.dumps({'type':kind,'pid':os.getpid(),'herdr':any(k.startswith('HERDR_') for k in os.environ)})+'\n')
 if kind=='get_state':data={'sessionId':'long-saved-session','sessionFile':file,'messageCount':1024,'isStreaming':False,'isCompacting':False,'pendingMessageCount':0,'autoCompactionEnabled':auto,'model':{'id':'fake','provider':'offline','input':['text']}}
 elif kind=='get_messages':data={'messages':[{'role':'user','content':'x'*1100} for _ in range(1024)]}
 elif kind=='get_commands':data={'commands':[]}
 elif kind=='get_available_models':data={'models':[{'id':'fake','provider':'offline','name':'Offline','input':['text']}]}
 elif kind=='get_available_thinking_levels':data={'levels':['off']}
 elif kind=='set_auto_compaction':
  auto=row['enabled'];data={}
  # Synthetic runtime output only: no prompt, model, file tool or real Pi session.
  thinking='Thinking prefix. '
  thinking+='x'*(95*1024-len(thinking))
  for event in [
   {'type':'message_end','message':{'role':'assistant','timestamp':1000,'stopReason':'toolUse','content':[
    {'type':'thinking','thinking':thinking},{'type':'toolCall','id':'call1','name':'read','arguments':{'path':'fixture.txt'}}]}},
   {'type':'tool_execution_start','toolCallId':'call1','toolName':'read','args':{'path':'fixture.txt'}},
   {'type':'tool_execution_end','toolCallId':'call1','toolName':'read','result':{'content':[{'type':'text','text':'fixture output'}]}}]:
   print(json.dumps(event),flush=True)
 else:data={}
 print(json.dumps({'type':'response','id':row['id'],'command':kind,'success':True,'data':data}),flush=True)
"#;

struct Core {
    peer:Peer,facts:Arc<Mutex<Value>>,bytes:Arc<Mutex<Vec<u8>>>,changed:watch::Receiver<u64>,reader:tokio::task::JoinHandle<()>,
}
impl Drop for Core {fn drop(&mut self){self.peer.close();self.reader.abort();}}
impl Core {
    async fn accept(listener:&UnixListener)->Self {
        let (stream,_)=tokio::time::timeout(Duration::from_secs(8),listener.accept()).await.expect("resumed bridge never registered (history RPC overflow?)").unwrap();
        let (read,write)=stream.into_split();let (peer,mut incoming)=Peer::spawn(read,write);
        let facts=Arc::new(Mutex::new(Value::Null));let observed=facts.clone();
        let bytes=Arc::new(Mutex::new(Vec::new()));let collected=bytes.clone();
        let (changed,rx)=watch::channel(0u64);let server=peer.clone();
        let reader=tokio::spawn(async move {
            while let Some(message)=incoming.recv().await {
                match message {
                    Incoming::Request{id,method,params}=>{
                        let result=match method.as_str(){
                            "hello"=>json!({"server":"private-test-core"}),
                            "provider.register"=>{
                                assert_eq!(params["role"],"runtime");assert_eq!(params["token"],"private-bootstrap");
                                json!({"provider":params["name"],"generation":1,"limits":{"stream_window_bytes":262144,"max_record_bytes":1048576}})
                            },
                            "provider.sync"=>{*observed.lock().unwrap()=params["resources"][0].clone();changed.send_modify(|n|*n+=1);json!({})},
                            // Optional fallback-view discovery is not needed for the item channel.
                            "resource.list"=>json!({"resources":[]}),
                            "workspace.get"=>Value::Null,
                            other=>panic!("unexpected core request {other}"),
                        };
                        server.respond(id,Ok(result));
                    },
                    Incoming::Notification{method,params}=>{
                        if method=="resource.upsert" {*observed.lock().unwrap()=params["facts"].clone();changed.send_modify(|n|*n+=1);}
                        if method=="stream.data" {
                            let data=base64::engine::general_purpose::STANDARD.decode(params["data"].as_str().unwrap()).unwrap();
                            collected.lock().unwrap().extend_from_slice(&data);changed.send_modify(|n|*n+=1);
                            server.notify("stream.credit",json!({"generation":1,"stream":params["stream"],"bytes":data.len()}));
                        }
                    }
                }
            }
        });
        Self {peer,facts,bytes,changed:rx,reader}
    }
    async fn wait(&mut self,predicate:impl Fn(&Self)->bool) {
        tokio::time::timeout(Duration::from_secs(8),async {loop {if predicate(self){return;}self.changed.changed().await.unwrap();}}).await.expect("bridge facts/items did not become ready");
    }
    fn fact(&self)->Value {self.facts.lock().unwrap().clone()}
    fn view(&self)->ItemView {let mut view=ItemView::new();view.feed(&self.bytes.lock().unwrap());view}
    async fn effect(&self,id:&str,op:&str,args:Value)->Value {
        self.peer.call_with_timeout("effect.invoke",json!({"generation":1,"effect":id,"author":"client:test","actor":"test","principal":"p:test","initiator":"test",
            "ref":"agent","incarnation":self.fact()["incarnation"],"op":op,"args":args,"deadline_ms":3000}),Duration::from_secs(5)).await.unwrap()
    }
}

#[tokio::test]
async fn resumed_bridge_with_over_cap_session_registers_projects_tail_and_controls_same_child() {
    let root=tempfile::tempdir().unwrap();let endpoint=root.path().join("core.sock");
    let listener=UnixListener::bind(&endpoint).unwrap();let session=root.path().join("session.jsonl");
    let mut body=serde_json::to_string(&json!({"type":"session","version":3,"id":"long-saved-session"})).unwrap()+"\n";
    for n in 0..1024 {body+=&(serde_json::to_string(&json!({"type":"message","id":format!("m{n}"),"parentId":if n==0{Value::Null}else{json!(format!("m{}",n-1))},
        "message":{"role":"user","content":format!("saved {n}: {}","x".repeat(1100))}})).unwrap()+"\n");}
    std::fs::write(&session,body).unwrap();assert!(std::fs::metadata(&session).unwrap().len()>1024*1024);
    let ledger=root.path().join("ledger.jsonl");let script=root.path().join("native.py");std::fs::write(&script,NATIVE).unwrap();
    let mut bridge=Command::new(env!("CARGO_BIN_EXE_vqro-bridge-pi"));
    bridge.env_clear().env("HOME",root.path()).env("PATH","/usr/bin:/bin").env("PI_CODING_AGENT_DIR",root.path()).env("PI_STARTUP_LEDGER",&ledger)
        .env("VQRO_SOCKET",&endpoint).env("VQRO_BRIDGE_TOKEN","private-bootstrap").current_dir(root.path())
        .args(["--name","pi-long-history","--instance","private-resume","--",test_python::python(),"-I"])
        .arg(&script).arg("--session").arg(&session).stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).kill_on_drop(true);
    let mut bridge=bridge.spawn().unwrap();let mut core=Core::accept(&listener).await;
    core.wait(|c|c.fact()["data"]["agent"]["state"]=="idle").await;
    let facts=core.fact();assert_eq!(facts["data"]["agent"]["session"]["id"],"long-saved-session");
    assert_eq!(facts["data"]["agent"]["queue"],json!([]));
    assert!(bridge.try_wait().unwrap().is_none());
    let opened=core.peer.call_with_timeout("stream.open",json!({"generation":1,"stream":1,"ref":"agent","incarnation":facts["incarnation"],"channel":"items","after":null,"window_bytes":262144}),Duration::from_secs(3)).await.unwrap();
    assert_eq!(opened["initial"],"reset");core.wait(|c|c.view().snapshots>=1).await;
    let view=core.view();let notice=&view.entity("notice","history").unwrap().1;
    assert_eq!(notice["text"],"Earlier messages not shown");
    assert_eq!(notice["display_hint"],"conversation_gap");
    assert_eq!(notice["native"]["reason"],"Earlier messages not shown (history limit)");
    assert_eq!(notice["position"],0);
    let bytes=core.bytes.lock().unwrap().clone();
    let historical:Vec<Value>=bytes.split(|b|*b==b'\n').filter(|line|!line.is_empty()).map(|line|serde_json::from_slice::<Value>(line).unwrap())
        .filter(|row|row["op"]=="put" && row["kind"]=="message" && row["value"]["historical"]==true).collect();
    assert_eq!(historical.len(),128);assert!(historical.iter().any(|r|r["value"]["content"][0]["text"].as_str().unwrap().starts_with("saved 1023:")));
    let before:Vec<Value>=std::fs::read_to_string(&ledger).unwrap().lines().map(|l|serde_json::from_str(l).unwrap()).collect();
    let pid=before[0]["pid"].clone();assert!(before.iter().all(|r|r["pid"]==pid && r["herdr"]==false));
    // A harmless native configuration control must still reach the SAME resumed child.
    let native=&facts["data"]["agent"];let option=native["config"].as_array().unwrap().iter().find(|o|o["id"]=="auto_compaction").unwrap();
    let controlled=core.effect("after-history","agent.configure",json!({"v":0,"caps_rev":native["caps"]["rev"],"epoch":native["epoch"],"id":"auto_compaction","rev":option["rev"],"value":false})).await;
    assert_eq!(controlled["outcome"],"observed", "{controlled}");
    core.wait(|c|c.fact()["data"]["agent"]["config"].as_array().is_some_and(|rows|rows.iter().any(|r|r["id"]=="auto_compaction" && r["value"]==false))).await;
    assert_eq!(core.fact()["data"]["agent"]["state"],"idle");assert!(bridge.try_wait().unwrap().is_none());
    core.wait(|c| c.bytes.lock().unwrap().split(|b|*b==b'\n').filter_map(|line|serde_json::from_slice::<Value>(line).ok())
        .any(|row|row["op"]=="put" && row["kind"]=="tool" && row["value"]["status"]=="completed")).await;
    // Use the production Python ItemView, transcript and Activity renderer on the actual bridge wire.
    let bytes=core.bytes.lock().unwrap().clone();
    let mut render=Command::new(test_python::python());
    render.env_clear().env("HOME",root.path()).env("PATH","/usr/bin:/bin")
        .arg(std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/pi_content_parts_render.py"))
        .stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped()).kill_on_drop(true);
    let mut render=render.spawn().unwrap();
    use tokio::io::AsyncWriteExt;
    render.stdin.take().unwrap().write_all(&bytes).await.unwrap();
    let rendered=tokio::time::timeout(Duration::from_secs(5),render.wait_with_output()).await.unwrap().unwrap();
    assert!(rendered.status.success(),"{}\n{}",String::from_utf8_lossy(&rendered.stdout),String::from_utf8_lossy(&rendered.stderr));
    println!("{}",String::from_utf8_lossy(&rendered.stdout));
    let after:Vec<Value>=std::fs::read_to_string(&ledger).unwrap().lines().map(|l|serde_json::from_str(l).unwrap()).collect();
    assert!(after.iter().any(|r|r["type"]=="set_auto_compaction" && r["pid"]==pid));
    assert!(after.iter().all(|r|r["pid"]==pid));
    let allowed=["get_state","get_commands","get_session_stats","get_available_models","get_available_thinking_levels","set_auto_compaction"];
    assert!(after.iter().all(|r|allowed.contains(&r["type"].as_str().unwrap())),"unexpected history/input/model command: {after:?}");
    let latest=core.fact();let native=&latest["data"]["agent"];
    core.effect("cleanup","agent.stop",json!({"v":0,"caps_rev":native["caps"]["rev"],"epoch":native["epoch"],"covers":["foreground","queued"]})).await;
    // agent.stop kills the owned native child: the host must not disguise that signal as success.
    assert_eq!(tokio::time::timeout(Duration::from_secs(5),bridge.wait()).await.unwrap().unwrap().code(),Some(71));
}

#[tokio::test]
async fn real_bridge_incarnation_survives_reconnect_changes_on_relaunch_and_qualifies_account_source() {
    use tokio::io::AsyncWriteExt;
    let root=tempfile::tempdir().unwrap();let endpoint=root.path().join("core.sock");
    let listener=UnixListener::bind(&endpoint).unwrap();let session=root.path().join("session.jsonl");
    std::fs::write(&session,"{\"type\":\"session\",\"id\":\"long-saved-session\",\"version\":3}\n").unwrap();
    let script=root.path().join("native.py");std::fs::write(&script,NATIVE).unwrap();
    let ledger=root.path().join("ledger.jsonl");
    let mut previous=None;
    for launch in 0..2 {
        let mut bridge=Command::new(env!("CARGO_BIN_EXE_vqro-bridge-pi"));
        bridge.env_clear().env("HOME",root.path()).env("PATH","/usr/bin:/bin").env("PI_CODING_AGENT_DIR",root.path())
            .env("PI_STARTUP_LEDGER",&ledger).env("VQRO_SOCKET",&endpoint).env("VQRO_BRIDGE_TOKEN","private-bootstrap")
            .current_dir(root.path()).args(["--name","pi-same-label","--instance","same-label","--",test_python::python(),"-I"])
            .arg(&script).arg("--session").arg(&session).stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).kill_on_drop(true);
        let mut bridge=bridge.spawn().unwrap();let mut core=Core::accept(&listener).await;
        core.wait(|c|c.fact()["data"]["agent"]["state"]=="idle").await;
        let facts=core.fact();let incarnation=facts["incarnation"].as_str().expect("native incarnation string").to_owned();
        assert!(!incarnation.is_empty() && incarnation.len()<=256);
        assert_ne!(incarnation,"same-label");assert_ne!(previous.as_ref(),Some(&incarnation));
        // Source admission consumes the production bridge's actual identity
        // shape, not a non-empty incarnation manufactured by an account fake.
        let mut source=facts.clone();source["id"]=json!("r1");
        let mut policy=Command::new(test_python::python());
        policy.env_clear().env("HOME",root.path()).env("PATH","/usr/bin:/bin").arg("-I").arg("-c")
            .arg("import json,sys;sys.path.insert(0,sys.argv[1]);import accounts_policy;assert accounts_policy.episode(json.load(sys.stdin))")
            .arg(std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("extensions"))
            .stdin(Stdio::piped()).stdout(Stdio::null()).stderr(Stdio::piped()).kill_on_drop(true);
        let mut policy=policy.spawn().unwrap();policy.stdin.take().unwrap().write_all(source.to_string().as_bytes()).await.unwrap();
        let checked=policy.wait_with_output().await.unwrap();assert!(checked.status.success(),"{}",String::from_utf8_lossy(&checked.stderr));
        for (id,stale) in [String::new(),previous.clone().unwrap_or_else(||"previous-native-launch".into())].into_iter().enumerate() {
            let refused=core.peer.call_with_timeout("effect.invoke",json!({"generation":1,"effect":format!("stale-{launch}-{id}"),
                "ref":"agent","incarnation":stale,"op":"agent.command","args":{},"deadline_ms":1000}),Duration::from_secs(3)).await.unwrap();
            assert_eq!(refused["outcome"],"rejected");assert_eq!(refused["error"]["kind"],"stale");
            assert!(core.peer.call_with_timeout("stream.open",json!({"generation":1,"stream":id+10,"ref":"agent",
                "incarnation":stale,"channel":"items","after":null,"window_bytes":262144}),Duration::from_secs(3)).await.is_err());
        }
        if launch==0 {
            drop(core);core=Core::accept(&listener).await;
            core.wait(|c|c.fact()["data"]["agent"]["state"]=="idle").await;
            assert_eq!(core.fact()["incarnation"],incarnation);
        }
        let latest=core.fact();let native=&latest["data"]["agent"];
        core.effect("cleanup","agent.stop",json!({"v":0,"caps_rev":native["caps"]["rev"],"epoch":native["epoch"],"covers":["foreground","queued"]})).await;
        assert_eq!(tokio::time::timeout(Duration::from_secs(5),bridge.wait()).await.unwrap().unwrap().code(),Some(71));
        previous=Some(incarnation);
    }
    let rows:Vec<Value>=std::fs::read_to_string(&ledger).unwrap().lines().map(|line|serde_json::from_str(line).unwrap()).collect();
    let pids:std::collections::BTreeSet<u64>=rows.iter().map(|row|row["pid"].as_u64().unwrap()).collect();
    assert_eq!(pids.len(),2,"core reconnect must not spawn another native process");
    assert!(rows.iter().all(|row|row["type"]!="prompt"),"identity probes must not send input");
}
