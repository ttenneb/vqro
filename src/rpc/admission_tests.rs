//! Native RPC writer admission is distinct from response evidence. All barriers are explicit.
use super::*;

#[tokio::test]
async fn admitted_request_has_a_late_response_without_a_second_write() {
    let (a,b)=tokio::io::duplex(65536);
    let (ar,aw)=tokio::io::split(a);let(br,bw)=tokio::io::split(b);
    let (peer,_client_incoming)=Peer::spawn(ar,aw);let(server,mut requests)=Peer::spawn(br,bw);
    let mut ticket=peer.submit_call("native.input",json!({"text":"one"}),tokio::time::Instant::now()+Duration::from_secs(5)).unwrap();
    assert_eq!(ticket.write.phase.load(Ordering::SeqCst),REQUEST_QUEUED);
    let request=tokio::time::timeout(Duration::from_secs(5),requests.recv()).await.unwrap().unwrap();
    let Incoming::Request{id,method,..}=request else{panic!("request")};
    assert_eq!(method,"native.input");
    assert!(!ticket.cancel_before_write(),"observed native input crossed the write boundary");
    server.respond(id,Ok(json!({"ack":true})));
    assert_eq!(ticket.reply(Duration::from_secs(5)).await.unwrap(),json!({"ack":true}));
    assert!(requests.try_recv().is_err());
    peer.close();server.close();
}

#[tokio::test(start_paused=true)]
async fn queued_native_rpc_expiry_never_crosses_the_actual_writer_boundary() {
    use tokio::io::AsyncReadExt;
    let (a,mut native)=tokio::io::duplex(65536);
    let (reader,writer)=tokio::io::split(a);
    let (peer,_incoming)=Peer::spawn(reader,writer);
    let mut ticket=peer.submit_call("native.input",json!({"text":"must not write"}),tokio::time::Instant::now()+Duration::from_secs(1)).unwrap();
    tokio::time::advance(Duration::from_secs(2)).await;
    assert_eq!(ticket.reply(Duration::from_secs(5)).await.unwrap_err().kind(),"timeout");
    assert!(ticket.cancel_before_write(),"no-effect classification shares the writer CAS");
    peer.close();
    let mut bytes=Vec::new();native.read_to_end(&mut bytes).await.unwrap();
    assert!(bytes.is_empty());
}

#[tokio::test]
async fn native_rpc_admission_rejects_exclusive_link_overlap_without_waiting() {
    let (a,_native)=tokio::io::duplex(64);
    let (reader,writer)=tokio::io::split(a);
    let (peer,_incoming)=Peer::spawn(reader,writer);
    let guard=peer.admission.clone().write_owned().await;
    assert!(matches!(peer.submit_call("native.input",json!({}),tokio::time::Instant::now()+Duration::from_secs(5)),Err(error) if error.kind()=="busy"));
    assert!(peer.pending.lock().unwrap().is_empty());
    assert_eq!(peer.outbound_bytes(),0);
    drop(guard);peer.close();
}
