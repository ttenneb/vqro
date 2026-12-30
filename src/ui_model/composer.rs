//! The composer (feature `composer`, D29; `research/rich-text-and-composer.md`) and multi-line prompts (feature
//! `multiline`): the editing every client implements the same way (`tests/fixtures/client/composer.json`), and the
//! client-local state a composer row keeps (draft, cursor, control values) until Send.

use std::{collections::BTreeMap, sync::Weak};

pub const CONTROL_PENDING: &str = "This control is still running or unconfirmed; nothing resent";

use serde_json::{json, Value};
use unicode_segmentation::UnicodeSegmentation;
use unicode_width::UnicodeWidthStr;

/// One visual draft row. Offsets are Unicode scalar indices, like `Editor::cursor`.
/// Spaces are preserved (including at soft breaks); only hard newlines are omitted.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct VisualRow {
    pub text: String,
    pub start: usize,
    pub end: usize,
    pub hard_break: bool,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Layout {
    pub rows: Vec<VisualRow>,
    pub cursor: (usize, usize),
}

impl Layout {
    /// Cursor-following viewport, also used by drawing and click hit testing.
    pub fn first_visible(&self, height: usize) -> usize { self.cursor.0.saturating_sub(height.saturating_sub(1)) }

    /// A display-cell position back to a scalar offset. Wide/combined glyphs are indivisible.
    pub fn offset(&self, row: usize, column: usize) -> usize {
        let row = row.min(self.rows.len() - 1);
        let line = &self.rows[row];
        let (mut at, mut used, mut last) = (line.start, 0, line.start);
        for g in line.text.graphemes(true) {
            let w = UnicodeWidthStr::width(g);
            if column < used + w { return at; }
            last = at;
            at += g.chars().count();
            used += w;
        }
        // A soft boundary belongs to the following row. Keep vertical motion/clicks on this row.
        if self.rows.get(row + 1).is_some_and(|next| !next.hard_break) { last } else { line.end }
    }
}

/// Greedy word wrapping without changing the draft. A word wider than the available cells breaks only
/// between graphemes. Hard newlines always start a row; even an empty draft has one row.
pub fn layout(text: &str, cursor: usize, width: usize) -> Layout {
    let width = width.max(1);
    let mut rows = Vec::new();
    let mut offset = 0;
    for (p, paragraph) in text.split('\n').enumerate() {
        let mut start = offset;
        let mut line = String::new();
        let mut used = 0;
        let mut hard_break = p > 0;
        let graphemes: Vec<&str> = paragraph.graphemes(true).collect();
        let mut i = 0;
        while i < graphemes.len() {
            let whitespace = graphemes[i].chars().all(char::is_whitespace);
            let end = if whitespace { i + 1 } else {
                (i + 1..graphemes.len()).find(|&j| graphemes[j].chars().all(char::is_whitespace)).unwrap_or(graphemes.len())
            };
            let word_width: usize = graphemes[i..end].iter().map(|g| UnicodeWidthStr::width(*g)).sum();
            if !whitespace && word_width <= width && used > 0 && used + word_width > width {
                rows.push(VisualRow { text: std::mem::take(&mut line), start, end: offset, hard_break });
                start = offset; used = 0; hard_break = false;
            }
            for g in &graphemes[i..end] {
                let w = UnicodeWidthStr::width(*g);
                if used + w > width && !line.is_empty() {
                    rows.push(VisualRow { text: std::mem::take(&mut line), start, end: offset, hard_break });
                    start = offset; used = 0; hard_break = false;
                }
                line.push_str(g);
                used += w;
                offset += g.chars().count();
            }
            i = end;
        }
        rows.push(VisualRow { text: line, start, end: offset, hard_break });
        offset += 1; // the hard newline, if present
    }
    let at = cursor.min(text.chars().count());
    let row = rows.iter().rposition(|r| r.start <= at).unwrap_or(0);
    let mut chars = rows[row].start;
    let mut column = 0;
    for g in rows[row].text.graphemes(true) {
        if chars + g.chars().count() > at { break; }
        chars += g.chars().count();
        column += UnicodeWidthStr::width(g);
    }
    Layout { rows, cursor: (row, column) }
}

/// Default and largest prompt size, in UTF-8 bytes.
pub const DEFAULT_MAX_BYTES: usize = 16 * 1024;
pub const MAX_BYTES: usize = 64 * 1024;

/// What a key did to the editor.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Outcome { Edited, Submit, Leave, Refused, Ignored }

