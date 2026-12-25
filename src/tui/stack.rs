//! Window-local real Stack viewports. Virtual offsets are never framebuffer dimensions.
use super::*;
use ratatui::widgets::Widget;

pub(super) struct Effective {
    pub source: Arc<Value>,
    pub presentation: crate::ui_model::adaptive::Presentation,
    pub dimensions: (u16, u16),
    pub value: Arc<Value>,
}

#[derive(Clone)]
pub(super) struct ReturnState {
    pub expanded: HashMap<String, bool>,
    pub anchor: Option<(String, u64)>,
    pub scroll: u64,
    pub anchor_index: usize,
}

#[derive(Default)]
pub(super) struct State {
    pub expanded: HashMap<String, bool>,
    pub anchor: Option<(String, u64)>,
    pub scroll: u64,
    pub anchor_index: usize,
    pub allocation: Option<(Vec<Value>, u64, u64, crate::ui_model::stack::Allocation)>,
}
#[derive(Clone, Default)]
pub(super) struct Occurrence {
    pub base: String,
    pub layout: String,
    pub view: String,
    pub path: Vec<usize>,
    pub stacks: Vec<(String, String, Vec<usize>)>,
    pub profiles: Vec<Value>,
}
#[derive(Clone)]
pub(super) struct Viewport {
    pub logical: Rect,
    pub crop: Rect,
    pub screen: Rect,
    pub clip: Rect,
    pub title_visible: bool,
    pub unframed: bool,
    pub input: Rect,
    pub safe: bool,
    pub fits: bool,
    pub stack: String,
    pub entry: String,
}
#[derive(Clone)]
pub(super) struct EntryHit {
    pub stack: String,
    pub entry: String,
    pub path: Vec<usize>,
    pub title: Rect,
    pub handle: Rect,
    pub body_rows: u16,
    pub minimum: u16,
    pub logical_title: u64,
}
#[derive(Clone)]
pub(super) struct ContainerHit {
    pub key: String,
    pub id: String,
    pub path: Vec<usize>,
    pub list: Rect,
    pub heading: Rect,
    pub frame: Option<(Rect, String)>,
    pub rail: Rect,
    pub max_scroll: u64,
    pub entries: Vec<EntryHit>,
}
pub(super) struct Resize {
    pub hit: EntryHit,
    pub source: (Option<String>, Option<u64>),
    pub press: u16,
    pub rows: u16,
}

fn occurrence_key(
    layout: &str,
    chain: &[(String, String, Vec<usize>)],
    leaf: &[usize],
    view: &str,
) -> String {
    let mut ids = vec![layout.to_owned()];
    for (stack, entry, _) in chain {
        ids.push(stack.clone());
        ids.push(entry.clone());
    }
    ids.push(serde_json::to_string(leaf).unwrap());
    ids.push(view.into());
    format!("@occ:{}", serde_json::to_string(&ids).unwrap())
}
pub(super) fn container_key(
    layout: &str,
    chain: &[(String, String, Vec<usize>)],
    id: &str,
) -> String {
    let mut ids = vec![layout.to_owned()];
    for (s, e, _) in chain {
        ids.push(s.clone());
        ids.push(e.clone());
    }
    ids.push(id.into());
    serde_json::to_string(&ids).unwrap()
}

impl App {
    pub(super) fn effective_panel(&self, key: &str, source: Arc<Value>) -> Arc<Value> {
        if !source["adaptive"].is_object() && !source["presentation"].is_object() {
            return source;
        }
        let bindings = self
            .occurrences
            .get(key)
            .map(|o| o.profiles.as_slice())
            .unwrap_or(&[]);
        let dimensions = self
            .hit
            .viewports
            .get(key)
            .map(|v| {
                let inner = if v.unframed {
                    v.logical
                } else {
                    Block::bordered().inner(v.logical)
                };
                (inner.width, inner.height)
            })
            .or_else(|| {
                self.hit
                    .leaves
                    .iter()
                    .find(|(v, _, _)| v == key)
                    .map(|(_, _, inner)| (inner.width, inner.height))
            })
            .unwrap_or((80, 24));
        let mut records = serde_json::Map::new();
        for binding in bindings {
            if let Some(b) = binding.as_object() {
                for doc in b.values().filter_map(Value::as_str) {
                    if let Some(value) = self.ws.entries.get(doc) {
                        records.insert(doc.into(), value.clone());
                    }
                }
            }
        }
        if let Some(doc) = source["presentation"]["settings"].as_str() {
            if let Some(value) = self.ws.entries.get(doc) {
                records.insert(doc.into(), value.clone());
            }
        }
        let presentation = crate::ui_model::adaptive::resolve(
            &source,
            bindings,
            &Value::Object(records),
            u64::from(dimensions.0),
            u64::from(dimensions.1),
        );
        let mut cache = self.panel_effective.lock().unwrap();
        if let Some(old) = cache.get(key).filter(|old| {
            Arc::ptr_eq(&old.source, &source)
                && old.presentation == presentation
                && old.dimensions == dimensions
        }) {
            return old.value.clone();
        }
        // Positional fallback IDs are assigned BEFORE omission; omission must never rebind a draft.
        fn identify(value: &mut Value, prefix: &str) {
            for field in ["items", "toolbar"] {
                if let Some(items) = value[field].as_array_mut() {
                    for (i, row) in items.iter_mut().enumerate() {
                        let id = row["id"].as_str().map(String::from).unwrap_or_else(|| {
                            if field == "toolbar" {
                                format!("toolbar/{i}")
                            } else {
                                format!("{prefix}{i}")
                            }
                        });
                        row["id"] = json!(id);
                        if let Some(children) = row["children"].as_array_mut() {
                            let mut nested = json!({"items":children});
                            identify(&mut nested, &format!("{id}/"));
                            row["children"] = nested["items"].take();
                        }
                    }
                }
            }
            if let Some(pages) = value["pages"].as_array_mut() {
                for page in pages {
                    identify(page, prefix);
                }
            }
        }
        let mut identified = source.as_ref().clone();
        identify(&mut identified, "");
        let mut display = crate::ui_model::adaptive::effective(&identified, &presentation);
        fn composer_fit(value: &mut Value, compact: bool, tiny: bool) {
            if value["type"] == "composer" {
                value["_tui_compact"] = json!(compact);
                value["_tui_tiny"] = json!(tiny);
            }
            for field in ["items", "toolbar", "children", "pages"] {
                if let Some(rows) = value[field].as_array_mut() {
                    for row in rows {
                        composer_fit(row, compact, tiny);
                    }
                }
            }
        }
        composer_fit(
            &mut display,
            presentation.compact,
            presentation.compact && (dimensions.1 < 6 || dimensions.0 < 24),
        );
        display["_tui_compact_panel"] = json!(presentation.compact);
        let value = Arc::new(display);
        let bytes = crate::limits::encoded_bytes(&value);
        cache.insert(
            key.into(),
            Effective {
                source,
                presentation,
                dimensions,
                value: value.clone(),
            },
            bytes,
        );
        value
    }

    pub(super) fn occurrence_selector(o: &Occurrence) -> Value {
        json!({"entries":o.stacks.iter().map(|(id,entry,_)|json!({"stack_id":id,"stack_entry_id":entry})).collect::<Vec<_>>(),"view":o.view})
    }

    pub(super) fn real_view<'a>(&'a self, key: &'a str) -> &'a str {
        self.occurrences
            .get(key)
            .map(|o| o.view.as_str())
            .unwrap_or(key)
    }
    fn occurrence_instance(&self, base: &str) -> String {
        match self.occurrence_generations.get(base).copied().unwrap_or(0) {
            0 => base.into(),
            generation => format!("{base}@{generation}"),
        }
    }
    pub(super) fn retired_input_rows(&self) -> Vec<PrefixRow> {
        fn add(state: &panel::State, out: &mut Vec<PrefixRow>) {
            for retired in &state.retired_composers {
                let c = retired.input.lock().unwrap();
                if !c.editor.text.is_empty() {
                    out.push(PrefixRow {
                        key: None,
                        label: format!("Copy retained draft · {} · removed target", c.label),
                        binding: json!({"command":"client.copy","args":{"text":c.editor.string()}}),
                    });
                }
                for recovery in &c.recoveries {
                    out.push(PrefixRow {
                        key: None,
                        label: format!(
                            "Copy {} submission · {} · not resent",
                            if recovery.pending {
                                "pending"
                            } else {
                                "unconfirmed"
                            },
                            c.label
                        ),
                        binding: json!({"command":"client.copy","args":{"text":recovery.text}}),
                    });
                }
            }
            if let Some(detail) = state.detail.as_deref() {
                add(detail, out);
            }
        }
        let mut rows = Vec::new();
        let mut keys: Vec<_> = self.pstate.keys().collect();
        keys.sort();
        for key in keys {
            add(&self.pstate[key], &mut rows);
        }
        rows
    }

    pub(super) fn state_has_input(state: &panel::State) -> bool {
        let owns = |c: &crate::ui_model::composer::Composer| {
            !c.editor.text.is_empty() || c.sending.is_some() || !c.recoveries.is_empty()
        };
        !state.retired_composers.is_empty()
            || state.composers.values().any(owns)
            || state
                .detail_composers
                .values()
                .flat_map(|rows| rows.values())
                .any(owns)
            || state.detail.as_deref().is_some_and(Self::state_has_input)
    }

