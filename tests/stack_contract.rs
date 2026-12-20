//! The same JSON fixtures are consumed by client implementations in other languages.
use serde_json::{Value, json};
use vqro::store::{Op, Store, collect_views, first_tabs_mut};

fn fixtures() -> Value {
    serde_json::from_str(include_str!("fixtures/client/stack.json")).unwrap()
}
fn set(key: &str, value: Value, expect: Option<u64>) -> Op {
    Op::Set {
        key: key.into(),
        value,
        expect,
    }
}
fn views() -> Store {
    let mut store = Store::in_memory();
    store
        .apply(
            "fixture",
            None,
            vec![
                set("view/a", json!({"kind":"panel"}), None),
                set("view/b", json!({"kind":"panel"}), None),
            ],
        )
        .unwrap();
    store
}
fn patch(root: &mut Value, path: &[Value], value: Value) {
    if path.is_empty() {
        *root = value;
        return;
    }
    let next = if let Some(key) = path[0].as_str() {
        &mut root[key]
    } else {
        &mut root[path[0].as_u64().unwrap() as usize]
    };
    patch(next, &path[1..], value);
}

#[test]
fn stack_metadata_validation_is_atomic() {
    let f = fixtures();
    let valid = &f["validation"]["valid"];
    let mut store = views();
    store
        .apply(
            "fixture",
            None,
            vec![set("layout/main", valid.clone(), None)],
        )
        .unwrap();
    for case in f["validation"]["invalid_patches"].as_array().unwrap() {
        let mut bad = valid.clone();
        patch(
            &mut bad,
            case["path"].as_array().unwrap(),
            case["value"].clone(),
        );
        let before = store.entries().clone();
        assert!(
            store
                .apply(
                    "test",
                    None,
                    vec![
                        set("doc/atomic", json!(true), None),
                        set("layout/main", bad, None)
                    ]
                )
                .is_err(),
            "accepted {case}"
        );
        assert_eq!(store.entries(), &before);
    }
}

#[test]
fn stack_references_include_inactive_collapsed_and_nested() {
    let mut store = views();
    let stack = fixtures()["validation"]["valid"].clone();
    let mut refs = Vec::new();
    collect_views(&stack, &mut refs);
    assert_eq!(refs, ["a", "b"]);
    store
        .apply("fixture", None, vec![set("layout/main", stack, None)])
        .unwrap();
    for view in ["a", "b"] {
        assert!(
            store
                .apply(
                    "test",
                    None,
                    vec![Op::Delete {
                        key: format!("view/{view}"),
                        expect: None
                    }]
                )
                .is_err()
        );
    }
}

#[test]
fn stack_ids_are_unique_but_views_may_repeat() {
    let mut store = views();
    let stack = fixtures()["validation"]["valid"].clone();
    store
        .apply(
            "fixture",
            None,
            vec![set("layout/main", stack.clone(), None)],
        )
        .unwrap();
    assert!(
        store
            .apply("test", None, vec![set("layout/other", stack.clone(), None)])
            .is_err()
    );
    let mut other = stack;
    other["id"] = json!("other");
    store
        .apply("test", None, vec![set("layout/other", other, None)])
        .unwrap();
}

#[test]
fn stack_is_not_first_tab_group_but_real_nested_group_is() {
    let mut stack = fixtures()["validation"]["valid"].clone();
    let group = first_tabs_mut(&mut stack).unwrap();
    assert_ne!(group["presentation"], "stack");
    assert_eq!(group["tabs"][0]["node"]["view"], "b");
}

#[test]
fn persisted_adaptive_declarations_use_the_same_shape_gate() {
    let mut store = views();
    let mut panel = fixtures()["presentation"]["panel"].clone();
    panel["kind"] = json!("panel");
    store
        .apply("test", None, vec![set("view/a", panel.clone(), None)])
        .unwrap();
    panel["items"][0]["compact"] = json!({"text":"bad", "args":{"target":"different"}});
    let before = store.entries().clone();
    assert!(
        store
            .apply("test", None, vec![set("view/a", panel, None)])
            .is_err()
    );
    assert_eq!(store.entries(), &before);
}

#[test]
fn every_interactive_surface_blocks_persisted_omission() {
    let mut store = views();
    let before = store.entries().clone();
    for source in fixtures()["omission_rejections"].as_array().unwrap() {
        for field in ["compact", "presentation"] {
            let mut row = source.clone();
            row[field] = if field == "compact" {
                json!("omit")
            } else {
                json!({"when":{"tools":["show"]},"otherwise":"omit"})
            };
            assert!(
                store
                    .apply(
                        "test",
                        None,
                        vec![set("view/a", json!({"kind":"panel","items":[row]}), None)]
                    )
                    .is_err(),
                "{field}: {source}"
            );
            assert_eq!(store.entries(), &before);
        }
    }
}

