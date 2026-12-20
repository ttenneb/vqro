use super::*;
use crate::codex::Endpoint;
use crate::provider_client::items::ItemView;

#[path = "refusal_tests.rs"]
mod refusals;
#[path = "../../tests/support/whole_thinking.rs"]
mod whole_thinking;

#[test]
fn whole_thinking_impossible_codex_group_keeps_existing_conversation() {
    let mut p=Projection::new("e".into());
    for n in 0..5 {assert!(p.put("message",&format!("conversation{n}"),json!({"role":"assistant","final":true,"content":[{"type":"text","text":"retained conversation"}]}),true));}
    assert!(p.put("message","too-large",json!({"role":"thought","final":true,"content":[{"type":"text","text":"x".repeat(460*1024)}]}),true));
    assert_eq!((0..5).filter(|n|p.journal.entity("message",&format!("conversation{n}")).is_some()).count(),5);
    assert_eq!(p.journal.entity("message","too-large").unwrap().1["content"][0]["_preview_bytes"],460*1024);
    whole_thinking::assert_no_orphans(&p.journal.snapshot());
}
#[test]
fn whole_thinking_incomplete_codex_update_preserves_owned_source() {
    let mut p=Projection::new("e".into());let source="x".repeat(95*1024);
    assert!(p.put("message","m",json!({"role":"thought","final":false,"content":[{"type":"text","text":source}]}),true));
    let old=p.journal.entity("message","m").unwrap().1["content"][0]["text_ref"].clone();
    assert!(p.put("message","m",json!({"role":"thought","final":true,"incomplete":true,"content":[]}),false));
    let v=p.journal.entity("message","m").unwrap().1;
    assert_eq!(v["content"][0]["text_ref"],old);
    assert_eq!(v["final"],true);assert_eq!(v["incomplete"],true);
    whole_thinking::assert_text(&p.journal.snapshot(),&source);
    whole_thinking::assert_no_orphans(&p.journal.snapshot());
}
#[test]
fn whole_thinking_codex_eviction_and_epoch_remove_whole_groups() {
    let source = "x".repeat(95 * 1024);
    let mut p = Projection::new("e".into());
    p.apply(vec![Change::new("message", "thought", json!({"role":"thought","final":true,"content":[{"type":"text","text":source}]}))]);
    whole_thinking::assert_text(&p.journal.snapshot(), &source);
    for n in 0..100 {
        p.apply(vec![Change::new("message", format!("m{n}"), json!({"role":"assistant","final":true,
            "content":[{"type":"text","text":"x".repeat(16000)}]}))]);
    }
    whole_thinking::assert_no_orphans(&p.journal.snapshot());
    assert!(p.journal.entity("message", "thought").is_none());
    p.reset("next");
    whole_thinking::assert_no_orphans(&p.journal.snapshot());
    assert!(p.journal.is_empty());
}

#[test]
fn whole_thinking_codex_preserves_all_disclosed_reasoning_summary_text() {
    let source = "x".repeat(95 * 1024);
    let mut endpoint = Endpoint::new("s".into(), "i".into(), "h".into(), "e".into());
    endpoint.set_session(&json!({"id":"native","status":{"type":"idle"}}), "e2".into()).unwrap();
    let mut projection = Projection::new("e2".into());
    projection.apply(endpoint.notification("item/started", &json!({"threadId":"native","item":{
        "id":"thought","type":"reasoning","summary":["start"]}})));
    projection.apply(endpoint.notification("item/completed", &json!({"threadId":"native","item":{
        "id":"thought","type":"reasoning","summary":[source]}})));
    whole_thinking::assert_text(&projection.journal.snapshot(), &source);
    assert!(projection.journal.entity_bytes() <= ENTITY_TOTAL);
}

fn drain(cursor: &mut ItemCursor, projection: &mut Projection, view: &mut ItemView) {
    loop {
        match cursor.next(&mut projection.journal, ENTITY_BYTES) {
            Next::Data(bytes) => {
                for chunk in bytes.chunks(7) {
                    view.feed(chunk);
                }
            }
            Next::Idle => break,
            Next::Gap(reason) => panic!("unexpected gap {reason}"),
        }
    }
    assert_eq!(view.errors.total(), 0);
}