    pub(super) fn collect_occurrences(&mut self) {
        #[derive(Default)]
        struct Declarations {
            occurrences: HashMap<String, Occurrence>,
            containers: HashMap<String, HashSet<String>>,
        }
        fn visit(
            node: &Value,
            layout: &str,
            path: &mut Vec<usize>,
            leaf: &mut Vec<usize>,
            chain: &mut Vec<(String, String, Vec<usize>)>,
            profiles: &mut Vec<Value>,
            out: &mut Declarations,
        ) {
            if let Some(view) = node["view"].as_str() {
                let key = occurrence_key(layout, chain, leaf, view);
                out.occurrences.insert(
                    key.clone(),
                    Occurrence {
                        base: key,
                        layout: layout.into(),
                        view: view.into(),
                        path: path.clone(),
                        stacks: chain.clone(),
                        profiles: profiles.clone(),
                    },
                );
            } else if let Some(children) = node["children"].as_array() {
                for (i, c) in children.iter().enumerate() {
                    path.push(i);
                    leaf.push(i);
                    visit(c, layout, path, leaf, chain, profiles, out);
                    leaf.pop();
                    path.pop();
                }
            } else if let Some(tabs) = node["tabs"].as_array() {
                let stack = node["presentation"] == "stack";
                if stack {
                    out.containers.insert(
                        container_key(layout, chain, node["id"].as_str().unwrap_or("")),
                        tabs.iter()
                            .filter_map(|t| t["id"].as_str().map(String::from))
                            .collect(),
                    );
                }
                for (i, t) in tabs.iter().enumerate() {
                    if stack {
                        chain.push((
                            node["id"].as_str().unwrap_or("").into(),
                            t["id"].as_str().unwrap_or("").into(),
                            path.clone(),
                        ));
                        profiles.insert(0, node["profiles"].clone());
                    }
                    path.push(i);
                    let mut child_leaf = if stack {
                        Vec::new()
                    } else {
                        let mut p = leaf.clone();
                        p.push(i);
                        p
                    };
                    visit(
                        &t["node"],
                        layout,
                        path,
                        &mut child_leaf,
                        chain,
                        profiles,
                        out,
                    );
                    path.pop();
                    if stack {
                        chain.pop();
                        profiles.remove(0);
                    }
                }
            }
        }
        let mut declarations = Declarations::default();
        for (key, root) in &self.ws.entries {
            if let Some(layout) = key.strip_prefix("layout/") {
                visit(
                    root,
                    layout,
                    &mut vec![],
                    &mut vec![],
                    &mut vec![],
                    &mut vec![],
                    &mut declarations,
                );
            }
        }
        self.stacks.retain(|key, state| {
            let Some(entries) = declarations.containers.get(key) else {
                return false;
            };
            state.expanded.retain(|id, _| entries.contains(id));
            true
        });
        if let Some(saved) = self.zoom_return.as_mut() {
            saved.retain(|key, state| {
                let Some(entries) = declarations.containers.get(key) else {
                    return false;
                };
                state.expanded.retain(|id, _| entries.contains(id));
                true
            });
        }
        let declared = declarations.occurrences;
        let mut standalone = HashMap::<String, usize>::new();
        for occurrence in declared.values().filter(|o| o.stacks.is_empty()) {
            *standalone.entry(occurrence.view.clone()).or_default() += 1;
        }
        let declared: HashMap<_, _> = declared
            .into_iter()
            .map(|(base, o)| {
                let plain = o.stacks.is_empty() && standalone[&o.view] == 1;
                let key = if plain
                    && self.occurrence_generations.get(&base).copied().unwrap_or(0) == 0
                    && self
                        .plain_occurrence_claims
                        .entry(o.view.clone())
                        .or_insert_with(|| base.clone())
                        .as_str()
                        == base.as_str()
                {
                    o.view.clone()
                } else {
                    self.occurrence_instance(&base)
                };
                (key, o)
            })
            .collect();
        // Hiding is not deletion. Only confirmed declaration loss retires occurrence-local state.
        let gone: Vec<_> = self
            .occurrences
            .keys()
            .filter(|key| !declared.contains_key(*key))
            .cloned()
            .collect();
        for key in gone {
            let base = self.occurrences[&key].base.clone();
            let generation = self.occurrence_generations.entry(base).or_default();
            *generation = generation.saturating_add(1);
            if self.pstate.get(&key).is_some_and(Self::state_has_input) {
                self.retired_inputs.insert(key.clone());
                self.message="Removed occurrence: draft/outcome retained locally; recovery menu can copy it, never resend".into();
                let state = self.pstate.get_mut(&key).unwrap();
                state.retire_composers_for(&Value::Null, panel::SUPPORTED);
                state.release_presentation();
            } else {
                let plain = self.occurrences[&key].view == key
                    && self.ws.entries.contains_key(&format!("view/{key}"));
                if plain {
                    if let Some(state) = self.pstate.get_mut(&key) {
                        state.release_presentation();
                    }
                } else {
                    self.pstate.remove(&key);
                }
            }
            self.panel_values.lock().unwrap().remove(&key);
            self.panel_effective.lock().unwrap().remove(&key);
            self.panel_dependencies.lock().unwrap().remove(&key);
            self.retire_terminal(&key);
        }
        self.occurrences = declared;
    }

