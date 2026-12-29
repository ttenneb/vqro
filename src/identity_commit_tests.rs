use super::*;
use crate::{
    adapter::{AdapterEvent, AdapterHandle, ResourceFacts},
    provider::{Identity, ProviderInfo},
    store::Store,
};
use serde_json::json;
use std::{
    sync::{
        Condvar,
        atomic::{AtomicUsize, Ordering},
    },
    time::Duration,
};

fn facts(reference: &str) -> ResourceFacts {
    serde_json::from_value(
        json!({"backend_ref":reference,"incarnation":"birth","kind":"terminal","state":"live"}),
    )
    .unwrap()
}
fn install(c: &mut Core, instance: &str) -> u64 {
    let (tx, _) = tokio::sync::mpsc::unbounded_channel();
    let source = c
        .install_adapter(
            AdapterHandle {
                name: "fixture".into(),
                session: None,
                context: None,
                capabilities: json!({}),
                cmds: tx,
            },
            true,
        )
        .unwrap();
    c.on_adapter_event(
        "fixture",
        AdapterEvent::Registered(ProviderInfo {
            connection: 1,
            instance: instance.into(),
            role: "backend".into(),
            software: json!({"name":"fixture","version":"1"}),
        }),
    );
    source
}
fn core(root: &std::path::Path) -> Shared {
    let store = Store::open_locked(root.join("workspace.json")).unwrap();
    let mut c = Core::new(store, Some(root.into()), root.join("s"), false).unwrap();
    install(&mut c, "instance");
    Arc::new(Mutex::new(c))
}
fn upsert(core: &Shared, reference: &str) -> Receipt {
    let reference = reference.to_owned();
    enqueue(core, 256, move |c, map, tokens| {
        c.stage_upsert(
            map,
            tokens,
            "fixture".into(),
            vec![facts(&reference)],
            false,
        )
    })
    .unwrap()
}
fn identity(reference: &str) -> Identity {
    Identity {
        provider: "fixture".into(),
        instance: "instance".into(),
        reference: reference.into(),
        incarnation: "birth".into(),
    }
}

fn first_write_fails(core: &Shared) {
    let writes = Arc::new(AtomicUsize::new(0));
    core.lock().unwrap().configure_identity_writer(Arc::new(move |path, bytes| {
        if writes.fetch_add(1, Ordering::SeqCst) == 0 {
            return Err(std::io::Error::other("injected first inventory identity failure").into());
        }
        crate::store::write_atomic(path, bytes)
    })).unwrap();
}
fn final_inventory(core: &Shared, rows: Vec<ResourceFacts>) -> Receipt {
    enqueue(core, 1024, move |c, map, tokens| {
        c.stage_upsert(map, tokens, "fixture".into(), rows, true)
    }).unwrap()
}

#[tokio::test]
async fn relay170_first_final_failure_recovers_all_rows_without_a_second_final() {
    for prefix in [false, true] {
        let root = tempfile::tempdir().unwrap();
        let core = core(root.path());
        let mut initial = vec![facts("initial-a"), facts("initial-b")];
        if prefix {
            let mut c = core.lock().unwrap();
            c.upsert_resources("fixture", vec![facts("prefix")], false).unwrap();
            assert!(!c.providers["fixture"].synced);
            initial.push(facts("prefix"));
        }
        first_write_fails(&core);
        assert_eq!(wait(final_inventory(&core, initial)).await.unwrap_err().kind(), "io");
        assert!(!core.lock().unwrap().providers["fixture"].synced);
        // Only an ordinary incremental update: never another final inventory.
        wait(upsert(&core, "retry-trigger")).await.unwrap();
        let snapshot = core.lock().unwrap().snapshot();
        shutdown(&core, Duration::from_secs(1)).await;
        assert_eq!(snapshot["providers"]["fixture"]["synced"], true, "prefix={prefix}: first-final intent must survive failed adoption");
        assert_eq!(snapshot["providers"]["fixture"]["identity_persistence"]["state"], "ok");
        for reference in ["initial-a", "initial-b", "retry-trigger"].into_iter().chain(prefix.then_some("prefix")) {
            assert!(snapshot["resources"].as_array().unwrap().iter().any(|row|
                row["backend_ref"] == reference && row["available"] == true &&
                row["provider_generation"] == snapshot["providers"]["fixture"]["generation"]), "missing {reference}: {snapshot}");
        }
    }
}

