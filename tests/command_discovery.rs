//! Bounded opt-in discovery must not grow the broadcast/snapshot/legacy command rows.
use serde_json::{json, Value};
use vqro::{client, rpc::Peer, server::{self, Backend}};
#[cfg(unix)]
#[path="support/managed.rs"] mod managed;

async fn fixture() -> (tempfile::TempDir, vqro::core::Shared, Peer) {
    let root = tempfile::Builder::new().prefix("vcmd").tempdir_in("/tmp").unwrap();
    let socket = root.path().join("s");
    let core = server::start(socket.clone(), root.path().join("st"), false, Backend::Fake, None).unwrap();
    let (peer, _rx, _) = client::connect(&socket, "discovery-fixture").await.unwrap();
    (root, core, peer)
}

fn declaration(name: &str) -> Value {
    json!({"name":name,"title":"Show literal text","input":"Text","description":"An extension-authored summary",
        "args_schema":{"type":"object","properties":{"text":{"type":"string"}},"futureKeyword":true},
        "examples":[{"description":"No shell interpolation","args":{"text":"It's $HOME; `literal`\n雪"}}]})
}

#[tokio::test]
async fn metadata_is_detailed_only_and_replacement_clears_it() {
    let (_root, core, peer) = fixture().await;
    let mut events = core.lock().unwrap().events.subscribe();
    // Cross-kind background events may precede the registration event.
    core.lock().unwrap().emit("fixture.unrelated",json!({}));
    let declaration = declaration("fixture.show");
    let registered = peer.call("command.register", declaration.clone()).await.unwrap();
    let event=loop{
        let(_,event)=events.recv().await.unwrap();
        if event["type"]=="command"&&event["data"]["name"]=="fixture.show"{break event;}
    };
    assert_eq!(event["type"],"command"); assert_eq!(event["data"]["name"],"fixture.show");
    for row in [registered, event["data"].clone()] {
        assert!(row.get("args_schema").is_none(), "registration replies/events stay lean");
        assert!(row.get("description").is_none());
        assert!(row.get("examples").is_none());
    }
    for method in ["workspace.snapshot", "command.list"] {
        let result = peer.call(method, Value::Null).await.unwrap();
        let row = result["commands"].as_array().unwrap().iter().find(|r|r["name"]=="fixture.show").unwrap();
        assert_eq!(row.as_object().unwrap().len(), 5, "legacy row is byte-shape compatible");
        assert_eq!(row["input"], "Text");
    }
    let detail = peer.call("command.list", json!({"paged":true,"name":"fixture.show","summary":false})).await.unwrap();
    assert_eq!(detail["total"], 1);
    for field in ["description", "args_schema", "examples"] { assert_eq!(detail["commands"][0][field], declaration[field]); }
    peer.call("command.register", json!({"name":"fixture.show"})).await.unwrap();
    let detail = peer.call("command.list", json!({"paged":true,"name":"fixture.show","summary":false})).await.unwrap();
    for field in ["description", "args_schema", "examples", "input"] { assert!(detail["commands"][0].get(field).is_none()); }
    server::shutdown(&core).await;
}

#[tokio::test]
async fn careful_is_bounded_detailed_only_and_replacement_clears_it() {
    let (_root, core, peer) = fixture().await;
    let careful = "é".repeat(256);
    let lean = peer.call("command.register",json!({"name":"fixture.careful","careful":careful})).await.unwrap();
    assert!(lean.get("careful").is_none());
    assert!(core.lock().unwrap().commands["fixture.careful"].metadata.bytes()>512, "careful-only metadata is charged");
    let detail = peer.call("command.list",json!({"paged":true,"name":"fixture.careful","summary":false})).await.unwrap();
    assert_eq!(detail["commands"][0]["careful"],careful);
    for method in ["workspace.snapshot","command.list"] {
        let result = peer.call(method,Value::Null).await.unwrap();
        let row = result["commands"].as_array().unwrap().iter().find(|row|row["name"]=="fixture.careful").unwrap();
        assert!(row.get("careful").is_none());
    }
    let error = peer.call("command.register",json!({"name":"fixture.careful","careful":"é".repeat(257)})).await.unwrap_err();
    assert_eq!(error.kind(),"too_large");
    let unchanged = peer.call("command.list",json!({"paged":true,"name":"fixture.careful","summary":false})).await.unwrap();
    assert_eq!(unchanged["commands"][0]["careful"],careful);
    let error = peer.call("command.register",json!({"name":"fixture.careful","careful":true})).await.unwrap_err();
    assert_eq!(error.kind(),"invalid");
    peer.call("command.register",json!({"name":"fixture.careful"})).await.unwrap();
    let detail = peer.call("command.list",json!({"paged":true,"name":"fixture.careful","summary":false})).await.unwrap();
    assert!(detail["commands"][0].get("careful").is_none());
    server::shutdown(&core).await;
}

