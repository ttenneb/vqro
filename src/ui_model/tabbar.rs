//! Tab bar labels (core-protocol.md "Tab bar"). The look is the tabs extension's choice, stored in the shared
//! setting `doc/settings/tabs`: `{numbers: "subscript"|"superscript"|"plain"|"none", position: "after"|"before",
//! chips: bool}`. Missing means the default (subscript numbers after the name, chips); an unknown `numbers` value
//! reads as `plain`, an unknown `position` as `after`, a non-boolean `chips` as the default. Colours stay with the client's palette: active chip `tab_active`/`tab_active_text` (bold),
//! inactive chip `surface` with `muted` text, the gap and the rest of the row `tab_bar`.
use serde_json::{json, Value};

pub const ENTRY: &str = "doc/settings/tabs";
const SUBSCRIPT: [char; 10] = ['₀', '₁', '₂', '₃', '₄', '₅', '₆', '₇', '₈', '₉'];
const SUPERSCRIPT: [char; 10] = ['⁰', '¹', '²', '³', '⁴', '⁵', '⁶', '⁷', '⁸', '⁹'];

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Numbers { Subscript, Superscript, Plain, None }

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Style { pub numbers: Numbers, pub before: bool, pub chips: bool }

impl Default for Style {
    fn default() -> Self { Style { numbers: Numbers::Subscript, before: false, chips: true } }
}

impl Style {
    /// From the setting's value (or None when absent).
    pub fn from_setting(value: Option<&Value>) -> Style {
        let mut style = Style::default();
        let Some(v) = value.filter(|v| v.is_object()) else { return style };
        style.numbers = match v.get("numbers").and_then(Value::as_str) {
            None => style.numbers,
            Some("subscript") => Numbers::Subscript,
            Some("superscript") => Numbers::Superscript,
            Some("none") => Numbers::None,
            Some(_) => Numbers::Plain,
        };
        style.before = v.get("position").and_then(Value::as_str) == Some("before");
        if let Some(chips) = v.get("chips").and_then(Value::as_bool) { style.chips = chips; }
        style
    }

    /// The tab's number (1-based) in this style; empty for `none`.
    pub fn number(&self, n: usize) -> String {
        let digits = n.to_string();
        match self.numbers {
            Numbers::Subscript => digits.chars().map(|d| SUBSCRIPT[d.to_digit(10).unwrap() as usize]).collect(),
            Numbers::Superscript => digits.chars().map(|d| SUPERSCRIPT[d.to_digit(10).unwrap() as usize]).collect(),
            Numbers::Plain => digits,
            Numbers::None => String::new(),
        }
    }

    /// The label text for tab `index` (0-based), padding included. After the name (default): ` zsh₁ `, ` zsh¹ `,
    /// ` zsh 1 `. Before it: ` ₁ zsh `, ` ¹zsh `, ` 1 zsh `, or the flat ` 1:zsh ` when chips are off and numbers
    /// are plain. No number: ` zsh `.
    pub fn label(&self, index: usize, title: &str) -> String {
        let number = self.number(index + 1);
        if number.is_empty() { return format!(" {title} "); }
        if !self.before {
            let joiner = if self.numbers == Numbers::Plain { " " } else { "" };
            return format!(" {title}{joiner}{number} ");
        }
        let joiner = match (self.numbers, self.chips) {
            (Numbers::Superscript, _) => "",
            (Numbers::Plain, false) => ":",
            _ => " ",
        };
        format!(" {number}{joiner}{title} ")
    }

    /// Cells between two labels: one with chips, none for the flat bar.
    pub fn gap(&self) -> usize { if self.chips { 1 } else { 0 } }
}

/// Renderer-independent description of a tab bar (conformance): labels, the active index, the gap and chips.
pub fn describe(setting: Option<&Value>, titles: &[&str], active: usize) -> Value {
    let style = Style::from_setting(setting);
    json!({"labels": titles.iter().enumerate().map(|(i, t)| style.label(i, t)).collect::<Vec<_>>(),
           "active": active, "gap": style.gap(), "chips": style.chips})
}

/// One drawn chip in strip-local cells. A tab has `index`; an overflow has `hidden` tabs and reads `+N`.
#[derive(Debug, Clone, PartialEq, Eq, serde::Serialize)]
pub struct Chip { pub index: Option<usize>, pub hidden: usize, pub x: usize, pub width: usize }

