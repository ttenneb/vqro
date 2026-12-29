//! Renderer-independent, process-wide bounded panel body/copy-join layouts. Each live row retains at most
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
#[cfg(test)]
thread_local! { pub(crate) static WRAP_PROBE: std::cell::RefCell<Option<(&'static str, usize)>> = const { std::cell::RefCell::new(None) }; }

// These fixtures model one TUI process each; do not make parallel clients evict one another's
// large-body residency while asserting zero-layout warm frames. Budget pressure has its own test.
#[cfg(test)]
pub(crate) fn large_fixture() -> std::sync::MutexGuard<'static, ()> {
    static FIXTURE: Mutex<()> = Mutex::new(());
    FIXTURE.lock().unwrap_or_else(|e| e.into_inner())
}

pub(crate) struct Cache { id: u64, store: Arc<Mutex<Store>> }
struct Store { entries: BTreeMap<u64, Cached>, bytes: usize, limit: usize, clock: u64 }
struct Cached { source: Option<Source>, widths: Vec<(u16, Layout)>, heights: Vec<(u16, usize)>, touched: u64, bytes: usize }
#[derive(Clone)]
struct Layout { lines: Arc<Vec<markdown::Line>>, joins: Arc<Vec<&'static str>> }
struct Source {
    text: String, markdown: bool, wrap: bool,
    terminal: Option<Box<TranscriptBody>>,
}
// Box the optional payload: legacy text rows must not carry an inline transcript-sized cache entry.
struct TranscriptBody { input: super::transcript::Source, parsed: super::transcript::Parsed }
impl Store {
    fn new(limit: usize) -> Self { Self { entries: BTreeMap::new(), bytes: 0, limit, clock: 0 } }
    fn remove(&mut self, id: u64) {
        if let Some(entry) = self.entries.remove(&id) { self.bytes -= entry.bytes; }
    }
    fn admit(&mut self, id: u64, mut entry: Cached) {
        self.remove(id);
        if entry.bytes > self.limit {
            entry.discard_payload(); // A large body remains usable for this draw, but only geometry is retained.
            if entry.bytes > self.limit { return; }
        }
        self.bytes += entry.bytes;
        self.entries.insert(id, entry);
        while self.bytes > self.limit {
            // Evict full bodies first. Compact, exact heights keep offscreen rows from being
            // reparsed on a wheel step when several panels exceed the body-payload budget.
            let payload = self.entries.iter().filter(|(_, e)| e.source.is_some())
                .min_by_key(|(_, e)| e.touched).map(|(id, _)| *id);
            if let Some(id) = payload {
                let entry = self.entries.get_mut(&id).unwrap();
                self.bytes -= entry.bytes;
                entry.discard_payload();
                self.bytes += entry.bytes;
                if entry.heights.is_empty() { self.remove(id); }
            } else {
                let oldest = *self.entries.iter().min_by_key(|(_, entry)| entry.touched).unwrap().0;
                self.remove(oldest);
            }
        }
    }
}
impl Cached {
    fn empty(touched: u64) -> Self { Self { source: None, widths: Vec::new(), heights: Vec::new(), touched, bytes: 0 } }
    fn discard_payload(&mut self) {
        self.source = None;
        self.widths = Vec::new();
        self.bytes = self.charge();
    }
    fn charge(&self) -> usize {
        ENTRY_OVERHEAD + std::mem::size_of::<Option<Box<TranscriptBody>>>()
            + self.source.as_ref().map_or(0, |s| s.text.capacity()
                + s.terminal.as_deref().map_or(0, |body| body.input.bytes() + body.parsed.bytes()
                    + std::mem::size_of::<TranscriptBody>() + 2 * std::mem::size_of::<usize>()))
            + self.heights.capacity() * std::mem::size_of::<(u16, usize)>()
            + self.widths.capacity() * std::mem::size_of::<(u16, Layout)>()
            + self.widths.iter().map(|(_, layout)| {
                std::mem::size_of::<Vec<markdown::Line>>() + std::mem::size_of::<Vec<&'static str>>() + 4 * std::mem::size_of::<usize>()
                    + layout.lines.capacity() * std::mem::size_of::<markdown::Line>()
                    + layout.lines.iter().map(|line| line.capacity() * std::mem::size_of::<markdown::Span>()
                        + line.iter().map(|(text, _)| text.capacity()).sum::<usize>()).sum::<usize>()
                    + layout.joins.capacity() * std::mem::size_of::<&'static str>()
            }).sum::<usize>()
    }
}
fn source(item: &Value) -> (&str, bool, bool) {
    if super::transcript::input(item).is_some() { return ("", false, true); }
    let message = kind(item) == "message";
    let text = if message { item["body"].as_str().or(item["text"].as_str()) } else { item["text"].as_str() }.unwrap_or("");
    (text, item["format"] == "markdown", message || item["wrap"] == true)
}
pub(crate) fn same_source(a: &Value, b: &Value) -> bool {
    source(a) == source(b) && super::transcript::input(a) == super::transcript::input(b)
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

    /// Exact body height for the source bound to this row identity. Callers transfer a Cache
    /// only after exact source equality; render-only transformed rows use lines() instead.
    pub(crate) fn len(&self, item: &Value, width: u16) -> usize {
        {
            let mut store = self.store.lock().unwrap();
            store.clock = store.clock.saturating_add(1);
            let touched = store.clock;
            if let Some(entry) = store.entries.get_mut(&self.id) {
                entry.touched = touched;
                if let Some((_, height)) = entry.heights.iter().find(|(w, _)| *w == width) { return *height; }
            }
        }
        let height = self.lines(item, width).len();
        let mut store = self.store.lock().unwrap();
        let mut entry = store.entries.remove(&self.id).map(|entry| { store.bytes -= entry.bytes; entry })
            .unwrap_or_else(|| Cached::empty(store.clock));
        if entry.heights.len() == 2 { entry.heights.remove(0); }
        entry.heights.push((width, height));
        entry.bytes = entry.charge();
        store.admit(self.id, entry);
        height
    }

    pub(crate) fn lines(&self, item: &Value, width: u16) -> Arc<Vec<markdown::Line>> { self.layout(item, width).lines }

    /// Explicit transcript copies use the same bounded projection as paint; never the fallback caption.
    pub(crate) fn terminal_copy(&self, item: &Value, part: &str) -> Option<String> {
        let input = super::transcript::input(item)?;
        if !matches!(part, "command" | "output") { return None; }
        // Populate only if needed. Parsing is retained independently of the two width layouts.
        let ready = self.store.lock().unwrap().entries.get(&self.id)
            .and_then(|e| e.source.as_ref()).and_then(|s| s.terminal.as_deref())
            .is_some_and(|body| body.input.input() == input);
        if !ready { self.layout(item, 80); }
        let store = self.store.lock().unwrap();
        let body = store.entries.get(&self.id)?.source.as_ref()?.terminal.as_deref()?;
        match part { "command" => body.parsed.command.clone(), "output" => Some(body.parsed.output.clone()), _ => None }
    }

    /// Copy joins share the source/width lifetime and byte budget with the painted body.
    pub(crate) fn joins(&self, item: &Value, width: u16) -> Arc<Vec<&'static str>> { self.layout(item, width).joins }

    fn layout(&self, item: &Value, width: u16) -> Layout {
        let (text, markdown, wrap) = source(item);
        let terminal = super::transcript::input(item);
        let mut store = self.store.lock().unwrap();
        store.clock = store.clock.saturating_add(1);
        let touched = store.clock;
        let matches = store.entries.get(&self.id).and_then(|e| e.source.as_ref())
            .is_some_and(|s| s.text == text && s.markdown == markdown && s.wrap == wrap
                && s.terminal.as_deref().map(|body| body.input.input()) == terminal);
        if matches {
            let entry = store.entries.get_mut(&self.id).unwrap();
            entry.touched = touched;
            if let Some((_, layout)) = entry.widths.iter().find(|(w, _)| *w == width) { return layout.clone(); }
        }
        #[cfg(test)]
        LAYOUTS.with(|n| n.set(n.get() + 1));
        let mut entry = store.entries.remove(&self.id).map(|entry| { store.bytes -= entry.bytes; entry })
            .unwrap_or_else(|| Cached::empty(touched));
        if !matches {
            entry.widths = Vec::new();
            if entry.source.is_some() { entry.heights = Vec::new(); }
            entry.source = Some(Source { text: text.into(), markdown, wrap,
                terminal: terminal.map(|input| Box::new(TranscriptBody {
                    input: super::transcript::Source::new(input), parsed: super::transcript::Parsed::new(input) })) });
        }
        let (lines, joins) = if let Some(body) = entry.source.as_ref().and_then(|s| s.terminal.as_deref()) {
            body.parsed.layout(width)
        } else {
            (if markdown { super::markdown::lines(text, width as usize) }
                else if wrap { wrap_text(text, width).into_iter().map(|line| vec![(line, "")]).collect() }
                else { vec![vec![(text.into(), "")]] },
             if !markdown && wrap { wrapped_joins(text, width) } else { Vec::new() })
        };
        let layout = Layout { lines: Arc::new(lines), joins: Arc::new(joins) };
        entry.touched = touched;
        if entry.widths.len() == 2 { entry.widths.remove(0); }
        entry.widths.push((width, layout.clone()));
        entry.bytes = entry.charge();
        store.admit(self.id, entry);
        layout
    }
}

/// Copy joins from the same word wrapping as body paint, retained in the bounded layout.
fn wrapped_joins(text: &str, width: u16) -> Vec<&'static str> {
    let mut joins = Vec::new();
    for paragraph in text.split('\n') {
        let normalized = paragraph.split_whitespace().collect::<Vec<_>>().join(" ");
        let lines = wrap_text(paragraph, width);
        let mut rest = normalized.as_str();
        for (i, line) in lines.iter().enumerate() {
            joins.push(if i == 0 { "\n" } else if rest.starts_with(' ') { " " } else { "" });
            rest = rest.trim_start().strip_prefix(line).unwrap_or("");
        }
    }
    joins
}

/// Word wrapping shared by body paint, height and copy joins; widths are terminal cells.
pub(crate) fn wrap_text(text: &str, width: u16) -> Vec<String> {
    #[cfg(test)]
    WRAP_PROBE.with(|probe| { if let Some((needle, count)) = probe.borrow_mut().as_mut() { if text.contains(*needle) { *count += 1; } } });
    let width = width.max(1);
    let cells = |s: &str| u16::try_from(s.width()).unwrap_or(u16::MAX);
    let mut out = Vec::new();
    for paragraph in text.split('\n') {
        let mut line = String::new();
        let mut used = 0u16;
        for word in paragraph.split_whitespace() {
            let size = cells(word);
            // Widen before adding: saturating a u16 comparison would still lose
            // an overflow at width==u16::MAX and incorrectly retain the prefix.
            if used > 0 && u32::from(used).saturating_add(1).saturating_add(u32::from(size)) > u32::from(width) {
                out.push(std::mem::take(&mut line)); used = 0;
            }
            if used > 0 { line.push(' '); used = used.saturating_add(1); }
            for c in word.chars() {
                let size = cells(&c.to_string());
                if u32::from(used).saturating_add(u32::from(size)) > u32::from(width) && !line.is_empty() {
                    out.push(std::mem::take(&mut line)); used = 0;
                }
                line.push(c); used = used.saturating_add(size);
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
    fn oversized_word_after_prefix_wraps_without_overflow_at_all_geometry_widths() {
        let word="x".repeat(u16::MAX as usize+1);
        let text=format!("prefix {word}");
        for width in [40,80,u16::MAX] {
            let lines=wrap_text(&text,width);
            assert_eq!(lines[0],"prefix","word starts on a new line even at MAX width");
            assert_eq!(lines[1..].concat(),word);
            assert!(lines.iter().all(|line|line.width()<=width as usize));
            assert_eq!(lines.last().unwrap().len(),word.len()%width as usize);
        }
    }

    #[test]
    fn normal_and_unicode_wrapping_are_unchanged() {
        assert_eq!(wrap_text("one two three",7),vec!["one two","three"]);
        assert_eq!(wrap_text("界界 a",4),vec!["界界","a"]);
        assert_eq!(wrap_text("e\u{301} e\u{301}",3),vec!["e\u{301} e\u{301}"]);
    }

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
    fn evicting_body_payloads_keeps_exact_offscreen_geometry_without_relayout() {
        let store = Arc::new(Mutex::new(Store::new(48 * 1024)));
        let caches: Vec<_> = (0..64).map(|_| Cache::with_store(store.clone())).collect();
        let item = json!({"type":"text","text":"x".repeat(2048)});
        for cache in &caches { assert_eq!(cache.len(&item, 80), 1); assert_eq!(cache.len(&item, 81), 1); }
        assert!(store.lock().unwrap().entries[&caches[0].id].source.is_none(), "old full payload was evicted");
        LAYOUTS.with(|n| n.set(0));
        for cache in &caches { assert_eq!(cache.len(&item, 80), 1); assert_eq!(cache.len(&item, 81), 1); }
        assert_eq!(LAYOUTS.with(|n| n.get()), 0, "scroll geometry never lays out evicted offscreen bodies");
        caches[0].lines(&item, 81); // Only a visible row needs its payload back.
        assert_eq!(LAYOUTS.with(|n| n.get()), 1);
        let store = store.lock().unwrap();
        assert!(store.bytes <= store.limit);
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
    fn copy_joins_share_body_source_width_limits_and_payload_eviction() {
        let store = Arc::new(Mutex::new(Store::new(BUDGET)));
        let cache = Cache::with_store(store.clone());
        let mut item = json!({"type":"text","wrap":true,"text":"one two\nthreeverylongword"});
        let first = cache.joins(&item, 4);
        assert_eq!(*first, vec!["\n", " ", "\n", "", "", "", ""]);
        assert!(Arc::ptr_eq(&first, &cache.joins(&item, 4)));
        item["title"] = json!("different chrome");
        assert!(Arc::ptr_eq(&first, &cache.joins(&item, 4)));
        cache.joins(&item, 5);
        cache.joins(&item, 6);
        assert_eq!(store.lock().unwrap().entries[&cache.id].widths.len(), 2);
        assert!(!Arc::ptr_eq(&first, &cache.joins(&item, 4)), "third width evicts the old layout and joins together");
        item["text"] = json!("changed");
        assert!(!Arc::ptr_eq(&first, &cache.joins(&item, 4)), "source changes invalidate copy joins");
        item["text"] = json!("one two three ".repeat(200));
        cache.len(&item, 20);
        cache.joins(&item, 20);
        store.lock().unwrap().limit = 512;
        cache.joins(&item, 21);
        let store = store.lock().unwrap();
        assert!(store.bytes <= store.limit);
        let entry = &store.entries[&cache.id];
        assert!(entry.source.is_none());
        assert!(entry.widths.is_empty(), "copy joins cannot outlive evicted body payloads");
        assert!(!entry.heights.is_empty(), "exact height remains usable after payload eviction");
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
