//! Panel flattening and navigation, renderer-independent (moved from `tui/panel.rs`, which keeps drawing).
//! The panel catalogue itself is documented in `tui/panel.rs` and `docs/spec/core-protocol.md`; conformance cases
//! for other clients are `tests/fixtures/client/panels.json`.

use std::cmp::Ordering;
use std::collections::{BTreeMap, HashMap, HashSet};
use std::sync::{Arc,Mutex};

use serde_json::Value;

/// A removed input remains copy-only; sharing avoids cloning retained drafts on each render.
#[derive(Clone)]
pub struct RetiredComposer {
    pub owner: Option<String>,
    pub row: String,
    pub input: Arc<Mutex<super::composer::Composer>>,
}

/// Last painted list identity/geometry, not a publication cache or persisted state.
/// Keeping only ids/heights lets `release_presentation` still release body/value caches.
#[derive(Clone)]
pub(crate) struct ScrollAnchor {
    pub row: String,
    pub line: u32,
    pub top: usize,
    pub ids: Arc<Vec<String>>,
    pub heights: Vec<u32>,
    pub start: usize,
    pub following: bool,
}

/// Resolve an existing identity, or its nearest surviving old neighbour (successor wins a tie).
/// A missing identity never means an inferred command target or a request for Latest.
pub(crate) fn anchored_index(ids: &[String], at: usize, rows: &[Flat], selectable_only: bool) -> Option<usize> {
    let positions: HashMap<&str, usize> = rows.iter().enumerate()
        .filter(|(_, row)| !selectable_only || selectable(&row.item))
        .map(|(index, row)| (row.id.as_str(), index)).collect();
    if let Some(index) = ids.get(at).and_then(|id| positions.get(id.as_str())) { return Some(*index); }
    for distance in 1..=ids.len() {
        if let Some(index) = at.checked_add(distance).and_then(|i| ids.get(i)).and_then(|id| positions.get(id.as_str())) { return Some(*index); }
        if let Some(index) = at.checked_sub(distance).and_then(|i| ids.get(i)).and_then(|id| positions.get(id.as_str())) { return Some(*index); }
    }
    rows.iter().position(|row| !selectable_only || selectable(&row.item))
}

/// Per-view interaction state, owned by the client.
#[derive(Default, Clone)]
pub struct State {
    pub sel: usize,
    /// Current-row identity and temporary navigation are client-local, never workspace state.
    pub(crate) current_row: Option<String>,
    pub(crate) current_navigation: bool,
    pub(crate) current_focused: bool,
    /// A filtered-out current row has no implicit selection or band.
    pub(crate) current_hidden: bool,
    /// Render-only animation frame, supplied by the client's visible-spinner clock (not a cache key).
    pub spinner_frame: usize,
    /// The page titles when last shown, so the same page stays shown when a page is added or removed before it.
    pub seen_pages: Vec<String>,
    /// Expansion the user chose, by row id (overrides the row's `expanded`).
    pub open: HashMap<String, bool>,
    pub page: usize,
    pub filter: String,
    pub top: usize,
    /// Focused chip within a selected chips row.
    pub chip: usize,
    /// Independent display-only controls; selecting a row never opens its hint.
    pub hint_focus: Option<super::panel_hint::Target>,
    pub hint_open: Option<super::panel_hint::Target>,
    pub(crate) hint_selection: Option<String>,
    pub(crate) hint_epoch: Option<u64>,
    /// Optional detail pane has independent selection and scroll, but follows the selected row id.
    pub detail: Option<Box<State>>,
    pub detail_for: String,
    /// Draft identities belong to their detail owner, not to the disposable selected-detail presentation.
    pub detail_composers: HashMap<String, HashMap<String, super::composer::Composer>>,
    pub detail_focus: bool,
    pub page_step: usize,
    pub manual_scroll: bool,
    /// `follow`: the last row when the reader was last at the end (None: not yet shown).
    pub follow_end: Option<usize>,
    /// Composer rows' client-local drafts and control values, by row id (feature `composer`).
    pub composers: HashMap<String, super::composer::Composer>,
    pub retired_composers: Vec<RetiredComposer>,
    /// The composer row being typed into (keys go to its editor), by row id.
    pub editing: Option<String>,
    /// Search (feature search): the query (empty: none), whether it is being typed, and the match shown.
    pub search: String,
    pub searching: bool,
    pub search_hit: usize,
    /// Chosen facet values, by facet key (feature `facets`); an absent key shows all.
    pub facets: BTreeMap<String, String>,
    /// The chosen entry of the panel's `sorts` (feature `sort`); None is the given order.
    pub sort: Option<usize>,
    /// Initial declared sorts are applied once per page identity, never over a later local choice.
    pub sort_initialized: HashSet<String>,
    /// Column and direction (false: ascending), per panel or child table group id.
    pub column_sort: Option<(usize, bool)>,
    pub child_column_sorts: HashMap<String, (usize, bool)>,
    pub(crate) prepared: Option<Arc<Prepared>>,
    /// Independent of `prepared`: validation renders may copy back only that cache.
    pub(crate) selection_ids: Option<Arc<Vec<String>>>,
    pub(crate) selection_index: usize,
    pub(crate) selection_features: Option<&'static [&'static str]>,
    /// The TUI's actual painted status placement is a projection scope, not a publication identity.
    pub(crate) painted_inline_status: Option<bool>,
    pub(crate) scroll_anchor: Option<ScrollAnchor>,
}

/// Only fields that affect flattening belong to this cache key. Selection/scroll/chips do not.
pub(crate) struct Prepared {
    value: Arc<Value>, features: &'static [&'static str], page: usize, filter: String, open: HashMap<String,bool>, facets: BTreeMap<String,String>, sort: Option<usize>, column_sort: Option<(usize, bool)>, child_column_sorts: HashMap<String, (usize, bool)>, pub(crate) rows: Vec<Flat>, pub(crate) statuses: Vec<Value>, pub(crate) total:usize,
    current_declared: bool, current_paths: Vec<Vec<String>>, current_filtered: bool,
    pub(crate) ids: Arc<Vec<String>>,
}
impl State {
    pub fn sync_hints(&mut self, rows: &[Flat]) {
        let selection = rows.get(self.sel).map(|row| row.id.clone());
        if self.hint_selection != selection {
            self.hint_focus = None;
            self.hint_open = None;
            self.hint_selection = selection;
        }
        let valid = |target: &super::panel_hint::Target| rows.iter().any(|row| super::panel_hint::target(row).as_ref() == Some(target));
        if self.hint_focus.as_ref().is_some_and(|target| !valid(target)) { self.hint_focus = None; }
        if self.hint_open.as_ref().is_some_and(|target| !valid(target)) { self.hint_open = None; }
    }

    /// Reuse the client's existing input-binding generation, not publication text heuristics.
    pub(crate) fn bind_hint_epoch(&mut self, epoch: u64) {
        if self.hint_epoch != Some(epoch) {
            self.hint_focus = None;
            self.hint_open = None;
            self.hint_epoch = Some(epoch);
        }
        if let Some(detail) = self.detail.as_deref_mut() { detail.bind_hint_epoch(epoch); }
    }

    pub fn toggle_hint(&mut self, target: super::panel_hint::Target) {
        self.hint_open = if self.hint_open.as_ref() == Some(&target) { None } else { Some(target.clone()) };
        self.hint_focus = Some(target);
    }

    /// Explicit page/filter/sort resets supersede remembered reader identity.
    pub(crate) fn forget_selection_identity(&mut self) {
        self.selection_ids = None;
        self.selection_features = None;
        self.selection_index = self.sel;
    }

    pub(crate) fn clear_navigation_anchors(&mut self) {
        self.forget_selection_identity();
        self.scroll_anchor = None;
        self.prepared = None;
    }

    /// Record explicit navigation/paint, independently of a later cache-only validation handoff.
    pub(crate) fn remember_selection(&mut self) {
        if let Some(prepared) = &self.prepared {
            self.selection_ids = Some(prepared.ids.clone());
            self.selection_features = Some(prepared.features);
            self.selection_index = self.sel;
        }
        if let Some(detail) = self.detail.as_deref_mut() { detail.remember_selection(); }
    }