#[tokio::test]
async fn relay170_nonfinal_failure_never_confers_initial_completeness() {
    let root = tempfile::tempdir().unwrap();
    let core = core(root.path());
    first_write_fails(&core);
    assert_eq!(wait(upsert(&core, "partial-only")).await.unwrap_err().kind(), "io");
    wait(upsert(&core, "retry-trigger")).await.unwrap();
    let snapshot = core.lock().unwrap().snapshot();
    shutdown(&core, Duration::from_secs(1)).await;
    assert_eq!(snapshot["providers"]["fixture"]["synced"], false);
}

#[tokio::test]
async fn relay170_failed_empty_final_retries_its_authoritative_removals() {
    let root = tempfile::tempdir().unwrap();
    let core = core(root.path());
    let old = {
        let mut c = core.lock().unwrap();
        let id = c.upsert_resources("fixture", vec![facts("old")], true).unwrap()[0].clone();
        c.on_adapter_event("fixture", AdapterEvent::Registered(ProviderInfo {
            connection: 2, instance: "instance".into(), role: "backend".into(),
            software: json!({"name":"fixture","version":"1"}),
        }));
        id
    };
    first_write_fails(&core);
    assert_eq!(wait(final_inventory(&core, vec![])).await.unwrap_err().kind(), "io");
    assert!(!core.lock().unwrap().providers["fixture"].synced);
    // Unrelated metadata admission triggers existing pending recovery, not a second snapshot.
    submit(&core, 256, |_, _, _| Ok(Box::new(|_, _| Ok(json!({}))))).await.unwrap();
    let (snapshot, old_identity_active) = {
        let c = core.lock().unwrap();
        (c.snapshot(), c.has_resource_identity(&old))
    };
    shutdown(&core, Duration::from_secs(1)).await;
    assert_eq!(snapshot["providers"]["fixture"]["synced"], true, "empty pending rows alone cannot erase failed authoritative completion");
    assert!(!old_identity_active, "readiness must not bypass the failed tombstone write");
    assert!(snapshot["resources"].as_array().unwrap().is_empty());
}

#[tokio::test]
async fn relay170_same_instance_reregistration_cannot_inherit_first_final_intent() {
    let root = tempfile::tempdir().unwrap();
    let core = core(root.path());
    first_write_fails(&core);
    assert_eq!(wait(final_inventory(&core, vec![facts("old-pending")])).await.unwrap_err().kind(), "io");
    let generation = core.lock().unwrap().providers["fixture"].generation;
    submit(&core, 256, |c, map, tokens| c.stage_adapter_event(map, tokens, "fixture".into(),
        AdapterEvent::Registered(ProviderInfo { connection: 2, instance: "instance".into(), role: "backend".into(),
            software: json!({"name":"fixture","version":"1"}) }))).await.unwrap();
    wait(upsert(&core, "new-partial")).await.unwrap();
    let snapshot = core.lock().unwrap().snapshot();
    shutdown(&core, Duration::from_secs(1)).await;
    assert!(snapshot["providers"]["fixture"]["generation"].as_u64().unwrap() > generation);
    assert_eq!(snapshot["providers"]["fixture"]["synced"], false);
}

#[tokio::test]
async fn relay170_two_first_finals_in_one_batch_emit_one_ready_transition() {
    let root = tempfile::tempdir().unwrap();
    let core = core(root.path());
    let gate = Gate::new();
    core.lock().unwrap().configure_identity_writer(gate.writer()).unwrap();
    let active = upsert(&core, "active");
    tokio::time::timeout(Duration::from_secs(2), gate.entered.notified()).await.unwrap();
    let from = core.lock().unwrap().seq;
    let first = final_inventory(&core, vec![facts("active"), facts("first")]);
    let second = final_inventory(&core, vec![facts("active"), facts("first"), facts("second")]);
    // Both finals are queued behind the held writer, hence prepared together in the next batch.
    gate.release();
    wait(active).await.unwrap();
    wait(first).await.unwrap();
    wait(second).await.unwrap();
    let (snapshot, ready_events) = {
        let c = core.lock().unwrap();
        (c.snapshot(), c.events_since(from).unwrap().iter().filter(|event|
            event["type"] == "provider" && event["data"]["name"] == "fixture" &&
            event["data"]["state"]["synced"] == true).count())
    };
    shutdown(&core, Duration::from_secs(1)).await;
    assert_eq!(snapshot["providers"]["fixture"]["synced"], true);
    assert_eq!(snapshot["resources"].as_array().unwrap().len(), 3);
    assert_eq!(ready_events, 1, "false→true is evaluated at adoption, not once per prepared final");
}