#[test]
fn relay52_oversized_endpoint_completion_updates_bounded_metadata_through_projection() {
    let mut endpoint=Endpoint::new("s".into(),"i".into(),"h".into(),"e".into());
    endpoint.set_session(&json!({"id":"native","status":{"type":"idle"}}),"e2".into()).unwrap();
    let mut projection=Projection::new("e2".into());
    let start=endpoint.notification("item/started",&json!({"threadId":"native","item":{"id":"cmd","type":"commandExecution",
        "command":"cat /private/old","status":"inProgress","aggregatedOutput":"retained prefix"}}));
    let id=start.iter().find(|c|c.kind=="tool").unwrap().id.clone();
    projection.apply(start);
    let before=projection.journal.entity("tool",&id).unwrap().1.clone();
    let end=endpoint.notification("item/completed",&json!({"threadId":"native","item":{"id":"cmd","type":"commandExecution",
        "command":"cat /private/new","status":"completed","durationMs":12,"aggregatedOutput":"x".repeat(ENTITY_BYTES*2)}}));
    assert_eq!(end.iter().find(|c|c.kind=="tool").unwrap().value["duration_ms"],12);
    projection.apply(end);
    let after=projection.journal.entity("tool",&id).unwrap().1;
    assert_eq!(after["status"],"completed");
    assert_eq!(after["duration_ms"],12);
    assert_eq!(after["input"]["command"],"cat /private/new");
    assert_eq!(after["content"],before["content"],"oversized output does not replace fitting old content");
    assert_eq!(after["seen_ms"],before["seen_ms"]);
    assert!(after.get("started_ms").is_none() && after.get("ended_ms").is_none());
    assert_eq!(after["incomplete"],true);

    let start=endpoint.notification("item/started",&json!({"threadId":"native","item":{"id":"files","type":"fileChange",
        "status":"inProgress","changes":[{"path":"/private/old"}]}}));
    let id=start.iter().find(|c|c.kind=="tool").unwrap().id.clone();
    projection.apply(start);
    projection.apply(endpoint.notification("item/completed",&json!({"threadId":"native","item":{"id":"files","type":"fileChange",
        "status":"failed","durationMs":0,"changes":[{"path":"/private/new","diff":"x".repeat(ENTITY_BYTES*2)}]}})));
    let after=projection.journal.entity("tool",&id).unwrap().1;
    assert_eq!(after["status"],"failed");
    assert_eq!(after["duration_ms"],0);
    assert_eq!(after["locations"],json!([{"path":"/private/new"}]));
}

#[test]
fn relay52_incomplete_metadata_merge_is_bounded_and_never_promotes_clocks() {
    let mut p=Projection::new("bounded".into());
    p.apply(vec![Change::new("tool","t",json!({"status":"running","input":{"path":"old"},
        "content":[{"type":"text","text":"kept"}]}))]);
    let before=p.journal.entity("tool","t").unwrap().1.clone();
    p.apply(vec![Change::new("tool","t",json!({"incomplete":true,"status":"completed","duration_ms":-1,
        "input":{"path":"x".repeat(9000)},"locations":[{"path":"x".repeat(9000)}],
        "seen_ms":1,"started_ms":1,"ended_ms":2,"at_ms":3}))]);
    let after=p.journal.entity("tool","t").unwrap().1;
    assert_eq!(after["status"],"completed");
    assert_eq!(after["input"],before["input"]);
    assert_eq!(after["content"],before["content"]);
    assert_eq!(after["seen_ms"],before["seen_ms"]);
    assert!(after.get("duration_ms").is_none() && after.get("locations").is_none());
    assert!(after.get("started_ms").is_none() && after.get("ended_ms").is_none() && after.get("at_ms").is_none());
}

#[test]
fn relay52_tool_seen_is_live_start_only_never_native_or_restore_time() {
    let mut p=Projection::new("seen".into());
    p.apply(vec![Change::new("tool","live",json!({"status":"running"}))]);
    let seen=p.journal.entity("tool","live").unwrap().1["seen_ms"].as_u64().expect("observation clock");
    p.apply(vec![Change::new("tool","live",json!({"status":"completed"}))]);
    let value=p.journal.entity("tool","live").unwrap().1;
    assert_eq!(value["seen_ms"],seen);
    assert!(value.get("started_ms").is_none() && value.get("at_ms").is_none());
    p.apply(vec![Change::new("tool","history",json!({"status":"completed","historical":true}))]);
    assert!(p.journal.entity("tool","history").unwrap().1.get("seen_ms").is_none());
    p.apply(vec![Change::new("tool","orphan",json!({"status":"completed"}))]);
    assert!(p.journal.entity("tool","orphan").unwrap().1.get("seen_ms").is_none());
}

