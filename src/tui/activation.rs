//! Client-local user-action identity and the one outstanding-invocation fence for controls.
use super::{App, Msg, Overlay};
use crossterm::event::{KeyCode, KeyEvent, KeyEventKind, KeyModifiers};
use serde_json::{json,Value};
use std::sync::{Arc,Weak};

pub(super) const PENDING: &str = crate::ui_model::composer::CONTROL_PENDING;

#[derive(PartialEq)]
struct ControlKey {
    surface: Value,
    control: Value,
    command: String,
    args: Value,
}
pub(super) struct PendingControl {
    key: ControlKey,
    popup: Option<(String,u64)>,
    // The table is the sole strong owner. Composer clones only observe its read-only lifetime.
    lease: Arc<()>,
}

impl App {
    /// Trusted dispatch provenance, scoped to synchronous local routing. It is never producer
    /// metadata: nested on-screen activations reset it, and later prompt/chooser input starts fresh.
    pub(super) fn with_keymap_dispatch<R>(&mut self, keymap: bool, action: impl FnOnce(&mut Self) -> R) -> R {
        let previous=self.keymap_dispatch;
        self.keymap_dispatch=keymap;
        let result=action(self);
        self.keymap_dispatch=previous;
        result
    }

    /// One event may locally re-dispatch several commands. Context carried by an old reply is not
    /// a new activation's identity; only this short-lived client-owned scope may reuse an ID.
    pub(super) fn user_action<R>(&mut self, action: impl FnOnce(&mut Self) -> R) -> R {
        let outer = self.action_depth == 0;
        if outer { self.action_id = None; }
        self.action_depth += 1;
        let result = action(self);
        self.action_depth -= 1;
        if outer { self.action_id = None; }
        result
    }
    pub(super) fn user_action_id(&mut self) -> Option<String> {
        if self.action_depth > 0 {
            if let Some(id) = &self.action_id { return Some(id.clone()); }
        }
        let mut bytes = [0u8; 16];
        getrandom::fill(&mut bytes).ok()?;
        let id = format!("ui:{}", bytes.iter().map(|byte| format!("{byte:02x}")).collect::<String>());
        if self.action_depth > 0 { self.action_id = Some(id.clone()); }
        Some(id)
    }

    /// Repeat still edits text and navigates lists/terminals, but never presses a UI control.
    pub(super) fn repeated_activation(&self, key: &KeyEvent) -> bool {
        if key.kind == KeyEventKind::Press || self.filtering.is_some() { return false; }
        if matches!(self.overlay, Some(Overlay::Prefix { .. })) {
            return !matches!(key.code, KeyCode::Up | KeyCode::Down | KeyCode::PageUp | KeyCode::PageDown | KeyCode::Home | KeyCode::End);
        }
        if !matches!(key.code, KeyCode::Enter | KeyCode::Char(' ')) { return false; }
        let panel = match &self.overlay {
            Some(Overlay::Popup { .. }) => Some("@popup"),
            Some(Overlay::Input { multi, .. }) => return key.code == KeyCode::Enter
                && !(multi.is_some() && key.modifiers.contains(KeyModifiers::ALT)),
            Some(_) => return key.code == KeyCode::Enter,
            None => self.leaves.get(self.focus).filter(|view| self.view_kind(view) == "panel").map(String::as_str),
        };
        let Some(panel) = panel else { return false };
        let typing = self.pstate.get(panel).is_some_and(|state| state.editing.is_some()
            || state.detail_focus && state.detail.as_deref().is_some_and(|detail| detail.editing.is_some()));
        !typing || key.code == KeyCode::Enter && !key.modifiers.contains(KeyModifiers::ALT)
    }