impl Outcome {
    pub fn name(self) -> &'static str {
        match self { Outcome::Edited => "edit", Outcome::Submit => "submit", Outcome::Leave => "leave", Outcome::Refused => "refused", Outcome::Ignored => "ignored" }
    }
}

/// Built-in text editing aliases, not workspace/keymap bindings. Legacy BS is indistinguishable from Ctrl-H.
/// `true` deletes forward; `false` deletes backward. Terminal passthrough never uses this table.
fn word_delete_direction(key: &str) -> Option<bool> {
    match key {
        "M-Backspace" | "C-Backspace" | "C-M-Backspace" | "M-S-Backspace" | "C-S-Backspace" |
        "C-M-S-Backspace" | "C-w" | "C-h" | "C-M-h" => Some(false),
        "M-d" | "C-Delete" | "C-S-Delete" => Some(true),
        _ => None,
    }
}

/// Existing append-only filters/prompts have no separate cursor; reuse the same editing at their end.
/// Recognized no-ops are handled too, so an empty Ctrl-W cannot insert a literal `w` afterward.
pub fn edit_word_at_end(text: &mut String, key: &str) -> bool {
    if word_delete_direction(key).is_none() { return false; }
    let mut editor = Editor::new(text, None, None);
    editor.key(key);
    *text = editor.string();
    true
}

/// A multi-line text buffer with a cursor (a character index). `submit_key` is `Enter` (default; Shift-Enter,
/// Alt-Enter and Ctrl-J add a line) or `C-Enter` (Enter adds a line).
#[derive(Debug, Clone, Default)]
pub struct Editor {
    pub text: Vec<char>,
    pub cursor: usize,
    pub max_bytes: usize,
    pub submit_ctrl: bool,
}

impl Editor {
    pub fn new(text: &str, max_bytes: Option<u64>, submit: Option<&str>) -> Editor {
        let max = max_bytes.map(|m| (m as usize).min(MAX_BYTES)).unwrap_or(DEFAULT_MAX_BYTES);
        let text: Vec<char> = text.chars().collect();
        Editor { cursor: text.len(), text, max_bytes: max, submit_ctrl: submit == Some("C-Enter") }
    }

    pub fn string(&self) -> String { self.text.iter().collect() }

    fn bytes(&self) -> usize { self.text.iter().map(|c| c.len_utf8()).sum() }

    /// Insert text at the cursor; refused whole when it would pass `max_bytes`. Control characters other than
    /// newline are dropped; tabs become four spaces.
    pub fn insert(&mut self, s: &str) -> Outcome {
        let clean: Vec<char> = s.replace("\r\n", "\n").replace('\r', "\n").replace('\t', "    ").chars().filter(|c| *c == '\n' || !c.is_control()).collect();
        if clean.is_empty() { return Outcome::Ignored; }
        if self.bytes() + clean.iter().map(|c| c.len_utf8()).sum::<usize>() > self.max_bytes { return Outcome::Refused; }
        let n = clean.len();
        self.text.splice(self.cursor..self.cursor, clean);
        self.cursor += n;
        Outcome::Edited
    }

    fn line_start(&self, at: usize) -> usize { self.text[..at].iter().rposition(|c| *c == '\n').map(|i| i + 1).unwrap_or(0) }
    fn line_end(&self, at: usize) -> usize { self.text[at..].iter().position(|c| *c == '\n').map(|i| at + i).unwrap_or(self.text.len()) }

    /// Delete whitespace then one word/punctuation run, without crossing a hard line break.
    /// Grapheme ranges keep combining marks and joined emoji intact even at a scalar-indexed caret.
    fn delete_word(&mut self, forward: bool) -> Outcome {
        if forward && self.cursor == self.text.len() || !forward && self.cursor == 0 { return Outcome::Ignored; }
        let spans: Vec<(usize, usize, u8)> = self.string().graphemes(true).scan(0, |at, g| {
            let start = *at;
            *at += g.chars().count();
            let kind = if g.contains('\n') { 0 } else if g.chars().all(char::is_whitespace) { 1 }
                else if g.chars().any(|c| c.is_alphanumeric() || c == '_') { 2 } else { 3 };
            Some((start, *at, kind))
        }).collect();
        let adjacent = if forward { spans.partition_point(|(_, end, _)| *end <= self.cursor) }
            else { spans.partition_point(|(start, _, _)| *start < self.cursor) - 1 };
        if spans[adjacent].2 == 0 {
            let (start, end, _) = spans[adjacent];
            self.text.drain(start..end);
            self.cursor = start;
            return Outcome::Edited;
        }
        let (start, end) = if forward {
            let mut i = adjacent;
            let start = spans[i].0;
            while i < spans.len() && spans[i].2 == 1 { i += 1; }
            if i < spans.len() && spans[i].2 != 0 {
                let kind = spans[i].2;
                while i < spans.len() && spans[i].2 == kind { i += 1; }
            }
            (start, spans[i - 1].1)
        } else {
            let mut i = spans.partition_point(|(start, _, _)| *start < self.cursor);
            let end = spans[i - 1].1;
            while i > 0 && spans[i - 1].2 == 1 { i -= 1; }
            if i > 0 && spans[i - 1].2 != 0 {
                let kind = spans[i - 1].2;
                while i > 0 && spans[i - 1].2 == kind { i -= 1; }
            }
            (spans[i].0, end)
        };
        self.text.drain(start..end);
        self.cursor = start;
        Outcome::Edited
    }