/// Keep a contiguous window containing the active tab, with counted overflow chips on either side.
/// Widths include labels and marks (measured by the renderer). Prefer earlier neighbours, then later ones;
/// if even one label is too long, clip only that active label. At tiny widths the active cell wins over
/// overflow indicators that cannot fit. No off-screen or zero-width chip is returned.
pub fn layout(widths: &[usize], active: usize, width: usize, gap: usize) -> Vec<Chip> {
    if widths.is_empty() || width == 0 { return Vec::new(); }
    let active = active.min(widths.len() - 1);
    let marker = |count: usize| if count == 0 { 0 } else { count.to_string().len() + 1 };
    let extent = |start: usize, end: usize, sum: usize| {
        let chips = end - start + usize::from(start > 0) + usize::from(end < widths.len());
        sum.saturating_add(marker(start)).saturating_add(marker(widths.len() - end))
            .saturating_add(gap.saturating_mul(chips.saturating_sub(1)))
    };
    let all = widths.iter().fold(0usize, |sum, w| sum.saturating_add((*w).max(1)));
    let (mut start, mut end, mut sum) = (active, active + 1, widths[active].max(1));
    if extent(0, widths.len(), all) <= width { start = 0; end = widths.len(); }
    else {
        while start > 0 {
            let next = sum.saturating_add(widths[start - 1].max(1));
            if extent(start - 1, end, next) > width { break; }
            start -= 1; sum = next;
        }
        while end < widths.len() {
            let next = sum.saturating_add(widths[end].max(1));
            if extent(start, end + 1, next) > width { break; }
            end += 1; sum = next;
        }
    }
    let mut before = marker(start);
    let mut after = marker(widths.len() - end);
    let reserved = |before: usize, after: usize| before.saturating_add(after)
        .saturating_add(gap.saturating_mul(usize::from(before > 0) + usize::from(after > 0)));
    if reserved(before, after) >= width { after = 0; }
    if reserved(before, after) >= width { before = 0; }
    let mut chips = Vec::new();
    let mut x = 0usize;
    if before > 0 { chips.push(Chip { index: None, hidden: start, x, width: before }); x = before.saturating_add(gap); }
    for (i, natural) in widths.iter().enumerate().take(end).skip(start) {
        let cells = if i == active { (*natural).max(1).min(width - reserved(before, after)) } else { (*natural).max(1) };
        chips.push(Chip { index: Some(i), hidden: 0, x, width: cells }); x = x.saturating_add(cells).saturating_add(gap);
    }
    if after > 0 { chips.push(Chip { index: None, hidden: widths.len() - end, x, width: after }); }
    chips
}

/// A resource's reported command, preserving unknown versus known default input.
pub fn command_label(resource: &Value) -> &str {
    match resource["argv"].as_array() {
        Some(argv) => argv.first().and_then(Value::as_str).unwrap_or("default shell"),
        None => "unknown command",
    }
}

/// Longest program title a tab shows, in characters; longer ones end in `…`.
pub const PROGRAM_TITLE_MAX: usize = 24;

/// The name a tab shows. With the setting's `program_titles` (default on), a tab that still has its automatic name
/// (the command of the one terminal it shows, as `tabs.open` named it)
/// shows that program's own title (`resource.title`, from OSC 0/2) instead, so shell tabs don't all read `zsh`.
/// Renamed tabs and named resources keep their names. `resource` is the resource of the tab's only view, if any.
/// Derived on every draw, never written back (titles change too often for transactions).
pub fn tab_title(setting: Option<&Value>, title: &str, resource: Option<&Value>) -> String {
    let on = setting.and_then(|s| s.get("program_titles")).and_then(Value::as_bool).unwrap_or(true);
    let Some(r) = resource.filter(|_| on) else { return title.to_string() };
    let program = r["title"].as_str().map(str::trim).filter(|t| !t.is_empty());
    let named = r["name"].as_str().is_some_and(|n| !n.is_empty());
    let command = Some(command_label(r).rsplit('/').next().unwrap_or("unknown command"));
    match (program, named, command) {
        (Some(program), false, Some(command)) if title == command => {
            if program.chars().count() > PROGRAM_TITLE_MAX {
                program.chars().take(PROGRAM_TITLE_MAX - 1).chain(['…']).collect()
            } else {
                program.to_string()
            }
        }
        _ => title.to_string(),
    }
}

/// A tab's lifecycle hint (core-protocol.md "Tab bar"): the tabs extension sets `state` to `ended` (its programs all
/// ended) or `gone` (one was removed); clients draw such a tab dim, title unchanged. Unknown values: no hint.
pub fn tab_state(tab: &Value) -> Option<&'static str> {
    match tab["state"].as_str() {
        Some("ended") => Some("ended"),
        Some("gone") => Some("gone"),
        _ => None,
    }
}

/// Marks on inactive tabs, most urgent first (the setting's `marks`, default off).
pub const MARKS: [&str; 4] = ["blocked", "error", "done", "activity"];

/// What a client remembers about a resource when its tab is shown: `{title}` (the program title), for `activity`.
pub fn seen_of(resource: &Value) -> Value {
    json!({"title": resource["title"]})
}