    /// Header/declaration probes may keep layouts, but may not change the logical cursor.
    pub(crate) fn preview_for(&mut self, value: &Arc<Value>, features: &'static [&'static str]) -> Arc<Prepared> {
        let mut preview = self.clone();
        let prepared = preview.prepare_for(value, features);
        self.prepared = preview.prepared;
        prepared
    }

    fn anchor_selection(&mut self, prepared: &Arc<Prepared>) {
        let unchanged_intent = self.sel == self.selection_index && self.selection_features == Some(prepared.features);
        if let Some(old) = self.selection_ids.as_ref().filter(|old| unchanged_intent && !Arc::ptr_eq(old, &prepared.ids)) {
            let following = prepared.value["follow"] == true && !self.manual_scroll
                && self.follow_end.is_some_and(|end| self.sel >= end);
            let selected = old.get(self.sel).and_then(|id| prepared.rows.iter().position(|row| row.id == *id));
            let pinned = selected.is_some_and(|index| prepared.rows[index].pinned || prepared.rows[index].bottom);
            let end = prepared.rows.iter().rposition(|row| selectable(&row.item) && !row.pinned && !row.bottom);
            if following && !pinned {
                if let Some(end) = end { self.sel = end; self.follow_end = Some(end); }
            } else {
                self.sel = anchored_index(old, self.sel, &prepared.rows, true).unwrap_or(0);
                if self.follow_end.is_some() {
                    self.follow_end = end;
                    // Content removal is not a user's request to start following the new end.
                    if !following && prepared.value["follow"] == true && end.is_some_and(|end| self.sel >= end) {
                        self.manual_scroll = true;
                    }
                }
            }
        }
        self.selection_ids = Some(prepared.ids.clone());
        self.selection_features = Some(prepared.features);
        self.selection_index = self.sel;
    }

    /// Presentation data is disposable; keep drafts, expansion and scroll choices independently.
    pub(crate) fn release_presentation(&mut self) {
        self.prepared = None;
        self.hint_focus = None;
        self.hint_open = None;
        self.hint_selection = None;
        self.hint_epoch = None;
        if let Some(detail) = self.detail.as_deref_mut() { detail.release_presentation(); }
    }

    /// Flattened rows for this value and state, reused while content and page/filter/expansion are unchanged.
    /// Keep showing the same page when the panel's pages change (another extension's page appears or goes): find the
    /// page shown last time by its title. Pages the user switches to are remembered as they are drawn.
    pub fn keep_page(&mut self, v: &Value) {
        let titles = page_titles(v);
        if titles != self.seen_pages {
            if let Some(i) = self.seen_pages.get(self.page).and_then(|t| titles.iter().position(|x| x == t)) { self.page = i; }
            self.seen_pages = titles;
        }
        if self.sort_initialized.insert(sort_page(v, self)) {
            if let Some(index) = declared(v, self, "sorts").and_then(|sorts| sorts.iter().position(|s| s["default"] == true)) {
                self.sort = Some(index);
            }
        }
    }

    /// Find the same draft even while another detail owner is selected.
    pub fn composer_mut(&mut self, owner: Option<&str>, row: &str) -> Option<&mut super::composer::Composer> {
        match owner {
            None => self.composers.get_mut(row),
            Some(owner) if self.detail_for == owner => self.detail.as_deref_mut()?.composers.get_mut(row),
            Some(owner) => self.detail_composers.get_mut(owner)?.get_mut(row),
        }
    }

    /// Reconcile declaration lifetime, not visibility: filters, folds, pages and owner selection never retire a send.
    pub fn retire_composers(&mut self, value: &Value) -> Vec<String> {
        self.retire_composers_for(value, SUPPORTED)
    }

    pub fn retire_composers_for(&mut self, value: &Value, features: &[&str]) -> Vec<String> {
        if self.composers.is_empty() && self.detail_composers.is_empty()
            && self.detail.as_ref().is_none_or(|st| st.composers.is_empty()) { return Vec::new(); }
        let (rows, owners) = declared_composers(value, features);
        let mut notices = Vec::new();
        fn retain(composers: &mut HashMap<String, super::composer::Composer>, rows: &HashSet<String>, owner:Option<&str>,retired:&mut Vec<RetiredComposer>,notices: &mut Vec<String>) {
            composers.retain(|id, c| {
                if rows.contains(id) { return true; }
                if c.closed_notice().is_some(){
                    notices.push(format!("{}: draft/outcome retained copy-only (its input box closed)",c.label));
                    retired.push(RetiredComposer{owner:owner.map(String::from),row:id.clone(),input:Arc::new(Mutex::new(std::mem::take(c)))});
                }
                false
            });
        }
        retain(&mut self.composers, &rows,None,&mut self.retired_composers,&mut notices);
        if self.editing.as_ref().is_some_and(|id| !self.composers.contains_key(id)) { self.editing = None; }
        let empty = HashSet::new();
        if let Some(detail) = self.detail.as_deref_mut() {
            retain(&mut detail.composers, owners.get(&self.detail_for).unwrap_or(&empty),Some(&self.detail_for),&mut self.retired_composers,&mut notices);
            if detail.editing.as_ref().is_some_and(|id| !detail.composers.contains_key(id)) { detail.editing = None; }
        }
        self.detail_composers.retain(|owner, composers| {
            retain(composers, owners.get(owner).unwrap_or(&empty),Some(owner),&mut self.retired_composers,&mut notices);
            !composers.is_empty()
        });
        notices
    }

    /// A lazy publisher can refuse/close an opening (for example after a budget cut). Reconcile only on a
    /// publication, not during flattening: optimistic opening must survive until the response arrives.
    /// Closures on every page count, even if that page (or its detail owner) is not selected now.
    pub fn resync_lazy(&mut self, value: &Value) {
        self.resync_lazy_for(value, SUPPORTED);
    }

    pub fn resync_lazy_for(&mut self, value: &Value, features: &[&str]) {
        self.keep_page(value);
        fn walk(items: &[Value], prefix: &str, st: &mut State, features: &[&str]) {
            for (item, id) in shown(items, prefix, features) {
                if item["on_toggle"].is_object() && item["expanded"] == false {
                    st.open.remove(&id);
                }
                if id == st.detail_for {
                    if let Some(detail) = st.detail.as_deref_mut() { detail.resync_lazy_for(&item["detail_panel"], features); }
                }
                if let Some(children) = item["children"].as_array() { walk(children, &format!("{id}/"), st, features); }
            }
        }
        if let Some(pages) = value["pages"].as_array() {
            for page in pages {
                if let Some(items) = page["items"].as_array() { walk(items, "", self, features); }
            }
        } else if let Some(items) = value["items"].as_array() {
            walk(items, "", self, features);
        }
        // prepare checks content identity and every flattening input. Retain the predecessor
        // until then so unchanged row bodies keep their layouts across live publications.
    }

    pub(crate) fn prepare(&mut self, value: &Arc<Value>) -> Arc<Prepared> {
        self.prepare_with(value, SUPPORTED)
    }

    pub(crate) fn prepare_for(&mut self, value: &Arc<Value>, features: &'static [&'static str]) -> Arc<Prepared> {
        if features == SUPPORTED { return self.prepare(value); }
        self.prepare_with(value, features)
    }

    pub(crate) fn begin_current_navigation(&mut self) {
        self.current_navigation = true;
        self.current_hidden = false;
    }

    /// End navigation even when this occurrence is hidden and cannot paint a focus transition.
    pub(crate) fn end_current_navigation(&mut self) -> bool {
        let declared = self.current_row.is_some() || self.prepared.as_ref().is_some_and(|p| p.current_declared);
        let was = declared && self.current_navigation;
        if declared {
            self.current_navigation = false;
            self.current_focused = false;
            if was { self.manual_scroll = false; }
        }
        was
    }

    pub(crate) fn sync_current_selection(&mut self, value: &Arc<Value>, features: &'static [&'static str], focused: bool) {
        let prepared = self.prepare_for(value, features);
        let current = prepared.current_paths.first().and_then(|path| path.last()).cloned();
        let changed = self.current_row != current;
        let lost_focus = self.current_focused && !focused;
        self.current_focused = focused;
        if !prepared.current_declared {
            self.current_row = None;
            self.current_navigation = false;
            self.current_hidden = false;
            return;
        }
        if changed || !focused || !self.current_navigation {
            let marked = |at: usize| prepared.rows.get(at).is_some_and(|row|
                row.item["current_when"].is_object() && row.item["current"] == true && selectable(&row.item));
            // Repeated appearances of the current target keep the already-selected appearance.
            let at = marked(self.sel).then_some(self.sel)
                .or_else(|| (0..prepared.rows.len()).find(|at| marked(*at)))
                .or_else(|| (!prepared.current_filtered).then(|| prepared.current_paths.iter().find_map(|path|
                    path.iter().rev().skip(1).find_map(|id| prepared.rows.iter().position(|row| row.id == *id && selectable(&row.item))))).flatten());
            self.current_hidden = at.is_none();
            if let Some(at) = at { self.sel = at; self.chip = 0; }
            if changed || lost_focus { self.manual_scroll = false; }
        }
        if changed || !focused { self.current_navigation = false; }
        self.current_row = current;
    }

    fn prepare_with(&mut self, value: &Arc<Value>, features: &'static [&'static str]) -> Arc<Prepared> {
        self.keep_page(value);
        if let Some(cache) = &self.prepared {
            if Arc::ptr_eq(&cache.value,value) && cache.features == features && cache.page==self.page && cache.filter==self.filter && cache.open==self.open && cache.facets==self.facets && cache.sort==self.sort && cache.column_sort==self.column_sort && cache.child_column_sorts==self.child_column_sorts {
                let cache = cache.clone();
                self.anchor_selection(&cache);
                return cache;
            }
        }
        let mut shown=rows_for(value,self,features);
        if let Some(previous) = &self.prepared {
            let by_id: HashMap<_, _> = previous.rows.iter().map(|r| (r.id.as_str(), r)).collect();
            for row in &mut shown {
                if let Some(old) = by_id.get(row.id.as_str()) {
                    // The body cache validates its source as well as width. Changes to title,
                    // depth, folding or surrounding controls do not invalidate body wrapping.
                    if super::panel_body::same_source(&row.item, &old.item) { row.body = old.body.clone(); }
                }
            }
        }
        let total=if self.filter.is_empty()&&self.facets.is_empty(){shown.iter().filter(|r|selectable(&r.item)).count()}else{let mut unfiltered=self.clone();unfiltered.filter.clear();unfiltered.facets.clear();rows_for(value,&unfiltered,features).iter().filter(|r|selectable(&r.item)).count()};
        let (current_declared, current_paths) = current_paths_for(value, self, features);
        let current_filtered = !self.filter.is_empty() || !chosen_facets(value, self, features).is_empty();
        let ids = Arc::new(shown.iter().map(|row| row.id.clone()).collect());
        let prepared=Arc::new(Prepared { value:value.clone(),features,page:self.page,filter:self.filter.clone(),open:self.open.clone(),facets:self.facets.clone(),sort:self.sort,column_sort:self.column_sort,child_column_sorts:self.child_column_sorts.clone(),statuses:status_items_for(value,self,features),rows:shown,total,current_declared,current_paths,current_filtered,ids });
        self.prepared=Some(prepared.clone()); self.anchor_selection(&prepared); prepared
    }
}

/// A visible row after pages, tree expansion and filtering.
#[derive(Clone)]
pub struct Flat {
    pub item: Value,
    pub(crate) body: Arc<super::panel_body::Cache>,
    pub(crate) body_bound: bool,
    pub depth: usize,
    pub id: String,
    pub parent: Option<usize>,
    pub has_children: bool,
    pub expanded: bool,
    /// A toolbar row: drawn above the list, never scrolled.
    pub pinned: bool,
    /// A `pin: "bottom"` row (or its child): drawn below the list, never scrolled (feature `pin`).
    pub bottom: bool,
}


/// Panel features this client renders. A panel may list what it needs in `requires`.
pub const SUPPORTED: &[&str] = &["items", "pages", "tree", "badges", "menu", "input", "description", "filter", "toolbar", "chips", "select", "options", "badge_color", "icon", "icon_names", "list_detail", "wrap", "embedded_views", "current_when", "follow", "markdown", "pin", "composer", "multiline", "search", "facets", "sort", "columns", "message", "fold", "actions", "title_actions", "composer_buttons", "card", "lazy_children", "child_table", "column_sort", "column_actions", "column_hints", "terminal_notice", "spinner", "compact_header", "compact_facets", "list_footer", "status_chip@1"];

/// Features a panel needs that this client lacks.
pub fn missing(v: &Value) -> Vec<String> { missing_for(v, SUPPORTED) }

/// Features a panel needs that a client rendering `features` lacks (bare names and `vqro.` ids are the same).
pub fn missing_for(v: &Value, features: &[&str]) -> Vec<String> {
    v["requires"].as_array().into_iter().flatten().filter_map(|x| x.as_str())
        .filter(|f| !features.iter().any(|have| have == f || f.strip_prefix("vqro.") == Some(have)))
        .map(String::from).collect()
}

/// Panel features every `base` client renders (D29). Others are optional and need a fallback in content.
pub const BASE_FEATURES: &[&str] = &["items", "pages", "tree", "toolbar", "badges", "description", "menu", "input", "options", "select", "chips", "icon", "wrap"];

/// Status is an optional presentation hint: unsupported clients retain the ordinary row.
pub fn is_status(item: &Value) -> bool { item["display_hint"] == "status" }

/// Last declared first within a severity. Producers append newer conditions; ids replace in place.
pub fn status_items(v: &Value, st: &State) -> Vec<Value> { status_items_for(v,st,SUPPORTED) }

/// Collect only the items this client actually shows, after scoped fallbacks and stand-ins.
pub fn status_items_for(v: &Value, st: &State, features: &[&str]) -> Vec<Value> {
    let mut items: Vec<_> = shown(page_items(v,st),"",features).into_iter().filter(|(item,_)|is_status(item))
        .map(|(mut item,id)|{item["id"]=serde_json::json!(id);item}).collect();
    items.reverse();
    items.sort_by_key(|i| if i["style"] == "error" { 0 } else { 1 });
    items
}

/// Fit the condition before its supplementary count. Width is terminal cells, excluding brackets.
pub fn status_label(item: &Value, extra: usize, width: usize, glyph: &str) -> Option<String> {
    use unicode_width::UnicodeWidthStr;
    let without_glyph = |s: &str| s.trim_start_matches(['⚠', '✗']).trim_start().to_string();
    let headline=without_glyph(item["text"].as_str().unwrap_or(""));
    let mut text=format!("{glyph} {headline}");
    if headline.is_empty() || text.width()>width {
        let short=item["short"].as_str().filter(|s|!s.is_empty()&&s.chars().count()<=16)?;
        let short=without_glyph(short);if short.is_empty(){return None;}
        text=format!("{glyph} {short}");
    }
    if text.width()>width{return None;}
    let suffix=if extra>0{format!(" +{extra}")}else{String::new()};
    if text.width()+suffix.width()<=width{text.push_str(&suffix);}
    Some(text)
}

/// If no title control can be painted, retain the ordinary inline rows rather than hiding the condition.
pub fn inline_status(v: &Value) -> Value {
    let mut value = v.clone();
    fn candidate(item:&mut Value,depth:usize) {
        if is_status(item){item.as_object_mut().unwrap().remove("display_hint");}
        if depth>=4{return;}
        if let Some(fallback)=item.get_mut("fallback") {
            if let Some(items)=fallback.as_array_mut(){for item in items{candidate(item,depth+1);}}
            else if fallback.is_object(){candidate(fallback,depth+1);}
        }
    }
    fn clear(items: &mut Value) {if let Some(items)=items.as_array_mut(){for item in items{candidate(item,0);}}}
    clear(&mut value["items"]);
    if let Some(pages) = value["pages"].as_array_mut() { for page in pages { clear(&mut page["items"]); } }
    value
}