    #[allow(clippy::too_many_arguments)]
    pub(super) fn walk_stacks(
        &mut self,
        node: &Value,
        width: u16,
        height: u16,
        x: i64,
        y: i64,
        clip: Rect,
        path: &mut Vec<usize>,
        leaf: &mut Vec<usize>,
        chain: &mut Vec<(String, String, Vec<usize>)>,
        slot: Option<(String, String, bool)>,
        hit: &mut Hit,
        buf: &mut Buffer,
        pal: &Palette,
        icons: &Icons,
        tabbar: &[Item],
        tabstyle: &crate::ui_model::tabbar::Style,
    ) {
        if width == 0 || height == 0 {
            return;
        }
        let screen = visible(x, y, width, height, clip);
        if let Some(view) = node["view"].as_str() {
            let candidate = occurrence_key(
                self.window.shown(&self.ws).as_deref().unwrap_or(""),
                chain,
                leaf,
                view,
            );
            let candidate = self.occurrence_instance(&candidate);
            let key = if self.occurrences.contains_key(&candidate) {
                candidate
            } else {
                view.into()
            };
            let logical = Rect::new(0, 0, width, height);
            let inner = if slot.is_some() {
                logical
            } else {
                Block::bordered().inner(logical)
            };
            let inner_screen = visible(
                x + i64::from(inner.x),
                y + i64::from(inner.y),
                inner.width,
                inner.height,
                clip,
            );
            hit.leaves.push((key.clone(), screen, inner_screen));
            hit.leaf_paths.push(path.clone());
            if !chain.is_empty() {
                let unframed = slot.is_some();
                let (stack, entry, label) = slot.unwrap_or_else(|| {
                    let (id, entry, _) = chain.last().unwrap();
                    (
                        container_key(
                            self.window.shown(&self.ws).as_deref().unwrap_or(""),
                            &chain[..chain.len() - 1],
                            id,
                        ),
                        entry.clone(),
                        y >= i64::from(clip.y) && y < i64::from(clip.bottom()),
                    )
                });
                let crop = if screen.width == 0 || screen.height == 0 {
                    Rect::default()
                } else {
                    Rect::new(
                        (i64::from(screen.x) - x).max(0) as u16,
                        (i64::from(screen.y) - y).max(0) as u16,
                        screen.width,
                        screen.height,
                    )
                };
                let fits = if self.view_kind(&key) == "terminal" {
                    u64::from(logical.height) + 1 <= u64::from(clip.height)
                        && logical.width <= clip.width
                } else {
                    clip.height >= 3 && clip.width >= 12
                };
                hit.viewports.insert(
                    key,
                    Viewport {
                        logical,
                        crop,
                        screen,
                        clip,
                        title_visible: label,
                        unframed,
                        input: inner,
                        safe: false,
                        fits,
                        stack,
                        entry,
                    },
                );
            }
            return;
        }
        if node["presentation"] == "stack" {
            let Some(tabs) = node["tabs"].as_array() else {
                return;
            };
            let id = node["id"].as_str().unwrap_or("");
            let key = container_key(
                self.window.shown(&self.ws).as_deref().unwrap_or(""),
                chain,
                id,
            );
            let heading = visible(x, y, width, 1, clip);
            // The pane title replaces the heading, rather than adding a second row.
            // Nested Stacks keep their existing plain heading and line-free children.
            let frame = chain.is_empty().then(|| (
                screen, format!(" {} ", node["title"].as_str().unwrap_or(id))
            ));
            let (x, width, rows) = if frame.is_some() {
                (x + 1, width.saturating_sub(2), height.saturating_sub(2))
            } else {
                (x, width, height.saturating_sub(1))
            };
            let list_y = y + 1;
            let mut entries = tabs.clone();
            let state = self.stacks.entry(key.clone()).or_default();
            state
                .expanded
                .retain(|id, _| tabs.iter().any(|t| t["id"] == id.as_str()));
            for entry in &mut entries {
                if let Some(expanded) = state.expanded.get(entry["id"].as_str().unwrap_or("")) {
                    entry["expanded"] = json!(expanded);
                }
                let rows = self.stack_drag.as_ref()
                    .filter(|d| d.hit.stack == key && entry["id"] == d.hit.entry).map(|d| d.rows)
                    .or_else(|| self.collection_overrides.get(&(key.clone(), entry["id"].as_str().unwrap_or("").to_string())).copied());
                if let Some(rows) = rows {
                    entry["size"] = json!({"cells":rows});
                }
            }
            let inputs: Vec<_> = entries
                .iter()
                .map(
                    |e| json!({"expanded":e["expanded"],"size":e["size"],"min_rows":e["min_rows"]}),
                )
                .collect();
            let allocation = match state.allocation.as_ref().filter(|(old, h, w, _)| {
                old == &inputs && *h == u64::from(rows) && *w == u64::from(width)
            }) {
                Some((_, _, _, a)) => a.clone(),
                None => match crate::ui_model::stack::allocate(
                    &entries,
                    u64::from(rows),
                    u64::from(width),
                ) {
                    Ok(a) => {
                        state.allocation =
                            Some((inputs, u64::from(rows), u64::from(width), a.clone()));
                        a
                    }
                    Err(error) => {
                        self.message = error.into();
                        return;
                    }
                },
            };
            // Allocation API is the renderer-independent contract; no transcript participates.
            let extent = allocation.extent;
            let max_scroll = extent.saturating_sub(u64::from(rows));
            if let Some((anchor, offset)) = &state.anchor {
                let i = tabs
                    .iter()
                    .position(|t| t["id"] == anchor.as_str())
                    .unwrap_or(state.anchor_index.min(tabs.len().saturating_sub(1)));
                if let Some(child) = allocation.children.get(i) {
                    state.scroll =
                        child.title + (*offset).min(child.end.saturating_sub(child.title + 1));
                }
            }
            state.scroll = state.scroll.min(max_scroll);
            let scroll = state.scroll;
            state.anchor = tabs
                .iter()
                .enumerate()
                .rev()
                .find(|(i, _)| allocation.children[*i].title <= scroll)
                .map(|(i, t)| {
                    state.anchor_index = i;
                    (
                        t["id"].as_str().unwrap_or("").into(),
                        scroll - allocation.children[i].title,
                    )
                });
            let list = visible(x, list_y, width, rows, clip);
            let usable = allocation.width as u16;
            let rail = if allocation.overflow {
                visible(x + i64::from(width.saturating_sub(1)), list_y, 1, rows, clip)
            } else {
                Rect::default()
            };
            if frame.is_none() && heading.height > 0 && heading.width > 1 {
                buf.set_stringn(
                    heading.x + 1,
                    heading.y,
                    node["title"].as_str().unwrap_or(id),
                    heading.width.saturating_sub(1) as usize,
                    pal.style(None),
                );
            }
            if rail.height > 0 {
                for row in rail.y..rail.bottom() {
                    buf.set_string(rail.x, row, "│", pal.style(Some("dim")));
                }
                let thumb = (u64::from(rows) * scroll / extent.max(1))
                    .min(u64::from(rows.saturating_sub(1))) as u16;
                let mark = visible(
                    x + i64::from(width.saturating_sub(1)),
                    list_y + i64::from(thumb),
                    1,
                    1,
                    clip,
                );
                if mark.height > 0 {
                    buf.set_string(mark.x, mark.y, "┃", pal.style(Some("accent")));
                }
            }
            let mut container = ContainerHit {
                key: key.clone(),
                id: id.into(),
                path: path.clone(),
                list,
                heading,
                frame,
                rail,
                max_scroll,
                entries: vec![],
            };
            for (i, t) in tabs.iter().enumerate() {
                let entry = t["id"].as_str().unwrap_or("").to_string();
                let title_y = list_y + allocation.children[i].title as i64 - scroll as i64;
                let title = visible(x, title_y, usable, 1, list);
                let body_rows = allocation.children[i].body_rows as u16;
                let handle_y = allocation.children[i]
                    .handle
                    .map(|row| list_y + row as i64 - scroll as i64);
                let handle = handle_y
                    .map(|hy| visible(x, hy, usable, 1, list))
                    .unwrap_or_default();
                let e = EntryHit {
                    stack: key.clone(),
                    entry: entry.clone(),
                    path: path.clone(),
                    title,
                    handle,
                    body_rows,
                    minimum: t["min_rows"].as_u64().unwrap_or(1) as u16,
                    logical_title: allocation.children[i].title,
                };
                if title.height > 0 {
                    let status = self.stack_status(t);
                    let chip = t["node"]["view"].as_str().and_then(|view| {
                        let mut child_chain=chain.clone();child_chain.push((id.into(),entry.clone(),path.clone()));
                        let candidate=occurrence_key(self.window.shown(&self.ws).as_deref().unwrap_or(""),&child_chain,&[],view);
                        let candidate=self.occurrence_instance(&candidate);
                        let source=if self.occurrences.contains_key(&candidate){candidate}else{view.to_string()};
                        let value=self.panel_source(&source);
                        let state=self.pstate.get(&source).cloned().unwrap_or_default();
                        let items=panel::status_items(&value,&state);
                        let action=panel::status_control(&items,usize::from(title.width.saturating_sub(10)),title.width<60,icons)?;
                        let label=format!("[{}]",action["text"].as_str()?);
                        let w=icons::width(&label);
                        let rect=Rect::new(title.right().saturating_sub(w),title.y,w,1);
                        (rect.intersection(title)==rect&&title.width>=w+8).then_some((source,action,label,rect))
                    });
                    let marker = if self.stack_title.as_ref() == Some(&(key.clone(), entry.clone()))
                    {
                        ">"
                    } else {
                        " "
                    };
                    let caret = if body_rows > 0 { "▾" } else { "▸" };
                    let state = status
                        .status
                        .strip_prefix('●')
                        .map(str::trim_start)
                        .unwrap_or(&status.status);
                    let narrow = !state.is_empty()
                        && usize::from(title.width) < usize::from(icons::width(state)) + 11;
                    let prefix = if title.width < 5 {
                        String::new()
                    } else if narrow {
                        format!("{marker}{caret}")
                    } else {
                        format!("{marker}{caret} ")
                    };
                    let separator = if narrow { " " } else { " · " };
                    let separation = usize::from(icons::width(separator));
                    let fixed = usize::from(icons::width(&prefix)) + 1;
                    let width = usize::from(title.width).saturating_sub(chip.as_ref().map(|(_,_,_,r)|usize::from(r.width)+1).unwrap_or(0));
                    let name_reserve =
                        if !status.title.is_empty() && width >= fixed + separation + 7 {
                            4
                        } else {
                            0
                        };
                    let state = icons::truncate(
                        state,
                        width.saturating_sub(fixed + separation + name_reserve),
                    );
                    let status_width = if state.is_empty() {
                        0
                    } else {
                        separation + usize::from(icons::width(&state))
                    };
                    let name = icons::truncate(
                        &status.title,
                        width.saturating_sub(fixed + status_width + 1),
                    );
                    let mut text = vec![
                        Span::raw(prefix),
                        Span::styled("●", pal.style(Some(&status.style))),
                    ];
                    if !name.is_empty() {
                        text.push(Span::raw(format!(" {name}")));
                    }
                    if !state.is_empty() {
                        text.push(Span::styled(
                            format!("{separator}{state}"),
                            pal.style(Some("dim")),
                        ));
                    }
                    ratatui::widgets::Widget::render(
                        Paragraph::new(Line::from(text)).style(pal.style(None)),
                        title,
                        buf,
                    );
                    if let Some((source,action,label,rect))=chip {
                        buf.set_string(rect.x,rect.y,label,pal.style(Some("control")));
                        if let Some(glyph)=action["_status_glyph"].as_str(){buf.set_string(rect.x+1,rect.y,glyph,pal.style(action["_status_style"].as_str()));}
                        hit.title_actions.push((rect,source,action));
                    }
                }
                if handle.height > 0 {
                    let active = self
                        .stack_drag
                        .as_ref()
                        .is_some_and(|d| d.hit.stack == key && d.hit.entry == entry);
                    let hovered = self.pointer.is_some_and(|p| handle.contains(p))
                        || self.stack_title.as_ref() == Some(&(key.clone(), entry.clone()));
                    let style = pal.style(Some(if active || hovered { "accent" } else { "dim" }));
                    buf.set_string(
                        handle.x,
                        handle.y,
                        ratatui::symbols::border::PLAIN.bottom_left,
                        style,
                    );
                    if handle.width > 1 {
                        buf.set_string(
                            handle.right() - 1,
                            handle.y,
                            ratatui::symbols::border::PLAIN.bottom_right,
                            style,
                        );
                    }
                    if (hovered || active) && handle.width > 4 {
                        let hint = if active {
                            format!(" {body_rows} rows · resizing ")
                        } else {
                            " drag to resize ".into()
                        };
                        let hint_width = icons::width(&hint).min(handle.width.saturating_sub(4));
                        buf.set_stringn(
                            handle.x + (handle.width - hint_width) / 2,
                            handle.y,
                            hint,
                            hint_width as usize,
                            pal.style(Some(if active { "accent" } else { "dim" })),
                        );
                    }
                }
                container.entries.push(e);
                if body_rows == 0 {
                    continue;
                }
                chain.push((id.into(), entry.clone(), path.clone()));
                path.push(i);
                self.walk_stacks(
                    &t["node"],
                    usable,
                    body_rows,
                    x,
                    title_y + 1,
                    list,
                    path,
                    &mut vec![],
                    chain,
                    Some((key.clone(), entry, title.height > 0)),
                    hit,
                    buf,
                    pal,
                    icons,
                    tabbar,
                    tabstyle,
                );
                path.pop();
                chain.pop();
            }
            hit.stacks.push(container);
            return;
        }
        // Reuse the existing ordinary split/tab allocator and chrome, replacing only immediate
        // children with placeholders. Subtrees remain normal renderers, including nested Stacks.
        let children = node["children"].as_array();
        let tabs = node["tabs"].as_array();
        let mut shell = node.clone();
        if let Some(children) = children {
            for i in 0..children.len() {
                shell["children"][i] = json!({"view":i.to_string()});
            }
        } else if let Some(tabs) = tabs {
            for i in 0..tabs.len() {
                shell["tabs"][i]["node"] = json!({"view":i.to_string()});
            }
        } else {
            return;
        }
        let crop = if screen.width == 0 || screen.height == 0 {
            Rect::default()
        } else {
            Rect::new(
                (i64::from(screen.x) - x).max(0) as u16,
                (i64::from(screen.y) - y).max(0) as u16,
                screen.width,
                screen.height,
            )
        };
        let mut scratch = Buffer::empty(crop);
        let mut local = Hit::default();
        walk(
            &shell,
            Rect::new(0, 0, width, height),
            path,
            &self.overrides,
            tabbar,
            tabstyle,
            &mut local,
            &mut scratch,
            pal,
            icons,
        );
        copy_buffer(&scratch, buf, x, y, clip);
        for (p, i, r) in local.tabs {
            let r = visible(
                x + i64::from(r.x),
                y + i64::from(r.y),
                r.width,
                r.height,
                clip,
            );
            if r.width > 0 && r.height > 0 {
                hit.tabs.push((p, i, r));
            }
        }
        for (p, r) in local.tab_overflows {
            let r = visible(x + i64::from(r.x), y + i64::from(r.y), r.width, r.height, clip);
            if r.width > 0 && r.height > 0 { hit.tab_overflows.push((p, r)); }
        }
        for (r, item, ctx) in local.buttons {
            let r = visible(
                x + i64::from(r.x),
                y + i64::from(r.y),
                r.width,
                r.height,
                clip,
            );
            if r.width > 0 && r.height > 0 {
                hit.buttons.push((r, item, ctx));
            }
        }
        // Ordinary dividers outside a clipped viewport retain their established drag mechanism.
        if x >= 0 && y >= 0 && screen.width == width && screen.height == height {
            for mut d in local.dividers {
                d.parent.x += x as u16;
                d.parent.y += y as u16;
                for r in &mut d.children {
                    r.x += x as u16;
                    r.y += y as u16;
                }
                hit.dividers.push(d);
            }
        }
        for (index, rect, _) in local.leaves {
            let i = index.parse::<usize>().unwrap();
            let child = children
                .and_then(|c| c.get(i))
                .or_else(|| tabs.and_then(|t| t.get(i)).map(|t| &t["node"]));
            if let Some(child) = child {
                path.push(i);
                leaf.push(i);
                self.walk_stacks(
                    child,
                    rect.width,
                    rect.height,
                    x + i64::from(rect.x),
                    y + i64::from(rect.y),
                    clip,
                    path,
                    leaf,
                    chain,
                    None,
                    hit,
                    buf,
                    pal,
                    icons,
                    tabbar,
                    tabstyle,
                );
                leaf.pop();
                path.pop();
            }
        }
    }