/// The finish a resource update reaches: `done` or `error` when its status state turns into it (from `old`, the
/// record before the update, or none). Clients latch it from every resource event until the resource's tab is shown,
/// because a backend may report `done` only for a moment (herdr-core clears the status when the reporting command
/// returns to the shell), so a client that looked only when drawing could miss it.
pub fn reached(old: Option<&Value>, new: &Value) -> Option<&'static str> {
    let was = old.and_then(|o| o["status"]["state"].as_str());
    match new["status"]["state"].as_str() {
        Some("done") if was != Some("done") => Some("done"),
        Some("error") if was != Some("error") => Some("error"),
        _ => None,
    }
}

/// The more urgent of two latched finishes (`error` over `done`).
pub fn latch(held: Option<&'static str>, new: &'static str) -> &'static str {
    if held == Some("error") { "error" } else { new }
}

/// The mark an inactive tab shows (with the setting's `marks` on), from its resources now, what they were when the
/// tab was last shown (`seen`, one `seen_of` per resource, null when never seen) and the finish each reached since
/// (`reached`, latched by `reached`/`latch`, null for none): `blocked` while any agent there waits for you; `error`
/// or `done` when one reached it since; `activity` when a program title changed since. The most urgent wins
/// (`MARKS`). Derived on draw, never written (core-protocol.md "Tab bar").
pub fn tab_mark(setting: Option<&Value>, now: &[&Value], seen: &[&Value], reached: &[Option<&str>]) -> Option<&'static str> {
    if setting.and_then(|s| s.get("marks")).and_then(Value::as_bool) != Some(true) {
        return None;
    }
    let mark = |i: usize, r: &Value| -> Option<&'static str> {
        if r["status"]["state"].as_str() == Some("blocked") {
            return Some("blocked");
        }
        match reached.get(i).copied().flatten() {
            Some("error") => return Some("error"),
            Some("done") => return Some("done"),
            _ => {}
        }
        let was = seen.get(i).copied().unwrap_or(&Value::Null);
        (!was.is_null() && r["title"].is_string() && r["title"] != was["title"]).then_some("activity")
    };
    now.iter().enumerate().filter_map(|(i, r)| mark(i, r)).min_by_key(|m| MARKS.iter().position(|x| x == m))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn active_window_is_contiguous_bounded_and_counts_each_hidden_side() {
        for n in 1..32 { for gap in [0, 1] { for width in 1..90 {
            let widths: Vec<_> = (0..n).map(|i| 3 + (i * 7) % 29).collect();
            for active in [0, n / 2, n - 1] {
                let chips = layout(&widths, active, width, gap);
                let shown: Vec<_> = chips.iter().filter_map(|c| c.index).collect();
                assert!(shown.contains(&active));
                assert!(shown.windows(2).all(|w| w[0] + 1 == w[1]));
                assert!(chips.iter().all(|c| c.width > 0 && c.x + c.width <= width));
                assert!(chips.windows(2).all(|c| c[0].x + c[0].width + gap == c[1].x));
                for c in chips.iter().filter(|c| c.index.is_none()) {
                    assert_eq!(c.hidden, if c.x == 0 { shown[0] } else { n - shown.last().unwrap() - 1 });
                    assert_eq!(c.width, format!("+{}", c.hidden).len());
                }
                for c in chips.iter().filter(|c| c.index.is_some_and(|i| i != active)) {
                    assert_eq!(c.width, widths[c.index.unwrap()]);
                }
            }
        } } }
    }

    #[test]
    fn recovery_tabs_at_40_and_80_keep_first_middle_and_last_active() {
        let widths = [13, 13, 13, 14, 14];
        for active in [0, 2, 3, 4] {
            let wide = layout(&widths, active, 80, 1);
            assert_eq!(wide.iter().filter_map(|c| c.index).collect::<Vec<_>>(), (0..5).collect::<Vec<_>>());
            let narrow = layout(&widths, active, 40, 1);
            assert_eq!(narrow.iter().find(|c| c.index == Some(active)).unwrap().width, widths[active]);
        }
        let recovery = layout(&widths, 3, 40, 1);
        assert_eq!(recovery.iter().map(|c| c.index).collect::<Vec<_>>(), [None, Some(2), Some(3), None]);
        assert_eq!(recovery.first().unwrap().hidden, 2);
        assert_eq!(recovery.last().unwrap().hidden, 1);
    }

    #[test]
    fn empty_tiny_long_and_invalid_active_stay_in_bounds() {
        assert!(layout(&[], 0, 40, 1).is_empty());
        assert!(layout(&[30], 0, 0, 1).is_empty());
        for width in 1..20 {
            let chips = layout(&[100, 100, 100], 1, width, 1);
            assert!(chips.iter().any(|c| c.index == Some(1) && c.width > 0));
            assert!(chips.iter().all(|c| c.x + c.width <= width));
        }
        assert_eq!(layout(&[100], usize::MAX, 40, 1), [Chip { index: Some(0), hidden: 0, x: 0, width: 40 }]);
        assert_eq!(layout(&[0], 0, 1, 1)[0].width, 1);
    }
}