    /// One key, by its canonical name (core-protocol.md, Keys); a printable character is its own name.
    pub fn key(&mut self, key: &str) -> Outcome {
        if let Some(forward) = word_delete_direction(key) { return self.delete_word(forward); }
        match key {
            "Enter" if !self.submit_ctrl => self.submit(),
            "C-Enter" if self.submit_ctrl => self.submit(),
            "Enter" | "S-Enter" | "M-Enter" | "C-j" => self.insert("\n"),
            "Esc" => Outcome::Leave,
            "Backspace" => { if self.cursor == 0 { return Outcome::Ignored; } self.cursor -= 1; self.text.remove(self.cursor); Outcome::Edited }
            "Delete" => { if self.cursor >= self.text.len() { return Outcome::Ignored; } self.text.remove(self.cursor); Outcome::Edited }
            "Left" => { if self.cursor == 0 { return Outcome::Ignored; } self.cursor -= 1; Outcome::Edited }
            "Right" => { if self.cursor >= self.text.len() { return Outcome::Ignored; } self.cursor += 1; Outcome::Edited }
            "Home" => { self.cursor = self.line_start(self.cursor); Outcome::Edited }
            "End" => { self.cursor = self.line_end(self.cursor); Outcome::Edited }
            "Up" | "Down" => {
                let start = self.line_start(self.cursor);
                let column = self.cursor - start;
                let target = if key == "Up" {
                    if start == 0 { return Outcome::Ignored; }
                    self.line_start(start - 1)
                } else {
                    let end = self.line_end(self.cursor);
                    if end >= self.text.len() { return Outcome::Ignored; }
                    end + 1
                };
                self.cursor = (target + column).min(self.line_end(target));
                Outcome::Edited
            }
            "Space" => self.insert(" "),
            k if k.chars().count() == 1 => self.insert(k),
            _ => Outcome::Ignored,
        }
    }

    pub fn layout(&self, width: usize) -> Layout { layout(&self.string(), self.cursor, width) }

    /// Composers use visual Up/Down only when wrapping; Home/End remain hard-line operations.
    pub fn key_wrapped(&mut self, key: &str, width: usize) -> Outcome {
        if matches!(key, "Up" | "Down") {
            let layout = self.layout(width);
            if layout.rows.len() > self.text.iter().filter(|c| **c == '\n').count() + 1 {
                let (row, col) = layout.cursor;
                let target = if key == "Up" { row.checked_sub(1) } else { (row + 1 < layout.rows.len()).then_some(row + 1) };
                let Some(target) = target else { return Outcome::Ignored };
                self.cursor = layout.offset(target, col);
                return Outcome::Edited;
            }
        }
        self.key(key)
    }

    fn submit(&self) -> Outcome { if self.text.iter().all(|c| c.is_whitespace()) { Outcome::Ignored } else { Outcome::Submit } }

    /// Lines of the text and the cursor's (line, column), for drawing.
    pub fn lines(&self) -> (Vec<String>, (usize, usize)) {
        let lines: Vec<String> = self.string().split('\n').map(String::from).collect();
        let before = &self.text[..self.cursor];
        let line = before.iter().filter(|c| **c == '\n').count();
        let column = self.cursor - self.line_start(self.cursor);
        (lines, (line, column))
    }
}

#[cfg(test)]
mod wrap_tests {
    use super::*;

