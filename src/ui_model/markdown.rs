//! Formatted text rows (`format: "markdown"`, feature `markdown`, D29; `research/rich-text-and-composer.md`): a small
//! fixed markdown subset laid out into styled lines, the same in every client (`tests/fixtures/client/markdown.json`).
//!
//! Subset: headings, paragraphs, lists, bold/italic, code, links, quotes, rules and pipe tables. Unsupported
//! syntax stays literal. Tags are palette roles/attributes, not colours; see the shared fixture for exact layout.
//! Link tags are presentation only: the model does not retain destinations or cause effects.

use unicode_segmentation::UnicodeSegmentation;
use unicode_width::UnicodeWidthStr;

/// One styled piece of a line.
pub type Span = (String, &'static str);
pub type Line = Vec<Span>;

enum Block {
    Heading(String), Para(String), Item { level: usize, marker: String, text: String },
    Code(Vec<String>), Quote(Vec<String>), Rule, Table(Table), Blank,
}

#[derive(Clone, Copy)]
enum Align { Left, Center, Right }

struct Table {
    rows: Vec<Vec<String>>,
    align: Vec<Align>,
    source: Vec<String>,
}

fn width(s: &str) -> usize { s.width() }

fn parse(text: &str) -> Vec<Block> {
    let mut blocks: Vec<Block> = Vec::new();
    let mut para: Option<String> = None;
    let mut in_item = false;
    let source = text.replace('\r', "").replace('\t', "    ");
    let mut lines = source.split('\n').peekable();
    let flush = |para: &mut Option<String>, blocks: &mut Vec<Block>| if let Some(p) = para.take() { blocks.push(Block::Para(p)); };
    while let Some(line) = lines.next() {
        let trimmed = line.trim_start();
        if trimmed.starts_with("```") {
            flush(&mut para, &mut blocks);
            let mut code = Vec::new();
            for l in lines.by_ref() { if l.trim_start().starts_with("```") { break; } code.push(l.to_string()); }
            blocks.push(Block::Code(code));
            in_item = false;
            continue;
        }
        if line.trim().is_empty() {
            flush(&mut para, &mut blocks);
            if !matches!(blocks.last(), Some(Block::Blank) | None) { blocks.push(Block::Blank); }
            in_item = false;
            continue;
        }
        if line.trim() == "---" {
            flush(&mut para, &mut blocks);
            blocks.push(Block::Rule);
            in_item = false;
            continue;
        }
        if let Some(quote) = quote_line(line) {
            flush(&mut para, &mut blocks);
            let mut quoted = vec![quote.to_string()];
            while let Some(next) = lines.peek().and_then(|l| quote_line(l)) {
                quoted.push(next.to_string());
                lines.next();
            }
            blocks.push(Block::Quote(quoted));
            in_item = false;
            continue;
        }
        if let Some(header) = table_cells(line) {
            if let Some(align) = lines.peek().and_then(|l| table_alignment(l)).filter(|a| a.len() == header.len()) {
                flush(&mut para, &mut blocks);
                let mut source = vec![line.to_string(), lines.next().unwrap().to_string()];
                let mut rows = vec![header];
                while let Some(cells) = lines.peek().and_then(|l| table_cells(l)) {
                    source.push(lines.next().unwrap().to_string());
                    rows.push(cells);
                }
                blocks.push(Block::Table(Table { rows, align, source }));
                in_item = false;
                continue;
            }
        }
        let hashes = line.chars().take_while(|c| *c == '#').count();
        if (1..=6).contains(&hashes) && line[hashes..].starts_with(' ') {
            flush(&mut para, &mut blocks);
            blocks.push(Block::Heading(line[hashes..].trim().to_string()));
            in_item = false;
            continue;
        }
        let indent = line.len() - trimmed.len();
        let marker = if trimmed.starts_with("- ") || trimmed.starts_with("* ") { Some(("•".to_string(), 2)) } else {
            let digits = trimmed.chars().take_while(|c| c.is_ascii_digit()).count();
            ((1..=9).contains(&digits) && trimmed[digits..].starts_with(". ")).then(|| (format!("{}.", &trimmed[..digits]), digits + 2))
        };
        if let Some((marker, len)) = marker {
            flush(&mut para, &mut blocks);
            blocks.push(Block::Item { level: (indent / 2).min(4), marker, text: trimmed[len..].trim().to_string() });
            in_item = true;
            continue;
        }
        if in_item && indent >= 2 {
            if let Some(Block::Item { text, .. }) = blocks.last_mut() { text.push(' '); text.push_str(line.trim()); }
            continue;
        }
        in_item = false;
        match para.as_mut() { Some(p) => { p.push(' '); p.push_str(line.trim()); } None => para = Some(line.trim().to_string()) }
    }
    flush(&mut para, &mut blocks);
    blocks
}

fn quote_line(line: &str) -> Option<&str> {
    line.trim_start().strip_prefix('>').map(|s| s.strip_prefix(' ').unwrap_or(s))
}

/// Pipe cells with optional outer pipes. Escaped pipes and pipes in inline code stay within a cell.
fn table_cells(line: &str) -> Option<Vec<String>> {
    let mut cells = Vec::new();
    let mut cell = String::new();
    let mut chars = line.trim().chars().peekable();
    let mut code = false;
    let mut pipes = 0;
    while let Some(c) = chars.next() {
        match c {
            c if c.is_control() => {},
            '\\' if chars.peek() == Some(&'|') => { cell.push(chars.next().unwrap()); }
            '`' => { code = !code; cell.push(c); }
            '|' if !code => { cells.push(cell.trim().to_string()); cell.clear(); pipes += 1; }
            _ => cell.push(c),
        }
    }
    cells.push(cell.trim().to_string());
    if pipes == 0 { return None; }
    if line.trim().starts_with('|') { cells.remove(0); }
    if line.trim().ends_with('|') && cells.last().is_some_and(String::is_empty) { cells.pop(); }
    (!cells.is_empty()).then_some(cells)
}

fn table_alignment(line: &str) -> Option<Vec<Align>> {
    table_cells(line)?.into_iter().map(|s| {
        let dashes = s.strip_prefix(':').unwrap_or(&s);
        let dashes = dashes.strip_suffix(':').unwrap_or(dashes);
        if dashes.len() < 3 || !dashes.bytes().all(|c| c == b'-') { return None; }
        Some(if s.ends_with(':') { if s.starts_with(':') { Align::Center } else { Align::Right } } else { Align::Left })
    }).collect()
}

fn bold(style: &'static str) -> &'static str {
    match style {
        "h" | "hi" => style,
        "i" | "bi" => "bi",
        "dim" | "db" => "db",
        "di" | "dbi" => "dbi",
        _ => "b",
    }
}

fn italic(style: &'static str) -> &'static str {
    match style { "h" | "hi" => "hi", "b" | "bi" => "bi", "dim" | "di" => "di", "db" | "dbi" => "dbi", _ => "i" }
}

fn is_bold(style: &str) -> bool { matches!(style, "h" | "hi" | "b" | "bi" | "db" | "dbi") }
fn is_italic(style: &str) -> bool { matches!(style, "i" | "hi" | "bi" | "di" | "dbi") }

fn inline_role(role: &'static str, current: &str) -> &'static str {
    match (role, is_bold(current), is_italic(current)) {
        ("c", true, true) => "cbi", ("c", true, false) => "cb", ("c", false, true) => "ci",
        ("link", true, true) => "linkbi", ("link", true, false) => "linkb", ("link", false, true) => "linki",
        _ => role,
    }
}

fn spans_text(spans: &[Span]) -> String { spans.iter().map(|s| s.0.as_str()).collect() }
fn spans_width(spans: &[Span]) -> usize { width(&spans_text(spans)) }

/// Keep whole graphemes and measure each candidate with the same string-width semantics as table padding.
/// Scalar widths do not add up for emoji presentation/ZWJ sequences. The ellipsis uses the cut run's style.
/// Also used by the TUI's inline folds to clip styled text without splitting presentation sequences.
pub(crate) fn cut_cell(spans: Line, w: usize) -> Line {
    let text = spans_text(&spans);
    if width(&text) <= w { return spans; }
    let mut end = 0;
    for (i, grapheme) in text.grapheme_indices(true) {
        let next = i + grapheme.len();
        if width(&format!("{}…", &text[..next])) > w { break; }
        end = next;
    }
    let mut out = Vec::new();
    let mut consumed = 0;
    let mut ellipsis_style = "";
    for (text, style) in spans {
        ellipsis_style = style;
        let keep = end.saturating_sub(consumed).min(text.len());
        if keep > 0 { out.push((text[..keep].to_string(), style)); }
        if keep < text.len() { break; }
        consumed += text.len();
    }
    out.push(("…".into(), ellipsis_style));
    merge(out)
}

fn table_lines(table: Table, w: usize) -> Vec<Line> {
    let n = table.align.len();
    // Three content cells and two padding cells per column; separators only between columns.
    if w < 6 * n - 1 {
        return table.source.into_iter().map(|s| vec![(s, "")]).collect();
    }
    let rows: Vec<Vec<Line>> = table.rows.iter().enumerate().map(|(r, cells)| {
        (0..n).map(|c| inline(cells.get(c).map(String::as_str).unwrap_or(""), if r == 0 { "b" } else { "" })).collect()
    }).collect();
    let mut widths: Vec<usize> = (0..n).map(|c| rows.iter().map(|r| spans_width(&r[c])).max().unwrap_or(0).max(3)).collect();
    let budget = w + 1 - 3 * n;
    // Stable ties: the leftmost widest column shrinks first. At most the pane width remains.
    let mut total: usize = widths.iter().sum();
    while total > budget {
        let col = (0..n).max_by_key(|&c| (widths[c], std::cmp::Reverse(c))).unwrap();
        widths[col] -= 1;
        total -= 1;
    }
    let mut out = Vec::new();
    for (r, cells) in rows.into_iter().enumerate() {
        let mut line = Vec::new();
        for (c, spans) in cells.into_iter().enumerate() {
            if c > 0 { line.push(("│".into(), "border")); }
            let shown = cut_cell(spans, widths[c]);
            let spare = widths[c].saturating_sub(spans_width(&shown));
            let left = match table.align[c] { Align::Left => 0, Align::Center => spare / 2, Align::Right => spare };
            line.push((" ".repeat(left + 1), ""));
            line.extend(shown);
            line.push((" ".repeat(spare - left + 1), ""));
        }
        out.push(merge(line));
        if r == 0 {
            let rule = widths.iter().map(|w| "─".repeat(w + 2)).collect::<Vec<_>>().join("┼");
            out.push(vec![(rule, "border")]);
        }
    }
    out
}

/// Basic inline links (no titles/images); balanced parentheses within a destination are allowed.
fn inline_link(s: &str) -> Option<(&str, usize)> {
    if !s.starts_with('[') { return None; }
    let label_end = s.find("](").filter(|n| *n > 1)?;
    let dest_start = label_end + 2;
    let mut depth = 1;
    for (i, c) in s[dest_start..].char_indices() {
        match c {
            '(' => depth += 1,
            ')' => {
                depth -= 1;
                if depth == 0 { return (i > 0).then_some((&s[1..label_end], dest_start + i + 1)); }
            }
            c if c.is_whitespace() => return None,
            _ => {}
        }
    }
    None
}

/// Find an italic closer without mistaking an inner bold delimiter for it.
fn italic_end(s: &str, marker: char) -> Option<usize> {
    let mut pos = 1;
    let mut bold = false;
    while pos < s.len() {
        let offset = s[pos..].find(marker)?;
        let i = pos + offset;
        if marker == '*' && s[i..].starts_with("**") {
            if bold && s[i..].starts_with("***") { return Some(i + 2); }
            bold = !bold;
            pos = i + 2;
        } else {
            return (i > 1).then_some(i);
        }
    }
    None
}

/// Inline runs when closed; unmatched/unsupported syntax stays literal. Code remains opaque.
fn inline(s: &str, plain: &'static str) -> Vec<Span> { inline_depth(s, plain, 0) }

fn inline_depth(s: &str, plain: &'static str, depth: usize) -> Vec<Span> {
    // A row is untrusted live content. Deeply nested delimiters degrade literally rather than growing the stack.
    if depth >= 16 { return vec![(s.to_string(), plain)]; }
    let mut out: Vec<Span> = Vec::new();
    let mut buf = String::new();
    let mut rest = s;
    while let Some(c) = rest.chars().next() {
        if rest.starts_with('`') {
            if let Some(j) = rest[1..].find('`') {
                if !buf.is_empty() { out.push((std::mem::take(&mut buf), plain)); }
                out.push((rest[1..1 + j].to_string(), inline_role("c", plain)));
                rest = &rest[2 + j..];
                continue;
            }
        }
        if rest.starts_with("***") {
            if let Some(j) = rest[3..].find("***").filter(|j| *j > 0) {
                if !buf.is_empty() { out.push((std::mem::take(&mut buf), plain)); }
                out.extend(inline_depth(&rest[3..3 + j], italic(bold(plain)), depth + 1));
                rest = &rest[6 + j..];
                continue;
            }
        }
        if rest.starts_with("**") {
            if let Some(j) = rest[2..].find("**").filter(|j| *j > 0) {
                // In **bold *italic*** the first star of the closing run belongs to the inner italic.
                let j = if rest[2 + j..].starts_with("***") && rest[2..2 + j].matches('*').count() % 2 == 1 { j + 1 } else { j };
                if !buf.is_empty() { out.push((std::mem::take(&mut buf), plain)); }
                out.extend(inline_depth(&rest[2..2 + j], bold(plain), depth + 1));
                rest = &rest[4 + j..];
                continue;
            }
        }
        if matches!(c, '*' | '_') && !rest.starts_with("**") {
            // Do not turn the underscores within an identifier into emphasis.
            let boundary = c != '_' || buf.chars().last().is_none_or(|p| !p.is_alphanumeric());
            if let Some(end) = italic_end(rest, c).filter(|_| boundary) {
                if !buf.is_empty() { out.push((std::mem::take(&mut buf), plain)); }
                out.extend(inline_depth(&rest[1..end], italic(plain), depth + 1));
                rest = &rest[end + 1..];
                continue;
            }
        }
        // Images are outside this subset; do not accidentally render their alt text as a link.
        if let Some((_, consumed)) = rest.strip_prefix('!').and_then(inline_link) {
            buf.push_str(&rest[..consumed + 1]);
            rest = &rest[consumed + 1..];
            continue;
        }
        if let Some((label, consumed)) = inline_link(rest) {
            if !buf.is_empty() { out.push((std::mem::take(&mut buf), plain)); }
            out.push((label.to_string(), inline_role("link", plain)));
            rest = &rest[consumed..];
            continue;
        }
        if rest.starts_with("https://") || rest.starts_with("http://") {
            let end = rest.find(|c: char| c.is_whitespace() || matches!(c, '`' | '<' | '>' | '|' | '\'' | '"')).unwrap_or(rest.len());
            if let Some(link) = super::links::find_all(&rest[..end]).first().filter(|l| l.start == 0) {
                if !buf.is_empty() { out.push((std::mem::take(&mut buf), plain)); }
                let len = link.text.len();
                out.push((link.text.clone(), inline_role("link", plain)));
                rest = &rest[len..];
                continue;
            }
        }
        buf.push(c);
        rest = &rest[c.len_utf8()..];
    }
    if !buf.is_empty() { out.push((buf, plain)); }
    out
}

/// Greedy word wrap of styled runs at `w` cells. Words glued without whitespace (`x`, then `,`) stay together;
/// a word wider than the line breaks by characters. A space between two words of one style keeps that style.
fn wrap(spans: &[Span], w: usize) -> Vec<Line> {
    let w = w.max(1);
    // Units: words glued without whitespace, each a list of (text, style).
    let mut units: Vec<Vec<Span>> = Vec::new();
    let mut space = true;
    for (text, style) in spans {
        let mut word = String::new();
        for c in text.chars() {
            if c.is_whitespace() {
                if !word.is_empty() { push_word(&mut units, std::mem::take(&mut word), style, space); }
                space = true;
            } else { word.push(c); }
        }
        if !word.is_empty() { push_word(&mut units, word, style, space); space = false; }
    }
    let mut out: Vec<Line> = Vec::new();
    let mut line: Line = Vec::new();
    let mut used = 0;
    for unit in units {
        let uw: usize = unit.iter().map(|(t, _)| width(t)).sum();
        if used > 0 && used + 1 + uw > w { out.push(std::mem::take(&mut line)); used = 0; }
        if used > 0 {
            let prev = line.last().map(|s| s.1).unwrap_or("");
            line.push((" ".into(), if prev == unit[0].1 { prev } else { "" }));
            used += 1;
        }
        for (text, style) in unit {
            for c in text.chars() {
                let cw = width(c.encode_utf8(&mut [0; 4]));
                if used + cw > w && used > 0 { out.push(std::mem::take(&mut line)); used = 0; }
                line.push((c.to_string(), style));
                used += cw;
            }
        }
    }
    if !line.is_empty() || out.is_empty() { out.push(line); }
    out.into_iter().map(merge).collect()
}

fn push_word(units: &mut Vec<Vec<Span>>, word: String, style: &'static str, space: bool) {
    match units.last_mut() { Some(u) if !space => u.push((word, style)), _ => units.push(vec![(word, style)]) }
}

fn merge(line: Line) -> Line {
    let mut out: Line = Vec::new();
    for (t, s) in line {
        match out.last_mut() { Some(last) if last.1 == s => last.0.push_str(&t), _ => out.push((t, s)) }
    }
    out
}

/// The text's lines at `width` cells. Blocks are separated by one empty line, except items of one list.
pub fn lines(text: &str, width_cells: usize) -> Vec<Line> {
    let w = width_cells.max(1);
    let mut out: Vec<Line> = Vec::new();
    let mut prev_item = false;
    let mut gap = false;
    for block in parse(text) {
        if let Block::Blank = block { gap = true; continue; }
        let is_item = matches!(block, Block::Item { .. });
        if !out.is_empty() && (gap || !(prev_item && is_item)) { out.push(Vec::new()); }
        gap = false;
        prev_item = is_item;
        match block {
            Block::Heading(t) => out.extend(wrap(&inline(&t, "h"), w)),
            Block::Para(t) => out.extend(wrap(&inline(&t, ""), w)),
            Block::Item { level, marker, text } => {
                let prefix = format!("{}{} ", "  ".repeat(level), marker);
                let pw = width(&prefix);
                for (n, mut l) in wrap(&inline(&text, ""), w.saturating_sub(pw).max(1)).into_iter().enumerate() {
                    l.insert(0, (if n == 0 { prefix.clone() } else { " ".repeat(pw) }, ""));
                    out.push(merge(l));
                }
            }
            Block::Quote(quoted) => for text in quoted {
                // A tiny pane can show the bar but not the quote's body.
                if w <= 2 { out.push(vec![("│".into(), "dim")]); continue; }
                for mut line in wrap(&inline(&text, "dim"), w - 2) {
                    line.insert(0, ("│ ".into(), "dim"));
                    out.push(merge(line));
                }
            },
            Block::Rule => out.push(vec![("─".repeat(w), "border")]),
            Block::Table(table) => out.extend(table_lines(table, w)),
            Block::Code(code) => for l in code {
                let shown = format!("  {l}");
                out.push(vec![(if width(&shown) > w { cut(&shown, w) } else { shown }, "pre")]);
            },
            Block::Blank => {}
        }
    }
    out
}

fn cut(s: &str, w: usize) -> String {
    let mut out = String::new();
    let mut used = 0;
    for c in s.chars() {
        let cw = width(c.encode_utf8(&mut [0; 4]));
        if used + cw > w.saturating_sub(1) { break; }
        out.push(c);
        used += cw;
    }
    out + "…"
}
