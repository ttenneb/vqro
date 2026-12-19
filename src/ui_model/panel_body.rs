//! Renderer-independent, process-wide bounded panel body layouts. Each live row retains at most
//! two widths; a byte-qualified LRU across every panel bounds retained source/layout allocations.
use std::{collections::BTreeMap, sync::{Arc, Mutex, OnceLock, atomic::{AtomicU64, Ordering}}};
use serde_json::Value;
use unicode_width::UnicodeWidthStr;
use super::{markdown, panel::kind};

const BUDGET: usize = 32 * 1024 * 1024;
// Conservative per-entry allowance for map nodes, source/width metadata and Arc allocation headers.
const ENTRY_OVERHEAD: usize = 256;
#[cfg(test)]
thread_local! { pub(crate) static LAYOUTS: std::cell::Cell<usize> = const { std::cell::Cell::new(0) }; }

pub(crate) struct Cache { id: u64, store: Arc<Mutex<Store>> }
struct Store { entries: BTreeMap<u64, Cached>, bytes: usize, limit: usize, clock: u64 }
struct Cached { source: Source, widths: Vec<(u16, Arc<Vec<markdown::Line>>)>, touched: u64, bytes: usize }
struct Source { text: String, markdown: bool, wrap: bool }
impl Store {
    fn new(limit: usize) -> Self { Self { entries: BTreeMap::new(), bytes: 0, limit, clock: 0 } }
    fn remove(&mut self, id: u64) {
        if let Some(entry) = self.entries.remove(&id) { self.bytes -= entry.bytes; }
    }
    fn admit(&mut self, id: u64, entry: Cached) {
        self.remove(id);
        if entry.bytes > self.limit { return; } // Oversized layouts are usable for this draw, not retained.
        self.bytes += entry.bytes;
        self.entries.insert(id, entry);
        while self.bytes > self.limit {
            let oldest = *self.entries.iter().min_by_key(|(_, entry)| entry.touched).unwrap().0;
            self.remove(oldest);
        }
    }
}
impl Cached {
    fn charge(&self) -> usize {
        ENTRY_OVERHEAD + self.source.text.capacity()
            + self.widths.capacity() * std::mem::size_of::<(u16, Arc<Vec<markdown::Line>>)>()
            + self.widths.iter().map(|(_, lines)| {
                std::mem::size_of::<Vec<markdown::Line>>() + 2 * std::mem::size_of::<usize>()
                    + lines.capacity() * std::mem::size_of::<markdown::Line>()
                    + lines.iter().map(|line| line.capacity() * std::mem::size_of::<markdown::Span>()
                        + line.iter().map(|(text, _)| text.capacity()).sum::<usize>()).sum::<usize>()
            }).sum::<usize>()
    }
}
fn source(item: &Value) -> (&str, bool, bool) {
    let message = kind(item) == "message";
    let text = if message { item["body"].as_str().or(item["text"].as_str()) } else { item["text"].as_str() }.unwrap_or("");
    (text, item["format"] == "markdown", message || item["wrap"] == true)
}
impl Default for Cache {
    fn default() -> Self {
        static STORE: OnceLock<Arc<Mutex<Store>>> = OnceLock::new();
        Self::with_store(STORE.get_or_init(|| Arc::new(Mutex::new(Store::new(BUDGET)))).clone())
    }
}
impl Drop for Cache {
    fn drop(&mut self) { self.store.lock().unwrap().remove(self.id); }
}
impl Cache {
    fn with_store(store: Arc<Mutex<Store>>) -> Self {
        static NEXT: AtomicU64 = AtomicU64::new(1);
        Self { id: NEXT.fetch_add(1, Ordering::Relaxed), store }
    }
    #[cfg(test)]
    fn retained_bytes(&self) -> usize { self.store.lock().unwrap().entries.get(&self.id).map_or(0, |entry| entry.bytes) }

