//! Public commit controls, also runnable unchanged against the pre-grouping base for RED evidence.
use super::*;
use std::sync::atomic::AtomicUsize;

fn counted(f:&Fixture,fail:Option<bool>)->Arc<AtomicUsize>{
    let calls=Arc::new(AtomicUsize::new(0));let count=calls.clone();let first=f.gate.writer();
    f.core.lock().unwrap().configure_workspace_writer(Arc::new(move|path,bytes|{
        let call=count.fetch_add(1,Ordering::SeqCst);
        if call==0{return first(path,bytes);}
        if let Some(renamed)=fail {
            if renamed{store::write_atomic(path,bytes)?;}
            let mut error:store::AtomicWriteError=std::io::Error::other("group publication fault").into();error.renamed=renamed;return Err(error);
        }
        store::write_atomic(path,bytes)
    })).unwrap();calls
}
async fn start(f:&Fixture)->tokio::task::JoinHandle<Result<Value,vqro::rpc::RpcError>>{
    let(peer,_incoming)=f.peer().await;
    let first=tokio::spawn(async move{let _incoming=_incoming;peer.call("workspace.apply",json!({"ops":[{"op":"set","key":"doc/group-warmup","value":0,"expect":0}]})).await});
    tokio::time::timeout(Duration::from_secs(2),f.gate.entered.notified()).await.unwrap();first
}
async fn enqueue(f:&Fixture,key:&str,value:i64,expect:u64,pending:usize)->tokio::task::JoinHandle<Result<Value,vqro::rpc::RpcError>>{
    let(peer,_incoming)=f.peer().await;let key=key.to_owned();
    let task=tokio::spawn(async move{let _incoming=_incoming;peer.call("workspace.apply",json!({"ops":[{"op":"set","key":key,"value":value,"expect":expect}]})).await});
    f.pending(pending).await;task
}
fn events(f:&Fixture,from:u64)->Vec<Value>{
    f.core.lock().unwrap().events_since(from).unwrap().into_iter().filter(|event|event["type"]=="entries" && event["data"]["changes"].as_array().unwrap().iter().any(|change|change["key"].as_str().unwrap().starts_with("doc/group/"))).map(|event|event["data"].clone()).collect()
}

#[tokio::test]
async fn queued_default_undo_selects_preceding_group_member_not_published_store(){
    let f=Fixture::new().await;let calls=counted(&f,None);let warm=start(&f).await;
    let a=enqueue(&f,"doc/group/undo-target",1,0,2).await;
    let(peer,_incoming)=f.peer().await;
    let undo=tokio::spawn(async move{let _incoming=_incoming;peer.call("command.invoke",json!({"name":"vqro.revert"})).await});f.pending(3).await;
    f.gate.release();warm.await.unwrap().unwrap();let a=a.await.unwrap().unwrap();let undo=undo.await.unwrap().unwrap();
    assert_eq!(undo["txn"],f.base+3);
    let(peer,_incoming)=f.peer().await;
    let history=peer.call("workspace.history",json!({"limit":1})).await.unwrap();
    assert_eq!(history["txns"][0]["reverts"],a["txn"]);
    let snapshot=f.core.lock().unwrap().snapshot();assert!(snapshot["entries"].get("doc/group/undo-target").is_none());
    assert!(snapshot["entries"].get("doc/group-warmup").is_some());assert_eq!(calls.load(Ordering::SeqCst),2);
}

#[tokio::test]
async fn runtime_hook_is_a_group_boundary_and_keeps_queued_fifo_after_the_hook(){
    let f=Fixture::new().await;let calls=counted(&f,None);let warm=start(&f).await;
    let a=enqueue(&f,"doc/group/a",1,0,2).await;
    let(peer,_incoming)=f.peer().await;
    let hook=tokio::spawn(async move{let _incoming=_incoming;peer.call("workspace.apply",json!({"ops":[{"op":"set","key":"extension/group-boundary","value":{"argv":["/never-run"],"enabled":false},"expect":0}]})).await});f.pending(3).await;
    let b=enqueue(&f,"doc/group/b",2,0,4).await;
    f.gate.release();warm.await.unwrap().unwrap();assert_eq!(a.await.unwrap().unwrap()["txn"],f.base+2);
    assert_eq!(hook.await.unwrap().unwrap()["txn"],f.base+3);assert_eq!(b.await.unwrap().unwrap()["txn"],f.base+4);
    assert_eq!(calls.load(Ordering::SeqCst),3,"warmup, prefix through hook, then next request; never cross reconciliation");
}