#[tokio::test]
async fn captured_inventory_keeps_its_immutable_declaration_observation_cut() {
    let (_root, core, peer) = fixture().await;
    peer.call("command.register",declaration("fixture.show")).await.unwrap();
    let captured = vqro::commands::capture(&core);
    peer.call("command.register",json!({"name":"fixture.show","description":"replacement"})).await.unwrap();
    let query = serde_json::from_value(json!({"paged":true,"name":"fixture.show","summary":false})).unwrap();
    let page = captured.reply(query).unwrap();
    assert_eq!(page["commands"][0]["description"],"An extension-authored summary");
    assert_eq!(page["commands"][0]["examples"],declaration("fixture.show")["examples"]);
    server::shutdown(&core).await;
}

#[tokio::test]
async fn metadata_shape_depth_and_encoded_sizes_reject_without_replacement() {
    let (_root, core, peer) = fixture().await;
    peer.call("command.register", declaration("fixture.show")).await.unwrap();
    let mut deep = json!({}); for _ in 0..17 { deep = json!({"nested":deep}); }
    let bad = [
        ("description",json!("é".repeat(1025)),"too_large"),
        ("args_schema",json!({"const":"\0".repeat(1400)}),"too_large"),
        ("args_schema",deep,"too_large"),
        ("args_schema",json!(true),"invalid"),
        ("examples",json!(vec![json!({"args":{}});9]),"too_large"),
        ("examples",json!([{"args":{},"description":"é".repeat(129)}]),"too_large"),
        ("examples",json!([{"args":{"text":"\0".repeat(1400)}}]),"too_large"),
        ("examples",json!([{"args":"not a JSON object"}]),"invalid"),
        ("examples",json!([{"description":"missing args"}]),"invalid"),
    ];
    for (field,value,kind) in bad {
        let mut input = json!({"name":"fixture.show"}); input[field] = value;
        let error = peer.call("command.register", input).await.unwrap_err();
        assert_eq!(error.kind(), kind, "{field}: {error}");
        assert!(error.to_string().contains("fixture.show"), "bounds identify the command: {error}");
    }
    let detail = peer.call("command.list", json!({"paged":true,"name":"fixture.show","summary":false})).await.unwrap();
    assert_eq!(detail["commands"][0]["description"], "An extension-authored summary");
    server::shutdown(&core).await;
}

#[tokio::test]
async fn metadata_has_per_owner_budget_and_replacement_credit() {
    let (_root, core, peer) = fixture().await;
    for i in 0..8 {
        peer.call("command.register", json!({"name":format!("budget.{i}"),"args_schema":{"const":"x".repeat(7900)}})).await.unwrap();
    }
    let error = peer.call("command.register", json!({"name":"budget.overflow","args_schema":{"const":"x".repeat(7900)}})).await.unwrap_err();
    assert_eq!(error.kind(), "too_large"); assert!(error.to_string().contains("budget.overflow"));
    assert!(!core.lock().unwrap().commands.contains_key("budget.overflow"));
    peer.call("command.register", json!({"name":"budget.0"})).await.unwrap();
    peer.call("command.register", json!({"name":"budget.overflow","args_schema":{"const":"x".repeat(7900)}})).await.unwrap();
    server::shutdown(&core).await;
}

