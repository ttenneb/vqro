//! Renderer-independent panel body layout. Rows retain at most the two widths used by a
//! viewport (with/without its scrollbar); scrolling and spinner ticks do not parse markdown.
use std::sync::{Arc, Mutex};
use serde_json::Value;
use unicode_width::UnicodeWidthStr;
use super::{markdown, panel::kind};

#[cfg(test)]
thread_local! { pub(crate) static LAYOUTS: std::cell::Cell<usize> = const { std::cell::Cell::new(0) }; }

#[derive(Default)]
pub(crate) struct Cache(Mutex<Cached>);
#[derive(Default)]
struct Cached {
    source: Option<Source>,
    widths: Vec<(u16, Arc<Vec<markdown::Line>>)>,
}
struct Source { text: String, markdown: bool, wrap: bool }
fn source(item: &Value) -> (&str, bool, bool) {
    let message = kind(item) == "message";
    let text = if message { item["body"].as_str().or(item["text"].as_str()) } else { item["text"].as_str() }.unwrap_or("");
    (text, item["format"] == "markdown", message || item["wrap"] == true)
}
impl Cache {
    #[cfg(test)]
    fn retained_bytes(&self) -> usize {
        let cached = self.0.lock().unwrap();
        cached.source.as_ref().map_or(0, |s| s.text.capacity()) + cached.widths.iter()
            .map(|(_, lines)| lines.iter().flatten().map(|(text, _)| text.capacity()).sum::<usize>()).sum::<usize>()
    }

    pub(crate) fn lines(&self, item: &Value, width: u16) -> Arc<Vec<markdown::Line>> {
        let (text, markdown, wrap) = source(item);
        let mut cached = self.0.lock().unwrap();
        if !cached.source.as_ref().is_some_and(|s| s.text == text && s.markdown == markdown && s.wrap == wrap) {
            cached.source = Some(Source { text: text.into(), markdown, wrap });
            cached.widths.clear();
        }
        if let Some((_, lines)) = cached.widths.iter().find(|(w, _)| *w == width) { return lines.clone(); }
        #[cfg(test)]
        LAYOUTS.with(|n| n.set(n.get() + 1));
        let lines = Arc::new(if markdown { super::markdown::lines(text, width as usize) }
            else if wrap { wrap_text(text, width).into_iter().map(|line| vec![(line, "")]).collect() }
            else { vec![vec![(text.into(), "")]] });
        if cached.widths.len() == 2 { cached.widths.remove(0); }
        cached.widths.push((width, lines.clone()));
        lines
    }
}

/// Word wrapping shared by body paint, height and copy joins; widths are terminal cells.
pub(crate) fn wrap_text(text: &str, width: u16) -> Vec<String> {
    let width = width.max(1);
    let cells = |s: &str| u16::try_from(s.width()).unwrap_or(u16::MAX);
    let mut out = Vec::new();
    for paragraph in text.split('\n') {
        let mut line = String::new();
        let mut used = 0;
        for word in paragraph.split_whitespace() {
            let size = cells(word);
            if used > 0 && used + 1 + size > width { out.push(std::mem::take(&mut line)); used = 0; }
            if used > 0 { line.push(' '); used += 1; }
            for c in word.chars() {
                let size = cells(&c.to_string());
                if used + size > width && !line.is_empty() { out.push(std::mem::take(&mut line)); used = 0; }
                line.push(c); used += size;
            }
        }
        out.push(line);
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn aggregate_body_layout_memory_is_bounded_across_panels() {
        let caches: Vec<_> = (0..256).map(|_| Cache::default()).collect();
        let item = json!({"type":"text","text":"x".repeat(64 * 1024)});
        for cache in &caches { cache.lines(&item, 80); cache.lines(&item, 81); }
        let retained: usize = caches.iter().map(Cache::retained_bytes).sum();
        assert!(retained <= 32 * 1024 * 1024, "all panels retained {retained} bytes: per-row width counts are not a total budget");
    }

    #[test]
    fn body_cache_is_width_and_source_qualified_and_bounded() {
        let cache = Cache::default();
        let mut item = json!({"type":"message","body":"**hello** world","format":"markdown"});
        let first = cache.lines(&item, 20);
        assert!(Arc::ptr_eq(&first, &cache.lines(&item, 20)));
        item["title"] = json!("new title");
        item["expanded"] = json!(true);
        assert!(Arc::ptr_eq(&first, &cache.lines(&item, 20)), "chrome/folding is not body layout");
        for width in 1..10 { cache.lines(&item, width); }
        assert_eq!(cache.0.lock().unwrap().widths.len(), 2);
        item["body"] = json!("changed");
        assert_eq!(*cache.lines(&item, 20), vec![vec![("changed".into(), "")]]);
        item["format"] = json!("plain");
        item["body"] = json!("**literal**");
        assert_eq!(*cache.lines(&item, 20), vec![vec![("**literal**".into(), "")]]);
    }
}