#[tokio::test]
async fn blocked_writer_burst_keeps_only_committed_candidate_and_transient_checkpoint_generations()
{
    let root = tempfile::tempdir().unwrap();
    let core = core(root.path());
    let seed = (0..1200).map(|i| facts(&format!("seed-{i}"))).collect();
    let probe = {
        let mut c = core.lock().unwrap();
        c.upsert_resources("fixture", seed, true).unwrap();
        c.identities.allocation_probe()
    };
    probe.reset();
    let gate = Gate::new();
    core.lock()
        .unwrap()
        .configure_identity_writer(gate.writer())
        .unwrap();
    let active = upsert(&core, "active");
    tokio::time::timeout(Duration::from_secs(2), gate.entered.notified())
        .await
        .unwrap();
    let mut queued = Vec::new();
    for i in 0..REQUESTS - 1 {
        queued.push(upsert(&core, &format!("queued-{i}")));
    }
    let (live, peak, clones) = probe.counts();
    eprintln!(
        "identity generations while_blocked queued={} live={live} peak={peak} full_state_clones={clones}",
        REQUESTS - 1
    );
    assert_eq!(
        live, 2,
        "queued closures must not retain their own complete map generations"
    );
    assert_eq!(peak, 2);
    assert_eq!(clones, 1);
    gate.release();
    wait(active).await.unwrap();
    for receipt in queued {
        wait(receipt).await.unwrap();
    }
    let (live, peak, clones) = probe.counts();
    eprintln!(
        "identity generations seed=1200 queued={} live={live} peak={peak} full_state_clones={clones}",
        REQUESTS - 1
    );
    assert_eq!(live, 1);
    assert_eq!(
        peak, 3,
        "committed + candidate + transient checkpoint, not one generation per queued request"
    );
    assert_eq!(clones, REQUESTS);
    shutdown(&core, Duration::from_secs(1)).await;
}

#[tokio::test]
async fn refused_bookkeeping_cannot_claim_native_work_was_rejected() {
    let root = tempfile::tempdir().unwrap();
    let core = core(root.path());
    let slots = core.lock().unwrap().identity_committer.slots.clone();
    let _held = slots.try_acquire_many_owned(REQUESTS as u32).unwrap();
    let observed = submit_observed(&core, 256, |_, _, _| panic!("full queue must not prepare"))
        .await
        .unwrap_err();
    assert_eq!(observed.kind(), "overloaded");
    let data = observed.data.unwrap();
    assert_eq!(data["outcome"], "indeterminate");
    assert_eq!(data["backend_outcome"], "observed");
    let local = submit(&core, 256, |_, _, _| panic!("full queue must not prepare"))
        .await
        .unwrap_err();
    assert_eq!(local.data.unwrap()["outcome"], "rejected");
}

#[tokio::test]
async fn candidate_preparation_and_persistence_use_one_owned_thread() {
    let root = tempfile::tempdir().unwrap();
    let core = core(root.path());
    let prepared = Arc::new(Mutex::new(Vec::new()));
    let written = Arc::new(Mutex::new(Vec::new()));
    core.lock()
        .unwrap()
        .configure_identity_writer(Arc::new({
            let written = written.clone();
            move |path, bytes| {
                written.lock().unwrap().push(std::thread::current().id());
                crate::store::write_atomic(path, bytes)
            }
        }))
        .unwrap();
    for reference in ["a", "b", "c"] {
        let prepared = prepared.clone();
        submit(&core, 256, move |c, map, tokens| {
            prepared.lock().unwrap().push(std::thread::current().id());
            c.stage_upsert(map, tokens, "fixture".into(), vec![facts(reference)], false)
        })
        .await
        .unwrap();
    }
    let prepared = prepared.lock().unwrap();
    let written = written.lock().unwrap();
    assert_eq!(prepared.len(), 3);
    assert_eq!(written.len(), 3);
    assert!(
        prepared
            .iter()
            .chain(written.iter())
            .all(|thread| *thread == prepared[0])
    );
    assert_ne!(prepared[0], std::thread::current().id());
    shutdown(&core, Duration::from_secs(1)).await;
}

