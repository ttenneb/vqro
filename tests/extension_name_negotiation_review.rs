//! Review R2: a pre-hello subscription cannot silently diverge from later snapshots.
#![cfg(unix)]
use serde_json::json;
use vqro::{client,server::{self,Backend},rpc::Peer};
#[tokio::test]
async fn subscribing_before_hello_binds_legacy_and_refuses_later_canonical_opt_in() {
    let root=tempfile::tempdir().unwrap();let socket=root.path().join("s");let ext=root.path().join("ext");std::fs::create_dir(&ext).unwrap();
    let core=server::start(socket.clone(),root.path().join("st"),true,Backend::Extensions,Some(ext)).unwrap();
    let stream=vqro::transport::connect(&socket).await.unwrap();let(r,w)=tokio::io::split(stream);let(p,_)=Peer::spawn(r,w);
    p.call("events.subscribe",json!({})).await.unwrap();
    assert!(p.call("hello",client::extension_names_hello(json!({"client":"late-hello"}))).await.is_err());
    assert_eq!(p.call("hello",json!({"client":"legacy"})).await.unwrap()["extension_names"],"legacy");
    server::shutdown(&core).await;
}