    pub(crate) fn lines(&self, item: &Value, width: u16) -> Arc<Vec<markdown::Line>> {
        let (text, markdown, wrap) = source(item);
        let mut store = self.store.lock().unwrap();
        store.clock = store.clock.saturating_add(1);
        let touched = store.clock;
        let matches = store.entries.get(&self.id).is_some_and(|e| e.source.text == text && e.source.markdown == markdown && e.source.wrap == wrap);
        if matches {
            let entry = store.entries.get_mut(&self.id).unwrap();
            entry.touched = touched;
            if let Some((_, lines)) = entry.widths.iter().find(|(w, _)| *w == width) { return lines.clone(); }
        }
        #[cfg(test)]
        LAYOUTS.with(|n| n.set(n.get() + 1));
        let lines = Arc::new(if markdown { super::markdown::lines(text, width as usize) }
            else if wrap { wrap_text(text, width).into_iter().map(|line| vec![(line, "")]).collect() }
            else { vec![vec![(text.into(), "")]] });
        let mut entry = if matches {
            let entry = store.entries.remove(&self.id).unwrap();
            store.bytes -= entry.bytes;
            entry
        } else {
            store.remove(self.id);
            Cached { source: Source { text: text.into(), markdown, wrap }, widths: Vec::new(), touched, bytes: 0 }
        };
        if entry.widths.len() == 2 { entry.widths.remove(0); }
        entry.widths.push((width, lines.clone()));
        entry.bytes = entry.charge();
        store.admit(self.id, entry);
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
        let store = Arc::new(Mutex::new(Store::new(BUDGET)));
        let caches: Vec<_> = (0..256).map(|_| Cache::with_store(store.clone())).collect();
        let item = json!({"type":"text","text":"x".repeat(64 * 1024)});
        for cache in &caches { cache.lines(&item, 80); cache.lines(&item, 81); }
        let retained: usize = caches.iter().map(Cache::retained_bytes).sum();
        assert!(retained <= BUDGET, "all panels retained {retained} bytes: per-row width counts are not a total budget");
    }

    #[test]
    fn aggregate_eviction_is_lru_and_dropping_a_row_releases_its_charge() {
        let store = Arc::new(Mutex::new(Store::new(BUDGET)));
        let caches: Vec<_> = (0..3).map(|_| Cache::with_store(store.clone())).collect();
        let item = json!({"type":"text","text":"synthetic".repeat(20)});
        caches[0].lines(&item, 80);
        let charge = caches[0].retained_bytes();
        store.lock().unwrap().limit = charge * 2;
        caches[1].lines(&item, 80);
        caches[0].lines(&item, 80); // Most recently used, not most recently allocated.
        caches[2].lines(&item, 80);
        assert!(caches[0].retained_bytes() > 0);
        assert_eq!(caches[1].retained_bytes(), 0);
        assert!(caches[2].retained_bytes() > 0);
        { let store = store.lock().unwrap(); assert!(store.bytes <= store.limit); }
        drop(caches);
        assert_eq!(store.lock().unwrap().bytes, 0);
    }

    #[test]
    fn body_cache_is_width_and_source_qualified_and_bounded() {
        let cache = Cache::with_store(Arc::new(Mutex::new(Store::new(BUDGET))));
        let mut item = json!({"type":"message","body":"**hello** world","format":"markdown"});
        let first = cache.lines(&item, 20);
        assert!(Arc::ptr_eq(&first, &cache.lines(&item, 20)));
        item["title"] = json!("new title");
        item["expanded"] = json!(true);
        assert!(Arc::ptr_eq(&first, &cache.lines(&item, 20)), "chrome/folding is not body layout");
        for width in 1..10 { cache.lines(&item, width); }
        assert_eq!(cache.store.lock().unwrap().entries[&cache.id].widths.len(), 2);
        item["body"] = json!("changed");
        assert_eq!(*cache.lines(&item, 20), vec![vec![("changed".into(), "")]]);
        item["format"] = json!("plain");
        item["body"] = json!("**literal**");
        assert_eq!(*cache.lines(&item, 20), vec![vec![("**literal**".into(), "")]]);
    }
}
