//! Command declarations, optional execution hints and opt-in discovery; no argument semantics or policy.
use std::sync::Arc;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use crate::{core::{CommandDefinition,CommandInfo,Shared}, extension_names::Index, limits, rpc::RpcError};

pub const SCHEMA_BYTES: usize = 8 * 1024;
pub const EXAMPLES_BYTES: usize = 8 * 1024;
pub const OWNER_METADATA_BYTES: usize = 64 * 1024;
pub const PAGE_BYTES: usize = 32 * 1024;
const METADATA_DEPTH: usize = 16;
pub const INTERACTION_ABILITY: &str = "ability/vqro.command-interaction@1";

/// An optional handler-authored hint, never an invocation admission check.
#[derive(Default, Deserialize, Serialize)]
pub struct Execution {
    #[serde(default)]
    pub script: bool,
}

#[derive(Clone, Copy, Default, PartialEq, Eq, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Interaction {
    #[default]
    Interactive,
    Script,
}

/// A source-local chooser refusal budget, not a larger transport envelope or admission gate.
/// Keep small original results intact; oversized/deep evidence must not erase known uncertainty.
pub fn script_popup_error(result: Value) -> RpcError {
    let result_bytes = limits::encoded_bytes(&result);
    let mut summary = json!({"popup_requested":true,"encoded_bytes":result_bytes});
    for key in ["delivery", "outcome", "state"] {
        if let Some(value) = result[key].as_str().filter(|value|value.len()<=256) {
            summary[key] = json!(value);
        }
    }
    let mut error = crate::provider::indeterminate("handler returned a popup in script interaction; effects unknown");
    let data = error.data.as_mut().unwrap();
    data["kind"] = json!("unsupported");
    data["result"] = result;
    data["next"] = json!({"text":"inspect the original delivery; do not resend."});
    // The 32 KiB error fits both the core recovery and the smaller provider envelope,
    // leaving the ordinary request-id/envelope allowance untouched. Depth grows when a
    // success becomes error.data.result, so check the wrapped shape too.
    if limits::encoded_bytes(&error)>PAGE_BYTES || !limits::serialized_depth_within(&error,limits::MESSAGE_DEPTH-1) {
        let data = error.data.as_mut().unwrap();
        data.as_object_mut().unwrap().remove("result");
        data["incomplete"] = json!(true);
        data["result_summary"] = summary;
    }
    debug_assert!(limits::encoded_bytes(&error)<=PAGE_BYTES);
    error
}

#[cfg(test)]
mod popup_tests {
    use super::*;

    #[test]
    fn popup_refusal_preserves_small_results_and_bounds_oversized_or_deep_evidence() {
        let original = json!({"delivery":"original","client":{"popup":{"view":"chooser"}}});
        let error = script_popup_error(original.clone());
        assert_eq!(error.data.as_ref().unwrap()["result"],original);
        assert!(error.data.as_ref().unwrap().get("incomplete").is_none());
        for evidence in [json!("\0".repeat(PAGE_BYTES)),
            (0..limits::MESSAGE_DEPTH-2).fold(json!(0),|value,_|json!([value]))] {
            let result = json!({"delivery":"original","outcome":"observed","padding":evidence,
                "client":{"popup":{"view":"chooser"}}});
            let error = script_popup_error(result);
            let data = error.data.as_ref().unwrap();
            assert_eq!(error.kind(),"unsupported");
            assert_eq!(data["outcome"],"indeterminate");
            assert_eq!(data["incomplete"],true);
            assert!(data.get("result").is_none());
            assert_eq!(data["result_summary"]["delivery"],"original");
            assert_eq!(data["next"]["text"],"inspect the original delivery; do not resend.");
            assert!(limits::encoded_bytes(&error)<=PAGE_BYTES);
            assert!(limits::serialized_depth_within(&error,limits::MESSAGE_DEPTH-1));
        }
    }
}