#[tokio::test]
async fn coalesces_in_order_and_cancelled_receipts_cannot_drop_adoption() {
    let root = tempfile::tempdir().unwrap();
    let core = core(root.path());
    let writes = Arc::new(AtomicUsize::new(0));
    let gate = Gate::new();
    let writer = gate.writer();
    core.lock()
        .unwrap()
        .configure_identity_writer(Arc::new({
            let writes = writes.clone();
            move |path, bytes| {
                writes.fetch_add(1, Ordering::SeqCst);
                writer(path, bytes)
            }
        }))
        .unwrap();
    let warmup = upsert(&core, "warmup");
    tokio::time::timeout(Duration::from_secs(2), gate.entered.notified())
        .await
        .unwrap();
    let first = upsert(&core, "a");
    drop(upsert(&core, "b"));
    let third = upsert(&core, "c");
    gate.release();
    wait(warmup).await.unwrap();
    assert_eq!(wait(first).await.unwrap(), json!(["r2"]));
    assert_eq!(wait(third).await.unwrap(), json!(["r4"]));
    assert_eq!(
        writes.load(Ordering::SeqCst),
        2,
        "queued candidates share one replacement"
    );
    assert_eq!(core.lock().unwrap().resources.len(), 4);
    let mut restarted = IdentityMap::open(Some(root.path().join("resources.json"))).unwrap();
    assert_eq!(restarted.identify(identity("d")).unwrap().id, "r5");
}

#[test]
fn legacy_identity_without_principal_stays_unknown_and_serializes_without_a_guess() {
    let root = tempfile::tempdir().unwrap();
    let path = root.path().join("resources.json");
    let identity = identity("a");
    std::fs::write(
        &path,
        json!({"next":2,"ids":{"r1":{"identity":identity,"retired":false}}}).to_string(),
    )
    .unwrap();
    let mut map = IdentityMap::open(Some(path.clone())).unwrap();
    assert_eq!(map.recorded_principal("r1", &identity), None);
    map.identify(identity.clone()).unwrap();
    let saved: serde_json::Value = serde_json::from_slice(&std::fs::read(path).unwrap()).unwrap();
    assert!(saved["ids"]["r1"].get("principal").is_none());
    assert_eq!(
        map.bind_principal("r1", &identity, "p:first".into())
            .unwrap(),
        "p:first"
    );
    assert_eq!(
        map.bind_principal("r1", &identity, "p:other".into())
            .unwrap(),
        "p:first",
        "existing assignments are immutable"
    );
    let mut other = identity.clone();
    other.incarnation = "other".into();
    assert!(map.bind_principal("r1", &other, "p:wrong".into()).is_err());
}

#[tokio::test]
async fn principal_identity_write_failures_preserve_replacement_adoption_boundary() {
    for renamed in [false, true] {
        let root = tempfile::tempdir().unwrap();
        let core = core(root.path());
        let creation = {
            let mut c = core.lock().unwrap();
            c.upsert_resource("fixture", facts("a")).unwrap();
            c.configure_identity_writer(Arc::new(move |path, bytes| {
                if renamed {
                    crate::store::write_atomic(path, bytes)?;
                }
                let mut error: crate::store::AtomicWriteError =
                    std::io::Error::other("principal durability fault").into();
                error.renamed = renamed;
                Err(error)
            }))
            .unwrap();
            c.creations.capture("fixture").unwrap()
        };
        let error = submit(&core, 256, move |c, map, tokens| {
            c.stage_spawn(
                map,
                tokens,
                "fixture".into(),
                facts("a"),
                Some("p:launch".into()),
                false,
                creation,
                None,
            )
        })
        .await
        .unwrap_err();
        assert_eq!(
            error.kind(),
            if renamed {
                "durability_unconfirmed"
            } else {
                "io"
            }
        );
        let expected = renamed.then_some("p:launch");
        assert_eq!(
            core.lock()
                .unwrap()
                .identities
                .recorded_principal("r1", &identity("a")),
            expected
        );
        assert!(
            core.lock().unwrap().resources["r1"].principal.is_none(),
            "an unconfirmed spawn does not publish a success stamp"
        );
        shutdown(&core, Duration::from_secs(1)).await;
        let recovered = IdentityMap::open(Some(root.path().join("resources.json"))).unwrap();
        assert_eq!(
            recovered.recorded_principal("r1", &identity("a")),
            expected,
            "a renamed assignment survives restart; a clean failure does not"
        );
    }
}