#[test]
fn resume_history_is_bounded_historical_and_uses_live_item_identity() {
    let mut endpoint = Endpoint::new("s".into(), "i".into(), "h".into(), "e".into());
    endpoint.set_session(&json!({"id":"native","status":{"type":"idle"}}), "e2".into()).unwrap();
    let items: Vec<_> = (0..300).map(|n| json!({"type":"agentMessage","id":format!("m{n}"),"text":format!("past {n}")})).collect();
    let response = json!({"thread":{"id":"native","turns":[{"items":items}]}});
    let history = endpoint.historical_items(&response);
    assert_eq!(history.len(), 128);
    assert_eq!(history[0].value["content"][0]["text"], "past 172");
    assert!(history.iter().all(|change| change.value["historical"] == true && change.value["final"] == true));
    let live = endpoint.notification("item/completed", &json!({"threadId":"native","item":{"type":"agentMessage","id":"m299","text":"past 299"}}));
    assert_eq!(history.last().unwrap().id, live[0].id);
    let last_id = history.last().unwrap().id.clone();
    let mut projection = Projection::new("e2".into());
    projection.apply(history);
    let (_, retained) = projection.journal.entity("message", &last_id).expect("historical final creates its base");
    assert_eq!(retained["historical"], true);
    assert_eq!(retained["content"][0]["text"], "past 299");
    assert!(endpoint.historical_items(&json!({"thread":{"id":"other","turns":[]}})).is_empty());
}

#[test]
fn historical_put_never_replaces_an_existing_live_entity() {
    let mut projection = Projection::new("epoch".into());
    projection.apply(vec![Change::new("message", "shared", json!({"role":"assistant","content":[{"type":"text","text":"live answer"}],"final":true}))]);
    let before = projection.journal.entity("message", "shared").unwrap();
    let before = (before.0, before.1.clone());
    projection.apply(vec![Change::new("message", "shared", json!({"role":"assistant","content":[{"type":"text","text":"stale answer"}],"historical":true,"final":true}))]);
    let after = projection.journal.entity("message", "shared").unwrap();
    assert_eq!(after.0, before.0);
    assert_eq!(after.1, &before.1);
    assert_ne!(after.1["historical"], true);
}

#[test]
fn native_first_delta_creates_a_typed_base_and_final_put_keeps_position() {
    let mut endpoint = Endpoint::new("s".into(), "i".into(), "h".into(), "e".into());
    endpoint
        .set_session(
            &json!({"id":"native","status":{"type":"idle"}}),
            "e2".into(),
        )
        .unwrap();
    let mut p = Projection::new("e2".into());
    let delta = endpoint.notification(
        "item/agentMessage/delta",
        &json!({"threadId":"native","itemId":"m","delta":"héllo"}),
    );
    let mapped_id = delta[0].id.clone();
    assert_ne!(mapped_id, "m"); // native IDs cannot impersonate scoped child IDs
    p.apply(delta);
    let (rev, value) = p.journal.entity("message", &mapped_id).unwrap();
    assert_eq!(rev, 2);
    assert_eq!(value["content"][0]["text"], "héllo");
    let position = value["position"].clone();
    let completed = endpoint.notification("item/completed",&json!({"threadId":"native","item":{"type":"agentMessage","id":"m","text":"authoritative"}}));
    assert_eq!(completed[0].id, mapped_id);
    p.apply(completed);
    let (_, value) = p.journal.entity("message", &mapped_id).unwrap();
    assert_eq!(value["position"], position);
    assert_eq!(value["content"][0]["text"], "authoritative");
    assert_eq!(value["final"], true);
    let mut view = ItemView::new();
    let mut cursor = p.journal.open(None);
    drain(&mut cursor, &mut p, &mut view);
    assert_eq!(view.entity("message", &mapped_id).unwrap().1["position"], position);
}

#[test]
fn startup_survives_tail_pressure_updates_in_place_and_resets_per_epoch() {
    let mut p = Projection::new("e".into());
    assert!(p.put("startup", "current", json!({"model":"start"}), true));
    for n in 0..1000 {
        assert!(p.put("message", &format!("m{n}"), json!({"role":"assistant","content":[{"type":"text","text":"x".repeat(1000)}],"final":true}), true));
    }
    assert_eq!(
        p.journal
            .entity("startup", "current")
            .expect("startup is retained, not a tail message")
            .1["model"],
        "start"
    );
    assert!(p.put(
        "startup",
        "current",
        json!({"model":"start","skills":[]}),
        true
    ));
    assert_eq!(p.journal.entity("startup", "current").unwrap().0, 2);
    let mut view = ItemView::new();
    let mut cursor = p.journal.open(None);
    drain(&mut cursor, &mut p, &mut view);
    assert_eq!(
        view.entity("startup", "current").unwrap().1["model"],
        "start"
    );
    p.reset("next");
    assert!(p.journal.entity("startup", "current").is_none());
}

