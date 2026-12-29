//! Display-only uncertainty anchors. No label parsing or invocation data changes.
use serde_json::Value;
use super::panel::{kind, Flat};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Anchor { Column(usize), Badge(usize), Row }

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Target {
    pub row: String,
    pub anchor: Anchor,
    pub text: String,
}

/// One plain display line; malformed/empty values have no hint semantics.
pub fn text(value: &Value) -> Option<String> {
    let value = value.as_str()?;
    let plain: String = value.chars().map(|c| if c.is_control() { ' ' } else { c }).collect();
    let line = plain.split_whitespace().collect::<Vec<_>>().join(" ");
    (!line.is_empty()).then_some(line)
}

pub fn source(item: &Value) -> Option<(Anchor, String)> {
    // Messages retain the producer's literal uncertainty; editors/delimiters are not hint rows.
    if item["_hint_layout_fallback"] == true || matches!(kind(item), "message" | "composer" | "separator") { return None; }
    if let Some(columns) = item["columns"].as_array() {
        for (i, hint) in item["column_hints"].as_array().into_iter().flatten().take(columns.len()).enumerate() {
            if let Some(text) = text(hint) { return Some((Anchor::Column(i), text)); }
        }
    }
    for (i, badge) in item["badges"].as_array().into_iter().flatten().enumerate() {
        if !badge["text"].is_string() { continue; }
        if let Some(text) = text(&badge["hint"]) { return Some((Anchor::Badge(i), text)); }
    }
    text(&item["hint"]).map(|text| (Anchor::Row, text))
}

pub fn target(row: &Flat) -> Option<Target> {
    let (anchor, text) = source(&row.item)?;
    Some(Target { row: row.id.clone(), anchor, text })
}