/// The optional labelled action reuses ordinary row `actions`; command/args remains the inline fallback.
pub fn status_action(item: &Value) -> Option<Value> {
    if let Some(action) = item["actions"].as_array().and_then(|a|a.first()).filter(|a|a["command"].is_string()) {
        let mut action = action.clone();
        action["text"] = action.get("label").or_else(||action.get("text")).cloned().unwrap_or_else(||serde_json::json!("Open"));
        return Some(action);
    }
    item["command"].is_string().then(|| { let mut action=item.clone(); action["text"]=serde_json::json!("Open"); action })
}

/// A client-local popup uses the existing panel renderer, actions and collapsed Details.
pub fn status_panel(items: &[Value]) -> Value {
    let mut rows = Vec::new();
    for (n, item) in items.iter().enumerate() {
        let id = item["id"].as_str().map(String::from).unwrap_or_else(||format!("status/{n}"));
        rows.push(serde_json::json!({"id":format!("{id}/headline"),"type":"text","text":item["text"],"style":item["style"]}));
        if let Some(mut action) = status_action(item) {
            let obj = action.as_object_mut().unwrap();
            for field in ["children","display_hint","actions","type","requires","requires_absent","fallback"]{obj.remove(field);}
            action["id"] = serde_json::json!(id); action["text"] = serde_json::json!(format!("[{}]",action["text"].as_str().unwrap_or("Open"))); action["style"] = serde_json::json!("control");
            rows.push(action);
        }
        if let Some(children) = item["children"].as_array().filter(|a|!a.is_empty()) {
            rows.push(serde_json::json!({"id":format!("{id}/details"),"text":"Details","children":children,"expanded":items.len()==1&&status_action(item).is_none()}));
        }
    }
    serde_json::json!({"kind":"panel","title":"Status","items":rows})
}

pub fn kind(item: &Value) -> &str {
    item["type"].as_str().unwrap_or("item")
}

/// Child presence is model data; a structural header is not a disclosure control.
pub fn disclosable(row: &Flat) -> bool { row.has_children && kind(&row.item) != "header" }

/// A `message` row's look for a client rendering `features`: (on the card background, frame drawn). `look: "card"`
/// (feature `card`) sets the block on the palette's `card` role with a padding line above and below, and drops the
/// frame unless `frame: true`. Without the feature, or any other `look`, it is today's framed block.
pub fn message_look(item: &Value, features: &[&str]) -> (bool, bool) {
    if kind(item) != "message" { return (false, false); }
    let card = item["look"] == "card" && features.contains(&"card");
    (card, !card || item["frame"] == true)
}

/// The command a lazy row (feature `lazy_children`) runs when it is opened or closed: `on_toggle` with `open` added to
/// its args. None for any other row.
pub fn toggle_command(item: &Value, open: bool) -> Option<(String, Value)> {
    let command = item["on_toggle"]["command"].as_str()?;
    let mut args = if item["on_toggle"]["args"].is_object() { item["on_toggle"]["args"].clone() } else { serde_json::json!({}) };
    args["open"] = serde_json::json!(open);
    Some((command.to_string(), args))
}

pub fn selectable(item: &Value) -> bool {
    if kind(item) == "composer" { return true; }
    (!matches!(kind(item), "header" | "separator" | "text") || kind(item)=="text" && (item["focusable"]==true || fold(item).is_some())) && item["disabled"] != true
}

/// Rows that fold (feature `fold`): a text row or `message` block with `fold: N` shows its first N lines and
/// "▸ M more lines" until unfolded (Enter, Space, →, or a click on that line); "▾ less" folds it again.
pub fn fold(item: &Value) -> Option<usize> {
    if !matches!(kind(item), "text" | "message") { return None; }
    item["fold"].as_u64().map(|n| n.clamp(1, 65_535) as usize)
}

/// Whether a foldable row is shown whole: the user's choice, else the row's `expanded`.
pub fn unfolded(r: &Flat, st: &State) -> bool {
    st.open.get(&r.id).copied().unwrap_or(r.item["expanded"] == true)
}

/// The fold line a row shows after its first `fold` of `total` lines: "▸ N more lines" folded, "▾ less" unfolded,
/// none when everything fits.
pub fn fold_label(item: &Value, total: usize, open: bool) -> Option<String> {
    let n = fold(item)?;
    if total <= n { return None; }
    Some(if open { "▾ less".to_string() } else { format!("▸ {} more line{}", total - n, if total - n == 1 { "" } else { "s" }) })
}

pub fn page_titles(v: &Value) -> Vec<String> {
    v["pages"].as_array().map(|p| p.iter().map(|x| x["title"].as_str().unwrap_or("page").to_string()).collect()).unwrap_or_default()
}

fn page_items<'a>(v: &'a Value, st: &State) -> &'a [Value] {
    if let Some(pages) = v["pages"].as_array() {
        let p = st.page.min(pages.len().saturating_sub(1));
        return pages.get(p).and_then(|x| x["items"].as_array()).map(|a| a.as_slice()).unwrap_or(&[]);
    }
    v["items"].as_array().map(|a| a.as_slice()).unwrap_or(&[])
}

fn matches(item: &Value, f: &str) -> bool {
    let hay = format!("{} {} {} {} {} {} {}", item["text"].as_str().unwrap_or(""), item["detail"].as_str().unwrap_or(""), item["description"].as_str().unwrap_or(""),item["summary"].as_str().unwrap_or(""),item["tags"].as_array().into_iter().flatten().filter_map(Value::as_str).collect::<Vec<_>>().join(" "), item["title"].as_str().unwrap_or(""), item["body"].as_str().unwrap_or(""));
    hay.to_lowercase().contains(f)
}

/// Row types every client renders natively; anything else (including namespaced `x.<owner>.<name>` types) needs
/// its feature claimed, else it is shown through its `fallback` or as a plain item.
pub const ROW_TYPES: &[&str] = &["item", "toggle", "header", "separator", "text", "chips", "select"];

/// A composer row's height: its text lines (`rows`, default 3, 1-12) and the control line.
pub fn composer_height(item: &Value) -> u16 { item["rows"].as_u64().unwrap_or(3).clamp(1, 12) as u16 + 1 }

/// A composer's height with a draft of `draft_lines` lines: it starts at one text line and grows with the draft up to
/// its `rows`, plus the control line.
pub fn composer_height_for(item: &Value, draft_lines: usize) -> u16 {
    // Clamp before narrowing: a legal 64 KiB draft can have 65,536+ lines, which would wrap a u16.
    draft_lines.clamp(1, usize::from(composer_height(item) - 1)) as u16 + 1
}

/// `requires_absent: [feature]`: content standing in for an enhancement, dropped by a client that has any of those
/// features (it shows the enhancement instead); older clients ignore the field and show it.
fn superseded(item: &Value, features: &[&str]) -> bool {
    item["requires_absent"].as_array().is_some_and(|l| l.iter().filter_map(Value::as_str).any(|f| features.contains(&f)))
}

fn native(item: &Value, features: &[&str]) -> bool {
    let k = kind(item);
    (ROW_TYPES.contains(&k) || features.contains(&k)) && missing_for(item, features).is_empty()
}

/// Element fallback (D29): a row this client can't render natively (unknown type, or unmet scoped `requires`)
/// becomes its `fallback`: a row, a list of rows, or `"drop"`; without one it stays a plain item. Applied before
/// flattening. A fallback row without an `id` inherits the original's (`<id>~<n>` for lists), so selection
/// survives a client upgrade. At most four levels; chips follow the same rule (a chip's fallback is a chip).
pub fn expand(item: &Value, id: &str, features: &[&str]) -> Vec<(Value, String)> {
    fn go(item: &Value, id: &str, features: &[&str], depth: usize, out: &mut Vec<(Value, String)>) {
        let own = item["id"].as_str().map(String::from).unwrap_or_else(|| id.to_string());
        if superseded(item, features) { return; }
        if depth >= 4 || native(item, features) || item.get("fallback").is_none() {
            out.push((chips(item, features), own));
            return;
        }
        match &item["fallback"] {
            Value::String(s) if s == "drop" => {}
            Value::Object(_) => go(&item["fallback"], &own, features, depth + 1, out),
            Value::Array(list) => for (n, fb) in list.iter().enumerate() {
                go(fb, &if list.len() == 1 { own.clone() } else { format!("{own}~{n}") }, features, depth + 1, out);
            },
            _ => out.push((chips(item, features), own)),
        }
    }
    let mut out = Vec::new();
    go(item, id, features, 0, &mut out);
    out
}

fn chips(item: &Value, features: &[&str]) -> Value {
    let Some(list) = item["chips"].as_array().filter(|_| kind(item) == "chips") else { return item.clone() };
    let mut shown = Vec::new();
    for chip in list {
        let mut c = chip.clone();
        // Each chip reached (the declared one, then each fallback) is checked for `requires_absent` first.
        for depth in 0..=4 {
            if superseded(&c, features) { c = Value::Null; break; }
            if depth == 4 || missing_for(&c, features).is_empty() { break; }
            match &c["fallback"] { Value::Object(_) => c = c["fallback"].clone(), Value::String(s) if s == "drop" => { c = Value::Null; break; } _ => break }
        }
        if !c.is_null() { shown.push(c); }
    }
    let mut out = item.clone();
    out["chips"] = Value::Array(shown);
    out
}

/// Rows as this client shows them: each item expanded through its fallback, with positional ids.
fn shown(items: &[Value], prefix: &str, features: &[&str]) -> Vec<(Value, String)> {
    items.iter().enumerate().flat_map(|(i, item)| expand(item, &format!("{prefix}{i}"), features)).collect()
}

/// A row's own match: the text filter (lower case) and every chosen facet.
fn row_ok(item: &Value, f: &str, chosen: &[(String, String)]) -> bool {
    (f.is_empty() || matches(item, f)) && chosen.iter().all(|(k, want)| has_facet(item, k, want))
}

fn subtree_matches(item: &Value, id: &str, f: &str, chosen: &[(String, String)], features: &[&str]) -> bool {
    row_ok(item, f, chosen) || shown(item["children"].as_array().map(|c| c.as_slice()).unwrap_or(&[]), &format!("{id}/"), features).iter().any(|(c, cid)| subtree_matches(c, cid, f, chosen, features))
}

// ---- facets, sort, columns (features `facets`, `sort`, `columns`) ------------------------------------------------

/// Where a panel declares `facets`, `sorts` or `columns`: on the current page, else on the panel itself.
pub fn declared<'a>(v: &'a Value, st: &State, field: &str) -> Option<&'a Vec<Value>> {
    page_value(v, st).get(field).and_then(Value::as_array).or_else(|| v.get(field).and_then(Value::as_array))
}

/// Whether a row's `facets[key]` is `want` (a string), or contains it (a list).
pub fn has_facet(item: &Value, key: &str, want: &str) -> bool {
    match &item["facets"][key] {
        Value::String(s) => s == want,
        Value::Array(a) => a.iter().any(|x| x.as_str() == Some(want)),
        _ => false,
    }
}

/// The facet choices in effect: chosen values of declared facet keys, when the client renders `facets`.
pub fn chosen_facets(v: &Value, st: &State, features: &[&str]) -> Vec<(String, String)> {
    if !features.contains(&"facets") { return Vec::new(); }
    let keys: Vec<&str> = declared(v, st, "facets").into_iter().flatten().filter_map(|f| f["key"].as_str()).collect();
    st.facets.iter().filter(|(k, _)| keys.contains(&k.as_str())).map(|(k, w)| (k.clone(), w.clone())).collect()
}

/// The sort in effect: (key, descending) of the chosen entry of `sorts`, when the client renders `sort`.
pub fn chosen_sort(v: &Value, st: &State, features: &[&str]) -> Option<(String, bool)> {
    if !features.contains(&"sort") { return None; }
    let s = declared(v, st, "sorts")?.get(st.sort?)?;
    Some((s["key"].as_str()?.to_string(), s["desc"] == true))
}