#[test]
fn tail_eviction_preserves_state_pending_requests_and_active_item_positions() {
    let mut p = Projection::new("e".into());
    p.put("state", "current", json!({"state":"requires_action"}), true);
    p.put(
        "request",
        "q",
        json!({"status":"pending","params":{"body":"x".repeat(16000)}}),
        true,
    );
    p.put(
        "tool",
        "active",
        json!({"title":"active","status":"running","content":[]}),
        true,
    );
    let position = p.journal.entity("tool", "active").unwrap().1["position"].clone();
    for n in 0..1000 {
        assert!(p.put("message",&format!("m{n}"),json!({"role":"assistant","content":[{"type":"text","text":"x".repeat(1000)}],"final":true}),true));
    }
    assert!(p.journal.retained_bytes() <= RETAIN_BYTES);
    assert!(p.journal.entity_bytes() <= ENTITY_TOTAL);
    assert!(p.journal.len() <= ENTITIES);
    assert!(p.normal_bytes <= ENTITY_TOTAL - CONTROL_RESERVE);
    assert_eq!(p.entries.len(), p.journal.len());
    assert_eq!(p.order.len(), p.journal.len());
    assert_eq!(
        p.journal.entity("state", "current").unwrap().1["state"],
        "requires_action"
    );
    assert_eq!(
        p.journal.entity("request", "q").unwrap().1["status"],
        "pending"
    );
    assert_eq!(
        p.journal.entity("tool", "active").unwrap().1["position"],
        position
    );
    assert!(p.journal.entity("message", "m0").is_none());
}

#[test]
fn large_delta_is_explicitly_incomplete_and_every_snapshot_record_stays_bounded() {
    let mut p = Projection::new("e".into());
    p.put("state", "current", json!({"state":"running"}), true);
    p.apply(vec![Change::append(
        "message",
        "m".into(),
        json!({"role":"assistant","content":[{"type":"text","text":""}],"final":false}),
        "/content/0/text",
        "漢字🙂".repeat(20000),
    )]);
    let (_, value) = p.journal.entity("message", "m").unwrap();
    assert_eq!(value["incomplete"], true);
    assert_eq!(
        p.journal.entity("state", "current").unwrap().1["items_incomplete"],
        true
    );
    for line in p
        .journal
        .snapshot()
        .split(|b| *b == b'\n')
        .filter(|b| !b.is_empty())
    {
        assert!(line.len() + 1 <= ENTITY_BYTES);
    }
}

#[test]
fn two_snapshot_cuts_and_epoch_switch_reconstruct_without_duplicate_or_missing_updates() {
    let mut p = Projection::new("e1".into());
    p.put(
        "message",
        "m",
        json!({"role":"assistant","content":[{"type":"text","text":"a"}],"final":false}),
        true,
    );
    let mut first = p.journal.open(None);
    let mut a = ItemView::new();
    drain(&mut first, &mut p, &mut a);
    let mut second = p.journal.open(None);
    let mut b = ItemView::new();
    p.append(
        Change::new("message", "m", json!({})),
        "/content/0/text".into(),
        "b".into(),
    );
    drain(&mut second, &mut p, &mut b);
    drain(&mut first, &mut p, &mut a);
    assert_eq!(a.digest(), b.digest());
    p.reset("e2");
    p.put("state", "current", json!({"state":"unknown"}), true);
    drain(&mut first, &mut p, &mut a);
    drain(&mut second, &mut p, &mut b);
    assert_eq!(a.epoch(), Some("e2"));
    assert_eq!(a.digest(), b.digest());
    assert_eq!(a.snapshots, 2);
    assert!(a.entity("message", "m").is_none());
}

#[test]
fn snapshot_coverage_is_truthfully_tail_not_complete_history() {
    let p = Projection::new("e".into());
    let bytes = p.journal.snapshot();
    let first = bytes.split(|b| *b == b'\n').next().unwrap();
    let first: Value = serde_json::from_slice(first).unwrap();
    assert_eq!(
        first["coverage"], "tail",
        "C3 must expose truthful coverage for an adapter that prunes native history"
    );
}