/// Opaque documentation. Core bounds representation, but interprets no schema keywords.
#[derive(Default, Deserialize, Serialize)]
pub struct Metadata {
    #[serde(skip_serializing_if="Option::is_none")]
    pub execution: Option<Execution>,
    #[serde(skip_serializing_if="Option::is_none")]
    pub description: Option<String>,
    #[serde(skip_serializing_if="Option::is_none")]
    pub careful: Option<String>,
    #[serde(skip_serializing_if="Option::is_none")]
    pub args_schema: Option<Value>,
    #[serde(skip_serializing_if="Option::is_none")]
    pub examples: Option<Value>,
}
impl Metadata {
    pub fn validate(&self, name: &str) -> Result<(), RpcError> {
        let invalid = |why: &str| RpcError::invalid(format!("command {name}: {why}"));
        let oversized = |why: &str| RpcError::new("too_large", format!("command {name}: {why}; registration not applied"));
        if self.description.as_ref().is_some_and(|v|v.len()>2048) {
            return Err(oversized("description exceeds 2048 UTF-8 bytes"));
        }
        if self.careful.as_ref().is_some_and(|value|value.len()>512) {
            return Err(oversized("careful exceeds 512 UTF-8 bytes"));
        }
        if let Some(schema) = &self.args_schema {
            if !schema.is_object() { return Err(invalid("args_schema must be a JSON Schema object")); }
            if limits::encoded_bytes(schema)>SCHEMA_BYTES { return Err(oversized("args_schema exceeds 8 KiB encoded JSON")); }
            if limits::json_depth(schema,METADATA_DEPTH).is_err() { return Err(oversized("args_schema exceeds 16 containers of nesting")); }
        }
        if let Some(examples) = &self.examples {
            let rows = examples.as_array().ok_or_else(||invalid("examples must be an array of {args: object, description?: string}"))?;
            if rows.len()>8 || limits::encoded_bytes(examples)>EXAMPLES_BYTES { return Err(oversized("examples exceed 8 entries or 8 KiB encoded JSON")); }
            if limits::json_depth(examples,METADATA_DEPTH).is_err() { return Err(oversized("examples exceed 16 containers of nesting")); }
            for row in rows {
                if !row.is_object() || !row.get("args").is_some_and(Value::is_object) { return Err(invalid("each example needs an args object")); }
                if let Some(description) = row.get("description") {
                    let description = description.as_str().ok_or_else(||invalid("example description must be a string"))?;
                    if description.len()>256 { return Err(oversized("example description exceeds 256 UTF-8 bytes")); }
                }
            }
        }
        Ok(())
    }
    /// Separate retained charge; absent metadata keeps legacy budget arithmetic identical.
    pub fn bytes(&self) -> usize {
        if self.description.is_none() && self.careful.is_none() && self.args_schema.is_none() && self.examples.is_none() && self.execution.is_none() { 0 }
        else { limits::encoded_bytes(self) }
    }
    pub fn add_to(&self, row: &mut Value) {
        if let Some(description) = &self.description { row["description"] = json!(description); }
        if let Some(careful) = &self.careful { row["careful"] = json!(careful); }
        if let Some(schema) = &self.args_schema { row["args_schema"] = schema.clone(); }
        if let Some(examples) = &self.examples { row["examples"] = examples.clone(); }
    }
}

pub(crate) struct CapturedCommand {
    pub definition: Arc<CommandDefinition>,
    pub available: bool,
}
impl std::ops::Deref for CapturedCommand {
    type Target = CommandDefinition;
    fn deref(&self) -> &Self::Target { &self.definition }
}
impl CapturedCommand {
    fn to_json(&self) -> Value { self.definition.to_json(self.available) }
}

