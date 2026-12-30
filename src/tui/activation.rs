//! A popup choice owns one outstanding invocation, never a retry timer or backend identity.
use super::{App, Msg, Overlay};
use crossterm::event::{KeyCode, KeyEvent, KeyEventKind, KeyModifiers};
use serde_json::Value;

const PENDING: &str = "This popup choice is still running or unconfirmed; nothing resent";

pub(super) struct PendingPopup {
    id: u64,
    view: String,
}

impl App {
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
        if key.kind == KeyEventKind::Press || self.filtering.is_some() {
            return false;
        }
        if matches!(self.overlay, Some(Overlay::Prefix { .. })) {
            return !matches!(key.code, KeyCode::Up | KeyCode::Down | KeyCode::PageUp | KeyCode::PageDown | KeyCode::Home | KeyCode::End);
        }
        if !matches!(key.code, KeyCode::Enter | KeyCode::Char(' ')) {
            return false;
        }
        let panel = match &self.overlay {
            Some(Overlay::Popup { .. }) => Some("@popup"),
            Some(Overlay::Input { multi, .. }) => {
                return key.code == KeyCode::Enter
                    && !(multi.is_some() && key.modifiers.contains(KeyModifiers::ALT));
            }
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
            _ => match &self.under {
                Some(Overlay::Popup { view, .. }) => Some(view),
                _ => None,
            },
        }
    }

    pub(super) fn popup_context(&self, context: &Value) -> bool {
        context["panel"] == "@popup" || self.shown_popup().is_some_and(|view|
            context["panel"].as_str() == Some(view) && context["panel_view"].as_str() == Some(view))
    }

    pub(super) fn refuse_pending_popup(&mut self) -> bool {
        let pending = self.popup_command.as_ref().is_some_and(|pending|
            self.shown_popup() == Some(pending.view.as_str()));
        if pending { self.message = PENDING.into(); }
        pending
    }

    /// Only UI popup context opts into this client-local fence; no producer/agent special case.
    pub(super) fn begin_popup_command(&mut self, context: &Value) -> Result<Option<u64>, ()> {
        if !self.popup_context(context) {
            return Ok(None);
        }
        let Some(view) = self.shown_popup().map(String::from) else {
            self.message = "Not sent: that popup is no longer shown".into();
            return Err(());
        };
        if context["panel_view"].as_str() != Some(view.as_str()) {
            self.message = "Not sent: that popup choice is no longer shown".into();
            return Err(());
        }
        if self.refuse_pending_popup() { return Err(()); }
        let Some(id) = self.next_popup_command.checked_add(1) else {
            self.message = "Not sent: popup invocation identity exhausted".into();
            return Err(());
        };
        self.next_popup_command = id;
        self.popup_command = Some(PendingPopup { id, view });
        Ok(Some(id))
    }

    pub(super) fn popup_command_reply(&mut self, id: u64, reply: Msg) {
        let (connection, name, unconfirmed) = match &reply {
            Msg::CommandReply { connection, name, result, .. } => (*connection, name.clone(),
                result.as_ref().err().is_some_and(|error| {
                    matches!(error.kind(), "timeout" | "io" | "disconnected")
                        || error.data.as_ref().is_some_and(|data|
                            matches!(data["outcome"].as_str(), Some("unknown" | "indeterminate")))
                })),
            _ => return,
        };
        if connection != self.connection || !self.connected {
            return;
        }
        let Some(pending) = self.popup_command.as_ref().filter(|pending| pending.id == id) else {
            return; // A late completion never consumes a newer popup's choice or applies its hints.
        };
        let shown = self.shown_popup() == Some(pending.view.as_str());
        let waiting_view = match &reply {
            Msg::CommandReply { result: Ok(result), .. } if result["client"]["close"] != true =>
                result["client"]["popup"]["view"].as_str().is_some_and(|view| self.view_kind(view).is_empty()),
            _ => false,
        };
        if !shown || !(unconfirmed || waiting_view) {
            self.popup_command = None;
        }
        if shown {
            // Unknown effects or a not-yet-visible replacement never authorize a fresh invocation.
            if !unconfirmed && !waiting_view && self.message == PENDING { self.message = format!("running {name}…"); }
            self.on_msg(reply);
        } else {
            self.message = match reply {
                Msg::CommandReply { result: Err(error), .. } => format!("{name}: {error} (original popup closed; no navigation applied)"),
                _ => format!("{name}: reply received for a closed popup; no navigation applied"),
            };
        }
    }
}
