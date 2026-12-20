//! Shape checks for optional, presentation-only panel enhancements. No execution or client policy.
use crate::rpc::RpcError;
use serde_json::Value;

fn identifier(v: &Value) -> bool {
    v.as_str().is_some_and(|s| !s.is_empty() && s.len() <= 128)
}
fn name(s: &str) -> bool {
    !s.is_empty() && s.len() <= 128
}
fn doc(v: &Value) -> bool {
    v.as_str()
        .is_some_and(|s| s.starts_with("doc/") && s.len() > 4 && s.len() <= 512)
}
fn invalid() -> RpcError {
    RpcError::invalid("malformed optional panel adaptive/presentation declaration")
}
fn bounded_strings(v: &Value) -> bool {
    v.as_array().is_some_and(|a| {
        !a.is_empty()
            && a.len() <= 32
            && a.iter().all(identifier)
            && a.iter().enumerate().all(|(i, x)| !a[..i].contains(x))
    })
}
fn safety(row: &Value) -> bool {
    row["essential"] == true
        || matches!(row["style"].as_str(), Some("warn" | "error"))
        || row["type"] == "composer"
}
fn interactive(row: &Value) -> bool {
    safety(row)
        || [
            "command",
            "input",
            "options",
            "pick",
            "actions",
            "menu",
            "column_actions",
            "on_toggle",
            "title_actions",
        ]
        .iter()
        .any(|key| row.get(*key).is_some())
        || matches!(row["type"].as_str(), Some("toggle" | "select"))
        || ["children", "chips", "items", "toolbar", "pages"]
            .iter()
            .any(|key| {
                row[*key]
                    .as_array()
                    .is_some_and(|a| a.iter().any(interactive))
            })
        || row.get("detail_panel").is_some_and(interactive)
        || row.get("fallback").is_some_and(|v| {
            if let Some(rows) = v.as_array() {
                rows.iter().any(interactive)
            } else {
                interactive(v)
            }
        })
}
fn variant(v: &Value, row: &Value) -> bool {
    if v == "omit" {
        return !interactive(row);
    }
    if safety(row) {
        return false;
    }
    v.as_object().is_some_and(|o| {
        o.contains_key("text")
            && o.keys()
                .all(|s| matches!(s.as_str(), "text" | "description" | "fold"))
            && o["text"].as_str().is_some_and(|s| s.len() <= 8192)
            && o.get("description")
                .is_none_or(|v| v.as_str().is_some_and(|s| s.len() <= 8192))
            && o.get("fold")
                .is_none_or(|v| v.as_u64().is_some_and(|n| (1..=65535).contains(&n)))
    })
}
fn declaration(p: &Value) -> bool {
    if !p.is_object() || !identifier(&p["profile"]) || p.get("settings").is_some_and(|v| !doc(v)) {
        return false;
    }
    let Some(axes) = p["axes"]
        .as_object()
        .filter(|a| !a.is_empty() && a.len() <= 32)
    else {
        return false;
    };
    let Some(defaults) = p["defaults"].as_object() else {
        return false;
    };
    defaults.len() == axes.len()
        && axes.iter().all(|(axis, values)| {
            name(axis)
                && bounded_strings(values)
                && defaults
                    .get(axis)
                    .is_some_and(|v| values.as_array().unwrap().contains(v))
        })
}

fn row(row: &Value) -> Result<(), RpcError> {
    if row.get("essential").is_some_and(|v| !v.is_boolean())
        || row.get("group").is_some_and(|v| !identifier(v))
    {
        return Err(invalid());
    }
    if row.get("compact").is_some_and(|v| !variant(v, row)) {
        return Err(invalid());
    }
    if let Some(p) = row.get("presentation") {
        let valid = p
            .as_object()
            .is_some_and(|o| o.keys().all(|s| matches!(s.as_str(), "when" | "otherwise")))
            && p["when"].as_object().is_some_and(|o| {
                !o.is_empty()
                    && o.len() <= 32
                    && o.iter()
                        .all(|(axis, values)| name(axis) && bounded_strings(values))
            })
            && p.get("otherwise").is_none_or(|v| variant(v, row));
        if !valid {
            return Err(invalid());
        }
    }
    if let Some(children) = row.get("children").and_then(Value::as_array) {
        for child in children {
            self::row(child)?;
        }
    }
    if let Some(detail) = row.get("detail_panel") {
        validate(detail)?;
    }
    Ok(())
}

/// Validates only new enhancement fields; ordinary panel/unknown metadata retains its existing contract.
/// Called before both persisted declaration adoption and ephemeral publication admission.
pub(crate) fn validate(panel: &Value) -> Result<(), RpcError> {
    if let Some(a) = panel.get("adaptive") {
        if !a.is_object() {
            return Err(invalid());
        }
        for key in ["below_rows", "below_cols", "tail_rows"] {
            if a.get(key)
                .is_some_and(|v| !v.as_u64().is_some_and(|n| (1..=65535).contains(&n)))
            {
                return Err(invalid());
            }
        }
        if a.get("tail_group").is_some_and(|v| !identifier(v))
            || a.get("tail_rows").is_some() != a.get("tail_group").is_some()
        {
            return Err(invalid());
        }
    }
    if panel.get("presentation").is_some_and(|p| !declaration(p)) {
        return Err(invalid());
    }
    for key in ["items", "toolbar"] {
        if let Some(items) = panel.get(key).and_then(Value::as_array) {
            for item in items {
                row(item)?;
            }
        }
    }
    if let Some(pages) = panel.get("pages").and_then(Value::as_array) {
        for page in pages {
            validate(page)?;
        }
    }
    if let Some(fallback) = panel.get("fallback").filter(|v| v.is_object()) {
        validate(fallback)?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn optional_hints_are_bounded_and_never_change_actions() {
        let f: Value =
            serde_json::from_str(include_str!("../tests/fixtures/client/stack.json")).unwrap();
        assert!(validate(&f["presentation"]["panel"]).is_ok());
        for source in f["omission_rejections"].as_array().unwrap() {
            for field in ["compact", "presentation"] {
                let mut row = source.clone();
                row[field] = if field == "compact" {
                    json!("omit")
                } else {
                    json!({"when":{"tools":["show"]},"otherwise":"omit"})
                };
                assert!(
                    validate(&json!({"items":[row]})).is_err(),
                    "unsafe {field} omission: {source}"
                );
            }
        }
        for bad in [
            json!({"adaptive":{"below_rows":0}}),
            json!({"adaptive":{"tail_rows":10}}),
            json!({"items":[{"text":"safe","compact":{"text":"new","command":"other"}}]}),
            json!({"items":[{"text":"warning","essential":true,"compact":"omit"}]}),
            json!({"items":[{"text":"send","type":"composer","compact":"omit"}]}),
            json!({"items":[{"text":"parent","compact":"omit","children":[{"text":"warning","style":"warn"}]}]}),
            json!({"items":[{"text":"send","presentation":{"when":{"tools":["show"]},"otherwise":"omit"},"command":"send"}]}),
        ] {
            assert!(validate(&bad).is_err(), "{bad}");
        }
    }
}
