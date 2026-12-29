//! Passive, bounded SGR/progress projection. Never a terminal, never produces terminal effects.
use serde_json::Value;
use unicode_segmentation::UnicodeSegmentation;
use unicode_width::UnicodeWidthStr;
use super::markdown::{Line, Span};

pub(crate) const INPUT_BYTES: usize = 64 * 1024;
const LOGICAL_LINES: usize = 4096;
const CELLS: usize = 65_536;
const LAYOUT_LINES: usize = 8192;
#[cfg(test)]
thread_local! { pub(crate) static PARSES: std::cell::Cell<usize> = const { std::cell::Cell::new(0) }; }

#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) struct Input<'a> {
    pub command: Option<&'a str>, pub output: &'a str, pub shell: bool,
    command_bytes: usize, output_bytes: usize, cut: u64, command_cut: u64,
}
#[derive(Clone)]
pub(crate) struct Source {
    command: Option<String>, output: String, shell: bool,
    command_bytes: usize, output_bytes: usize, cut: u64, command_cut: u64,
}
fn prefix(s: &str, n: usize) -> &str {
    let mut end = n.min(s.len());
    while !s.is_char_boundary(end) { end -= 1; }
    &s[..end]
}
pub(crate) fn input(item: &Value) -> Option<Input<'_>> {
    if item["type"] != "terminal" { return None; }
    let t = &item["transcript"];
    let output = t["output"].as_str()?;
    let raw_command = t["command"].as_str();
    let command = raw_command.map(|s| prefix(s, INPUT_BYTES));
    let remaining = INPUT_BYTES - command.map_or(0, str::len);
    Some(Input { command, output: prefix(output, remaining), shell: t["shell"] == true,
        command_bytes: raw_command.map_or(0, str::len), output_bytes: output.len(),
        cut: t["cut_bytes"].as_u64().unwrap_or(0), command_cut: t["command_cut_bytes"].as_u64().unwrap_or(0) })
}
impl Source {
    pub(crate) fn new(i: Input<'_>) -> Self {
        Self { command: i.command.map(String::from), output: i.output.into(), shell: i.shell,
            command_bytes: i.command_bytes, output_bytes: i.output_bytes, cut: i.cut, command_cut: i.command_cut }
    }
    pub(crate) fn input(&self) -> Input<'_> {
        Input { command: self.command.as_deref(), output: &self.output, shell: self.shell,
            command_bytes: self.command_bytes, output_bytes: self.output_bytes, cut: self.cut, command_cut: self.command_cut }
    }
    pub(crate) fn bytes(&self) -> usize { self.output.capacity() + self.command.as_ref().map_or(0, String::capacity) }
}