/// One observation cut: only Arc clones and availability bits cross the global lock.
/// Filtering, JSON construction and encoding receive no Core/Mutex reference.
pub struct Inventory { commands:Vec<CapturedCommand>, names:Arc<Index> }
pub fn capture(core: &Shared) -> Inventory {
    let c = core.lock().unwrap();
    Inventory {commands:c.commands.values().map(CommandInfo::capture).collect(),names:c.extension_names.clone()}
}
impl Inventory {
    pub fn reply(self, query: List) -> Result<Value,RpcError> { query.reply(self.commands,&self.names) }
}

#[derive(Default, Deserialize)]
pub struct List {
    paged: Option<bool>,
    name: Option<String>,
    extension: Option<String>,
    prefix: Option<String>,
    text: Option<String>,
    after: Option<String>,
    limit: Option<usize>,
    summary: Option<bool>,
}
impl List {
    fn reply(self, commands: Vec<CapturedCommand>, names: &Index) -> Result<Value,RpcError> {
        if self.paged != Some(true) {
            if self.name.is_some() || self.extension.is_some() || self.prefix.is_some() || self.text.is_some() || self.after.is_some() || self.limit.is_some() || self.summary.is_some() {
                return Err(RpcError::invalid("command.list filters and pagination require paged:true"));
            }
            return Ok(json!({"commands":commands.iter().map(CapturedCommand::to_json).collect::<Vec<_>>()}));
        }
        let limit = self.limit.unwrap_or(20);
        if !(1..=100).contains(&limit) { return Err(RpcError::invalid("command.list limit must be 1..100")); }
        for (field,value,max) in [("name",&self.name,PAGE_BYTES),("extension",&self.extension,256),("prefix",&self.prefix,256),("text",&self.text,256),("after",&self.after,PAGE_BYTES)] {
            if value.as_ref().is_some_and(|v|v.len()>max) { return Err(RpcError::invalid(format!("command.list {field} exceeds {max} UTF-8 bytes"))); }
        }
        let owner = self.extension.as_deref().map(|name|format!("ext:{}",names.backing(name)));
        let text = self.text.map(|text|text.to_lowercase());
        let matches: Vec<_> = commands.into_iter().filter(|command| {
            self.name.as_ref().is_none_or(|name| &command.name==name)
                && owner.as_ref().is_none_or(|owner| &command.owner==owner)
                && self.prefix.as_ref().is_none_or(|prefix|command.name.starts_with(prefix))
                && text.as_ref().is_none_or(|text| command.name.to_lowercase().contains(text)
                    || command.title.to_lowercase().contains(text)
                    || command.metadata.description.as_ref().is_some_and(|description|description.to_lowercase().contains(text)))
        }).collect();
        let total = matches.len();
        let mut remaining = matches.into_iter().filter(|c|self.after.as_ref().is_none_or(|after|c.name.as_str()>after.as_str())).peekable();
        let mut rows = Vec::new();
        let mut rows_bytes = 0usize;
        let mut next_after = None;
        while rows.len()<limit {
            let Some(command) = remaining.next() else { break; };
            let mut row = command.to_json();
            if self.summary==Some(false) { command.metadata.add_to(&mut row); }
            let row_bytes = limits::encoded_bytes(&row);
            let cursor = remaining.peek().map(|_|command.name.as_str());
            let envelope = limits::encoded_bytes(&json!({"commands":[],"total":total,"next_after":cursor}));
            // Include the real escaped cursor and separators, not raw string lengths.
            let candidate = envelope.saturating_add(rows_bytes).saturating_add(row_bytes).saturating_add(usize::from(!rows.is_empty()));
            if candidate>PAGE_BYTES {
                if rows.is_empty() { return Err(RpcError::new("too_large","command row exceeds the 32 KiB discovery page; use summary:true or narrower filters")); }
                break;
            }
            rows_bytes += row_bytes + usize::from(!rows.is_empty());
            rows.push(row);
            next_after = cursor.map(str::to_owned);
        }
        Ok(json!({"commands":rows,"total":total,"next_after":next_after}))
    }
}
