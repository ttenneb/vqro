//! Generic occurrence-local panel presentation selection. No publisher, renderer or agent-specific rules.
//! Use the ORIGINAL declaration for composer lifetime/identity reconciliation, never this effective display.
use serde_json::Value;
use std::collections::BTreeMap;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Presentation {
    pub compact: bool,
    pub axes: BTreeMap<String, String>,
    pub settings: Option<String>,
}

/// Stack bindings are supplied NEAREST first, in occurrence ancestry order. Records are workspace key -> value.
/// Missing selected records use declaration defaults, not a farther Stack or another occurrence's state.
pub fn resolve(
    panel: &Value,
    bindings: &[Value],
    records: &Value,
    columns: u64,
    rows: u64,
) -> Presentation {
    let p = &panel["presentation"];
    let profile = p["profile"].as_str();
    let settings = profile
        .and_then(|profile| bindings.iter().find_map(|b| b.get(profile)))
        .or_else(|| p.get("settings"))
        .and_then(Value::as_str)
        .map(str::to_owned);
    let values = settings.as_ref().map(|key| &records[key]["values"]);
    let mut axes = BTreeMap::new();
    if let Some(declared) = p["axes"].as_object() {
        for (axis, options) in declared {
            let default = &p["defaults"][axis];
            let value = values
                .and_then(|v| v.get(axis))
                .filter(|v| options.as_array().is_some_and(|a| a.contains(v)))
                .unwrap_or(default);
            if let Some(value) = value.as_str() {
                axes.insert(axis.clone(), value.to_owned());
            }
        }
    }
    let a = &panel["adaptive"];
    let compact = a["below_rows"].as_u64().is_some_and(|n| rows < n)
        || a["below_cols"].as_u64().is_some_and(|n| columns < n);
    Presentation {
        compact,
        axes,
        settings,
    }
}

fn variant(row: &mut Value, hint: &Value) -> bool {
    if hint == "omit" {
        return false;
    }
    if let Some(display) = hint.as_object() {
        for key in ["text", "description", "fold"] {
            if let Some(value) = display.get(key) {
                row[key] = value.clone();
            }
        }
    }
    true
}
fn effective_row(source: &Value, state: &Presentation, axes: &Value) -> Option<Value> {
    let mut row = source.clone();
    if let Some(when) = source["presentation"]["when"].as_object() {
        // A future/unknown condition keeps the ordinary projection rather than hiding content by accident.
        let known = when.iter().all(|(axis, values)| {
            state.axes.contains_key(axis)
                && values.as_array().is_some_and(|values| {
                    values
                        .iter()
                        .all(|v| axes[axis].as_array().is_some_and(|a| a.contains(v)))
                })
        });
        let matched = known
            && when.iter().all(|(axis, values)| {
                values.as_array().is_some_and(|a| {
                    a.iter()
                        .any(|v| v.as_str() == state.axes.get(axis).map(String::as_str))
                })
            });
        if known && !matched && !variant(&mut row, &source["presentation"]["otherwise"]) {
            return None;
        }
    }
    if state.compact && !variant(&mut row, &source["compact"]) {
        return None;
    }
    if let Some(children) = source["children"].as_array() {
        row["children"] = Value::Array(
            children
                .iter()
                .filter_map(|child| effective_row(child, state, axes))
                .collect(),
        );
    }
    Some(row)
}

/// A local display projection, preserving original actions/args/IDs. Never publish it or retire hidden composers.
/// Tail budgets are rendered-LINE fitting and therefore belong to the renderer, not this row selector.
pub fn effective(panel: &Value, state: &Presentation) -> Value {
    fn apply(panel: &Value, state: &Presentation, axes: &Value) -> Value {
        let mut out = panel.clone();
        for key in ["items", "toolbar"] {
            if let Some(items) = panel[key].as_array() {
                out[key] = Value::Array(
                    items
                        .iter()
                        .filter_map(|row| effective_row(row, state, axes))
                        .collect(),
                );
            }
        }
        if let Some(pages) = panel["pages"].as_array() {
            out["pages"] =
                Value::Array(pages.iter().map(|page| apply(page, state, axes)).collect());
        }
        out
    }
    apply(panel, state, &panel["presentation"]["axes"])
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn shared_profiles_sizes_and_source_identity() {
        let fixture: Value =
            serde_json::from_str(include_str!("../../tests/fixtures/client/stack.json")).unwrap();
        let f = &fixture["presentation"];
        for case in f["cases"].as_array().unwrap() {
            let state = resolve(
                &f["panel"],
                case["bindings"].as_array().unwrap(),
                &f["records"],
                case["columns"].as_u64().unwrap(),
                case["rows"].as_u64().unwrap(),
            );
            assert_eq!(json!(state.axes), case["axes"], "{}", case["name"]);
            assert_eq!(json!(state.compact), case["compact"]);
            let projected = effective(&f["panel"], &state);
            let items = projected["items"].as_array().unwrap();
            assert_eq!(
                json!(items.iter().map(|i| &i["id"]).collect::<Vec<_>>()),
                case["ids"],
                "{}",
                case["name"]
            );
            assert_eq!(
                json!(items.iter().map(|i| &i["text"]).collect::<Vec<_>>()),
                case["texts"],
                "{}",
                case["name"]
            );
            assert_eq!(
                items.last().unwrap(),
                f["panel"]["items"].as_array().unwrap().last().unwrap()
            );
        }
        assert_eq!(f["panel"]["items"].as_array().unwrap().len(), 4); // no mutation of shared source
    }
    #[test]
    fn future_axis_conditions_keep_readable_fallback() {
        let f: Value =
            serde_json::from_str(include_str!("../../tests/fixtures/client/stack.json")).unwrap();
        for case in f["future_conditions"].as_array().unwrap() {
            let panel = &case["panel"];
            let state = resolve(panel, &[], &Value::Null, 80, 20);
            assert_eq!(
                effective(panel, &state)["items"][0]["text"],
                case["expected_text"],
                "{}",
                case["name"]
            );
        }
    }
}