/// Compare two rows by `sort[key]`: numbers before strings, strings case-insensitively; rows without the key last
/// (also when descending).
fn compare(a: &Value, b: &Value, key: &str, desc: bool) -> Ordering {
    let (x, y) = (&a["sort"][key], &b["sort"][key]);
    let keyed = |v: &Value| v.is_number() || v.is_string();
    match (keyed(x), keyed(y)) {
        (false, false) => return Ordering::Equal,
        (false, true) => return Ordering::Greater,
        (true, false) => return Ordering::Less,
        _ => {}
    }
    let o = match (x.as_f64(), y.as_f64()) {
        (Some(p), Some(q)) => p.partial_cmp(&q).unwrap_or(Ordering::Equal),
        (Some(_), None) => Ordering::Less,
        (None, Some(_)) => Ordering::Greater,
        (None, None) => x.as_str().unwrap_or("").to_lowercase().cmp(&y.as_str().unwrap_or("").to_lowercase()),
    };
    if desc { o.reverse() } else { o }
}

/// One sibling list sorted, stably, within each run between `header` and `separator` rows (they stay put).
fn sorted(list: Vec<(Value, String)>, by: &Option<(String, bool)>) -> Vec<(Value, String)> {
    let Some((key, desc)) = by else { return list };
    let mut out = Vec::with_capacity(list.len());
    let mut run: Vec<(Value, String)> = Vec::new();
    let flush = |run: &mut Vec<(Value, String)>, out: &mut Vec<(Value, String)>| {
        run.sort_by(|a, b| compare(&a.0, &b.0, key, *desc));
        out.append(run);
    };
    for x in list {
        if matches!(kind(&x.0), "header" | "separator") { flush(&mut run, &mut out); out.push(x); } else { run.push(x); }
    }
    flush(&mut run, &mut out);
    out
}

/// A valid local table schema; shared by ordering and rendering.
fn child_columns(item: &Value) -> Option<&Vec<Value>> {
    item["child_table"]["columns"].as_array().filter(|s| !s.is_empty() && s.iter().all(Value::is_object))
}

/// Validate a saved sort against the current schema (live content may have changed).
pub fn active_column_sort(spec: &[Value], by: Option<(usize, bool)>) -> Option<(usize, bool)> {
    by.filter(|(i, _)| spec.get(*i).is_some_and(|c| c["sortable"] == true))
}

fn column_value(item: &Value, i: usize) -> &Value {
    // An explicit array owns the whole sort key, including null/missing entries.
    if item["column_sort"].is_array() { &item["column_sort"][i] } else { &item["columns"][i] }
}

fn compare_column(a: &Value, b: &Value, i: usize, desc: bool) -> Ordering {
    let (x, y) = (column_value(a, i), column_value(b, i));
    let keyed = |v: &Value| v.is_string() || v.is_number();
    match (keyed(x), keyed(y)) {
        (false, false) => return Ordering::Equal,
        (false, true) => return Ordering::Greater,
        (true, false) => return Ordering::Less,
        _ => {}
    }
    let number = |v: &Value| v.as_f64().or_else(|| v.as_str()?.trim().parse::<f64>().ok()).filter(|n| n.is_finite());
    let text = |v: &Value| v.as_str().map(str::to_lowercase).unwrap_or_else(|| v.to_string());
    let order = match (number(x), number(y)) {
        (Some(x), Some(y)) => x.partial_cmp(&y).unwrap_or(Ordering::Equal),
        (Some(_), None) => Ordering::Less,
        (None, Some(_)) => Ordering::Greater,
        (None, None) => text(x).cmp(&text(y)),
    };
    if desc { order.reverse() } else { order }
}

/// Sort only data slots; non-data rows stay put, and recursion moves each entire subtree with its root.
fn column_sorted(mut list: Vec<(Value, String)>, by: Option<(usize, bool)>) -> Vec<(Value, String)> {
    let Some((i, desc)) = by else { return list };
    let data = |item: &Value| item["columns"].is_array() && item["table_header"] != true
        && !item["pin"].is_string() && !matches!(kind(item), "header" | "separator");
    let mut values: Vec<_> = list.iter().filter(|(item, _)| data(item)).cloned().collect();
    values.sort_by(|a, b| compare_column(&a.0, &b.0, i, desc));
    let mut values = values.into_iter();
    for pair in &mut list { if data(&pair.0) { *pair = values.next().unwrap(); } }
    list
}

fn table_sort(v: &Value, st: &State, features: &[&str], group: Option<(&Value, &str)>) -> Option<(usize, bool)> {
    if !features.contains(&"column_sort") { return None; }
    match group.filter(|(item, _)| features.contains(&"child_table") && child_columns(item).is_some()) {
        Some((item, id)) => active_column_sort(child_columns(item)?, st.child_column_sorts.get(id).copied()),
        None => active_column_sort(declared(v, st, "columns")?, st.column_sort),
    }
}

/// Click a sortable column: ascending, descending, then given order. Keep selection on the same row id.
pub fn cycle_column_sort(v: &Value, st: &mut State, group: Option<&str>, column: usize) {
    cycle_column_sort_for(v, st, group, column, SUPPORTED);
}
pub fn cycle_column_sort_for(v: &Value, st: &mut State, group: Option<&str>, column: usize, features: &[&str]) {
    let before = rows_for(v, st, features);
    let spec = match group {
        Some(id) => before.iter().find(|r| r.id == id).and_then(|r| child_columns(&r.item)),
        None => declared(v, st, "columns"),
    };
    if !spec.is_some_and(|s| s.get(column).is_some_and(|c| c["sortable"] == true)) { return; }
    let selected = before.get(st.sel).map(|r| r.id.clone());
    let current = group.map(|id| st.child_column_sorts.get(id).copied()).unwrap_or(st.column_sort);
    let next = match current {
        Some((i, false)) if i == column => Some((i, true)),
        Some((i, true)) if i == column => None,
        _ => Some((column, false)),
    };
    match group {
        Some(id) => match next { Some(by) => { st.child_column_sorts.insert(id.to_string(), by); }, None => { st.child_column_sorts.remove(id); } },
        None => st.column_sort = next,
    }
    st.sort = None;
    let after = rows_for(v, st, features);
    if let Some(id) = selected { if let Some(i) = after.iter().position(|r| r.id == id) { st.sel = i; } }
    // Reordering must not look like new content to a following conversation.
    st.follow_end = after.iter().rposition(|r| selectable(&r.item) && !r.pinned && !r.bottom);
    st.manual_scroll = false;
}

/// One facet's chips: its key and label, the chosen value, the count under All and each value's count.
#[derive(Debug, Clone, PartialEq)]
pub struct FacetCount {
    pub key: String,
    pub label: String,
    pub chosen: Option<String>,
    pub all: usize,
    /// (value, label, count), in declared order, else first seen in the rows.
    pub values: Vec<(String, String, usize)>,
}

/// The facet line's counts. A count is the number of rows that would show if that value were chosen, given the
/// text filter and the other facets' choices. Headers, separators, toolbar and `pin: "bottom"` rows don't count;
/// rows without the key count only under All.
pub fn facet_counts(v: &Value, st: &State, features: &[&str]) -> Vec<FacetCount> {
    if !features.contains(&"facets") { return Vec::new(); }
    let Some(decl) = declared(v, st, "facets") else { return Vec::new() };
    let f = st.filter.to_lowercase();
    let chosen = chosen_facets(v, st, features);
    let pin = features.contains(&"pin");
    let mut items = Vec::new();
    fn walk(list: &[Value], prefix: &str, features: &[&str], out: &mut Vec<Value>) {
        for (item, id) in shown(list, prefix, features) {
            if !matches!(kind(&item), "header" | "separator") { out.push(item.clone()); }
            if let Some(c) = item["children"].as_array() { walk(c, &format!("{id}/"), features, out); }
        }
    }
    let top: Vec<Value> = page_items(v, st).iter().filter(|i| !(pin && i["pin"] == "bottom")).cloned().collect();
    walk(&top, "", features, &mut items);
    decl.iter().filter_map(|d| {
        let key = d["key"].as_str()?.to_string();
        let others: Vec<(String, String)> = chosen.iter().filter(|(k, _)| *k != key).cloned().collect();
        let pool: Vec<&Value> = items.iter().filter(|i| row_ok(i, &f, &others)).collect();
        let mut values: Vec<(String, String)> = d["values"].as_array().into_iter().flatten()
            .filter_map(|x| Some((x["value"].as_str()?.to_string(), x["label"].as_str().or(x["value"].as_str())?.to_string()))).collect();
        if !d["values"].is_array() {
            for i in &items {
                let found: Vec<&str> = match &i["facets"][key.as_str()] { Value::String(s) => vec![s.as_str()], Value::Array(a) => a.iter().filter_map(Value::as_str).collect(), _ => vec![] };
                for s in found { if !values.iter().any(|(x, _)| x == s) { values.push((s.to_string(), s.to_string())); } }
            }
        }
        Some(FacetCount {
            label: d["label"].as_str().unwrap_or(&key).to_string(),
            chosen: chosen.iter().find(|(k, _)| *k == key).map(|(_, w)| w.clone()),
            all: pool.len(),
            values: values.into_iter().map(|(value, label)| { let n = pool.iter().filter(|i| has_facet(i, &key, &value)).count(); (value, label, n) }).collect(),
            key,
        })
    }).collect()
}

/// `client.panel {action: "facet", key, value?}`: choose a value (None: All). Unknown keys are ignored.
pub fn choose_facet(v: &Value, st: &mut State, key: &str, value: Option<&str>) {
    choose_facet_for(v, st, key, value, SUPPORTED);
}
pub fn choose_facet_for(v: &Value, st: &mut State, key: &str, value: Option<&str>, features: &[&str]) {
    if !declared(v, st, "facets").into_iter().flatten().any(|f| f["key"] == key) { return; }
    let selected = option(v, st, "compact_facets").as_bool().filter(|v| *v).and_then(|_| rows_for(v, st, features).get(st.sel).map(|r| r.id.clone()));
    match value { Some(w) => { st.facets.insert(key.to_string(), w.to_string()); } None => { st.facets.remove(key); } }
    st.sel = 0; st.top = 0;
    retain_selection_for(v, st, selected.as_deref(), features);
}

/// The facet key `f` cycles: the first declared facet, All -> each value in order -> All.
pub fn cycle_facet(v: &Value, st: &mut State, features: &[&str]) {
    let Some(first) = facet_counts(v, st, features).into_iter().next() else { return };
    let at = first.chosen.as_ref().and_then(|c| first.values.iter().position(|(x, _, _)| x == c));
    let next = match at { None => first.values.first(), Some(i) => first.values.get(i + 1) }.map(|(x, _, _)| x.clone());
    choose_facet_for(v, st, &first.key, next.as_deref(), features);
}

/// `client.panel {action: "sort", key?}`: sort by that entry of `sorts` (no key: the given order).
pub fn choose_sort(v: &Value, st: &mut State, key: Option<&str>) {
    choose_sort_for(v, st, key, SUPPORTED);
}
pub fn choose_sort_for(v: &Value, st: &mut State, key: Option<&str>, features: &[&str]) {
    st.sort_initialized.insert(sort_page(v, st));
    let selected = (option(v, st, "compact_facets") == true).then(|| rows_for(v, st, features).get(st.sel).map(|r| r.id.clone())).flatten();
    st.column_sort = None;
    st.child_column_sorts.clear();
    st.sort = key.and_then(|k| declared(v, st, "sorts")?.iter().position(|s| s["key"] == k));
    if option(v, st, "compact_facets") == true { retain_selection_for(v, st, selected.as_deref(), features); }
}