// Private layout tags: only palette roles and bold/dim, never terminal color values.
const TAGS: [[&str; 4]; 5] = [
    ["terminal:plain", "terminal:plain:b", "terminal:plain:d", "terminal:plain:bd"],
    ["terminal:error", "terminal:error:b", "terminal:error:d", "terminal:error:bd"],
    ["terminal:ok", "terminal:ok:b", "terminal:ok:d", "terminal:ok:bd"],
    ["terminal:warn", "terminal:warn:b", "terminal:warn:d", "terminal:warn:bd"],
    ["terminal:accent", "terminal:accent:b", "terminal:accent:d", "terminal:accent:bd"],
];
pub(crate) fn style(tag: &str) -> Option<(&'static str, bool, bool)> {
    for (role, tags) in TAGS.iter().enumerate() {
        if let Some(flags) = tags.iter().position(|t| *t == tag) {
            return Some((["plain", "error", "ok", "warn", "accent"][role], flags & 1 != 0, flags & 2 != 0));
        }
    }
    None
}
#[derive(Default)]
struct Sgr { role: usize, flags: usize }
impl Sgr {
    fn tag(&self) -> &'static str { TAGS[self.role][self.flags] }
    fn apply(&mut self, params: &str) {
        if !params.bytes().all(|b| b.is_ascii_digit() || b == b';' || b == b':') { return; }
        let mut parts = params.split(';').take(32);
        while let Some(p) = parts.next() {
            // Colon-form extended colors are one unsupported group, not SGR components.
            if p.contains(':') { continue; }
            let code = if p.is_empty() { Some(0) } else { p.parse::<u16>().ok() };
            match code {
                Some(0) => *self = Self::default(), Some(1) => self.flags |= 1,
                Some(2) => self.flags |= 2, Some(22) => self.flags = 0,
                Some(30 | 37 | 39 | 90 | 97) => self.role = 0,
                Some(31 | 91) => self.role = 1, Some(32 | 92) => self.role = 2,
                Some(33 | 93) => self.role = 3, Some(34..=36 | 94..=96) => self.role = 4,
                Some(38 | 48 | 58) => {
                    let n = match parts.next() { Some("2") => 3, Some("5") => 1, _ => break };
                    for _ in 0..n { parts.next(); }
                }
                _ => {}
            }
        }
    }
}
#[derive(Clone)]
struct Cell { text: String, tag: &'static str, continuation: bool }
impl Cell {
    fn blank() -> Self { Self { text: " ".into(), tag: TAGS[0][0], continuation: false } }
}
struct Screen { lines: Vec<Vec<Cell>>, cursor: usize, cells: usize, limited: bool, max_cells: usize, max_lines: usize }
impl Screen {
    fn new(max_cells: usize, max_lines: usize) -> Self {
        Self { lines: vec![Vec::new()], cursor: 0, cells: 0, limited: false, max_cells, max_lines }
    }
    fn clear(line: &mut [Cell], at: usize) {
        if at >= line.len() { return; }
        let mut lead = at;
        while lead > 0 && line[lead].continuation { lead -= 1; }
        let mut end = lead + 1;
        while end < line.len() && line[end].continuation { end += 1; }
        for cell in &mut line[lead..end] { *cell = Cell::blank(); }
    }
    fn put(&mut self, text: &str, tag: &'static str) {
        let width = text.width();
        let line = self.lines.last_mut().unwrap();
        if width == 0 {
            if self.cursor > 0 && self.cursor <= line.len() {
                let at = self.cursor - 1;
                let mut lead = at;
                while lead > 0 && line[lead].continuation { lead -= 1; }
                line[lead].text.push_str(text);
            }
            return;
        }
        let end = self.cursor.saturating_add(width);
        let added = end.saturating_sub(line.len());
        if self.cells.saturating_add(added) > self.max_cells { self.limited = true; return; }
        self.cells += added;
        line.resize_with(line.len().max(end), Cell::blank);
        for at in self.cursor..end { Self::clear(line, at); }
        line[self.cursor] = Cell { text: text.into(), tag, continuation: false };
        for cell in &mut line[self.cursor + 1..end] { *cell = Cell { text: String::new(), tag, continuation: true }; }
        self.cursor = end;
    }
    fn newline(&mut self) {
        if self.lines.len() == self.max_lines { self.limited = true; }
        else { self.lines.push(Vec::new()); self.cursor = 0; }
    }
    fn finish(self) -> (Vec<Line>, bool, usize) {
        let lines = self.lines.into_iter().map(|cells| {
            let mut line = Vec::new();
            for cell in cells.into_iter().filter(|c| !c.continuation) { push(&mut line, &cell.text, cell.tag); }
            line
        }).collect();
        (lines, self.limited, self.cells)
    }
}
fn push(line: &mut Line, text: &str, tag: &'static str) {
    if text.is_empty() { return; }
    if let Some((last, _)) = line.last_mut().filter(|(_, style)| *style == tag) { last.push_str(text); }
    else { line.push((text.into(), tag)); }
}

// Consume unsupported control strings completely; their contents are never ordinary text.
fn string_end(s: &str, start: usize, osc: bool) -> usize {
    let mut chars = s[start..].char_indices().peekable();
    while let Some((at, c)) = chars.next() {
        if c == '\u{9c}' || (osc && c == '\u{7}') { return start + at + c.len_utf8(); }
        if c == '\u{1b}' && chars.peek().is_some_and(|(_, next)| *next == '\\') {
            let (at, c) = chars.next().unwrap(); return start + at + c.len_utf8();
        }
    }
    s.len()
}
fn csi(s: &str, start: usize, sgr: &mut Sgr) -> usize {
    for (at, c) in s[start..].char_indices() {
        if ('@'..='~').contains(&c) {
            if c == 'm' { sgr.apply(&s[start..start + at]); }
            return start + at + c.len_utf8();
        }
    }
    s.len()
}
fn escape(s: &str, at: usize, sgr: &mut Sgr) -> Option<usize> {
    let c = s[at..].chars().next()?;
    let next = at + c.len_utf8();
    Some(match c {
        '\u{1b}' => {
            if next == s.len() { return Some(next); }
            let second = s[next..].chars().next().unwrap();
            let start = next + second.len_utf8();
            match second {
                '[' => csi(s, start, sgr), ']' => string_end(s, start, true),
                'P' | 'X' | '^' | '_' => string_end(s, start, false),
                _ => {
                    let mut end = next;
                    for (i, ch) in s[next..].char_indices() {
                        end = next + i + ch.len_utf8();
                        if !(' '..='/').contains(&ch) { break; }
                    }
                    end
                }
            }
        }
        '\u{9b}' => csi(s, next, sgr), '\u{9d}' => string_end(s, next, true),
        '\u{90}' | '\u{98}' | '\u{9e}' | '\u{9f}' => string_end(s, next, false),
        _ => return None,
    })
}
// Preserve recorded command whitespace: expanding a quoted tab would change a copied command.
fn command_text(s: &str) -> String {
    let mut out = String::new();
    let mut at = 0;
    let mut sgr = Sgr::default();
    while at < s.len() {
        if let Some(end) = escape(s, at, &mut sgr) { at = end; continue; }
        let c = s[at..].chars().next().unwrap();
        if !c.is_control() || matches!(c, '\n' | '\t') { out.push(c); }
        at += c.len_utf8();
    }
    out
}
fn project(s: &str, cells: usize, lines: usize) -> (Vec<Line>, bool, usize) {
    if lines == 0 { return (Vec::new(), !s.is_empty(), 0); }
    let mut screen = Screen::new(cells, lines);
    let mut sgr = Sgr::default();
    let mut at = 0;
    while at < s.len() && !screen.limited {
        let c = s[at..].chars().next().unwrap();
        let next = at + c.len_utf8();
        if let Some(end) = escape(s, at, &mut sgr) { at = end; continue; }
        match c {
            '\n' => { screen.newline(); at = next; }
            '\r' => { screen.cursor = 0; at = next; }
            '\u{8}' => { screen.cursor = screen.cursor.saturating_sub(1); at = next; }
            '\t' => {
                for _ in 0..(8 - screen.cursor % 8) { screen.put(" ", sgr.tag()); }
                at = next;
            }
            c if c.is_control() => at = next,
            _ => {
                let end = s[at..].char_indices().find(|(_, c)| c.is_control()).map_or(s.len(), |(i, _)| at + i);
                for g in s[at..end].graphemes(true) {
                    screen.put(g, sgr.tag());
                    if screen.limited { break; }
                }
                at = end;
            }
        }
    }
    screen.finish()
}
fn plain(lines: &[Line]) -> String {
    lines.iter().map(|l| l.iter().map(|(t, _)| t.as_str()).collect::<String>()).collect::<Vec<_>>().join("\n")
}
fn notice(text: String) -> Line { vec![(text, TAGS[3][0])] }

pub(crate) struct Parsed {
    pub command: Option<String>, pub output: String,
    lines: Vec<Line>, notices: Vec<Line>,
}
impl Parsed {
    pub(crate) fn new(i: Input<'_>) -> Self {
        #[cfg(test)]
        PARSES.with(|n| n.set(n.get() + 1));
        let command = i.command.map(command_text);
        let (mut command_lines, command_limit, command_cells) = command.as_deref()
            .map(|s| project(s, CELLS, LOGICAL_LINES)).unwrap_or((Vec::new(), false, 0));
        for (_, tag) in command_lines.iter_mut().flatten() { *tag = "dim"; }
        let (output_lines, output_limit, _) = project(i.output, CELLS - command_cells, LOGICAL_LINES - command_lines.len());
        let output = plain(&output_lines);
        let mut notices = Vec::new();
        let mut lines = command_lines;
        if i.shell && i.command.is_some() {
            if lines.is_empty() { lines.push(Vec::new()); }
            lines[0].insert(0, ("$ ".into(), "dim"));
        }
        if i.command_cut > 0 { notices.push(notice(format!("Command cut — {} bytes omitted", i.command_cut))); }
        if command_limit || i.command_bytes > i.command.map_or(0, str::len) {
            notices.push(notice("Command preview clipped".into()));
        }
        if !lines.is_empty() { lines.push(Vec::new()); }
        lines.extend(output_lines);
        if i.cut > 0 {
            notices.push(notice(format!("Output cut at {:.1} KB — {} bytes omitted", i.output_bytes as f64 / 1000.0, i.cut)));
        }
        if output_limit || i.output_bytes > i.output.len() { notices.push(notice("Output preview clipped".into())); }
        Self { command, output, lines, notices }
    }
    pub(crate) fn bytes(&self) -> usize {
        self.command.as_ref().map_or(0, String::capacity) + self.output.capacity()
            + (self.lines.capacity() + self.notices.capacity()) * std::mem::size_of::<Line>()
            + self.lines.iter().chain(&self.notices).map(|l| l.capacity() * std::mem::size_of::<Span>()
                + l.iter().map(|s| s.0.capacity()).sum::<usize>()).sum::<usize>()
    }
    /// Keep cut notices even when the visual layout needs an additional client limit.
    pub(crate) fn layout(&self, width: u16) -> (Vec<Line>, Vec<&'static str>) {
        let (footer, footer_joins, _) = wrap(&self.notices, width, LAYOUT_LINES);
        let (mut lines, mut joins, limited) = wrap(&self.lines, width, LAYOUT_LINES - footer.len());
        if limited {
            let (warning, warning_joins, _) = wrap(&[notice("View clipped".into())], width, LAYOUT_LINES);
            let keep = LAYOUT_LINES - footer.len() - warning.len();
            lines.truncate(keep); joins.truncate(keep);
            lines.extend(warning); joins.extend(warning_joins);
        }
        lines.extend(footer); joins.extend(footer_joins);
        (lines, joins)
    }
}

/// Cell wrapping is presentation only: joins retain source LF versus visual wrap boundaries.
fn wrap(lines: &[Line], width: u16, limit: usize) -> (Vec<Line>, Vec<&'static str>, bool) {
    let width = usize::from(width.max(1));
    let mut out = Vec::new();
    let mut joins = Vec::new();
    for line in lines {
        let mut row = Vec::new();
        let mut used = 0;
        let mut join = "\n";
        for (text, tag) in line {
            for g in text.graphemes(true) {
                let cells = g.width().min(width);
                if used > 0 && used + cells > width {
                    if out.len() == limit { return (out, joins, true); }
                    out.push(std::mem::take(&mut row)); joins.push(join); join = ""; used = 0;
                }
                push(&mut row, if g.width() > width { "…" } else { g }, tag); used += cells;
            }
        }
        if out.len() == limit { return (out, joins, true); }
        out.push(row); joins.push(join);
    }
    (out, joins, false)
}

pub(crate) fn actions(item: &Value) -> Value {
    let Some(i) = input(item) else { return Value::Array(Vec::new()); };
    let parts = if i.command.is_some() { vec!["command", "output"] } else { vec!["output"] };
    Value::Array(parts.into_iter().map(|part| serde_json::json!({"text":format!("Copy {part}"),
        "label":format!("Copy {part}"),"command":"client.copy","args":{"part":part}})).collect())
}

#[cfg(test)]
#[path = "transcript_tests.rs"]
mod tests;