    /// Paint only after the normal leaf/title focus reconciliation, including the first frame.
    pub(super) fn paint_stack_frames(&self, buf: &mut Buffer, pal: &Palette) {
        let title = self.stack_title.as_ref().and_then(|(key, _)|
            self.hit.stacks.iter().find(|stack| &stack.key == key));
        let body = self.leaves.get(self.focus).and_then(|key| self.occurrences.get(key));
        for stack in &self.hit.stacks {
            let Some((rect, title_text)) = &stack.frame else { continue; };
            let focused = if self.stack_title.is_some() {
                title.is_some_and(|selected| selected.path.starts_with(&stack.path))
            } else {
                body.is_some_and(|occurrence| occurrence.stacks.iter().any(|(id, ..)| id == &stack.id))
            };
            // Same ordinary-pane Block and palette style; no background fill.
            Block::bordered().title(title_text.as_str()).border_style(pal.border(focused)).render(*rect, buf);
        }
    }

    pub(super) fn occurrence_target(
        &mut self,
        command: &str,
        args: &Value,
        ctx: &Value,
        field: &str,
    ) -> Option<Value> {
        let selector = args.get("occurrence").filter(|v| !v.is_null()).or_else(|| {
            ctx.get("occurrence").filter(|s| {
                args[field].as_str().is_none_or(|target| {
                    !target.starts_with("@occ:") && self.real_view(target) == s["view"]
                })
            })
        });
        if let Some(selector) = selector {
            let valid = selector["view"].is_string()
                && selector["entries"].as_array().is_some_and(|entries| {
                    entries.len() <= 32
                        && entries
                            .iter()
                            .all(|e| e["stack_id"].is_string() && e["stack_entry_id"].is_string())
                });
            let layout = args["layout"].as_str().or_else(|| ctx["layout"].as_str());
            if !valid || layout.is_some_and(|l| self.window.shown(&self.ws).as_deref() != Some(l)) {
                self.message = "Occurrence target is invalid or belongs to another layout".into();
                return None;
            }
        }
        let Some(target) = args[field]
            .as_str()
            .or_else(|| selector.and_then(|s| s["view"].as_str()))
        else {
            return Some(args.clone());
        };
        if selector.is_some_and(|s| s["view"] != self.real_view(target)) {
            self.message = "Occurrence does not identify that view".into();
            return None;
        }
        let invoking_layout = self.window.shown(&self.ws);
        let matches = |o: &Occurrence| {
            invoking_layout.as_deref() == Some(o.layout.as_str())
                && selector.is_none_or(|s| Self::occurrence_selector(o)["entries"] == s["entries"])
        };
        if let Some(o) = self
            .occurrences
            .get(target)
            .filter(|_| target.starts_with("@occ:"))
        {
            if matches(o) {
                return Some(args.clone());
            }
            self.message = "That occurrence is no longer declared".into();
            return None;
        }
        if target == "@popup"
            || selector.is_none()
                && [&self.overlay, &self.under]
                    .iter()
                    .any(|o| matches!(o,Some(Overlay::Popup{view,..}) if view==target))
        {
            return Some(args.clone());
        }
        if let Some(key) = ctx["panel"].as_str().filter(|key| {
            matches!(command, "client.composer" | "client.panel")
                && self.real_view(key) == target
                && self.occurrences.get(*key).is_some_and(matches)
        }) {
            let mut args = args.clone();
            args[field] = json!(key);
            return Some(args);
        }
        let mut targets: Vec<_> = self
            .occurrences
            .iter()
            .filter(|(_, o)| o.view == target && matches(o))
            .map(|(key, _)| key.clone())
            .collect();
        if selector.is_none_or(|s| s["entries"].as_array().is_some_and(Vec::is_empty)) {
            targets.extend(
                self.leaves
                    .iter()
                    .filter(|key| key.as_str() == target)
                    .cloned(),
            );
        }
        targets.sort();
        targets.dedup();
        let ambiguous = targets.len() > 1;
        if command == "client.focus" || command == "client.panel" {
            targets.retain(|key| {
                if command == "client.focus" && self.zoomed.is_some() {
                    self.normal_visible.contains(key)
                } else {
                    self.hit
                        .leaves
                        .iter()
                        .any(|(v, r, _)| v == key && r.width > 0 && r.height > 0)
                }
            });
        }
        if targets.len() == 1 && !ambiguous {
            let mut args = args.clone();
            args[field] = json!(targets[0]);
            return Some(args);
        }
        if !targets.is_empty() && ambiguous {
            let items = targets
                .iter()
                .map(|key| {
                    let label = self
                        .occurrences
                        .get(key)
                        .map(|o| {
                            format!(
                                "{} · {} · {:?}",
                                target,
                                o.stacks
                                    .iter()
                                    .map(|(s, e, _)| format!("{s}/{e}"))
                                    .collect::<Vec<_>>()
                                    .join(" / "),
                                o.path
                            )
                        })
                        .unwrap_or_else(|| format!("{target} · standalone"));
                    let mut chosen = args.clone();
                    chosen[field] = json!(key);
                    if let Some(o) = self.occurrences.get(key) {
                        chosen["occurrence"] = Self::occurrence_selector(o);
                    }
                    Item::from_entry(&json!({"label":label,"command":command,"args":chosen}))
                })
                .collect();
            self.open_over(Overlay::Menu {
                items,
                ctx: ctx.clone(),
                sel: 0,
                at: Position::default(),
                query: String::new(),
                mouse: false,
                title: None, description: None,
            });
            return None;
        }
        if selector.is_some() {
            self.message = "That occurrence is not visible or no longer declared".into();
            None
        } else {
            Some(args.clone())
        }
    }

    pub(super) fn zoom_structural(&mut self, ctx: &Value) -> bool {
        let Some(id) = ctx["stack_id"]
            .as_str()
            .filter(|_| ctx["occurrence"].is_null())
        else {
            return false;
        };
        let entry = ctx["stack_entry_id"].as_str();
        let layout = self.window.shown(&self.ws);
        let mut targets: Vec<_> = self
            .occurrences
            .iter()
            .filter(|(_, o)| {
                Some(o.layout.as_str()) == layout.as_deref()
                    && o.stacks
                        .iter()
                        .any(|(s, e, _)| s == id && entry.is_none_or(|entry| e == entry))
            })
            .map(|(key, o)| (key.clone(), o.view.clone(), o.path.clone()))
            .collect();
        targets.sort();
        if targets.is_empty() {
            self.message = "No view occurrence in that Stack target".into();
        } else {
            let items=targets.iter().map(|(key,view,path)|Item::from_entry(&json!({"label":format!("{view} · {path:?}"),"command":"client.zoom","args":{"view":key,"enabled":true}}))).collect();
            self.open_over(Overlay::Menu {
                items,
                ctx: ctx.clone(),
                sel: 0,
                at: Position::default(),
                query: String::new(),
                mouse: false,
                title: None, description: None,
            });
        }
        true
    }

    pub(super) fn reveal_occurrence(&mut self, args: &Value, ctx: &Value) -> Option<String> {
        if self.child_capture() {
            self.message = "Finish the current mouse gesture before revealing a view".into();
            return None;
        }
        let resolved = self.occurrence_target("client.stack", args, ctx, "view")?;
        let key = resolved["view"].as_str()?.to_string();
        let Some(o) = self.occurrences.get(&key).cloned() else {
            self.message = "Occurrence is no longer declared".into();
            return None;
        };
        for (index, (id, entry, _)) in o.stacks.iter().enumerate() {
            let stack = container_key(&o.layout, &o.stacks[..index], id);
            self.remember_zoom_stack(&stack);
            let state = self.stacks.entry(stack.clone()).or_default();
            state.expanded.insert(entry.clone(), true);
            state.anchor = Some((entry.clone(), 0));
            for v in self.hit.viewports.values_mut().filter(|v| v.stack == stack) {
                v.safe = false;
            }
        }
        let Some((layout, mut root)) = self.active_layout() else {
            return None;
        };
        let mut changed = false;
        for depth in 0..o.path.len() {
            if let Some(node) = node_at_mut(&mut root, &o.path[..depth]) {
                if node["tabs"].is_array()
                    && node["presentation"] != "stack"
                    && node["active"].as_u64().unwrap_or(0) != o.path[depth] as u64
                {
                    node["active"] = json!(o.path[depth]);
                    changed = true;
                }
            }
        }
        if changed {
            self.apply("reveal occurrence",json!([{"op":"set","key":format!("layout/{layout}"),"expect":self.active_layout_key().1,"value":root}]),crate::store::Durability::Deferred);
        }
        Some(key)
    }

    fn remember_zoom_stack(&mut self, key: &str) {
        if let Some(saved) = self.zoom_return.as_mut() {
            if !saved.contains_key(key) {
                let snapshot = self
                    .stacks
                    .get(key)
                    .map(|s| ReturnState {
                        expanded: s.expanded.clone(),
                        anchor: s.anchor.clone(),
                        scroll: s.scroll,
                        anchor_index: s.anchor_index,
                    })
                    .unwrap_or(ReturnState {
                        expanded: HashMap::new(),
                        anchor: None,
                        scroll: 0,
                        anchor_index: 0,
                    });
                saved.insert(key.into(), snapshot);
            }
        }
    }
    pub(super) fn return_occurrence_focus(&mut self, key: &str) {
        if let Some(o) = self.occurrences.get(key) {
            for (index, (id, entry, path)) in o.stacks.iter().enumerate() {
                let stack = container_key(&o.layout, &o.stacks[..index], id);
                let default = self
                    .ws
                    .entries
                    .get(&format!("layout/{}", o.layout))
                    .cloned()
                    .and_then(|mut root| {
                        node_at_mut(&mut root, path)
                            .and_then(|node| node["tabs"].as_array())
                            .and_then(|tabs| tabs.iter().find(|t| t["id"] == entry.as_str()))
                            .map(|t| t["expanded"] != false)
                    })
                    .unwrap_or(true);
                if !self
                    .stacks
                    .get(&stack)
                    .and_then(|s| s.expanded.get(entry))
                    .copied()
                    .unwrap_or(default)
                {
                    self.stack_title = Some((stack, entry.clone()));
                    self.pending_focus = None;
                    return;
                }
            }
        }
        self.stack_title = None;
        self.pending_focus = (!self.retired_inputs.contains(key)).then(|| key.to_string());
    }

