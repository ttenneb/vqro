//! Paint-context identity, not publication identity. Native fences/arguments remain publisher-owned.
use serde_json::{Map, Value};
use std::collections::HashMap;
use std::sync::{
    atomic::{AtomicU64, Ordering},
    Arc,
};

pub(super) enum SizeQualification {
    Pending {
        size: (u16, u16),
        stream: u64,
        request: u64,
        dispatched: bool,
        painted: bool,
    },
    Refused(String),
}

/// Disposable models only; never draft/uncertain-send ownership. Cost is counted once on insert.
pub(super) struct Cache<T> {
    values: HashMap<String, T>,
    costs: HashMap<String, usize>,
    bytes: usize,
    max: usize,
}
impl<T> Cache<T> {
    pub fn new(max: usize) -> Self {
        Self {
            values: HashMap::new(),
            costs: HashMap::new(),
            bytes: 0,
            max,
        }
    }
    pub fn clear(&mut self) {
        self.values.clear();
        self.costs.clear();
        self.bytes = 0;
    }
    pub fn remove(&mut self, key: &str) -> Option<T> {
        self.bytes = self
            .bytes
            .saturating_sub(self.costs.remove(key).unwrap_or(0));
        self.values.remove(key)
    }
    pub fn insert(&mut self, key: String, value: T, cost: usize) {
        if cost > 8 * 1024 * 1024 {
            return;
        }
        if let Some(old) = self.costs.remove(&key) {
            self.bytes = self.bytes.saturating_sub(old);
            self.values.remove(&key);
        }
        if self.values.len() >= self.max || self.bytes + cost > 8 * 1024 * 1024 {
            self.clear();
        }
        self.bytes += cost;
        self.costs.insert(key.clone(), cost);
        self.values.insert(key, value);
    }
    pub fn retain(&mut self, mut keep: impl FnMut(&String, &mut T) -> bool) {
        let costs = &mut self.costs;
        let bytes = &mut self.bytes;
        self.values.retain(|key, value| {
            if keep(key, value) {
                true
            } else {
                *bytes = bytes.saturating_sub(costs.remove(key).unwrap_or(0));
                false
            }
        });
    }
}
impl<T> std::ops::Deref for Cache<T> {
    type Target = HashMap<String, T>;
    fn deref(&self) -> &Self::Target {
        &self.values
    }
}

