//! View-kind fallback (D29, `research/element-and-view-fallbacks.md`): a view a client can't render (unknown kind,
//! or unmet outer `requires`) is drawn as its `fallback` view instead, keeping the pane's original identity.

use std::collections::{BTreeMap, HashMap};

use serde_json::Value;

use super::panel;

/// Longest fallback chain followed; longer chains and cycles show the labelled placeholder.
pub const MAX_CHAIN: usize = 4;

/// A view's entry with its live content merged over it (what a client renders), or None if it doesn't exist.
pub fn merged(view: &str, entries: &BTreeMap<String, Value>, live: &HashMap<String, Value>) -> Option<Value> {
    let mut v = entries.get(&format!("view/{view}")).cloned()?;
    if let (Some(target), Some(source)) = (v.as_object_mut(), live.get(view).and_then(Value::as_object)) {
        for (k, x) in source { target.insert(k.clone(), x.clone()); }
    }
    Some(v)
}

/// Only the outer fields needed for fallback resolution, never the published body.
/// Live fields override stored fields exactly (including null), as in `merged`.
/// This is disposable metadata, not renderable content or a revision cache.
pub fn resolution_metadata(stored: &Value, live: Option<&Value>) -> Value {
    let live = if stored.is_object() { live.and_then(Value::as_object) } else { None };
    let mut fields = serde_json::Map::new();
    for key in ["kind", "requires", "fallback"] {
        if let Some(value) = live.and_then(|v| v.get(key)).or_else(|| stored.get(key)) {
            fields.insert(key.into(), value.clone());
        }
    }
    Value::Object(fields)
}

/// Whether a client rendering view `kinds` and panel `features` can draw this (merged) view value.
pub fn renders(v: &Value, kinds: &[&str], features: &[&str]) -> bool {
    kinds.contains(&v["kind"].as_str().unwrap_or("")) && panel::missing_for(v, features).is_empty()
}

/// The view to draw for `view` (itself when renderable, else the first renderable view along its `fallback`
/// chain), and every view id visited (a change to any of them changes what is shown). None: nothing renderable,
/// so the client draws its labelled placeholder for the original view.
pub fn shown(view: &str, value: &dyn Fn(&str) -> Option<Value>, can_render: &dyn Fn(&Value) -> bool) -> (Option<String>, Vec<String>) {
    let mut chain: Vec<String> = Vec::new();
    let mut current = view.to_string();
    while chain.len() <= MAX_CHAIN && !chain.contains(&current) {
        chain.push(current.clone());
        let Some(v) = value(&current) else { return (None, chain) };
        if can_render(&v) { return (Some(current), chain); }
        match v["fallback"].as_str() { Some(next) => current = next.to_string(), None => return (None, chain) }
    }
    (None, chain)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn resolution_metadata_matches_full_merge_fields_without_payload() {
        let large:Vec<_>=(0..8000).map(|i|json!({"id":format!("r{i}"),"text":"retained body"})).collect();
        let stored=[json!({"kind":"panel","requires":["items"],"fallback":"f","items":large}),
            json!({"kind":"terminal","resource":"r","notice":{"text":"notice"}}),
            json!({"kind":"unknown","requires":["x.unsupported"],"fallback":"f"}),
            json!({}),Value::Null,json!([]),json!(7)];
        let updates=[None,Some(json!({})),Some(json!({"kind":"panel","requires":["vqro.items"],"fallback":"next","items":[{"text":"live"}]})),
            Some(json!({"kind":null,"requires":null,"fallback":null})),Some(json!({"requires":"not an array","fallback":5})),Some(Value::Null),Some(json!([]))];
        for source in stored {
            for update in &updates {
                let entries=BTreeMap::from([("view/v".into(),source.clone())]);
                let live=update.clone().map(|v|HashMap::from([("v".into(),v)])).unwrap_or_default();
                let full=merged("v",&entries,&live).unwrap();
                let metadata=resolution_metadata(&source,update.as_ref());
                assert!(metadata.as_object().unwrap().keys().all(|k|matches!(k.as_str(),"kind"|"requires"|"fallback")));
                for key in ["kind","requires","fallback"] {assert_eq!(metadata[key],full[key],"field {key}");}
                assert_eq!(renders(&metadata,&["panel","terminal"],panel::SUPPORTED),renders(&full,&["panel","terminal"],panel::SUPPORTED));
                assert!(metadata.get("items").is_none());
                assert_eq!(entries["view/v"],source,"projection cannot alter stored payload");
            }
        }
    }

    #[test]
    fn metadata_preserves_fallback_chain_cycles_limits_and_live_overrides() {
        let mut entries=BTreeMap::from([
            ("view/root".into(),json!({"kind":"unknown","fallback":"p"})),
            ("view/p".into(),json!({"kind":"panel","requires":["vqro.items"],"items":[{"text":"body"}]})),
            ("view/t".into(),json!({"kind":"terminal","resource":"r"})),
            ("view/cycle".into(),json!({"kind":"unknown","fallback":"cycle"})),
            ("view/missing".into(),json!({"kind":"unknown","fallback":"absent"}))]);
        for i in 0..=MAX_CHAIN+1 {entries.insert(format!("view/long{i}"),json!({"kind":"unknown","fallback":format!("long{}",i+1)}));}
        for update in [None,Some(json!({"requires":["x.unsupported"],"fallback":"t"})),Some(json!({"kind":"panel","requires":null,"fallback":null})),Some(json!({"fallback":"cycle"}))] {
            let live=update.map(|v|HashMap::from([("root".into(),v)])).unwrap_or_default();
            let full=|id:&str|merged(id,&entries,&live);
            let small=|id:&str|entries.get(&format!("view/{id}")).map(|v|resolution_metadata(v,live.get(id)));
            let can=|v:&Value|renders(v,&["panel","terminal"],panel::SUPPORTED);
            for root in ["root","p","t","cycle","missing","absent","long0"] {assert_eq!(shown(root,&full,&can),shown(root,&small,&can),"{root}");}
        }
    }

    #[test]
    fn full_merge_still_returns_body_for_content_consumers() {
        let entries=BTreeMap::from([("view/v".into(),json!({"kind":"panel","items":[{"text":"stored"}]}))]);
        let live=HashMap::from([("v".into(),json!({"items":[{"text":"live"}]}))]);
        assert_eq!(merged("v",&entries,&live).unwrap()["items"][0]["text"],"live");
        assert_eq!(entries["view/v"]["items"][0]["text"],"stored");
    }
}
