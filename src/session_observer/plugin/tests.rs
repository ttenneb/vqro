use super::*;

fn config() -> Value {
    json!({"v":1,"runtime":"codex","binding":{"v":1,"kind":"package","profile":"codex-one",
        "profile_revision":1,"package_id":"vqro.codex","asset_revision":"bytes","selection":"installed"},
        "requested":{"identity_restore":true,"state":true,"inbox":true,"testing":false,"accounts":false,"shared_tasks":false}})
}
fn parse(value: &Value) -> Option<PluginConfig> {
    PluginConfig::parse(&["--plugin-config".into(), value.to_string()], None, false)
}
#[test]
fn exact_local_config_no_qualification_or_authority_inference() {
    let config = parse(&config()).unwrap();
    assert!(config.features.identity && config.features.state);
    assert_eq!(config.config.runtime, super::super::Runtime::Codex);
    assert!(config.config.activation.as_os_str().is_empty());
}
#[test]
fn strict_shapes_duplicate_fields_and_bounds_refuse() {
    for raw in [
        "{}".to_owned(),
        format!("{{\"v\":1,{}", &config().to_string()[1..]),
        "x".repeat(MAX_CONFIG + 1),
    ] {
        assert!(PluginConfig::parse(&["--plugin-config".into(), raw], None, false).is_none());
    }
    for (field, value) in [
        ("profile_revision", json!(0)),
        ("profile_revision", json!(1u64 << 53)),
        ("profile", json!("bad.profile")),
        ("profile", json!("x".repeat(65))),
        ("asset_revision", json!("")),
        ("package_id", json!("vqro.pi")),
    ] {
        let mut input = config();
        input["binding"][field] = value;
        assert!(parse(&input).is_none());
    }
    for field in [
        "identity_restore",
        "state",
        "inbox",
        "testing",
        "accounts",
        "shared_tasks",
    ] {
        let mut input = config();
        input["requested"].as_object_mut().unwrap().remove(field);
        assert!(parse(&input).is_none());
        let mut input = config();
        input["requested"][field] = json!(1);
        assert!(parse(&input).is_none());
    }
}
#[test]
fn installed_selection_is_only_activation_owner_even_for_metadata_restore() {
    let input = config();
    let args = ["--plugin-config".into(), input.to_string()];
    assert!(PluginConfig::parse(&args, None, true).is_none());
    let marker = json!({"v":1,"source":"installed","profile":"codex-one","revision":1,
        "package_id":"vqro.codex","asset_revision":"bytes"})
    .to_string();
    assert!(PluginConfig::parse(&args, Some(OsStr::new(&marker)), true).is_some());
    assert!(
        PluginConfig::parse(
            &args,
            Some(OsStr::new("{\"v\":1,\"source\":\"injected\"}")),
            false
        )
        .is_none()
    );
    let mut input = config();
    input["requested"]["identity_restore"] = json!(false);
    input["requested"]["state"] = json!(false);
    assert!(parse(&input).is_none());
}
#[test]
fn final_cap_after_identity_artifact_is_unknown_not_truncation() {
    let config = parse(&config()).unwrap().config;
    let payload = json!({"event":"start","writer":{"id":"producer","seq":1},"padding":""});
    let base = serde_json::to_vec(&payload).unwrap().len();
    let mut exact = payload;
    exact["padding"] = json!("x".repeat(MAX_PAYLOAD - base));
    let plain = final_payload(
        &config,
        facts::Publication {
            stream: STREAM,
            payload: exact.clone(),
        },
        None,
    )
    .unwrap();
    assert_eq!(serde_json::to_vec(&plain).unwrap().len(), MAX_PAYLOAD);
    let artifact =
        json!({"v":1,"launch":"fresh","bundle_sha256":"a".repeat(64),"private":"not copied"})
            .to_string();
    let bounded = final_payload(
        &config,
        facts::Publication {
            stream: STREAM,
            payload: exact,
        },
        Some(&artifact),
    )
    .unwrap();
    assert_eq!(bounded["event"], "unknown");
    assert_eq!(bounded["source"], "native_payload_too_large");
    assert_eq!(bounded["native_version"], Value::Null);
    assert!(serde_json::to_vec(&bounded).unwrap().len() < MAX_PAYLOAD);
    assert!(!bounded.to_string().contains("not copied"));
}
#[test]
fn state_never_gets_restore_artifacts() {
    let config = parse(&config()).unwrap().config;
    let artifact = json!({"v":1,"launch":"fresh","bundle_sha256":"a".repeat(64)}).to_string();
    let payload = json!({"event":"Stop","writer":{"id":"producer","seq":1}});
    let result = final_payload(
        &config,
        facts::Publication {
            stream: facts::STATE_STREAM,
            payload,
        },
        Some(&artifact),
    )
    .unwrap();
    assert!(result.get("artifacts").is_none());
}
