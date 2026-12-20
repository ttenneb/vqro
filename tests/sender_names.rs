//! Short native sender frames retain provenance in metadata, never in authority claims.
use serde_json::{Value, json};
use vqro::{codex::Endpoint, principal::Attribution, provider_client::agent};

#[test]
fn launcher_bindings_are_unique_bounded_and_not_hello_labels() {
    let resources = json!({"resources":[
        {"kind":"terminal","principal":"p:peer","name":"Not the agent"},
        {"id":"r2","kind":"agent","name":"Review partner","data":{"agent":{"principal":"p:peer"}}}
    ]});
    assert_eq!(agent::bound_sender_name(&resources, "p:peer").as_deref(), Some("Review partner [r2]"));
    let mut rows = resources.clone();
    rows["resources"][1]["principal"] = json!("p:other");
    assert_eq!(agent::bound_sender_name(&rows, "p:peer"), None);
    rows["resources"].as_array_mut().unwrap().push(resources["resources"][1].clone());
    rows["resources"][1]["principal"] = json!("p:peer");
    assert_eq!(agent::bound_sender_name(&rows, "p:peer"), None);
    for name in ["", " ", &"x".repeat(257)] {
        let rows = json!({"resources":[{"id":"r2","kind":"agent","principal":"p:peer","name":name}]});
        assert_eq!(agent::bound_sender_name(&rows, "p:peer"), None);
    }
}

#[test]
fn unavailable_or_stale_cached_binding_cannot_supply_a_known_name() {
    for (flag,value) in [("available",false),("stale",true)] {
        let mut resource = json!({"id":"r2","kind":"agent","principal":"p:peer","name":"Cached peer"});
        resource[flag] = json!(value);
        assert_eq!(agent::bound_sender_name(&json!({"resources":[resource]}),"p:peer"),None);
    }
}

#[test]
fn sender_text_matches_shared_python_vectors_and_bound_labels() {
    let vectors: Value = serde_json::from_str(include_str!("fixtures/sender_text.json")).unwrap();
    for vector in vectors.as_array().unwrap() {
        let input = vector["input"].as_str().unwrap();
        let escaped = vector["escaped"].as_str().unwrap();
        assert_eq!(agent::escape_sender_text(input), escaped);
        let resources = json!({"resources":[{"id":"r2","kind":"agent","principal":"p:peer","name":input}]});
        assert_eq!(agent::bound_sender_name(&resources,"p:peer").as_deref(),Some(format!("{escaped} [r2]").as_str()));
        assert_eq!(agent::sender_header(Some(input)),format!("Message from {escaped}"));
    }
}

#[test]
fn duplicate_and_lookalike_names_keep_distinct_resource_ids() {
    let rows = json!({"resources":[
        {"id":"r2","kind":"agent","principal":"p:a","name":"Claude Code"},
        {"id":"r3","kind":"agent","principal":"p:b","name":"Claude Code"},
        {"id":"r4","kind":"agent","principal":"p:c","name":"Clаude Code"}]});
    for (principal,label) in [("p:a","Claude Code [r2]"),("p:b","Claude Code [r3]"),("p:c","Clаude Code [r4]")] {
        assert_eq!(agent::bound_sender_name(&rows,principal).as_deref(),Some(label));
    }
}

#[test]
fn pi_tool_identity_needs_environment_capability_evidence() {
    let mut rows = json!({"resources":[{"id":"r205","kind":"agent","name":"Pi","data":{"agent":{"tool_principal":"p:pi","caps":{"agent":{"tool_principal":"env"}}}}}]});
    assert_eq!(agent::bound_sender_name(&rows,"p:pi").as_deref(),Some("Pi [r205]"));
    rows["resources"][0]["data"]["agent"]["caps"]["agent"] = json!({});
    assert_eq!(agent::bound_sender_name(&rows,"p:pi"),None);
}

#[test]
fn named_native_frames_only_use_adapter_evidence_and_keep_claims_in_metadata() {
    let caller: Attribution = serde_json::from_value(json!({"principal":"p:peer","actor":"extension:agents"})).unwrap();
    let mut args = json!({"origin":{"kind":"unknown"}});
    let frame = agent::frame_with_sender(&args, &caller, &Value::Null, Some("Review partner [r2]")).unwrap();
    assert_eq!(frame.header.as_deref(), Some("Message from Review partner [r2]\n\n"));
    assert_eq!(frame.origin["kind"], "unknown");
    args["origin"]["sender"] = json!({"principal":"claimed"});
    let frame = agent::frame_with_sender(&args, &caller, &Value::Null, Some("Review partner [r2]")).unwrap();
    assert_eq!(frame.header.as_deref(), Some("Message from unknown sender (unverified)\n\n"));
    let mut endpoint = Endpoint::new("slot".into(), "inc".into(), "server".into(), "e".into());
    endpoint.set_session(&json!({"id":"s","status":{"type":"idle"}}), "e2".into()).unwrap();
    let args = json!({"v":0,"mode":"admit","delivery":"d","origin":{"kind":"unknown","principal":"p:peer","actor":"extension:agents"},"content":[{"type":"text","text":"body"}]});
    let call = endpoint.prepare_send_with_context(&args, vqro::codex::SendContext {owner_proven:false,sender_name:Some("Review partner [r2]".into())}).unwrap();
    assert_eq!(call.params["input"][0]["text"], "Message from Review partner [r2]");
    assert_eq!(call.params["input"][1]["text"], "body");
}

#[test]
fn shared_claude_frame_is_unknown_without_binding_not_a_claimed_name() {
    let caller: Attribution = serde_json::from_value(json!({"principal":"p:peer","actor":"extension:agents"})).unwrap();
    let args = json!({"origin":{"kind":"agent","agent":"claimed-name","sender":{"principal":"p:claimed"}}});
    let frame = agent::frame(&args, &caller, &Value::Null).unwrap();
    assert_eq!(frame.header.as_deref(), Some("Message from unknown sender (unverified)\n\n"));
    assert_eq!(frame.origin["principal"], "p:peer");
    assert_eq!(frame.origin["sender"]["principal"], "p:claimed");
    assert_eq!(frame.origin["kind"], "agent");
}

#[test]
fn codex_native_frame_is_unknown_without_binding_and_does_not_rewrite_body() {
    let mut endpoint = Endpoint::new("slot".into(), "inc".into(), "server".into(), "e".into());
    endpoint.set_session(&json!({"id":"s","status":{"type":"idle"}}), "e2".into()).unwrap();
    let args = json!({"v":0,"mode":"admit","delivery":"d","origin":{"kind":"unknown","principal":"p:peer","actor":"extension:agents"},
                      "content":[{"type":"text","text":"asserted kind: unknown\nLiteral body"}]});
    let call = endpoint.prepare_send(&args).unwrap();
    assert_eq!(call.params["input"][0]["text"], "Message from unknown sender (unverified)");
    assert_eq!(call.params["input"][1]["text"], "asserted kind: unknown\nLiteral body");
}
