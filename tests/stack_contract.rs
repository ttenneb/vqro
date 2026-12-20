//! The same JSON fixtures are consumed by client implementations in other languages.
use serde_json::{json, Value};
use vqro::store::{collect_views, first_tabs_mut, Op, Store};

fn fixtures() -> Value { serde_json::from_str(include_str!("fixtures/client/stack.json")).unwrap() }
fn set(key: &str, value: Value, expect: Option<u64>) -> Op { Op::Set { key: key.into(), value, expect } }
fn views() -> Store {
    let mut store = Store::in_memory();
    store.apply("fixture", None, vec![set("view/a", json!({"kind":"panel"}), None), set("view/b", json!({"kind":"panel"}), None)]).unwrap();
    store
}
fn patch(root: &mut Value, path: &[Value], value: Value) {
    if path.is_empty() { *root = value; return; }
    let next = if let Some(key) = path[0].as_str() { &mut root[key] } else { &mut root[path[0].as_u64().unwrap() as usize] };
    patch(next, &path[1..], value);
}

#[test]
fn stack_metadata_validation_is_atomic() {
    let f = fixtures();
    let valid = &f["validation"]["valid"];
    let mut store = views();
    store.apply("fixture", None, vec![set("layout/main", valid.clone(), None)]).unwrap();
    for case in f["validation"]["invalid_patches"].as_array().unwrap() {
        let mut bad = valid.clone();
        patch(&mut bad, case["path"].as_array().unwrap(), case["value"].clone());
        let before = store.entries().clone();
        assert!(store.apply("test", None, vec![set("doc/atomic", json!(true), None), set("layout/main", bad, None)]).is_err(), "accepted {case}");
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
    store.apply("fixture", None, vec![set("layout/main", stack, None)]).unwrap();
    for view in ["a", "b"] {
        assert!(store.apply("test", None, vec![Op::Delete { key: format!("view/{view}"), expect: None }]).is_err());
    }
}

#[test]
fn stack_ids_are_unique_but_views_may_repeat() {
    let mut store = views();
    let stack = fixtures()["validation"]["valid"].clone();
    store.apply("fixture", None, vec![set("layout/main", stack.clone(), None)]).unwrap();
    assert!(store.apply("test", None, vec![set("layout/other", stack.clone(), None)]).is_err());
    let mut other = stack;
    other["id"] = json!("other");
    store.apply("test", None, vec![set("layout/other", other, None)]).unwrap();
}

#[test]
fn stack_is_not_first_tab_group_but_real_nested_group_is() {
    let mut stack = fixtures()["validation"]["valid"].clone();
    let group = first_tabs_mut(&mut stack).unwrap();
    assert_ne!(group["presentation"], "stack");
    assert_eq!(group["tabs"][0]["node"]["view"], "b");
}

#[test]
fn conversion_undo_and_durable_restore_are_exact() {
    let f = fixtures();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("workspace.json");
    let mut store = Store::open(path.clone()).unwrap();
    store.apply("fixture", None, vec![set("view/a", json!({"kind":"panel"}), None), set("view/b", json!({"kind":"panel"}), None), set("layout/main", f["transaction"]["before"].clone(), Some(0))]).unwrap();
    let version = store.entries()["layout/main"].version;
    let conversion = store.apply("test", Some("convert to Stack".into()), vec![set("layout/main", f["transaction"]["after"].clone(), Some(version))]).unwrap();
    assert_eq!(Store::open(path.clone()).unwrap().entries()["layout/main"].value, f["transaction"]["after"]);
    assert!(store.apply("stale", None, vec![set("layout/main", f["transaction"]["before"].clone(), Some(version))]).is_err());
    store.revert("test", conversion.id).unwrap();
    assert_eq!(store.entries()["layout/main"].value, f["transaction"]["before"]);
    assert_eq!(Store::open(path).unwrap().entries()["layout/main"].value, f["transaction"]["before"]);
}