#[tokio::test]
async fn ready_durable_group_writes_once_and_keeps_each_receipt_and_history_id(){
    let f=Fixture::new().await;let calls=counted(&f,None);let warm=start(&f).await;
    let mut queued=Vec::new();for n in 0..8{queued.push(enqueue(&f,&format!("doc/group/{n}"),n,0,n as usize+2).await);}
    f.gate.release();warm.await.unwrap().unwrap();
    for(n,task)in queued.into_iter().enumerate(){let result=task.await.unwrap().unwrap();assert_eq!(result["txn"],f.base+n as u64+2);assert_eq!(result["durability"],"durable");}
    assert_eq!(calls.load(Ordering::SeqCst),2,"warmup plus ONE physical group replacement, not one per queued txn");
    let state=store::Store::open(f._dir.path().join("state/workspace.json")).unwrap();
    for n in 0..8{assert_eq!(state.get(&format!("doc/group/{n}")).unwrap().value,n);}
    assert_eq!(state.history(8).len(),8);
}

#[tokio::test]
async fn rejected_group_member_does_not_consume_id_or_publish_final_values_for_earlier_members(){
    let f=Fixture::new().await;let calls=counted(&f,None);let from=f.core.lock().unwrap().seq;let warm=start(&f).await;
    let a=enqueue(&f,"doc/group/value",1,0,2).await;
    let invalid=enqueue(&f,"doc/group/value",999,0,3).await;
    let c=enqueue(&f,"doc/group/value",2,f.base+2,4).await;
    f.gate.release();warm.await.unwrap().unwrap();
    let a=a.await.unwrap().unwrap();assert_eq!(invalid.await.unwrap().unwrap_err().kind(),"conflict");let c=c.await.unwrap().unwrap();
    assert_eq!(a["txn"],f.base+2);assert_eq!(c["txn"],f.base+3,"invalid member never allocated a committed id");
    let rows=events(&f,from);assert_eq!(rows.len(),2);
    assert_eq!(rows[0]["changes"][0]["value"],1);assert_eq!(rows[0]["changes"][0]["version"],f.base+2);
    assert_eq!(rows[1]["changes"][0]["value"],2);assert_eq!(rows[1]["changes"][0]["version"],f.base+3);
    assert_eq!(calls.load(Ordering::SeqCst),2);
}

#[tokio::test]
async fn group_clean_failure_rejects_all_but_renamed_failure_adopts_each_exact_id_once(){
    for renamed in [false,true]{
        let f=Fixture::new().await;let calls=counted(&f,Some(renamed));let from=f.core.lock().unwrap().seq;let warm=start(&f).await;
        let a=enqueue(&f,"doc/group/a",1,0,2).await;let b=enqueue(&f,"doc/group/b",2,0,3).await;
        f.gate.release();warm.await.unwrap().unwrap();
        for(n,task)in [a,b].into_iter().enumerate(){let error=task.await.unwrap().unwrap_err();assert_eq!(error.kind(),if renamed{"durability_unconfirmed"}else{"io"});if renamed{assert_eq!(error.data.as_ref().unwrap()["txn"],f.base+n as u64+2);}}
        assert_eq!(calls.load(Ordering::SeqCst),2,"failed group is never retried member by member");
        let rows=events(&f,from);assert_eq!(rows.len(),if renamed{2}else{0});
        if renamed{assert_eq!(rows[0]["txn"],f.base+2);assert_eq!(rows[1]["txn"],f.base+3);}
        let state=store::Store::open(f._dir.path().join("state/workspace.json")).unwrap();
        for key in ["doc/group/a","doc/group/b"]{assert_eq!(state.get(key).is_some(),renamed);}
        assert_eq!(f.core.lock().unwrap().snapshot()["entries"].get("doc/group/a").is_some(),renamed);
    }
}