    #[test]
    fn composer_wrap_preserves_every_character_and_hard_break() {
        for text in ["alpha beta gamma delta", "  one  two   \nthree  ", "界界 e\u{301} 👩‍💻 #\u{fe0f} fin", "abc\n\nxyz\n"] {
            for width in [2, 4, 10] {
                let layout = layout(text, text.chars().count(), width);
                let mut joined = String::new();
                for row in &layout.rows {
                    if row.hard_break { joined.push('\n'); }
                    joined.push_str(&row.text);
                    assert!(UnicodeWidthStr::width(row.text.as_str()) <= width);
                }
                assert_eq!(joined, text);
            }
        }
    }

    #[test]
    fn composer_wrap_long_words_wide_clicks_and_visual_arrows() {
        let mut e = Editor::new("abcdefghijk", None, None);
        let l = e.layout(4);
        assert_eq!(l.rows.iter().map(|r| r.text.as_str()).collect::<Vec<_>>(), ["abcd", "efgh", "ijk"]);
        assert_eq!(l.cursor, (2, 3));
        assert_eq!(l.offset(1, 2), 6);
        assert_eq!(l.first_visible(2), 1);
        assert_eq!(e.key_wrapped("Up", 4), Outcome::Edited);
        assert_eq!(e.cursor, 7);
        assert_eq!(e.key_wrapped("Down", 4), Outcome::Edited);
        assert_eq!(e.cursor, 11);
        assert_eq!(e.key_wrapped("Home", 4), Outcome::Edited);
        assert_eq!(e.cursor, 0, "Home stays on the hard line");
        let l = layout("界e\u{301}👩‍💻", 6, 3);
        assert_eq!(l.rows[0].text, "界e\u{301}");
        assert_eq!(l.offset(0, 1), 0);
        assert_eq!(l.offset(0, 2), 1);
        assert_eq!(l.offset(1, 1), 3);
        assert_eq!(layout("", 0, 0).cursor, (0, 0));
    }
}

/// A single explicit local recovery target; never executable queued work.
#[derive(Debug, Clone)]
pub struct SubmittedText { pub id: u64, pub text: String, pub pending: bool }

pub const MAX_RECOVERIES: usize = 16;
pub const MAX_RECOVERY_BYTES: usize = 256 * 1024;

/// A composer row's client-local state: its draft and the current value of each control (by `arg`).
#[derive(Debug, Clone, Default)]
pub struct Composer {
    pub editor: Editor,
    pub values: BTreeMap<String, Value>,
    /// Human-readable identity for reporting a closed input box (never a resend target).
    pub label: String,
    /// Frozen row while its command awaits a reply; draft and controls are read-only.
    pub sending: Option<Value>,
    /// Read-only view of the shared control fence, never a second owner or invocation gate.
    pub pending_send: Weak<()>,
    /// Client-assigned fence for replies from an earlier send (never reused when a row is replaced).
    pub send_id: u64,
    /// Reply text or a failed/unknown outcome stays beside the draft until the next composer key.
    pub notice: Option<String>,
    /// Individually addressed pending/unconfirmed submissions. Never overwritten, restored or replayed.
    pub recoveries: Vec<SubmittedText>,
    /// Volatile submitted text, oldest first. Never delivery evidence or a resend target.
    history: Vec<String>,
    history_index: Option<usize>,
    history_draft: Option<(Vec<char>, usize)>,
}

impl Composer {
    /// A fresh state for a row: `prefill` fills an empty draft; controls start at their declared values.
    pub fn new(row: &Value) -> Composer {
        let mut values = BTreeMap::new();
        for c in controls(row) {
            if let Some(arg) = c["arg"].as_str() {
                let v = if c["type"] == "chips" {
                    c["chips"].as_array().into_iter().flatten().find(|x| x["checked"] == true).map(|x| x["value"].clone()).unwrap_or(Value::Null)
                } else { c["value"].clone() };
                values.insert(arg.to_string(), v);
            }
        }
        Composer { editor: Editor::new(row["prefill"].as_str().unwrap_or(""), row["max_bytes"].as_u64(), row["submit"].as_str()), values, label: row["text"].as_str().or_else(|| row["id"].as_str()).unwrap_or("composer").into(), ..Self::default() }
    }

    fn exit_history(&mut self) { self.history_index = None; self.history_draft = None; }