/// The sort key `s` cycles: given order -> each entry of `sorts` -> given order.
pub fn cycle_sort(v: &Value, st: &mut State) {
    cycle_sort_for(v, st, SUPPORTED);
}
pub fn cycle_sort_for(v: &Value, st: &mut State, features: &[&str]) {
    st.sort_initialized.insert(sort_page(v, st));
    let selected = (option(v, st, "compact_facets") == true).then(|| rows_for(v, st, features).get(st.sel).map(|r| r.id.clone())).flatten();
    let n = declared(v, st, "sorts").map(|s| s.len()).unwrap_or(0);
    st.column_sort = None;
    st.child_column_sorts.clear();
    st.sort = match st.sort { None if n > 0 => Some(0), Some(i) if i + 1 < n => Some(i + 1), _ => None };
    if option(v, st, "compact_facets") == true { retain_selection_for(v, st, selected.as_deref(), features); }
}

/// The label of the sort in effect (`given` for the given order), for the client's line.
pub fn sort_label(v: &Value, st: &State) -> Option<String> {
    let sorts = declared(v, st, "sorts").filter(|s| !s.is_empty())?;
    Some(st.sort.and_then(|i| sorts.get(i)).and_then(|s| s["label"].as_str().or(s["key"].as_str())).unwrap_or("given order").to_string())
}

/// Column widths for `columns` in `width` cells (gap of one between shown columns): numbers are fixed, absent widths
/// take the widest cell (capped at a third of the width), `"fill"` columns share what is left. Columns degrade by
/// width: while a column with `min_width` would get less, the shown column with the lowest `priority` is dropped
/// (width 0; columns without `priority` are never dropped). Clients skip zero-width columns.
pub fn column_widths(spec: &[Value], rows: &[Flat], width: usize) -> Vec<usize> {
    let n = spec.len();
    if n == 0 { return Vec::new(); }
    let mut shown = vec![true; n];
    loop {
        let w = widths_for(spec, rows, width, &shown);
        // A column that gets less than its `min_width` drops the lowest-priority shown column, which may be itself.
        let short = spec.iter().enumerate().any(|(i, c)| shown[i] && c["min_width"].as_u64().is_some_and(|m| w[i] < m as usize));
        let victim = spec.iter().enumerate().filter(|(i, c)| shown[*i] && c["priority"].is_number())
            .min_by(|a, b| a.1["priority"].as_f64().partial_cmp(&b.1["priority"].as_f64()).unwrap_or(Ordering::Equal).then(b.0.cmp(&a.0)))
            .map(|(i, _)| i);
        match (short, victim) { (true, Some(i)) => shown[i] = false, _ => return w }
    }
}

/// A table cell as drawn: always one line. A line break shows as `⏎` (`\r\n` counts once, trailing breaks are
/// dropped) and any other control character as a space, so a multi-line value (a bash command) cannot spill into a
/// stray unaligned row. Only the drawn text changes: the row's `columns`, `detail` and copy keep the full value.
pub fn cell_text(cell: &Value) -> String {
    let text = cell.as_str().unwrap_or("").trim_end_matches(['\r', '\n']);
    let mut out = String::with_capacity(text.len());
    let mut chars = text.chars().peekable();
    while let Some(c) = chars.next() {
        match c {
            '\r' if chars.peek() == Some(&'\n') => {}
            '\r' | '\n' | '\u{2028}' | '\u{2029}' => out.push('⏎'),
            c if c.is_control() => out.push(' '),
            c => out.push(c),
        }
    }
    out
}

fn widths_for(spec: &[Value], rows: &[Flat], width: usize, shown: &[bool]) -> Vec<usize> {
    // Terminal cells, not characters: wide (CJK, emoji) text takes two each.
    let cells = |s: &str| unicode_width::UnicodeWidthStr::width(s);
    let cell = |r: &Flat, i: usize| r.item["columns"].get(i).map(|c| cells(&cell_text(c))).unwrap_or(0);
    let mut w: Vec<Option<usize>> = spec.iter().enumerate().map(|(i, c)| if !shown[i] { Some(0) } else { match &c["width"] {
        Value::Number(x) => x.as_u64().map(|x| x as usize),
        Value::String(s) if s == "fill" => None,
        _ => Some(rows.iter().map(|r| cell(r, i)).chain(std::iter::once(cells(&cell_text(&c["label"])))).max().unwrap_or(0).min(width / 3).max(1)),
    } }).collect();
    let visible = shown.iter().filter(|s| **s).count();
    let fixed: usize = w.iter().flatten().sum::<usize>() + visible.saturating_sub(1);
    let fills = w.iter().filter(|x| x.is_none()).count();
    let left = width.saturating_sub(fixed);
    for (k, x) in w.iter_mut().filter(|x| x.is_none()).enumerate() { *x = Some(left / fills.max(1) + usize::from(k < left % fills.max(1))); }
    w.into_iter().map(|x| x.unwrap_or(0)).collect()
}

/// The rows to show, in order, for this client's features.
pub fn rows(v: &Value, st: &State) -> Vec<Flat> { rows_for(v, st, SUPPORTED) }

/// The rows a client rendering `features` shows: toolbar, page, tree expansion, filter and element fallbacks. With
/// feature `pin`, top-level rows with `pin: "bottom"` (and their children) come last, marked `bottom`, never
/// filtered out; clients without it show them where they are.
pub fn rows_for(v: &Value, st: &State, features: &[&str]) -> Vec<Flat> {
    let f = st.filter.to_lowercase();
    let chosen = chosen_facets(v, st, features);
    let by = chosen_sort(v, st, features);
    let mut out = Vec::new();
    struct Ctx<'a> { v: &'a Value, st: &'a State, features: &'a [&'a str], chosen: &'a [(String, String)], by: &'a Option<(String, bool)> }
    fn one(item: Value, id: String, depth: usize, parent: Option<usize>, c: &Ctx, f: &str, bottom: bool, out: &mut Vec<Flat>) {
        let (st, features) = (c.st, c.features);
        let chosen: &[(String, String)] = if bottom { &[] } else { c.chosen };  // pin: "bottom" rows are never filtered
        let narrowed = !f.is_empty() || !chosen.is_empty();
        if narrowed && !subtree_matches(&item, &id, f, chosen, features) {
            return;
        }
        let children = item["children"].as_array().cloned().unwrap_or_default();
        // A lazy row (feature `lazy_children`) has children its panel sends only while it is open: it can open
        // before they arrive (`has_children: true`), and opening or closing it runs its `on_toggle`.
        let has_children = !children.is_empty() || (item["has_children"] == true && features.contains(&"lazy_children"));
        // Headers are structural groups, never disclosures. Filtering opens other matching parents.
        let header = kind(&item) == "header";
        let expanded = has_children && (header || narrowed || st.open.get(&id).copied().unwrap_or(item["expanded"] == true));
        let mut row = item.clone();
        if let Some(o) = row.as_object_mut() {
            o.remove("children");
        }
        let me = out.len();
        out.push(Flat { item: row, body: Arc::default(), body_bound: true, depth, id: id.clone(), parent, has_children, expanded, pinned: false, bottom });
        if expanded {
            let list = sorted(shown(&children, &format!("{id}/"), features), c.by);
            let by = if bottom { None } else { table_sort(c.v, st, features, Some((&item, &id))) };
            for (child, cid) in column_sorted(list, by) {
                one(child, cid, depth + (kind(&item) != "header") as usize, Some(me), c, f, bottom, out);
            }
        }
    }
    let c = Ctx { v, st, features, chosen: &chosen, by: &by };
    let toolbar = v["toolbar"].as_array().map(|a| a.as_slice()).unwrap_or(&[]);
    for (item, id) in shown(toolbar, "toolbar/", features) {
        out.push(Flat { item, body: Arc::default(), body_bound: true, depth: 0, id, parent: None, has_children: false, expanded: false, pinned: true, bottom: false });
    }
    let pin = features.contains(&"pin");
    let (bottom, list): (Vec<_>, Vec<_>) = shown(page_items(v, st), "", features).into_iter()
        .filter(|(item, _)| !(features.contains(&"status_chip@1") && is_status(item)))
        .partition(|(item, _)| pin && item["pin"] == "bottom");
    for (item, id) in column_sorted(sorted(list, &by), table_sort(v, st, features, None)) { one(item, id, 0, None, &c, &f, false, &mut out); }
    for (item, id) in bottom { one(item, id, 0, None, &c, "", true, &mut out); }
    out
}

/// Search (feature `search`): every row on the current page whose text matches `query` (as the filter matches,
/// case-insensitive), collapsed rows included, in display order, with the ids of the rows to open to show it.
/// Toolbar rows and bottom-pinned rows are not searched; the text filter and facets still apply, and the order is the
/// display order (sort included).
pub fn search(v: &Value, st: &State, query: &str, features: &[&str]) -> Vec<(String, Vec<String>)> {
    let q = query.to_lowercase();
    let f = st.filter.to_lowercase();
    let chosen = chosen_facets(v, st, features);
    let by = chosen_sort(v, st, features);
    let mut out = Vec::new();
    if q.is_empty() { return out; }
    #[allow(clippy::too_many_arguments)]
    fn walk(items: Vec<(Value, String)>, path: &[String], q: &str, f: &str, chosen: &[(String, String)], by: &Option<(String, bool)>, features: &[&str], v: &Value, st: &State, group: Option<(&Value, &str)>, out: &mut Vec<(String, Vec<String>)>) {
        for (item, id) in column_sorted(sorted(items, by), table_sort(v, st, features, group)) {
            if (!f.is_empty() || !chosen.is_empty()) && !subtree_matches(&item, &id, f, chosen, features) { continue; }
            if matches(&item, q) && selectable(&item) { out.push((id.clone(), path.to_vec())); }
            let children = item["children"].as_array().map(|c| c.as_slice()).unwrap_or(&[]);
            if !children.is_empty() {
                let mut p = path.to_vec();
                p.push(id.clone());
                walk(shown(children, &format!("{id}/"), features), &p, q, f, chosen, by, features, v, st, Some((&item, &id)), out);
            }
        }
    }
    let pin = features.contains(&"pin");
    let list: Vec<_> = shown(page_items(v, st), "", features).into_iter().filter(|(item, _)| !(pin && item["pin"] == "bottom")).collect();
    walk(list, &[], &q, &f, &chosen, &by, features, v, st, None, &mut out);
    out
}

/// Reveal an id anywhere in this panel, opening ancestors and selecting its visible row. Unknown ids leave
/// state untouched. Return notices for any page/filter/facet changes needed to make the target visible.
pub fn reveal(v: &Value, st: &mut State, target: &str) -> Option<Vec<String>> {
    reveal_for(v, st, target, SUPPORTED)
}
pub fn reveal_for(v: &Value, st: &mut State, target: &str, features: &[&str]) -> Option<Vec<String>> {
    fn find(items: &[Value], prefix: &str, target: &str, path: &[String], features: &[&str]) -> Option<(Vec<String>, Value)> {
        for (item, id) in shown(items, prefix, features) {
            if id == target { return Some((path.to_vec(), item)); }
            if let Some(children) = item["children"].as_array() {
                let mut path = path.to_vec(); path.push(id.clone());
                if let Some(found) = find(children, &format!("{id}/"), target, &path, features) { return Some(found); }
            }
        }
        None
    }
    let mut next = st.clone();
    let pages = v["pages"].as_array().map_or(1, |p| p.len());
    let mut found = None;
    // Prefer the current page when ids are repeated across pages.
    for page in std::iter::once(st.page.min(pages.saturating_sub(1))).chain((0..pages).filter(|p| *p != st.page)) {
        next.page = page;
        if let Some(path) = find(page_items(v, &next), "", target, &[], features) { found = Some((page, path)); break; }
    }
    let (page, (path, item)) = found?;
    next.page = page;
    for id in path { next.open.insert(id, true); }
    let mut changes = Vec::new();
    if page != st.page { changes.push("page changed".to_string()); }
    let visible = |state: &State| rows_for(v, state, features).iter().any(|r| r.id == target);
    if !visible(&next) {
        // A group's independent probes can match different descendants while their conjunction hides it.
        // Use the target's own predicates: if it passes, its ancestor chain passes through this same row.
        if !next.filter.is_empty() && !matches(&item, &next.filter.to_lowercase()) {
            next.filter.clear(); changes.push("filter cleared".into());
        }
        for (key, want) in chosen_facets(v, &next, features) {
            if !has_facet(&item, &key, &want) {
                next.facets.remove(&key); changes.push(format!("facet {key} cleared"));
            }
        }
        // Re-check all remaining predicates together, with a deterministic fallback for ancestor constraints.
        if !visible(&next) && !next.filter.is_empty() {
            next.filter.clear(); changes.push("filter cleared".into());
        }
        for (key, _) in chosen_facets(v, &next, features) {
            if visible(&next) { break; }
            next.facets.remove(&key); changes.push(format!("facet {key} cleared"));
        }
    }
    let rows = rows_for(v, &next, features);
    next.sel = rows.iter().position(|r| r.id == target)?;
    let text = rows[next.sel].item["text"].as_str().unwrap_or(target);
    let notices = changes.into_iter().map(|c| format!("{c} to show {text}")).collect();
    next.manual_scroll = false;
    next.editing = None;
    next.follow_end = rows.iter().rposition(|r| selectable(&r.item) && !r.pinned && !r.bottom);
    *st = next;
    Some(notices)
}

/// Ids of every row with children on the current page (for expand/collapse all).
pub fn parent_ids(v: &Value, st: &State) -> Vec<String> {
    parent_ids_for(v, st, SUPPORTED)
}
pub fn parent_ids_for(v: &Value, st: &State, features: &[&str]) -> Vec<String> {
    let mut out = Vec::new();
    fn walk(items: &[Value], prefix: &str, out: &mut Vec<String>, features: &[&str]) {
        for (item, id) in shown(items, prefix, features) {
            if let Some(c) = item["children"].as_array().filter(|c| !c.is_empty()) {
                out.push(id.clone());
                walk(c, &format!("{id}/"), out, features);
            }
        }
    }
    walk(page_items(v, st), "", &mut out, features);
    out
}

fn sort_page(v: &Value, st: &State) -> String {
    page_titles(v).get(st.page).map(|title| format!("page:{title}")).unwrap_or_else(|| "panel".into())
}

/// Page-local optional chrome overrides panel chrome; unknown values are ignored by renderers.
pub fn option<'a>(v: &'a Value, st: &State, field: &str) -> &'a Value {
    page_value(v, st).get(field).unwrap_or(&v[field])
}