impl super::App {
    pub(super) fn request_terminal_resize(&mut self, view: &str, stream: u64, size: (u16, u16)) {
        self.invalidate_inputs(vec![view.into()], "terminal resize pending", true);
        self.next_terminal_resize = self.next_terminal_resize.saturating_add(1);
        let request = self.next_terminal_resize;
        let connection = self.connection;
        self.terminal_sizes.insert(
            view.into(),
            SizeQualification::Pending {
                size,
                stream,
                request,
                dispatched: false,
                painted: false,
            },
        );
        let deadline = std::time::Duration::from_secs(10);
        match self.peer.submit_call(
            "stream.resize",
            serde_json::json!({"stream":stream,"cols":size.0,"rows":size.1}),
            tokio::time::Instant::now() + deadline,
        ) {
            Ok(mut ticket) => {
                let (msgs, view) = (self.tx.clone(), view.to_string());
                tokio::spawn(async move {
                    let result = ticket.reply(deadline).await;
                    let _ = msgs.send(super::Msg::Resized {
                        connection,
                        view,
                        stream,
                        size,
                        request,
                        result,
                    });
                });
            }
            Err(error) => {
                self.terminal_sizes
                    .insert(view.into(), SizeQualification::Refused(error.to_string()));
                self.message =
                    format!("Input paused — resize not dispatched: {error}; nothing replayed");
            }
        }
    }
    pub(super) fn resize_reply(
        &mut self,
        connection: u64,
        view: String,
        stream: u64,
        size: (u16, u16),
        request: u64,
        result: crate::rpc::RpcResult,
    ) {
        if connection != self.connection
            || !self.connected
            || !self.terms.get(&view).is_some_and(|t| {
                t.stream == Some(stream)
                    && t.size == size
                    && self.is_current_terminal(&view, &t.resource)
            })
        {
            return;
        }
        let Some(SizeQualification::Pending {
            size: current,
            stream: current_stream,
            request: current_request,
            dispatched,
            painted,
        }) = self.terminal_sizes.get_mut(&view)
        else {
            return;
        };
        if *current != size || *current_stream != stream || *current_request != request {
            return;
        }
        match result {
            Ok(reply) if reply["outcome"] == "dispatched" => {
                *dispatched = true;
                if *painted {
                    self.terminal_sizes.remove(&view);
                }
            }
            other => {
                let why = match other {
                    Err(error) => error.to_string(),
                    Ok(reply) => format!("resize outcome not dispatched: {}", reply["outcome"]),
                };
                self.invalidate_inputs(vec![view.clone()], "resize refused or unknown", true);
                self.terminal_sizes
                    .insert(view, SizeQualification::Refused(why.clone()));
                self.message = format!("Input paused — {why}; Zoom / enlarge; nothing replayed");
            }
        }
    }
    fn overlay_transition(&mut self) {
        self.invalidate_all_inputs("client overlay changed", false);
    }
    pub(super) fn set_overlay(&mut self, overlay: Option<super::Overlay>) {
        if self.overlay.is_none() && overlay.is_none() {
            return;
        }
        let recovery = matches!(&overlay, Some(super::Overlay::Prefix { .. }))
            || matches!(&overlay,Some(super::Overlay::Popup{view,..})if view==super::SAFE_MODE_VIEW);
        if self.child_capture() {
            if recovery {
                self.cancel_child_capture("recovery opened");
            } else {
                self.message = "Finish the current mouse gesture before changing overlays".into();
                return;
            }
        }
        self.overlay_transition();
        self.overlay = overlay;
    }
    pub(super) fn take_overlay(&mut self) -> Option<super::Overlay> {
        if self.child_capture() {
            self.message = "Finish the current mouse gesture before changing overlays".into();
            return None;
        }
        if self.overlay.is_some() {
            self.overlay_transition();
        }
        self.overlay.take()
    }
    pub(super) fn input_epoch(&self, key: &str) -> u64 {
        self.input_fences
            .get(key)
            .map(|f| f.load(Ordering::SeqCst))
            .unwrap_or(0)
    }
    pub(super) fn input_paint_current(&self, key: &str) -> bool {
        self.hit.source.0.is_none()
            || self.hit.input_epochs.get(key) == Some(&self.input_epoch(key))
    }
    pub(super) fn invalidate_inputs(&mut self, keys: Vec<String>, reason: &str, geometry: bool) {
        let mut stopped = false;
        for key in keys {
            let before = self.input_epoch(&key);
            let was_painted = self.hit.input_epochs.get(&key) == Some(&before);
            if geometry && self.mouse_owner.as_deref() == Some(key.as_str()) {
                self.cancel_child_capture(reason);
            }
            let fence = self
                .input_fences
                .entry(key.clone())
                .or_insert_with(|| Arc::new(AtomicU64::new(0)));
            let epoch = fence.fetch_add(1, Ordering::SeqCst) + 1;
            // Retire queued admissions without converting an already-stale hit map into paint evidence.
            if !geometry && was_painted {
                self.hit.input_epochs.insert(key.clone(), epoch);
            }
            stopped |= self.input_queues.remove(&key).is_some();
            if let Some(task) = self.input_tasks.remove(&key) {
                task.abort();
                let (msgs, connection, stream) = (
                    self.tx.clone(),
                    self.connection,
                    self.terms.get(&key).and_then(|t| t.stream).unwrap_or(0),
                );
                // Joining cancellation is a real barrier; it does not cancel an already-dispatched effect.
                tokio::spawn(async move {
                    let _ = task.await;
                    let _ = msgs.send(super::Msg::InputIdle {
                        connection,
                        view: key,
                        stream,
                        done: 0,
                        epoch: epoch - 1,
                    });
                });
            }
        }
        if stopped {
            self.message=format!("{reason}: paste/queued input stopped; in-flight outcome may be unknown; remainder not sent or replayed");
        }
    }
    pub(super) fn invalidate_all_inputs(&mut self, reason: &str, geometry: bool) {
        let mut keys: std::collections::HashSet<_> = self.input_fences.keys().cloned().collect();
        keys.extend(self.leaves.iter().cloned());
        keys.extend(self.hit.panels.keys().cloned());
        self.invalidate_inputs(keys.into_iter().collect(), reason, geometry);
    }
    pub(super) fn invalidate_stack_inputs(&mut self, stack: &str, reason: &str) {
        let keys = self
            .occurrences
            .iter()
            .filter(|(_, o)| {
                o.stacks.iter().enumerate().any(|(i, (id, ..))| {
                    super::stack::container_key(&o.layout, &o.stacks[..i], id) == stack
                })
            })
            .map(|(key, _)| key.clone())
            .collect();
        self.invalidate_inputs(keys, reason, true);
    }
}

