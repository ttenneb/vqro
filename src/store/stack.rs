//! Validation of the compatible Stack layout variant. Unknown metadata is retained in the tree.
use super::invalid;
use crate::rpc::RpcError;
use serde_json::Value;
use std::collections::HashSet;

pub(super) fn is_stack(node: &Value) -> bool {
    node["presentation"] == "stack"
}
fn string(value: &Value, max: usize, nonempty: bool) -> bool {
    value
        .as_str()
        .is_some_and(|s| s.len() <= max && (!nonempty || !s.is_empty()))
}
fn rows(value: &Value) -> bool {
    value.as_u64().is_some_and(|n| (1..=65535).contains(&n))
}

pub(super) fn validate(key: &str, node: &Value) -> Result<(), RpcError> {
    let bad = |why| invalid(key, why);
    if node.get("view").is_some() || node.get("split").is_some() || node.get("children").is_some() {
        return Err(bad(
            "Stack cannot have another layout discriminant or child list",
        ));
    }
    if !string(&node["id"], 128, true) || !string(&node["title"], 4096, false) {
        return Err(bad(
            "Stack needs nonempty id (at most 128 bytes) and title (at most 4096 bytes)",
        ));
    }
    let tabs = node["tabs"]
        .as_array()
        .filter(|a| !a.is_empty())
        .ok_or_else(|| bad("Stack needs a nonempty tabs array"))?;
    if node
        .get("active")
        .is_some_and(|a| !a.as_u64().is_some_and(|n| n < tabs.len() as u64))
    {
        return Err(bad("Stack active must index its tabs"));
    }
    if let Some(profiles) = node.get("profiles") {
        if !profiles.as_object().is_some_and(|p| {
            p.len() <= 32
                && p.iter().all(|(name, key)| {
                    !name.is_empty()
                        && name.len() <= 128
                        && key
                            .as_str()
                            .is_some_and(|s| s.len() <= 512 && s.starts_with("doc/") && s.len() > 4)
                })
        }) {
            return Err(bad(
                "Stack profiles must map bounded profile identifiers to doc/ keys",
            ));
        }
    }
    if let Some(resize) = node.get("resize") {
        if !resize.as_object().is_some_and(|o| {
            o.len() == 1
                && o.get("command")
                    .and_then(Value::as_str)
                    .is_some_and(|s| !s.is_empty())
        }) {
            return Err(bad(
                "Stack resize must be exactly {command: nonempty string}",
            ));
        }
    }
    let mut ids = HashSet::new();
    for entry in tabs {
        if !string(&entry["id"], 128, true)
            || !ids.insert(entry["id"].as_str().unwrap())
            || !string(&entry["title"], 4096, false)
        {
            return Err(bad(
                "Stack entries need unique bounded ids and string titles",
            ));
        }
        if entry.get("expanded").is_some_and(|v| !v.is_boolean()) {
            return Err(bad("Stack expanded must be boolean"));
        }
        if entry.get("min_rows").is_some_and(|v| !rows(v)) {
            return Err(bad("Stack min_rows must be 1..65535"));
        }
        if let Some(size) = entry.get("size") {
            if !size.as_u64().is_some_and(|n| (1..=10000).contains(&n))
                && !size
                    .as_object()
                    .is_some_and(|o| o.len() == 1 && o.get("cells").is_some_and(rows))
            {
                return Err(bad(
                    "Stack size must be weight 1..10000 or exact {cells:1..65535}",
                ));
            }
        }
    }
    Ok(())
}

/// Called over the complete resulting index, not just visible/changed trees.
pub(super) fn unique_ids(node: &Value, ids: &mut HashSet<String>) -> bool {
    if is_stack(node) && !ids.insert(node["id"].as_str().unwrap_or_default().to_owned()) {
        return false;
    }
    node["children"]
        .as_array()
        .into_iter()
        .flatten()
        .all(|n| unique_ids(n, ids))
        && node["tabs"]
            .as_array()
            .into_iter()
            .flatten()
            .all(|e| unique_ids(&e["node"], ids))
}