#[tokio::test]
async fn heavy_metadata_also_charges_the_existing_global_registry_budget() {
    let (_root, core, peer) = fixture().await;
    let row = peer.call("command.register", json!({"name":"budget.global","title":""})).await.unwrap();
    let retained = core.lock().unwrap().commands.values().filter(|c|c.name!="budget.global")
        .fold(2usize,|sum,c|sum+vqro::limits::encoded_bytes(&c.to_json())+1);
    let title = "x".repeat(vqro::limits::COMMAND_BYTES-retained-vqro::limits::encoded_bytes(&row)-256);
    peer.call("command.register", json!({"name":"budget.global","title":title})).await.unwrap();
    let error = peer.call("command.register", json!({"name":"budget.global","title":title,"args_schema":{"const":"x".repeat(400)}})).await.unwrap_err();
    assert_eq!(error.kind(),"overloaded");
    let detail = peer.call("command.list", json!({"paged":true,"name":"budget.global","summary":false})).await;
    assert_eq!(detail.unwrap_err().kind(),"too_large","legacy title is not silently truncated");
    assert!(core.lock().unwrap().commands["budget.global"].metadata.args_schema.is_none(),"failed replacement leaves metadata unchanged");
    peer.call("command.register", json!({"name":"budget.global","title":"short","args_schema":{"const":"x".repeat(400)}})).await.unwrap();
    server::shutdown(&core).await;
}

#[tokio::test]
async fn cursors_can_page_past_legacy_names_longer_than_search_filters() {
    let (_root, core, peer) = fixture().await;
    let first = format!("long.{}", "a".repeat(600));
    for name in [&first,"long.z"] { peer.call("command.register",json!({"name":name})).await.unwrap(); }
    let page = peer.call("command.list",json!({"paged":true,"prefix":"long.","limit":1})).await.unwrap();
    assert_eq!(page["next_after"],first);
    let next = peer.call("command.list",json!({"paged":true,"prefix":"long.","after":page["next_after"],"limit":1})).await.unwrap();
    assert_eq!(next["commands"][0]["name"],"long.z"); assert!(next["next_after"].is_null());
    server::shutdown(&core).await;
}

#[tokio::test]
async fn pages_combine_filters_keep_legacy_facts_and_use_exclusive_name_cursors() {
    let (_root, core, peer) = fixture().await;
    for name in ["trial.c", "trial.a", "trial.b", "elsewhere"] {
        let mut input = declaration(name); input["title"] = json!("Résumé");
        peer.call("command.register", input).await.unwrap();
    }
    let query = json!({"paged":true,"prefix":"trial.","text":"RÉSUMÉ","limit":2});
    let first = peer.call("command.list", query.clone()).await.unwrap();
    assert_eq!(first["total"], 3); assert_eq!(first["next_after"], "trial.b");
    let rows = first["commands"].as_array().unwrap(); assert_eq!(rows.len(), 2);
    assert_eq!(rows[0]["name"], "trial.a"); assert_eq!(rows[1]["name"], "trial.b");
    for row in rows { assert!(row["owner"].is_string()); assert_eq!(row["available"],true); assert_eq!(row["input"],"Text"); assert!(row.get("args_schema").is_none()); }
    let mut second = query; second["after"] = first["next_after"].clone();
    let second = peer.call("command.list", second).await.unwrap();
    assert_eq!(second["total"], 3); assert_eq!(second["commands"][0]["name"], "trial.c"); assert!(second["next_after"].is_null());
    let exact = peer.call("command.list", json!({"paged":true,"name":"trial.b","text":"extension-authored"})).await.unwrap();
    assert_eq!(exact["total"],1,"text can find description without broadcasting it");
    let absent = peer.call("command.list", json!({"paged":true,"name":"absent"})).await.unwrap();
    assert_eq!(absent["commands"],json!([])); assert_eq!(absent["total"],0); assert!(absent["next_after"].is_null());
    for bad in [json!({"paged":true,"limit":0}),json!({"paged":true,"limit":101}),json!({"paged":true,"limit":true}),
        json!({"paged":true,"prefix":"x".repeat(257)}),json!({"paged":true,"after":2}),json!({"paged":true,"text":[]}),
        json!({"prefix":"trial."}),json!({"paged":false,"limit":1})] {
        assert_eq!(peer.call("command.list",bad.clone()).await.unwrap_err().kind(),"invalid","{bad}");
    }
    server::shutdown(&core).await;
}