/// Preserve a visible identity after client-local filtering/sorting; otherwise choose the first visible row.
pub fn retain_selection(v: &Value, st: &mut State, id: Option<&str>) {
    retain_selection_for(v, st, id, SUPPORTED);
}
pub fn retain_selection_for(v: &Value, st: &mut State, id: Option<&str>, features: &[&str]) {
    st.clear_navigation_anchors();
    let visible = rows_for(v, st, features);
    st.sel = id.and_then(|id| visible.iter().position(|r| r.id == id)).unwrap_or_else(|| first(&visible));
}

/// Current annotations, including hidden descendants, share the row model's fallback/id rules.
/// Cache them with prepared rows; following never expands, filters or publishes anything.
fn current_paths_for(v: &Value, st: &State, features: &[&str]) -> (bool, Vec<Vec<String>>) {
    fn declared(items: &[Value]) -> bool {
        items.iter().any(|item| item["current_when"].is_object()
            || item["children"].as_array().is_some_and(|children| declared(children)))
    }
    let toolbar = v["toolbar"].as_array().map(Vec::as_slice).unwrap_or(&[]);
    let items = page_items(v, st);
    // Most panels do not declare a current row. Do not clone their history merely to discover that.
    if !declared(toolbar) && !declared(items) { return (false, Vec::new()); }
    fn collect(items: &[Value], prefix: &str, path: &mut Vec<String>, features: &[&str], declared: &mut bool, paths: &mut Vec<Vec<String>>) {
        for (item, id) in shown(items, prefix, features) {
            let follows = item["current_when"].is_object();
            *declared |= follows;
            path.push(id.clone());
            if follows && item["current"] == true && selectable(&item) { paths.push(path.clone()); }
            if let Some(children) = item["children"].as_array() {
                collect(children, &format!("{id}/"), path, features, declared, paths);
            }
            path.pop();
        }
    }
    let (mut declared, mut paths) = (false, Vec::new());
    let mut path = Vec::new();
    collect(toolbar, "toolbar/", &mut path, features, &mut declared, &mut paths);
    collect(items, "", &mut path, features, &mut declared, &mut paths);
    (declared, paths)
}

/// Ordinary menu contributions used by compact facet controls and keyboard actions alike.
pub fn compact_menus(v: &Value, st: &State) -> Vec<Value> {
    compact_menus_for(v, st, SUPPORTED)
}
pub fn compact_menus_for(v: &Value, st: &State, features: &[&str]) -> Vec<Value> {
    if option(v, st, "compact_facets") != true { return Vec::new(); }
    let mut menus = Vec::new();
    for facet in facet_counts(v, st, features) {
        let shown = facet.chosen.as_ref().and_then(|chosen| facet.values.iter().find(|(value,_,_)| value == chosen).map(|(_,label,_)| label.as_str())).unwrap_or("All");
        let mut items = vec![serde_json::json!({"label":"All","command":"client.panel","args":{"action":"facet","key":facet.key,"value":null}})];
        for (value, label, _) in &facet.values {
            items.push(serde_json::json!({"label":label,"command":"client.panel","args":{"action":"facet","key":facet.key,"value":value}}));
        }
        menus.push(serde_json::json!({"text":format!("{}: {} ▾",facet.label,shown),"menu":items}));
    }
    if let Some(sorts) = declared(v, st, "sorts").filter(|s| !s.is_empty()) {
        let mut items = vec![serde_json::json!({"label":"given","command":"client.panel","args":{"action":"sort"}})];
        items.extend(sorts.iter().map(|sort| serde_json::json!({"label":sort["label"].as_str().or(sort["key"].as_str()).unwrap_or("?"),"command":"client.panel","args":{"action":"sort","key":sort["key"]}})));
        menus.push(serde_json::json!({"text":format!("Sort: {} ▾",sort_label(v,st).unwrap_or_default()),"menu":items}));
    }
    menus
}

fn page_value<'a>(v:&'a Value,st:&State)->&'a Value {v["pages"].as_array().and_then(|p|p.get(st.page.min(p.len().saturating_sub(1)))).unwrap_or(v)}
/// Enhancement requirements live inside list_detail; the ordinary items are the older-client fallback.
pub fn list_detail(v:&Value,st:&State)->bool { list_detail_for(v,st,SUPPORTED) }
pub fn list_detail_for(v:&Value,st:&State,features:&[&str])->bool {let cfg=page_value(v,st).get("list_detail").unwrap_or(&v["list_detail"]);cfg==true || cfg.is_object() && missing_for(cfg,features).is_empty()}
pub fn selected_detail(v:&Arc<Value>,st:&State)->Option<(String,Value)> {
    selected_detail_for(v,st,SUPPORTED)
}
pub fn selected_detail_for(v:&Arc<Value>,st:&State,features:&[&str])->Option<(String,Value)> {
    if st.current_hidden || !list_detail_for(v,st,features){return None;}
    let fallback;
    let rows=if let Some(cache)=st.prepared.as_ref().filter(|p|Arc::ptr_eq(&p.value,v)&&p.features == features&&p.page==st.page&&p.filter==st.filter&&p.open==st.open){&cache.rows}else{fallback=rows_for(v,st,features);&fallback};
    let at=if rows.get(st.sel).is_some_and(|r|selectable(&r.item)){st.sel}else{first(rows)};
    let row=rows.get(at)?;row.item["detail_panel"].is_object().then(||(row.id.clone(),row.item["detail_panel"].clone()))
}
pub fn sync_detail(st:&mut State,id:&str) {
    if st.detail_for!=id {
        if let Some(detail) = st.detail.take() {
            if !detail.composers.is_empty() { st.detail_composers.insert(st.detail_for.clone(), detail.composers); }
        }
        let composers = st.detail_composers.remove(id).unwrap_or_default();
        st.detail=Some(Box::new(State { composers, ..State::default() }));
        st.detail_for=id.into();
    }
    if st.detail.is_none(){st.detail=Some(Box::default());}
}

/// Declared composer identities on all pages and below collapsed/filtered rows, with owner-qualified details.
fn declared_composers(value: &Value, features: &[&str]) -> (HashSet<String>, HashMap<String, HashSet<String>>) {
    fn item(item: Value, id: String, rows: &mut HashSet<String>, details: &mut HashMap<String, HashSet<String>>, features: &[&str]) {
        if kind(&item) == "composer" { rows.insert(id.clone()); }
        if item["detail_panel"].is_object() { details.insert(id.clone(), declared_composers(&item["detail_panel"], features).0); }
        walk(item["children"].as_array().map(Vec::as_slice).unwrap_or(&[]), &format!("{id}/"), rows, details, features);
    }
    fn walk(items: &[Value], prefix: &str, rows: &mut HashSet<String>, details: &mut HashMap<String, HashSet<String>>, features: &[&str]) {
        for (row, id) in shown(items, prefix, features) { item(row, id, rows, details, features); }
    }
    let mut rows = HashSet::new(); let mut details = HashMap::new();
    for (row, id) in shown(value["toolbar"].as_array().map(Vec::as_slice).unwrap_or(&[]), "toolbar/", features) {
        item(row, id, &mut rows, &mut details, features);
    }
    if let Some(pages) = value["pages"].as_array() {
        for page in pages { walk(page["items"].as_array().map(Vec::as_slice).unwrap_or(&[]), "", &mut rows, &mut details, features); }
    } else { walk(value["items"].as_array().map(Vec::as_slice).unwrap_or(&[]), "", &mut rows, &mut details, features); }
    (rows, details)
}

/// The next selectable row from `from` in direction `delta` (any distance), clamped at the ends.
pub fn step(rows: &[Flat], from: usize, delta: i64) -> usize {
    if rows.is_empty() {
        return 0;
    }
    let dir = delta.signum();
    let mut i = from.min(rows.len() - 1) as i64;
    let mut left = delta.abs();
    let mut last_ok = if selectable(&rows[i as usize].item) { Some(i) } else { None };
    while left > 0 {
        i += dir;
        if i < 0 || i >= rows.len() as i64 {
            break;
        }
        if selectable(&rows[i as usize].item) {
            last_ok = Some(i);
            left -= 1;
        }
    }
    last_ok.map(|x| x as usize).unwrap_or_else(|| first(rows))
}

/// A panel with `follow: true` (feature `follow`, e.g. a log tail): while the reader is at the last row (or
/// hasn't moved yet), new rows keep the selection on the last row. Moving up or scrolling by hand stops it;
/// returning to the end resumes it. Clients without the feature show the same rows from the top.
pub fn follow(v: &Value, rows: &[Flat], st: &mut State) {
    if v["follow"] != true || st.manual_scroll || rows.is_empty() {
        return;
    }
    // The end of the conversation: the last selectable row of the scrolling list, not a toolbar or bottom-pinned
    // row (a composer, a waiting line). A selection on those stays put; the renderer keeps the list at its end.
    let Some(end) = rows.iter().rposition(|r| selectable(&r.item) && !r.pinned && !r.bottom) else { return };
    // Typing in a composer: the selection follows the composer row as rows arrive above it.
    if let Some(at) = st.editing.as_deref().and_then(|id| rows.iter().position(|r| r.id == id)) { st.sel = at; }
    let in_list = rows.get(st.sel).is_some_and(|r| !r.pinned && !r.bottom);
    // First shown (and not typing): start at the end. Later: keep the end while the reader is there.
    let first = st.follow_end.is_none() && st.editing.is_none();
    if first || in_list && st.follow_end.is_some_and(|was| st.sel >= was) {
        st.sel = end;
    }
    st.follow_end = Some(end);
}