    /// Record only after local submission guards pass. Preserve literal send arguments separately.
    pub fn record_submission(&mut self, text: &str) {
        if text.len() > MAX_BYTES { return; }
        self.exit_history();
        // ECMAScript String.trim, as used by Pi: BOM is whitespace, NEL is not.
        let text = text.trim_matches(|c: char| (c.is_whitespace() && c != '\u{85}') || c == '\u{feff}');
        if text.is_empty() || self.history.last().is_some_and(|last| last == text) { return; }
        self.history.push(text.into());
        if self.history.len() > 100 { self.history.remove(0); }
    }

    /// Explicit previous (-1) / next (1), independent of cursor position; never submits.
    pub fn navigate_history(&mut self, direction: i32) -> Outcome {
        if self.read_only() { return Outcome::Refused; }
        let current = self.history_index.unwrap_or(self.history.len());
        let next = if direction == -1 { current.checked_sub(1) }
            else if direction == 1 && current < self.history.len() { Some(current + 1) } else { None };
        let Some(next) = next else { return Outcome::Ignored; };
        let text = if next == self.history.len() {
            self.history_draft.as_ref().map(|(text, _)| text.iter().collect::<String>()).unwrap_or_default()
        } else { self.history[next].clone() };
        if text.len() > self.editor.max_bytes { return Outcome::Refused; }
        if self.history_index.is_none() { self.history_draft = Some((self.editor.text.clone(), self.editor.cursor)); }
        self.editor.text = text.chars().collect();
        self.editor.cursor = if next == self.history.len() { self.history_draft.as_ref().map(|(_, cursor)| *cursor).unwrap_or(0) }
            else if direction == -1 { 0 } else { self.editor.text.len() };
        if next == self.history.len() { self.exit_history(); } else { self.history_index = Some(next); }
        Outcome::Edited
    }

    pub fn insert(&mut self, text: &str) -> Outcome {
        if self.read_only() { return Outcome::Refused; }
        let outcome = self.editor.insert(text);
        if outcome == Outcome::Edited { self.exit_history(); }
        outcome
    }

    pub fn key(&mut self, key: &str) -> Outcome { self.key_with_width(key, None) }
    pub fn key_wrapped(&mut self, key: &str, width: usize) -> Outcome { self.key_with_width(key, Some(width)) }

    fn key_with_width(&mut self, key: &str, width: Option<usize>) -> Outcome {
        if self.read_only() { return if key == "Esc" { Outcome::Leave } else { Outcome::Refused }; }
        if matches!(key, "Up" | "Down") {
            let (row, last) = width.map(|w| { let l = self.editor.layout(w); (l.cursor.0, l.rows.len() - 1) })
                .unwrap_or_else(|| { let (lines, cursor) = self.editor.lines(); (cursor.0, lines.len() - 1) });
            // One-line switch for immediate edge recall, if requested; no user setting.
            const PI_TWO_STAGE_UP: bool = true;
            if key == "Up" && row == 0 {
                if !PI_TWO_STAGE_UP || self.history_index.is_some() || self.editor.cursor == 0 {
                    return self.navigate_history(-1);
                }
                return self.editor.key("Home");
            }
            if key == "Down" && row == last {
                return if self.history_index.is_some() { self.navigate_history(1) } else { self.editor.key("End") };
            }
        }
        let editing = word_delete_direction(key).is_some() || matches!(key, "Backspace" | "Delete" | "Space" | "S-Enter" | "M-Enter" | "C-j") || key.chars().count() == 1 || (key == "Enter" && self.editor.submit_ctrl);
        let outcome = width.map(|w| self.editor.key_wrapped(key, w)).unwrap_or_else(|| self.editor.key(key));
        if outcome == Outcome::Submit && self.editor.bytes() > self.editor.max_bytes { return Outcome::Refused; }
        if outcome == Outcome::Edited && editing { self.exit_history(); }
        outcome
    }

    /// Closing a box discards its draft and send guard, with one brief report, never archival/replay.
    pub fn closed_notice(&self) -> Option<String> {
        let outcome = if self.sending.is_some() || !self.recoveries.is_empty() { "send outcome unknown" }
            else if !self.editor.text.is_empty() { "unsent draft discarded" } else { return None };
        Some(format!("{}: {outcome} (its input box closed)", self.label))
    }

    pub fn read_only(&self) -> bool { self.pending_send.strong_count() > 0 }

