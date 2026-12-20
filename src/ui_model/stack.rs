//! Stack allocation and visible-input decisions, without rendering or extension policy.
//! Language-neutral conformance: tests/fixtures/client/stack.json.
use serde_json::Value;

/// Cross-language exact offset ceiling; products use checked wider arithmetic.
pub const MAX_EXTENT: u64 = (1 << 53) - 1;
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Child {
    pub title: u64,
    pub body_start: u64,
    pub body_rows: u64,
    pub handle: Option<u64>,
    /// Includes a following gap, if any. Useful for visible-range indexing.
    pub end: u64,
}
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Allocation {
    pub children: Vec<Child>,
    pub extent: u64,
    pub width: u64,
    pub overflow: bool,
    pub max_scroll: u64,
}
fn add(a: u64, b: u64) -> Result<u64, &'static str> {
    a.checked_add(b)
        .filter(|n| *n <= MAX_EXTENT)
        .ok_or("Stack extent exceeds exact integer range")
}

/// `rows` excludes the pinned two-row heading; `columns` precedes the optional one-column rail.
/// Expanded defaults true, size defaults weight 1, minimum defaults 1. Never squash for overflow.
pub fn allocate(entries: &[Value], rows: u64, columns: u64) -> Result<Allocation, &'static str> {
    if rows > MAX_EXTENT || columns > MAX_EXTENT {
        return Err("Stack viewport exceeds exact integer range");
    }
    let mut bodies = Vec::with_capacity(entries.len());
    let mut weights = Vec::with_capacity(entries.len());
    let mut base = 0;
    let mut total_weight = 0;
    for (i, entry) in entries.iter().enumerate() {
        base = add(base, 1)?; // title
        if entry["expanded"] == false {
            bodies.push(0);
            weights.push(0);
            continue;
        }
        let min = match entry.get("min_rows") {
            None => 1,
            Some(v) => v
                .as_u64()
                .filter(|n| (1..=65535).contains(n))
                .ok_or("invalid Stack minimum")?,
        };
        let (body, weight) = match entry.get("size") {
            Some(v) if v.is_object() => (
                u64::from(super::split::cells(v).ok_or("invalid Stack fixed size")?).max(min),
                0,
            ),
            Some(v) => (
                min,
                v.as_u64()
                    .filter(|n| (1..=10000).contains(n))
                    .ok_or("invalid Stack weight")?,
            ),
            None => (min, 1),
        };
        bodies.push(body);
        weights.push(weight);
        total_weight = add(total_weight, weight)?;
        base = add(base, body)?;
        base = add(base, if i + 1 < entries.len() { 2 } else { 1 })?; // handle + optional gap
    }
    if total_weight > 0 {
        let remaining = rows.saturating_sub(base);
        let mut cumulative = 0;
        let mut used = 0;
        for (body, weight) in bodies.iter_mut().zip(weights) {
            cumulative = add(cumulative, weight)?;
            let end =
                (u128::from(remaining) * u128::from(cumulative) / u128::from(total_weight)) as u64;
            *body = add(*body, end - used)?;
            used = end;
        }
    }
    let mut at = 0;
    let mut children = Vec::with_capacity(entries.len());
    for (i, (entry, body)) in entries.iter().zip(bodies).enumerate() {
        let title = at;
        let body_start = add(at, 1)?;
        let handle = if entry["expanded"] == false {
            None
        } else {
            Some(add(body_start, body)?)
        };
        at = match handle {
            None => body_start,
            Some(h) => add(h, if i + 1 < entries.len() { 2 } else { 1 })?,
        };
        children.push(Child {
            title,
            body_start,
            body_rows: body,
            handle,
            end: at,
        });
    }
    let overflow = at > rows;
    Ok(Allocation {
        children,
        extent: at,
        width: columns.saturating_sub(u64::from(overflow)),
        overflow,
        max_scroll: at.saturating_sub(rows),
    })
}