#[test]
fn post_cut_overflow_gaps_before_emitting_more_snapshot_pieces() {
    let mut journal = ItemJournal::new(
        "e",
        JournalConfig {
            retain_bytes: 4096,
            snapshot_buffer_bytes: 4096,
            ..Default::default()
        },
    );
    for n in 0..8 {
        journal
            .put(
                "message",
                &format!("m{n}"),
                json!({"text":"x".repeat(2048)}),
            )
            .unwrap();
    }
    let mut cursor = journal.open(None);
    assert!(matches!(cursor.next(&mut journal, 1024), Next::Data(_)));
    for n in 0..20 {
        journal
            .put("state", "current", json!({"n":n,"text":"y".repeat(2048)}))
            .unwrap();
    }
    let next = cursor.next(&mut journal, 1024);
    assert!(
        matches!(next, Next::Gap("retention")),
        "overflowed cut must stop before snapshot end, not send more pieces"
    );
}

#[test]
fn snapshot_lease_survives_the_final_piece_until_send_completes() {
    let observation = Observation::new(1, "host".into());
    let (mut cursor, mut lease, charge) = {
        let mut p = observation.slots[0].projection.lock().unwrap();
        let charge = p.snapshot_charge();
        let lease = observation.snapshot_permit(&p).unwrap();
        (p.journal.open(None), Some(lease), charge)
    };
    let (next, pending) = observation.advance(0, &mut cursor, &mut lease).unwrap();
    assert!(matches!(next, Next::Data(_)));
    assert!(!pending, "empty snapshot begin/end is the final piece");
    assert!(
        lease.is_some(),
        "advance must not release a piece before send"
    );
    assert_eq!(
        observation.snapshots.available_permits(),
        SNAPSHOT_BYTES - charge
    );
    drop(lease.take()); // the caller's successful final-piece send
    assert_eq!(observation.snapshots.available_permits(), SNAPSHOT_BYTES);
}

#[test]
fn epoch_restart_funds_a_larger_cut_even_while_the_old_snapshot_is_pending() {
    let observation = Observation::new(1, "host".into());
    let (mut cursor, mut lease, old_charge) = {
        let mut p = observation.slots[0].projection.lock().unwrap();
        for n in 0..40 {
            p.journal
                .put(
                    "message",
                    &format!("old{n}"),
                    json!({"text":"x".repeat(2048)}),
                )
                .unwrap();
        }
        let charge = p.snapshot_charge();
        let lease = observation.snapshot_permit(&p).unwrap();
        (p.journal.open(None), Some(lease), charge)
    };
    assert!(observation.advance(0, &mut cursor, &mut lease).unwrap().1);
    let new_charge = {
        let mut p = observation.slots[0].projection.lock().unwrap();
        p.reset("new");
        for n in 0..200 {
            p.journal
                .put(
                    "message",
                    &format!("new{n}"),
                    json!({"text":"y".repeat(2048)}),
                )
                .unwrap();
        }
        p.snapshot_charge()
    };
    assert!(new_charge > old_charge);
    let (next, pending) = observation.advance(0, &mut cursor, &mut lease).unwrap();
    let Next::Data(data) = next else {
        panic!("replacement snapshot")
    };
    let begin: Value = serde_json::from_slice(data.split(|b| *b == b'\n').next().unwrap()).unwrap();
    assert_eq!(begin["epoch"], "new");
    assert!(pending);
    assert_eq!(
        observation.snapshots.available_permits(),
        SNAPSHOT_BYTES - new_charge
    );
    drop(cursor);
    drop(lease);
    assert_eq!(observation.snapshots.available_permits(), SNAPSHOT_BYTES);
}

#[test]
fn an_unfunded_epoch_restart_preserves_the_old_cut_until_the_viewer_closes() {
    let observation = Observation::new(1, "host".into());
    let (mut cursor, mut lease) = {
        let mut p = observation.slots[0].projection.lock().unwrap();
        let lease = observation.snapshot_permit(&p).unwrap();
        (p.journal.open(None), Some(lease))
    };
    let old_epoch = cursor.epoch().to_string();
    let blocker = observation
        .snapshots
        .clone()
        .try_acquire_many_owned(observation.snapshots.available_permits() as u32)
        .unwrap();
    observation.slots[0].projection.lock().unwrap().reset("new");
    assert_eq!(
        observation
            .advance(0, &mut cursor, &mut lease)
            .unwrap_err()
            .kind,
        "overloaded"
    );
    assert_eq!(cursor.epoch(), old_epoch);
    assert!(cursor.snapshot_pending() && lease.is_some());
    drop(cursor);
    drop(lease);
    drop(blocker);
    assert_eq!(observation.snapshots.available_permits(), SNAPSHOT_BYTES);
}