/// Only things whose changed presentation can invalidate the input context. In particular, streamed
/// transcript bodies, runtime counters, initial prefill and opaque command arguments are not identity.
/// The publisher changes a composer ID on target/incarnation replacement; current args are used at send.
pub(super) fn signature(value: &Value) -> Value {
    fn meta(value: &Value, fields: &[&str]) -> Value {
        Value::Object(
            fields
                .iter()
                .filter_map(|key| value.get(*key).map(|v| ((*key).into(), v.clone())))
                .collect(),
        )
    }
    fn node(value: &Value, id: &str) -> Option<Value> {
        let own = value["type"] == "composer"
            || value["essential"] == true
            || matches!(value["style"].as_str(), Some("warn" | "error"));
        let mut nested = Map::new();
        for (field, prefix) in [("items", ""), ("toolbar", "toolbar/"), ("children", "")] {
            if let Some(items) = value[field].as_array() {
                let kept: Vec<_> = items
                    .iter()
                    .enumerate()
                    .flat_map(|(i, item)| {
                        let child = item["id"]
                            .as_str()
                            .map(String::from)
                            .unwrap_or_else(|| format!("{prefix}{i}"));
                        // Hidden stand-ins and unused fallback controls cannot be
                        // required input context when the renderer never draws them.
                        super::panel::expand(item, &child, super::panel::SUPPORTED)
                            .into_iter()
                            .filter_map(|(item, child)| node(&item, &format!("{id}/{child}")))
                            .collect::<Vec<_>>()
                    })
                    .collect();
                if !kept.is_empty() {
                    nested.insert(field.into(), Value::Array(kept));
                }
            }
        }
        if let Some(pages) = value["pages"].as_array() {
            let kept: Vec<_> = pages
                .iter()
                .enumerate()
                .filter_map(|(i, p)| node(p, &format!("{id}/page{i}")))
                .collect();
            if !kept.is_empty() {
                nested.insert("pages".into(), Value::Array(kept));
            }
        }
        let detail = &value["detail_panel"];
        if detail.is_object() && super::panel::missing(detail).is_empty() {
            if let Some(v) = node(detail, &format!("{id}/detail_panel")) {
                nested.insert("detail_panel".into(), v);
            }
        }
        if !own && nested.is_empty() {
            return None;
        }
        let mut result = Map::new();
        result.insert("id".into(), id.into());
        result.insert(
            "context".into(),
            meta(
                value,
                &[
                    "id",
                    "type",
                    "kind",
                    "title",
                    "text",
                    "body",
                    "frame",
                    "look",
                    "fold_style",
                    "has_children",
                    "detail",
                    "detail_style",
                    "icon",
                    "icon_style",
                    "badges",
                    "chips",
                    "actions",
                    "column_actions",
                    "column_styles",
                    "table_header",
                    "child_table",
                    "column_sort",
                    "current",
                    "disabled",
                    "focusable",
                    "suffix_position",
                    "send_button",
                    "tags",
                    "requires_absent",
                    "spinner",
                    "checked",
                    "options",
                    "value",
                    "columns",
                    "description",
                    "placeholder",
                    "style",
                    "essential",
                    "requires",
                    "rows",
                    "submit",
                    "max_bytes",
                    "controls",
                    "pin",
                    "wrap",
                    "format",
                    "fold",
                    "expanded",
                    "compact",
                    "summary",
                    "presentation",
                    "adaptive",
                    "list_detail",
                ],
            ),
        );
        result.extend(nested);
        Some(Value::Object(result))
    }
    let mut out = Map::new();
    out.insert(
        "header".into(),
        meta(
            value,
            &[
                "kind",
                "title",
                "requires",
                "notice",
                "adaptive",
                "presentation",
                "list_detail",
            ],
        ),
    );
    if matches!(value["title_right_style"].as_str(), Some("warn" | "error")) {
        out.insert("title_right".into(), value["title_right"].clone());
    }
    if let Some(rows) = node(value, "") {
        out.insert("rows".into(), rows);
    }
    Value::Object(out)
}