    pub fn begin_send(&mut self, row: &Value) -> Result<(), &'static str> {
        let text = self.editor.string();
        if text.len() > self.editor.max_bytes { return Err("text exceeds the input size limit; nothing sent"); }
        if row["clear_on_submit"] == true && (self.recoveries.len() >= MAX_RECOVERIES ||
            self.recoveries.iter().map(|r| r.text.len()).sum::<usize>() + text.len() > MAX_RECOVERY_BYTES) {
            return Err("submitted recovery list is full; edit or remove a recovery first; nothing sent");
        }
        self.record_submission(&text);
        self.sending = Some(row.clone());
        self.notice = None;
        if row["clear_on_submit"] == true {
            self.recoveries.push(SubmittedText {id:self.send_id,text,pending:true});
            self.editor.text.clear(); self.editor.cursor = 0;
        }
        Ok(())
    }

    pub fn settle_send(&mut self, id: u64, admitted: bool) {
        if admitted { self.recoveries.retain(|r| r.id != id); }
        else if let Some(recovery) = self.recoveries.iter_mut().find(|r| r.id == id) { recovery.pending = false; }
    }

    pub fn edit_text(&mut self, text: &str) -> Result<(), &'static str> {
        if self.read_only() { return Err(CONTROL_PENDING); }
        if !self.editor.text.is_empty() { return Err("input already has a newer draft; keep or clear it first"); }
        let mut editor = Editor::new("", Some(self.editor.max_bytes as u64), Some(if self.editor.submit_ctrl { "C-Enter" } else { "Enter" }));
        if editor.insert(text) == Outcome::Refused { return Err("text exceeds the input size limit"); }
        self.exit_history();
        self.editor = editor; self.notice = None;
        Ok(())
    }

    pub fn status(&self) -> Option<&str> {
        self.notice.as_deref().or_else(|| self.read_only().then_some("Sending…"))
    }

    /// The arguments Send invokes the row's command with: its `args`, the controls' values, then `text`.
    pub fn submit_args(&self, row: &Value) -> Value {
        let mut args = if row["args"].is_object() { row["args"].clone() } else { json!({}) };
        for (k, v) in &self.values { if !v.is_null() { args[k] = v.clone(); } }
        args["text"] = json!(self.editor.string());
        args
    }
}

/// Display only text actually supplied by a command, never infer delivery from an OK reply.
pub fn reply_text(reply: &Value) -> Option<String> {
    ["message", "notice", "status", "outcome"].into_iter()
        .find_map(|key| reply[key].as_str().filter(|s| !s.trim().is_empty()).map(String::from))
}

/// A composer row's controls: `select` and `chips` rows with an `arg`, and `button`s with a `command` (feature
/// `composer_buttons`). Others are skipped.
/// Display label for the existing submit action; does not change keys or dispatch.
pub fn send_label(row: &Value) -> &str {
    row["send_label"].as_str().map(str::trim).filter(|label| !label.is_empty()).unwrap_or("Send")
}

pub fn controls(row: &Value) -> Vec<&Value> {
    row["controls"].as_array().into_iter().flatten().filter(|c| match c["type"].as_str() {
        Some("select" | "chips") => c["arg"].is_string(),
        Some("button") => c["command"].is_string(),
        _ => false,
    }).collect()
}

/// One button on a composer's control line.
#[derive(Debug, Clone, PartialEq)]
pub enum Button {
    /// A chip of a chips control: choose `value` for `arg`.
    Choice(String, Value),
    /// A select control: open its options for `arg`.
    Select(String),
    /// A `button` control: run its command (`{command, args?, input?}`) in the panel's context.
    Command(Value),
    Send,
}