    fn shown_popup(&self) -> Option<&str> {
        match &self.overlay {
            Some(Overlay::Popup { view, .. }) => Some(view),
            _ => match &self.under { Some(Overlay::Popup { view, .. }) => Some(view), _ => None },
        }
    }
    fn popup_context(&self, context: &Value) -> bool {
        context["panel"] == "@popup" || self.shown_popup().is_some_and(|view|
            context["panel"].as_str() == Some(view) && context["panel_view"].as_str() == Some(view))
    }

    /// Reserve before changing a draft or minting diagnostic/action metadata. Never compare volatile
    /// context (version, live status, send_id, action_id) as invocation arguments.
    pub(super) fn begin_control_command(&mut self, name: &str, args: &Value, ctx: &Value) -> Result<u64,()> {
        if !self.connected { self.message = "core disconnected; nothing sent".into(); return Err(()); }
        let popup = if self.popup_context(ctx) {
            let Some(view) = self.shown_popup().filter(|view| ctx["panel_view"].as_str()==Some(*view)) else {
                self.message = "Not sent: that popup choice is no longer shown".into(); return Err(());
            };
            Some((view.to_string(),self.popup_generation))
        } else { None };
        let panel = if popup.is_some() { json!("@popup") } else { ctx.get("panel").or_else(||ctx.get("view")).cloned().unwrap_or(Value::Null) };
        let mut semantic_args=if args.is_object() { args.clone() } else { json!({}) };
        let standalone=panel.is_null();
        if let Some(args)=semantic_args.as_object_mut() { args.remove("context"); }
        let key=ControlKey {
            surface:json!({"layout":self.window.shown(&self.ws),"panel":panel,"panel_view":ctx["panel_view"],
                "pane":ctx["panel_pane"],"detail":ctx["panel_detail_owner"],"popup":popup,
                "tab_path":if standalone {ctx["tab_path"].clone()} else {Value::Null},
                "tab_index":if standalone {ctx["tab_index"].clone()} else {Value::Null}}),
            control:json!({"row":ctx["row"],"origin":ctx["_tui_control"]}),
            command:name.into(),args:semantic_args,
        };
        if self.pending_controls.values().any(|pending|pending.key==key) {
            self.message=PENDING.into(); return Err(());
        }
        let Some(id)=self.next_control_command.checked_add(1) else {
            self.message="Not sent: control invocation identity exhausted".into(); return Err(());
        };
        self.next_control_command=id;
        self.pending_controls.insert(id,PendingControl {key,popup,lease:Arc::new(())});
        Ok(id)
    }
    pub(super) fn control_read_only(&self,id:u64)->Weak<()> {
        self.pending_controls.get(&id).map(|pending|Arc::downgrade(&pending.lease)).unwrap_or_default()
    }

    pub(super) fn control_command_reply(&mut self, id:u64, reply:Msg) {
        let (connection,name,unconfirmed)=match &reply {
            Msg::CommandReply {connection,name,result,..}=>(*connection,name.clone(),
                result.as_ref().err().is_some_and(|error|matches!(error.kind(),"timeout"|"io"|"disconnected")
                    || error.data.as_ref().is_some_and(|data|matches!(data["outcome"].as_str(),Some("unknown"|"indeterminate"))))),
            _=>return,
        };
        if connection!=self.connection || !self.connected { return; }
        let Some(pending)=self.pending_controls.get(&id) else { return };
        let shown=pending.popup.as_ref().is_none_or(|(view,generation)|
            self.shown_popup()==Some(view.as_str()) && self.popup_generation==*generation);
        // A timeout/lost reply never releases the reservation; reconnect is explicit recovery, not replay.
        if !unconfirmed { self.pending_controls.remove(&id); }
        if shown {
            if !unconfirmed && self.message==PENDING { self.message=format!("running {name}…"); }
            self.on_msg(reply);
        } else {
            self.message=match reply {
                Msg::CommandReply {result:Err(error),..}=>format!("{name}: {error} (original popup closed; no navigation applied)"),
                _=>format!("{name}: reply received for a closed popup; no navigation applied"),
            };
        }
    }
}