    pub(super) fn begin_zoom(&mut self) {
        if self.zoom_return.is_none() {
            self.zoom_return = Some(
                self.stacks
                    .iter()
                    .map(|(key, s)| {
                        (
                            key.clone(),
                            ReturnState {
                                expanded: s.expanded.clone(),
                                anchor: s.anchor.clone(),
                                scroll: s.scroll,
                                anchor_index: s.anchor_index,
                            },
                        )
                    })
                    .collect(),
            );
        }
    }
    pub(super) fn restore_zoom(&mut self) {
        if let Some(saved) = self.zoom_return.take() {
            for (key, snapshot) in saved {
                if let Some(state) = self.stacks.get_mut(&key) {
                    state.expanded = snapshot.expanded;
                    state.anchor = snapshot.anchor;
                    state.scroll = snapshot.scroll;
                    state.anchor_index = snapshot.anchor_index;
                }
            }
        }
    }

    pub(super) fn zoom_occurrence(&mut self, key: &str) {
        if self.child_capture() {
            self.message = "Finish the current mouse gesture before zooming".into();
            return;
        }
        self.begin_zoom();
        if let Some(o) = self.occurrences.get(key).cloned() {
            let layout = self.window.shown(&self.ws).unwrap_or_default();
            for (index, (id, entry, _)) in o.stacks.iter().enumerate() {
                let key = container_key(&layout, &o.stacks[..index], id);
                self.remember_zoom_stack(&key);
                self.stacks
                    .entry(key)
                    .or_default()
                    .expanded
                    .insert(entry.clone(), true);
            }
        }
        self.stack_title = None;
        self.invalidate_all_inputs("temporary zoom changed presentation", true);
        self.zoomed = Some(key.into());
    }

    pub(super) fn stack_title_context(&self) -> Option<Value> {
        let (key, entry) = self.stack_title.as_ref()?;
        let stack = self.hit.stacks.iter().find(|s| &s.key == key)?;
        let index = stack.entries.iter().position(|e| &e.entry == entry)?;
        let mut path = stack.path.clone();
        path.push(index);
        let (layout, version) = self.active_layout_key();
        let mut ctx = json!({"layout":layout,"layout_version":version,"path":path,"stack_path":stack.path,"stack_id":stack.id,"stack_entry_id":entry,"occurrence":null,"zoomed":self.zoomed.is_some()});
        let descendants: Vec<_> = self
            .occurrences
            .iter()
            .filter(|(_, o)| {
                Some(o.layout.as_str()) == layout.as_deref() && o.path.starts_with(&path)
            })
            .collect();
        let direct_leaf = self.active_layout().is_some_and(|(_, mut root)| {
            node_at_mut(&mut root, &path).is_some_and(|node| node["view"].is_string())
        });
        if direct_leaf && descendants.len() == 1 {
            let (key, occurrence) = descendants[0];
            path = occurrence.path.clone();
            ctx["path"] = json!(path);
            let value = self
                .ws
                .entries
                .get(&format!("view/{}", occurrence.view))
                .unwrap_or(&Value::Null);
            let resource = value["resource"]
                .as_str()
                .and_then(|id| self.ws.resources.get(id));
            ctx["view"] = json!(occurrence.view);
            ctx["kind"] = value["kind"].clone();
            ctx["resource"] = value["resource"].clone();
            ctx["resource_kind"] = resource.map(|r| r["kind"].clone()).unwrap_or(Value::Null);
            ctx["live"] = json!(resource.is_some_and(|r| r["state"] == "live"));
            ctx["title"] = json!(self.stack_entry_title(stack, entry));
            ctx["occurrence"] = Self::occurrence_selector(occurrence);
            if let Some(extra) = self.panel_value(key)["menu_context"].as_object() {
                for (name, value) in extra {
                    if !value.is_object() && !value.is_array() {
                        ctx[format!("menu.{name}")] = value.clone();
                    }
                }
            }
        }
        if let Some((_, mut root)) = self.active_layout() {
            for depth in (0..path.len()).rev() {
                if node_at_mut(&mut root, &path[..depth])
                    .is_some_and(|n| n["tabs"].is_array() && n["presentation"] != "stack")
                {
                    ctx["tab_path"] = json!(path[..depth]);
                    ctx["tab_index"] = json!(path[depth]);
                    break;
                }
            }
        }
        Some(ctx)
    }

    pub(super) fn stack_command(&mut self, args: &Value, ctx: &Value) {
        if !matches!(
            args["action"].as_str(),
            Some(
                "next" | "prev" | "reveal" | "choose" | "expand" | "collapse" | "enter" | "scroll"
                    | "expand_all" | "collapse_all"
            )
        ) {
            return;
        }
        if args["action"] == "reveal" && args["occurrence"].is_object() {
            self.reveal_occurrence(args, ctx);
            return;
        }
        if self.child_capture() {
            self.message = "Finish the current mouse gesture before changing the Stack".into();
            return;
        }
        let explicit = args["stack_id"]
            .as_str()
            .or_else(|| ctx["stack_id"].as_str());
        let focused = self
            .leaves
            .get(self.focus)
            .and_then(|v| self.hit.viewports.get(v))
            .map(|v| v.stack.clone());
        let key = self
            .stack_title
            .as_ref()
            .map(|(s, _)| s.clone())
            .or(focused);
        let candidates: Vec<_> = self
            .hit
            .stacks
            .iter()
            .filter(|s| match explicit {
                Some(id) => s.id == id,
                None => Some(&s.key) == key.as_ref(),
            })
            .cloned()
            .collect();
        if candidates.len() != 1 {
            self.message = "client.stack: missing or ambiguous Stack occurrence".into();
            return;
        }
        let stack = &candidates[0];
        if matches!(args["action"].as_str(), Some("expand_all" | "collapse_all")) {
            let expanded = args["action"] == "expand_all";
            // Whole-Stack folding ignores any surrounding child-specific context.
            let focused_entry = if let Some((selected, entry)) = &self.stack_title {
                if selected == &stack.key {
                    Some(entry.clone())
                } else {
                    // A nested title returns to its containing outer entry when hidden.
                    self.hit.stacks.iter().find(|s| &s.key == selected)
                        .filter(|s| s.path.starts_with(&stack.path))
                        .and_then(|s| s.path.get(stack.path.len()))
                        .and_then(|index| stack.entries.get(*index))
                        .map(|entry| entry.entry.clone())
                }
            } else {
                self.leaves.get(self.focus).and_then(|key| self.occurrences.get(key))
                    .and_then(|occurrence| occurrence.stacks.iter().enumerate().find_map(|(i, (id, entry, ..))|
                        (container_key(&occurrence.layout, &occurrence.stacks[..i], id) == stack.key)
                            .then(|| entry.clone())))
            };
            let state = self.stacks.entry(stack.key.clone()).or_default();
            for entry in &stack.entries {
                state.expanded.insert(entry.entry.clone(), expanded);
            }
            if !expanded {
                if let Some(entry) = focused_entry {
                    self.stack_title = Some((stack.key.clone(), entry));
                }
            }
            self.invalidate_stack_inputs(&stack.key, "Stack expansion changed");
            // The existing epoch fence covers descendants; also retire their old safety hits.
            for (key, occurrence) in &self.occurrences {
                if occurrence.stacks.iter().enumerate().any(|(i, (id, ..))|
                    container_key(&occurrence.layout, &occurrence.stacks[..i], id) == stack.key)
                {
                    if let Some(viewport) = self.hit.viewports.get_mut(key) {
                        viewport.safe = false;
                    }
                }
            }
            return;
        }
        let requested = args["entry_id"]
            .as_str()
            .or_else(|| ctx["stack_entry_id"].as_str());
        let current = self
            .stack_title
            .as_ref()
            .filter(|(s, _)| s == &stack.key)
            .map(|(_, e)| e.as_str())
            .or_else(|| {
                self.leaves
                    .get(self.focus)
                    .and_then(|v| self.hit.viewports.get(v))
                    .filter(|v| v.stack == stack.key)
                    .map(|v| v.entry.as_str())
            });
        let at = match requested.or(current) {
            Some(id) => match stack.entries.iter().position(|e| e.entry == id) {
                Some(i) => i,
                None => {
                    self.message = "client.stack: child is no longer declared".into();
                    return;
                }
            },
            None => 0,
        };
        let Some(entry) = stack.entries.get(at).cloned() else {
            return;
        };
        match args["action"].as_str().unwrap_or("") {
            "scroll" => self.scroll_stack(&stack.key, args["by"].as_i64().unwrap_or(0)),
            "next" | "prev" => {
                let index = if args["action"] == "next" {
                    (at + 1).min(stack.entries.len() - 1)
                } else {
                    at.saturating_sub(1)
                };
                let e = &stack.entries[index];
                self.stack_title = Some((stack.key.clone(), e.entry.clone()));
                self.reveal_stack(&stack.key, &e.entry, false);
            }
            "expand" | "collapse" => {
                let expanded = args["action"] == "expand";
                self.stacks
                    .entry(stack.key.clone())
                    .or_default()
                    .expanded
                    .insert(entry.entry.clone(), expanded);
                if !expanded
                    && self
                        .leaves
                        .get(self.focus)
                        .and_then(|v| self.hit.viewports.get(v))
                        .is_some_and(|v| v.stack == stack.key && v.entry == entry.entry)
                {
                    self.stack_title = Some((stack.key.clone(), entry.entry.clone()));
                }
                self.invalidate_stack_inputs(&stack.key, "Stack expansion changed");
                for viewport in self
                    .hit
                    .viewports
                    .values_mut()
                    .filter(|v| v.stack == stack.key && v.entry == entry.entry)
                {
                    viewport.safe = false;
                }
            }
            "enter" => {
                if entry.body_rows == 0 {
                    self.stacks
                        .entry(stack.key.clone())
                        .or_default()
                        .expanded
                        .insert(entry.entry.clone(), true);
                }
                self.stack_title = None;
                if let Some(i) = self.hit.leaves.iter().position(|(v, _, _)| {
                    self.hit
                        .viewports
                        .get(v)
                        .is_some_and(|v| v.stack == stack.key && v.entry == entry.entry)
                }) {
                    self.focus = i;
                }
                self.reveal_stack(&stack.key, &entry.entry, true);
            }
            "reveal" => {
                if current != Some(entry.entry.as_str()) {
                    self.stack_title = Some((stack.key.clone(), entry.entry.clone()));
                }
                self.reveal_stack(&stack.key, &entry.entry, true);
            }
            "choose" => {
                let items=stack.entries.iter().map(|e|Item::from_entry(&json!({"label":self.stack_entry_title(stack,&e.entry),"command":"client.stack","args":{"action":"reveal","stack_id":stack.id,"entry_id":e.entry}}))).collect();
                self.open_over(Overlay::Menu {
                    items,
                    ctx: json!({"stack_id":stack.id}),
                    sel: at,
                    at: Position::new(stack.list.x, stack.list.y),
                    query: String::new(),
                    mouse: false,
                    title: None, description: None,
                });
            }
            _ => {}
        }
    }
    fn stack_entry_title(&self, stack: &ContainerHit, id: &str) -> String {
        self.active_layout()
            .and_then(|(_, mut root)| {
                node_at_mut(&mut root, &stack.path)
                    .and_then(|node| node["tabs"].as_array())
                    .and_then(|tabs| tabs.iter().find(|e| e["id"] == id))
                    .and_then(|e| e["title"].as_str())
                    .map(String::from)
            })
            .unwrap_or_else(|| id.into())
    }
    pub(super) fn child_capture(&self) -> bool {
        self.mouse_owner.is_some()
            || self
                .panel_press
                .as_ref()
                .is_some_and(|(key, ..)| self.panel_selections.contains_key(key))
            || self.selecting.is_some()
    }
    pub(super) fn cancel_child_capture(&mut self, reason: &str) {
        if !self.child_capture() {
            return;
        }
        self.mouse_owner = None;
        self.selecting = None;
        if let Some((key, ..)) = self.panel_press.as_ref() {
            self.panel_selections.remove(key);
        } // Keep a release-swallowing tombstone, not capture.
        self.message = format!("Input paused — mouse capture ended: {reason}; nothing replayed");
    }
    pub(super) fn stack_mouse_input_allowed(&mut self, key: &str) -> bool {
        let visible = self.overlay.is_none()
            && self
                .hit
                .viewports
                .get(key)
                .map(|v| v.safe)
                .unwrap_or_else(|| {
                    !self.occurrences.contains_key(key)
                        || self
                            .hit
                            .leaves
                            .iter()
                            .any(|(v, r, _)| v == key && r.width > 0 && r.height > 0)
                });
        if visible {
            return true;
        }
        if self.mouse_owner.as_deref() == Some(key) {
            self.cancel_child_capture("target context is not fully visible");
        } else {
            self.message = "Input paused — reveal focused child".into();
        }
        false
    }

