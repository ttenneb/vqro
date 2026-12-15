//! Optional client-local row/badge animation. No workspace writes or per-frame publications.
use std::borrow::Cow;
use std::time::{Duration, Instant};
use serde_json::Value;

pub const FRAMES: [&str; 10] = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"];
pub const PERIOD: Duration = Duration::from_millis(100);

/// An absolute deadline avoids event traffic either advancing or starving animation.
#[derive(Default)]
pub struct Clock {
    pub frame: usize,
    pub deadline: Option<Instant>,
}
impl Clock {
    pub fn visible(&mut self, visible: bool, now: Instant) {
        self.deadline = if visible { Some(self.deadline.unwrap_or(now + PERIOD)) } else { None };
    }
    /// Only the client's timer calls this; drawing and incoming events never advance a frame.
    pub fn tick(&mut self, now: Instant) -> bool {
        if !self.deadline.is_some_and(|at| now >= at) { return false; }
        self.frame = (self.frame + 1) % FRAMES.len();
        self.deadline = Some(now + PERIOD);
        true
    }
}

pub fn requested(item: &Value) -> bool {
    item["spinner"] == true || item["badges"].as_array().is_some_and(|badges| badges.iter().any(|b| b["spinner"] == true))
}

/// Render-only labels, preserving the published text, source-copy and row identity. Clients without the
/// feature simply render the original labels. Measuring uses frame zero (all frames are one cell wide).
pub fn labels(item: &Value, frame: usize) -> Cow<'_, Value> {
    if !requested(item) { return Cow::Borrowed(item); }
    let mut out = item.clone();
    let glyph = FRAMES[frame % FRAMES.len()];
    if item["spinner"] == true {
        let key = if item["type"] == "message" { "title" } else { "text" };
        let text = item[key].as_str().or(item["text"].as_str()).unwrap_or("");
        out[key] = format!("{glyph} {text}").into();
    }
    if let Some(badges) = out["badges"].as_array_mut() {
        for badge in badges {
            if badge["spinner"] == true {
                if let Some(text) = badge["text"].as_str() { badge["text"] = format!("{glyph} {text}").into(); }
            }
        }
    }
    Cow::Owned(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn spinner_advances_only_on_visible_client_ticks_and_idle_has_no_deadline() {
        let now = Instant::now();
        let mut clock = Clock::default();
        assert_eq!(clock.deadline, None);
        assert!(!clock.tick(now + PERIOD));
        clock.visible(true, now);
        let first = clock.deadline;
        for _ in 0..20 { clock.visible(true, now + PERIOD / 2); }
        assert_eq!(clock.frame, 0);
        assert_eq!(clock.deadline, first, "redraw/event traffic cannot reset the timer");
        assert!(!clock.tick(now + PERIOD / 2));
        assert!(clock.tick(now + PERIOD));
        assert_eq!(FRAMES[clock.frame], "⠙");
        clock.visible(false, now + PERIOD);
        assert_eq!(clock.deadline, None, "hidden/offscreen spinner has no wakeups");
        assert!(!clock.tick(now + PERIOD * 10));
        assert_eq!(clock.frame, 1);
    }

    #[test]
    fn spinner_labels_preserve_source_and_static_fallback() {
        let item = json!({"text":"Working", "spinner":true, "copy":"source", "style":"agent"});
        assert_eq!(labels(&item, 0)["text"], "⠋ Working");
        assert_eq!(labels(&item, 1)["text"], "⠙ Working");
        assert_eq!(labels(&item, 1)["style"], "agent");
        assert_eq!(labels(&item, 1)["copy"], "source");
        assert_eq!(item["text"], "Working");
    }
}