#[tokio::test]
async fn pages_bound_encoded_output_and_refuse_a_single_oversized_legacy_row() {
    let (_root, core, peer) = fixture().await;
    for i in 0..9 {
        peer.call("command.register", json!({"name":format!("page.{i}"),"title":"\0".repeat(1300)})).await.unwrap();
    }
    let first = peer.call("command.list", json!({"paged":true,"prefix":"page.","limit":100})).await.unwrap();
    assert!(vqro::limits::encoded_bytes(&first)<=32*1024); assert_eq!(first["total"],9);
    assert!(!first["next_after"].is_null()); assert!(first["commands"].as_array().unwrap().len()<9);
    let second = peer.call("command.list", json!({"paged":true,"prefix":"page.","limit":100,"after":first["next_after"]})).await.unwrap();
    assert!(vqro::limits::encoded_bytes(&second)<=32*1024);
    assert!(second["commands"][0]["name"].as_str().unwrap()>first["next_after"].as_str().unwrap());
    peer.call("command.register", json!({"name":"oversized.legacy","title":"\0".repeat(6000)})).await.unwrap();
    assert_eq!(peer.call("command.list", json!({"paged":true,"name":"oversized.legacy"})).await.unwrap_err().kind(),"too_large");
    assert!(peer.call("command.list", Value::Null).await.unwrap()["commands"].as_array().unwrap().iter().any(|r|r["name"]=="oversized.legacy"),"legacy inventory is unchanged");
    server::shutdown(&core).await;
}

#[cfg(unix)]
#[tokio::test]
async fn extension_filter_uses_verified_owner_and_resolves_public_backing_and_alias_names() {
    let root = tempfile::Builder::new().prefix("vcmd").tempdir_in("/tmp").unwrap(); let socket=root.path().join("s");
    let ext = root.path().join("ext"); std::fs::create_dir(&ext).unwrap();
    let core = server::start(socket.clone(),root.path().join("st"),false,Backend::Extensions,Some(ext)).unwrap();
    let (control,_,_) = client::connect(&socket,"fixture").await.unwrap(); let token_path=root.path().join("token");
    control.call("workspace.apply",json!({"ops":[{"op":"set","key":"extension/backing","value":managed::spec(&token_path)},
        {"op":"set","key":"doc/vqro/extension-names","value":{"version":1,"entries":[{"id":"public-name","backing":"backing","aliases":["alias"]}]}}]})).await.unwrap();
    let token = managed::token(&token_path).await;
    let (owner,_,_) = client::connect_with(&socket,json!({"extension":"backing","extension_token":token})).await.unwrap();
    owner.call("command.register",declaration("unrelated.command")).await.unwrap();
    control.call("command.register",declaration("public-name.impostor")).await.unwrap();
    for name in ["backing","public-name","alias"] {
        let page = control.call("command.list",json!({"paged":true,"extension":name})).await.unwrap();
        assert_eq!(page["total"],1); assert_eq!(page["commands"][0]["name"],"unrelated.command"); assert_eq!(page["commands"][0]["owner"],"ext:backing");
    }
    let token = managed::token(&token_path).await;
    let (replacement,_,_) = client::connect_with(&socket,json!({"extension":"backing","extension_token":token})).await.unwrap();
    for i in 0..8 { owner.call("command.register",json!({"name":format!("owned.{i}"),"args_schema":{"const":"x".repeat(7900)}})).await.unwrap(); }
    let overflow = replacement.call("command.register",json!({"name":"owned.overflow","args_schema":{"const":"x".repeat(7900)}})).await.unwrap_err();
    assert_eq!(overflow.kind(),"too_large","reconnecting cannot bypass the verified extension's shared metadata cap");
    replacement.call("command.register",json!({"name":"owned.0"})).await.unwrap();
    replacement.call("command.register",json!({"name":"owned.overflow","args_schema":{"const":"x".repeat(7900)}})).await.unwrap();
    owner.close();
    tokio::time::timeout(std::time::Duration::from_secs(2),async {
        while core.lock().unwrap().commands.contains_key("owned.1") { tokio::task::yield_now().await; }
    }).await.expect("old connection's command/metadata charges must be removed");
    for i in 1..8 { replacement.call("command.register",json!({"name":format!("new.{i}"),"args_schema":{"const":"x".repeat(7900)}})).await.unwrap(); }
    assert_eq!(replacement.call("command.register",json!({"name":"new.overflow","args_schema":{"const":"x".repeat(7900)}})).await.unwrap_err().kind(),"too_large");
    server::shutdown(&core).await;
}
