//! Actual item-channel tests: production bridge/SDK, credited provider wire, shared viewer reducer.
use super::*;
use vqro::provider_client::items::ItemView;

impl Core {
    async fn open_items(&self, id: u64, after: Value, window: usize) -> Value {
        let incarnation = self.facts.lock().unwrap()["endpoint-1"]["incarnation"].clone();
        match self
            .peer
            .call_with_timeout(
                "stream.open",
                json!({"generation":self.generation,
            "stream":id,"ref":"endpoint-1","incarnation":incarnation,"channel":"items",
            "after":after,"window_bytes":window}),
                Duration::from_secs(3),
            )
            .await
        {
            Ok(value) => value,
            Err(error) => json!({"_error":format!("{error:?}")}),
        }
    }
    fn credit(&self, id: u64) {
        self.auto_credit.lock().unwrap().insert(id);
        let outstanding: usize = self
            .events
            .lock()
            .unwrap()
            .iter()
            .filter(|e| e["method"] == "stream.data" && e["params"]["stream"] == id)
            .map(|e| {
                B64.decode(e["params"]["data"].as_str().unwrap())
                    .unwrap()
                    .len()
            })
            .sum();
        if outstanding > 0 {
            self.peer.notify(
                "stream.credit",
                json!({"generation":self.generation,"stream":id,"bytes":outstanding}),
            );
        }
    }
    fn detach(&self, id: u64) {
        self.auto_credit.lock().unwrap().remove(&id);
        self.peer.notify(
            "stream.close",
            json!({"generation":self.generation,"stream":id}),
        );
    }
    fn bytes(&self, id: u64) -> Vec<u8> {
        self.events
            .lock()
            .unwrap()
            .iter()
            .filter(|e| e["method"] == "stream.data" && e["params"]["stream"] == id)
            .flat_map(|e| B64.decode(e["params"]["data"].as_str().unwrap()).unwrap())
            .collect()
    }
    fn view(&self, id: u64) -> ItemView {
        self.seeded_view(id, &[])
    }
    fn seeded_view(&self, id: u64, seed: &[u8]) -> ItemView {
        Self::reduce_view(&self.events.lock().unwrap(), id, seed)
    }
    fn paired_views(&self, left: u64, right: u64, seed: &[u8]) -> (ItemView, ItemView) {
        let events = self.events.lock().unwrap();
        (
            Self::reduce_view(&events, left, &[]),
            Self::reduce_view(&events, right, seed),
        )
    }
    fn reduce_view(events: &[Value], id: u64, seed: &[u8]) -> ItemView {
        let mut view = ItemView::new();
        view.feed(seed);
        view.stream_ended(); // discard any uncommitted final line before continuing on another stream
        let mut offset = 0;
        for event in events.iter().filter(|e| e["params"]["stream"] == id) {
            if event["method"] == "stream.data" {
                assert_eq!(event["params"]["offset"].as_u64(), Some(offset));
                let bytes = B64
                    .decode(event["params"]["data"].as_str().unwrap())
                    .unwrap();
                offset += bytes.len() as u64;
                view.feed(&bytes);
            } else if event["method"] == "stream.closed" || event["method"] == "stream.gap" {
                view.stream_ended();
            }
        }
        assert_eq!(
            view.errors.total(),
            0,
            "invalid canonical item records: {:?}",
            view.errors
        );
        view
    }
    fn has_event(&self, id: u64, method: &str) -> bool {
        self.events
            .lock()
            .unwrap()
            .iter()
            .any(|e| e["params"]["stream"] == id && e["method"] == method)
    }
    async fn wait_items(&mut self, mut predicate: impl FnMut(&Self) -> bool) {
        tokio::time::timeout(Duration::from_secs(5), async {
            loop {
                if predicate(self) {
                    return;
                }
                self.changed.changed().await.unwrap();
            }
        })
        .await
        .expect("item stream condition");
    }
    async fn new_session(&self, effect: &str) {
        let result = self
            .effect(
                effect,
                "endpoint-1",
                "agent.session",
                json!({"v":0,"action":"new"}),
                1000,
            )
            .await;
        assert_eq!(
            result["outcome"],
            "observed",
            "session {effect}: reply={result}; facts={:?}",
            self.facts.lock().unwrap().get("endpoint-1")
        );
    }
}

