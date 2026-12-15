//! Generic split-axis cell allocation; see core-protocol.md, Split sizes.
use serde_json::{json, Value};

pub fn cells(size: &Value) -> Option<u16> {
    let n = size.as_object().filter(|o| o.len() == 1)?.get("cells")?.as_u64()?;
    (1..=65535).contains(&n).then_some(n as u16)
}

/// Divide an integer budget by cumulative floors: exact sum, deterministic child-order rounding.
fn shares(weights: &[u64], budget: u64) -> Vec<u64> {
    let total: u64 = weights.iter().sum();
    let mut used = 0;
    let mut cumulative = 0;
    weights.iter().map(|w| {
        cumulative += w;
        let end = if total == 0 { 0 } else { budget * cumulative / total };
        let n = end - used;
        used = end;
        n
    }).collect()
}

/// Fixed children shrink before flexible children lose their three-cell minimum. Borders count.
/// Ratio-only renderers retain their historical rounding; this function is used for mixed splits.
pub fn lengths(sizes: &[Value], span: u16) -> Vec<u16> {
    if sizes.is_empty() { return vec![]; }
    let fixed: Vec<_> = sizes.iter().map(cells).collect();
    let base: Vec<u64> = fixed.iter().map(|n| u64::from(n.unwrap_or(3).min(3))).collect();
    let minimum: u64 = base.iter().sum();
    let span = u64::from(span);
    if span < minimum {
        if span < sizes.len() as u64 {
            return (0..sizes.len()).map(|i| if (i as u64) < span { 1 } else { 0 }).collect();
        }
        let slack: Vec<_> = base.iter().map(|n| n - 1).collect();
        return shares(&slack, span - sizes.len() as u64).iter().map(|n| (n + 1) as u16).collect();
    }
    let capacity: Vec<_> = fixed.iter().zip(&base).map(|(n, b)| n.map(|n| u64::from(n) - b).unwrap_or(0)).collect();
    let available = span - minimum;
    let fixed_budget = available.min(capacity.iter().sum());
    let mut out: Vec<_> = base.iter().zip(shares(&capacity, fixed_budget)).map(|(b, extra)| b + extra).collect();
    let remaining = available - fixed_budget;
    let flexible: Vec<_> = sizes.iter().zip(&fixed).map(|(s, f)| if f.is_some() { 0 } else { s.as_u64().unwrap_or(1).clamp(1, 10_000) }).collect();
    if flexible.iter().any(|n| *n > 0) {
        let mut budget = remaining + base.iter().zip(&fixed).filter(|(_, f)| f.is_none()).map(|(n, _)| n).sum::<u64>();
        let mut weights = flexible;
        loop {
            let allotted = shares(&weights, budget);
            let small: Vec<_> = weights.iter().zip(&allotted).enumerate().filter_map(|(i, (w, n))| (*w > 0 && *n < 3).then_some(i)).collect();
            if small.is_empty() {
                for (i, n) in allotted.into_iter().enumerate().filter(|(i, _)| weights[*i] > 0) { out[i] = n; }
                break;
            }
            for i in small { out[i] = 3; budget -= 3; weights[i] = 0; }
        }
    } else if let Some(last) = out.last_mut() {
        *last += remaining;
    }
    out.into_iter().map(|n| n as u16).collect()
}

/// A drag records physical cells for fixed children; flexible entries remain ratio weights.
/// Preserve all untouched requested fixed widths, notably a temporarily shrunken child in a narrow window.
pub fn resized(sizes: &[Value], drawn: &[u16], divider: usize) -> Vec<Value> {
    drawn.iter().enumerate().map(|(i, n)| match sizes.get(i).and_then(cells) {
        Some(_) if i == divider || i == divider + 1 => json!({"cells": (*n).max(1)}),
        Some(_) => sizes[i].clone(),
        None => json!((*n).max(1)),
    }).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn shared_fixed_split_allocation() {
        let doc: Value = serde_json::from_str(include_str!("../../tests/fixtures/client/split-sizes.json")).unwrap();
        for c in doc["cases"].as_array().unwrap() {
            assert_eq!(json!(lengths(c["sizes"].as_array().unwrap(), c["span"].as_u64().unwrap() as u16)), c["want"], "{}", c["name"]);
        }
    }

    #[test]
    fn drag_keeps_fixed_entries_and_unrelated_requests() {
        let sizes = vec![json!({"cells": 30}), json!(1), json!({"cells": 100})];
        assert_eq!(resized(&sizes, &[36, 44, 20], 0), vec![json!({"cells":36}), json!(44), json!({"cells":100})]);
    }

    #[test]
    fn no_child_disappears_if_the_span_can_hold_them() {
        let sizes = vec![json!({"cells":1}), json!(5), json!({"cells":65535}), json!(1)];
        for span in 4..300 {
            let got = lengths(&sizes, span);
            assert_eq!(got.iter().sum::<u16>(), span);
            assert!(got.iter().all(|n| *n > 0));
        }
    }
}