#[tokio::test]
async fn coalesced_earlier_metadata_cannot_publish_a_later_spawn_stamp_early() {
    let root = tempfile::tempdir().unwrap();
    let core = core(root.path());
    let from = core.lock().unwrap().seq;
    submit(&core, 512, |c, map, tokens| {
        let observed = c.stage_upsert(map, tokens, "fixture".into(), vec![facts("a")], false)?;
        let creation = c.creations.capture("fixture")?;
        let spawned = c.stage_spawn(
            map,
            tokens,
            "fixture".into(),
            facts("a"),
            Some("p:launch".into()),
            false,
            creation,
            None,
        )?;
        Ok(Box::new(move |c, outcome| {
            observed(c, outcome)?;
            spawned(c, outcome)
        }))
    })
    .await
    .unwrap();
    let rows = core
        .lock()
        .unwrap()
        .events_since(from)
        .unwrap()
        .into_iter()
        .filter(|event| event["type"] == "resource")
        .map(|event| event["data"].clone())
        .collect::<Vec<_>>();
    assert_eq!(rows.len(), 2);
    assert!(rows[0]["principal"].is_null());
    assert_eq!(rows[1]["principal"], "p:launch");
    let mut stamped = rows[0].clone();
    stamped["principal"] = json!("p:launch");
    assert_eq!(rows[1], stamped);
    shutdown(&core, Duration::from_secs(1)).await;
}

#[tokio::test]
async fn spawn_keeps_the_principal_only_stamp_separate_from_bridge_observation() {
    let root = tempfile::tempdir().unwrap();
    let core = core(root.path());
    let (creation, from) = {
        let mut c = core.lock().unwrap();
        (c.creations.capture("fixture").unwrap(), c.seq)
    };
    let result = submit(&core, 256, move |c, map, tokens| {
        c.stage_spawn(
            map,
            tokens,
            "fixture".into(),
            facts("a"),
            Some("owner".into()),
            true,
            creation,
            None,
        )
    })
    .await
    .unwrap();
    assert_eq!(result, "r1");
    let rows = core
        .lock()
        .unwrap()
        .events_since(from)
        .unwrap()
        .into_iter()
        .filter(|event| event["type"] == "resource")
        .map(|event| event["data"].clone())
        .collect::<Vec<_>>();
    assert_eq!(rows.len(), 3);
    assert!(rows[0]["principal"].is_null());
    assert_eq!(rows[0]["bridge"], false);
    let mut stamped = rows[0].clone();
    stamped["principal"] = json!("owner");
    assert_eq!(rows[1], stamped);
    stamped["bridge"] = json!(true);
    assert_eq!(rows[2], stamped);
}