#[tokio::test]
async fn restored_native_page_shows_historical_tail_without_a_turn() {
    let root = tempfile::tempdir().unwrap();
    let listener = UnixListener::bind(root.path().join("core.sock")).unwrap();
    let child = bridge(&root, 1, 0, &["--small-history"]);
    let mut core = Core::accept(&listener, 1, "bootstrap").await;
    core.wait(|facts| facts.len() == 1).await;
    core.new_session("history-new").await;
    let session = core.facts.lock().unwrap()["endpoint-1"]["data"]["agent"]["session"]["id"].clone();
    let resumed = core.effect("history-resume", "endpoint-1", "agent.session",
        json!({"v":0,"action":"resume","session":session}), 1000).await;
    assert_eq!(resumed["outcome"], "observed");
    core.open_items(71, Value::Null, 262144).await;
    core.credit(71);
    core.wait_items(|c| String::from_utf8_lossy(&c.bytes(71)).contains("historical fixture 9")).await;
    let bytes = core.bytes(71);
    let text = String::from_utf8_lossy(&bytes);
    assert!(text.contains("historical fixture 0"));
    assert!(text.contains("\"historical\":true"));
    core.wait_items(|c| c.view(71).entity("notice", "resume-history-notice")
        .is_some_and(|(_, value)| value["display_hint"] == "conversation_gap"
            && value["native"]["reason"].as_str().is_some_and(|s| s.contains("Some earlier messages")))).await;
    let log = std::fs::read_to_string(root.path().join("native.jsonl")).unwrap();
    let rows: Vec<Value> = log.lines().map(|line| serde_json::from_str(line).unwrap()).collect();
    assert_eq!(rows.iter().filter(|r| r["method"] == "thread/items/list").count(), 1);
    assert!(!rows.iter().any(|r| matches!(r["method"].as_str(), Some("turn/start" | "turn/steer"))));
    finish(child).await; core.close().await;
}

#[tokio::test]
async fn oversized_history_page_is_omitted_and_same_native_control_pipe_survives() {
    let root = tempfile::tempdir().unwrap();
    let listener = UnixListener::bind(root.path().join("core.sock")).unwrap();
    let mut child = bridge(&root, 1, 0, &["--oversized-history"]);
    let mut core = Core::accept(&listener, 1, "bootstrap").await;
    core.wait(|facts| facts.len() == 1).await;
    core.new_session("large-new").await;
    let session = core.facts.lock().unwrap()["endpoint-1"]["data"]["agent"]["session"]["id"].clone();
    assert_eq!(core.effect("large-resume", "endpoint-1", "agent.session",
        json!({"v":0,"action":"resume","session":session}), 1000).await["outcome"], "observed");
    core.open_items(72, Value::Null, 262144).await; core.credit(72);
    core.wait_items(|c| c.view(72).entity("notice", "resume-history-notice")
        .is_some_and(|(_, value)| value["display_hint"] == "conversation_gap"
            && value["native"]["reason"].as_str().is_some_and(|s| s.contains("too large")))).await;
    assert!(child.try_wait().unwrap().is_none());
    assert_eq!(core.effect("large-list", "endpoint-1", "agent.session", json!({"v":0,"action":"list"}), 1000).await["outcome"], "observed");
    let log = std::fs::read_to_string(root.path().join("native.jsonl")).unwrap();
    let rows: Vec<Value> = log.lines().map(|line| serde_json::from_str(line).unwrap()).collect();
    assert_eq!(rows.iter().filter(|r| r["method"] == "thread/items/list").count(), 1);
    assert!(!rows.iter().any(|r| matches!(r["method"].as_str(), Some("turn/start" | "turn/steer"))));
    finish(child).await; core.close().await;
}

