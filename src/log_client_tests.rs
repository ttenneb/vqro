use super::*;
use serde_json::json;
use std::{sync::mpsc,time::{Duration,Instant}};

#[test]
fn metadata_validation_rejects_content_before_worker_handoff() {
    assert!(wire(json!({"kind":"message.send","text":"SECRET"}),Source::Client,Epoch::parse("0123456789abcdef0123456789abcdef").unwrap(),1).is_err());
    let bytes=wire(json!({"kind":"message.send","delivery":"private"}),Source::Client,Epoch::parse("0123456789abcdef0123456789abcdef").unwrap(),1).unwrap();
    assert!(!String::from_utf8_lossy(&bytes.bytes[..bytes.len]).contains("SECRET"));
}

#[test]
fn unknown_enum_text_is_not_retained_in_the_sdk_wire_queue() {
    let input=json!({"kind":"message.send","stage":"SECRET-STAGE","error_kind":"SECRET-ERROR","parent":{"kind":"SECRET-KIND","id":"opaque","provenance":"SECRET-PROVENANCE"}});
    let bytes=wire(input,Source::Client,Epoch::parse("0123456789abcdef0123456789abcdef").unwrap(),1).unwrap();
    let raw=&bytes.bytes[..bytes.len];assert!(!String::from_utf8_lossy(raw).contains("SECRET"));
    let value:Value=serde_json::from_slice(raw).unwrap();assert_eq!(value["stage"],"unknown");assert_eq!(value["parent"]["kind"],"unknown");
}

#[test]
fn python_and_rust_default_and_explicit_levels_pass_core_admission() {
    let script=r#"import json, queue, sys
sys.path.insert(0, sys.argv[1])
from vqro_logs import Emitter
records = queue.Queue()
emitter = Emitter._test(lambda record: records.put(record) or True)
for metadata in ({'kind': 'message.send'}, {'kind': 'message.send', 'level': 'warn'}):
    assert emitter.try_emit(metadata)
    sys.stdout.buffer.write(records.get(timeout=2))
emitter.close()
"#;
    let python=if cfg!(windows) {"python"}else{"python3"};
    let output=std::process::Command::new(python).args(["-I","-B","-c",script]).arg(std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("extensions"))
        .env_clear().env("HOME",std::env::var_os("HOME").unwrap_or_default()).env("PATH",std::env::var_os("PATH").unwrap_or_default()).output().unwrap();
    assert!(output.status.success(),"Python fixture failed: {}",String::from_utf8_lossy(&output.stderr));
    let lines=output.stdout.split(|b|*b==b'\n').filter(|b|!b.is_empty()).collect::<Vec<_>>();assert_eq!(lines.len(),2);
    for (line,level) in lines.into_iter().zip(["info","warn"]) {
        let value:Value=serde_json::from_slice(line).unwrap();let admitted=crate::event_log::Event::parse(&value).expect("Python wire must pass the actual core validator");assert_eq!(admitted.level.name(),level);
    }
    for level in [None,Some("warn")] {
        let mut value=json!({"kind":"message.send"});if let Some(level)=level {value["level"]=json!(level);}
        let bytes=wire(value,Source::Client,Epoch::parse("0123456789abcdef0123456789abcdef").unwrap(),1).unwrap();
        let value:Value=serde_json::from_slice(&bytes.bytes[..bytes.len]).unwrap();let admitted=crate::event_log::Event::parse(&value).unwrap();assert_eq!(admitted.level.name(),level.unwrap_or("info"));
    }
}

#[test]
fn sdk_worker_handoff_is_bounded_and_blocked_peer_does_not_delay_offer() {
    let (entered,ready)=mpsc::channel();let (release,blocked)=mpsc::channel();
    let emitter=Emitter::test_worker(move |_|{entered.send(()).unwrap();let _=blocked.recv();true});
    assert!(emitter.emit_waiting(json!({"kind":"message.send","delivery":"first"})));
    ready.recv_timeout(Duration::from_secs(2)).unwrap();
    let start=Instant::now();for _ in 0..1000 {emitter.try_emit(json!({"kind":"message.send","delivery":"private"}));}
    assert!(start.elapsed()<Duration::from_secs(1));assert!(emitter.dropped()>0);assert!(emitter.queued()<=4);
    drop(emitter);let _=release.send(());
}

#[tokio::test]
async fn stalled_diagnostic_peer_does_not_delay_a_separate_core_commit() {
    use crate::{adapter::Backend,transport::{Listener,test_endpoint},server};
    let root=tempfile::tempdir().unwrap();let diagnostic_root=tempfile::tempdir().unwrap();let endpoint=test_endpoint(diagnostic_root.path());let mut listener=Listener::bind(&endpoint).unwrap();
    let emitter=Emitter::new(endpoint,json!({"client":"diagnostic-fixture"}),Source::Client);
    assert!(emitter.emit_waiting(json!({"kind":"message.send"})));
    let stalled=tokio::time::timeout(Duration::from_secs(2),listener.accept()).await.unwrap().unwrap();
    let core=server::start(test_endpoint(root.path()),root.path().join("core-state"),true,Backend::Extensions,None).unwrap();
    let socket=core.lock().unwrap().socket.clone();let (peer,_incoming,_)=crate::client::connect(&socket,"command-fixture").await.unwrap();
    for _ in 0..100 {emitter.try_emit(json!({"kind":"message.send"}));}
    let apply=json!({"ops":[{"op":"set","key":"doc/fixture","value":1}]});
    assert!(tokio::time::timeout(Duration::from_secs(2),peer.call("workspace.apply",apply)).await.unwrap().is_ok());
    peer.close();server::shutdown(&core).await;drop(emitter);drop(stalled);
}

#[test]
fn failed_attempt_and_reconnect_never_replay_old_events() {
    let seen=std::sync::Arc::new(std::sync::Mutex::new(Vec::new()));let observed=seen.clone();let mut tries=0;
    let emitter=Emitter::test_worker(move |bytes|{tries+=1;observed.lock().unwrap().push(serde_json::from_slice::<Value>(&bytes.bytes[..bytes.len]).unwrap()["delivery"].clone());tries>1});
    // Not a contention test: enqueue without try_lock, then wait on the worker's handled barrier.
    assert!(emitter.emit_waiting(json!({"kind":"message.send","delivery":"lost"})));
    emitter.wait_handled(1);
    assert_eq!(emitter.dropped(),1);
    // A new event may cause one new attempt; it must not cause the failed event to be replayed.
    assert!(emitter.emit_waiting(json!({"kind":"message.send","delivery":"new"})));
    emitter.wait_handled(2);
    let values=seen.lock().unwrap().clone();assert_eq!(values,vec![json!("lost"),json!("new")]);
    assert_eq!(emitter.dropped(),1);
}

#[test]
fn try_emit_drops_and_counts_under_queue_contention() {
    // try_emit never waits: a held queue lock is diagnostic loss, counted, not a stall.
    let emitter=Emitter::test_worker(|_|true);
    let held=emitter.inner.queue.lock().unwrap();
    assert!(!emitter.try_emit(json!({"kind":"message.send"})));drop(held);
    assert_eq!(emitter.dropped(),1);
}