#[tokio::test]
async fn clean_and_postrename_failures_preserve_crash_high_water_and_publication() {
    for renamed in [false, true] {
        let root = tempfile::tempdir().unwrap();
        let core = core(root.path());
        assert_eq!(
            core.lock()
                .unwrap()
                .upsert_resource("fixture", facts("durable"))
                .unwrap(),
            "r1"
        );
        core.lock()
            .unwrap()
            .configure_identity_writer(Arc::new(move |path, bytes| {
                if renamed {
                    crate::store::write_atomic(path, bytes)?;
                }
                let mut error: crate::store::AtomicWriteError =
                    std::io::Error::other("injected crash boundary").into();
                error.renamed = renamed;
                Err(error)
            }))
            .unwrap();
        let first = upsert(&core, "a");
        let second = upsert(&core, "b");
        for receipt in [first, second] {
            assert_eq!(
                wait(receipt).await.unwrap_err().kind(),
                if renamed {
                    "durability_unconfirmed"
                } else {
                    "io"
                }
            );
        }
        assert_eq!(
            core.lock().unwrap().resources.len(),
            if renamed { 3 } else { 1 }
        );
        // This reload represents a crash between replacement and receipt delivery. Only
        // renamed ids can ever have escaped, and all of them remain reserved after restart.
        let mut restarted = IdentityMap::open(Some(root.path().join("resources.json"))).unwrap();
        assert!(restarted.active("r1"));
        assert_eq!(restarted.active("r2"), renamed);
        assert_eq!(restarted.active("r3"), renamed);
        assert_eq!(
            restarted.identify(identity("after-crash")).unwrap().id,
            if renamed { "r4" } else { "r2" }
        );
    }
}
struct Gate {
    entered: tokio::sync::Notify,
    released: Mutex<bool>,
    wake: Condvar,
}
impl Gate {
    fn new() -> Arc<Self> {
        Arc::new(Self {
            entered: tokio::sync::Notify::new(),
            released: Mutex::new(false),
            wake: Condvar::new(),
        })
    }
    fn writer(self: &Arc<Self>) -> crate::store::DurableWriter {
        let gate = self.clone();
        Arc::new(move |path, bytes| {
            gate.entered.notify_one();
            let released = gate.released.lock().unwrap();
            let (released, _) = gate
                .wake
                .wait_timeout_while(released, Duration::from_secs(5), |released| !*released)
                .unwrap();
            assert!(*released, "test must release its owned writer");
            crate::store::write_atomic(path, bytes)
        })
    }
    fn release(&self) {
        *self.released.lock().unwrap() = true;
        self.wake.notify_all();
    }
}
#[tokio::test]
async fn replacement_cannot_revive_old_facts_but_dispatched_ids_are_adopted() {
    let root = tempfile::tempdir().unwrap();
    let core = core(root.path());
    let gate = Gate::new();
    core.lock()
        .unwrap()
        .configure_identity_writer(gate.writer())
        .unwrap();
    let receipt = upsert(&core, "a");
    tokio::time::timeout(Duration::from_secs(2), gate.entered.notified())
        .await
        .unwrap();
    {
        let mut c = core.lock().unwrap();
        let (tx, _) = tokio::sync::mpsc::unbounded_channel();
        c.install_adapter(
            AdapterHandle {
                name: "fixture".into(),
                session: None,
                context: None,
                capabilities: json!({}),
                cmds: tx,
            },
            true,
        )
        .unwrap();
    }
    gate.release();
    let error = wait(receipt).await.unwrap_err();
    assert_eq!(error.kind(), "unavailable");
    assert_eq!(error.data.unwrap()["outcome"], "indeterminate");
    let c = core.lock().unwrap();
    assert!(
        c.identities.active("r1"),
        "never discard a renamed candidate"
    );
    assert!(
        c.resources.is_empty(),
        "old source cannot publish available facts"
    );
}
#[tokio::test]
async fn active_identity_writer_retains_state_lock_past_shutdown_deadline() {
    let root = tempfile::tempdir().unwrap();
    let core = core(root.path());
    let gate = Gate::new();
    core.lock()
        .unwrap()
        .configure_identity_writer(gate.writer())
        .unwrap();
    let receipt = upsert(&core, "a");
    tokio::time::timeout(Duration::from_secs(2), gate.entered.notified())
        .await
        .unwrap();
    shutdown(&core, Duration::from_millis(5)).await;
    {
        let mut c = core.lock().unwrap();
        c.store.release_state();
        c.shutdown.finish();
    }
    assert!(Store::open_locked_within(root.path().join("workspace.json"), Duration::ZERO).is_err());
    gate.release();
    assert!(wait(receipt).await.is_err());
    assert!(core.lock().unwrap().identities.active("r1"));
    assert!(core.lock().unwrap().resources.is_empty());
    Store::open_locked(root.path().join("workspace.json")).unwrap();
}