    pub(super) fn scroll_stack(&mut self, key: &str, by: i64) {
        if self.child_capture() {
            self.message = "Finish the current mouse gesture before scrolling the Stack".into();
            return;
        }
        let max = self
            .hit
            .stacks
            .iter()
            .find(|s| s.key == key)
            .map(|s| s.max_scroll)
            .unwrap_or(0);
        let state = self.stacks.entry(key.into()).or_default();
        let next = state.scroll.saturating_add_signed(by).min(max);
        if next == state.scroll {
            return;
        }
        state.scroll = next;
        state.anchor = None;
        self.invalidate_stack_inputs(key, "Stack scrolled");
        for viewport in self.hit.viewports.values_mut().filter(|v| v.stack == key) {
            viewport.safe = false;
        }
    }
    fn reveal_stack(&mut self, key: &str, entry: &str, expand: bool) {
        let Some(container) = self.hit.stacks.iter().find(|s| s.key == key) else {
            return;
        };
        let Some(child) = container.entries.iter().find(|e| e.entry == entry) else {
            return;
        };
        let state = self.stacks.entry(key.into()).or_default();
        if expand {
            state.expanded.insert(entry.into(), true);
        }
        state.scroll = child.logical_title;
        state.anchor = Some((entry.into(), 0));
        self.invalidate_stack_inputs(key, "Stack reveal changed presentation");
    }
    pub(super) fn pause_panel_input(&mut self, key: &str, buf: &mut Buffer, pal: &Palette) {
        let notice = self.panel_context_notice(key);
        if let Some(mut hits) = self.hit.panels.remove(key) {
            let value = self.panel_value(key);
            let state = self.pstate.get(key).cloned().unwrap_or_default();
            panel::pause_input(buf, &mut hits, &value, &state, pal, notice);
            self.hit.panels.insert(key.into(), hits);
        }
    }

    pub(super) fn panel_revision_for(&self, key: &str) -> u64 {
        *self
            .panel_revisions
            .lock()
            .unwrap()
            .entry(key.into())
            .or_insert(self.panel_revision)
    }

    /// Occurrence identity also covers ordinary tabs/splits; only a nonempty
    /// Stack chain implies ancestor-clipped input admission.
    pub(super) fn has_stack_ancestor(&self, key: &str) -> bool {
        self.occurrences.get(key).is_some_and(|occurrence| !occurrence.stacks.is_empty())
    }

    pub(super) fn panel_context_visible(&self, key: &str) -> bool {
        let Some(hits) = self.hit.panels.get(key) else {
            return false;
        };
        self.panel_context_visible_in(key, hits.area, None)
    }
    pub(super) fn composer_input_allowed(
        &mut self,
        key: &str,
        id: &str,
        owner: Option<&str>,
    ) -> bool {
        if !self.input_paint_current(key)
            || self.retired_inputs.contains(key)
            || self.drag.is_some()
            || self.stack_drag.is_some()
            || (self.hit.source.0.is_some() && self.hit.source != self.active_layout_key())
        {
            return self.stack_input_allowed(key);
        }
        let Some(hits) = self.hit.panels.get(key) else {
            self.message = "Input paused — composer has not been painted".into();
            return false;
        };
        let visible = self.hit.viewports.get(key).is_none_or(|v| v.title_visible)
            && self.panel_context_visible_in(key, hits.area, Some((id, owner)));
        if !visible {
            if let Some(v) = self.hit.viewports.get(key).cloned().filter(|v| {
                !v.title_visible && u64::from(v.logical.height) + 1 <= u64::from(v.clip.height)
            }) {
                self.reveal_stack(&v.stack, &v.entry, true);
            }
            self.message="Input paused — reveal this composer / Zoom this occurrence / resize body; draft retained".into();
        }
        visible
    }
    fn panel_context_visible_in(
        &self,
        key: &str,
        clip: Rect,
        target: Option<(&str, Option<&str>)>,
    ) -> bool {
        fn required(value: &Value, st: &panel::State, composer: Option<&str>) -> HashSet<String> {
            fn walk(
                items: &[Value],
                prefix: &str,
                out: &mut HashSet<String>,
                composer: Option<&str>,
            ) {
                for (index, item) in items.iter().enumerate() {
                    let id = item["id"]
                        .as_str()
                        .map(String::from)
                        .unwrap_or_else(|| format!("{prefix}{index}"));
                    // Use the same conditional/fallback projection as the paint:
                    // a warning inside an absent stand-in is not visible input context.
                    for (item, id) in panel::expand(item, &id, panel::SUPPORTED) {
                        if item["essential"] == true
                            || matches!(item["style"].as_str(), Some("warn" | "error"))
                            || item["type"] == "composer" && composer == Some(id.as_str())
                        {
                            out.insert(id.clone());
                        }
                        if let Some(children) = item["children"].as_array() {
                            walk(children, &format!("{id}/"), out, composer);
                        }
                    }
                }
            }
            let mut ids = HashSet::new();
            let page = value["pages"]
                .as_array()
                .and_then(|p| p.get(st.page.min(p.len().saturating_sub(1))))
                .unwrap_or(value);
            for (field, prefix) in [("items", ""), ("toolbar", "toolbar/")] {
                if let Some(rows) = page[field].as_array().or_else(|| value[field].as_array()) {
                    walk(rows, prefix, &mut ids, composer);
                }
            }
            ids
        }
        fn check(
            display: &Arc<Value>,
            source: &Value,
            st: &panel::State,
            hits: &panel::Hits,
            clip: Rect,
            stack_context: bool,
        ) -> bool {
            if !hits.input_current || hits.page != st.page {
                return false;
            }
            let fallback;
            let rows = if let Some(prepared) = st.prepared.as_ref() {
                &prepared.rows
            } else {
                fallback = panel::rows(display, st);
                &fallback
            };
            let composer = if st.detail_focus {
                None
            } else {
                st.editing.as_deref().or_else(|| {
                    rows.get(st.sel)
                        .filter(|r| panel::kind(&r.item) == "composer")
                        .map(|r| r.id.as_str())
                })
            };
            if composer.is_some_and(|id| {
                !rows
                    .iter()
                    .any(|r| r.id == id && panel::kind(&r.item) == "composer")
            }) {
                return false;
            }
            let mut visible = HashSet::new();
            for (r, i, complete) in &hits.surfaces {
                if *complete && r.width > 0 && r.height > 0 && r.intersection(clip) == *r {
                    if let Some(row) = rows
                        .get(*i)
                        .filter(|row| hits.row_ids.get(i) == Some(&row.id))
                    {
                        if panel::kind(&row.item) == "composer"
                            && (row.item["_tui_tiny"] == true
                                || r.width < 12
                                || r.height
                                    < panel::composer_surface_height(
                                        &row.item,
                                        st.composers.get(&row.id),
                                        r.width,
                                    ))
                        {
                            continue;
                        }
                        visible.insert(row.id.clone());
                    }
                }
            }
            let mut needed = required(source, st, composer);
            if !stack_context {
                // Ordinary panes still validate the exact submitted composer,
                // not unrelated history metadata or another hidden input.
                needed.retain(|id| composer == Some(id.as_str()));
            } else {
                // The display keeps status hints only when its title control was
                // painted. Those optional conditions are represented there, not by
                // body surfaces. Inline fallbacks and explicit essential rows still
                // require their complete body context.
                let lifted: HashSet<_> = panel::status_items(display, st).into_iter()
                    .filter(|item| item["essential"] != true)
                    .filter_map(|item| item["id"].as_str().map(str::to_owned)).collect();
                needed.retain(|id| !lifted.contains(id));
            }
            // Local history can be above OR below its scroll window, or partly
            // painted at either boundary. This set was recorded before ancestor
            // clipping: an ancestor cannot turn required input context into history.
            needed.retain(|id| !hits.local_history_omissions.contains(id));
            if !needed.is_subset(&visible) {
                return false;
            }
            if st.detail_focus {
                if let Some((id, detail)) = panel::selected_detail(display, st) {
                    if hits.detail_owner.as_deref() != Some(id.as_str()) {
                        return false;
                    }
                    let Some(hits) = hits.detail.as_deref() else {
                        return false;
                    };
                    let Some(state) = st.detail.as_deref() else {
                        return false;
                    };
                    if !check(&Arc::new(detail.clone()), &detail, state, hits, clip, stack_context) {
                        return false;
                    }
                }
            }
            true
        }
        let Some(hits) = self.hit.panels.get(key) else {
            return false;
        };
        if hits.revision != self.panel_revision_for(key) {
            return false;
        }
        let mut state = self.pstate.get(key).cloned().unwrap_or_default();
        if let Some((id, owner)) = target {
            if let Some(owner) = owner {
                if state.detail_for != owner {
                    return false;
                }
                let Some(detail) = state.detail.as_deref_mut() else {
                    return false;
                };
                detail.editing = Some(id.into());
                state.detail_focus = true;
            } else {
                state.detail_focus = false;
                state.editing = Some(id.into());
            }
        }
        check(
            &self.panel_value(key),
            &self.panel_source(key),
            &state,
            hits,
            clip,
            self.has_stack_ancestor(key),
        )
    }