/// The next (or previous) selectable row after `from` whose item has every field of `matching` (for example
/// `{"role": "user"}`); None when there is none (no wrap). `client.panel {action: next|prev, match}`.
pub fn find_row(rows: &[Flat], from: usize, forward: bool, matching: &Value) -> Option<usize> {
    let ok = |r: &Flat| selectable(&r.item) && matching.as_object().is_none_or(|m| m.iter().all(|(k, v)| r.item[k] == *v));
    if forward { (from + 1..rows.len()).find(|&i| ok(&rows[i])) } else { (0..from.min(rows.len())).rev().find(|&i| ok(&rows[i])) }
}

pub fn first(rows: &[Flat]) -> usize {
    rows.iter().position(|r| selectable(&r.item)).unwrap_or(0)
}

pub fn last(rows: &[Flat]) -> usize {
    rows.iter().rposition(|r| selectable(&r.item)).unwrap_or(0)
}


/// Activate a row: run its command (the caller does that), or open/close it if it only has children.
/// Returns the row to run, if any.
pub fn activate(rows: &[Flat], st: &mut State, i: usize) -> Option<Value> {
    if st.current_hidden { return None; }
    let r = rows.get(i)?;
    if !selectable(&r.item) {
        return None;
    }
    if kind(&r.item) == "chips" {
        let c = r.item["chips"].get(st.chip)?;
        return (c["command"].is_string() && c["disabled"] != true).then(|| c.clone());
    }
    if r.item["command"].is_string() {
        return Some(r.item.clone());
    }
    if disclosable(r) {
        st.open.insert(r.id.clone(), !r.expanded);
    } else if fold(&r.item).is_some() {
        let open = unfolded(r, st);
        st.open.insert(r.id.clone(), !open);
    }
    None
}

/// ←: close an open row, else go to its parent. →: open a closed row, else go to its first child.
pub fn left(rows: &[Flat], st: &mut State) {
    let Some(r) = rows.get(st.sel) else { return };
    if kind(&r.item) == "header" { return; }
    if r.has_children && r.expanded {
        st.open.insert(r.id.clone(), false);
    } else if fold(&r.item).is_some() && unfolded(r, st) {
        st.open.insert(r.id.clone(), false);
    } else if let Some(p) = r.parent {
        st.sel = p;
    }
}

pub fn right(rows: &[Flat], st: &mut State) {
    let Some(r) = rows.get(st.sel) else { return };
    if kind(&r.item) == "header" { return; }
    if r.has_children && !r.expanded {
        st.open.insert(r.id.clone(), true);
    } else if fold(&r.item).is_some() && !unfolded(r, st) {
        st.open.insert(r.id.clone(), true);
    } else if r.has_children && st.sel + 1 < rows.len() {
        st.sel += 1;
    }
}