#[tokio::test]
async fn late_oversized_history_after_timeout_does_not_disconnect_the_next_control() {
    let root = tempfile::tempdir().unwrap();
    let gate = root.path().join("release-history");
    let listener = UnixListener::bind(root.path().join("core.sock")).unwrap();
    let child = bridge(&root, 1, 0, &["--oversized-history", "--history-gate", gate.to_str().unwrap()]);
    let mut core = Core::accept(&listener, 1, "bootstrap").await;
    core.wait(|facts| facts.len() == 1).await; core.new_session("late-new").await;
    let session = core.facts.lock().unwrap()["endpoint-1"]["data"]["agent"]["session"]["id"].clone();
    assert_eq!(core.effect("late-resume", "endpoint-1", "agent.session", json!({"v":0,"action":"resume","session":session}), 1000).await["outcome"], "observed");
    core.open_items(73, Value::Null, 262144).await; core.credit(73);
    core.wait_items(|c| c.view(73).entity("notice", "resume-history-notice")
        .is_some_and(|(_, value)| value["display_hint"] == "conversation_gap"
            && value["native"]["reason"].as_str().is_some_and(|s| s.contains("still loading earlier messages")))).await;
    let incarnation = core.facts.lock().unwrap()["endpoint-1"]["incarnation"].clone();
    let blocked = core.peer.call_with_timeout("effect.invoke", json!({"generation":core.generation,"effect":"blocked-control",
        "author":"client:test","actor":"actor:test","principal":"p:test","initiator":"caller:original",
        "ref":"endpoint-1","incarnation":incarnation,"op":"agent.session","args":{"v":0,"action":"list"},"deadline_ms":50}), Duration::from_secs(1)).await.unwrap_err();
    assert!(blocked.message.contains("still loading earlier messages"), "{blocked}");
    std::fs::write(&gate, b"release").unwrap();
    // The release file only lets the native peer begin its reply; it does not
    // prove the bridge has drained the oversized record and released admission.
    core.wait_items(|c| String::from_utf8_lossy(&c.bytes(73)).contains("history reply drained")).await;
    assert_eq!(core.effect("late-list", "endpoint-1", "agent.session", json!({"v":0,"action":"list"}), 2000).await["outcome"], "observed");
    finish(child).await; core.close().await;
}

#[cfg(target_os = "linux")]
#[tokio::test]
async fn process_stop_bypasses_a_hung_history_read_and_reaps_owned_native_child() {
    hung_history_stop(false, false).await;
}

#[cfg(target_os = "linux")]
#[tokio::test]
async fn process_stop_does_not_depend_on_a_session_publication_ack() {
    hung_history_stop(true, false).await;
}

#[cfg(target_os = "linux")]
#[tokio::test]
async fn process_fixture_is_reaped_when_the_test_unwinds_during_hung_history() {
    hung_history_stop(false, true).await;
}

// Stop does not require a confirmed session-effect audit. It requires the actual
// session cutover and a native history request. A publication timeout is a truthful
// indeterminate result after native success, not evidence that the session failed.
#[cfg(target_os = "linux")]
async fn observe_stop_session(
    core: &mut Core,
    effect: &str,
    args: Value,
) -> (Value, tokio::task::JoinHandle<Result<Value, vqro::rpc::RpcError>>) {
    let agent = core.facts.lock().unwrap()["endpoint-1"]["data"]["agent"].clone();
    let previous_epoch = agent["epoch"].clone();
    let incarnation = core.facts.lock().unwrap()["endpoint-1"]["incarnation"].clone();
    let peer = core.peer.clone();
    let params = json!({"generation":core.generation,"effect":effect,
        "author":"client:wire:99","actor":"actor:test","principal":"p:test","initiator":"caller:original",
        "ref":"endpoint-1","incarnation":incarnation,"op":"agent.session","args":args,"deadline_ms":1000});
    let reply = tokio::spawn(async move {
        peer.call_with_timeout("effect.invoke", params, Duration::from_secs(5)).await
    });
    core.wait(|facts| {
        let agent = &facts["endpoint-1"]["data"]["agent"];
        agent["epoch"] != previous_epoch && agent["session"]["id"].is_string()
            && (args["action"] == "new" || agent["session"]["id"] == args["session"])
    }).await;
    let session = core.facts.lock().unwrap()["endpoint-1"]["data"]["agent"]["session"]["id"].clone();
    (session, reply)
}