#[test]
fn stack_bounds_and_unknown_fallback_are_explicit() {
    let mut store = views();
    let valid = fixtures()["validation"]["valid"].clone();
    for (path, value) in [
        (vec![json!("id")], json!("a".repeat(129))),
        (
            vec![json!("tabs"), json!(0), json!("title")],
            json!("a".repeat(4097)),
        ),
        (
            vec![json!("tabs"), json!(0), json!("size")],
            json!({"cells":65536}),
        ),
        (vec![json!("tabs"), json!(0), json!("size")], json!(1.5)),
        (
            vec![json!("tabs"), json!(0), json!("min_rows")],
            json!(true),
        ),
        (
            vec![json!("resize")],
            json!({"command":"resize", "extra":true}),
        ),
    ] {
        let mut bad = valid.clone();
        patch(&mut bad, &path, value);
        assert!(
            store
                .apply("test", None, vec![set("layout/main", bad, None)])
                .is_err()
        );
    }
    let mut legacy = valid;
    legacy["presentation"] = json!("future-unknown");
    legacy["id"] = json!(null); // unknown presentation is ordinary tabs, not a guessed Stack.
    store
        .apply("test", None, vec![set("layout/main", legacy.clone(), None)])
        .unwrap();
    assert!(first_tabs_mut(&mut legacy).is_some());
}

#[test]
fn multi_layout_stack_move_and_undo_preserve_unknown_metadata() {
    let mut store = views();
    let stack = fixtures()["validation"]["valid"].clone();
    store
        .apply(
            "fixture",
            None,
            vec![
                set("layout/source", stack.clone(), None),
                set("layout/destination", json!({"view":"b"}), None),
            ],
        )
        .unwrap();
    let source_version = store.entries()["layout/source"].version;
    let dest_version = store.entries()["layout/destination"].version;
    let movement = store
        .apply(
            "test",
            None,
            vec![
                set("layout/source", json!({"view":"a"}), Some(source_version)),
                set("layout/destination", stack.clone(), Some(dest_version)),
            ],
        )
        .unwrap();
    assert_eq!(store.entries()["layout/destination"].value, stack);
    store.revert("test", movement.id).unwrap();
    assert_eq!(store.entries()["layout/source"].value, stack);
    assert_eq!(
        store.entries()["layout/destination"].value,
        json!({"view":"b"})
    );
}

#[tokio::test]
async fn invalid_adaptive_live_content_is_not_admitted_or_broadcast() {
    use vqro::{
        client,
        server::{self, Backend},
    };
    let root = tempfile::Builder::new()
        .prefix("stack")
        .tempdir_in("/tmp")
        .unwrap();
    let socket = root.path().join("s");
    let core = server::start(
        socket.clone(),
        root.path().join("st"),
        false,
        Backend::Extensions,
        None,
    )
    .unwrap();
    let (connection, _notifications, _) = client::connect(&socket, "stack-test").await.unwrap();
    let content = fixtures()["presentation"]["panel"].clone();
    connection
        .call("view.publish", json!({"view":"test", "content":content}))
        .await
        .unwrap();
    let (bytes, seq) = {
        let state = core.lock().unwrap();
        (state.live_bytes, state.seq)
    };
    for source in fixtures()["omission_rejections"].as_array().unwrap() {
        for field in ["compact", "presentation"] {
            let mut row = source.clone();
            row[field] = if field == "compact" {
                json!("omit")
            } else {
                json!({"when":{"tools":["show"]},"otherwise":"omit"})
            };
            assert_eq!(
                connection
                    .call(
                        "view.publish",
                        json!({"view":"test", "content":{"items":[row]}})
                    )
                    .await
                    .unwrap_err()
                    .kind(),
                "invalid",
                "{field}: {source}"
            );
            let state = core.lock().unwrap();
            assert_eq!(state.live_bytes, bytes);
            assert_eq!(state.seq, seq);
            assert_eq!(state.live["test"].0.as_ref(), &content);
        }
    }
    let invalid =
        json!({"items":[{"id":"send", "type":"composer", "text":"Target", "compact":"omit"}]});
    assert_eq!(
        connection
            .call("view.publish", json!({"view":"test", "content":invalid}))
            .await
            .unwrap_err()
            .kind(),
        "invalid"
    );
    {
        let state = core.lock().unwrap();
        assert_eq!(state.live_bytes, bytes);
        assert_eq!(state.live["test"].0.as_ref(), &content);
    }
    connection.close();
    server::shutdown(&core).await;
}

#[test]
fn conversion_undo_and_durable_restore_are_exact() {
    let f = fixtures();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("workspace.json");
    let mut store = Store::open(path.clone()).unwrap();
    store
        .apply(
            "fixture",
            None,
            vec![
                set("view/a", json!({"kind":"panel"}), None),
                set("view/b", json!({"kind":"panel"}), None),
                set("layout/main", f["transaction"]["before"].clone(), Some(0)),
            ],
        )
        .unwrap();
    let version = store.entries()["layout/main"].version;
    let conversion = store
        .apply(
            "test",
            Some("convert to Stack".into()),
            vec![set(
                "layout/main",
                f["transaction"]["after"].clone(),
                Some(version),
            )],
        )
        .unwrap();
    assert_eq!(
        Store::open(path.clone()).unwrap().entries()["layout/main"].value,
        f["transaction"]["after"]
    );
    assert!(
        store
            .apply(
                "stale",
                None,
                vec![set(
                    "layout/main",
                    f["transaction"]["before"].clone(),
                    Some(version)
                )]
            )
            .is_err()
    );
    store.revert("test", conversion.id).unwrap();
    assert_eq!(
        store.entries()["layout/main"].value,
        f["transaction"]["before"]
    );
    assert_eq!(
        Store::open(path).unwrap().entries()["layout/main"].value,
        f["transaction"]["before"]
    );
}