#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn relay172_header_children_are_structural_not_disclosable() {
        for expanded in [false, true] { for saved in [false, true] {
            let value = serde_json::json!({"items":[{"id":"h","type":"header","text":"Queue","expanded":expanded,
                "child_table":{"columns":[{"width":10},{"width":"fill"}]},
                "children":[{"id":"one","text":"one","columns":["one","tail one"]},
                    {"id":"two","text":"two","columns":["two","tail two"]}]}]});
            let mut state = State::default();
            state.open.insert("h".into(), saved);
            let rows = rows(&value, &state);
            assert_eq!(rows.len(), 3);
            assert!(rows[0].expanded && rows[0].has_children && !disclosable(&rows[0]));
            assert!(rows.iter().all(|row| row.depth == 0));
            assert!(rows[1..].iter().all(|row| row.parent == Some(0)));
            assert!(rows[0].item["child_table"].is_object());
            let before = state.open.clone();
            assert!(activate(&rows, &mut state, 0).is_none());
            right(&rows, &mut state);
            left(&rows, &mut state);
            assert_eq!(state.open, before);
        }}
    }

    #[test]
    fn table_cells_draw_on_one_line() {
        let cell=|s:&str|cell_text(&Value::from(s));
        assert_eq!(cell("ls ~/.pi/agent1/ 2>/dev/null; cat ~/.pi/x\nauth.json"),"ls ~/.pi/agent1/ 2>/dev/null; cat ~/.pi/x⏎auth.json");
        assert_eq!(cell("a\r\nb\rc\u{2028}d\n\n"),"a⏎b⏎c⏎d","CRLF once, lone CR and LS break, trailing breaks dropped");
        assert_eq!(cell("a\tb\u{1b}[31mc\u{7f}"),"a b [31mc ","tabs and other controls become spaces");
        assert_eq!(cell_text(&Value::from(5)),"","non-text cells stay empty");
        let rows=rows(&serde_json::json!({"items":[{"text":"r","columns":["x\ny"]}]}),&State::default());
        assert_eq!(column_widths(&[serde_json::json!({})],&rows,30),vec![3],"sized as drawn: x⏎y");
    }

    #[test]
    fn replaced_composer_target_keeps_old_draft_and_pending_outcome_copy_only() {
        let old=serde_json::json!({"type":"composer","id":"session-old","text":"Old target","command":"send","args":{"epoch":"old"}});
        let next=serde_json::json!({"type":"composer","id":"session-new","text":"New target","command":"send","args":{"epoch":"new"}});
        let mut state=State::default();let mut draft=super::super::composer::Composer::new(&old);draft.editor.insert("old session draft");draft.sending=Some(old.clone());state.composers.insert("session-old".into(),draft);state.editing=Some("session-old".into());
        let notices=state.retire_composers(&serde_json::json!({"items":[next]}));
        assert!(!notices.is_empty());
        assert_eq!(state.retired_composers.len(),1,"removal is not permission to discard an old draft or uncertain send");
        let retained=state.retired_composers[0].input.lock().unwrap();
        assert_eq!(retained.editor.string(),"old session draft");
        assert!(retained.sending.is_some());assert!(state.editing.is_none());
        assert!(!state.composers.contains_key("session-new"),"no automatic draft transfer to the new target");
    }

    #[test]
    fn composer_lifetimes_follow_declarations_not_visibility_or_publication_revisions() {
        let row = serde_json::json!({"type":"composer","id":"c","text":"Target","command":"x","args":{"rev":1}});
        let mut st = State { filter: "not visible".into(), ..State::default() };
        let mut c = super::super::composer::Composer::new(&row);
        c.editor.insert("draft"); c.sending = Some(row.clone());
        st.composers.insert("c".into(), c);
        let mut current = row.clone(); current["args"]["rev"] = serde_json::json!(2);
        let value = serde_json::json!({"pages":[{"items":[]},{"items":[{"id":"closed","children":[current]}]}]});
        assert!(st.retire_composers(&value).is_empty());
        assert!(st.composers["c"].sending.is_some());
        let notices = st.retire_composers(&serde_json::json!({"items":[]}));
        assert_eq!(notices, ["Target: draft/outcome retained copy-only (its input box closed)"]);
        assert!(st.composers.is_empty());
        assert!(st.retire_composers(&serde_json::json!({"items":[]})).is_empty(), "report removal once");
        let mut unsent = super::super::composer::Composer::new(&row); unsent.editor.insert("unsent");
        st.composers.insert("c".into(), unsent);
        assert_eq!(st.retire_composers(&serde_json::json!({"items":[]})), ["Target: draft/outcome retained copy-only (its input box closed)"]);
        assert_eq!(st.retired_composers.len(),2);
    }

    #[test]
    fn reveal_combined_narrowing_uses_the_target_not_different_descendants() {
        for (text, kind, keep, expected_filter, expected_kind) in [
            ("Group", None, false, "", None), // Exact HOLD: alpha and kind=yes match different children.
            ("alpha", Some("yes"), true, "alpha", Some("yes")), // Already visible: preserve every choice.
            ("alpha", Some("no"), true, "alpha", None), // Target passes filter and keep, but not kind.
            ("Group", Some("no"), true, "", None), // Multiple obstructions; retain only the passing facet.
        ] {
            let mut group = serde_json::json!({"id":"group","text":text,"facets":{"keep":"ok"},"children":[
                {"id":"a","text":"alpha","facets":{"kind":"no","keep":"ok"}},
                {"id":"b","text":"beta","facets":{"kind":"yes","keep":"no"}}]});
            if let Some(kind) = kind { group["facets"]["kind"] = Value::from(kind); }
            let value = serde_json::json!({"facets":[{"key":"kind"},{"key":"keep"}],"items":[group]});
            let mut st = State { filter:"alpha".into(), column_sort:Some((0, true)), manual_scroll:true, ..Default::default() };
            st.facets.insert("kind".into(), "yes".into());
            if keep { st.facets.insert("keep".into(), "ok".into()); }
            st.open.insert("unrelated".into(), false);
            let notices = reveal(&value, &mut st, "group").expect("published parent can always be revealed");
            assert_eq!(rows(&value, &st)[st.sel].id, "group");
            assert_eq!(st.filter, expected_filter);
            assert_eq!(st.facets.get("kind").map(String::as_str), expected_kind);
            assert_eq!(st.facets.get("keep").map(String::as_str), keep.then_some("ok"));
            assert_eq!(st.open.get("unrelated"), Some(&false));
            assert_eq!(st.column_sort, Some((0, true))); assert!(!st.manual_scroll);
            assert_eq!(notices.iter().any(|n| n.starts_with("filter cleared")), expected_filter.is_empty());
            assert_eq!(notices.iter().any(|n| n.starts_with("facet kind cleared")), expected_kind.is_none());
            assert!(!notices.iter().any(|n| n.starts_with("facet keep cleared")));
        }
    }

    #[test]
    fn lazy_resync_reaches_hidden_children_and_detail_without_resetting_ordinary_rows() {
        let value = serde_json::json!({"items":[
            {"id":"plain","expanded":false,"children":[{"id":"nested","expanded":false,"on_toggle":{"command":"x"}}]},
            {"id":"owner","detail_panel":{"items":[{"id":"lazy","expanded":false,"on_toggle":{"command":"x"}}]}},
            {"id":"opening","expanded":true,"on_toggle":{"command":"x"}},
            {"id":"unspecified","on_toggle":{"command":"x"}}
        ]});
        let mut st = State::default();
        for id in ["plain", "nested", "opening", "unspecified"] { st.open.insert(id.into(), true); }
        sync_detail(&mut st, "owner");
        st.detail.as_mut().unwrap().open.insert("lazy".into(), true);
        st.resync_lazy(&value);
        assert!(!st.open.contains_key("nested"));
        assert!(!st.detail.as_ref().unwrap().open.contains_key("lazy"));
        for id in ["plain", "opening", "unspecified"] { assert_eq!(st.open.get(id), Some(&true)); }
    }

    #[test]
    fn lazy_resync_reaches_paged_details_on_an_unselected_page() {
        let page = |title: &str, items| serde_json::json!({"title":title,"items":items});
        let lazy = serde_json::json!({"id":"q","expanded":false,"has_children":true,"on_toggle":{"command":"x"}});
        let old_detail = Arc::new(serde_json::json!({"pages":[page("A",serde_json::json!([lazy.clone()])),page("B",serde_json::json!([]))]}));
        let mut st = State::default();
        sync_detail(&mut st, "owner");
        let detail = st.detail.as_mut().unwrap();
        detail.prepare(&old_detail);
        detail.open.insert("q".into(), true);
        detail.page = 1;
        detail.prepare(&old_detail); // q's page and its detail owner are both unselected at publication.
        let value = serde_json::json!({"pages":[page("selected",serde_json::json!([])),page("other",serde_json::json!([
            {"id":"owner","detail_panel":{"pages":[page("X",serde_json::json!([])),page("A",serde_json::json!([lazy])),page("B",serde_json::json!([]))]}}
        ]))]});
        st.resync_lazy(&value);
        let detail = st.detail.as_mut().unwrap();
        assert_eq!(detail.page, 2, "the detail follows its page title before reconciliation");
        assert!(!detail.open.contains_key("q"), "off-page owners still deliver their detail's closure");
    }

    #[test]
    fn column_sort_cycles_stably_with_nulls_and_keeps_selection_and_subtrees() {
        let v = Arc::new(serde_json::json!({"columns":[{"label":"Value","sortable":true}],
            "sorts":[{"key":"name"}], "toolbar":[{"text":"toolbar","columns":["0"]}], "items":[
            {"id":"ten","text":"ten","columns":["10"],"expanded":true,"children":[{"id":"child","text":"child"}]},
            {"id":"header","type":"text","text":"header","table_header":true,"columns":["Value"]},
            {"id":"two","text":"two","columns":["2"]},
            {"id":"tie","text":"tie","columns":["two"],"column_sort":[2]},
            {"id":"null","text":"null","columns":["ignored"],"column_sort":[null]},
            {"id":"missing","text":"missing","columns":[]},
            {"id":"pin","text":"pin","pin":"bottom","columns":["0"]}]}));
        let mut st = State { sel: 1, ..State::default() };
        let original = st.prepare(&v);
        let ids = |st: &State| rows(&v, st).iter().map(|r| r.id.clone()).collect::<Vec<_>>();
        cycle_column_sort(&v, &mut st, None, 0);
        assert_eq!(ids(&st), ["toolbar/0","two","header","tie","ten","child","null","missing","pin"]);
        assert_eq!(rows(&v, &st)[st.sel].id, "ten");
        assert_eq!(rows(&v, &st)[5].parent, Some(4));
        assert!(!Arc::ptr_eq(&original, &st.prepare(&v)), "sort invalidates cached rows");
        cycle_column_sort(&v, &mut st, None, 0);
        assert_eq!(ids(&st), ["toolbar/0","ten","child","header","two","tie","null","missing","pin"]);
        cycle_column_sort(&v, &mut st, None, 0);
        assert_eq!(ids(&st), original.rows.iter().map(|r| r.id.clone()).collect::<Vec<_>>());
        cycle_column_sort(&v, &mut st, None, 0);
        let no_sort: Vec<_> = SUPPORTED.iter().copied().filter(|f| *f != "column_sort").collect();
        assert_eq!(rows_for(&v, &st, &no_sort).iter().map(|r| r.id.clone()).collect::<Vec<_>>(), original.rows.iter().map(|r| r.id.clone()).collect::<Vec<_>>());
        choose_sort(&v, &mut st, Some("name"));
        assert_eq!(st.column_sort, None);
        cycle_column_sort(&v, &mut st, None, 0);
        assert_eq!(st.sort, None);
    }

    #[test]
    fn child_column_sort_is_local_and_text_sorts_case_insensitively() {
        let v = serde_json::json!({"items":[{"id":"g","text":"group","expanded":true,
            "child_table":{"columns":[{"sortable":true}]},"children":[
            {"id":"h","text":"header","table_header":true,"columns":["Name"]},
            {"id":"z","text":"z","columns":["zebra"],"expanded":true,"children":[{"id":"c","text":"child"}]},
            {"id":"a","text":"a","columns":["Alpha"]},
            {"id":"a2","text":"a2","columns":["alpha"]}]},
            {"id":"other","text":"other","expanded":true,"children":[{"id":"b","text":"b","columns":["b"]},{"id":"a3","text":"a3","columns":["a"]}]}]});
        let mut st = State { sel: 2, ..State::default() };
        cycle_column_sort(&v, &mut st, Some("g"), 0);
        let r = rows(&v, &st);
        assert_eq!(r.iter().map(|r|r.id.as_str()).collect::<Vec<_>>(), ["g","h","a","a2","z","c","other","b","a3"]);
        assert_eq!(r[st.sel].id, "z");
        assert_eq!(r[5].parent, Some(4));
        cycle_column_sort(&v, &mut st, Some("g"), 0);
        assert_eq!(rows(&v, &st)[2].id, "z");
        cycle_column_sort(&v, &mut st, Some("g"), 0);
        assert!(st.child_column_sorts.is_empty());
        cycle_column_sort(&v, &mut st, Some("other"), 0);
        assert!(st.child_column_sorts.is_empty(), "no schema: ignore");
    }

    #[test]
    fn column_sort_validates_schema_and_search_uses_display_order() {
        let v = serde_json::json!({"columns":[{"label":"Value","sortable":true},{"label":"Fixed"}],"items":[
            {"id":"z","text":"row z","columns":["z"]},
            {"id":"ten","text":"row ten","columns":[" 1e1 "]},
            {"id":"two","text":"row two","columns":["2"]},
            {"id":"null","text":"row null","columns":["ignored"],"column_sort":[]}]});
        let mut st = State::default();
        cycle_column_sort(&v, &mut st, None, 1);
        assert_eq!(st.column_sort, None, "non-sortable label is not a control");
        cycle_column_sort(&v, &mut st, None, 99);
        assert_eq!(st.column_sort, None);
        cycle_column_sort(&v, &mut st, None, 0);
        assert_eq!(rows(&v, &st).iter().map(|r| r.id.as_str()).collect::<Vec<_>>(), ["two","ten","z","null"]);
        assert_eq!(search(&v, &st, "row", SUPPORTED).iter().map(|(id,_)|id.as_str()).collect::<Vec<_>>(), ["two","ten","z","null"]);
        let mut changed = v.clone();
        changed["columns"][0]["sortable"] = serde_json::json!(false);
        assert_eq!(rows(&changed, &st)[0].id, "z", "stale saved sort is ignored");
    }

    #[test]
    fn composer_height_is_capped_for_drafts_past_u16_lines() {
        let item = serde_json::json!({"type": "composer", "rows": 3});
        for lines in [0usize, 1, 2, 3, 4, 65_535, 65_536, 65_537, 131_073, usize::MAX] {
            let want = lines.clamp(1, 3) as u16 + 1;
            assert_eq!(composer_height_for(&item, lines), want, "{lines} draft lines");
        }
    }

    #[test]
    fn follow_keeps_the_end_while_the_reader_is_there() {
        let panel = |n: usize| serde_json::json!({"follow": true, "items": (0..n).map(|i| serde_json::json!({"type": "text", "text": format!("line {i}"), "focusable": true})).collect::<Vec<_>>()});
        let mut st = State::default();
        let shown = |v: &Value, st: &mut State| { let r = rows(v, st); follow(v, &r, st); st.sel };
        assert_eq!(shown(&panel(3), &mut st), 2, "starts at the end");
        assert_eq!(shown(&panel(5), &mut st), 4, "new lines keep the end");
        st.sel = 1;
        assert_eq!(shown(&panel(8), &mut st), 1, "reading earlier lines stops following");
        st.sel = 7;
        assert_eq!(shown(&panel(9), &mut st), 8, "back at the end, follows again");
        let mut plain = State::default();
        let still = serde_json::json!({"items": [{"type": "text", "text": "a", "focusable": true}, {"type": "text", "text": "b", "focusable": true}]});
        assert_eq!(shown(&still, &mut plain), 0, "without follow nothing moves");
        // A bottom-pinned composer: the end is the last list row, and a selection on the composer stays there.
        let with_pin = |n: usize| { let mut v = panel(n); v["items"].as_array_mut().unwrap().push(serde_json::json!({"type": "composer", "id": "c", "text": "Message", "pin": "bottom"})); v };
        let pin_rows = |v: &Value, st: &mut State| { let r = rows_for(v, st, &["pin", "composer"]); follow(v, &r, st); st.sel };
        let mut st = State::default();
        assert_eq!(pin_rows(&with_pin(3), &mut st), 2, "the end is the last conversation row, not the composer");
        st.sel = 3;
        st.editing = Some("c".into());
        assert_eq!(pin_rows(&with_pin(5), &mut st), 5, "typing in the composer: the selection stays on it as rows arrive");
        assert_eq!(st.follow_end, Some(4));
        // First shown with the selection on a toolbar row (a log viewer's source picker): start at the end.
        let mut tb = panel(3);
        tb["toolbar"] = serde_json::json!([{"type": "select", "text": "Source", "options": []}]);
        let mut st = State::default();
        assert_eq!(pin_rows(&tb, &mut st), 3, "toolbar row 0, then list rows 1..=3");
    }

    #[test]
    fn facet_and_sort_choices_cycle_and_invalidate_prepared_rows() {
        let v = Arc::new(serde_json::json!({"facets": [{"key": "k"}], "sorts": [{"key": "n"}, {"key": "n", "desc": true}],
            "items": [{"text": "b", "facets": {"k": "x"}, "sort": {"n": "b"}}, {"text": "a", "facets": {"k": "y"}, "sort": {"n": "a"}}]}));
        let mut st = State::default();
        let all = st.prepare(&v);
        cycle_facet(&v, &mut st, SUPPORTED); assert_eq!(st.facets.get("k").map(String::as_str), Some("x"));
        let narrowed = st.prepare(&v); assert!(!Arc::ptr_eq(&all, &narrowed)); assert_eq!(narrowed.rows.len(), 1);
        assert_eq!(narrowed.total, 2, "the total counts every row, the shown count only matches");
        cycle_facet(&v, &mut st, SUPPORTED); assert_eq!(st.facets.get("k").map(String::as_str), Some("y"));
        cycle_facet(&v, &mut st, SUPPORTED); assert!(st.facets.is_empty(), "back to All");
        cycle_sort(&v, &mut st); assert_eq!(st.sort, Some(0));
        assert_eq!(st.prepare(&v).rows.iter().map(|r| r.item["text"].clone()).collect::<Vec<_>>(), vec!["a", "b"]);
        cycle_sort(&v, &mut st); cycle_sort(&v, &mut st); assert_eq!(st.sort, None, "back to the given order");
        choose_sort(&v, &mut st, Some("n")); assert_eq!(st.sort, Some(0));
        choose_facet(&v, &mut st, "unknown", Some("x")); assert!(st.facets.is_empty(), "undeclared keys are ignored");
        assert_eq!(sort_label(&v, &st).as_deref(), Some("n"));
    }

    #[test]
    fn the_shown_page_stays_when_a_page_is_added_before_it() {
        let v = |titles: &[&str]| serde_json::json!({"pages": titles.iter().map(|t| serde_json::json!({"title": t, "items": []})).collect::<Vec<_>>()});
        let mut st = State::default();
        st.keep_page(&v(&["Extensions", "Icons", "Keys"]));
        st.page = 2;  // the user went to Keys
        st.keep_page(&v(&["Extensions", "Icons", "Keys"]));
        assert_eq!(st.page, 2, "unchanged pages: the user's choice stands");
        st.keep_page(&v(&["Extensions", "Sidebar", "Icons", "Keys"]));
        assert_eq!(st.page, 3, "a page added before it: still Keys");
        st.keep_page(&v(&["Extensions", "Icons"]));
        assert_eq!(st.page, 3, "its page gone: the index stays (clamped when drawn)");
    }

    #[test]
    fn prepared_rows_reuse_only_when_value_and_shape_are_unchanged() {
        let value=Arc::new(serde_json::json!({"items":[{"id":"p","text":"parent","expanded":true,"children":[{"text":"child"}]}]}));
        let mut state=State::default(); let first=state.prepare(&value);
        assert_eq!(first.rows.len(),2);
        state.sel=1; state.top=3; state.chip=2;
        assert!(Arc::ptr_eq(&first,&state.prepare(&value)),"selection/scroll are not flattening inputs");
        state.open.insert("p".into(),false);
        let folded=state.prepare(&value); assert!(!Arc::ptr_eq(&first,&folded)); assert_eq!(folded.rows.len(),1);
        state.filter="child".into(); let filtered=state.prepare(&value); assert_eq!(filtered.rows.len(),2);
        assert!(!Arc::ptr_eq(&folded,&filtered));
        state.page=1; assert!(!Arc::ptr_eq(&filtered,&state.prepare(&value)));
        let current=state.prepare(&value);
        assert!(!Arc::ptr_eq(&current,&state.prepare(&Arc::new((*value).clone()))),"new content identity invalidates even identical JSON");
    }
}