#[cfg(target_os = "linux")]
fn check_stop_session_reply(reply: Result<Value, vqro::rpc::RpcError>, session: &Value) {
    match reply {
        Ok(value) => {
            assert_eq!(value["outcome"], "observed");
            assert_eq!(value["data"]["session"]["id"], *session);
        }
        Err(error) => {
            let data = error.data.expect("native observation retained on publication timeout");
            assert_eq!(data["outcome"], "indeterminate");
            assert_eq!(data["native_outcome"], "observed");
            assert_eq!(data["native_data"]["session"]["id"], *session);
            assert_eq!(data["publication_kind"], "timeout");
        }
    }
}

#[cfg(target_os = "linux")]
async fn hung_history_stop(hold_publication: bool, unwind: bool) {
    let root = tempfile::tempdir().unwrap();
    let gate = root.path().join("never-release-history");
    let listener = UnixListener::bind(root.path().join("core.sock")).unwrap();
    let child = bridge(&root, 1, 0, &["--small-history", "--history-gate", gate.to_str().unwrap()]);
    let mut core = Core::accept(&listener, 1, "bootstrap").await;
    core.wait(|facts| facts.len() == 1).await;
    let held_ack = hold_publication.then(|| core.hold_next_sync_ack());
    let (session, new_reply) = observe_stop_session(&mut core, "stop-new", json!({"v":0,"action":"new"})).await;
    // Do not queue a second session mutation behind the first publication: its
    // deadline starts at provider admission, not when that publisher becomes free.
    let new_result = new_reply.await.unwrap();
    if hold_publication { assert!(new_result.is_err(), "the held ACK must exercise indeterminate publication"); }
    check_stop_session_reply(new_result, &session);
    let (resumed, resume_reply) = observe_stop_session(&mut core, "stop-resume",
        json!({"v":0,"action":"resume","session":session})).await;
    assert_eq!(resumed, session);
    tokio::time::timeout(Duration::from_secs(2), async {
        loop {
            if std::fs::read_to_string(root.path().join("native.jsonl")).unwrap_or_default().contains("thread/items/list") { break; }
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
    }).await.unwrap();
    let pid = child.id().unwrap();
    let native = std::fs::read_to_string(format!("/proc/{pid}/task/{pid}/children")).unwrap();
    let native_pid = native.split_whitespace().next().expect("owned native child").to_owned();
    if unwind {
        let panic = std::panic::catch_unwind(std::panic::AssertUnwindSafe(move || {
            let _owned = child;
            panic!("deliberate test assertion after native history started");
        }));
        assert!(panic.is_err());
        assert!(!std::path::Path::new(&format!("/proc/{pid}")).exists(), "bridge reaped during unwind");
    } else {
        // The bridge's shutdown-only stdin is a process-level stop, not native RPC.
        tokio::time::timeout(Duration::from_secs(5), finish(child)).await.expect("Stop cannot wait behind optional history");
    }
    assert!(!std::path::Path::new(&format!("/proc/{native_pid}")).exists(), "native child reaped on Stop or unwind");
    check_stop_session_reply(resume_reply.await.unwrap(), &session);
    // No operation is replayed to obtain a nicer receipt.
    let ledger = std::fs::read_to_string(root.path().join("native.jsonl")).unwrap();
    for method in ["thread/start", "thread/resume", "thread/items/list"] {
        assert_eq!(ledger.lines().filter(|line| serde_json::from_str::<Value>(line).unwrap()["method"] == method).count(), 1);
    }
    drop(held_ack);
    core.close().await;
}

fn completed_run(fact: &Value, run: &str) -> bool {
    fact["data"]["agent"]["state"] == "idle"
        && fact["data"]["agent"]["completion"]["id"].as_str() == Some(run)
}

#[test]
fn completion_fence_rejects_pre_send_idle_and_a_previous_turn_completion() {
    let mut fact = json!({"data":{"agent":{"state":"idle","completion":null}}});
    assert!(!completed_run(&fact, "turn-3"));
    fact["data"]["agent"]["completion"] = json!({"id":"turn-2","reason":"end_turn"});
    // The former state-only / completion != null predicates both accept this stale fact.
    assert_eq!(fact["data"]["agent"]["state"], "idle");
    assert_ne!(fact["data"]["agent"]["completion"], Value::Null);
    assert!(!completed_run(&fact, "turn-3"));
    fact["data"]["agent"]["completion"]["id"] = json!("turn-3");
    fact["data"]["agent"]["state"] = json!("running");
    assert!(!completed_run(&fact, "turn-3"));
    fact["data"]["agent"]["state"] = json!("idle");
    assert!(completed_run(&fact, "turn-3"));
}

#[tokio::test]
async fn credited_views_continue_independently_and_session_switch_fences_a_new_epoch() {
    let root = tempfile::tempdir().unwrap();
    let listener = UnixListener::bind(root.path().join("core.sock")).unwrap();
    let child = bridge(&root, 1, 0, &[]);
    let mut core = Core::accept(&listener, 1, "bootstrap").await;
    core.wait(|f| f.len() == 1).await;
    let initial_epoch = core.facts.lock().unwrap()["endpoint-1"]["data"]["agent"]["epoch"].clone();
    core.credit(1);
    let open = core.open_items(1, Value::Null, 262144).await;
    assert_eq!(open["initial"], "reset");
    assert_eq!(
        open["epoch"], initial_epoch,
        "sessionless facts and snapshot use one epoch"
    );
    core.wait_items(|c| c.view(1).snapshots == 1).await;
    assert_eq!(
        core.view(1).entity("session", "current").unwrap().1["id"],
        Value::Null
    );
    core.new_session("first").await;
    core.wait_items(|c| c.view(1).snapshots == 2).await;
    let epoch = core.view(1).epoch().unwrap().to_string();
    assert_ne!(Value::String(epoch.clone()), initial_epoch);
    assert_eq!(
        core.open_items(2, Value::Null, 64).await["initial"],
        "reset"
    );
    core.wait_items(|c| c.has_event(2, "stream.data")).await;
    assert_eq!(
        core.view(2).snapshots,
        0,
        "slow viewer has not completed its snapshot"
    );
    let first = core
        .send_and_observe("input", "endpoint-1", send("visible"), 1000)
        .await;
    assert_eq!(first["outcome"], "dispatched");
    let first_run = first["data"]["receipt"]["native"]["run"]
        .as_str()
        .expect("fixture ACK identifies its run")
        .to_owned();
    // Admission is not completion: a pre-send idle fact may still be the latest reduction.
    core.wait(|f| completed_run(&f["endpoint-1"], &first_run))
        .await;
    core.wait_items(|c| c.view(1).records > 0).await;
    // An independent query completes while the second viewer is stalled in SDK send().
    assert_eq!(
        core.effect(
            "receipt",
            "endpoint-1",
            "agent.receipt",
            json!({"v":0,"delivery":"visible"}),
            1000
        )
        .await["data"]["stage"],
        "admitted"
    );
    core.credit(2);
    core.wait_items(|c| c.view(2).snapshots == 1 && c.view(1).digest() == c.view(2).digest())
        .await;
    let seed = core.bytes(1);
    let before = core.seeded_view(99, &seed);
    let after = before.after();
    let before_seq = before.seq();
    core.detach(2);
    core.wait_items(|c| c.has_event(2, "stream.closed")).await;
    core.credit(3);
    let continued = core.open_items(3, after, 262144).await;
    assert_eq!(continued["initial"], "continue");
    assert_eq!(continued["epoch"], epoch);
    let continued = core
        .send_and_observe(
            "continued-input",
            "endpoint-1",
            send("continued"),
            1000,
        )
        .await;
    assert_eq!(continued["outcome"], "dispatched");
    let continued_run = continued["data"]["receipt"]["native"]["run"]
        .as_str()
        .expect("fixture ACK identifies its run")
        .to_owned();
    assert_ne!(continued_run, first_run);
    core.wait(|f| completed_run(&f["endpoint-1"], &continued_run))
        .await;
    core.wait_items(|c| {
        c.seeded_view(3, &seed).seq() > before_seq
            && c.view(1).digest() == c.seeded_view(3, &seed).digest()
    })
    .await;
    assert_eq!(
        core.seeded_view(3, &seed).snapshots,
        2,
        "continue adds no replacement snapshot"
    );
    core.new_session("second").await;
    let mut final_views = None;
    core.wait_items(|c| {
        let (left, right) = c.paired_views(1, 3, &seed);
        // Snapshot completion does not align the independent live-update cursors.
        if left.snapshots == 3 && right.snapshots == 3 && left.after() == right.after() {
            final_views = Some((left, right));
            true
        } else {
            false
        }
    })
    .await;
    let (left, right) = final_views.unwrap();
    assert_eq!(
        left.digest(),
        right.digest(),
        "same committed cursor {:?}",
        left.after()
    );
    assert_ne!(left.epoch(), Some(epoch.as_str()));
    finish(child).await;
    core.close().await;
}

#[tokio::test]
async fn actual_item_budget_reclaims_all_credit_blocked_snapshot_cursors_on_detach() {
    let root = tempfile::tempdir().unwrap();
    let listener = UnixListener::bind(root.path().join("core.sock")).unwrap();
    let child = bridge(&root, 1, 0, &[]);
    let mut core = Core::accept(&listener, 1, "bootstrap").await;
    core.wait(|f| f.len() == 1).await;
    for id in 1..=4 {
        assert_eq!(
            core.open_items(id, Value::Null, 1).await["initial"],
            "reset"
        );
    }
    core.wait_items(|c| (1..=4).all(|id| c.has_event(id, "stream.data")))
        .await;
    assert!(
        core.open_items(5, Value::Null, 1).await["_error"].is_string(),
        "four viewers fill the item budget"
    );
    for id in 1..=4 {
        core.detach(id);
    }
    core.wait_items(|c| (1..=4).all(|id| c.has_event(id, "stream.closed")))
        .await;
    for id in 6..=9 {
        assert_eq!(
            core.open_items(id, Value::Null, 1).await["initial"],
            "reset",
            "viewer/cursor/snapshot permits were not reclaimed"
        );
    }
    finish(child).await;
    core.close().await;
}

#[tokio::test]
async fn post_cut_retention_gap_is_explicit_and_reattach_resets_to_current_tail() {
    let root = tempfile::tempdir().unwrap();
    let listener = UnixListener::bind(root.path().join("core.sock")).unwrap();
    let child = bridge(&root, 1, 0, &[]);
    let mut core = Core::accept(&listener, 1, "bootstrap").await;
    core.wait(|f| f.len() == 1).await;
    core.new_session("new").await;
    core.credit(1);
    assert_eq!(
        core.open_items(1, Value::Null, 262144).await["initial"],
        "reset"
    );
    core.wait_items(|c| c.view(1).snapshots == 1).await;
    let old = core.view(1).after();
    assert_eq!(
        core.open_items(2, Value::Null, 64).await["initial"],
        "reset"
    );
    core.wait_items(|c| c.has_event(2, "stream.data")).await;
    for n in 0..32 {
        let mut input = send(&format!("large-{n}"));
        input["content"] = json!([{"type":"text","text":"z".repeat(20000)}]);
        let result = core
            .send_and_observe(
                &format!("large-{n}"),
                "endpoint-1",
                input,
                1000,
            )
            .await;
        assert_eq!(result["outcome"], "dispatched", "large-{n}: {result}");
        let run = result["data"]["receipt"]["native"]["run"]
            .as_str()
            .expect("fixture ACK identifies its run")
            .to_owned();
        core.wait(|f| completed_run(&f["endpoint-1"], &run))
            .await;
    }
    core.credit(2);
    core.wait_items(|c| c.has_event(2, "stream.gap")).await;
    let gap = core
        .events
        .lock()
        .unwrap()
        .iter()
        .find(|e| e["method"] == "stream.gap" && e["params"]["stream"] == 2)
        .unwrap()
        .clone();
    assert_eq!(gap["params"]["reason"]["gap"], "retention");
    core.detach(2);
    core.credit(3);
    assert_eq!(core.open_items(3, old, 262144).await["initial"], "reset");
    core.wait_items(|c| c.view(3).snapshots == 1 && c.view(1).digest() == c.view(3).digest())
        .await;
    finish(child).await;
    core.close().await;
}
