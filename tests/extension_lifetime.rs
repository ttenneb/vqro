//! Retired managed connections must not write during their process cleanup grace.
#[path = "support/python.rs"] mod test_python;
use std::{process::{Child,Command,Stdio},time::{Duration,Instant}};
use serde_json::json;
use vqro::{client,rpc::{Peer,IncomingReceiver}};
#[path="support/managed.rs"] mod managed;
#[path="support/core_stderr.rs"] mod core_stderr;
struct Fixture { child:Child, root:tempfile::TempDir }
impl Drop for Fixture { fn drop(&mut self){let _=self.child.kill();let _=self.child.wait();} }
impl Fixture {
    async fn new()->Self {
        let root=tempfile::Builder::new().prefix("extlife").tempdir().unwrap();
        for dir in ["state","extensions","run"] { std::fs::create_dir(root.path().join(dir)).unwrap(); }
        let mut store=vqro::store::Store::open(root.path().join("state/workspace.json")).unwrap();
        store.apply("fixture",None,["ordinary","provider"].into_iter().map(|name|vqro::store::Op::Set {
            key:format!("extension/{name}"),value:managed::spec(&root.path().join(format!("{name}.token"))),expect:None }).collect()).unwrap();
        drop(store);
        let child=Command::new(env!("CARGO_BIN_EXE_vqro")).env_clear().args(["serve","--fake"])
            .env("HOME",root.path()).env("PATH","/usr/bin:/bin")
            .env("VQRO_STATE_DIR",root.path().join("state")).env("VQRO_SOCKET",root.path().join("s"))
            .env("VQRO_EXTENSIONS_DIR",root.path().join("extensions"))
            .env("XDG_RUNTIME_DIR",root.path().join("run")).env("HC_SOCKET",root.path().join("hc"))
            .env("HC_SESSION","extension-lifetime").env("VQRO_HERDR",r#"["/bin/false"]"#)
            .stdin(Stdio::null()).stdout(Stdio::null()).stderr(core_stderr::capture(root.path())).spawn().unwrap();
        Self {child,root}
    }
    async fn peer(&self)->(Peer,IncomingReceiver) {
        let until=Instant::now()+Duration::from_secs(5);
        loop {if let Ok((peer,rx,_))=client::connect(&self.root.path().join("s"),"fixture").await {return(peer,rx)}
            assert!(Instant::now()<until,"private core startup\n{}",core_stderr::detail(self.root.path()));tokio::time::sleep(Duration::from_millis(10)).await;}
    }
    async fn extension(&self,name:&str)->(Peer,IncomingReceiver) {
        let (peer,rx)=self.peer().await;
        let token=managed::token(&self.root.path().join(format!("{name}.token"))).await;
        peer.call("hello",json!({"extension":name,"extension_token":token})).await.unwrap();(peer,rx)
    }
}
#[tokio::test]
async fn retired_connections_cannot_mutate_even_when_author_name_is_reused() {
    let fixture=Fixture::new().await;
    let (control,_)=fixture.peer().await;
    let mut accepted=Vec::new();
    for name in ["ordinary","provider"] {
        let (old,_old_rx)=fixture.extension(name).await;
        let generation=if name=="provider" {
            let r=old.call("provider.register",json!({"name":"managed-provider","role":"backend","instance":"fixture",
                "software":{"name":"fixture","version":"0"},"provider_version":"0","capabilities":{},
                "limits":{"max_streams":1,"stream_window_bytes":1024}})).await.unwrap();
            Some(r["generation"].clone())
        } else {None};
        let mut initial=json!({"name":format!("{name}.handler")});
        if let Some(generation)=&generation {initial["generation"]=generation.clone();}
        old.call("command.register",initial).await.unwrap();
        control.call("command.invoke",json!({"name":"vqro.extension.disable","args":{"name":name}})).await.unwrap();
        let calls=[("workspace.apply",json!({"ops":[{"op":"set","key":format!("doc/stale-{name}"),"value":1}]})),
            ("command.register",json!({"name":format!("{name}.stale")})),
            ("view.publish",json!({"view":format!("stale-{name}"),"content":{"items":[]}})),
            ("ui.notify",json!({"text":"stale notification"})),
            ("provider.sync",json!({"resources":[],"final":true}))];
        for (method,mut params) in calls {
            if method=="provider.sync" && generation.is_none(){continue;}
            if let Some(generation)=&generation {params["generation"]=generation.clone();}
            if old.call(method,params).await.is_ok(){accepted.push(format!("{name}:{method}"));}
        }
        let result=control.call("command.invoke",json!({"name":format!("{name}.handler"),"deadline_ms":50})).await;
        assert!(result.is_err());
        if result.unwrap_err().kind()=="timeout" {accepted.push(format!("{name}:stale handler dispatched"));}
        // New lifetime has the same author string, but must not revive the old connection.
        std::fs::remove_file(fixture.root.path().join(format!("{name}.token"))).unwrap();
        control.call("command.invoke",json!({"name":"vqro.extension.enable","args":{"name":name}})).await.unwrap();
        let (new,_new_rx)=fixture.extension(name).await;
        new.call("command.register",json!({"name":format!("{name}.handler")})).await.unwrap();
        if old.call("workspace.apply",json!({"ops":[{"op":"set","key":"doc/revived","value":1}]})).await.is_ok(){accepted.push(format!("{name}:revived"));}
    }
    control.call("core.shutdown",json!({})).await.unwrap();
    assert!(accepted.is_empty(),"retired operations accepted: {accepted:?}");
}

#[tokio::test]
async fn retirement_does_not_hide_the_known_result_of_native_work_already_dispatched() {
    let fixture=Fixture::new().await;
    let (control,_)=fixture.peer().await;
    let (provider,mut incoming)=fixture.peer().await;
    let generation=provider.call("provider.register",json!({"name":"native","role":"backend","instance":"fixture",
        "software":{"name":"fixture","version":"0"},"provider_version":"0","capabilities":{"terminal.kill":{}},
        "limits":{"max_streams":1,"stream_window_bytes":1024}})).await.unwrap()["generation"].clone();
    let facts=json!({"ref":"t1","kind":"terminal","state":"live","incarnation":"","argv":[]});
    provider.call("provider.sync",json!({"generation":generation,"resources":[facts],"final":true})).await.unwrap();
    let id=control.call("resource.list",json!({"provider":"native"})).await.unwrap()["resources"][0]["id"].clone();
    let (old,_old_rx)=fixture.extension("ordinary").await;
    let work=tokio::spawn({let id=id.clone();async move {old.call("resource.kill",json!({"resource":id})).await}});
    let request=loop {if let Some(vqro::rpc::Incoming::Request {id,method,..})=incoming.recv().await {assert_eq!(method,"effect.invoke");break id;}};
    control.call("command.invoke",json!({"name":"vqro.extension.disable","args":{"name":"ordinary"}})).await.unwrap();
    let mut finished=facts;finished["state"]=json!("finished");
    provider.respond(request,Ok(json!({"outcome":"observed","data":{"facts":finished}})));
    assert_eq!(work.await.unwrap().unwrap()["outcome"],"observed");
    assert_eq!(control.call("resource.list",json!({"id":id})).await.unwrap()["resources"][0]["state"],"finished");
    control.call("core.shutdown",json!({})).await.unwrap();
}

#[tokio::test]
async fn noisy_extension_rotates_without_restart_and_broken_logging_still_drains() {
    let fixture=Fixture::new().await;
    let (control,_)=fixture.peer().await;
    // A log-open error must discard output, not stop draining and wedge the child.
    std::fs::create_dir(fixture.root.path().join("state/ext-bad.log")).unwrap();
    for name in ["noisy","bad"] {
        let done=fixture.root.path().join(format!("{name}.done"));
        let code="import os,pathlib,sys; [(os.write(1,b'a'*16384),os.write(2,b'b'*16384)) for _ in range(200)]; pathlib.Path(sys.argv[1]).write_text('done'); sys.stdin.buffer.read()";
        control.call("workspace.apply",json!({"ops":[{"op":"set","key":format!("extension/{name}"),
            "value":{"argv":[test_python::python(),"-c",code,done],"enabled":true}}]})).await.unwrap();
        let until=Instant::now()+Duration::from_secs(8);
        while !done.exists() {
            control.call_with_timeout("workspace.snapshot",json!({}),Duration::from_millis(500)).await.expect("logging must not hold the core mutex");
            assert!(Instant::now()<until,"bounded log pump stopped draining {name}");
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
        let state=control.call("extension.list",json!({})).await.unwrap();
        assert_eq!(state["extensions"][name]["generation"],1);
        assert_eq!(state["extensions"][name]["running"],true);
    }
    for suffix in ["log","log.1"] {
        let bytes=std::fs::metadata(fixture.root.path().join(format!("state/ext-noisy.{suffix}"))).unwrap().len();
        assert!(bytes>0 && bytes<=1024*1024,"log bound: {bytes}");
    }
    control.call("core.shutdown",json!({})).await.unwrap();
}