impl Allocation {
    /// Index range intersecting the list viewport. No transcript walk or virtual framebuffer.
    pub fn visible(&self, scroll: u64, rows: u64) -> std::ops::Range<usize> {
        let start = scroll.min(self.max_scroll);
        if rows == 0 {
            return 0..0;
        }
        let end = start.saturating_add(rows);
        let first = self.children.partition_point(|child| child.end <= start);
        let last = self.children.partition_point(|child| child.title < end);
        first..last
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum InputDecision {
    Forward,
    RevealConsume,
    RefuseCannotFit,
}
/// Booleans are measured from the painted, clipped SAME occurrence, never from logical focus alone.
/// A terminal's `surface` means the entire logical screen; a composer's its entire active viewport/rules.
/// A missing cursor declaration is None, not a guessed visible cursor. Recovery input bypasses this decision.
pub fn input_decision(
    label: bool,
    warnings: bool,
    surface: bool,
    cursor: Option<bool>,
    fits: bool,
) -> InputDecision {
    if !fits {
        InputDecision::RefuseCannotFit
    } else if label && warnings && surface && cursor != Some(false) {
        InputDecision::Forward
    } else {
        InputDecision::RevealConsume
    }
}

/// Producer-to-title-slot facts; the renderer always uses its one fixed status-dot glyph.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TitleStatus {
    pub title: String,
    pub status: String,
    pub style: String,
}
pub fn title_status(entry: &Value, view: &Value, resource: &Value) -> TitleStatus {
    let title = entry["title"]
        .as_str()
        .or_else(|| view["title"].as_str())
        .unwrap_or("")
        .to_owned();
    let (status, style) = if view["kind"] == "terminal" {
        if resource["available"] == false || resource["stale"] == true {
            ("unavailable", "error")
        } else if resource["available"] == true && resource["state"] == "live" {
            ("running", "accent")
        } else if resource["state"] == "finished" {
            ("exited", "dim")
        } else {
            ("", "dim")
        }
    } else if view["kind"] == "panel" {
        let text = view["title_right"].as_str().unwrap_or("");
        let style = match view["title_right_style"].as_str() {
            Some(
                style @ ("plain" | "bold" | "dim" | "muted" | "warn" | "error" | "ok" | "accent"
                | "heading" | "control" | "link" | "info" | "you" | "agent"
                | "other_agent" | "changed"),
            ) if !text.is_empty() => style,
            _ => "dim",
        };
        (text, style)
    } else {
        ("", "dim")
    };
    TitleStatus {
        title,
        status: status.to_owned(),
        style: style.to_owned(),
    }
}

/// Wide, signed screen coordinates keep scrolled logical rectangles separate from physical terminal cells.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Rect {
    pub x: i64,
    pub y: i64,
    pub width: u64,
    pub height: u64,
}
impl Rect {
    fn right(self) -> i128 {
        i128::from(self.x) + i128::from(self.width)
    }
    fn bottom(self) -> i128 {
        i128::from(self.y) + i128::from(self.height)
    }
    pub fn contains(self, other: Rect) -> bool {
        self.width > 0
            && self.height > 0
            && other.width > 0
            && other.height > 0
            && other.x >= self.x
            && other.y >= self.y
            && other.right() <= self.right()
            && other.bottom() <= self.bottom()
    }
    pub fn intersection(self, other: Rect) -> Rect {
        let x = self.x.max(other.x);
        let y = self.y.max(other.y);
        Rect {
            x,
            y,
            width: (self.right().min(other.right()) - i128::from(x)).max(0) as u64,
            height: (self.bottom().min(other.bottom()) - i128::from(y)).max(0) as u64,
        }
    }
}
/// Feasibility of translating the complete required context into the ancestor intersection; no resizing.
pub fn context_fits(
    clips: &[Rect],
    label: Rect,
    warnings: &[Rect],
    surface: Rect,
    cursor: Option<Rect>,
) -> bool {
    let Some(visible) = clips.iter().copied().reduce(Rect::intersection) else {
        return false;
    };
    let required: Vec<_> = [label, surface]
        .into_iter()
        .chain(warnings.iter().copied())
        .chain(cursor)
        .collect();
    if required.iter().any(|r| r.width == 0 || r.height == 0) {
        return false;
    }
    let x = required.iter().map(|r| r.x).min().unwrap();
    let y = required.iter().map(|r| r.y).min().unwrap();
    let right = required.iter().map(|r| r.right()).max().unwrap();
    let bottom = required.iter().map(|r| r.bottom()).max().unwrap();
    right - i128::from(x) <= i128::from(visible.width)
        && bottom - i128::from(y) <= i128::from(visible.height)
}
/// Every ancestor clips; a child rectangle alone is not evidence that its input context was painted.
pub fn clipped_input_decision(
    clips: &[Rect],
    label: Rect,
    warnings: &[Rect],
    surface: Rect,
    cursor: Option<Rect>,
    fits: bool,
) -> InputDecision {
    let visible = clips.iter().copied().reduce(Rect::intersection);
    let fits = fits && context_fits(clips, label, warnings, surface, cursor);
    input_decision(
        visible.is_some_and(|v| v.contains(label)),
        visible.is_some_and(|v| warnings.iter().all(|r| v.contains(*r))),
        visible.is_some_and(|v| v.contains(surface)),
        cursor.map(|r| visible.is_some_and(|v| v.contains(r))),
        fits,
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn shared_allocation_and_guard_cases() {
        let fixtures: Value =
            serde_json::from_str(include_str!("../../tests/fixtures/client/stack.json")).unwrap();
        for case in fixtures["allocation"].as_array().unwrap() {
            let entries = if let Some(entries) = case["entries"].as_array() {
                entries.clone()
            } else {
                vec![
                    case["repeat"]["entry"].clone();
                    case["repeat"]["count"].as_u64().unwrap() as usize
                ]
            };
            let a = allocate(
                &entries,
                case["rows"].as_u64().unwrap(),
                case["columns"].as_u64().unwrap(),
            )
            .unwrap();
            let expected = &case["expected"];
            for (key, actual) in [
                ("extent", a.extent),
                ("width", a.width),
                ("max_scroll", a.max_scroll),
            ] {
                assert_eq!(json!(actual), expected[key], "{}: {key}", case["name"]);
            }
            assert_eq!(a.overflow, expected["overflow"].as_bool().unwrap());
            if expected.get("body_rows").is_some() {
                assert_eq!(
                    json!(a.children.iter().map(|c| c.body_rows).collect::<Vec<_>>()),
                    expected["body_rows"],
                    "{}",
                    case["name"]
                );
                assert_eq!(
                    json!(a.children.iter().map(|c| c.title).collect::<Vec<_>>()),
                    expected["title_rows"]
                );
                assert_eq!(
                    json!(a.children.iter().map(|c| c.handle).collect::<Vec<_>>()),
                    expected["handle_rows"]
                );
            } else {
                assert_eq!(
                    json!(a.children.last().unwrap().title),
                    expected["last_title"]
                );
                assert_eq!(
                    json!(a.children.last().unwrap().handle),
                    expected["last_handle"]
                );
            }
            assert!(a.visible(a.max_scroll, case["rows"].as_u64().unwrap()).end <= entries.len());
        }
        for case in fixtures["visibility"].as_array().unwrap() {
            let decision = input_decision(
                case["label"].as_bool().unwrap(),
                case["warnings"].as_bool().unwrap(),
                case["surface"].as_bool().unwrap(),
                case["cursor"].as_bool(),
                case["fits"].as_bool().unwrap(),
            );
            let name = match decision {
                InputDecision::Forward => "forward",
                InputDecision::RevealConsume => "reveal-consume",
                InputDecision::RefuseCannotFit => "refuse-cannot-fit",
            };
            assert_eq!(name, case["expected"], "{}", case["name"]);
        }
    }
    #[test]
    fn shared_status_and_ancestor_clipping_cases() {
        let f: Value =
            serde_json::from_str(include_str!("../../tests/fixtures/client/stack.json")).unwrap();
        for case in f["title_status"].as_array().unwrap() {
            let status = title_status(&case["entry"], &case["view"], &case["resource"]);
            assert_eq!(
                json!({"title":status.title,"status":status.status,"style":status.style}),
                case["expected"],
                "{}",
                case["name"]
            );
        }
        fn rect(v: &Value) -> Rect {
            Rect {
                x: v[0].as_i64().unwrap(),
                y: v[1].as_i64().unwrap(),
                width: v[2].as_u64().unwrap(),
                height: v[3].as_u64().unwrap(),
            }
        }
        for case in f["clipping"].as_array().unwrap() {
            let clips: Vec<_> = case["clips"].as_array().unwrap().iter().map(rect).collect();
            let warnings: Vec<_> = case["warnings"]
                .as_array()
                .unwrap()
                .iter()
                .map(rect)
                .collect();
            let cursor = case.get("cursor").filter(|v| !v.is_null()).map(rect);
            assert_eq!(
                context_fits(
                    &clips,
                    rect(&case["label"]),
                    &warnings,
                    rect(&case["surface"]),
                    cursor
                ),
                case["fits"].as_bool().unwrap(),
                "{}",
                case["name"]
            );
            let decision = clipped_input_decision(
                &clips,
                rect(&case["label"]),
                &warnings,
                rect(&case["surface"]),
                cursor,
                case["fits"].as_bool().unwrap(),
            );
            let name = match decision {
                InputDecision::Forward => "forward",
                InputDecision::RevealConsume => "reveal-consume",
                InputDecision::RefuseCannotFit => "refuse-cannot-fit",
            };
            assert_eq!(name, case["expected"], "{}", case["name"]);
        }
    }

    #[test]
    fn window_expansion_never_mutates_shared_defaults() {
        let f: Value =
            serde_json::from_str(include_str!("../../tests/fixtures/client/stack.json")).unwrap();
        let shared = f["local_expansion"]["entries"].as_array().unwrap();
        for window in f["local_expansion"]["windows"].as_array().unwrap() {
            let mut local = shared.clone();
            for entry in &mut local {
                if let Some(expanded) = window["overrides"].get(entry["id"].as_str().unwrap()) {
                    entry["expanded"] = expanded.clone();
                }
            }
            let a = allocate(&local, 40, 80).unwrap();
            assert_eq!(
                json!(a.children.iter().map(|c| c.body_rows).collect::<Vec<_>>()),
                window["body_rows"]
            );
        }
        let restored = allocate(shared, 40, 80).unwrap();
        assert_eq!(
            json!(
                restored
                    .children
                    .iter()
                    .map(|c| c.body_rows)
                    .collect::<Vec<_>>()
            ),
            f["local_expansion"]["restored_after_deletion"]["body_rows"]
        );
    }

    #[test]
    fn checked_offsets_and_visible_ranges() {
        assert!(allocate(&[], MAX_EXTENT + 1, 80).is_err());
        let a = allocate(&vec![json!({"size":{"cells":65535}}); 128], 40, 80).unwrap();
        assert_eq!(a.visible(0, 40), 0..1);
        assert_eq!(a.visible(a.max_scroll, 40), 127..128);
        assert_eq!(a.visible(0, 0), 0..0);
    }
}