    /// Explain a refused context using measured local omissions; never change admission or reveal targets.
    pub(super) fn panel_context_notice(&self, key: &str) -> &'static str {
        fn collect(value: &Arc<Value>, state: &panel::State, hits: &panel::Hits, flags: &mut (bool, bool, bool)) {
            let fallback;
            let rows = if let Some(prepared) = &state.prepared { &prepared.rows } else {
                fallback = panel::rows(value, state); &fallback
            };
            let active = if state.detail_focus { None } else {
                state.editing.as_deref().or_else(|| rows.get(state.sel)
                    .filter(|row| panel::kind(&row.item) == "composer").map(|row| row.id.as_str()))
            };
            for row in rows.iter() {
                if hits.local_history_omissions.contains(&row.id) { continue; }
                let required = row.item["essential"] == true
                    || matches!(row.item["style"].as_str(), Some("warn" | "error"))
                    || panel::kind(&row.item) == "composer" && active == Some(row.id.as_str());
                if !required { continue; }
                match hits.context_omissions.get(&row.id) {
                    Some(panel::ContextOmission::Above) => flags.0 = true,
                    Some(panel::ContextOmission::Below) => flags.1 = true,
                    Some(panel::ContextOmission::TooSmall) => flags.2 = true,
                    None => {},
                }
            }
            if state.detail_focus {
                if let (Some((_, detail)), Some(state), Some(hits)) =
                    (panel::selected_detail(value, state), state.detail.as_deref(), hits.detail.as_deref()) {
                    collect(&Arc::new(detail), state, hits, flags);
                }
            }
        }
        if self.view_kind(key) != "panel" { return panel::PANE_TOO_SMALL; }
        let Some(hits) = self.hit.panels.get(key) else { return panel::CONTEXT_REPAINT };
        if !hits.input_current || hits.revision != self.panel_revision_for(key) { return panel::CONTEXT_REPAINT; }
        if hits.area.width < 6 || hits.area.height == 0 { return panel::PANE_TOO_SMALL; }
        let state = self.pstate.get(key).cloned().unwrap_or_default();
        let mut flags = (false, false, false);
        collect(&self.panel_value(key), &state, hits, &mut flags);
        match flags {
            (_, _, true) => panel::PANE_TOO_SMALL,
            (true, true, _) => panel::CONTEXT_OUTSIDE,
            (true, false, _) => panel::CONTEXT_ABOVE,
            (false, true, _) => panel::CONTEXT_BELOW,
            _ => panel::CONTEXT_HIDDEN,
        }
    }

    pub(super) fn record_stack_safety(&mut self, key: &str, viewport: &Viewport) {
        use crate::ui_model::stack::{
            clipped_input_decision, context_fits, InputDecision, Rect as ContextRect,
        };
        fn rect(r: Rect) -> ContextRect {
            ContextRect {
                x: i64::from(r.x),
                y: i64::from(r.y),
                width: u64::from(r.width),
                height: u64::from(r.height),
            }
        }
        fn collect(
            value: &Arc<Value>,
            state: &panel::State,
            hits: &mut panel::Hits,
            composers: &mut Vec<Rect>,
            warnings: &mut Vec<ContextRect>,
        ) -> bool {
            let fallback;
            let rows = if let Some(prepared) = state.prepared.as_ref() {
                &prepared.rows
            } else {
                fallback = panel::rows(value, state);
                &fallback
            };
            let locally_complete: HashSet<_> = hits.surfaces.iter()
                .filter(|(_, _, full)| *full).map(|(_, index, _)| *index).collect();
            hits.local_history_omissions = rows.iter().enumerate()
                // Only declared following conversations have a local history window;
                // a static form's warning card remains required even if oversized.
                .filter(|(index, row)| value["follow"] == true && !row.pinned && !row.bottom && row.item["essential"] != true
                    && panel::kind(&row.item) != "composer" && !locally_complete.contains(index))
                .map(|(_, row)| row.id.clone()).collect();
            let mut complete = true;
            let active = if state.detail_focus {
                None
            } else {
                state.editing.as_deref().or_else(|| {
                    rows.get(state.sel)
                        .filter(|r| panel::kind(&r.item) == "composer")
                        .map(|r| r.id.as_str())
                })
            };
            for (r, index, full) in &hits.surfaces {
                if let Some(row) = rows.get(*index) {
                    if hits.local_history_omissions.contains(&row.id) { continue; }
                    if panel::kind(&row.item) == "composer" {
                        if active == Some(row.id.as_str()) {
                            complete &= *full && r.width >= 12;
                            composers.push(*r);
                        } else if row.item["essential"] == true {
                            complete &= *full;
                            warnings.push(rect(*r));
                        }
                    } else {
                        complete &= *full;
                        warnings.push(rect(*r));
                    }
                }
            }
            if state.detail_focus {
                if let (Some((_, detail)), Some(child), Some(hits)) = (
                    panel::selected_detail(value, state),
                    state.detail.as_deref(),
                    hits.detail.as_deref_mut(),
                ) {
                    complete &= collect(&Arc::new(detail), child, hits, composers, warnings);
                }
            }
            complete
        }
        let input = self
            .hit
            .leaves
            .iter()
            .find(|(v, _, _)| v == key)
            .map(|(_, _, r)| *r)
            .unwrap_or(viewport.input);
        let dx = i64::from(viewport.screen.x) - i64::from(viewport.crop.x);
        let dy = i64::from(viewport.screen.y) - i64::from(viewport.crop.y);
        let clip = ContextRect {
            x: i64::from(viewport.clip.x) - dx,
            y: i64::from(viewport.clip.y) - dy,
            width: u64::from(viewport.clip.width),
            height: u64::from(viewport.clip.height),
        };
        let label = ContextRect {
            x: 0,
            y: if viewport.unframed { -1 } else { 0 },
            width: u64::from(viewport.logical.width),
            height: 1,
        };
        let label_available = if viewport.unframed {
            viewport.logical.width > 5 && !self.view_title(key).trim().is_empty()
        } else {
            viewport.logical.width >= 3
        };
        let mut warnings = Vec::new();
        let mut cursor = None;
        let mut complete = label_available;
        let surface = if self.view_kind(key) == "terminal" {
            cursor = self
                .terms
                .get(key)
                .and_then(|t| t.emu.cursor())
                .map(|(row, col, _)| ContextRect {
                    x: i64::from(input.x) + i64::from(col),
                    y: i64::from(input.y) + i64::from(row),
                    width: 1,
                    height: 1,
                });
            rect(viewport.logical) // Includes the complete screen AND any terminal notice.
        } else {
            let value = self.panel_value(key);
            let state = self.pstate.get(key).cloned().unwrap_or_default();
            let mut composers = Vec::new();
            if let Some(hits) = self.hit.panels.get_mut(key) {
                complete &= collect(&value, &state, hits, &mut composers, &mut warnings);
            } else {
                complete = false;
            }
            complete &= self.panel_context_visible_in(key, viewport.logical, None);
            let union = composers
                .iter()
                .copied()
                .reduce(Rect::union)
                .unwrap_or(Rect::new(0, 0, viewport.logical.width, 1));
            rect(union)
        };
        let fits = complete && context_fits(&[clip], label, &warnings, surface, cursor);
        let decision = clipped_input_decision(&[clip], label, &warnings, surface, cursor, fits);
        if let Some(v) = self.hit.viewports.get_mut(key) {
            v.safe = decision == InputDecision::Forward;
            v.fits = fits;
            v.input = input;
            v.title_visible = label_available && clip.contains(label);
        }
    }
    /// An ordinary refused key can reveal once, but can never be replayed or retargeted.
    pub(super) fn stack_input_allowed(&mut self, key: &str) -> bool {
        if !self.input_paint_current(key) {
            self.message =
                "Input paused — current presentation is awaiting paint; nothing sent or replayed"
                    .into();
            return false;
        }
        if self.stack_drag.is_some() || self.drag.is_some() {
            self.message = "Input paused — viewport resize in progress; nothing sent".into();
            return false;
        }
        if self.retired_inputs.contains(key) {
            self.message =
                "That input occurrence was removed; retained text is copy-only, never resent"
                    .into();
            return false;
        }
        if self.hit.source.0.is_some() && self.hit.source != self.active_layout_key() {
            self.message = "Input paused — waiting for current layout repaint".into();
            return false;
        }
        let Some(v) = self.hit.viewports.get(key).cloned() else {
            if self.zoomed.as_deref() == Some(key)
                || self
                    .hit
                    .leaves
                    .iter()
                    .any(|(v, r, _)| v == key && r.width > 0 && r.height > 0)
            {
                return true;
            }
            if let Some(occurrence) = self.occurrences.get(key) {
                let target = occurrence.stacks.iter().rev().find_map(|(id, entry, _)| {
                    self.hit
                        .stacks
                        .iter()
                        .find(|s| &s.id == id)
                        .map(|s| (s.key.clone(), entry.clone()))
                });
                if let Some((stack, entry)) = target {
                    self.reveal_stack(&stack, &entry, true);
                }
                self.message = "Input paused — reveal focused child; key consumed".into();
                return false;
            }
            return true;
        };
        if self.stack_title.is_some() {
            self.message = "Input paused — child title has focus".into();
            return false;
        }
        if v.safe {
            if panel::is_context_notice(&self.message) { self.message.clear(); }
            return true;
        }
        if v.fits {
            self.reveal_stack(&v.stack, &v.entry, true);
            self.message =
                "Input paused — reveal focused child; key consumed, press again after repaint"
                    .into();
        } else {
            self.message = self.panel_context_notice(key).into();
        }
        false
    }
    pub(super) fn stack_title_menu(&mut self) {
        let Some((key, entry)) = self.stack_title.clone() else {
            return;
        };
        let target = self
            .hit
            .stacks
            .iter()
            .find(|s| s.key == key)
            .and_then(|s| s.entries.iter().find(|e| e.entry == entry))
            .map(|e| e.title);
        if let Some(rect) = target.filter(|r| r.width > 0 && r.height > 0) {
            self.stack_mouse(MouseEvent {
                kind: MouseEventKind::Down(MouseButton::Right),
                column: rect.x,
                row: rect.y,
                modifiers: KeyModifiers::NONE,
            });
        } else {
            self.reveal_stack(&key, &entry, false);
            self.message = "Reveal child title, then open its menu".into();
        }
    }

    pub(super) fn stack_mouse(&mut self, m: MouseEvent) -> Option<bool> {
        let pos = Position::new(m.column, m.row);
        if let Some(d) = self.stack_drag.as_mut() {
            match m.kind {
                MouseEventKind::Drag(MouseButton::Left) => {
                    d.rows = (i64::from(d.hit.body_rows) + i64::from(pos.y) - i64::from(d.press))
                        .clamp(i64::from(d.hit.minimum), 65535) as u16;
                    return Some(true);
                }
                MouseEventKind::Up(_) => {
                    self.end_stack_drag();
                    return Some(true);
                }
                _ => return Some(false),
            }
        }
        if self.overlay.is_some() {
            return None;
        }
        if self.child_capture() {
            let controls = self.hit.stacks.iter().any(|s| {
                s.heading.contains(pos)
                    || s.rail.contains(pos)
                    || s.entries
                        .iter()
                        .any(|e| e.title.contains(pos) || e.handle.contains(pos))
            });
            if controls
                || m.modifiers
                    .intersects(KeyModifiers::ALT | KeyModifiers::CONTROL)
                    && matches!(
                        m.kind,
                        MouseEventKind::ScrollUp | MouseEventKind::ScrollDown
                    )
            {
                self.message = "Finish the current mouse gesture before changing the Stack".into();
                return Some(true);
            }
            return None;
        }
        let entry = self
            .hit
            .stacks
            .iter()
            .rev()
            .flat_map(|s| s.entries.iter())
            .find(|e| e.title.contains(pos) || e.handle.contains(pos))
            .cloned();
        match m.kind {
            MouseEventKind::Down(MouseButton::Left) => {
                if let Some(entry) = entry {
                    if entry.handle.contains(pos) {
                        self.invalidate_all_inputs("viewport resize preview began", true);
                        self.begin_resize();
                        self.stack_drag = Some(Resize {
                            rows: entry.body_rows,
                            hit: entry,
                            source: self.hit.source.clone(),
                            press: pos.y,
                        });
                    } else if pos.x == entry.title.x.saturating_add(1) {
                        self.invalidate_stack_inputs(&entry.stack, "Stack expansion changed");
                        let expanded = entry.body_rows == 0;
                        self.stacks
                            .entry(entry.stack.clone())
                            .or_default()
                            .expanded
                            .insert(entry.entry.clone(), expanded);
                        if !expanded
                            && self
                                .leaves
                                .get(self.focus)
                                .and_then(|v| self.hit.viewports.get(v))
                                .is_some_and(|v| v.stack == entry.stack && v.entry == entry.entry)
                        {
                            self.stack_title = Some((entry.stack, entry.entry));
                        }
                    } else {
                        self.stack_title = Some((entry.stack, entry.entry));
                    }
                    return Some(true);
                } else {
                    self.stack_title = None;
                }
            }
            MouseEventKind::Down(MouseButton::Right) => {
                let container = self
                    .hit
                    .stacks
                    .iter()
                    .rev()
                    .find(|s| {
                        s.heading.contains(pos) || s.entries.iter().any(|e| e.title.contains(pos))
                    })
                    .cloned();
                if let Some(s) = container {
                    let mut ctx = json!({"layout":self.active_layout_key().0,"layout_version":self.active_layout_key().1,"path":s.path,"stack_path":s.path,"stack_id":s.id,"occurrence":null});
                    let child = entry.is_some();
                    if let Some(e) = entry {
                        let previous = self.stack_title.replace((s.key.clone(), e.entry.clone()));
                        if let Some(full) = self.stack_title_context() {
                            ctx = full;
                        }
                        self.stack_title = previous;
                        ctx["stack_entry_id"] = json!(e.entry);
                    }
                    let direct = child && ctx["view"].is_string();
                    let mut items = if direct { self.menu_items("pane", &ctx) } else { Vec::new() };
                    let mut append = |item: Item| {
                        if !direct || !items.iter().any(|previous| previous.same_action(&item)) {
                            items.push(item);
                        }
                    };
                    for item in self.menu_items(if child { "stack_child" } else { "stack" }, &ctx) {
                        append(item);
                    }
                    if child {
                        append(Item::from_entry(
                            &json!({"label":if ctx["occurrence"].is_null(){"Zoom a view occurrence…"}else{"Zoom this occurrence"},"command":"client.zoom"}),
                        ));
                    }
                    for (action, label) in [
                        ("choose", "Choose child"),
                        ("reveal", "Reveal focused child"),
                        ("next", "Next child"),
                        ("prev", "Previous child"),
                    ] {
                        append(Item::from_entry(&json!({"label":label,"command":"client.stack","args":{"action":action,"stack_id":s.id}})));
                    }
                    self.open_over(Overlay::Menu {
                        items,
                        ctx,
                        sel: 0,
                        at: pos,
                        query: String::new(),
                        mouse: true,
                        title: None, description: None,
                    });
                    return Some(true);
                }
            }
            MouseEventKind::ScrollUp | MouseEventKind::ScrollDown => {
                let modified = m
                    .modifiers
                    .intersects(KeyModifiers::ALT | KeyModifiers::CONTROL);
                let key = entry.as_ref().map(|e| e.stack.clone()).or_else(|| {
                    self.hit
                        .stacks
                        .iter()
                        .rev()
                        .find(|s| s.rail.contains(pos) || modified && s.list.contains(pos))
                        .map(|s| s.key.clone())
                });
                if let Some(key) = key {
                    self.scroll_stack(
                        &key,
                        if m.kind == MouseEventKind::ScrollUp {
                            -3
                        } else {
                            3
                        },
                    );
                    return Some(true);
                }
            }
            MouseEventKind::Moved => {
                let before = self
                    .pointer
                    .and_then(|p| {
                        self.hit
                            .stacks
                            .iter()
                            .flat_map(|s| &s.entries)
                            .find(|e| e.handle.contains(p))
                    })
                    .map(|e| (e.stack.clone(), e.entry.clone()));
                let after = entry
                    .filter(|e| e.handle.contains(pos))
                    .map(|e| (e.stack, e.entry));
                self.pointer = Some(pos);
                if before != after {
                    return Some(true);
                }
                if after.is_some() {
                    return Some(false);
                }
            }
            MouseEventKind::Down(_) => {
                if entry.is_none() {
                    self.stack_title = None;
                }
            }
            _ => {}
        }
        None
    }
    fn end_stack_drag(&mut self) {
        self.invalidate_all_inputs("viewport resize preview ended", true);
        let Some(d) = self.stack_drag.take() else {
            return;
        };
        if d.rows == d.hit.body_rows {
            return;
        }
        let Some((layout, mut root)) = self.active_layout() else {
            return;
        };
        if d.source != self.active_layout_key() {
            self.message = "Layout changed; Stack resize refused".into();
            return;
        }
        let Some(node) = node_at_mut(&mut root, &d.hit.path) else {
            return;
        };
        let Some(entry) = node["tabs"]
            .as_array_mut()
            .and_then(|tabs| tabs.iter_mut().find(|e| e["id"] == d.hit.entry))
        else {
            self.message = "Stack child changed; resize refused".into();
            return;
        };
        entry["size"] = json!({"cells":d.rows});
        let command = node["resize"]["command"].as_str().map(String::from);
        self.collection_overrides.insert((d.hit.stack.clone(), d.hit.entry.clone()), d.rows);
        let preview = ResizePreview { generation:self.resize_generation, layout:layout.clone(),
            target:ResizeTarget::Collection(d.hit.stack.clone(), d.hit.entry.clone()), await_layout:command.is_none() };
        if let Some(command) = command {
            self.invoke_with_preview(&command,json!({"size":{"cells":d.rows},"entry_id":d.hit.entry,"context":{"layout":layout,"layout_version":d.source.1,"path":d.hit.path}}),None,Some(preview));
        } else {
            self.apply_resize("resize Stack child",json!([{"op":"set","key":format!("layout/{layout}"),"expect":d.source.1,"value":root}]),preview);
        }
    }

    fn stack_status(&self, entry: &Value) -> crate::ui_model::stack::TitleStatus {
        let Some(view) = entry["node"]["view"].as_str() else {
            return crate::ui_model::stack::title_status(entry, &Value::Null, &Value::Null);
        };
        let value = self.panel_source(view);
        let resource = (if value["kind"] == "terminal" {
            self.terminal_resource(view)
        } else {
            value["resource"].as_str()
        })
        .and_then(|id| self.ws.resources.get(id))
        .unwrap_or(&Value::Null);
        crate::ui_model::stack::title_status(entry, &value, resource)
    }
}

pub(super) fn visible(x: i64, y: i64, width: u16, height: u16, clip: Rect) -> Rect {
    let left = x.max(i64::from(clip.x));
    let top = y.max(i64::from(clip.y));
    let right = (x + i64::from(width)).min(i64::from(clip.right()));
    let bottom = (y + i64::from(height)).min(i64::from(clip.bottom()));
    if right <= left || bottom <= top {
        return Rect::default();
    }
    Rect::new(
        left as u16,
        top as u16,
        (right - left) as u16,
        (bottom - top) as u16,
    )
}
pub(super) fn copy_buffer(source: &Buffer, dest: &mut Buffer, x: i64, y: i64, clip: Rect) {
    for row in source.area.y..source.area.bottom() {
        for col in source.area.x..source.area.right() {
            let sx = x + i64::from(col);
            let sy = y + i64::from(row);
            if sx >= 0
                && sy >= 0
                && sx <= u16::MAX as i64
                && sy <= u16::MAX as i64
                && clip.contains(Position::new(sx as u16, sy as u16))
            {
                if let Some(cell) = dest.cell_mut((sx as u16, sy as u16)) {
                    *cell = source[(col, row)].clone();
                }
            }
        }
    }
}