/// The buttons on a composer's control line, in order: each control's (a select is one button opening its options;
/// a chips row is one button per chip; a button is one), then Send unless the row hides it.
pub fn buttons(row: &Value) -> Vec<Button> {
    let mut out = Vec::new();
    for c in controls(row) {
        let arg = c["arg"].as_str().unwrap_or("").to_string();
        match c["type"].as_str() {
            Some("chips") => for chip in c["chips"].as_array().into_iter().flatten() { out.push(Button::Choice(arg.clone(), chip["value"].clone())); },
            Some("button") => out.push(Button::Command(c.clone())),
            _ => out.push(Button::Select(arg)),
        }
    }
    // Send, unless the row hides it (`send_button: false`: Enter still sends).
    if row["send_button"] != false { out.push(Button::Send); }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn word_delete_boundaries_are_grapheme_safe_and_stop_at_hard_lines() {
        let cases = [
            ("alpha beta", 10, "M-Backspace", "alpha ", 6),
            ("alpha beta   ", 13, "C-w", "alpha ", 6),
            ("alpha...   ", 11, "C-Backspace", "alpha", 5),
            ("foo_bar", 7, "C-h", "", 0),
            ("left\nright", 5, "M-Backspace", "leftright", 4),
            ("left\n  ", 7, "C-w", "left\n", 5),
            ("alpha beta", 8, "C-w", "alpha ta", 6),
            ("café e\u{301}", 7, "M-Backspace", "café ", 5),
            ("界界 🙂👩‍💻", 7, "C-w", "界界 ", 3),
            ("a 👩‍💻 b", 3, "M-Backspace", "a  b", 2),
            ("a\u{2003}b", 3, "C-w", "a\u{2003}", 2),
            ("  alpha... beta", 0, "C-Delete", "... beta", 0),
            ("alpha... beta", 5, "M-d", "alpha beta", 5),
            ("left\nright", 4, "C-Delete", "leftright", 4),
            ("left  \nright", 4, "M-d", "left\nright", 4),
            ("e\u{301}👩‍💻xy", 2, "C-Delete", "e\u{301}xy", 2),
            ("a\r\nb", 1, "C-Delete", "ab", 1),
        ];
        for (text, cursor, key, expected, at) in cases {
            for width in [4, 40, 80] {
                let mut editor = Editor::new(text, None, None);
                editor.cursor = cursor;
                assert_eq!(editor.key_wrapped(key, width), Outcome::Edited, "{text:?} at{cursor} {key}");
                assert_eq!(editor.string(), expected, "{text:?} at{cursor} {key}");
                assert_eq!(editor.cursor, at);
            }
        }
        for (text, cursor, key) in [("", 0, "C-w"), ("abc", 0, "M-Backspace"), ("abc", 3, "C-Delete")] {
            let mut editor = Editor::new(text, None, None); editor.cursor = cursor;
            assert_eq!(editor.key(key), Outcome::Ignored);
            assert_eq!((editor.string(), editor.cursor), (text.into(), cursor));
        }
    }

    #[test]
    fn word_delete_aliases_leave_history_only_on_edit_and_respect_sending_guard() {
        for key in ["M-Backspace", "C-Backspace", "C-M-Backspace", "M-S-Backspace", "C-S-Backspace",
            "C-M-S-Backspace", "C-w", "C-h", "C-M-h", "M-d", "C-Delete", "C-S-Delete"] {
            let mut composer = Composer::new(&json!({}));
            composer.record_submission("alpha beta");
            composer.navigate_history(-1);
            composer.editor.cursor = if word_delete_direction(key) == Some(true) { 0 } else { 10 };
            assert_eq!(composer.key(key), Outcome::Edited, "{key}");
            assert!(composer.history_index.is_none(), "{key}: an edit leaves history");
            assert_eq!(composer.history, ["alpha beta"]);
            composer.sending = Some(json!({"clear_on_submit":false}));
            let pending=std::sync::Arc::new(());
            composer.pending_send=std::sync::Arc::downgrade(&pending);
            let before = (composer.editor.string(), composer.editor.cursor);
            assert_eq!(composer.key(key), Outcome::Refused, "{key}");
            assert_eq!((composer.editor.string(), composer.editor.cursor), before);
        }
        let mut text = "alpha beta".to_string();
        assert!(edit_word_at_end(&mut text, "C-w")); assert_eq!(text, "alpha ");
        assert!(!edit_word_at_end(&mut text, "C-g")); assert_eq!(text, "alpha ");
    }

    #[test]
    fn history_matches_pi_without_sending_or_changing_entries() {
        let row = json!({"prefill":" draft ","clear_on_submit":true});
        let mut c = Composer::new(&row);
        c.record_submission(" first "); c.record_submission("first");
        c.record_submission("second\nline");
        assert_eq!(c.key("Up"), Outcome::Edited);
        assert_eq!(c.editor.string(), " draft "); assert_eq!(c.editor.cursor, 0);
        c.key("Up"); assert_eq!(c.editor.string(), "second\nline"); assert_eq!(c.editor.cursor, 0);
        c.key("Up"); assert_eq!(c.editor.string(), "first");
        c.key("Down"); assert_eq!(c.editor.string(), "second\nline"); assert_eq!(c.editor.cursor, 11);
        c.key("Down"); assert_eq!(c.editor.string(), " draft "); assert_eq!(c.editor.cursor, 0);
        c.navigate_history(-1); c.insert("edited "); c.navigate_history(1);
        assert_eq!(c.editor.string(), "edited second\nline");
        c.navigate_history(-1); assert_eq!(c.editor.string(), "second\nline");
        assert!(c.recoveries.is_empty()); assert!(c.sending.is_none());
        c.editor.max_bytes=1;
        let before=c.editor.string(); assert_eq!(c.navigate_history(-1),Outcome::Refused);
        assert_eq!(c.editor.string(),before);
        for i in 0..110 { c.record_submission(&format!("item{i}")); }
        assert_eq!(c.history.len(),100);
        assert_eq!(c.history.first().map(String::as_str),Some("item10"));
    }

    #[test]
    fn history_arrows_move_visual_rows_before_recalling_and_keep_draft_cursor() {
        let mut c=Composer::new(&json!({"prefill":"one two three"}));
        c.record_submission("old");
        c.key_wrapped("Up",5); assert_eq!(c.editor.string(),"one two three");
        c.key_wrapped("Up",5); assert_eq!(c.editor.string(),"one two three");
        c.key_wrapped("Up",5); assert_eq!(c.editor.cursor,0);
        c.key_wrapped("Up",5); assert_eq!(c.editor.string(),"old");
        c.key_wrapped("Down",5); assert_eq!(c.editor.string(),"one two three"); assert_eq!(c.editor.cursor,0);
    }

    #[test]
    fn history_rejects_oversized_submission_before_any_state_changes() {
        let row=json!({"prefill":"x".repeat(70000),"max_bytes":65536,"clear_on_submit":true});
        let mut c=Composer::new(&row);
        assert_eq!(c.key("Enter"),Outcome::Refused);
        assert!(c.begin_send(&row).is_err());
        assert!(c.history.is_empty()); assert!(c.recoveries.is_empty()); assert!(c.sending.is_none());
        assert_eq!(c.editor.text.len(),70000);
        c.record_submission(&"x".repeat(70000)); assert!(c.history.is_empty());
    }

    #[test]
    fn every_unconfirmed_submission_has_its_own_bounded_recovery() {
        let row = json!({"clear_on_submit":true,"max_bytes":65536});
        for reverse in [false,true] {
            let mut c = Composer::new(&row);
            c.send_id=1;c.editor.insert("A");c.begin_send(&row).unwrap();
            c.send_id=2;c.editor.insert("B");c.begin_send(&row).unwrap();
            if reverse {c.settle_send(2,true);c.settle_send(1,false);} else {c.settle_send(1,false);c.settle_send(2,true);}
            assert_eq!(c.recoveries.len(),1);assert_eq!(c.recoveries[0].text,"A");
            assert!(!c.recoveries[0].pending);assert_eq!(c.editor.string(),"");
        }
        let mut c = Composer::new(&row);
        for id in 0..4 {c.send_id=id;c.editor.insert(&"x".repeat(65536));c.begin_send(&row).unwrap();}
        c.editor.insert("held");
        assert!(c.begin_send(&row).is_err());assert_eq!(c.editor.string(),"held");
        assert_eq!(c.recoveries.len(),4);
        assert_eq!(c.history.len(),1); // Consecutive duplicates collapse; refused submissions never record.
        c.navigate_history(-1); assert_eq!(c.editor.text.len(),65536);
        c.navigate_history(1); assert_eq!(c.editor.string(),"held");
    }

    #[test]
    fn queue_first_submission_clears_immediately_and_edit_preserves_a_newer_draft() {
        let row = json!({"clear_on_submit":true,"type":"composer","prefill":"first"});
        let mut c = Composer::new(&row);
        c.begin_send(&row).unwrap();
        assert_eq!(c.editor.string(), "");
        assert!(!c.read_only());
        assert_eq!(c.status(), None);
        c.editor.insert("newer");
        assert!(c.edit_text("first").is_err());
        assert_eq!(c.editor.string(), "newer");
        c.editor.text.clear(); c.editor.cursor = 0;
        assert!(c.edit_text("first").is_ok());
        assert_eq!(c.editor.string(), "first");
    }

    #[test]
    fn reply_status_is_supplied_text_not_an_inferred_delivery_claim() {
        for (reply, expected) in [
            (json!({"outcome":"dispatched"}), Some("dispatched")),
            (json!({"outcome":"unknown"}), Some("unknown")),
            (json!({"message":"native message","status":"accepted"}), Some("native message")),
            (json!({"message":" ","notice":"notice","outcome":"accepted"}), Some("notice")),
            (json!({"status":{"state":"accepted"}}), None),
            (json!({"client":{"popup":{"view":"choose"}}}), None),
        ] { assert_eq!(reply_text(&reply).as_deref(), expected); }
    }
}
