//! Mouse selection over the panel's rendered cells, not its source markup or hidden rows.
use ratatui::{buffer::Buffer, layout::{Position, Rect}, style::Modifier};
use super::scrollback::{Pos, Selection};

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Text {
    pub lines: Vec<Line>,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Line {
    /// Panel row identity and visual line within it; lets unrelated rows grow above a selection.
    pub row: String,
    pub part: u16,
    pub rect: Rect,
    pub cells: Vec<(u16, String)>,
    /// Separator from the preceding rendered line: newline, wrapping space, or a split word.
    pub join: &'static str,
}

impl Text {
    pub fn capture(&mut self, buf: &Buffer, rect: Rect, join: &'static str) {
        let rect=rect.intersection(buf.area);
        if rect.width == 0 || rect.height == 0 { return; }
        let mut cells = Vec::new();
        let mut x = rect.x;
        while x < rect.right() {
            let symbol = buf[(x, rect.y)].symbol().to_string();
            let width = unicode_width::UnicodeWidthStr::width(symbol.as_str()).max(1) as u16;
            cells.push((x, symbol));
            x = x.saturating_add(width);
        }
        while cells.last().is_some_and(|(_, s)| s == " ") { cells.pop(); }
        self.lines.push(Line { row: String::new(), part: 0, rect, cells, join });
        self.lines.sort_by_key(|line| (line.rect.y, line.rect.x));
    }

    pub fn identify(&mut self, rect: Rect, row: &str, skip: u16) {
        for line in self.lines.iter_mut().filter(|line| line.rect.y >= rect.y && line.rect.y < rect.bottom()) {
            line.row = row.into();
            line.part = skip.saturating_add(line.rect.y - rect.y);
        }
    }

    /// A right-aligned live control covers the tail of a previously drawn row.
    pub fn cover_tail(&mut self, area: Rect) {
        for line in self.lines.iter_mut().filter(|line| line.rect.y >= area.y && line.rect.y < area.bottom()) {
            if area.x < line.rect.right() {
                line.rect.width = area.x.saturating_sub(line.rect.x);
                line.cells.retain(|(x, _)| *x < area.x);
                while line.cells.last().is_some_and(|(_, s)| s == " ") { line.cells.pop(); }
            }
        }
        self.lines.retain(|line| line.rect.width > 0);
    }

    pub fn position(&self, pos: Position, clamp: bool) -> Option<Pos> {
        let (row, line) = if clamp {
            self.lines.iter().enumerate().min_by_key(|(_, l)| l.rect.y.abs_diff(pos.y))?
        } else {
            self.lines.iter().enumerate().find(|(_, l)| l.rect.contains(pos))?
        };
        Some(Pos { row, col: pos.x.clamp(line.rect.x, line.rect.right().saturating_sub(1)) })
    }

    pub fn selected(&self, sel: &Selection) -> String {
        let (a, b) = sel.ordered();
        let mut out = String::new();
        for (row, line) in self.lines.iter().enumerate().take(b.row + 1).skip(a.row) {
            if row > a.row { out.push_str(line.join); }
            for (col, symbol) in &line.cells {
                // Include the whole glyph when either end lands on a wide cell's continuation.
                let end = col.saturating_add(unicode_width::UnicodeWidthStr::width(symbol.as_str()).max(1) as u16 - 1);
                if (row > a.row || end >= a.col) && (row < b.row || *col <= b.col) { out.push_str(symbol); }
            }
        }
        out
    }

    pub fn widen(&self, sel: &mut Selection) {
        use super::scrollback::Unit;
        let span = |p: Pos| {
            let Some(line) = self.lines.get(p.row) else { return (p, p) };
            match sel.unit {
                Unit::Cell => (p, p),
                Unit::Word => {
                    let Some(at) = line.cells.iter().rposition(|(col, _)| *col <= p.col) else { return (p, p) };
                    let class = |i: usize| super::scrollback::class(line.cells[i].1.chars().next().unwrap_or(' '));
                    let (mut start, mut end) = (at, at);
                    if class(at) != 2 {
                        while start > 0 && class(start - 1) == class(at) { start -= 1; }
                        while end + 1 < line.cells.len() && class(end + 1) == class(at) { end += 1; }
                    }
                    (Pos { col: line.cells[start].0, ..p }, Pos { col: line.cells[end].0, ..p })
                }
                Unit::Line => {
                    let (mut start, mut end) = (p.row, p.row);
                    while start > 0 && self.lines[start].join != "\n" { start -= 1; }
                    while end + 1 < self.lines.len() && self.lines[end + 1].join != "\n" { end += 1; }
                    (Pos { row: start, col: 0 }, Pos { row: end, col: u16::MAX })
                }
            }
        };
        let forward = sel.anchor <= sel.head;
        let (a0, a1) = span(sel.anchor);
        let (h0, h1) = span(sel.head);
        if forward { sel.anchor = a0; sel.head = h1; } else { sel.anchor = a1; sel.head = h0; }
    }

    pub fn highlight(&self, buf: &mut Buffer, sel: &Selection) {
        if !sel.dragged && sel.unit == super::scrollback::Unit::Cell { return; }
        for (row, line) in self.lines.iter().enumerate() {
            for (col, symbol) in &line.cells {
                let width = unicode_width::UnicodeWidthStr::width(symbol.as_str()).max(1) as u16;
                if (0..width).any(|dx| sel.contains(Pos { row, col: col + dx })) {
                    for dx in 0..width.min(line.rect.right().saturating_sub(*col)) {
                        // Toggle rather than insert: a keyboard-selected row may already be reversed.
                        if let Some(cell)=buf.cell_mut((*col + dx,line.rect.y)){cell.modifier.toggle(Modifier::REVERSED);}
                    }
                }
            }
        }
    }
}

#[derive(Clone)]
pub struct Selected {
    pub text: Text,
    pub range: Selection,
    pub detail: bool,
    pub view: String,
}

impl Selected {
    /// Validate only the rows touched by the gesture, then refresh its unselected surroundings so a drag
    /// can extend into newly published text. Coordinates, cells and wrapping joins are the copy contract.
    /// Animation is decoration: retain the captured spinner glyph instead of changing the selection.
    pub fn refresh(&mut self, current: &Text, spinners: &[(u16, u16)]) -> bool {
        // A scrollbar may consume previously blank trailing cells without moving any selected text.
        let same_row = |a: &Line, b: &Line| a.rect.x == b.rect.x && if a.row.is_empty() || b.row.is_empty() {
            a.rect.y == b.rect.y
        } else { a.row == b.row && a.part == b.part };
        let mut current = current.clone();
        for line in &mut current.lines {
            let old = self.text.lines.iter().find(|old| same_row(old, line));
            for (x, symbol) in &mut line.cells {
                if spinners.contains(&(*x, line.rect.y)) {
                    if let Some(old) = old.and_then(|old| old.cells.iter().find(|(col, _)| col == x).map(|(_, s)| s))
                        .filter(|old| crate::ui_model::spinner::FRAMES.contains(&old.as_str())) {
                        *symbol = old.clone();
                    }
                }
            }
        }
        let (a, b) = self.range.ordered();
        let Some(old) = self.text.lines.get(a.row..=b.row) else { return false };
        let Some(start) = current.lines.iter().position(|line| same_row(line, &old[0])) else { return false };
        let Some(new) = current.lines.get(start..start + old.len()) else { return false };
        if !old.iter().zip(new).enumerate().all(|(i, (old, new))|
            same_row(old, new) && old.cells == new.cells && (i == 0 || old.join == new.join)) { return false; }
        self.range.anchor.row = start + self.range.anchor.row - a.row;
        self.range.head.row = start + self.range.head.row - a.row;
        self.text = current;
        true
    }
}

/// Wrapping joins paragraphs with newlines, words with spaces, and split long words without added blanks.
pub fn wrapped_joins(text: &str, width: u16) -> Vec<&'static str> {
    let mut joins = Vec::new();
    for paragraph in text.split('\n') {
        let normalized = paragraph.split_whitespace().collect::<Vec<_>>().join(" ");
        let lines = super::panel::wrap_text(paragraph, width);
        let mut rest = normalized.as_str();
        for (i, line) in lines.iter().enumerate() {
            joins.push(if i == 0 { "\n" } else if rest.starts_with(' ') { " " } else { "" });
            rest = rest.trim_start().strip_prefix(line).unwrap_or("");
        }
    }
    joins
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Arc;
    use serde_json::json;
    use super::super::{icons::Icons, panel, theme::Palette};

    fn rendered(value: serde_json::Value, width: u16) -> Text {
        let mut buf = Buffer::empty(Rect::new(0, 0, width, 24));
        panel::render(&mut buf, Rect::new(0, 0, width, 24), &Arc::new(value), &mut panel::State::default(), false, &Palette::default(), &Icons::new(None, false), None).text
    }

    fn all(text: &Text) -> String {
        text.selected(&Selection { anchor: Pos::default(), head: Pos { row: text.lines.len() - 1, col: u16::MAX }, dragged: true, ..Default::default() })
    }

    #[test]
    fn rendered_message_cards_and_frames_omit_chrome_and_join_wrapped_paragraphs() {
        for extra in [json!({}), json!({"look":"card"}), json!({"look":"card","frame":true})] {
            let mut item = json!({"type":"message","title":"Pi","body":"alpha beta gamma delta\nnext paragraph"});
            item.as_object_mut().unwrap().extend(extra.as_object().unwrap().clone());
            let text = rendered(json!({"items":[item]}), 18);
            assert_eq!(all(&text), "Pi\nalpha beta gamma delta\nnext paragraph");
        }
        let text = rendered(json!({"items":[{"type":"text","wrap":true,"text":"longlonglongword alpha\nnew line"}]}), 8);
        assert_eq!(all(&text), "longlonglongword alpha\nnew line");
        let text = rendered(json!({"items":[{"type":"text","format":"markdown","text":"**bold** and `code`\n\n- bullet"}]}), 30);
        let shown = all(&text);
        assert!(shown.contains("bold and code"), "{shown:?}");
        assert!(!shown.contains("**") && !shown.contains('`'), "copies rendered markdown, not its source");
    }

    #[test]
    fn markdown_table_selection_copies_aligned_rendered_cells_not_source_override() {
        let source = "| Left | Right |\n| --- | ---: |\n| **a** | [b](https://example.org) |";
        let text = rendered(json!({"items":[{"type":"text","format":"markdown","text":source,"copy":"source override"}]}), 30);
        assert_eq!(all(&text), " Left │ Right\n──────┼───────\n a    │     b");
    }

    #[test]
    fn wide_and_combining_cells_reverse_drags_words_and_lines() {
        let text = rendered(json!({"items":[{"type":"text","text":"界 e\u{301} /tmp/a.txt"},{"type":"text","text":"next"}]}), 30);
        let mut range = Selection { anchor: Pos { row: 1, col: 3 }, head: Pos { row: 0, col: 1 }, dragged: true, ..Default::default() };
        assert_eq!(text.selected(&range), "界 e\u{301} /tmp/a.txt\nnext");
        range = Selection { anchor: Pos { row: 0, col: 8 }, head: Pos { row: 0, col: 8 }, unit: super::super::scrollback::Unit::Word, ..Default::default() };
        text.widen(&mut range);
        assert_eq!(text.selected(&range), "/tmp/a.txt");
        range.unit = super::super::scrollback::Unit::Line;
        text.widen(&mut range);
        assert_eq!(text.selected(&range), "界 e\u{301} /tmp/a.txt");
        let text = rendered(json!({"items":[{"type":"text","wrap":true,"text":"alpha beta gamma"}]}), 8);
        let mut range = Selection { anchor: Pos { row: 1, col: 1 }, head: Pos { row: 1, col: 1 }, unit: super::super::scrollback::Unit::Line, ..Default::default() };
        text.widen(&mut range);
        assert_eq!(text.selected(&range), "alpha beta gamma");
    }
}
