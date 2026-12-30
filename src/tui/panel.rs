//! Panels: the declarative UI catalogue extensions draw with (D17). Generic, so every extension (and
//! every future client) gets the same elements.
//!
//! A panel value is `{"title"?, "items": [row]}` or `{"title"?, "pages": [{"title", "items"}]}`.
//! A row is:
//!   `{"type"?: "item"|"toggle"|"header"|"separator"|"text", "text", "id"?, "detail"?, "detail_style"?,
//!     "description"?, "checked"?, "style"?, "disabled"?, "badges"?: [{"text", "style"?, "color"?}],
//!     "children"?: [row], "expanded"?: bool, "command"?, "args"?, "input"?, "menu"?: [menu item],
//!     "icon"?: one or two characters before the text, or {"name"?, "nerd"?, "text"?} resolved through
//!     the active icon set (`icons.rs`; named icons and chip icons are feature `icon_names`),
//!     "icon_style"?: a semantic style for it}`
//! More row types: `chips` (`{"type": "chips", "chips": [chip]}`, a wrapping row of small buttons or
//! toggles; a chip is `{"text", "icon"?, "checked"?, "style"?, "command"?, "args"?, "input"?, "options"?}`) and
//! `select` (`{"type": "select", "text", "value", "options": [{"label", "value"}], "command", "args"?}`).
//! Anything with `options` opens a pick-one menu; the chosen `value` is added to its args.
//! A panel may pin rows above its list with `"toolbar": [row]`; they never scroll away.
//! Optional `list_detail: {requires:["list_detail"]}` on a panel/page displays the selected row's
//! `detail_panel: {title?, requires?, toolbar?, items}` beside/below it; ordinary items remain a fallback.
//! `summary`/string `tags` extend search. Text rows support `wrap:true` and `focusable:true` for reading.
//! Unknown types render as plain items (forward compatible). Selection, expansion, page, filter, facets,
//! sort and scroll are client state (per view), never written back. Panels may declare `facets` (a client-drawn
//! `Show:` line), `sorts` (`Sort:` on the same line) and `columns` (aligned cells with an optional header line);
//! see `ui_model::panel` and core-protocol.md, "Facets, sort and columns".
//!
//! Colours come from the client's palette (`theme.rs`) through semantic style names, so panels follow
//! the theme. A badge's `color` (any palette colour value) is the one exception: it shows a colour as
//! data, e.g. a theme preview swatch, and needs the `badge_color` feature.

mod body_actions;

use std::sync::Arc;
use std::collections::{HashMap, HashSet};

use super::clip_buffer::Buffer;
use ratatui::buffer::Buffer as NativeBuffer;
use ratatui::layout::Rect;
use ratatui::style::{Modifier, Style};
use ratatui::text::Span;
use serde_json::Value;

use super::icons::{self, Icons, truncate};
use super::theme::{self, Palette};
use crate::ui_model::panel_hint::{self, Anchor as HintAnchor, Target as HintTarget};

// Flattening, selection and `requires` are the renderer-independent model; this module draws it.
pub use crate::ui_model::panel::*;

const fn supported_features() -> [&'static str; crate::ui_model::panel::SUPPORTED.len()+3] {
    let base=crate::ui_model::panel::SUPPORTED;
    let mut features=["";crate::ui_model::panel::SUPPORTED.len()+3];
    let mut i=0;while i<base.len(){features[i]=base[i];i+=1;}
    features[i]="layout_stack@1";features[i+1]="adaptive_panel@1";features[i+2]="presentation_profile@1";features
}
pub const SUPPORTED:&[&str]=&supported_features();

// Keep projection and navigation on the same features this renderer advertises.
// Model defaults intentionally remain unchanged for other clients.
pub fn rows(v: &Value, st: &State) -> Vec<Flat> {
    let mut rows = rows_for(v, st, SUPPORTED);
    for row in &mut rows {
        if kind(&row.item) == "terminal" {
            // Client-owned actions carry only selectors, never a duplicated transcript body.
            let actions = crate::ui_model::transcript::actions(&row.item);
            row.item["menu"] = actions.clone();
            row.item["actions"] = actions;
            for field in ["command", "input", "options", "pick", "prefill"] {
                row.item.as_object_mut().unwrap().remove(field);
            }
        }
    }
    rows
}
/// A sole readable transcript gets physical scrolling rather than a no-op row move.
pub(super) fn single_transcript(rows: &[Flat]) -> bool {
    let mut readable = rows.iter().filter(|r| selectable(&r.item) && !r.pinned && !r.bottom);
    readable.next().is_some_and(|r| crate::ui_model::transcript::input(&r.item).is_some()) && readable.next().is_none()
}
/// Hints report the same Enter mechanisms as model::activate, without executing or probing commands.
pub(super) fn popup_footer(v: &Value, st: &State, width: u16) -> &'static str {
    let rows=rows(v,st);
    let enter=!st.current_hidden && rows.iter().any(|row| selectable(&row.item) &&
        if kind(&row.item)=="chips" {row.item["chips"].as_array().into_iter().flatten().any(|chip|chip["command"].is_string() && chip["disabled"]!=true)}
        else {row.item["command"].is_string() || row.has_children || fold(&row.item).is_some()});
    if !enter {
        if single_transcript(&rows) {" ↑↓ scroll · Esc close "}
        else if rows.iter().any(|row|!row.pinned && !row.bottom) {" Wheel scroll · Esc close "}
        else {" Esc close "}
    } else if width<60 {" Enter select · Esc close "}
    else if list_detail(v,st) {" ↑↓ list · Tab details · [ ] pages · / search · Esc close "}
    else if page_titles(v).is_empty() {" ↑↓ move · Enter select · / filter · Esc close "}
    else {" ↑↓ move · Tab page · Enter select · / filter · Esc close "}
}
pub fn status_items(v: &Value, st: &State) -> Vec<Value> { status_items_for(v,st,SUPPORTED) }
pub fn missing(v: &Value) -> Vec<String> { missing_for(v, SUPPORTED) }
pub fn reveal(v: &Value, st: &mut State, target: &str) -> Option<Vec<String>> { reveal_for(v, st, target, SUPPORTED) }
pub fn parent_ids(v: &Value, st: &State) -> Vec<String> { parent_ids_for(v, st, SUPPORTED) }
pub fn retain_selection(v: &Value, st: &mut State, id: Option<&str>) { retain_selection_for(v, st, id, SUPPORTED); }
pub fn choose_facet(v: &Value, st: &mut State, key: &str, value: Option<&str>) { choose_facet_for(v, st, key, value, SUPPORTED); }
pub fn choose_sort(v: &Value, st: &mut State, key: Option<&str>) { choose_sort_for(v, st, key, SUPPORTED); }
pub fn cycle_sort(v: &Value, st: &mut State) { cycle_sort_for(v, st, SUPPORTED); }
pub fn cycle_column_sort(v: &Value, st: &mut State, group: Option<&str>, column: usize) { cycle_column_sort_for(v, st, group, column, SUPPORTED); }
pub fn compact_menus(v: &Value, st: &State) -> Vec<Value> { compact_menus_for(v, st, SUPPORTED) }
pub fn list_detail(v: &Value, st: &State) -> bool { list_detail_for(v, st, SUPPORTED) }
pub fn selected_detail(v: &Arc<Value>, st: &State) -> Option<(String, Value)> {
    selected_detail_for(v, st, SUPPORTED).map(|(id,value)|(id,inline_status(&value)))
}

pub(super) const PANE_TOO_SMALL: &str = "Pane too small — zoom to use";
pub(super) const CONTEXT_ABOVE: &str = "Required context above — scroll up or Zoom";
pub(super) const CONTEXT_BELOW: &str = "Required context below — scroll down or Zoom";
pub(super) const CONTEXT_OUTSIDE: &str = "Required context above/below — scroll or Zoom";
pub(super) const CONTEXT_HIDDEN: &str = "Required context hidden — reveal or Zoom";
pub(super) const CONTEXT_REPAINT: &str = "Required context stale — wait for repaint";
pub(super) fn is_context_notice(message: &str) -> bool {
    matches!(message, PANE_TOO_SMALL | CONTEXT_ABOVE | CONTEXT_BELOW | CONTEXT_OUTSIDE | CONTEXT_HIDDEN | CONTEXT_REPAINT)
}
pub(super) const SIZE_DETAILS_VIEW: &str = "@size-details";
pub(super) fn status_control(items: &[Value], width: usize, narrow: bool, icons: &Icons) -> Option<Value> {
    let mut item=items.first()?.clone();let original=item.clone();
    let error=item["style"]=="error";
    let fallback=serde_json::json!({"name":if error{"error"}else{"blocked"},"text":if error{"✗"}else{"⚠"}});
    let own_icon=original.get("icon").filter(|icon| !icon.is_null());
    let glyph=icons.resolve(own_icon.unwrap_or(&fallback))?;
    let glyph_style=original["icon_style"].as_str().or(original["style"].as_str())
        .or_else(|| own_icon.is_none().then_some(if error {"error"} else {"warn"}));
    if narrow {if let Some(short)=item["short"].as_str().filter(|s|!s.is_empty()&&s.chars().count()<=16){item["text"]=serde_json::json!(short);}}
    let text=status_label(&item,items.len()-1,width,glyph).or_else(||status_label(&original,items.len()-1,width,glyph))?;
    Some(serde_json::json!({"text":text,"style":"control","_status_glyph":glyph,"_status_style":glyph_style,"command":"client.panel","args":{"action":"status"}}))
}
pub(super) fn size_details() -> Value {
    serde_json::json!({"kind":"panel","title":"Pane details","items":[
        {"type":"text","text":"More room needed","style":"heading","wrap":true},
        {"type":"text","text":"Your draft is kept.","wrap":true},
        {"type":"text","text":"Choose Zoom to continue.","wrap":true},
        {"type":"text","text":"Or make this pane taller.","wrap":true}]})
}
pub(super) fn title_recovery(value: &Value) -> Value {
    fn walk(value: &mut Value) {
        if !value.is_object(){return;}
        if value["type"]=="composer" {value["_tui_title_recovery"]=Value::Bool(true);}
        for field in ["items","toolbar","pages","children"] {if let Some(rows)=value[field].as_array_mut(){for row in rows {walk(row);}}}
    }
    let mut value=value.clone();walk(&mut value);value
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ContextOmission { Above, Below, TooSmall }

#[derive(Default)]
pub struct Hits {
    /// Last rendered viewport, also used to validate a selection before a deferred redraw.
    pub area: Rect,
    /// Lightweight paint evidence; no historical publication is retained by hit testing.
    pub revision: u64,
    pub page: usize,
    pub input_current: bool,
    pub row_ids: HashMap<usize,String>,
    pub detail_owner: Option<String>,
    pub rows: Vec<(Rect, usize)>,
    /// Only actually painted spinner cells; checked after overlays for visibility.
    pub spinners: Vec<(u16, u16)>,
    pub spinner_frame: usize,
    pub expanders: Vec<(Rect, usize)>,
    pub pages: Vec<(Rect, usize)>,
    pub compact_controls: Vec<(Rect, Value)>,
    pub compact_search: Option<Rect>,
    /// Chips: rect, row index, chip index.
    pub chips: Vec<(Rect, usize, usize)>,
    pub detail: Option<Box<Hits>>,
    pub detail_area: Option<Rect>,
    pub toggles: Vec<(Rect,usize)>,
    /// The `Show:` line's chips: rect, facet key, value (None: All).
    pub facets: Vec<(Rect, String, Option<String>)>,
    /// The `Sort:` chip.
    pub sort: Option<Rect>,
    /// Sortable header cells: rect, child table group id (None: panel), column index.
    pub column_sorts: Vec<(Rect, Option<String>, usize)>,
    /// "↓ Latest · End" on a following list scrolled away from its end.
    pub latest: Option<Rect>,
    /// Local recovery controls, independent of a composer's refused input hits.
    pub zooms: Vec<Rect>,
    pub tiny_details: Vec<Rect>,
    /// Inline row buttons (`actions`): rect, row index, action index.
    pub actions: Vec<(Rect, usize, usize)>,
    /// Table action overflow labels: rect and row index; opens the row's complete menu.
    pub action_overflows: Vec<(Rect, usize)>,
    /// Column action cells: rect, row index, column index (visible cells only).
    pub column_actions: Vec<(Rect, usize, usize)>,
    /// Only painted one-cell hint controls; independent of row activation/selection.
    pub hints: Vec<(Rect, HintTarget)>,
    pub(super) hint_focus: Option<HintTarget>,
    pub(super) hint_open: Option<HintTarget>,
    /// Composer draft rectangles, row indices and first visible visual rows (not rules/controls).
    pub composers: Vec<(Rect, usize, usize)>,
    /// Full necessary context surfaces, including rules/hints; bool is logical completeness.
    pub surfaces: Vec<(Rect,usize,bool)>,
    /// Ordinary history omitted by this panel's own scroll, before ancestor clipping.
    pub local_history_omissions: HashSet<String>,
    /// Required rows omitted by this panel's measured local scroll, before ancestor clipping.
    /// Diagnostic evidence only: this never grants input or removes a required surface.
    pub context_omissions: HashMap<String, ContextOmission>,
    /// Copyable text from the same rendered cells, excluding panel chrome.
    pub text: super::panel_selection::Text,
}

impl Hits {
    pub(super) fn invalidate_input(&mut self){self.input_current=false;if let Some(detail)=self.detail.as_deref_mut(){detail.invalidate_input();}}
    /// Clip every interactive surface before translating a logical viewport onto the screen.
    pub(super) fn clip_translate(&mut self, clip:Rect, dx:i64, dy:i64) {
        fn rect(r:&mut Rect,clip:Rect,dx:i64,dy:i64)->bool {
            *r=r.intersection(clip);
            if r.width==0||r.height==0{return false;}
            r.x=(i64::from(r.x)+dx) as u16;r.y=(i64::from(r.y)+dy) as u16;true
        }
        rect(&mut self.area,clip,dx,dy);
        self.rows.retain_mut(|(r,_)|rect(r,clip,dx,dy));
        self.expanders.retain_mut(|(r,_)|rect(r,clip,dx,dy));
        self.pages.retain_mut(|(r,_)|rect(r,clip,dx,dy));
        self.compact_controls.retain_mut(|(r,_)|rect(r,clip,dx,dy));
        self.chips.retain_mut(|(r,_,_)|rect(r,clip,dx,dy));
        self.toggles.retain_mut(|(r,_)|rect(r,clip,dx,dy));
        self.facets.retain_mut(|(r,_,_)|rect(r,clip,dx,dy));
        self.column_sorts.retain_mut(|(r,_,_)|rect(r,clip,dx,dy));
        self.actions.retain_mut(|(r,_,_)|rect(r,clip,dx,dy));
        self.zooms.retain_mut(|r|rect(r,clip,dx,dy));
        self.tiny_details.retain_mut(|r|rect(r,clip,dx,dy));
        self.column_actions.retain_mut(|(r,_,_)|rect(r,clip,dx,dy));
        self.hints.retain_mut(|(r,_)|rect(r,clip,dx,dy));
        self.composers.retain_mut(|(r,_,_)|rect(r,clip,dx,dy));
        self.surfaces.retain_mut(|(r,_,complete)|{*complete &= r.intersection(clip)==*r;rect(r,clip,dx,dy)});
        for r in [&mut self.compact_search,&mut self.sort,&mut self.latest,&mut self.detail_area] {
            if r.as_mut().is_some_and(|r|!rect(r,clip,dx,dy)){*r=None;}
        }
        self.spinners.retain_mut(|(x,y)|{
            if !clip.contains(ratatui::layout::Position::new(*x,*y)){return false;}
            *x=(i64::from(*x)+dx) as u16;*y=(i64::from(*y)+dy) as u16;true
        });
        self.text.lines.retain_mut(|line|{
            if !rect(&mut line.rect,clip,dx,dy){return false;}
            line.cells.retain_mut(|(x,_)|{if *x<clip.x||*x>=clip.right(){return false;}*x=(i64::from(*x)+dx) as u16;true});true
        });
        if let Some(detail)=self.detail.as_deref_mut(){detail.clip_translate(clip,dx,dy);}
        self.row_ids.retain(|i,_|self.rows.iter().any(|(_,row)|row==i)||self.surfaces.iter().any(|(_,row,_)|row==i));
    }
    fn record_spinner(&mut self, buf: &NativeBuffer, clip: Rect, x: u16, y: u16) {
        let pos = ratatui::layout::Position::new(x, y);
        if clip.contains(pos) && buf.area.contains(pos) && buf[(x,y)].symbol() == crate::ui_model::spinner::FRAMES[self.spinner_frame] {
            self.spinners.push((x,y));
        }
    }
    pub(super) fn cover_spinners(&mut self, area: Rect) {
        self.spinners.retain(|&(x,y)| !area.contains(ratatui::layout::Position::new(x,y)));
        if let Some(detail) = self.detail.as_deref_mut() { detail.cover_spinners(area); }
    }

    /// Animation-only frame: patch just cells that were actually painted and not covered by an overlay.
    pub(super) fn paint_spinners(&mut self, buf: &mut NativeBuffer, previous: &str, frame: usize) -> usize {
        let mut painted = 0;
        self.spinner_frame = frame;
        for &pos in &self.spinners {
            if buf.area.contains(ratatui::layout::Position::new(pos.0, pos.1)) && buf[pos].symbol() == previous {
                buf[pos].set_symbol(crate::ui_model::spinner::FRAMES[frame]);
                painted += 1;
            }
        }
        if let Some(detail) = self.detail.as_deref_mut() { painted += detail.paint_spinners(buf, previous, frame); }
        painted
    }

    pub fn spinner_visible(&self, buf: &NativeBuffer, glyph: &str) -> bool {
        self.spinners.iter().any(|&pos| buf[pos].symbol() == glyph)
            || self.detail.as_ref().is_some_and(|hits| hits.spinner_visible(buf, glyph))
    }
}

/// Read-only text keeps mouse text selection and row menus, not single-click row activation.
/// This is TUI hit behaviour, not keyboard selectability in the shared panel model.
pub(super) fn passive_text(item: &Value) -> bool {
    kind(item) == "terminal" || (kind(item) == "text" && !item["command"].is_string()
        && !item["actions"].as_array().is_some_and(|actions| !actions.is_empty()))
}

pub(super) use crate::ui_model::panel_body::wrap_text;

/// Width of one bracketed title action, including its leading separator.
fn title_action_width(action: &Value) -> u32 {
    u32::from(icons::width(action["text"].as_str().unwrap_or(""))) + 3
}

/// Keep a fitting prefix and make the remaining original actions reachable through one local menu.
/// Optional status controls fall back inline when dropped; they are never replaced by a bare ellipsis.
pub(super) fn fit_title_actions(actions: &[Value], budget: u16) -> Vec<Value> {
    let budget = u32::from(budget);
    if actions.iter().map(title_action_width).sum::<u32>() <= budget { return actions.to_vec(); }
    if budget < 4 { return Vec::new(); }
    let mut used = 0;
    let mut kept = Vec::new();
    for action in actions {
        let width = title_action_width(action);
        if used + width + 4 > budget { break; }
        kept.push(action.clone());
        used += width;
    }
    let dropped: Vec<Value> = actions[kept.len()..].iter()
        .filter(|action| !action["_status_glyph"].is_string()).cloned().collect();
    if !dropped.is_empty() {
        kept.push(serde_json::json!({"text":"…","style":"control","_tui_title_overflow":dropped}));
    }
    kept
}

pub(super) struct TitleControls {
    pub spans: Vec<Span<'static>>,
    pub spots: Vec<(u16, u16, Value)>,
    pub width: u16,
}

/// Shared pane/popup paint and hit offsets. Input/menus remain the original action declarations.
pub(super) fn title_controls(actions: &[Value], status: &str, status_style: Option<&str>, zoom_hint: bool, pal: &Palette) -> TitleControls {
    let mut out = TitleControls { spans: Vec::new(), spots: Vec::new(), width: 0 };
    for action in actions {
        let label = format!("[{}]", action["text"].as_str().unwrap_or(""));
        let width = icons::width(&label);
        out.spans.push(Span::raw(" "));
        out.spots.push((out.width.saturating_add(1), width, action.clone()));
        let style = pal.style(Some(action["style"].as_str().unwrap_or("accent")));
        if let Some(glyph) = action["_status_glyph"].as_str() {
            out.spans.push(Span::styled("[", style));
            out.spans.push(Span::styled(glyph.to_string(), pal.style(action["_status_style"].as_str())));
            out.spans.push(Span::styled(label[1 + glyph.len()..].to_string(), style));
        } else { out.spans.push(Span::styled(label, style)); }
        out.width = out.width.saturating_add(width).saturating_add(1);
        if zoom_hint && action["text"] == "Unzoom" {
            out.spans.push(Span::styled(" Esc back", pal.style(Some("dim"))));
            out.width = out.width.saturating_add(9);
        }
    }
    if !status.is_empty() {
        out.spans.push(Span::styled(format!(" {status}"), pal.style(status_style)));
        out.width = out.width.saturating_add(icons::width(status)).saturating_add(1);
    }
    if !out.spans.is_empty() { out.spans.push(Span::raw(" ")); out.width = out.width.saturating_add(1); }
    out
}

/// A chip's label: its `short` one when the row is narrow (`short`), else its text, with the icon.
fn chip_label(c: &Value, icons: &Icons, short: bool) -> String {
    let text = if short { c["short"].as_str().or(c["text"].as_str()) } else { c["text"].as_str() };
    let t = icons.label(&c["icon"], text.unwrap_or(""));
    if c["options"].is_array() {
        format!(" {t} ▾ ")
    } else {
        format!(" {t} ")
    }
}

/// Where each chip goes in a row of `width`: (dx, dy, width, short label). When the chips don't fit on one line,
/// those with a `short` label use it. Chips with `align: "right"` sit at the right end of the line when everything
/// fits on one; otherwise all chips wrap in order.
fn chip_lead(item: &Value, width: u16, icons: &Icons) -> u16 {
    let text = item["text"].as_str().unwrap_or("");
    if text.is_empty() { return 0; }
    let hint = panel_hint::source(item).is_some_and(|(anchor, _)| anchor == HintAnchor::Row);
    let controls = item["chips"].as_array().into_iter().flatten().fold(0u32, |n, chip|
        n.saturating_add(u32::from(icons::width(&chip_label(chip, icons, false)).min(width.max(1)))).saturating_add(1)).saturating_sub(1);
    // A newly visible label must not unnecessarily shorten controls that already fit.
    // Give their full labels first claim; clip the row label in its remaining room.
    let budget = if controls > 0 && controls < u32::from(width) {
        let room = width.saturating_sub(controls as u16).saturating_sub(1);
        let minimum = if hint { 3 } else { 1 };
        if room >= minimum { room } else { width }
    } else { width };
    icons::width(&truncate(text, budget.saturating_sub(if hint { 3 } else { 1 }) as usize))
        .saturating_add(if hint { 2 } else { 0 }).saturating_add(1).min(budget)
}

fn chip_layout(item: &Value, width: u16, icons: &Icons) -> Vec<(u16, u16, u16, bool)> {
    if width == 0 { return Vec::new(); }
    let chips: Vec<&Value> = item["chips"].as_array().into_iter().flatten().collect();
    let widths = |short: bool| chips.iter().map(|c| icons::width(&chip_label(c, icons, short)).min(width.max(1))).collect::<Vec<u16>>();
    let line = |ws: &[u16]| ws.iter().fold(0u32, |n,w| n.saturating_add(u32::from(*w)).saturating_add(1)).saturating_sub(1);
    let lead = chip_lead(item, width, icons);
    let mut short = false;
    let mut ws = widths(false);
    if line(&ws).saturating_add(u32::from(lead)) > u32::from(width) && chips.iter().any(|c| c["short"].is_string()) {
        short = true;
        ws = widths(true);
    }
    let right: Vec<bool> = chips.iter().map(|c| c["align"] == "right").collect();
    let mut out = Vec::new();
    if right.iter().any(|r| *r) && line(&ws).saturating_add(u32::from(lead)) <= u32::from(width) {
        let rights: Vec<u16> = ws.iter().zip(&right).filter(|(_, r)| **r).map(|(w, _)| *w).collect();
        let mut rx = width.saturating_sub(line(&rights) as u16);
        let mut x = lead;
        for (w, r) in ws.iter().zip(&right) {
            if *r { out.push((rx, 0, *w, short)); rx = rx.saturating_add(*w).saturating_add(1); } else { out.push((x, 0, *w, short)); x = x.saturating_add(*w).saturating_add(1); }
        }
        return out;
    }
    let (mut x, mut y) = (lead, 0u16);
    for w in ws {
        if x > 0 && u32::from(x).saturating_add(u32::from(w)) > u32::from(width) {
            x = 0;
            y = y.saturating_add(1);
        }
        out.push((x, y, w, short));
        x = x.saturating_add(w).saturating_add(1);
    }
    out
}

fn inline_fold(item: &Value) -> bool {
    kind(item) == "text" && fold(item).is_some() && item["fold_style"] == "inline"
}

struct TextLayout {
    indent: u16,
    marker: u16,
    width: u16,
}

/// One body width for text height, paint and copy cells, including depth and the tree marker.
/// Selection changes only paint, never the layout or hit map.
fn text_layout(r: &Flat, width: u16) -> TextLayout {
    let item = &r.item;
    let indent = ((r.depth.saturating_mul(2)).min(u16::MAX as usize) as u16).min(width);
    let width = width.saturating_sub(indent);
    let marker = if kind(item) == "text" && (r.has_children || inline_fold(item)) { 2.min(width) } else { 0 };
    let hint = u16::from(panel_hint::source(item).is_some_and(|(anchor, _)| anchor == HintAnchor::Row)) * 2;
    TextLayout { indent, marker, width: width.saturating_sub(marker).saturating_sub(hint) }
}

/// A row's height; a composer's follows its draft (it grows as you type, up to its `rows`); a folding row's its
/// shown lines.
fn current_gutter(item: &Value) -> u16 {
    if item["current_when"]["layout"].is_string() || item["current_when"]["layouts"].is_array() { 2 } else { 0 }
}

/// A chip's leading pad accounts for one tree-indent cell, so its visible label aligns with sibling
/// text. Root controls keep their ordinary pad. Height, paint and copy use the same remaining width.
fn chip_content(r: &Flat, width: u16) -> (u16, u16) {
    let indent = r.depth.saturating_mul(2).saturating_sub(1).min(usize::from(width)) as u16;
    (indent, width.saturating_sub(indent))
}

fn row_lines(r: &Flat, st: &State, width: u16, icons: &Icons) -> u16 {
    let base = row_content_lines(r, st.composers.get(&r.id), unfolded(r, st), width, icons);
    base.saturating_add(u16::from(panel_hint::target(r).as_ref().is_some_and(|target| st.hint_open.as_ref() == Some(target))))
}

fn row_content_lines(r: &Flat, composer: Option<&crate::ui_model::composer::Composer>, open: bool, width: u16, icons: &Icons) -> u16 {
    row_base_lines(r,composer,open,width,icons).saturating_add(body_actions::height(&r.item,width.saturating_sub(current_gutter(&r.item)),icons))
}

fn row_base_lines(r: &Flat, composer: Option<&crate::ui_model::composer::Composer>, open: bool, width: u16, icons: &Icons) -> u16 {
    let width = width.saturating_sub(current_gutter(&r.item));
    let painted;
    let r = if crate::ui_model::spinner::requested(&r.item) {
        painted = Flat { item: crate::ui_model::spinner::labels(&r.item, 0).into_owned(), ..r.clone() };
        &painted
    } else { r };
    if crate::ui_model::transcript::input(&r.item).is_some() {
        return body_len(r, text_layout(r, width).width).saturating_add(1).min(u16::MAX as usize) as u16;
    }
    if kind(&r.item) == "composer" {return composer_surface_height(&r.item,composer,width);}
    if kind(&r.item) == "message" || fold(&r.item).is_some() {
        return block_height(r,width,open);
    }
    if kind(&r.item) == "text" && (r.item["format"] == "markdown" || r.item["wrap"] == true) {
        return body_len(r, text_layout(r, width).width).clamp(1, u16::MAX as usize) as u16;
    }
    let width = if kind(&r.item) == "chips" { chip_content(r, width).1 } else { width };
    lines(&r.item, width, icons)
}

fn block_height(r:&Flat,width:u16,open:bool)->u16{
    let total=body_len(r,block_width(r,width));let shown=match(fold(&r.item),open){(Some(n),false)=>n.min(total),_=>total};let(card,_)=message_look(&r.item,SUPPORTED);let message=kind(&r.item)=="message";
    shown.saturating_add(2*usize::from(card)).saturating_add(usize::from(message)).saturating_add(usize::from(!inline_fold(&r.item)&&fold_label(&r.item,total,open).is_some())).clamp(1,u16::MAX as usize) as u16
}

#[cfg(test)]
use crate::ui_model::panel_body::LAYOUTS as BODY_LAYOUTS;

/// Body layout is shared by height, paint and copy. Only visible rows are painted;
/// unchanged offscreen rows reuse their width-keyed layout, including on live publications.
fn body_lines(r: &Flat, width: u16) -> Arc<Vec<crate::ui_model::markdown::Line>> {
    r.body.lines(&r.item, width)
}

fn body_len(r: &Flat, width: u16) -> usize {
    if r.body_bound && !crate::ui_model::spinner::requested(&r.item) { r.body.len(&r.item, width) }
        else { body_lines(r, width).len() }
}

fn block_width(r: &Flat, width: u16) -> u16 {
    let message = kind(&r.item) == "message";
    let (card, _) = message_look(&r.item, SUPPORTED);
    if message { width.saturating_sub((r.depth.saturating_mul(2).min(u16::MAX as usize) as u16).saturating_add(2).saturating_add(if card { 2 } else { 0 })) }
        else { text_layout(r, width).width }.max(1)
}

/// Every line a text row (with `fold`) or message block draws, as (text, style tag, kind): a message's
/// left-bar header ("title") and body ("side"), ordinary text, fold line ("fold"), and card padding ("pad").
/// Tags: markdown's, or "" plain. Message boxes have no horizontal or closing row.
#[cfg(test)]
fn block_lines(r: &Flat, width: u16, open: bool) -> Vec<(crate::ui_model::markdown::Line, &'static str)> {
    block_lines_window(r, width, open, 0, usize::MAX)
}

fn block_lines_window(r: &Flat, width: u16, open: bool, skip: usize, count: usize) -> Vec<(crate::ui_model::markdown::Line, &'static str)> {
    let item = &r.item;
    let message = kind(item) == "message";
    let (card, _) = message_look(item, SUPPORTED);
    let inner = block_width(r, width);
    let body = body_lines(r, inner);
    let total = body.len();
    let inline = inline_fold(item);
    let label = if inline { None } else { fold_label(item, total, open) };
    let shown = match (fold(item), open) { (Some(n), false) => n.min(total), _ => total };
    let mut head: Vec<(crate::ui_model::markdown::Line, &'static str)> = Vec::new();
    let mut tail = Vec::new();
    if card { head.push((Vec::new(), "pad")); }
    if message { head.push((vec![(item["title"].as_str().or(item["text"].as_str()).unwrap_or("").to_string(), "")], "title")); }
    if let Some(l) = label { tail.push((vec![(l, "")], "fold")); }
    if card { tail.push((Vec::new(), "pad")); }
    let body_start = head.len();
    head.iter().map(|(line, part)| (line, *part))
        .chain(body.iter().take(shown).map(|line| (line, if message { "side" } else { "" })))
        .chain(tail.iter().map(|(line, part)| (line, *part)))
        .enumerate().skip(skip).take(count).map(|(i, (line, part))| {
            let mut line = line.clone();
            if inline && !open && shown < total && i + 1 == body_start + shown {
                line.push(("…".into(), ""));
                line = crate::ui_model::markdown::cut_cell(line, inner as usize);
            }
            (line, part)
        }).collect()
}

fn lines(item: &Value, width: u16, icons: &Icons) -> u16 {
    if kind(item)=="composer" {return composer_height(item).saturating_add(2);}
    if kind(item)=="text" && item["format"]=="markdown" {return crate::ui_model::markdown::lines(item["text"].as_str().unwrap_or(""),width as usize).len().clamp(1,u16::MAX as usize) as u16;}
    if kind(item)=="text" && item["wrap"]==true {return wrap_text(item["text"].as_str().unwrap_or(""),width).len().min(u16::MAX as usize) as u16;}
    if kind(item) == "chips" {
        return chip_layout(item, width, icons).iter().map(|c| c.1.saturating_add(1)).max().unwrap_or(1);
    }
    1 + item["description"].as_str().map(|_| 1).unwrap_or(0)
}

/// Height the content wants at `width` (for sizing popups), including page/toolbar/facet/column chrome.
pub fn height(v: &Value, st: &State, width: u16, icons: &Icons) -> u16 {
    let bar:u16 = if page_titles(v).is_empty() { 0 } else { 2 };
    let bar = bar.saturating_add(u16::from(option(v, st, "compact_header")["title"].is_string()))
        .saturating_add(compact_layout(v, st, width).last().map(|(_, y, _, _)| y.saturating_add(1)).unwrap_or(0));
    if list_detail(v,st){return bar.saturating_add(28);}
    let source = rows(v, st);
    let projected = body_actions::project(&source,width);
    let rows = projected.as_deref().unwrap_or(&source);
    // Chrome uses styles only for painting, so the default palette has the same measured widths.
    let chrome = chrome_lines(v, st, width, &Palette::default());
    let rule = (chrome == 0 && rows.iter().any(|r| r.pinned)) as u16; // render_list draws one shared rule
    // A list left empty (by a facet or filter) still shows one line saying so, under its controls.
    let empty = rows.iter().all(|r| r.pinned) as u16;
    bar.saturating_add(chrome).saturating_add(rule).saturating_add(empty).saturating_add(rows.iter().fold(0u16,|sum,r|sum.saturating_add(row_lines(r,st,width,icons))))
}

fn text_style(item: &Value, pal: &Palette) -> Style {
    match item["style"].as_str() {
        None if item["disabled"] == true => pal.style(Some("dim")),
        s => pal.style(s),
    }
}

/// A badge: its `color` if it names one this client can show, else its semantic style.
fn badge_style(b: &Value, pal: &Palette) -> Style {
    match theme::parse_color(&b["color"]) {
        Some(c) => Style::new().bg(c).fg(pal.badge_text),
        None => pal.badge(b["style"].as_str()),
    }
}

fn paint_hint_mark(buf: &mut Buffer, row: Rect, x: u16, y: u16, target: HintTarget, hits: &mut Hits, pal: &Palette) {
    if x >= row.right() || y < row.y || y >= row.bottom() { return; }
    let style = pal.style(Some("warn"));
    let style = if hits.hint_focus.as_ref() == Some(&target) { style.add_modifier(Modifier::REVERSED | Modifier::BOLD) } else { style };
    buf.set_string(x, y, "?", style);
    hits.hints.push((Rect::new(x, y, 1, 1), target));
}

#[allow(clippy::too_many_arguments)]
fn paint_hint_label(buf: &mut Buffer, row: Rect, x: u16, y: u16, text: &str, width: u16, style: Style, r: &Flat, hits: &mut Hits, pal: &Palette) {
    let room = width.min(row.right().saturating_sub(x));
    let hint = panel_hint::target(r).filter(|target| target.anchor == HintAnchor::Row);
    let label = truncate(text, room.saturating_sub(if hint.is_some() { 2 } else { 0 }) as usize);
    buf.set_string(x, y, &label, style);
    if let Some(target) = hint.filter(|_| room > 0) {
        let at = x.saturating_add(icons::width(&label)).saturating_add(u16::from(room > 1));
        paint_hint_mark(buf, row, at.min(row.right().saturating_sub(1)), y, target, hits, pal);
    }
}

/// Draw the panel into `area`. Keeps the selection visible and returns hit areas.
pub fn render(buf: &mut NativeBuffer, area: Rect, v: &Arc<Value>, st: &mut State, focused: bool, pal: &Palette, icons: &Icons, key_labels: Option<&str>) -> Hits {
    render_surface(buf, area, v, st, focused, pal, icons, key_labels, true)
}

/// Popups retain their ordinary start/cursor; current markers do not move their selection.
#[allow(clippy::too_many_arguments)]
pub fn render_popup(buf: &mut NativeBuffer, area: Rect, v: &Arc<Value>, st: &mut State, focused: bool, pal: &Palette, icons: &Icons, key_labels: Option<&str>) -> Hits {
    render_surface(buf, area, v, st, focused, pal, icons, key_labels, false)
}

#[allow(clippy::too_many_arguments)]
fn render_surface(buf: &mut NativeBuffer, area: Rect, v: &Arc<Value>, st: &mut State, focused: bool, pal: &Palette, icons: &Icons, key_labels: Option<&str>, track_current: bool) -> Hits {
    let mut hits=render_clipped(&mut Buffer::borrowed(buf),area,v,st,focused,pal,icons,key_labels,track_current);hits.page=st.page;hits.input_current=true;hits
}

#[allow(clippy::too_many_arguments)]
fn render_clipped(buf: &mut Buffer, area: Rect, v: &Arc<Value>, st: &mut State, focused: bool, pal: &Palette, icons: &Icons, key_labels: Option<&str>, track_current: bool) -> Hits {
    let mut hits = Hits { area, spinner_frame: st.spinner_frame, ..Default::default() };
    if area.width < 6 || area.height <= 2 {
        // Recovery gets the tiny body before list/pin allocation: the normal bottom-pin path
        // requires more than two rows and would otherwise show conversation without any Zoom.
        if area.width>0&&area.height>0 {
            if let Some((index,row))=rows(v,st).into_iter().enumerate().find(|(_,row)|kind(&row.item)=="composer"&&row.item["_tui_tiny"]==true) {
                let rect=Rect{y:area.bottom()-area.height.min(2),height:area.height.min(2),..area};
                st.composers.entry(row.id.clone()).or_insert_with(||crate::ui_model::composer::Composer::new(&row.item));
                hits.row_ids.insert(index,row.id.clone());
                hits.surfaces.push((rect,index,false));
                hits.context_omissions.insert(row.id.clone(), ContextOmission::TooSmall);
                draw_compact_composer(buf,rect,&row.item,index,&mut hits,pal,composer_of(st,&row,focused));
                return hits;
            }
        }
        if area.width < 6 || area.height == 0 {return hits;}
    }
    let missing = missing(v);
    if !missing.is_empty() {
        buf.set_string(area.x, area.y, "This view needs a newer vqro UI", pal.style(Some("warn")));
        if area.height > 1 {
            buf.set_string(area.x, area.y + 1, format!("(missing: {})", missing.join(", ")), pal.style(Some("dim")));
        }
        return hits;
    }
    st.keep_page(v);
    if track_current { st.sync_current_selection(v, SUPPORTED, focused); }
    let mut area = area;

    // Page bar.
    let titles = page_titles(v);
    if !titles.is_empty() {
        st.page = st.page.min(titles.len() - 1);
        let mut x = area.x;
        for (i, t) in titles.iter().enumerate() {
            let label = format!(" {t} ");
            let w = icons::width(&label);
            if x + w > area.right() {
                break;
            }
            let style = if i == st.page { pal.badge(Some("accent")).add_modifier(Modifier::BOLD) } else { pal.style(Some("muted")) };
            buf.set_string(x, area.y, &label, style);
            hits.pages.push((Rect { x, y: area.y, width: w, height: 1 }, i));
            x += w + 1;
        }
        if area.height > 1 {
            buf.set_string(area.x, area.y + 1, "─".repeat(area.width as usize), pal.border(false));
        }
        area = Rect { y: area.y + 2, height: area.height.saturating_sub(2), ..area };
    }
    // Optional chrome belongs to the active page, below the page bar.
    let compact_header_area = if option(v, st, "compact_header")["title"].is_string() && area.height > 0 {
        let row = Rect { height: 1, ..area };
        let title = option(v, st, "compact_header")["title"].as_str().unwrap_or("");
        let title_width = icons::width(title).min(row.width.saturating_sub(12));
        buf.set_string(row.x, row.y, truncate(title, title_width as usize), pal.style(Some("heading")).add_modifier(Modifier::BOLD));
        let sx = row.x.saturating_add(title_width).saturating_add(3).min(row.right());
        let search = Rect { x: sx, width: row.right().saturating_sub(sx).saturating_sub(12), ..row };
        if search.width > 0 {
            buf.set_string(search.x, search.y, " ".repeat(search.width as usize), Style::new().bg(pal.surface));
            let query = if st.filter.is_empty() { "Search /".to_string() } else { format!("/{}", st.filter) };
            buf.set_string(search.x, search.y, truncate(&query, search.width as usize), pal.style(Some(if st.filter.is_empty() { "dim" } else { "accent" })).bg(pal.surface));
            hits.compact_search = Some(search);
        }
        area.y += 1; area.height -= 1;
        Some(row)
    } else { None };
    if option(v, st, "compact_facets") == true {
        let controls = compact_layout(v, st, area.width);
        let mut height = 0;
        for (x, y, w, menu) in controls {
            if y < area.height {
                let rect = Rect::new(area.x + x, area.y + y, w, 1);
                buf.set_string(rect.x, rect.y, truncate(menu["text"].as_str().unwrap_or(""), w as usize), pal.style(Some("control")).bg(pal.surface));
                hits.compact_controls.push((rect, menu));
                height = y + 1;
            }
        }
        area.y += height; area.height -= height;
    }
    if !st.filter.is_empty() && area.height > 1 && compact_header_area.is_none() {
        buf.set_string(area.x, area.y, format!("/{}", st.filter), Style::new().fg(pal.prompt));
        area = Rect { y: area.y + 1, height: area.height - 1, ..area };
    }

    if list_detail(v,st) {
        let all=st.prepare_for(v, SUPPORTED);st.sel=st.sel.min(all.rows.len().saturating_sub(1));
        if !all.rows.get(st.sel).is_some_and(|r|selectable(&r.item)){st.sel=first(&all.rows);}
        let selected=selected_detail(v,st);
        let wide=area.width>=96;
        let (list,detail)=if wide {let w=(area.width*2/5).max(36);(Rect{width:w,..area},Rect{x:area.x+w+1,width:area.width.saturating_sub(w+1),..area})}
            else {let wanted=all.rows.iter().fold(1u16,|h,r|h.saturating_add(row_lines(r,st,area.width,icons))).saturating_add(chrome_lines(v,st,area.width,pal));let h=(area.height/2).max(1).min(area.height).min(wanted);(Rect{height:h,..area},Rect{y:area.y+h+1,height:area.height.saturating_sub(h+1),..area})};
        render_list(buf,list,v,st,focused&&!st.detail_focus,pal,icons,&mut hits,true,key_labels);
        if detail.height>1 {
            if wide {for y in area.y..area.bottom(){buf.set_string(detail.x-1,y,"│",pal.border(false));}}
            else if detail.y>area.y {buf.set_string(area.x,detail.y-1,"─".repeat(area.width as usize),pal.border(false));}
            if let Some((id,value))=selected {
                sync_detail(st,&id);
                let title=value["title"].as_str().unwrap_or("Details");
                let right = value["title_right"].as_str().unwrap_or("");
                let rw = icons::width(right).min(detail.width);
                let tw = detail.width.saturating_sub(if right.is_empty() { 0 } else { rw.saturating_add(2) });
                buf.set_string(detail.x,detail.y,truncate(title,tw as usize),pal.style(Some("heading")).add_modifier(Modifier::BOLD));
                if rw > 0 { buf.set_string(detail.right()-rw,detail.y,truncate(right,rw as usize),pal.badge(value["title_right_style"].as_str())); }
                let body=Rect{y:detail.y+1,height:detail.height-1,..detail};
                let mut child=st.detail.take().unwrap_or_default();
                child.spinner_frame = st.spinner_frame;
                hits.detail_owner=Some(id.clone());
                hits.detail=Some(Box::new(render_surface(buf,body,&Arc::new(value),&mut child,focused&&st.detail_focus,pal,icons,key_labels,track_current)));
                st.detail=Some(child);hits.detail_area=Some(detail);
            }else{buf.set_string(detail.x,detail.y,"Select an item for details",pal.style(Some("dim")));}
        }
    } else { render_list(buf,area,v,st,focused,pal,icons,&mut hits,false,key_labels); }
    if let Some(header) = compact_header_area {
        let prepared = st.prepare_for(v, SUPPORTED);
        let result = |r: &&Flat| selectable(&r.item) && !r.pinned && !r.bottom;
        let n = prepared.rows.iter().filter(result).count();
        let mut unfiltered = st.clone(); unfiltered.filter.clear(); unfiltered.facets.clear();
        let total = rows(v, &unfiltered).iter().filter(result).count();
        let visible: Vec<usize> = hits.rows.iter().filter_map(|(_,i)| prepared.rows.get(*i).filter(|r| selectable(&r.item) && !r.pinned && !r.bottom).map(|_| *i)).collect();
        let count = if visible.len() < n && !visible.is_empty() {
            let first = prepared.rows[..visible[0]].iter().filter(result).count()+1;
            let last = prepared.rows[..=*visible.last().unwrap()].iter().filter(result).count();
            format!("{n} · {first}–{last}")
        } else if n < total { format!("{n}/{total}") } else { n.to_string() };
        let width = icons::width(&count).min(header.width);
        buf.set_string(header.right()-width,header.y,truncate(&count,width as usize),pal.style(Some("muted")));
    }
    hits
}

fn sum_heights(heights: &[u32]) -> u32 { heights.iter().copied().fold(0, u32::saturating_add) }

/// Resolve the last painted row/line against this geometry. A wheel gesture queued before
/// publication is first interpreted against the old heights, never discarded by rebasing.
fn anchored_top(anchor: &ScrollAnchor, requested: usize, rows: &[Flat], heights: &[u32]) -> Option<u32> {
    let mut id = anchor.row.as_str();
    let mut within = anchor.line;
    if requested != anchor.top {
        let old: HashSet<&str> = anchor.ids.iter().map(String::as_str).collect();
        if !rows.iter().any(|row| old.contains(row.id.as_str())) { return None; }
        let requested = requested.min(u32::MAX as usize) as u32;
        let mut offset = 0u32;
        for (index, height) in anchor.heights.iter().enumerate() {
            if requested < offset.saturating_add(*height) || index + 1 == anchor.heights.len() {
                id = anchor.ids.get(anchor.start + index)?.as_str();
                within = requested.saturating_sub(offset).min(height.saturating_sub(1));
                break;
            }
            offset = offset.saturating_add(*height);
        }
    }
    let old = anchor.ids.iter().position(|row| row == id)?;
    let index = anchored_index(&anchor.ids, old, rows, false)?;
    // A composer owns its editor's scroll; list anchoring must not crop its controls.
    let within = if rows[index].id == id && kind(&rows[index].item) != "composer" { within.min(heights[index].saturating_sub(1)) } else { 0 };
    Some(sum_heights(&heights[..index]).saturating_add(within))
}

#[allow(clippy::too_many_arguments)]
fn render_list(buf:&mut Buffer,mut area:Rect,v:&Arc<Value>,st:&mut State,focused:bool,pal:&Palette,icons:&Icons,hits:&mut Hits,indicator:bool,key_labels:Option<&str>) {
    if area.width<2 || area.height==0{return;}
    let show_footer = indicator && option(v, st, "list_footer") != false;
    let prepared = st.prepare_for(v, SUPPORTED);
    let action_projection = body_actions::project(&prepared.rows,area.width);
    let rows = action_projection.as_deref().unwrap_or(&prepared.rows);
    // Autofocus can mark a fresh composer as editing before any key has created
    // its draft. Materialize it here so its rules, cursor and hints agree.
    for r in rows.iter().filter(|r| kind(&r.item) == "composer") {
        st.composers.entry(r.id.clone()).or_insert_with(|| crate::ui_model::composer::Composer::new(&r.item));
    }
    let footer=(show_footer && area.height>1).then_some(area.bottom().saturating_sub(1));
    if show_footer && area.height>1 {
        let n=rows.iter().filter(|r|selectable(&r.item)).count();
        let total=prepared.total;
        let text=super::keys::display_labels(&format!("{n} of {total} · PgUp/PgDn{} · Tab: details",hint_keys(v,st)),key_labels);
        buf.set_string(area.x,area.bottom()-1,truncate(&text,area.width as usize),pal.style(Some("dim")));
        area.height-=1;
    }
    if !rows.is_empty() {
        follow(v, rows, st);
        st.sel = st.sel.min(rows.len() - 1);
        if !selectable(&rows[st.sel].item) {
            st.sel = step(&rows, st.sel, 1);
        }
    }

    st.sync_hints(rows);
    hits.hint_focus = st.hint_focus.clone();
    hits.hint_open = st.hint_open.clone();
    // Pinned toolbar rows first, then a rule, then the scrolling list.
    let pinned = rows.iter().take_while(|r| r.pinned).count();
    let mut y = area.y;
    for (i, r) in rows.iter().enumerate().take(pinned) {
        let h = row_lines(r, st, area.width, icons).min(area.bottom().saturating_sub(y));
        if h == 0 {
            break;
        }
        draw_row(buf, Rect { x: area.x, y, width: area.width, height: h }, r, focused && !st.current_hidden && i == st.sel, st.chip, i, 0, hits, pal, icons, composer_of(st, r, focused), unfolded(r, st));
        y += h;
    }
    // The facet/sort line (features `facets`, `sort`): client-drawn, below the toolbar.
    let line_h = if y < area.bottom() { facet_line(buf, Rect { x: area.x, y, width: area.width, height: area.bottom() - y }, v, st, pal, hits) } else { 0 };
    let line_drawn = line_h > 0;
    y += line_h;
    // Columns (feature `columns`): one layout for every row of this pane, and a header line when labelled.
    let spec = declared(v, st, "columns").filter(|c| !c.is_empty());
    let layout = spec.map(|spec| column_layout(spec, rows, area.width.saturating_sub(1), icons));
    if let Some(l) = layout.as_ref().filter(|l| l.header.is_some()) {
        if y < area.bottom() {
            let spec = spec.unwrap();
            let cells = spec.iter().map(|c| cell_text(&c["label"])).collect();
            let cells = sort_header_cells(cells, &l.widths, active_column_sort(spec, st.column_sort));
            let (header, spans) = join_cell_spans(cells, &l.widths, &l.aligns);
            buf.set_string(area.x + l.start, y, truncate(&header, area.width.saturating_sub(l.start) as usize), pal.style(Some("muted")).add_modifier(Modifier::BOLD));
            for (i, (column, span)) in spec.iter().zip(spans).enumerate() {
                if column["sortable"] == true { if let Some((offset, width)) = span {
                    let x = area.x.saturating_add(l.start).saturating_add(offset as u16);
                    let width = (width.min(u16::MAX as usize) as u16).min(area.right().saturating_sub(x));
                    if width > 0 { hits.column_sorts.push((Rect::new(x, y, width, 1), None, i)); }
                } }
            }
            y += 1;
        }
    }
    if (pinned > 0 || line_drawn || layout.as_ref().is_some_and(|l| l.header.is_some())) && y < area.bottom() {
        buf.set_string(area.x, y, "─".repeat(area.width as usize), pal.border(false));
        y += 1;
    }
    // Nothing to list: the toolbar, facet line and headers above stay, so a choice that leaves nothing (a facet
    // with 0 items, a filter) can be undone with the mouse (the human's empty [Table] popup).
    if rows.iter().all(|r| r.pinned) {
        st.top = 0;
        st.scroll_anchor = None;
        let msg = if !st.filter.is_empty() { "(no matches)" }
            else if !st.facets.is_empty() { "Nothing matches this choice: pick All above" }
            else { "(empty)" };
        if y < area.bottom() { buf.set_string(area.x, y, truncate(msg, area.width as usize), pal.style(Some("dim"))); }
        return;
    }
    let laid: Vec<Flat>;
    let rows: &[Flat] = match &layout { Some(l) => { laid = rows.iter().map(|r| l.apply(r, icons)).collect(); &laid } None => rows };
    let local = child_tables(rows, area.width.saturating_sub(1), icons, st);
    let rows = local.as_deref().unwrap_or(rows);
    // `pin: "bottom"` rows (feature pin): below the list, never scrolled, normally
    // at most half of what is left. Reserve a composer's minimum box/controls
    // when there is room, so a short pane does not lose its clickable controls.
    let first_bottom = rows.iter().position(|r| r.bottom).unwrap_or(rows.len());
    let mut bottom_y = area.bottom();
    if first_bottom < rows.len() && area.bottom() > y + 2 {
        let wanted: u16 = rows[first_bottom..].iter().fold(1u16, |h, r| h.saturating_add(row_lines(r, st, area.width, icons)));
        let room = area.bottom() - y;
        let composer = rows.iter().enumerate().skip(first_bottom).find(|(_, row)| kind(&row.item) == "composer").map(|(i, _)| i);
        let compact=composer.is_some_and(|i|rows[i].item["_tui_compact"]==true);
        let minimum = if compact {3}else if composer.is_some() { 5 } else { 2 };
        bottom_y = area.bottom() - wanted.min((room / 2).max(minimum).min(room));
        // A composer (including one following a pinned group) owns its rules.
        // Keep the shared separator's cell as breathing room above that group.
        let input_group = rows[first_bottom].has_children && composer.is_some_and(|c| c > first_bottom);
        if kind(&rows[first_bottom].item) != "composer" && !input_group {
            buf.set_string(area.x, bottom_y, "─".repeat(area.width as usize), pal.border(false));
        }
        let mut by = bottom_y + 1;
        for (i, r) in rows.iter().enumerate().skip(first_bottom) {
            // Earlier bottom-pinned statuses may be clipped, never the input's minimum box/controls.
            let limit = if composer.is_some_and(|c| i < c) { area.bottom().saturating_sub(if compact{2}else{4}) } else { area.bottom() };
            let h = row_lines(r, st, area.width, icons).min(limit.saturating_sub(by));
            if h == 0 {
                if composer.is_some_and(|c| i < c) { continue; }
                break;
            }
            draw_row(buf, Rect { x: area.x, y: by, width: area.width, height: h }, r, focused && !st.current_hidden && i == st.sel, st.chip, i, 0, hits, pal, icons, composer_of(st, r, focused), unfolded(r, st));
            by += h;
        }
    }
    let area = Rect { y, height: bottom_y.saturating_sub(y), ..area };
    if area.height == 0 {
        return;
    }
    let list = &rows[pinned..first_bottom];
    let tail=if v["_tui_compact_panel"]==true{v["adaptive"]["tail_group"].as_str().zip(v["adaptive"]["tail_rows"].as_u64()).map(|(g,n)|(g,n.clamp(1,u32::MAX as u64) as u32))}else{None};
    let budgeted:Vec<bool>=list.iter().map(|row|{
        let Some((wanted,_))=tail else{return false;};let mut at=Some(row);let mut group=None;
        while let Some(r)=at{if kind(&r.item)=="composer"||r.item["essential"]==true||matches!(r.item["style"].as_str(),Some("warn"|"error")){return false;}if group.is_none(){group=r.item["group"].as_str();}at=r.parent.and_then(|p|rows.get(p));}group==Some(wanted)
    }).collect();
    let tail=tail.filter(|_|budgeted.iter().any(|g|*g));
    let capacity=|heights:&[u32]|{let after=budgeted.iter().rposition(|g|*g).map(|last|sum_heights(&heights[last+1..]));after.zip(tail).map(|(after,(_,n))|u32::from(area.height).min(n.saturating_add(after))).unwrap_or(u32::from(area.height))};

    // Scroll so the selection is visible, in lines.
    // Measure at the width we will actually paint. Only a real overflow reserves a scrollbar cell.
    let measure = |width| list.iter().map(|r| row_lines(r, st, width, icons) as u32).collect::<Vec<_>>();
    let mut heights = measure(area.width);
    if sum_heights(&heights) > capacity(&heights) {
        heights = measure(area.width.saturating_sub(1));
    }
    let total = sum_heights(&heights);
    let scroll_height=capacity(&heights);
    let previous_anchor = st.scroll_anchor.take();
    let explicit_down = previous_anchor.as_ref().map(|anchor| st.top > anchor.top).unwrap_or(true);
    let mut top = st.top.min(u32::MAX as usize) as u32;
    if let Some(anchor) = previous_anchor.as_ref().filter(|anchor| st.manual_scroll || !anchor.following) {
        if let Some(rebased) = anchored_top(anchor, st.top, list, &heights) { top = rebased; }
    }
    let focused_row = st.hint_focus.as_ref().and_then(|target| rows.iter().position(|row| row.id == target.row)).unwrap_or(st.sel);
    if v["follow"] == true && !st.manual_scroll && !(focused_row >= pinned && focused_row < first_bottom) {
        top = u32::MAX;  // following while the selection is on a pinned row: keep the list at its end
    } else if focused_row >= pinned && focused_row < first_bottom && !st.manual_scroll {
        let s = focused_row - pinned;
        let sel_start = sum_heights(&heights[..s]);
        let sel_end = sel_start.saturating_add(heights[s]);
        if sel_start < top {
            top = sel_start;
        }
        if sel_end > top.saturating_add(scroll_height) {
            top = if heights[s]>scroll_height {sel_start}else{sel_end.saturating_sub(scroll_height)};
        }
    }
    // Rebase the reader first, then enforce the last full page. A surviving anchor must not
    // leave rows hidden after collapse/removal or a taller viewport (relay-174).
    // This geometry clamp is not a navigation gesture and cannot itself resume following.
    top = top.min(total.saturating_sub(scroll_height));
    let resumed = st.manual_scroll && v["follow"] == true && explicit_down && top >= total.saturating_sub(scroll_height);
    if resumed {
        st.manual_scroll = false;
        st.follow_end = None;
    }
    let mut area=area;
    if indicator && top>0 && area.height>2 && tail.is_none() {
        let header_at=|top:u32| {let mut offset=0u32;let mut header=None;for (r,h) in list.iter().zip(&heights){if offset>top{break;}if kind(&r.item)=="header"{header=r.item["text"].as_str();}offset=offset.saturating_add(*h);}header};
        if header_at(top).is_some() {
            let header_y=area.y;area.y+=1;area.height-=1;
            if st.sel>=pinned && st.sel<first_bottom && !st.manual_scroll {let s=st.sel-pinned;let start=sum_heights(&heights[..s]);let end=start.saturating_add(heights[s]);if end>top.saturating_add(u32::from(area.height)){top=if heights[s]>area.height as u32{start}else{end.saturating_sub(area.height as u32)};}}
            if let Some(header)=header_at(top){buf.set_string(area.x,header_y,truncate(header,area.width as usize),pal.style(Some("heading")).add_modifier(Modifier::BOLD));}
        }
    }
    st.top = top as usize;
    let scrollbar = total > scroll_height;
    let body = Rect { width: area.width - scrollbar as u16, ..area };

    // Source offsets stay raw for ordinary wheel/manual access. Only the named region spends this
    // frame's rendered-line budget; skipped group lines never lend their allowance to that group.
    let(mut line,mut used,mut remaining)=(0u32,0u32,tail.map(|(_,n)|n).unwrap_or(u32::MAX));let mut plan=Vec::new();
    for(j,_)in list.iter().enumerate(){let h=heights[j];if line.saturating_add(h)<=top{line=line.saturating_add(h);continue;}let skip=top.saturating_sub(line);line=line.saturating_add(h);if used>=u32::from(body.height){break;}let mut take=(h-skip).min(u32::from(body.height)-used);if budgeted[j]{take=take.min(remaining);remaining-=take;}if take>0{plan.push((j,skip,take));used+=take;}}
    let painted_anchor = plan.first().map(|(index, skip, _)| (list[*index].id.clone(), *skip));
    let mut offset = 0u32;
    let painted: HashMap<usize, (u32, u32)> = plan.iter().map(|(index, skip, take)| (*index, (*skip, *take))).collect();
    for (index, row) in list.iter().enumerate() {
        let height = heights[index];
        if necessary_context(&row.item) {
            let omission = match painted.get(&index) {
                Some((skip, take)) if *skip == 0 && *take >= height => None,
                _ if height > u32::from(body.height) => Some(ContextOmission::TooSmall),
                Some((skip, _)) if *skip > 0 => Some(ContextOmission::Above),
                None if offset.saturating_add(height) <= top => Some(ContextOmission::Above),
                _ => Some(ContextOmission::Below),
            };
            if let Some(omission) = omission { hits.context_omissions.insert(row.id.clone(), omission); }
        }
        offset = offset.saturating_add(height);
    }
    let mut y=if tail.is_some()&&v["follow"]==true&&!st.manual_scroll&&top==total.saturating_sub(scroll_height){body.bottom().saturating_sub(used as u16)}else{body.y};
    for(j,skip,take)in plan{let i=j+pinned;let r=&list[j];draw_row(buf,Rect{x:body.x,y,width:body.width,height:take as u16},r,focused&&!st.current_hidden&&i==st.sel,st.chip,i,skip.min(u16::MAX as u32) as u16,hits,pal,icons,composer_of(st,r,focused),unfolded(r,st));y=y.saturating_add(take.min(u16::MAX as u32) as u16);}

    // A following list (a conversation) scrolled away from its newest rows says how to get back.
    if v["follow"] == true && top.saturating_add(u32::from(body.height)) < total && body.height > 1 {
        let hint = "↓ Latest · End";
        let w = icons::width(hint);
        if body.width > w + 2 {
            let r = Rect { x: body.right() - w - 1, y: body.bottom() - 1, width: w, height: 1 };
            buf.set_string(r.x, r.y, hint, pal.badge(Some("control")));
            hits.latest = Some(r);
            hits.text.cover_tail(r);
        }
    }
    if scrollbar {
        let x = area.right() - 1;
        let thumb = (u64::from(area.height) * u64::from(scroll_height.min(u32::from(area.height))) / u64::from(total)).max(1) as u16;
        let pos = (((top as u64 * area.height as u64) / total as u64) as u16).min(area.height.saturating_sub(thumb));
        for dy in 0..area.height {
            let (sym, style) = if dy >= pos && dy < pos + thumb { ("┃", Style::new().fg(pal.accent)) } else { ("│", pal.border(false)) };
            buf.set_string(x, area.y + dy, sym, style);
        }
    }
    let visible=hits.rows.iter().filter(|(_,i)|rows.get(*i).is_some_and(|r|selectable(&r.item))).map(|(_,i)|*i).collect::<Vec<_>>();
    st.page_step=visible.len().max(1);
    if let (Some(y),Some(first),Some(last))=(footer,visible.first(),visible.last()) {
        let n=rows.iter().filter(|r|selectable(&r.item)).count();
        let total=prepared.total;
        let start=rows[..*first].iter().filter(|r|selectable(&r.item)).count()+1;let end=rows[..=*last].iter().filter(|r|selectable(&r.item)).count();
        buf.set_string(area.x,y," ".repeat(area.width as usize),pal.style(Some("dim")));
        let extra=hint_keys(v,st);
        buf.set_string(area.x,y,truncate(&super::keys::display_labels(&format!("{n} of {total} · {start}-{end} · PgUp/PgDn{extra} · Tab"),key_labels),area.width as usize),pal.style(Some("dim")));
    }
    let end = list.iter().rposition(|row| selectable(&row.item)).map(|index| pinned + index);
    let following = v["follow"] == true && !st.manual_scroll && (resumed || st.sel < pinned || st.sel >= first_bottom || end.is_some_and(|end| st.sel >= end));
    st.scroll_anchor = painted_anchor.map(|(row, line)| ScrollAnchor {
        row, line, top: st.top, ids: prepared.ids.clone(), heights, start: pinned, following,
    });
    st.remember_selection();
}

/// Footer hints for the keys a pane's declarations add: `f` cycles Show, `s` cycles Sort.
fn hint_keys(v: &Value, st: &State) -> String {
    let mut s = String::new();
    if declared(v, st, "facets").is_some_and(|f| !f.is_empty()) { s.push_str(" · f show"); }
    if declared(v, st, "sorts").is_some_and(|f| !f.is_empty()) { s.push_str(" · s sort"); }
    s
}

/// The `Show: All n · value n …   Sort: label ▾` line (features `facets`, `sort`) as chips laid out in `width`,
/// wrapping onto further lines: (dx, dy, text, style, what) where `what` is a facet (key, value) or the sort chip.
type LineChip = (u16, u16, String, Style, Option<(String, Option<String>)>, bool);
fn compact_layout(v: &Value, st: &State, width: u16) -> Vec<(u16, u16, u16, Value)> {
    let (mut x, mut y) = (0u16, 0u16);
    compact_menus(v, st).into_iter().enumerate().map(|(i, menu)| {
        let w = icons::width(menu["text"].as_str().unwrap_or("")).min(width);
        if i > 0 && ((width < 96 && i % 2 == 0) || u32::from(x).saturating_add(u32::from(w)) > u32::from(width)) { x = 0; y = y.saturating_add(1); }
        let out = (x, y, w, menu); x = x.saturating_add(w).saturating_add(3); out
    }).collect()
}

fn facet_chips(v: &Value, st: &State, width: u16, pal: &Palette) -> Vec<LineChip> {
    if option(v, st, "compact_facets") == true { return Vec::new(); }
    let counts = facet_counts(v, st, SUPPORTED);
    let sort = sort_label(v, st);
    let mut out: Vec<LineChip> = Vec::new();
    let (mut x, mut y) = (0u16, 0u16);
    let mut put = |text: String, style: Style, what: Option<(String, Option<String>)>, sort: bool, keep_with_next: bool, out: &mut Vec<LineChip>| {
        let w = icons::width(&text);
        if x > 0 && u32::from(x).saturating_add(u32::from(w)) > u32::from(width) && !keep_with_next { x = 0; y = y.saturating_add(1); }
        out.push((x, y, text, style, what, sort));
        x = x.saturating_add(w);
    };
    for c in &counts {
        put(format!("{}: ", c.label), pal.style(Some("muted")), None, false, false, &mut out);
        let mut chips = vec![(None, "All".to_string(), c.all)];
        chips.extend(c.values.iter().map(|(v, l, n)| (Some(v.clone()), l.clone(), *n)));
        for (n, (value, label, count)) in chips.into_iter().enumerate() {
            let on = value == c.chosen;
            let style = if on { pal.badge(Some("accent")) } else if count == 0 { pal.style(Some("dim")) } else { pal.style(None) };
            if n > 0 { put("·".into(), pal.style(Some("dim")), None, false, false, &mut out); }
            put(format!(" {label} {count} "), style, Some((c.key.clone(), value)), false, false, &mut out);
        }
        put("  ".into(), Style::new(), None, false, true, &mut out);
    }
    if let Some(label) = sort {
        put("Sort: ".into(), pal.style(Some("muted")), None, false, false, &mut out);
        put(format!(" {label} ▾ "), Style::new().fg(pal.control).bg(pal.surface), None, true, true, &mut out);
    }
    out
}

/// Lines a list spends above its rows on the facet/sort line, a column header and the rule below them.
fn chrome_lines(v: &Value, st: &State, width: u16, pal: &Palette) -> u16 {
    let facet = facet_chips(v, st, width, pal).last().map(|c| c.1.saturating_add(1).min(3)).unwrap_or(0);
    let header = declared(v, st, "columns").is_some_and(|c| c.iter().any(|x| x["label"].is_string())) as u16;
    facet.saturating_add(header).saturating_add((facet.saturating_add(header) > 0) as u16)
}

/// Draw the facet/sort line(s) from the top of `area` (at most three lines). Returns the lines used.
fn facet_line(buf: &mut Buffer, area: Rect, v: &Value, st: &State, pal: &Palette, hits: &mut Hits) -> u16 {
    let chips = facet_chips(v, st, area.width, pal);
    let mut used = 0;
    for (dx, dy, text, style, what, sort) in chips {
        if dy >= 3 || area.y + dy >= area.bottom() { break; }
        let x = area.x + dx;
        let text = truncate(&text, area.right().saturating_sub(x) as usize);
        buf.set_string(x, area.y + dy, &text, style);
        let r = Rect { x, y: area.y + dy, width: icons::width(&text), height: 1 };
        if let Some((key, value)) = what { hits.facets.push((r, key, value)); }
        if sort { hits.sort = Some(r); }
        used = used.max(dy.saturating_add(1));
    }
    used
}

/// Where columns start and how wide they are, for one pane (feature `columns`).
/// `note`: where a row's `description` starts (cells from the row's left), under the first shown `"fill"` column
/// (else the widest), so a table row's note reads as that row's, not as a stray line between rows.
struct ColumnLayout { start: u16, widths: Vec<usize>, aligns: Vec<bool>, header: Option<String>, actions: Option<(u16, u16)>, note: usize }

fn inline_actions(item: &Value) -> impl Iterator<Item = (usize, &str)> {
    item["actions"].as_array().into_iter().flatten().enumerate().filter_map(|(i, a)|
        a["text"].as_str().filter(|_| a["command"].is_string()).map(|text| (i, text)))
}

/// Overflow and ordinary right-click use the same complete menu, even if a producer omitted action fallbacks.
/// Keep published rows untouched; this is only the TUI's menu projection for table rows.
pub(super) fn table_action_menu(item: &Value) -> Option<Value> {
    if !item["columns"].is_array() { return None; }
    let mut menu = item["menu"].as_array().cloned().unwrap_or_default();
    let mut any = false;
    for (i, text) in inline_actions(item) {
        any = true;
        let action = &item["actions"][i];
        if menu.iter().any(|entry| entry["command"] == action["command"] && entry["args"] == action["args"]
            && entry["input"] == action["input"]) { continue; }
        let mut entry = action.clone();
        entry["label"] = Value::String(text.to_string());
        menu.push(entry);
    }
    any.then(|| { let mut row = item.clone(); row["menu"] = Value::Array(menu); row })
}

/// Cells before a row's text: indent, expander, checkbox and icon, as `draw_row` lays them out.
fn prefix_width(r: &Flat, icons: &Icons) -> u16 {
    if kind(&r.item)=="text" {return (r.depth*2) as u16+2*u16::from(r.has_children||inline_fold(&r.item));}
    if kind(&r.item)=="header" {return (r.depth*2) as u16;}
    let mut x = (r.depth * 2) as u16 + 2 * (r.has_children || r.depth > 0) as u16;
    if kind(&r.item) == "toggle" { x += 4; } else if r.depth == 0 && !r.has_children { x += 1; }
    if let Some(icon) = icons.resolve(&r.item["icon"]) { let icon: String = icon.chars().take(2).collect(); x += icons.cell(&icon).1 + 1; }
    x
}

/// Cells after a row's text that every row's columns leave room for: its right-aligned detail and first badge
/// (further badges, rarer, take room from that row's own cells).
fn suffix_width(item: &Value, action_header:bool) -> u16 {
    let detail = if action_header {0}else{item["detail"].as_str().map(|d| icons::width(d) + 1).unwrap_or(0)};
    let hinted = panel_hint::source(item).and_then(|(anchor,_)| match anchor { HintAnchor::Badge(index) => Some(index), _ => None });
    let badge_width = |badge: &Value| badge["text"].as_str().map(|text| icons::width(text).saturating_add(3).saturating_add(if badge["spinner"] == true { 2 } else { 0 })).unwrap_or(0);
    let status = item["badges"].as_array().into_iter().flatten().enumerate().filter(|(index,badge)| badge["priority"] == "status" || hinted == Some(*index))
        .fold(0u16,|width,(_,badge)|width.saturating_add(badge_width(badge)));
    let badge = if status > 0 { status } else { item["badges"].get(0).map(badge_width).unwrap_or(0) };
    let hint = panel_hint::source(item).map(|(anchor, _)| match anchor { HintAnchor::Row | HintAnchor::Badge(0) => 2, _ => 0 }).unwrap_or(0);
    detail.saturating_add(badge).saturating_add(1).saturating_add(hint)
}

fn action_columns(spec: &[Value], rows: &[Flat], available: usize, wanted: usize) -> (Vec<usize>, usize) {
    let baseline=column_widths(spec,rows,available);
    if wanted==0 {return (baseline,0);}
    let minimum=spec.iter().zip(&baseline).fold(0usize,|n,(c,&w)|n.saturating_add(if c["width"]=="fill" {w.min(c["min_width"].as_u64().unwrap_or(12).min(usize::MAX as u64) as usize)}else{w}))
        .saturating_add(baseline.iter().filter(|&&w|w>0).count().saturating_sub(1));
    let minima:Vec<_>=spec.iter().zip(&baseline).map(|(c,&w)|w.min(c["min_width"].as_u64().unwrap_or(if c["width"]=="fill"{12}else{0}).min(usize::MAX as u64) as usize)).collect();
    // First actions may buy room through declared priority drops, not by
    // squeezing retained columns below their minima. Include the action gap.
    let fits=|target:usize| {
        let Some(budget)=available.checked_sub(target.saturating_add(1)) else{return false;};
        let ws=column_widths(spec,rows,budget);
        let extent=ws.iter().fold(0usize,|n,&w|n.saturating_add(w)).saturating_add(ws.iter().filter(|&&w|w>0).count().saturating_sub(1));
        extent<=budget&&ws.iter().enumerate().all(|(i,&w)|w>=minima[i]||(w==0&&spec[i]["priority"].is_number()))
    };
    let mut first=std::collections::BTreeSet::new();let mut overflow=std::collections::BTreeSet::new();
    for row in rows {let actions:Vec<_>=inline_actions(&row.item).collect();if let Some((_,label))=actions.first() {
        first.insert(icons::width(label) as usize+2+if actions.len()>1{icons::width(&format!("+{}",actions.len()-1)) as usize+1}else{0});
        overflow.insert(icons::width(&format!("+{}",actions.len())) as usize);
    }}
    let preferred=|values:std::collections::BTreeSet<usize>|values.into_iter().rev().find(|target|fits(*target)).unwrap_or(0);
    let action_width=wanted.min(available.saturating_sub(minimum.saturating_add(1))).max(preferred(first)).max(preferred(overflow));
    (column_widths(spec,rows,available.saturating_sub(action_width).saturating_sub(usize::from(action_width>0))),action_width)
}

fn column_layout(spec: &[Value], rows: &[Flat], width: u16, icons: &Icons) -> ColumnLayout {
    let data: Vec<&Flat> = rows.iter().filter(|r| r.item["columns"].is_array()).collect();
    let start = data.iter().map(|r| prefix_width(r, icons)).max().unwrap_or(1);
    let wanted = data.iter().filter(|r| r.item["_narrow_actions"] != true).map(|r| inline_actions(&r.item).fold(0u16, |n, (_, text)|
        n.saturating_add(icons::width(text).saturating_add(3))).saturating_sub(1)).max().unwrap_or(0);
    let reserve = data.iter().map(|r| suffix_width(&r.item,wanted>0&&r.item["table_header"]==true)).max().unwrap_or(1);
    let mut owned: Vec<Flat> = data.iter().map(|r| (*r).clone()).collect();
    // Measure the marker as cell content, never as another column or action.
    for row in &mut owned {
        if let Some((HintAnchor::Column(i), _)) = panel_hint::source(&row.item) {
            row.item["columns"][i] = Value::String(format!("{} ?", cell_text(&row.item["columns"][i])));
        }
    }
    let available = width.saturating_sub(start.saturating_add(reserve)) as usize;
    let (widths,action_width)=action_columns(spec,&owned,available,wanted as usize);
    let action_start = (start as usize).saturating_add(widths.iter().sum::<usize>())
        .saturating_add(widths.iter().filter(|&&w| w > 0).count().saturating_sub(1)).saturating_add(1);
    let actions = (wanted > 0).then_some((action_start.min(u16::MAX as usize) as u16, action_width as u16));
    let aligns = spec.iter().map(|c| c["align"] == "right").collect::<Vec<_>>();
    let labelled = spec.iter().any(|c| c["label"].is_string());
    let header = labelled.then(|| join_cells(spec.iter().map(|c| cell_text(&c["label"])).collect(), &widths, &aligns));
    let fill = spec.iter().zip(&widths).position(|(c, &w)| c["width"] == "fill" && w > 0)
        .or_else(|| widths.iter().enumerate().max_by_key(|(i, w)| (**w, std::cmp::Reverse(*i))).map(|(i, _)| i)).unwrap_or(0);
    let note = start as usize + widths[..fill.min(widths.len())].iter().map(|&w| if w > 0 { w + 1 } else { 0 }).sum::<usize>();
    ColumnLayout { start, widths, aligns, header, actions, note }
}

/// A group's `child_table` lays out only its immediate children. Descendants and
/// neighbouring conversation rows keep their own layout; every row retains its id/hit index.
fn child_tables(rows: &[Flat], width: u16, icons: &Icons, st: &State) -> Option<Vec<Flat>> {
    if !rows.iter().any(|r| r.item["child_table"].is_object()) { return None; }
    let mut out = rows.to_vec();
    let mut by_parent = std::collections::HashMap::<usize, Vec<usize>>::new();
    for (i, row) in rows.iter().enumerate().filter(|(_, r)| r.item["columns"].is_array()) {
        if let Some(parent) = row.parent { by_parent.entry(parent).or_default().push(i); }
    }
    for (parent, group) in rows.iter().enumerate() {
        let table = &group.item["child_table"];
        let Some(spec) = table["columns"].as_array().filter(|s| !s.is_empty() && s.iter().all(Value::is_object)) else { continue };
        let width = table["max_width"].as_u64().filter(|w| *w > 0)
            .map(|w| w.min(u16::MAX as u64) as u16).unwrap_or(width).min(width);
        let Some(indices) = by_parent.get(&parent) else { continue };
        let children: Vec<Flat> = indices.iter().map(|&i| rows[i].clone()).collect();
        let layout = column_layout(spec, &children, width, icons);
        for &i in indices {
            let mut row = rows[i].clone();
            if row.item["table_header"] == true {
                let cells = row.item["columns"].as_array().unwrap().iter().map(cell_text).collect();
                let cells = sort_header_cells(cells, &layout.widths, active_column_sort(spec, st.child_column_sorts.get(&group.id).copied()));
                let (_, spans) = join_cell_spans(cells.clone(), &layout.widths, &layout.aligns);
                row.item["columns"] = Value::from(cells);
                let rects: Vec<Value> = spec.iter().zip(spans).enumerate().filter_map(|(col, (c, span))| {
                    if c["sortable"] != true { return None; }
                    let (offset, width) = span?;
                    Some(serde_json::json!([layout.start as usize + offset, width, col]))
                }).collect();
                row.item["_column_sort_hits"] = Value::Array(rects);
                row.item["_column_sort_group"] = Value::from(group.id.clone());
            }
            out[i] = layout.apply(&row, icons);
            out[i].item["_child_table_width"] = Value::from(width);
        }
    }
    Some(out)
}

/// Keep the direction visible even when a fixed-width label needs truncation.
fn sort_header_cells(mut cells: Vec<String>, widths: &[usize], by: Option<(usize, bool)>) -> Vec<String> {
    if let Some((i, desc)) = by {
        if let (Some(cell), Some(&width)) = (cells.get_mut(i), widths.get(i)) {
            let arrow = if desc { "▼" } else { "▲" };
            *cell = if width > 1 { format!("{} {arrow}", truncate(cell, width.saturating_sub(2))) } else { arrow.to_string() };
        }
    }
    cells
}

fn join_cells(cells: Vec<String>, widths: &[usize], aligns: &[bool]) -> String {
    join_cell_spans(cells, widths, aligns).0
}

/// The padded cells as one line, and where each column's text landed (display offset and width; `None` when
/// the column was dropped for width), so a cell's own style can be drawn over it (`column_styles`).
fn join_cell_spans(cells: Vec<String>, widths: &[usize], aligns: &[bool]) -> (String, Vec<Option<(usize, usize)>>) {
    let mut out = String::new();
    let mut at = 0usize;
    let mut spans = Vec::with_capacity(widths.len());
    for (i, w) in widths.iter().enumerate() {
        if *w == 0 { spans.push(None); continue; }  // dropped for width (`min_width`/`priority`)
        let cell = cells.get(i).map(String::as_str).unwrap_or("");
        let cut = truncate(cell, *w);
        let cw = icons::width(&cut) as usize;
        let pad = w.saturating_sub(cw);
        if !out.is_empty() { out.push(' '); at += 1; }
        if aligns.get(i) == Some(&true) {
            out.push_str(&" ".repeat(pad)); out.push_str(&cut); spans.push(Some((at + pad, cw)));
        } else {
            out.push_str(&cut); out.push_str(&" ".repeat(pad)); spans.push(Some((at, cw)));
        }
        at += pad + cw;
    }
    (out.trim_end().to_string(), spans)
}

impl ColumnLayout {
    /// A row with `columns` drawn as aligned cells: its text becomes the padded cells, starting at `start`.
    fn apply(&self, r: &Flat, icons: &Icons) -> Flat {
        let Some(cells) = r.item["columns"].as_array() else { return r.clone() };
        let mut cells: Vec<String> = cells.iter().map(cell_text).collect();
        let hint = panel_hint::target(r);
        let hint_column = hint.as_ref().and_then(|target| match target.anchor { HintAnchor::Column(i) => Some(i), _ => None });
        if let Some(i) = hint_column {
            let width = self.widths.get(i).copied().unwrap_or(0);
            if width < 2 {
                let mut out = r.clone();
                out.item = r.item.get("fallback").filter(|value| value.is_object()).cloned().unwrap_or_else(|| r.item.clone());
                if let Some(item) = out.item.as_object_mut() {
                    for field in ["columns", "column_hints"] { item.remove(field); }
                    item.insert("_hint_layout_fallback".into(), Value::Bool(true));
                }
                for field in ["_body_actions", "_narrow_actions"] {
                    if let Some(value) = r.item.get(field) { out.item[field] = value.clone(); }
                }
                out.body_bound = false;
                return out;
            }
            cells[i] = format!("{} ?", truncate(&cells[i], width.saturating_sub(2)));
        }
        let lead = self.start.saturating_sub(prefix_width(r, icons)) as usize;
        let (line, spans) = join_cell_spans(cells, &self.widths, &self.aligns);
        let mut out = r.clone();
        out.body_bound = false;
        out.item["text"] = Value::String(format!("{}{line}", " ".repeat(lead)));
        if let Some(i) = hint_column {
            if let Some((offset, cells)) = spans.get(i).copied().flatten() {
                out.item["_column_hint_x"] = Value::from(lead + offset + cells.saturating_sub(1));
            }
        }
        // Client-internal: a table row's note (`description`) is drawn under its first fill column (relay-146).
        if r.item["description"].is_string() { out.item["_description_x"] = Value::from(self.note); }
        // Client-internal padded column extent: after_text suffixes align even when the last cell is short.
        out.item["_column_extent"] = Value::from(lead + self.widths.iter().sum::<usize>()
            + self.widths.iter().filter(|&&w| w > 0).count().saturating_sub(1));
        if let Some((left, width)) = self.actions {
            out.item["_table_actions"] = serde_json::json!([left, width]);
            if r.item["table_header"]==true {if let Some(label)=r.item["detail"].as_str(){out.item["_table_action_header"]=Value::String(label.trim_end().to_string());out.item["detail"]=Value::Null;}}
        }
        // `column_styles` (parallel to `columns`): a semantic style per cell, drawn over the row's text; clients
        // without it draw the cells in the row's style.
        let styled: Vec<Value> = r.item["column_styles"].as_array().into_iter().flatten().zip(&spans)
            .filter_map(|(s, span)| Some(serde_json::json!([lead + span.as_ref()?.0, span.as_ref()?.1, s.as_str()?])))
            .collect();
        if !styled.is_empty() { out.item["_cell_styles"] = Value::Array(styled); }
        // Actions cover the cell (including padding), never its gap or a dropped column.
        let mut offset = lead;
        let mut actions = Vec::new();
        for (i, width) in self.widths.iter().copied().enumerate() {
            if width == 0 { continue; }
            let action = &r.item["column_actions"][i];
            if action.is_object() || action.as_array().is_some_and(|a| !a.is_empty()) {
                actions.push(serde_json::json!([offset, width, i]));
            }
            offset += width + 1;
        }
        if !actions.is_empty() { out.item["_cell_actions"] = Value::Array(actions); }
        out
    }
}

/// A composer row's state and whether it is being typed into (in a focused panel).
fn composer_of<'a>(st: &'a State, r: &Flat, focused: bool) -> Option<(&'a crate::ui_model::composer::Composer, bool)> {
    if kind(&r.item) != "composer" { return None; }
    st.composers.get(&r.id).map(|c| (c, focused && st.editing.as_deref() == Some(r.id.as_str())))
}

pub(super) fn composer_surface_height(item:&Value,composer:Option<&crate::ui_model::composer::Composer>,width:u16)->u16 {
    if item["_tui_tiny"]==true{return 2;}
    if item["_tui_compact"]==true{return compact_composer_height(item,composer,width);}
    let draft=composer.map(|c|c.editor.layout(width.saturating_sub(2) as usize).rows.len()).unwrap_or_else(||crate::ui_model::composer::layout(item["prefill"].as_str().unwrap_or(""),0,width.saturating_sub(2) as usize).rows.len());
    crate::ui_model::panel::composer_height_for(item,draft)+2
}
/// A logically unsafe composer has no editable/submit hit surface; its draft remains client state.
pub(super) fn pause_input(buf:&mut NativeBuffer,hits:&mut Hits,value:&Arc<Value>,state:&State,pal:&Palette,notice:&str) {
    let rows=rows(value,state);let mut paused=Vec::new();
    let surfaces=hits.surfaces.clone();let mut canvas=Buffer::borrowed(buf);
    for (rect,index,_) in surfaces {if let Some(row)=rows.get(index).filter(|r|kind(&r.item)=="composer") {
        paused.push(index);let visible=rect.intersection(canvas.area);canvas.set_style(visible,Style::new().bg(pal.surface));
        for y in visible.y..visible.bottom(){canvas.set_stringn(visible.x,y," ".repeat(visible.width as usize),visible.width as usize,Style::new().bg(pal.surface));}
        let mut item=row.item.clone();item["_tui_tiny"]=Value::Bool(true);
        let mut recovery=Hits::default();
        draw_compact_composer(&mut canvas,rect,&item,index,&mut recovery,pal,state.composers.get(&row.id).map(|c|(c,false)));
        // Recovery explains the measured refusal without changing any admission surface.
        if rect.height>1 {
            canvas.set_stringn(rect.x,rect.y," ".repeat(rect.width as usize),rect.width as usize,Style::new().bg(pal.surface));
            canvas.set_stringn(rect.x,rect.y,truncate(notice,rect.width as usize),rect.width as usize,pal.style(Some("warn")));
        }
        hits.zooms.retain(|zoom|!zoom.intersects(rect));
        hits.zooms.extend(recovery.zooms);
        hits.tiny_details.retain(|r|!r.intersects(rect));
        hits.tiny_details.extend(recovery.tiny_details);
        hits.text.lines.retain(|line|line.rect.intersection(rect).height==0);
    }}
    hits.rows.retain(|(_,i)|!paused.contains(i));hits.composers.retain(|(_,i,_)|!paused.contains(i));hits.chips.retain(|(_,i,_)|!paused.contains(i));hits.actions.retain(|(_,i,_)|!paused.contains(i));
    for (_,i,complete) in &mut hits.surfaces{if paused.contains(i){*complete=false;}}
    if let (Some((_,detail)),Some(child),Some(child_hits))=(selected_detail(value,state),state.detail.as_deref(),hits.detail.as_deref_mut()) {pause_input(&mut canvas,child_hits,&Arc::new(detail),child,pal,notice);}
}

fn compact_editor_width(width:u16)->u16 {width.saturating_sub(19).max(1)}
fn compact_composer_height(item:&Value,composer:Option<&crate::ui_model::composer::Composer>,width:u16)->u16 {
    if item["_tui_tiny"]==true{return 2;}
    let rows=composer.map(|c|c.editor.layout(compact_editor_width(width) as usize).rows.len()).unwrap_or(1);
    (rows.clamp(2,3) as u16)+u16::from(composer.is_some_and(|c|c.status().is_some()))
}
fn draw_compact_composer(buf:&mut Buffer,row:Rect,item:&Value,index:usize,hits:&mut Hits,pal:&Palette,comp:Option<(&crate::ui_model::composer::Composer,bool)>) {
    let fresh;let (c,editing)=match comp{Some(c)=>c,None=>{fresh=crate::ui_model::composer::Composer::new(item);(&fresh,false)}};
    if row.height==0{return;}
    if item["_tui_tiny"]==true {
        if row.height>1||item["_tui_title_recovery"]==true {buf.set_stringn(row.x,row.y,PANE_TOO_SMALL,row.width as usize,pal.style(Some("warn")));}
        if row.width>0&&item["_tui_title_recovery"]!=true {
            let control_y=row.y+u16::from(row.height>1);
            let zoom=Rect::new(row.x,control_y,row.width.min(6),1);
            let label=if row.width>=6{"[Zoom]"}else{"Zoom"};
            buf.set_stringn(zoom.x,zoom.y,label,zoom.width as usize,pal.style(Some("control")));
            hits.zooms.push(zoom);
            if row.width>=16 {
                let details=Rect::new(row.x+7,control_y,9,1);
                buf.set_stringn(details.x,details.y,"[Details]",9,pal.style(Some("control")));
                hits.tiny_details.push(details);
            }
        }
        let mut preview=2;
        if let Some(status)=c.status(){if row.height>preview{buf.set_stringn(row.x,row.y+preview,status,row.width as usize,pal.style(Some("warn")));preview+=1;}}
        if row.height>preview&&!c.editor.text.is_empty(){buf.set_stringn(row.x,row.y+preview,format!("Read-only draft: {}",c.editor.string().replace('\n'," ")),row.width as usize,pal.style(Some("dim")));}
        return;
    }
    let mut editor=row;
    if let Some(status)=c.status(){buf.set_stringn(row.x,row.y,status,row.width as usize,pal.style(Some("warn")));editor.y+=1;editor.height=editor.height.saturating_sub(1);}
    if editor.height==0{return;}
    buf.set_style(editor,Style::new().bg(pal.surface));
    buf.set_stringn(editor.x,editor.y,"> ",editor.width as usize,pal.style(Some("dim")).bg(pal.surface));
    let width=compact_editor_width(row.width).min(editor.width.saturating_sub(2));
    if width==0{return;}
    let draft=Rect{x:editor.x+2,width,..editor};
    let layout=c.editor.layout(width as usize);let first=layout.first_visible(editor.height as usize);
    let empty=c.editor.text.is_empty();
    for dy in 0..editor.height {
        let y=editor.y+dy;
        let text=if empty&&dy==0{item["placeholder"].as_str().unwrap_or("Message")}else{layout.rows.get(first+dy as usize).map(|l|l.text.as_str()).unwrap_or("")};
        buf.set_stringn(draft.x,y,text,width as usize,Style::new().fg(if empty{pal.dim}else{pal.text}).bg(pal.surface));
        if let Some(line)=layout.rows.get(first+dy as usize){hits.text.capture(buf,Rect::new(draft.x,y,width,1),if dy==0||line.hard_break{"\n"}else{""});}
    }
    let newline=if item["submit"]=="C-Enter"{"Enter new line"}else if super::keys::shift_enter_reported(){"Shift-Enter line"}else{"Alt-Enter line"};
    let action=crate::ui_model::composer::send_label(item).to_lowercase();
    let send=if !editing{"Enter to edit".to_string()}else if item["submit"]=="C-Enter"{format!("Ctrl-Enter {action}")}else{format!("Enter {action}")};
    let hx=draft.x+width+1;
    if hx<editor.right(){buf.set_stringn(hx,editor.y,send,editor.right().saturating_sub(hx) as usize,pal.style(Some("dim")));if editing&&editor.height>1{buf.set_stringn(hx,editor.y+1,newline,editor.right().saturating_sub(hx) as usize,pal.style(Some("dim")));}}
    hits.rows.push((editor,index));hits.composers.push((draft,index,first));
    if editing&&!c.read_only(){let (cy,cx)=layout.cursor;if cy>=first&&cy<first+editor.height as usize{let x=draft.x+(cx as u16).min(width.saturating_sub(1));let y=editor.y+(cy-first) as u16;if let Some(cell)=buf.cell_mut((x,y)){cell.modifier.insert(Modifier::REVERSED);}}}
}

/// A composer: full-width rules around its growing draft, then a dim controls line.
/// Rules use accent only while editing; key hints also appear only while editing.
#[allow(clippy::too_many_arguments)]
fn draw_composer(buf: &mut Buffer, row: Rect, item: &Value, selected: bool, chip: usize, i: usize, hits: &mut Hits, pal: &Palette, icons: &Icons, comp: Option<(&crate::ui_model::composer::Composer, bool)>) {
    use crate::ui_model::composer;
    let fresh;
    let (c, editing) = match comp { Some(c) => c, None => { fresh = composer::Composer::new(item); (&fresh, false) } };
    let item = c.sending.as_ref().unwrap_or(item);
    let editing = editing && !c.read_only();
    if row.width < 2 || row.height == 0 { return; }
    // In a clipped/tiny area prefer one draft line to controls, but never draw
    // beyond the supplied rectangle. Normally: top + draft + bottom + controls.
    let text_rows = row.height.saturating_sub(3).max(1).min(row.height.saturating_sub(1));
    let text_y = row.y + 1;
    let rule = Style::new().fg(if editing { pal.accent } else { pal.border });
    buf.set_string(row.x, row.y, "─".repeat(row.width as usize), rule);
    let bottom_y = text_y + text_rows;
    if bottom_y < row.bottom() { buf.set_string(row.x, bottom_y, "─".repeat(row.width as usize), rule); }
    use unicode_segmentation::UnicodeSegmentation;
    use unicode_width::UnicodeWidthStr;
    let layout = c.editor.layout(row.width.saturating_sub(2) as usize);
    let (cl, cc) = layout.cursor;
    let first = layout.first_visible(text_rows as usize);
    let empty = c.editor.text.is_empty();
    for dy in 0..text_rows {
        let y = text_y + dy;
        if empty && dy == 0 {
            buf.set_string(row.x + 1, y, truncate(item["placeholder"].as_str().unwrap_or("Message"), row.width.saturating_sub(2) as usize), pal.style(Some("dim")));
        } else if let Some(line) = layout.rows.get(first + dy as usize) {
            buf.set_stringn(row.x + 1, y, &line.text, row.width.saturating_sub(1) as usize, Style::new().fg(pal.text));
        }
        // Capture before painting the cursor: neither its blank cell nor rules/controls are draft text.
        if let Some(line) = layout.rows.get(first + dy as usize) {
            let rect = Rect::new(row.x + 1, y, row.width.saturating_sub(2), 1);
            hits.text.capture(buf, rect, if dy == 0 || line.hard_break { "\n" } else { "" });
            // Ordinary panel copy trims padding; draft whitespace is meaningful, including soft-break spaces.
            if !empty { if let Some(captured) = hits.text.lines.iter_mut().find(|l| l.rect == rect) {
                let trailing = line.text.chars().rev().take_while(|c| *c == ' ').count();
                let end = UnicodeWidthStr::width(line.text.as_str());
                for col in end.saturating_sub(trailing)..end {
                    captured.cells.push((rect.x + col as u16, " ".into()));
                }
            } }
        }
        if editing && first + dy as usize == cl {
            let x = row.x + 1 + (cc as u16).min(row.width.saturating_sub(2));
            // On an empty draft the cursor sits on the placeholder's first letter, which stays readable.
            let mut used = 0;
            let under = if empty { item["placeholder"].as_str().unwrap_or("Message").graphemes(true).next() }
                else { layout.rows[cl].text.graphemes(true).find(|g| {
                    let at = used; used += UnicodeWidthStr::width(*g); at == cc
                }) };
            let under = under.unwrap_or(" ");
            buf.set_stringn(x, y, under, row.right().saturating_sub(x) as usize, Style::new().add_modifier(Modifier::REVERSED));
        }
    }
    if text_rows > 0 {
        hits.rows.push((Rect { y: text_y, height: text_rows, ..row }, i));
        hits.composers.push((Rect::new(row.x + 1, text_y, row.width.saturating_sub(2).max(1), text_rows), i, first));
    }
    // Control line: each control's choices, then Send; the hint fills what is left.
    let y = bottom_y + 1;
    if y >= row.bottom() { return; }
    let mut x = row.x + 1;
    if let Some(status) = c.status() {
        let w = icons::width(status).min(row.right().saturating_sub(x));
        buf.set_string(x, y, truncate(status, w as usize), pal.style(Some("dim")));
        x = x.saturating_add(w + 1);
    }
    let controls = composer::controls(item);
    let mut b = 0usize;
    let mut button = |label: String, x: &mut u16, buf: &mut Buffer, hits: &mut Hits| {
        let on = selected && !editing && chip == b + 1;
        let style = pal.style(Some("dim"));
        let style = if on { style.add_modifier(Modifier::REVERSED | Modifier::BOLD) } else { style };
        let w = icons::width(&label).min(row.right().saturating_sub(*x));
        if w > 0 { buf.set_string(*x, y, truncate(&label, w as usize), style); hits.chips.push((Rect { x: *x, y, width: w, height: 1 }, i, b + 1)); }
        *x = x.saturating_add(w + 1);
        b += 1;
    };
    for ctl in &controls {
        let arg = ctl["arg"].as_str().unwrap_or("");
        let value = c.values.get(arg).cloned().unwrap_or(Value::Null);
        if ctl["type"] == "button" {
            // A command button (feature `composer_buttons`): its icon (from the icon set) and text.
            let label = icons.label(&ctl["icon"], ctl["text"].as_str().unwrap_or(""));
            button(if label.is_empty() { "?".into() } else { label }, &mut x, buf, hits);
        } else if ctl["type"] == "chips" {
            if let Some(label) = ctl["text"].as_str().filter(|_| x < row.right()) {
                let l = format!("{label}:");
                buf.set_string(x, y, truncate(&l, row.right().saturating_sub(x) as usize), pal.style(Some("dim")));
                x = x.saturating_add(icons::width(&l) + 1);
            }
            for chipv in ctl["chips"].as_array().into_iter().flatten() {
                let on = chipv["value"] == value;
                let label = format!("[{}{}]", if on { "● " } else { "" }, chipv["text"].as_str().unwrap_or(""));
                button(label, &mut x, buf, hits);
            }
        } else {
            let shown = ctl["options"].as_array().and_then(|o| o.iter().find(|x| x["value"] == value)).and_then(|x| x["label"].as_str()).map(String::from).or_else(|| value.as_str().map(String::from)).unwrap_or_default();
            button(format!("{}: {shown} ▾", ctl["text"].as_str().unwrap_or(arg)), &mut x, buf, hits);
        }
    }
    if item["send_button"] != false {
        button(format!("[{}]", composer::send_label(item)), &mut x, buf, hits);
    }
    // The new-line key that works here: Shift-Enter when the terminal reports it (keyboard enhancement), else Alt-Enter
    // (Ctrl-J works everywhere).
    let shift = super::keys::shift_enter_reported();
    let action = composer::send_label(item).to_lowercase();
    let send = match (item["submit"] == "C-Enter", shift) {
        (true, _) => format!("Ctrl-Enter {action} · Enter new line"),
        (false, true) => format!("Enter {action} · Shift-Enter new line"),
        (false, false) => format!("Enter {action} · Alt-Enter new line"),
    };
    let short = format!("{} {action}", if item["submit"] == "C-Enter" { "Ctrl-Enter" } else { "Enter" });
    let hint = if x.saturating_add(icons::width(&send)) < row.right() { &send } else { &short };
    let hw = icons::width(hint);
    if editing && c.status().is_none() && x.saturating_add(hw) < row.right() { buf.set_string(row.right() - hw, y, hint, pal.style(Some("dim"))); }
}

/// Shared markdown tags contain only semantic roles and attributes. Keep text/message/fold rendering identical.
fn markdown_style(base: Style, tag: &str, pal: &Palette) -> Style {
    if let Some((role, bold, dim)) = crate::ui_model::transcript::style(tag) {
        let mut style = base.patch(pal.style(Some(role)));
        if bold { style = style.add_modifier(Modifier::BOLD); }
        if dim { style = style.add_modifier(Modifier::DIM); }
        return style;
    }
    let style = match tag {
        "h" | "hi" => base.patch(pal.style(Some("heading"))).add_modifier(Modifier::BOLD),
        "b" | "bi" => base.add_modifier(Modifier::BOLD),
        "dim" | "di" | "db" | "dbi" => base.patch(pal.style(Some("dim"))),
        "c" | "ci" | "cb" | "cbi" | "pre" => base.patch(pal.style(Some("muted"))),
        "link" | "linki" | "linkb" | "linkbi" => base.patch(pal.style(Some("link"))),
        "border" => base.patch(pal.border(false)),
        _ => base,
    };
    let style = if matches!(tag, "i" | "hi" | "bi" | "di" | "dbi" | "ci" | "cbi" | "linki" | "linkbi") { style.add_modifier(Modifier::ITALIC) } else { style };
    if matches!(tag, "db" | "dbi" | "cb" | "cbi" | "linkb" | "linkbi") { style.add_modifier(Modifier::BOLD) } else { style }
}

/// A text row with `fold`, or a `message` block: a heavy frame (accent) with the title, the body (markdown or
/// wrapped), and the fold line, which toggles on a click.
#[allow(clippy::too_many_arguments)]
fn draw_block(buf: &mut Buffer, row: Rect, r: &Flat, selected: bool, i: usize, skip: u16, hits: &mut Hits, pal: &Palette, open: bool) {
    let item = &r.item;
    let indent = (r.depth * 2) as u16;
    let message = kind(item) == "message";
    // Card fill and padding remain declared data; messages use only a left bar inside them.
    let (card, framed) = message_look(item, SUPPORTED);
    let pad = if card { 1 } else { 0 };
    let marker = text_layout(r, row.width).marker;
    let x0 = row.x + indent + pad + marker;
    let w = row.width.saturating_sub(indent + 2 * pad + marker);
    let right = x0 + w;
    let frame = if item["style"].is_string() { text_style(item, pal) } else { pal.style(Some("heading")) };
    let bar = if message && item.get("sender").is_some_and(|sender|
        !sender.is_object() || sender["verification"].as_str() != Some("matched")) {
        pal.style(Some("dim"))
    } else { frame };
    let base = if message || item["format"] == "markdown" { Style::new().fg(pal.text) } else if item["style"].is_string() { text_style(item, pal) } else { pal.style(Some("muted")) };
    if selectable(item) { hits.rows.push((row, i)); }
    let hint = panel_hint::target(r).filter(|target| target.anchor == HintAnchor::Row);
    let body_width = row.width.saturating_sub(indent + if message { 2 } else { 0 } + 2 * pad + marker).saturating_sub(if hint.is_some() { 2 } else { 0 }).max(1);
    let total = body_len(r, block_width(r, row.width));
    let shown = match (fold(item), open) { (Some(n), false) => n.min(total), _ => total };
    let joins = if item["format"] != "markdown" && (message || item["wrap"] == true) {
        Some(r.body.joins(item, body_width))
    } else { None };
    let body_start = usize::from(card) + usize::from(message);
    for (dy, (line, part)) in block_lines_window(r, row.width, open, skip as usize, row.height as usize).into_iter().enumerate() {
        let y = row.y + dy as u16;
        let mut x = x0;
        if card { buf.set_style(Rect { x: row.x + indent, y, width: row.width.saturating_sub(indent), height: 1 }, Style::new().bg(pal.card)); }
        let pre = |s: &str, x: &mut u16, buf: &mut Buffer| { buf.set_string(*x, y, s, bar); *x = x.saturating_add(icons::width(s)); };
        match part {
            "pad" => continue,
            "title" => {
                pre("┃ ", &mut x, buf);
                let title = line.first().map(|s| s.0.as_str()).unwrap_or("");
                let own = if framed { frame } else if item["style"].is_string() { text_style(item, pal) } else { Style::new().fg(pal.text) };
                let style = if selected { pal.selected() } else { own.add_modifier(Modifier::BOLD) };
                let title_x = x.min(right);
                let room = right.saturating_sub(title_x);
                buf.set_string(title_x, y, truncate(title, room as usize), style);
                if item["spinner"] == true { hits.record_spinner(buf, row, title_x, y); }
                hits.text.capture(buf, Rect::new(title_x, y, room, 1), "\n");
                continue;
            }
            "side" => pre("┃ ", &mut x, buf),
            "fold" => {
                if message { pre("┃ ", &mut x, buf); }
                let label = line.first().map(|s| s.0.as_str()).unwrap_or("");
                let style = pal.style(Some("control"));
                let style = if selected && !message { style.patch(pal.selected()) } else { style };
                buf.set_string(x, y, truncate(label, right.saturating_sub(x) as usize), style);
                hits.expanders.push((Rect { x, y, width: icons::width(label).min(right.saturating_sub(x)), height: 1 }, i));
                continue;
            }
            _ => {}
        }
        let text_x = x;
        for (t, st) in line {
            let style = markdown_style(base, st, pal);
            let style = if selected && !message { style.patch(pal.selected()) } else { style };
            let room = right.saturating_sub(x) as usize;
            if room == 0 { break; }
            buf.set_string(x, y, truncate(&t, room), style);
            x = x.saturating_add(icons::width(&t));
        }
        let body_line = (skip as usize + dy).saturating_sub(body_start);
        if body_line + 1 == shown {
            if let Some(target) = hint.as_ref() { paint_hint_mark(buf, row, x.saturating_add(1), y, target.clone(), hits, pal); }
        }
        if !message && item["spinner"] == true && skip as usize + dy == body_start {
            hits.record_spinner(buf, row, text_x, y);
        }
        hits.text.capture(buf, Rect::new(text_x, y, right.saturating_sub(text_x), 1), joins.as_ref().and_then(|joins| joins.get(body_line)).copied().unwrap_or("\n"));
    }
}

#[allow(clippy::too_many_arguments)]
fn draw_row(buf: &mut Buffer, row: Rect, r: &Flat, selected: bool, chip: usize, i: usize, skip:u16, hits: &mut Hits, pal: &Palette, icons: &Icons, comp: Option<(&crate::ui_model::composer::Composer, bool)>, open: bool) {
    let gutter = current_gutter(&r.item).min(row.width);
    let content = Rect::new(row.x + gutter, row.y, row.width - gutter, row.height);
    let target = panel_hint::target(r);
    let base_height = row_base_lines(r, comp.map(|(c, _)| c), open, row.width, icons);
    let action_height = body_actions::height(&r.item,content.width,icons);
    let content_height = base_height.saturating_add(action_height);
    let shown = target.as_ref().is_some_and(|target| hits.hint_open.as_ref() == Some(target));
    let body_take = base_height.saturating_sub(skip).min(content.height);
    if !shown && action_height == 0 {
        draw_row_content(buf, content, r, selected, chip, i, skip, hits, pal, icons, comp, open);
    } else if body_take > 0 {
        draw_row_content(buf, Rect { height: body_take, ..content }, r, selected, chip, i, skip, hits, pal, icons, comp, open);
    }
    body_actions::paint(buf,content,&r.item,base_height,skip,hits,pal,icons);
    if shown && skip <= content_height && content_height.saturating_sub(skip) < content.height {
        let y = content.y + content_height.saturating_sub(skip);
        let x = content.x.saturating_add(2).min(content.right());
        buf.set_string(x, y, truncate(&target.as_ref().unwrap().text, content.right().saturating_sub(x) as usize), pal.style(Some("dim")));
    }
    if gutter > 0 && row.height > 0 {
        if selected { buf.set_style(Rect::new(row.x, row.y, gutter, row.height), pal.selected()); }
        if skip == 0 {
            let x = row.x + ((r.depth * 2).min(row.width.saturating_sub(gutter) as usize) as u16);
            let style = if selected { pal.selected() } else { Style::new() }.patch(pal.style(Some("accent")));
            buf.set_string(x, row.y, truncate(if r.item["current"] == true { "* " } else { "  " }, gutter as usize), style);
        }
        // The marker is part of the row, not a separate action or an unclickable strip.
        for (rect, index) in &mut hits.rows {
            if *index == i && rect.x == content.x { rect.x = row.x; rect.width = rect.width.saturating_add(gutter); }
        }
    }
}

fn necessary_context(item: &Value) -> bool {
    item["essential"] == true || matches!(item["style"].as_str(), Some("warn" | "error")) || kind(item) == "composer"
}

#[allow(clippy::too_many_arguments)]
fn draw_transcript(buf: &mut Buffer, row: Rect, r: &Flat, selected: bool, i: usize, skip: u16, hits: &mut Hits, pal: &Palette) {
    let layout = text_layout(r, row.width);
    let x0 = row.x + layout.indent;
    let base = if selected { pal.selected() } else { Style::new().fg(pal.text) };
    buf.set_style(row, base);
    hits.rows.push((row, i));
    let lines = body_lines(r, layout.width);
    let joins = r.body.joins(&r.item, layout.width);
    // Paint uses prepared raw rows; the command path uses rows()' client projection. Generate the
    // same small action list here, without cloning the transcript body or trusting producer actions.
    let client_actions = serde_json::json!({"actions": crate::ui_model::transcript::actions(&r.item)});
    if skip == 0 && row.height > 0 {
        let mut x = x0;
        for (ai, label) in inline_actions(&client_actions) {
            let label = format!("[{label}]");
            let width = icons::width(&label);
            if x.saturating_add(width) > row.right() {
                let room = row.right().saturating_sub(x);
                if room > 0 {
                    buf.set_string(x, row.y, truncate("[Copy…]", room as usize), base.patch(pal.style(Some("control"))));
                    hits.action_overflows.push((Rect::new(x, row.y, room, 1), i));
                }
                break;
            }
            buf.set_string(x, row.y, &label, base.patch(pal.style(Some("control"))));
            hits.actions.push((Rect::new(x, row.y, width, 1), i, ai));
            x = x.saturating_add(width).saturating_add(1);
        }
    }
    if skip == 0 {
        if let Some(target) = panel_hint::target(r).filter(|target| target.anchor == HintAnchor::Row) {
            let end = inline_actions(&client_actions).fold(x0, |x, (_, label)| x.saturating_add(icons::width(label)).saturating_add(3));
            if end < row.right() { paint_hint_mark(buf, row, end, row.y, target, hits, pal); }
        }
    }
    let body_skip = usize::from(skip).saturating_sub(1);
    let start = usize::from(skip == 0);
    for (dy, line) in lines.iter().enumerate().skip(body_skip).take(usize::from(row.height).saturating_sub(start)) {
        let y = row.y + (dy - body_skip + start) as u16;
        let mut x = x0;
        for (text, tag) in line {
            let room = row.right().saturating_sub(x) as usize;
            if room == 0 { break; }
            buf.set_string(x, y, truncate(text, room), markdown_style(base, tag, pal));
            x = x.saturating_add(icons::width(text));
        }
        hits.text.capture(buf, Rect::new(x0, y, layout.width, 1), joins.get(dy).copied().unwrap_or("\n"));
    }
}

#[allow(clippy::too_many_arguments)]
fn draw_row_content(buf: &mut Buffer, row: Rect, r: &Flat, selected: bool, chip: usize, i: usize, skip:u16, hits: &mut Hits, pal: &Palette, icons: &Icons, comp: Option<(&crate::ui_model::composer::Composer, bool)>, open: bool) {
    hits.row_ids.insert(i,r.id.clone());
    let animated = crate::ui_model::spinner::requested(&r.item);
    let painted;
    let r = if animated {
        painted = Flat { item: crate::ui_model::spinner::labels(&r.item, hits.spinner_frame).into_owned(), ..r.clone() };
        &painted
    } else { r };
    let text = text_layout(r, row.width);
    if necessary_context(&r.item) {
        let expected=if crate::ui_model::transcript::input(&r.item).is_some(){body_len(r,text.width).saturating_add(1).min(u16::MAX as usize) as u16}else if kind(&r.item)=="composer" {composer_surface_height(&r.item,comp.map(|(c,_)|c),row.width)}else if kind(&r.item)=="message"||fold(&r.item).is_some(){block_height(r,row.width,open)}else{lines(&r.item,row.width,icons)};
        let complete = skip == 0 && row.height >= expected && r.item["_tui_tiny"] != true;
        hits.surfaces.push((Rect{height:expected,..row}, i, complete));
        if !complete { hits.context_omissions.entry(r.id.clone()).or_insert(ContextOmission::TooSmall); }
    }
    if crate::ui_model::transcript::input(&r.item).is_some() {
        draw_transcript(buf, row, r, selected, i, skip, hits, pal);
        return;
    }
    // Multi-line text selection is a full-width card, including blank lines, indent and marker columns.
    // Paint first, then patch each text span so markdown styles cannot punch holes in the fill.
    // Eligibility uses the whole laid-out body, before folding or viewport clipping.
    // Genuinely one-line bodies keep their original span-only selection.
    if selected && kind(&r.item) == "text" && (r.item["format"] == "markdown" || r.item["wrap"] == true) && body_lines(r, text.width).len() > 1 { buf.set_style(row, pal.selected()); }
    draw_row_inner(buf, row, r, selected, chip, i, skip, hits, pal, icons, comp, open);
    if disclosable(r) && hits.rows.last().is_none_or(|(_, index)| *index != i) { hits.rows.push((row, i)); }
    let item = &r.item;
    let kind = kind(item);
    if skip == 0 {
        if let Some(target) = panel_hint::target(r).filter(|target| matches!(target.anchor, HintAnchor::Column(_))) {
            if let Some(offset) = item["_column_hint_x"].as_u64() {
                let at = row.x.saturating_add(prefix_width(r, icons)).saturating_add(offset.min(u16::MAX as u64) as u16).saturating_add(if item["spinner"] == true { 2 } else { 0 });
                let width = item["_child_table_width"].as_u64().map(|w| w.min(u64::from(row.width)) as u16).unwrap_or(row.width);
                paint_hint_mark(buf, Rect { width, ..row }, at, row.y, target, hits, pal);
            }
        }
    }
    if text.marker > 0 && skip == 0 && row.height > 0 {
        let x = row.x + text.indent;
        let style = pal.style(Some("control"));
        let style = if selected { style.patch(pal.selected()) } else { style };
        let expanded = if inline_fold(item) { open } else { r.expanded };
        buf.set_string(x, row.y, if expanded { "▾" } else { " " }, style);
        if text.marker > 1 { buf.set_string(x + 1, row.y, " ", style); }
        hits.expanders.push((Rect::new(x, row.y, text.marker, 1), i));
    }
    if item["spinner"] == true && skip == 0 && fold(item).is_none() && kind != "message" {
        let offset = match kind {
            "text" => Some(text.indent + text.marker),
            "header" => Some(text.indent),
            "select" => Some(text.indent + 1),
            "chips" | "composer" | "separator" => None,
            _ => Some(prefix_width(r, icons)),
        };
        if let Some(offset) = offset { hits.record_spinner(buf, row, row.x.saturating_add(offset), row.y); }
    }
    if kind == "message" || fold(item).is_some() || kind == "separator" || kind == "composer" {
        hits.text.identify(row, &r.id, skip);
        return;
    }
    let joins = if kind == "text" && item["wrap"] == true && item["format"] != "markdown" {
        Some(r.body.joins(item, text.width))
    } else { None };
    let drawn = if kind == "text" && (item["format"] == "markdown" || item["wrap"] == true) {
        body_lines(r, text.width).len().min(u16::MAX as usize) as u16
    } else { lines(item, if kind == "chips" { chip_content(r, row.width).1 } else { row.width }, icons) };
    for dy in 0..row.height.min(drawn.saturating_sub(skip)) {
        let prefix = if kind == "chips" { chip_content(r, row.width).0.saturating_add(1).min(row.width) } else if kind == "text" { text.indent + text.marker } else if kind == "header" { text.indent } else if dy + skip > 0 { 0 } else { prefix_width(r, icons) };
        let x = row.x.saturating_add(prefix).min(row.right());
        let right = hits.actions.iter().map(|(r, _, _)| r).chain(hits.action_overflows.iter().map(|(r, _)| r))
            .filter(|r| r.y == row.y + dy).map(|r| r.x.saturating_sub(1)).min().unwrap_or(row.right());
        let rect = Rect::new(x, row.y + dy, right.saturating_sub(x), 1);
        hits.text.capture(buf, rect, joins.as_ref().and_then(|joins| joins.get((dy + skip) as usize)).copied().unwrap_or("\n"));
    }
    hits.text.identify(row, &r.id, skip);
}

#[allow(clippy::too_many_arguments)]
/// A row's `description` line, dim. In a table it starts under the first fill column with `↳ `, so it reads as that
/// row's note rather than stray text between rows (relay-146); elsewhere it starts at `x`.
fn draw_description(buf: &mut Buffer, row: Rect, item: &Value, y: u16, x: u16, pal: &Palette) {
    let Some(text) = item["description"].as_str() else { return };
    // Too little room under the column (a very narrow pane): keep the note readable from the row's own start.
    let under = item["_description_x"].as_u64().map(|at| row.x.saturating_add(at.min(u16::MAX as u64) as u16))
        .filter(|&at| row.right().saturating_sub(at) >= 12);
    let (x, text) = match under { Some(at) => (at, format!("↳ {text}")), None => (x, text.to_string()) };
    let room = row.right().saturating_sub(x) as usize;
    if room > 0 { buf.set_string(x, y, truncate(&text, room), pal.style(Some("dim"))); }
}

fn draw_row_inner(buf: &mut Buffer, row: Rect, r: &Flat, selected: bool, chip: usize, i: usize, skip:u16, hits: &mut Hits, pal: &Palette, icons: &Icons, comp: Option<(&crate::ui_model::composer::Composer, bool)>, open: bool) {
    if kind(&r.item) == "composer" {
        if r.item["_tui_compact"]==true{return draw_compact_composer(buf,row,&r.item,i,hits,pal,comp);}
        return draw_composer(buf, row, &r.item, selected, chip, i, hits, pal, icons, comp);
    }
    if kind(&r.item) == "message" || fold(&r.item).is_some() { return draw_block(buf, row, r, selected, i, skip, hits, pal, open); }
    let item = &r.item;
    // Client-internal annotation produced by child_tables; not a published panel field.
    let row = Rect { width: item["_child_table_width"].as_u64().map(|w| (w.min(u16::MAX as u64) as u16).min(row.width)).unwrap_or(row.width), ..row };
    let w = row.width as usize;
    let y = row.y;
    if skip == 0 {
        if let Some(group) = item["_column_sort_group"].as_str() {
            for cell in item["_column_sort_hits"].as_array().into_iter().flatten() {
                let x = row.x.saturating_add(cell[0].as_u64().unwrap_or(0).min(u16::MAX as u64) as u16);
                let width = (cell[1].as_u64().unwrap_or(0).min(u16::MAX as u64) as u16).min(row.right().saturating_sub(x));
                if width > 0 { hits.column_sorts.push((Rect::new(x, y, width, 1), Some(group.to_string()), cell[2].as_u64().unwrap_or(0) as usize)); }
            }
        }
    }
    let text = item["text"].as_str().unwrap_or("");
    let indent = (r.depth * 2) as u16;
    if skip>0 && !matches!(kind(item),"text"|"chips") {
        if item["description"].is_string(){draw_description(buf,row,item,y,row.x,pal);hits.rows.push((row,i));}return;
    }
    match kind(item) {
        "chips" => {
            let chips = item["chips"].as_array().cloned().unwrap_or_default();
            let (indent, width) = chip_content(r, row.width);
            if skip == 0 && chip_lead(item, width, icons) > 0 {
                paint_hint_label(buf, row, row.x + indent, y, text, chip_lead(item, width, icons).saturating_sub(1), text_style(item, pal), r, hits, pal);
            }
            for (ci, ((dx, dy, cw, short), c)) in chip_layout(item, width, icons).into_iter().zip(chips.iter()).enumerate() {
                if dy<skip {continue;}
                let dy=dy-skip;
                if dy >= row.height {break;}
                let style = match c["checked"].as_bool() {
                    Some(true) => pal.badge(Some("accent")),
                    Some(false) => Style::new().bg(pal.badge).fg(pal.muted),
                    None => Style::new().fg(pal.control).bg(pal.surface),
                };
                let style = if let Some(n) = c["style"].as_str() { style.patch(pal.style(Some(n))) } else { style };
                let style = if c["disabled"]==true {style.patch(pal.style(Some("dim")))}else if selected && ci == chip { style.add_modifier(Modifier::REVERSED | Modifier::BOLD) } else { style };
                let rect = Rect { x: row.x + indent + dx, y: y + dy, width: cw, height: 1 };
                buf.set_string(rect.x, rect.y, truncate(&chip_label(c, icons, short), cw as usize), style);
                hits.chips.push((rect, i, ci));
            }
            hits.rows.push((row, i));
        }
        "select" => {
            let base = if selected { pal.selected() } else { Style::new() };
            // The row's own colours, with the selection's on top when the theme sets them.
            let ink = |s: Style| base.patch(s).patch(base);
            buf.set_string(row.x, y, " ".repeat(w), base);
            let value = item["value"].clone();
            let shown = item["options"]
                .as_array()
                .and_then(|o| o.iter().find(|x| x["value"] == value))
                .and_then(|x| x["label"].as_str())
                .map(String::from)
                .or_else(|| value.as_str().map(String::from))
                .unwrap_or_default();
            let label = format!(" {text}: ");
            buf.set_string(row.x + indent, y, &label, ink(pal.style(Some("muted"))));
            let vx = row.x + indent + icons::width(&label);
            buf.set_string(vx, y, truncate(&format!("{shown} ▾"), w.saturating_sub((vx - row.x) as usize)), ink(pal.style(Some("control"))));
            hits.rows.push((row, i));
        }
        "separator" => buf.set_string(row.x, y, "─".repeat(w), pal.border(false)),
        "header" if !item["_table_action_header"].is_string() => paint_hint_label(buf, row, row.x + indent, y, text, row.width.saturating_sub(indent), pal.style(Some("heading")).add_modifier(Modifier::BOLD), r, hits, pal),
        "text" if item["format"]=="markdown" && !item["_child_table_width"].is_number() => {
            // Formatted text (feature markdown): the shared layout, styled through the palette.
            let base=if selected {pal.selected()}else if item["style"].is_string(){text_style(item,pal)}else{Style::new().fg(pal.text)};
            if selectable(item) || passive_text(item) { hits.rows.push((row, i)); }
            let layout = text_layout(r, row.width);
            let lines=body_lines(r,layout.width);
            for (dy,line) in lines.iter().skip(skip as usize).take(row.height as usize).enumerate(){
                let mut x=row.x+layout.indent+layout.marker;
                for (t,st) in line {
                    let style=markdown_style(base, st, pal);
                    let style=if selected {style.patch(pal.selected())}else{style};
                    let room=(row.right().saturating_sub(x)) as usize;
                    if room==0 {break;}
                    buf.set_string(x,y+dy as u16,truncate(t,room),style);
                    x=x.saturating_add(icons::width(t));
                }
                if dy + skip as usize + 1 == lines.len() {
                    if let Some(target) = panel_hint::target(r).filter(|target| target.anchor == HintAnchor::Row) {
                        paint_hint_mark(buf, row, x.saturating_add(1), y + dy as u16, target, hits, pal);
                    }
                }
            }
        },
        "text" if !item["_child_table_width"].is_number() => {
            let style=if selected {pal.selected()}else if item["style"].is_string(){text_style(item,pal)}else{pal.style(Some("muted"))};
            if selectable(item) || passive_text(item) { hits.rows.push((row, i)); }
            let layout = text_layout(r, row.width);
            if item["wrap"] == true {
                let lines=body_lines(r,layout.width);
                for (dy,line) in lines.iter().skip(skip as usize).take(row.height as usize).enumerate(){
                    if let Some((text, _)) = line.first() {
                        let x = row.x + layout.indent + layout.marker;
                        let label = truncate(text, layout.width as usize);
                        buf.set_string(x, y + dy as u16, &label, style);
                        if dy + skip as usize + 1 == lines.len() {
                            if let Some(target) = panel_hint::target(r).filter(|target| target.anchor == HintAnchor::Row) {
                                paint_hint_mark(buf, row, x.saturating_add(icons::width(&label)).saturating_add(1), y + dy as u16, target, hits, pal);
                            }
                        }
                    }
                }
            } else if skip == 0 {
                let reserve = if panel_hint::source(item).is_some_and(|(anchor, _)| anchor == HintAnchor::Row) { 2 } else { 0 };
                paint_hint_label(buf, row, row.x + layout.indent + layout.marker, y, text, layout.width.saturating_add(reserve), style, r, hits, pal);
            }
        },
        k => {
            let base = if selected { pal.selected() } else { Style::new() };
            // The row's own colours, with the selection's on top when the theme sets them.
            let ink = |s: Style| base.patch(s).patch(base);
            buf.set_string(row.x, y, " ".repeat(w), base);
            let mut x = row.x + indent;
            let plain_cells=matches!(k,"text"|"header");
            let expander=disclosable(r);
            if expander {
                // Text disclosure paint/hits are recorded by draw_row after the cells.
                if k!="text" {buf.set_string(x, y, if r.expanded { "▾ " } else { "  " }, ink(pal.style(Some("control"))));
                    hits.expanders.push((Rect { x, y, width: 2, height: 1 }, i));}
            } else if r.depth > 0 && !plain_cells {
                buf.set_string(x, y, "  ", base);
            }
            x += 2 * (expander || r.depth > 0 && !plain_cells) as u16;
            let body_style=if k=="header"{pal.style(Some("heading")).add_modifier(Modifier::BOLD)}else if k=="text"&&!item["style"].is_string(){pal.style(Some("muted"))}else{text_style(item,pal)};
            if k == "toggle" {
                let on = item["checked"] == true;
                hits.toggles.push((Rect{x,y,width:4.min(row.right().saturating_sub(x)),height:1},i));
                buf.set_string(x, y, if on { "[x] " } else { "[ ] " }, ink(pal.style(Some(if on { "ok" } else { "dim" }))));
                x += 4;
            } else if r.depth == 0 && !r.has_children && !plain_cells {
                x += 1;
            }
            // An icon says what the row is; its style can carry state (e.g. an agent working). It
            // fills the set's icon column, so text lines up across 1- and 2-cell glyphs.
            if let Some(icon) = icons.resolve(&item["icon"]).filter(|_|!plain_cells) {
                let icon: String = icon.chars().take(2).collect();
                let (cell, cells) = icons.cell(&icon);
                buf.set_string(x, y, &cell, ink(pal.style(item["icon_style"].as_str().or(Some("muted")))));
                x += cells + 1;
            }
            let hint_target = panel_hint::target(r);
            let badges: Vec<(String, Style, bool, bool, Option<HintTarget>, String)> = item["badges"]
                .as_array().into_iter().flatten().enumerate()
                .filter_map(|(index, b)| {
                    let hint = hint_target.as_ref().filter(|target| target.anchor == HintAnchor::Badge(index)).cloned();
                    let fallback = icons.resolve(&b["icon"]).filter(|glyph| icons::width(glyph) == 1).unwrap_or("…").to_string();
                    Some((format!(" {}{} ", b["text"].as_str()?, if hint.is_some() { " ?" } else { "" }), badge_style(b, pal), b["spinner"] == true, b["priority"] == "status" || hint.is_some(), hint, fallback))
                }).collect();
            let protected_status = badges.iter().filter(|(_,_,_,status,_,_)| *status).fold(0u16,|width,(text,_,_,_,_,_)|width.saturating_add(icons::width(text)).saturating_add(1));
            // Right side: actions and detail may not spend a status badge's cells.
            let mut right = row.right().saturating_sub(1);
            if item["suffix_position"] == "after_text" && !item["_table_actions"].is_array() {
                let actions = item["actions"].as_array().into_iter().flatten().filter(|_| item["_narrow_actions"] != true)
                    .filter(|a| a["command"].is_string()).filter_map(|a| a["text"].as_str())
                    .fold(0u16, |n, t| n.saturating_add(icons::width(t).saturating_add(3)));
                let badges = item["badges"].as_array().into_iter().flatten().filter_map(|b| b["text"].as_str())
                    .fold(0u16, |n, t| n.saturating_add(icons::width(t).saturating_add(3)));
                let detail = item["detail"].as_str().filter(|s| !s.is_empty())
                    .map(|t| icons::width(t).saturating_add(1)).unwrap_or(0);
                let text_width = item["_column_extent"].as_u64().map(|n| (n.min(u16::MAX as u64) as u16).saturating_add(if item["spinner"] == true { 2 } else { 0 }))
                    .unwrap_or_else(|| icons::width(text));
                right = right.min(x.saturating_add(text_width.max(12)).saturating_add(1)
                    .saturating_add(actions).saturating_add(badges).saturating_add(detail));
            }
            if item["_narrow_actions"] != true {
            if let Some(table) = item["_table_actions"].as_array().filter(|table| table.len() == 2) {
                let left = row.x.saturating_add(table[0].as_u64().unwrap_or(0).min(u16::MAX as u64) as u16).min(right);
                let end = left.saturating_add(table[1].as_u64().unwrap_or(0).min(u16::MAX as u64) as u16).min(right);
                if let Some(label)=item["_table_action_header"].as_str(){buf.set_string(left,y,truncate(label,end.saturating_sub(left) as usize),ink(body_style));}
                let actions: Vec<_> = inline_actions(item).collect();
                let mut cursor = left;
                let mut shown = 0;
                for &(ai, text) in &actions {
                    let label = format!("[{text}]");
                    let aw = icons::width(&label);
                    let remaining = actions.len() - shown - 1;
                    let overflow = if remaining > 0 { icons::width(&format!("+{remaining}")).saturating_add(1) } else { 0 };
                    if cursor.saturating_add(aw).saturating_add(overflow) > end { break; }
                    buf.set_string(cursor, y, &label, ink(pal.style(Some("control"))));
                    hits.actions.push((Rect::new(cursor, y, aw, 1), i, ai));
                    cursor = cursor.saturating_add(aw).saturating_add(1);
                    shown += 1;
                }
                if shown < actions.len() {
                    let label = format!("+{}", actions.len() - shown);
                    let aw = icons::width(&label);
                    if cursor.saturating_add(aw) <= end {
                        buf.set_string(cursor, y, &label, ink(pal.style(Some("control"))));
                        hits.action_overflows.push((Rect::new(cursor, y, aw, 1), i));
                    }
                }
                right = left.saturating_sub(1);
            } else {
                for (ai, t) in inline_actions(item).collect::<Vec<_>>().into_iter().rev() {
                    let label = format!("[{t}]");
                    let aw = icons::width(&label);
                    if right < x.saturating_add(aw).saturating_add(12).saturating_add(protected_status) { break; }
                    right -= aw;
                    buf.set_string(right, y, &label, ink(pal.style(Some("control"))));
                    hits.actions.push((Rect { x: right, y, width: aw, height: 1 }, i, ai));
                    right = right.saturating_sub(1);
                }
            }
            }
            let detail = item["detail"].as_str().unwrap_or("");
            if !detail.is_empty() {
                let dw = icons::width(detail);
                if right > x.saturating_add(dw).saturating_add(2).saturating_add(protected_status) {
                    right -= dw;
                    let ds = item["detail_style"].as_str().unwrap_or("dim");
                    let ds = pal.style(Some(ds));
                    buf.set_string(right, y, detail, ink(ds));
                    right = right.saturating_sub(1);
                }
            }
            let room_for_text = |right: u16| right.saturating_sub(x) as usize;
            let mut bx = right;
            let mut placed = Vec::new();
            // Explicit status badges reserve space before informational badges and the name.
            // Keep room for a shortened name when the full badge fits; otherwise retain a styled icon.
            let hint_room = if hint_target.as_ref().is_some_and(|target| target.anchor == HintAnchor::Row) { 2 } else { 0 };
            let mut remaining = right.saturating_sub(x).saturating_sub(hint_room);
            let mut status_text = vec![None; badges.len()];
            for (index, (t, _, _, status, hint, fallback)) in badges.iter().enumerate().rev() {
                if !status || remaining == 0 { continue; }
                let shown = if remaining >= icons::width(t) { t.clone() }
                    else if hint.is_some() { if remaining >= 3 && fallback != "?" { format!("{fallback} ?") } else { "?".into() } }
                    else { fallback.clone() };
                remaining = remaining.saturating_sub(icons::width(&shown) + 1);
                status_text[index] = Some(shown);
            }
            let keep = icons::width(text).min(12) + 1;
            let mut informational = true;
            for (index, (t, s, spinner, status, hint, _)) in badges.iter().enumerate().rev() {
                let shown = if *status {
                    status_text[index].clone()
                } else if informational && remaining >= icons::width(t) + keep {
                    remaining = remaining.saturating_sub(icons::width(t) + 1);
                    Some(t.clone())
                } else {
                    informational = false;
                    None
                };
                let Some(shown) = shown else { continue };
                bx -= icons::width(&shown);
                let animate = *spinner && &shown == t;
                placed.push((bx, shown, *s, animate, hint.clone()));
                bx = bx.saturating_sub(1).max(x);
            }
            paint_hint_label(buf, row, x, y, text, room_for_text(bx).min(u16::MAX as usize) as u16, ink(body_style), r, hits, pal);
            // Cells with their own style (`column_styles`, laid out by `ColumnLayout::apply`), within the text's room.
            for c in item["_cell_styles"].as_array().into_iter().flatten() {
                let (Some(off), Some(cw), Some(name)) = (c[0].as_u64(), c[1].as_u64(), c[2].as_str()) else { continue };
                let off = off.saturating_add(if item["spinner"] == true { 2 } else { 0 });
                let room = room_for_text(bx) as u64;
                let cw = cw.min(room.saturating_sub(off));
                if cw == 0 { continue; }
                buf.set_style(Rect { x: x + off as u16, y, width: cw as u16, height: 1 }, ink(pal.style(Some(name))));
            }
            for c in item["_cell_actions"].as_array().into_iter().flatten() {
                let (Some(off), Some(cw), Some(column)) = (c[0].as_u64(), c[1].as_u64(), c[2].as_u64()) else { continue };
                let off = off.saturating_add(if item["spinner"] == true { 2 } else { 0 });
                let cw = cw.min((room_for_text(bx) as u64).saturating_sub(off));
                if cw > 0 { hits.column_actions.push((Rect::new(x + off as u16, y, cw as u16, 1), i, column as usize)); }
            }
            for (bx, t, s, spinner, hint) in placed {
                let marker = bx.saturating_add(icons::width(&t).saturating_sub(if t.ends_with(' ') { 2 } else { 1 }));
                buf.set_string(bx, y, t, s);
                if spinner { hits.record_spinner(buf, row, bx.saturating_add(1), y); }
                if let Some(target) = hint { paint_hint_mark(buf, row, marker, y, target, hits, pal); }
            }
            if item["description"].is_string() && y + 1 < row.bottom() {
                draw_description(buf, row, item, y + 1, row.x + indent + 4, pal);
            }
            hits.rows.push((row, i));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn panel_line_offsets_saturate_instead_of_wrapping() {
        assert_eq!(sum_heights(&[u16::MAX as u32,1]),u16::MAX as u32+1);
        assert_eq!(sum_heights(&[u32::MAX-1,1,1]),u32::MAX);
        let item=serde_json::json!({"type":"chips","chips":[{"text":"x".repeat(u16::MAX as usize)}]});
        assert_eq!(chip_layout(&item,u16::MAX,&Icons::new(None,false)),vec![(0,0,u16::MAX,false)]);
    }
    use ratatui::style::Color;
    use serde_json::json;

    #[test]
    fn real_unattributed_caption_renders_unknown_sender_at_80_and_40() {
        let value: Value = serde_json::from_str(include_str!("../../tests/fixtures/client/agent-quiet-time.json")).unwrap();
        let value = Arc::new(value);
        for width in [80u16, 40] {
            let area = Rect::new(0, 0, width, 12);
            let mut buf = Buffer::empty(area);
            render(&mut buf, area, &value, &mut State::default(), true, &Palette::default(), &Icons::default(), None);
            let lines: Vec<String> = (0..area.height).map(|y| {
                (0..area.width).map(|x| buf[(x, y)].symbol()).collect()
            }).collect();
            let caption = lines.iter().find(|line| line.contains("18:38")).expect("reported time must be painted");
            assert_eq!(caption.trim(), "┃ unknown sender? · 18:38", "unknown sender caption with its left bar at {width} columns");
            let screen = lines.join("\n");
            assert!(screen.contains("Unattributed native message"));
            let message = &value["items"][0];
            let fallback = message["fallback"].as_array().unwrap().iter().find(|row| row["id"] == "m:m1")
                .expect("plain fallback retains message identity");
            for row in [message, fallback] {
                let details: Vec<&Value> = row["menu"].as_array().expect("message provenance menu").iter()
                    .filter(|action| action["label"] == "Copy details").collect();
                assert_eq!(details.len(), 1, "one provenance action at {width} columns");
                assert_eq!(details[0]["command"], "client.copy");
                let copied: Value = serde_json::from_str(details[0]["args"]["text"].as_str().unwrap()).unwrap();
                assert_eq!(copied, json!({"sender_status": "Sender not recorded"}));
            }
            assert!(!screen.contains("Sender not recorded"), "details stay collapsed");
            assert!(!caption.trim_start().starts_with('·'), "no dangling sender separator at {width} columns");
        }
    }

    #[test]
    fn required_local_omissions_distinguish_above_below_and_real_size_at_80_and_40() {
        for width in [80u16, 40] {
            for (position, top, expected) in [(0, 8, ContextOmission::Above), (29, 0, ContextOmission::Below), (0, 0, ContextOmission::TooSmall)] {
                let mut items: Vec<Value> = (0..30).map(|index| json!({"id":format!("row-{index}"),"type":"text","text":"History"})).collect();
                items[position] = json!({"id":"required","type":"text","essential":true,"wrap":true,
                    "text":if expected == ContextOmission::TooSmall { "Required line\n".repeat(40) } else { "Required row".into() }});
                let value = Arc::new(json!({"follow":true,"list_footer":false,"items":items}));
                let mut state = State { manual_scroll:true, top, ..Default::default() };
                let area = Rect::new(1, 1, width - 2, 8);
                let mut buf = Buffer::empty(area);
                let mut hits = render(&mut buf, area, &value, &mut state, true, &Palette::default(), &Icons::default(), None);
                assert_eq!(hits.context_omissions.get("required"), Some(&expected));
                // This evidence belongs to local scrolling before ancestor clipping. Clipping cannot recategorise it.
                hits.clip_translate(Rect { height:4, ..area }, 0, 0);
                assert_eq!(hits.context_omissions.get("required"), Some(&expected));
            }
        }
    }

    #[test]
    fn title_action_overflow_retains_exact_declarations_without_lifting_dropped_status() {
        let actions = vec![
            json!({"text":"Clear failed and unconfirmed…","command":"example.clear","args":{"resource":"r2"},"input":"Confirm"}),
            json!({"text":"Settings","menu":[{"label":"Inspect","command":"example.inspect"}]}),
        ];
        assert_eq!(fit_title_actions(&actions, 70), actions);
        let narrow = fit_title_actions(&actions, 27);
        assert_eq!(narrow.len(), 1);
        assert_eq!(narrow[0]["text"], "…");
        assert_eq!(narrow[0]["_tui_title_overflow"], serde_json::json!(actions.clone()));
        let status = json!({"text":"! Entire condition","_status_glyph":"!","command":"client.panel","args":{"action":"status"}});
        assert!(fit_title_actions(&[status.clone()], 4).is_empty(), "unfitting optional status stays inline");
        let with_status = vec![actions[0].clone(), status];
        let narrow = fit_title_actions(&with_status, 4);
        assert_eq!(narrow[0]["_tui_title_overflow"], serde_json::json!([actions[0].clone()]));
    }

    #[test]
    fn title_action_controls_have_no_invisible_or_out_of_budget_targets() {
        let actions = vec![json!({"text":"x".repeat(65536),"command":"example.inspect"})];
        for budget in 0..=80 {
            let kept = fit_title_actions(&actions, budget);
            let controls = title_controls(&kept, "", None, false, &Palette::default());
            assert!(u32::from(controls.width) <= u32::from(budget) + 1);
            assert!(controls.spots.iter().all(|(x, width, _)| *width > 0 && u32::from(*x) + u32::from(*width) <= u32::from(controls.width)));
            if budget < 4 { assert!(controls.spots.is_empty()); }
        }
    }

    fn nested_pager(gutter: bool, short: bool) -> Arc<Value> {
        let current = if gutter { json!({"layout":"main"}) } else { Value::Null };
        let mut chips = vec![
            json!({"text":"‹ Prev","short":"‹","command":"example.prev"}),
            json!({"text":"· 1–2 of 5 items ·","short":"1–2/5","style":"dim"}),
            json!({"text":"Next ›","short":"›","command":"example.next"}),
        ];
        if !short { for chip in &mut chips { chip.as_object_mut().unwrap().remove("short"); } }
        Arc::new(json!({"list_footer":false,"items":[{"id":"queue","type":"text","text":"Queue",
            "expanded":true,"children":[
                {"id":"entry","type":"text","text":"first item","current_when":current.clone()},
                {"id":"pager","type":"chips","current_when":current,"chips":chips}
            ]}]}))
    }

    #[test]
    fn declared_short_pager_stays_one_aligned_row_at_80_and_40() {
        for screen_width in [80u16, 40] {
            for gutter in [false, true] {
                let value = nested_pager(gutter, true);
                let mut state = State::default();
                let flat = super::rows(&value, &state);
                let pager = flat.iter().position(|row| row.id == "pager").unwrap();
                let entry = flat.iter().position(|row| row.id == "entry").unwrap();
                assert_eq!(flat[pager].depth, 1, "this fixture must exercise a genuinely indented child");
                let area = Rect::new(1, 1, screen_width - 2, 8);
                let icons = Icons::default();
                assert_eq!(row_lines(&flat[pager], &state, area.width, &icons), 1);
                let mut buf = Buffer::empty(area);
                let hits = render(&mut buf, area, &value, &mut state, true, &Palette::default(), &icons, None);
                let controls: Vec<_> = hits.chips.iter().filter(|(_, row, _)| *row == pager).cloned().collect();
                assert_eq!(controls.len(), 3);
                let y = controls[0].0.y;
                for (index, (rect, _, chip)) in controls.iter().enumerate() {
                    assert_eq!(*chip, index, "retain exact published chip routing");
                    assert_eq!(rect.y, y, "pager must not split onto another row");
                    assert!(rect.width > 0 && rect.x >= area.x && rect.right() <= area.right());
                }
                let entry_y = hits.rows.iter().find(|(_, row)| *row == entry).unwrap().0.y;
                let first_x = (area.x..area.right()).find(|x| buf[(*x, entry_y)].symbol() == "f").unwrap();
                assert_eq!(controls[0].0.x + 1, first_x, "visible chip label must align with sibling row text");
                assert_eq!(buf[(first_x, y)].symbol(), "‹");
                let line: String = (area.x..area.right()).map(|x| buf[(x, y)].symbol()).collect();
                assert!(line.contains(if screen_width == 40 { "1–2/5" } else { "1–2 of 5 items" }), "{line}");
            }
        }
    }

    #[test]
    fn ordinary_nested_chips_still_wrap_using_the_same_indented_width() {
        let value = nested_pager(false, false);
        let state = State::default();
        let flat = super::rows(&value, &state);
        let pager = flat.iter().find(|row| row.id == "pager").unwrap();
        let icons = Icons::default();
        assert_eq!(pager.depth, 1, "header children intentionally do not indent");
        let (_, width) = chip_content(pager, 38);
        let layout = chip_layout(&pager.item, width, &icons);
        assert!(layout.iter().any(|(_, y, _, _)| *y > 0));
        assert_eq!(row_lines(pager, &state, 38, &icons), layout.iter().map(|(_, y, _, _)| y + 1).max().unwrap());
        assert!(layout.iter().all(|(_, _, _, short)| !short));
    }

    #[test]
    fn chips_have_no_hits_when_indentation_consumes_the_available_width() {
        let value = nested_pager(false, true);
        let state = State::default();
        let flat = super::rows(&value, &state);
        let pager = flat.iter().find(|row| row.id == "pager").unwrap();
        let icons = Icons::default();
        assert_eq!(pager.depth, 1, "the indent must actually consume the test budget");
        for width in 0..=1 {
            let (indent, available) = chip_content(pager, width);
            assert_eq!(indent, width);
            assert_eq!(available, 0);
            assert!(chip_layout(&pager.item, available, &icons).is_empty());
        }
    }

    #[test]
    fn header_children_keep_zero_depth_full_label_fit_and_ordinary_root_padding() {
        let mut value = (*nested_pager(false, true)).clone();
        value["items"][0]["type"] = json!("header");
        let value = Arc::new(value);
        let mut state = State::default();
        let flat = super::rows(&value, &state);
        let pager = flat.iter().position(|row| row.id == "pager").unwrap();
        assert_eq!(flat[pager].depth, 0);
        let area = Rect::new(1, 1, 38, 8);
        let icons = Icons::default();
        assert_eq!(chip_content(&flat[pager], area.width), (0, area.width));
        let layout = chip_layout(&flat[pager].item, area.width, &icons);
        assert!(layout.iter().all(|(_, y, _, short)| *y == 0 && !short), "the 38-cell full labels fit exactly at root");
        let mut buf = Buffer::empty(area);
        let hits = render(&mut buf, area, &value, &mut state, true, &Palette::default(), &icons, None);
        let first = hits.chips.iter().find(|(_, row, chip)| *row == pager && *chip == 0).unwrap().0;
        assert_eq!(first.x, area.x, "root control boundary keeps its ordinary alignment");
        assert_eq!(buf[(first.x, first.y)].symbol(), " ");
        assert_eq!(buf[(first.x + 1, first.y)].symbol(), "‹");
    }

    fn long_conversation() -> Arc<Value> {
        let paragraph = "A synthetic reply with **bold**, *emphasis*, `code`, and a [link](https://example.org). ".repeat(40);
        let body = format!("## Reply\n\n{paragraph}\n\n```rust\nfn example() {{ println!(\"synthetic\"); }}\n```\n\n| Name | Value |\n| --- | ---: |\n| alpha | 42 |\n| beta | 123 |\n");
        let mut items = Vec::new();
        for i in 0..240 {
            items.push(json!({"id":format!("reply-{i}"),"type":"message","title":"Assistant","body":body,"format":"markdown","look":"card"}));
            items.push(json!({"id":format!("tool-{i}"),"text":"Read synthetic source","detail":"0.1 s","actions":[{"text":"open","command":"example.open"}]}));
        }
        Arc::new(json!({"follow":true,"items":items}))
    }

    // Counts expensive body layout, not machine speed. Publications must preserve unchanged rows too.
    #[test]
    fn scroll_layout_work_is_bounded_by_visible_rows() {
        let _fixture = crate::ui_model::panel_body::large_fixture();
        for live in [false, true] {
            let mut value = long_conversation();
            assert!((900_000..983_040).contains(&value.to_string().len()));
            let area = Rect::new(0, 0, 120, 36);
            let mut state = State::default();
            let mut buf = Buffer::empty(area);
            let pal = Palette::default();
            let icons = Icons::default();
            render(&mut buf, area, &value, &mut state, true, &pal, &icons, None);
            state.manual_scroll = true;
            let mut samples = Vec::new();
            for tick in 0..8 {
                if live {
                    let mut updated = (*value).clone();
                    updated["items"][478]["body"] = json!(format!("Running {tick}"));
                    value = Arc::new(updated);
                    state.resync_lazy_for(&value, SUPPORTED);
                }
                state.top = state.top.saturating_sub(3);
                BODY_LAYOUTS.with(|n| n.set(0));
                let start = std::time::Instant::now();
                let hits = render(&mut buf, area, &value, &mut state, true, &pal, &icons, None);
                let layouts = BODY_LAYOUTS.with(|n| n.get());
                samples.push((start.elapsed().as_secs_f64() * 1000., layouts));
                assert!(layouts <= hits.rows.len() + 2, "live={live}: {layouts} body layouts for {} visible rows", hits.rows.len());
            }
            eprintln!("scroll live={live} samples_ms_layouts={samples:?}");
        }
    }

    #[test]
    #[ignore = "release diagnostic: prints before/after timings without a wall-clock threshold"]
    fn scroll_layout_release_measurement() {
        let _fixture = crate::ui_model::panel_body::large_fixture();
        for live in [false, true] {
            let mut value = long_conversation();
            let area = Rect::new(0, 0, 120, 36);
            let mut state = State::default();
            let mut buf = Buffer::empty(area);
            let pal = Palette::default();
            let icons = Icons::default();
            render(&mut buf, area, &value, &mut state, true, &pal, &icons, None);
            state.manual_scroll = true;
            for tick in 0..12 {
                if live {
                    let mut updated = (*value).clone();
                    updated["items"][478]["body"] = json!(format!("Running {tick}"));
                    value = Arc::new(updated);
                    state.resync_lazy_for(&value, SUPPORTED);
                }
                state.top = state.top.saturating_sub(3);
                BODY_LAYOUTS.with(|n| n.set(0));
                let start = std::time::Instant::now();
                render(&mut buf, area, &value, &mut state, true, &pal, &icons, None);
                eprintln!("scroll live={live} step={tick} ms={:.3} layouts={}", start.elapsed().as_secs_f64()*1000., BODY_LAYOUTS.with(|n| n.get()));
            }
        }
    }

    #[test]
    fn spinner_ticks_do_not_layout_large_history() {
        let _fixture = crate::ui_model::panel_body::large_fixture();
        let mut value = (*long_conversation()).clone();
        value["toolbar"] = json!([{"id":"working","type":"text","text":"Working","spinner":true}]);
        let value = Arc::new(value);
        let area = Rect::new(0, 0, 120, 36);
        let mut state = State::default();
        let mut buf = Buffer::empty(area);
        let pal = Palette::default();
        let icons = Icons::default();
        render(&mut buf, area, &value, &mut state, false, &pal, &icons, None);
        for frame in 1..10 {
            state.spinner_frame = frame;
            let before = buf.clone();
            BODY_LAYOUTS.with(|n| n.set(0));
            let hits = render(&mut buf, area, &value, &mut state, false, &pal, &icons, None);
            assert!(hits.spinner_visible(&buf, crate::ui_model::spinner::FRAMES[frame]));
            assert_eq!(BODY_LAYOUTS.with(|n| n.get()), 0, "spinner tick must only paint, never lay out body text");
            assert_eq!(before.diff(&buf).len(), 1, "the terminal diff sends only the spinner cell");
        }
    }

    #[test]
    fn animation_preserves_literal_frame_glyphs_in_rows_titles_and_badges() {
        for item in [
            json!({"type":"text","text":"⠋ literal","spinner":true}),
            json!({"text":"⠋ literal","spinner":true}),
            json!({"type":"message","title":"⠋ literal","body":"body","spinner":true}),
            json!({"text":"Activity","badges":[{"text":"⠋ literal","spinner":true}]})
        ] {
            let value = Arc::new(json!({"items":[item]}));
            let area = Rect::new(0,0,60,8);
            let mut before = Buffer::empty(area);
            let mut state = State::default();
            let mut hits = render(&mut before, area, &value, &mut state, false, &Palette::default(), &Icons::default(), None);
            state.spinner_frame = 1;
            let mut expected = Buffer::empty(area);
            render(&mut expected, area, &value, &mut state, false, &Palette::default(), &Icons::default(), None);
            hits.paint_spinners(&mut before, "⠋", 1);
            assert_eq!(before, expected, "only the injected marker may change: {}", value);
        }
    }

    #[test]
    fn spinner_row_and_badge_keep_text_and_palette() {
        let value = json!({"items":[
            {"type":"text","text":"Pi","style":"agent","badges":[],"spinner":true},
            {"text":"Activity","badges":[{"text":"Working","style":"warn","spinner":true}]}
        ]});
        let screen = draw(&value, &Icons::default(), 60).join("\n");
        assert!(screen.contains("⠋ Pi"), "row spinner: {screen}");
        assert!(screen.contains("⠋ Working"), "badge spinner: {screen}");
        assert_eq!(value["items"][0]["text"], "Pi", "rendering never rewrites shared content");
    }

    #[test]
    fn spinner_visibility_respects_scroll_collapse_and_overlays() {
        let area = Rect::new(0, 0, 40, 3);
        let pal = Palette::default();
        let icons = Icons::default();
        let value = Arc::new(json!({"items":[{"id":"parent","text":"Group","children":[
            {"type":"text","text":"Working","spinner":true}]}]}));
        let mut state = State::default();
        let mut buf = Buffer::empty(area);
        let hits = render(&mut buf, area, &value, &mut state, false, &pal, &icons, None);
        assert!(!hits.spinner_visible(&buf, "⠋"), "collapsed child is not visible");
        state.open.insert("parent".into(), true);
        let hits = render(&mut buf, area, &value, &mut state, false, &pal, &icons, None);
        assert!(hits.spinner_visible(&buf, "⠋"));
        for &(x,y) in &hits.spinners { assert_eq!(buf[(x,y)].fg, pal.muted); }
        buf.reset();
        assert!(!hits.spinner_visible(&buf, "⠋"), "an opaque overlay removes visibility");
        let value = Arc::new(json!({"items":[{"type":"text","text":"Working","spinner":true},
            {"text":"a"},{"text":"b"},{"text":"c"},{"text":"d"},{"text":"e"}]}));
        state.top = 3; state.manual_scroll = true;
        let hits = render(&mut buf, area, &value, &mut state, false, &pal, &icons, None);
        assert!(!hits.spinner_visible(&buf, "⠋"), "scrolled-out row is not visible");
    }

    fn composer_fixture() -> Value {
        json!({"type":"composer","id":"c","text":"Message","rows":8,"placeholder":"Message Pi…",
            "controls":[
                {"type":"select","arg":"mode","text":"Input","value":"auto","options":[{"label":"auto","value":"auto"}]},
                {"type":"button","text":"","icon":{"text":"⚙"},"style":"accent","command":"settings"},
                {"type":"chips","arg":"tone","text":"Tone","chips":[{"text":"plain","value":"plain","checked":true}]}]})
    }

    fn buffer_line(buf: &Buffer, row: Rect, dy: u16) -> String {
        (row.x..row.right()).map(|x| buf[(x, row.y + dy)].symbol()).collect()
    }

    #[test]
    fn composer_send_label_defaults_and_ignores_invalid_values() {
        use crate::ui_model::composer::send_label;
        assert_eq!(send_label(&json!({})), "Send");
        for value in [Value::Null, json!(3), json!(""), json!("   ")] {
            assert_eq!(send_label(&json!({"send_label":value})), "Send");
        }
        assert_eq!(send_label(&json!({"send_label":"  Save  "})), "Save");
    }

    #[test]
    fn composer_send_label_controls_action_and_key_hints_at_80_and_40() {
        use crate::ui_model::composer::{Composer, Outcome};
        for width in [80, 40] {
            for label in [None, Some("Save")] {
                for ctrl in [false, true] {
                    let mut item = json!({"type":"composer","id":"c","text":"Message","prefill":"draft",
                        "submit":if ctrl {"C-Enter"} else {"Enter"},"send_button":false});
                    if let Some(label) = label { item["send_label"] = json!(label); }
                    let action = label.unwrap_or("Send");
                    let hint = format!("{} {}", if ctrl {"Ctrl-Enter"} else {"Enter"}, action.to_lowercase());
                    let mut composer = Composer::new(&item);
                    let row = Rect::new(0, 0, width, 4);
                    let mut buf = Buffer::empty(row);
                    draw_composer(&mut buf, row, &item, true, 0, 0, &mut Hits::default(), &Palette::default(),
                        &Icons::new(None, false), Some((&composer, true)));
                    let controls = buffer_line(&buf, row, 3);
                    assert!(controls.contains(hint.as_str()), "width={width} ctrl={ctrl}: {controls}");
                    assert!(!controls.contains(if label.is_some() {"Enter send"} else {"Enter save"}), "{controls}");

                    item["send_button"] = json!(true);
                    let mut buf = Buffer::empty(row);
                    draw_composer(&mut buf, row, &item, true, 0, 0, &mut Hits::default(), &Palette::default(),
                        &Icons::new(None, false), Some((&composer, false)));
                    assert!(buffer_line(&buf, row, 3).contains(format!("[{action}]").as_str()));
                    let compact = Rect::new(0, 0, width, 2);
                    let mut buf = Buffer::empty(compact);
                    draw_compact_composer(&mut buf, compact, &item, 0, &mut Hits::default(), &Palette::default(),
                        Some((&composer, true)));
                    assert!(buffer_line(&buf, compact, 0).contains(hint.as_str()), "compact width={width} ctrl={ctrl}");
                    assert_eq!(composer.editor.key(if ctrl {"C-Enter"} else {"Enter"}), Outcome::Submit);
                    if ctrl { assert_eq!(composer.editor.key("Enter"), Outcome::Edited); }
                }
            }
        }
    }

    #[test]
    fn composer_send_label_hint_survives_held_edit_popup_at_80_and_40() {
        for viewport in [80u16, 40] {
            // draw_popup's outer margin and border/body insets, default width60.
            let width = 60.min(viewport.saturating_sub(2)).saturating_sub(4);
            let item = json!({"type":"composer","id":"c","prefill":"held draft","send_button":false,
                "send_label":"Save","controls":[{"type":"button","text":"Save",
                    "command":"client.composer","args":{"action":"send"}}]});
            let composer = crate::ui_model::composer::Composer::new(&item);
            let row = Rect::new(0, 0, width, 4);
            let mut buf = Buffer::empty(row);
            draw_composer(&mut buf, row, &item, true, 0, 0, &mut Hits::default(), &Palette::default(),
                &Icons::new(None, false), Some((&composer, true)));
            let controls = buffer_line(&buf, row, 3);
            assert!(controls.contains("Save") && controls.contains("Enter save"), "viewport={viewport}: {controls}");
            assert!(!controls.contains("Enter send"), "{controls}");
        }
    }

    fn relay177_assert_reference_box(width: u16) {
        let item = serde_json::json!({"type":"composer","id":"reference","placeholder":"Message Pi…","rows":3,
            "command":"fixture.send","send_button":false,"controls":[{"type":"select","arg":"mode","text":"Send option",
                "value":"auto","options":[{"label":"Auto","value":"auto"}]}]});
        let composer = crate::ui_model::composer::Composer::new(&item);
        let pal = Palette::default();
        let row = Rect::new(0,0,width,4);
        let untouched = Buffer::empty(row);
        for editing in [false,true] {
            let mut buf = Buffer::empty(row);let mut hits = Hits::default();
            draw_composer(&mut buf,row,&item,true,0,0,&mut hits,&pal,&Icons::default(),Some((&composer,editing)));
            for y in [0,2] {
                assert_eq!(buffer_line(&buf,row,y),"─".repeat(usize::from(width)),"both reference rules are full width");
                for x in 0..width { assert_eq!(buf[(x,y)].fg,if editing {pal.accent}else{pal.border}); }
            }
            for x in 0..width {assert_eq!(buf[(x,1)].bg,untouched[(x,1)].bg,"reference draft has no added fill");}
            assert_eq!(buf[(1,1)].fg,pal.dim,"reference placeholder colour");
            let controls=buffer_line(&buf,row,3);
            assert!(controls.contains("Send option: Auto"),"controls belong below the lower rule: {controls}");
            assert_eq!(buf[(1,3)].fg,pal.dim,"reference controls colour");
            assert_eq!(controls.contains("Enter send"),editing,"key hint only while editing");
            assert!(hits.chips.iter().all(|(rect,_,_)|rect.y==3));
            assert_eq!(hits.composers[0].0,Rect::new(1,1,width-2,1));
        }
    }

    #[test]
    fn relay177_reference_box_at_80() {relay177_assert_reference_box(80);}
    #[test]
    fn relay177_reference_box_at_40() {relay177_assert_reference_box(40);}
    #[test]
    fn relay177_reference_surface_height_includes_both_rules() {
        let item=serde_json::json!({"type":"composer","id":"reference","rows":3,"command":"fixture.send"});
        let composer=crate::ui_model::composer::Composer::new(&item);
        for width in [80,40] {assert_eq!(composer_surface_height(&item,Some(&composer),width),4);}
    }

    #[test]
    fn composer_box_rules_are_full_width_accent_only_while_editing() {
        let item = composer_fixture();
        let c = crate::ui_model::composer::Composer::new(&item);
        let pal = Palette::default();
        let row = Rect::new(4, 6, 120, 4);
        for editing in [false, true] {
            let mut buf = Buffer::empty(row);
            draw_composer(&mut buf, row, &item, true, 0, 7, &mut Hits::default(), &pal, &Icons::new(None, false), Some((&c, editing)));
            for dy in [0, 2] {
                assert_eq!(buffer_line(&buf, row, dy), "─".repeat(120));
                for x in row.x..row.right() {
                    assert_eq!(buf[(x, row.y + dy)].fg, if editing { pal.accent } else { pal.border });
                }
            }
            assert_eq!(buf[(row.x + 2, row.y + 1)].fg, pal.dim, "placeholder stays dim");
        }
    }

    #[test]
    fn composer_box_hints_are_visible_only_while_editing() {
        let item = composer_fixture();
        let c = crate::ui_model::composer::Composer::new(&item);
        let row = Rect::new(0, 0, 140, 4);
        for editing in [false, true] {
            let mut buf = Buffer::empty(row);
            draw_composer(&mut buf, row, &item, true, 0, 0, &mut Hits::default(), &Palette::default(), &Icons::new(None, false), Some((&c, editing)));
            let controls = buffer_line(&buf, row, 3);
            assert_eq!(controls.contains("Enter send"), editing, "{controls}");
            assert!(!controls.contains("1 line"), "no line-count competes with the draft: {controls}");
        }
    }

    #[test]
    fn composer_box_all_controls_and_send_share_one_dim_line() {
        let item = composer_fixture();
        let c = crate::ui_model::composer::Composer::new(&item);
        let pal = Palette::default();
        let row = Rect::new(0, 0, 140, 4);
        let mut buf = Buffer::empty(row);
        let mut hits = Hits::default();
        draw_composer(&mut buf, row, &item, true, 0, 0, &mut hits, &pal, &Icons::new(None, false), Some((&c, false)));
        let controls = buffer_line(&buf, row, 3);
        assert!(controls.contains("Input: auto ▾ ⚙ Tone: [● plain] [Send]"), "{controls}");
        assert_eq!(hits.chips.len(), 4);
        for x in 0..row.width {
            if buf[(x, 3)].symbol() != " " { assert_eq!(buf[(x, 3)].fg, pal.dim, "control cell {x}"); }
        }
        assert!(hits.chips.iter().all(|(r, _, _)| r.y == 3 && r.height == 1));
    }

    #[test]
    fn composer_sending_is_dim_keeps_target_and_draft_and_hides_edit_cursor() {
        let item = composer_fixture();
        let mut c = crate::ui_model::composer::Composer::new(&item);
        c.editor = crate::ui_model::composer::Editor::new("pending draft", None, None);
        c.sending = Some(item.clone());
        let pending=std::sync::Arc::new(());
        c.pending_send=std::sync::Arc::downgrade(&pending);
        let changed = json!({"type":"composer","placeholder":"Different target","controls":[]});
        let pal = Palette::default();
        let row = Rect::new(0, 0, 140, 4);
        let mut buf = Buffer::empty(row);
        draw_composer(&mut buf, row, &changed, true, 0, 0, &mut Hits::default(), &pal, &Icons::default(), Some((&c, true)));
        assert!(buffer_line(&buf, row, 1).contains("pending draft"));
        let controls = buffer_line(&buf, row, 3);
        assert!(controls.contains("Sending… Input: auto"), "{controls}");
        assert!(!controls.contains("Enter send"));
        for x in 1..9 { assert_eq!(buf[(x, 3)].fg, pal.dim); }
        assert!(!buf.content.iter().any(|c| c.modifier.contains(Modifier::REVERSED)), "no editing cursor while read-only");
        assert_eq!(buf[(0, 0)].fg, pal.border);
        // Status is prioritized in narrow panes even when no controls fit.
        let mut small = Buffer::empty(Rect::new(0, 0, 12, 4));
        draw_composer(&mut small, Rect::new(0, 0, 12, 4), &item, false, 0, 0, &mut Hits::default(), &pal, &Icons::default(), Some((&c, false)));
        assert!(buffer_line(&small, Rect::new(0, 0, 12, 4), 3).contains("Sending…"));
    }

    #[test]
    fn compact_composer_prompt_is_outside_draft_hits_copy_and_cursor() {
        let row = Rect::new(4, 6, 40, 3);
        let pal = Palette::default();
        for text in ["", "draft", "界abcdefghijklmnopqrstuvwx"] {
            let item = serde_json::json!({"id":"c","type":"composer","_tui_compact":true});
            let mut c = crate::ui_model::composer::Composer::new(&item);
            c.editor = crate::ui_model::composer::Editor::new(text, None, None);
            let mut buf = Buffer::empty(row);
            let mut hits = Hits::default();
            draw_compact_composer(&mut buf, row, &item, 7, &mut hits, &pal, Some((&c, true)));
            assert!(buffer_line(&buf, row, 0).starts_with("> "), "reference compact prompt precedes placeholder/draft");
            let (rect, index, first) = hits.composers[0];
            assert_eq!(rect, Rect::new(row.x + 2, row.y, 21, row.height));
            assert_eq!(index, 7);
            assert!(hits.text.lines.iter().all(|line| line.rect.x == rect.x), "prompt never enters copy text");
            let layout = c.editor.layout(rect.width as usize);
            let (cy, cx) = layout.cursor;
            assert!(buf[(rect.x + cx as u16, rect.y + (cy - first) as u16)].modifier.contains(Modifier::REVERSED));
            assert!(!buf[(row.x, row.y)].modifier.contains(Modifier::REVERSED));
        }
    }

    #[test]
    fn composer_box_growth_and_hits_keep_rules_outside_the_editable_area() {
        let item = composer_fixture();
        let mut c = crate::ui_model::composer::Composer::new(&item);
        c.editor = crate::ui_model::composer::Editor::new("one\ntwo", None, None);
        let row = Rect::new(4, 6, 120, 5);
        let mut buf = Buffer::empty(row);
        let mut hits = Hits::default();
        let pal = Palette::default();
        draw_composer(&mut buf, row, &item, true, 0, 7, &mut hits, &pal, &Icons::new(None, false), Some((&c, true)));
        assert_eq!(hits.rows, vec![(Rect::new(4, 7, 120, 2), 7)]);
        assert!(hits.chips.iter().all(|(r, i, _)| r.y == 10 && *i == 7));
        assert_eq!(buf[(5, 7)].fg, pal.text);
        assert_eq!(buf[(5, 8)].fg, pal.text);
        let value = json!({"items":[item]});
        let mut state = State::default();
        let rows = super::rows(&value, &state);
        assert_eq!(row_lines(&rows[0], &state, 120, &Icons::default()), 4);
        c.editor = crate::ui_model::composer::Editor::new(&"line\n".repeat(12), None, None);
        state.composers.insert("c".into(), c);
        assert_eq!(row_lines(&rows[0], &state, 120, &Icons::default()), 11, "eight text lines plus box/controls");
    }

    #[test]
    fn composer_soft_wrap_copy_preserves_spaces_newlines_and_wide_graphemes() {
        use super::super::scrollback::{Pos, Selection};
        for text in ["  one  two   \nthree  ", "界界 e\u{301} 👩‍💻 #\u{fe0f} fin", "abc\n\nxyz\n"] {
            let item = json!({"type":"composer","id":"c","rows":12,"prefill":text});
            let mut c = crate::ui_model::composer::Composer::new(&item);
            let area = Rect::new(0, 0, 8, 15);
            for cursor in [0, c.editor.text.len() / 2, c.editor.text.len()] {
                c.editor.cursor = cursor;
                let mut buf = Buffer::empty(area);
                let mut hits = Hits::default();
                draw_composer(&mut buf, area, &item, true, 0, 0, &mut hits, &Palette::default(), &Icons::default(), Some((&c, true)));
                let copied = hits.text.selected(&Selection { anchor: Pos::default(), head: Pos { row: hits.text.lines.len() - 1, col: u16::MAX }, dragged: true, ..Default::default() });
                assert_eq!(copied, text, "cursor {cursor}");
                assert!((1..13).any(|y| (1..8).any(|x| buf[(x, y)].modifier.contains(Modifier::REVERSED))));
            }
        }
    }

    #[test]
    fn composer_soft_wrap_grows_scrolls_and_copies_without_newlines() {
        use super::super::scrollback::{Pos, Selection};
        let item = json!({"type":"composer","id":"c","rows":3,"prefill":"alpha beta gamma delta"});
        let value = json!({"items":[item.clone()]});
        let mut state = State::default();
        let c = crate::ui_model::composer::Composer::new(&item);
        state.composers.insert("c".into(), c.clone());
        let rows = super::rows(&value, &state);
        assert_eq!(row_lines(&rows[0], &state, 12, &Icons::default()), 6, "three visual rows plus two rules and controls");
        let area = Rect::new(0, 0, 12, 6);
        let mut buf = Buffer::empty(area);
        let mut hits = Hits::default();
        draw_composer(&mut buf, area, &item, true, 0, 0, &mut hits, &Palette::default(), &Icons::default(), Some((&c, true)));
        assert!(!buffer_line(&buf, area, 1).contains('…'));
        let copied = hits.text.selected(&Selection { anchor: Pos::default(), head: Pos { row: hits.text.lines.len() - 1, col: u16::MAX }, dragged: true, ..Default::default() });
        assert_eq!(copied, "alpha beta gamma delta");
        let mut c = c;
        c.editor.insert(" epsilon zeta eta theta");
        let mut buf = Buffer::empty(area);
        draw_composer(&mut buf, area, &item, true, 0, 0, &mut Hits::default(), &Palette::default(), &Icons::default(), Some((&c, true)));
        assert!(buffer_line(&buf, area, 3).contains("theta"), "cursor follows the last visual row");
        c.editor.cursor = 0;
        let mut buf = Buffer::empty(area);
        draw_composer(&mut buf, area, &item, true, 0, 0, &mut Hits::default(), &Palette::default(), &Icons::default(), Some((&c, true)));
        assert!(buffer_line(&buf, area, 1).contains("alpha"), "cursor follows back to the beginning");
    }

    #[test]
    fn r105_followup_pinned_group_before_composer_uses_blank_separator() {
        for width in [38,78] {for group in [true,false] {for composer in [true,false] {for expanded in [false,true] {
            let mut pinned=json!({"id":"g","text":"Pinned group","pin":"bottom","expanded":expanded});
            if group {pinned["children"]=json!([{"text":"Child"}]);}
            let mut items=vec![json!({"type":"text","text":"Conversation"}),pinned];
            if composer {items.push(json!({"type":"composer","id":"c","text":"Message","pin":"bottom","send_button":false}));}
            let value=Arc::new(json!({"items":items}));let area=Rect::new(0,0,width,24);let mut buf=Buffer::empty(area);
            render(&mut buf,area,&value,&mut State::default(),true,&Palette::default(),&Icons::default(),None);
            let y=(0..24).find(|y|buffer_line(&buf,area,*y).contains("Pinned group")).unwrap();
            let above=buffer_line(&buf,area,y-1);
            if group&&composer {assert!(above.trim().is_empty(),"{width}, expanded={expanded}: expected breathing room, got {above}");}
            else {assert!(above.chars().all(|c|c=='─'),"unrelated pinned content keeps its rule: {above}");}
            if composer {assert_eq!((0..24).filter(|y|buffer_line(&buf,area,*y).chars().all(|c|c=='─')).count(),if group{2}else{3},"composers keep both reference rules");}
        }}}}
    }

    #[test]
    fn composer_box_fresh_editing_state_has_hints_and_no_duplicate_pinned_rule() {
        let value = Arc::new(json!({"items":[{"type":"text","text":"Conversation"},
            {"type":"composer","id":"c","text":"Message","pin":"bottom","send_button":false}]}));
        let mut state = State { editing: Some("c".into()), sel: 1, ..Default::default() };
        let area = Rect::new(0, 0, 100, 16);
        let mut buf = Buffer::empty(area);
        let pal = Palette::default();
        let hits = render(&mut buf, area, &value, &mut state, true, &pal, &Icons::default(), None);
        let rules: Vec<_> = (0..16).filter(|y| buffer_line(&buf, area, *y).chars().all(|c|c=='─')).collect();
        assert_eq!(rules.len(), 2, "no shared separator beside the composer's own rules");
        assert_eq!(buf[(0, rules[0])].fg, pal.accent, "editing applies before the first key materializes a draft");
        assert!(buffer_line(&buf, area, 15).contains("Enter send"));
        assert!(hits.text.lines.iter().all(|l| !l.cells.iter().any(|(_, s)| matches!(s.as_str(),"─"|"╶"|"╴"))), "copy excludes boundary chrome");
    }

    #[test]
    fn composer_box_short_pinned_pane_keeps_controls_clickable() {
        let value = Arc::new(json!({"items":[{"type":"text","text":"Conversation"},
            {"type":"composer","id":"c","text":"Message","pin":"bottom"}]}));
        let area = Rect::new(0, 0, 60, 6);
        let mut buf = Buffer::empty(area);
        let hits = render(&mut buf, area, &value, &mut State::default(), true, &Palette::default(), &Icons::default(), None);
        assert!(buffer_line(&buf, area, 5).contains("[Send]"));
        assert_eq!(hits.chips.len(), 1);
        assert_eq!(hits.chips[0].0.y, 5);
        assert!(buffer_line(&buf, area, 0).contains("Conversation"));
    }

    #[test]
    fn composer_box_clipped_areas_keep_drawing_and_hits_in_bounds() {
        let item = composer_fixture();
        for width in [2, 8, 20] {
            for height in 1..=4 {
                let row = Rect::new(2, 3, width, height);
                let mut buf = Buffer::empty(row);
                let mut hits = Hits::default();
                draw_composer(&mut buf, row, &item, false, 0, 0, &mut hits, &Palette::default(), &Icons::default(), None);
                assert!(hits.rows.iter().all(|(r, _)| r.y >= row.y && r.bottom() <= row.bottom()));
                assert!(hits.chips.iter().all(|(r, _, _)| r.x >= row.x && r.right() <= row.right() && r.bottom() <= row.bottom()));
            }
        }
    }

    /// Draw a panel and return its lines, skipping the cell a wide glyph covers.
    fn draw(v: &Value, icons: &Icons, width: u16) -> Vec<String> {
        let area = Rect::new(0, 0, width, 6);
        let mut buf = Buffer::empty(area);
        render(&mut buf, area, &Arc::new(v.clone()), &mut State::default(), false, &Palette::default(), icons, None);
        let line = |y| {
            let mut s = String::new();
            let mut x = 0;
            while x < width {
                let sym = buf[(x, y)].symbol();
                s.push_str(sym);
                x += icons::width(sym).max(1);
            }
            s.trim_end().to_string()
        };
        (0..area.height).map(line).collect()
    }

    #[test]
    fn relay172_status_icons_resolve_names_and_use_severity_only_without_an_icon() {
        let set = json!({"width":1,"glyphs":{"sending":"~","blocked":"b","error":"e"}});
        let icons = Icons::new(Some(&set), false);
        let normal = json!({"text":"2 with Pi","icon":{"name":"sending"},"style":"muted"});
        let action = status_control(&[normal], 30, false, &icons).unwrap();
        assert_eq!(action["_status_glyph"], "~");
        assert_eq!(action["_status_style"], "muted");
        for (item, glyph, style) in [(json!({"text":"Warning"}), "b", "warn"),
            (json!({"text":"Failure","style":"error"}), "e", "error")] {
            let action = status_control(&[item], 30, false, &icons).unwrap();
            assert_eq!(action["_status_glyph"], glyph);
            assert_eq!(action["_status_style"], style);
        }
        let neutral = status_control(&[json!({"text":"Report","icon":"◌"})], 30, false, &icons).unwrap();
        assert!(neutral["_status_style"].is_null(), "an own icon without a style must not invent warning ink");
        assert!(status_control(&[json!({"text":"Report","icon":{"name":"unknown"}})], 30, false, &icons).is_none(), "unresolved own icons use inline fallback, never a false blocked glyph");
    }

    #[test]
    fn relay172_disclosures_and_message_bars_at_80_and_40() {
        let fixture: Value = serde_json::from_str(include_str!("../../tests/fixtures/client/relay172-message-bars.json")).unwrap();
        for width in [80, 40] {
            let value = Arc::new(fixture.clone());
            let mut state = State::default();
            let rows = super::rows(&value, &state);
            let icons = Icons::new(None, false);
            assert_eq!(row_lines(&rows[0], &state, width, &icons), 2);
            assert_eq!(row_lines(&rows[1], &state, width, &icons), 2);
            // On base064a0a79e each default message also had a closing box row: 6 versus 4 here.
            assert_eq!(height(&value, &state, width, &icons), 7);
            let area = Rect::new(0, 0, width, 12);
            let mut buf = Buffer::empty(area);
            let pal = Palette::default();
            let hits = render(&mut buf, area, &value, &mut state, false, &pal, &icons, None);
            for (y, text) in [(0, "┃ you · 12:34"), (1, "┃ Please check the workspace."),
                (2, "┃ ui-owner · 12:35"), (3, "┃ The layout is ready."),
                (4, "  ◷ you → ui-owner"), (5, "▾ ⋯ you → qa"), (6, "  Review the layout")] {
                assert_eq!(buffer_line(&buf, area, y).trim_end(), text, "width={width}");
            }
            assert_eq!(hits.expanders, vec![(Rect::new(0, 4, 2, 1), 2), (Rect::new(0, 5, 2, 1), 3)]);
            assert_eq!(buf[(0, 0)].fg, pal.style(Some("you")).fg.unwrap());
            assert_eq!(buf[(0, 2)].fg, pal.style(Some("agent")).fg.unwrap());
            assert!(hits.text.lines.iter().filter(|line| line.rect.y < 4).all(|line| line.cells.iter().all(|(x, _)| *x >= 2)));
            assert!((0..area.height).all(|y| !buffer_line(&buf, area, y).contains(['┏', '┗', '━', '▸'])));
        }
    }

    #[test]
    fn relay172_message_cards_keep_padding_fill_dim_ink_and_exact_windows() {
        for width in [80, 40] { for card in [false, true] { for frame in [false, true] {
            let item = json!({"id":"m","type":"message","title":"claimed · 12:34","body":"alpha beta\nsecond line\nlast line",
                "look":if card {"card"} else {"plain"},"frame":frame,"style":"dim","fold":1});
            let value = Arc::new(json!({"list_footer":false,"items":[item]}));
            let mut state = State::default();
            let rows = super::rows(&value, &state);
            for open in [false, true] {
                state.open.insert("m".into(), open);
                let expected = 1 + if open {3} else {1} + 1 + 2 * u16::from(card);
                assert_eq!(row_lines(&rows[0], &state, width, &Icons::default()), expected);
                let all = block_lines(&rows[0], width, open);
                assert_eq!(all.len(), expected as usize);
                for skip in 0..all.len() { assert_eq!(block_lines_window(&rows[0], width, open, skip, 2), all[skip..all.len().min(skip + 2)]); }
                let area = Rect::new(0, 0, width, 12);
                let mut buf = Buffer::empty(area);
                let pal = Palette::default();
                let hits = render(&mut buf, area, &value, &mut state, false, &pal, &Icons::default(), None);
                let x = u16::from(card); let y = u16::from(card);
                assert_eq!(buf[(x, y)].symbol(), "┃");
                assert_eq!(buf[(x, y)].fg, pal.style(Some("dim")).fg.unwrap());
                assert_eq!(buf[(x, y + 1)].symbol(), "┃");
                if card {
                    assert!(buffer_line(&buf, area, 0).trim().is_empty());
                    assert_eq!(buf[(0, 0)].bg, pal.card);
                    assert_eq!(buf[(0, expected - 1)].bg, pal.card);
                    assert!(buffer_line(&buf, area, expected - 1).trim().is_empty());
                }
                let footer = hits.expanders[0].0;
                assert!(buffer_line(&buf, area, footer.y).contains(if open {"▾ less"} else {"▸ 2 more lines"}), "separate fold label stays unchanged");
                assert!((0..area.height).all(|y| !buffer_line(&buf, area, y).contains(['┏', '┗', '━'])));
            }
        }}}
    }

    fn relay172_f1_sender_bar_matrix(width: u16) {
        let cases = [
            ("missing", None, false),
            ("matched", Some(json!({"verification":"matched"})), false),
            ("matched-extra", Some(json!({"verification":"matched","style":"dim","future":[null]})), false),
            ("unknown", Some(json!({"verification":"unknown"})), true),
            ("claimed", Some(json!({"verification":"claimed"})), true),
            ("unknown-extra", Some(json!({"verification":"unknown","future":true})), true),
            ("future-value", Some(json!({"verification":"future"})), true),
            ("wrong-case", Some(json!({"verification":"MATCHED"})), true),
            ("empty-value", Some(json!({"verification":""})), true),
            ("missing-verification", Some(json!({})), true),
            ("null-verification", Some(json!({"verification":null})), true),
            ("numeric-verification", Some(json!({"verification":1})), true),
            ("boolean-verification", Some(json!({"verification":true})), true),
            ("array-verification", Some(json!({"verification":["matched"]})), true),
            ("object-verification", Some(json!({"verification":{"value":"matched"}})), true),
            ("null-sender", Some(Value::Null), true),
            ("string-sender", Some(json!("matched")), true),
            ("array-sender", Some(json!([{"verification":"matched"}])), true),
            ("numeric-sender", Some(json!(1)), true),
            ("boolean-sender", Some(json!(true)), true),
        ];
        let pal = Palette::default();
        for (name, sender, dim) in cases { for card in [false, true] { for frame in [false, true] { for open in [false, true] {
            let mut item = json!({"id":"m","type":"message","title":"Sender","body":"body line\nsecond line\nthird line",
                "style":"other_agent","look":if card {"card"} else {"plain"},"frame":frame,"fold":1});
            if let Some(sender) = &sender { item["sender"] = sender.clone(); }
            let value = Arc::new(json!({"list_footer":false,"items":[item]}));
            let mut state = State::default();
            state.open.insert("m".into(), open);
            let area = Rect::new(0, 0, width, 12);
            let mut buf = Buffer::empty(area);
            let hits = render(&mut buf, area, &value, &mut state, false, &pal, &Icons::default(), None);
            let x = u16::from(card); let y = u16::from(card);
            assert_eq!(buf[(x + 2, y)].symbol(), "S");
            assert_eq!(buf[(x + 2, y)].fg, pal.style(Some("other_agent")).fg.unwrap(), "title ink stays declared: {name}, width={width}");
            assert_eq!(buf[(x + 2, y + 1)].symbol(), "b");
            assert_eq!(buf[(x + 2, y + 1)].fg, pal.text, "body ink is not dimmed: {name}, width={width}");
            assert!(!buf[(x + 2, y + 1)].modifier.contains(Modifier::DIM));
            let footer = hits.expanders.first().expect("fold target remains available").0;
            assert_eq!(buf[(footer.x, footer.y)].fg, pal.style(Some("control")).fg.unwrap(), "fold label is not the bar");
            let bars: Vec<_> = (0..area.height).filter(|at| buf[(x, *at)].symbol() == "┃").collect();
            assert_eq!(bars.len(), if open { 5 } else { 3 }, "title/side/fold bars all remain");
            let expected = pal.style(Some(if dim { "dim" } else { "other_agent" })).fg.unwrap();
            for at in bars {
                assert_eq!(buf[(x, at)].fg, expected, "bar-only verification ink: {name}, width={width}, card={card}, frame={frame}, open={open}, y={at}");
                if card { assert_eq!(buf[(x, at)].bg, pal.card); }
            }
        }}}}
    }

    #[test]
    fn relay172_f1_sender_bars_at_80() { relay172_f1_sender_bar_matrix(80); }

    #[test]
    fn relay172_f1_sender_bars_at_40() { relay172_f1_sender_bar_matrix(40); }

    #[test]
    fn text_parents_reserve_marker_width_for_height_paint_and_copy() {
        for markdown in [false, true] { for expanded in [false, true] {
            let value = Arc::new(json!({"items":[{"type":"text","id":"parent","text":"abcd efgh ijkl","wrap":true,
                "format":if markdown {"markdown"} else {"plain"},"expanded":expanded,"children":[{"text":"child"}]}]}));
            let area = Rect::new(0, 0, 14, 8);
            let mut buf = Buffer::empty(area);
            let pal = Palette::default();
            let mut st = State::default();
            let hits = render(&mut buf, area, &value, &mut st, false, &pal, &Icons::default(), None);
            assert_eq!(buf[(0, 0)].symbol(), if expanded {"▾"} else {" "});
            assert_eq!(buf[(0, 0)].fg, pal.style(Some("control")).fg.unwrap());
            assert_eq!(buffer_line(&buf, area, 0).trim_end(), format!("{} abcd efgh", if expanded {"▾"} else {" "}));
            assert_eq!(buffer_line(&buf, area, 1).trim_end(), "  ijkl");
            assert_eq!(row_lines(&super::rows(&value, &st)[0], &st, area.width, &Icons::default()), 2, "height must use width minus the two-cell marker");
            assert_eq!(hits.expanders[0], (Rect::new(0, 0, 2, 1), 0));
            assert!(hits.text.lines.iter().take(2).all(|line| line.cells.iter().all(|(x, _)| *x >= 2)), "copy excludes marker");
            assert_eq!(super::rows(&value, &st).len(), if expanded {2} else {1});
        }}
    }

    #[test]
    fn inline_folds_use_marker_width_clip_last_line_and_have_no_extra_row() {
        for markdown in [false, true] { for open in [false, true] {
            let item = json!({"type":"text","id":"fold","text":if markdown {"**abcdefghijkl** **MNOPQRSTUVWX** last"} else {"abcdefghijkl MNOPQRSTUVWX last"},
                "format":if markdown {"markdown"} else {"plain"},"wrap":true,"fold":2,"fold_style":"inline","expanded":open});
            let value = Arc::new(json!({"items":[item]}));
            let area = Rect::new(0, 0, 14, 8);
            let mut buf = Buffer::empty(area);
            let mut st = State::default();
            let hits = render(&mut buf, area, &value, &mut st, false, &Palette::default(), &Icons::default(), None);
            assert_eq!(buffer_line(&buf, area, 0).trim_end(), format!("{} abcdefghijkl", if open {"▾"} else {" "}));
            assert_eq!(buffer_line(&buf, area, 1).trim_end(), if open {"  MNOPQRSTUVWX"} else {"  MNOPQRSTUVW…"});
            assert_eq!(hits.rows[0].0.height, if open {3} else {2});
            assert_eq!(hits.expanders, vec![(Rect::new(0, 0, 2, 1), 0)]);
            assert!((0..area.height).all(|y| { let line = buffer_line(&buf, area, y); !line.contains("more lines") && !line.contains("less") }));
            if markdown { assert!(buf[(2, 1)].modifier.contains(Modifier::BOLD)); }
            let mut unknown = value.as_ref().clone();
            unknown["items"][0]["fold_style"] = json!("unknown");
            let mut default = unknown.clone(); default["items"][0].as_object_mut().unwrap().remove("fold_style");
            assert_eq!(draw(&unknown, &Icons::default(), 14), draw(&default, &Icons::default(), 14), "unknown style keeps legacy folding");
        }}
    }

    #[test]
    fn column_sort_headers_have_exact_hits_and_direction_indicators() {
        for child in [false, true] {
            let columns = json!([{"label":"Name","width":14,"sortable":true},{"label":"Fixed","width":8},{"label":"Count","width":9,"align":"right","sortable":true}]);
            let data = json!([{"id":"b","text":"b","columns":["beta","x","10"]}, {"id":"a","text":"a","columns":["alpha","y","2"]}]);
            let value = Arc::new(if child {
                let mut children = vec![json!({"id":"h","type":"text","text":"Name Fixed Count","table_header":true,"columns":["Name","Fixed","Count"]})];
                children.extend(data.as_array().unwrap().iter().cloned());
                json!({"items":[{"id":"g","text":"Group","expanded":true,"child_table":{"columns":columns,"max_width":52},"children":children}]})
            } else { json!({"columns":columns,"items":data}) });
            let area = Rect::new(3, 2, 70, 12);
            let mut state = State::default();
            for arrow in [None, Some("▲"), Some("▼"), None] {
                let mut buf = Buffer::empty(area);
                let hits = render(&mut buf, area, &value, &mut state, true, &Palette::default(), &Icons::default(), None);
                assert_eq!(hits.column_sorts.len(), 2, "only sortable visible headers");
                let (rect, table, column) = &hits.column_sorts[0];
                assert_eq!(table.as_deref(), child.then_some("g"));
                assert_eq!(*column, 0);
                assert_eq!(buf[(rect.x, rect.y)].symbol(), "N", "hit starts on the label");
                let (right, _, index) = &hits.column_sorts[1];
                assert_eq!(*index, 2);
                assert_eq!(buf[(right.x, right.y)].symbol(), "C", "right-aligned hit follows the actual text");
                assert!(rect.right() < right.x, "the fixed column and gaps are not controls");
                let line = (area.x..area.right()).map(|x|buf[(x,rect.y)].symbol()).collect::<String>();
                assert_eq!(line.contains('▲'), arrow == Some("▲"));
                assert_eq!(line.contains('▼'), arrow == Some("▼"));
                if child { assert!(hits.column_sorts.iter().all(|(r,_,_)|r.right() <= area.x + 52)); }
                let table = table.clone();
                cycle_column_sort(&value, &mut state, table.as_deref(), *column);
            }
        }
    }

    #[test]
    fn dropped_columns_and_unmarked_child_headers_have_no_sort_hits() {
        let v = Arc::new(json!({"columns":[{"label":"Name","width":"fill","min_width":12,"sortable":true},
            {"label":"Dropped","width":8,"priority":1,"sortable":true}],"items":[{"text":"a","columns":["a","b"]}]}));
        let area = Rect::new(0, 0, 20, 8);
        let mut buf = Buffer::empty(area);
        let hits = render(&mut buf, area, &v, &mut State::default(), false, &Palette::default(), &Icons::default(), None);
        assert_eq!(hits.column_sorts.len(), 1);
        assert_eq!(hits.column_sorts[0].2, 0);
        let v = Arc::new(json!({"items":[{"text":"Group","expanded":true,"child_table":{"columns":[{"sortable":true}]},
            "children":[{"text":"ordinary","columns":["not a header"]}]}]}));
        let hits = render(&mut buf, area, &v, &mut State::default(), false, &Palette::default(), &Icons::default(), None);
        assert!(hits.column_sorts.is_empty());
    }

    #[test]
    fn child_table_text_rows_keep_actions_styles_headers_and_narrow_preview() {
        let fixture:Value=serde_json::from_str(include_str!("../../tests/fixtures/client/child-table-text-pinned.json")).unwrap();
        for width in [80,40] {
            let v=fixture.clone();
            let area=Rect::new(0,0,width-2,30);let mut buf=Buffer::empty(area);
            let mut state=State::default();state.open.insert("group".into(),true);
            let hits=render(&mut buf,area,&Arc::new(v),&mut state,false,&Palette::default(),&Icons::default(),None);
            let lines:Vec<String>=(0..area.height).map(|y|(0..area.width).map(|x|buf[(x,y)].symbol()).collect::<String>()).collect();
            let find=|word:&str|lines.iter().enumerate().find_map(|(y,l)|l.find(word).map(|x|(icons::width(&l[..x]),y as u16))).unwrap_or_else(||panic!("missing {word}: {lines:?}"));
            assert!(lines.iter().any(|l|l.contains("Action")),"text header detail remains visible: {lines:?}");
            assert_eq!(find("State").0,find("Not confirmed").0,"expander is included in shared prefix");
            assert_eq!(buf[find("Not confirmed")].fg,Palette::default().warn);
            if width==80 {assert!(hits.actions.len()>=4,"inline actions on non-wrapped text table rows: {lines:?}");assert!(lines.iter().any(|l|l.contains("[Edit]")&&l.contains("[Send again…]")));}
            else {assert!(lines.iter().any(|l|l.contains("Keep th")),"declared preview minimum survives: {lines:?}");assert!(!lines.iter().any(|l|l.contains("17:20")),"low-priority time drops before preview");}
        }
    }

    #[test]
    fn shared_child_table_parity_fixture_keeps_headers_styles_and_pager() {
        let v:Value=serde_json::from_str(include_str!("../../tests/fixtures/client/child-table-parity.json")).unwrap();
        for width in [40,80] {
            let area=Rect::new(0,0,width,16);let mut buf=Buffer::empty(area);
            let mut state=State::default();
            let hits=render(&mut buf,area,&Arc::new(v.clone()),&mut state,false,&Palette::default(),&Icons::default(),None);
            let lines:Vec<String>=(0..area.height).map(|y|(0..area.width).map(|x|buf[(x,y)].symbol()).collect::<String>()).collect();
            let find=|word:&str|lines.iter().enumerate().find_map(|(y,l)|l.find(word).map(|x|(x as u16,y as u16))).unwrap();
            assert_eq!(find("Target").0,find("src/main.rs").0);
            assert_eq!(find("Message").0,find("Review").0);
            assert_eq!(buf[find("read")].fg,Palette::default().ok);
            assert_eq!(buf[find("Not confirmed")].fg,Palette::default().warn);
            assert!(find("Next ›").1>find("pwd").1&&find("Next ›").1<find("Queue").1);
            // relay-146: a multi-line cell (a bash command) stays on its own row as `pwd⏎…`, never a stray line.
            assert_eq!(find("pwd⏎").1,find("bash").1,"{lines:?}");
            assert!(lines.iter().all(|l|!l.trim_start().starts_with("echo")),"no stray continuation row: {lines:?}");
            // A table row's description is its note under the Target column, then the pager.
            assert_eq!(find("↳ exit 2").1,find("pwd").1+1,"{lines:?}");
            assert_eq!(find("↳ exit 2").0,find("Target").0,"note starts under the fill column: {lines:?}");
            assert_eq!(find("‹ Prev").1,find("pwd").1+2,"pager directly follows the last tool row and its note: {lines:?}");
            assert!(!hits.column_actions.is_empty());
            println!("TABLE_WIDTH={width}\n{}\nTABLE_END",lines.join("\n"));
        }
    }

    #[test]
    fn child_tables_are_local_bounded_and_keep_actions_with_their_rows() {
        let v = json!({"requires":["child_table"], "items":[
            {"id":"g", "text":"Group", "expanded":true,
             "child_table":{"columns":[{"width":8},{"width":"fill","min_width":8},{"width":6,"priority":1}],"max_width":60},
             "children":[
                {"id":"a","text":"fallback a","columns":["read","src/a.rs","20 B"],"copy":"a","actions":[{"text":"copy","command":"client.copy"}],
                 "expanded":true,"children":[{"text":"unmodified output"}]},
                {"id":"b","text":"fallback b","columns":["bash","pwd","3 B"],"copy":"b","actions":[{"text":"copy","command":"client.copy"}]}]},
            {"text":"neighbour"}]});
        let icons = Icons::default();
        let wide = draw(&v, &icons, 180);
        assert!(wide.iter().any(|l| l.contains("unmodified output")));
        assert!(wide.iter().any(|l| l.contains("neighbour")));
        let a = wide.iter().find(|l| l.contains("src/a.rs")).unwrap();
        let b = wide.iter().find(|l| l.contains("pwd")).unwrap();
        let column = |line: &str, text: &str| icons::width(&line[..line.find(text).unwrap()]);
        assert_eq!(column(a, "src/a.rs"), column(b, "pwd"));
        assert_eq!(column(a, "[copy]"), column(b, "[copy]"));
        assert!(a.find("[copy]").unwrap() < 60);
        for width in [18, 35, 60] {
            let screen = draw(&v, &icons, width);
            assert!(screen.iter().any(|l| l.contains("read")), "{width}: {screen:?}");
        }
        let area = Rect::new(0,0,180,10);
        let mut buf = Buffer::empty(area);
        let mut state = State::default();
        let hits = render(&mut buf, area, &Arc::new(v), &mut state, true, &Palette::default(), &icons, None);
        assert_eq!(hits.actions.len(), 2);
        assert!(hits.actions.iter().all(|(rect, _, _)| rect.right() <= 60));
    }

    #[test]
    fn first_declared_table_action_survives_before_overflow() {
        let fixture=serde_json::from_str::<Value>(include_str!("../../tests/fixtures/client/first-inline-action.json")).unwrap();
        // A32-cell pane leaves26 cells after the shared disclosure/suffix reserves.
        for (state_width,width,expected) in [(6,32,[true,false]),(6,38,[true,true]),(13,32,[false,false]),(13,38,[true,false]),(6,78,[true,true]),(13,78,[true,true])] {
            let mut v=fixture.clone();v["items"][0]["child_table"]["columns"][0]["width"]=json!(state_width);let value=Arc::new(v);
            let area=Rect::new(0,0,width,10);let mut buf=Buffer::empty(area);let mut state=State::default();
            let hits=render(&mut buf,area,&value,&mut state,true,&Palette::default(),&Icons::default(),None);
            let flat=super::rows(&value,&state);
            for (id,wanted) in ["waiting","uncertain"].into_iter().zip(expected) {
                let index=flat.iter().position(|row|row.id==id).unwrap();
                assert_eq!(hits.actions.iter().any(|(_,row,action)|*row==index&&*action==0),wanted,"first declared action at width {width}, State {state_width}, row {id}");
                let menu=table_action_menu(&flat[index].item).unwrap();assert_eq!(menu["menu"].as_array().unwrap().len(),2);
                if width<78 {let (rect,_)=hits.action_overflows.iter().find(|(_,row)|*row==index).unwrap();assert_eq!((rect.x..rect.right()).map(|x|buf[(x,rect.y)].symbol()).collect::<String>(),if wanted{"+1"}else{"+2"});}
            }
            let layout=column_layout(value["items"][0]["child_table"]["columns"].as_array().unwrap(),&flat[1..],width-1,&Icons::default());
            assert!(layout.widths[1]>=8);assert_eq!(layout.widths[0],state_width);
            if width==78 {assert_eq!(hits.actions.len(),4);assert!(hits.action_overflows.is_empty());}
            assert!(hits.actions.iter().all(|(rect,_,_)|rect.right()<=area.right()));
        }
    }

    #[test]
    fn table_action_column_aligns_prefixes_and_text_cuts_with_bounded_overflow() {
        let items: Vec<Value> = [1, 3, 5].into_iter().map(|count| {
            let actions: Vec<Value> = (0..count).map(|i| json!({"text":if i == 0 {"copy".to_string()} else {format!("Step {}", i + 1)},
                "command":"fixture.action","args":{"index":i}})).collect();
            json!({"id":format!("row-{count}"),"text":"fallback","columns":["read","the same long body text repeated for every table row and cut consistently"],"actions":actions})
        }).collect();
        let value = Arc::new(json!({"list_footer":false,"columns":[{"width":8},{"width":"fill","min_width":16}],"items":items}));
        for width in [100, 48] {
            let area = Rect::new(3, 2, width, 6);
            let mut buf = Buffer::empty(Rect::new(0, 0, 110, 10));
            let mut st = State::default();
            let hits = render(&mut buf, area, &value, &mut st, true, &Palette::default(), &Icons::default(), None);
            let copies: Vec<Rect> = hits.actions.iter().filter(|(_, _, ai)| *ai == 0).map(|(r, _, _)| *r).collect();
            assert_eq!(copies.len(), 3, "the first action survives for every row at width {width}");
            assert!(copies.iter().all(|r| r.x == copies[0].x), "one shared action column at width {width}: {copies:?}");
            let text = |y| (area.x..copies[0].x).map(|x| buf[(x, y)].symbol()).collect::<String>();
            assert_eq!(text(copies[0].y), text(copies[1].y));
            assert_eq!(text(copies[0].y), text(copies[2].y));
            for (rect, row, action) in &hits.actions {
                let label = format!("[{}]", value["items"][*row]["actions"][*action]["text"].as_str().unwrap());
                let painted = (rect.x..rect.right()).map(|x| buf[(x, rect.y)].symbol()).collect::<String>();
                assert_eq!(painted, label, "action hits exactly cover their labels");
                assert!(rect.x >= copies[0].x && rect.right() <= area.right());
            }
            let screen = (area.y..area.bottom()).map(|y| (area.x..area.right()).map(|x| buf[(x,y)].symbol()).collect::<String>()).collect::<Vec<_>>().join("\n");
            if width == 48 {
                assert!(screen.contains("+3"), "hidden actions have a plain overflow count: {screen}");
                assert_eq!(hits.action_overflows.len(), 2);
                for (rect, row) in &hits.action_overflows {
                    let visible = hits.actions.iter().filter(|(_, i, _)| i == row).count();
                    let hidden = value["items"][*row]["actions"].as_array().unwrap().len() - visible;
                    let painted = (rect.x..rect.right()).map(|x| buf[(x, rect.y)].symbol()).collect::<String>();
                    assert_eq!(painted, format!("+{hidden}"));
                    assert!(rect.x >= copies[0].x && rect.right() <= area.right());
                    assert!(hits.actions.iter().all(|(a, _, _)| !a.intersects(*rect)));
                }
            } else { assert!(!screen.contains('+')); assert_eq!(hits.actions.len(), 9); assert!(hits.action_overflows.is_empty()); }
        }
    }

    #[test]
    fn table_action_menu_preserves_existing_equivalents_and_input_without_changing_ordinary_rows() {
        let item = json!({"columns":["body"],"actions":[
            {"text":"copy","command":"client.copy","args":{"text":"body"}},
            {"text":"Edit","command":"fixture.edit","input":"New text","args":{"target":"source"}}],
            "menu":[{"label":"Copy original","command":"client.copy","args":{"text":"body"}}]});
        let menu = table_action_menu(&item).unwrap();
        assert_eq!(menu["menu"].as_array().unwrap().len(), 2);
        assert_eq!(menu["menu"][0]["label"], "Copy original");
        assert_eq!(menu["menu"][1]["label"], "Edit");
        assert_eq!(menu["menu"][1]["input"], "New text");
        assert_eq!(menu["menu"][1]["args"]["target"], "source");
        assert_eq!(item["menu"].as_array().unwrap().len(), 1, "publication is untouched");
        let mut ordinary = item.clone(); ordinary.as_object_mut().unwrap().remove("columns");
        assert!(table_action_menu(&ordinary).is_none(), "non-table menu policy is unchanged");
    }

    #[test]
    fn column_action_hits_exclude_gaps_suffixes_and_dropped_cells() {
        let value = Arc::new(serde_json::json!({"columns":[{"width":8},{"width":"fill"},{"width":8,"min_width":8,"priority":1}],
            "items":[{"id":"r","text":"fallback","columns":["wide 界","body","link"],"detail":"detail",
                "column_actions":[{"text":"One","command":"one"},null,{"text":"Three","command":"three"}]}]}));
        for width in [60, 18] {
            let area = Rect::new(3, 2, width, 6);
            let mut buf = Buffer::empty(Rect::new(0, 0, 70, 10));
            let mut st = State::default();
            let hits = render(&mut buf, area, &value, &mut st, true, &Palette::default(), &Icons::default(), None);
            assert_eq!(hits.column_actions.len(), if width == 60 { 2 } else { 1 });
            for (rect, row, _) in &hits.column_actions {
                assert_eq!(*row, 0); assert_eq!(rect.height, 1);
                assert!(rect.x >= area.x && rect.right() <= area.right());
                let detail = (area.x..area.right().saturating_sub(5)).find(|x|
                    (0..6).map(|i| buf[(*x + i, rect.y)].symbol().to_string()).collect::<String>() == "detail");
                if let Some(x) = detail { assert!(rect.right() <= x || rect.x >= x + 6); }
            }
            assert_eq!(hits.column_actions[0].0.width, 8);
        }
    }

    #[test]
    fn column_styles_colour_their_own_cells_only() {
        // pane-batch2 / agent-standard-coord: a tool row shows ✓ in ok and its target as a link, the rest plain.
        let v = Arc::new(json!({"requires":["child_table"], "items":[
            {"id":"g", "text":"Group", "expanded":true, "child_table":{"columns":[{"width":2},{"width":6},{"width":"fill"},{"width":5}]},
             "children":[{"id":"a","text":"fallback","columns":["✓","read","src/a.rs","20 B"],"column_styles":["ok",null,"link"]},
                         {"id":"b","text":"fallback","columns":["✗","bash","pwd","3 B"],"column_styles":["error"]}]}]}));
        let area = Rect::new(0, 0, 60, 4);
        let mut buf = Buffer::empty(area);
        let pal = Palette::default();
        render(&mut buf, area, &v, &mut State::default(), false, &pal, &Icons::new(None, false), None);
        let find = |y: u16, t: &str| (0..60u16).find(|&x| (0..t.chars().count() as u16).map(|i| buf[(x + i, y)].symbol().to_string()).collect::<String>() == t).unwrap();
        let (tick, read, path, size) = (find(1, "✓"), find(1, "read"), find(1, "src/a.rs"), find(1, "20 B"));
        assert_eq!(buf[(tick, 1)].fg, pal.ok);
        assert_eq!(buf[(read, 1)].fg, pal.text, "no style: the row's own");
        assert_eq!(buf[(path, 1)].fg, pal.link);
        assert!(buf[(path + 7, 1)].modifier.contains(Modifier::UNDERLINED));
        assert!(!buf[(path + 8, 1)].modifier.contains(Modifier::UNDERLINED), "only the cell's text");
        assert_eq!(buf[(size, 1)].fg, pal.text, "past the styles given");
        assert_eq!(buf[(find(2, "✗"), 2)].fg, pal.error);
        assert_eq!(buf[(find(2, "pwd"), 2)].fg, pal.text);
    }

    #[test]
    fn ordinary_panels_do_not_allocate_child_table_rows() {
        for v in [json!({"items":[{"text":"ordinary"}]}),
                  json!({"items":[{"text":"ignored", "child_table":17}]})] {
            let rows = super::rows(&v, &State::default());
            assert!(child_tables(&rows, 100, &Icons::default(), &State::default()).is_none());
        }
    }

    #[test]
    fn malformed_child_table_schema_preserves_readable_fallback() {
        for schema in [json!([null]), json!([17]), json!([{"width": 8}, false]), json!([]), json!("columns")] {
            let v = json!({"items":[{"text":"Group", "expanded":true,
                "child_table":{"columns":schema,"max_width":40},
                "children":[{"text":"readable fallback includes every cell", "columns":["read","target","done"]}]}]});
            let screen = draw(&v, &Icons::default(), 100);
            assert!(screen.iter().any(|l| l.contains("readable fallback includes every cell")), "{v}: {screen:?}");
        }
    }

    #[test]
    fn after_text_suffix_is_local_compact_and_narrow_rows_keep_the_right_layout() {
        let mut value = json!({"items":[{"text":"Activity · 1 tool","badges":[{"text":"✓ bash","style":"ok"}],
            "detail":"detail","actions":[{"text":"Table","command":"tools"}]}]});
        let icons = Icons::default();
        let right = draw(&value, &icons, 180);
        value["items"][0]["suffix_position"] = json!("after_text");
        let inline = draw(&value, &icons, 180);
        let line = inline.iter().find(|l| l.contains("Activity")).unwrap();
        assert!(line.find("[Table]").unwrap() < 60, "{line}");
        assert!(line.find("✓ bash").unwrap() < line.find("detail").unwrap());
        assert!(line.find("detail").unwrap() < line.find("[Table]").unwrap());
        assert_ne!(inline, right);
        let narrow = draw(&value, &icons, 24);
        value["items"][0]["suffix_position"] = json!("future");
        assert_eq!(draw(&value, &icons, 24), narrow);
        assert_eq!(draw(&value, &icons, 180), right, "unknown value keeps today's layout");
        let table = json!({"columns":[{"width":8},{"width":12}], "items":[
            {"text":"fallback","columns":["read","a"],"suffix_position":"after_text","actions":[{"text":"copy","command":"client.copy"}]},
            {"text":"fallback","columns":["read","longer"],"suffix_position":"after_text","actions":[{"text":"copy","command":"client.copy"}]}]});
        let table = draw(&table, &icons, 100);
        assert_eq!(table[0].find("[copy]"), table[1].find("[copy]"), "last padded cell keeps the action column aligned");
    }

    #[test]
    fn one_row_popup_height_keeps_facet_column_chrome_from_hiding_the_tool() {
        for width in [50, 120] {
            for toolbar in [false, true] {
                let mut value = json!({"facets":[{"key":"status","label":"Show"},{"key":"tool","label":"Tool"}],
                    "sorts":[{"key":"name","label":"name"}],
                    "columns":[{"label":"Tool","width":8},{"label":"What","width":"fill"}],
                    "items":[{"id":"t1","text":"fallback", "columns":["bash","visible-target"],
                              "facets":{"status":"completed","tool":"bash"}}]});
                if toolbar { value["toolbar"] = json!([{"text":"Toolbar","command":"test"}]); }
                let value = Arc::new(value);
                let mut state = State::default();
                let icons = Icons::default();
                let wanted = height(&value, &state, width, &icons);
                // draw_popup adds four outer lines, then removes borders and one top padding line.
                let area = Rect::new(0, 0, width, wanted + 1);
                let mut buffer = Buffer::empty(area);
                let hits = render(&mut buffer, area, &value, &mut state, true, &Palette::default(), &icons, None);
                let screen = (0..area.height).map(|y| (0..width).map(|x| buffer[(x,y)].symbol()).collect::<String>()).collect::<Vec<_>>().join("\n");
                assert!(screen.contains("visible-target"), "width={width}, toolbar={toolbar}, wanted={wanted}: {screen}");
                assert!(hits.rows.iter().any(|(_, i)| state.prepare_for(&value, SUPPORTED).rows[*i].id == "t1"), "tool remains clickable");
            }
        }
    }

    #[test]
    fn a_facet_with_no_items_keeps_its_controls_so_it_can_be_undone() {
        // The human's [Table] popup: choosing "failed 0" left only "(empty)", without the chips or headers, and no
        // way back but closing it.
        let v = Arc::new(json!({"facets":[{"key":"status","label":"Show"}],"sorts":[{"key":"name","label":"name"}],
            "columns":[{"label":"Tool","width":8},{"label":"What","width":"fill"}],
            "items":[{"text":"bash · pwd","columns":["bash","pwd"],"facets":{"status":"done"},"sort":{"name":"bash"}}]}));
        let mut st = State::default();
        st.facets.insert("status".into(), "failed".into());
        let wanted = height(&v, &st, 60, &Icons::new(None, false));
        let area = Rect::new(0, 0, 60, wanted);
        let mut buf = Buffer::empty(area);
        let hits = render(&mut buf, area, &v, &mut st, true, &Palette::default(), &Icons::new(None, false), None);
        let line = |y: u16| (0..60).map(|x| buf[(x, y)].symbol().to_string()).collect::<String>().trim_end().to_string();
        let screen: Vec<String> = (0..area.height).map(line).collect();
        assert!(screen[0].starts_with("Show:  All 1"), "the facet line stays: {screen:?}");
        assert!(!hits.facets.is_empty() && hits.sort.is_some(), "and can be clicked");
        assert!(screen.iter().any(|l| l.trim_start().starts_with("Tool")), "the headers stay: {screen:?}");
        assert!(screen.iter().any(|l| l.contains("Nothing matches this choice: pick All above")), "{screen:?}");
        // Choosing All again shows the row.
        st.facets.clear();
        let mut buf = Buffer::empty(Rect::new(0, 0, 60, 8));
        render(&mut buf, Rect::new(0, 0, 60, 8), &v, &mut st, true, &Palette::default(), &Icons::new(None, false), None);
        assert!((0..8).any(|y| (0..60).map(|x| buf[(x, y)].symbol().to_string()).collect::<String>().contains("pwd")));
    }

    #[test]
    fn facet_line_sort_chip_and_columns_are_drawn_and_hit() {
        let v=Arc::new(json!({"facets":[{"key":"kind","label":"Show"}],"sorts":[{"key":"name","label":"name"}],
            "columns":[{"label":"kind","width":8},{"label":"name","width":"fill"}],
            "items":[{"text":"command · agents.abort","columns":["command","agents.abort"],"facets":{"kind":"command"},"sort":{"name":"abort"},"badges":[{"text":"ok"}]},
                     {"text":"view · agents-*","columns":["view","agents-*"],"facets":{"kind":"view"},"sort":{"name":"agents"}}]}));
        let area=Rect::new(0,0,60,8);let mut buf=Buffer::empty(area);let mut st=State::default();
        let hits=render(&mut buf,area,&v,&mut st,true,&Palette::default(),&Icons::new(None,false),None);
        let line=|y:u16|(0..60).map(|x|buf[(x,y)].symbol().to_string()).collect::<String>().trim_end().to_string();
        assert!(line(0).starts_with("Show:  All 2 · command 1 · view 1"),"{}",line(0));
        assert!(line(0).contains("Sort:  given order ▾"),"{}",line(0));
        assert_eq!(hits.facets.len(),3);assert!(hits.sort.is_some());
        assert!(line(1).trim_start().starts_with("kind     name"),"header: {}",line(1));
        let (a,b)=(line(3),line(4));
        assert_eq!(a.find("agents.abort"),b.find("agents-*"),"columns align: {a} / {b}");
        assert!(a.ends_with("ok"),"badges stay at the right: {a}");
        // Without the features: plain text rows, no line.
        let plain=Arc::new(json!({"items":[{"text":"command · agents.abort","columns":["command","agents.abort"]}]}));
        let mut buf=Buffer::empty(area);render(&mut buf,area,&plain,&mut State::default(),true,&Palette::default(),&Icons::new(None,false),None);
        assert!((0..60).map(|x|buf[(x,0)].symbol().to_string()).collect::<String>().contains("command · agents.abort"));
    }

    #[test]
    fn narrow_panes_drop_low_priority_columns_before_squeezing_the_title() {
        let v=Arc::new(json!({"columns":[{"label":"extension","width":"fill","min_width":16},{"label":"id","priority":1},{"label":"kind","priority":2}],
            "items":[{"text":"Finished resource retention","columns":["Finished resource retention","retention","management"]}]}));
        let draw=|w:u16|{let area=Rect::new(0,0,w,4);let mut buf=Buffer::empty(area);render(&mut buf,area,&v,&mut State::default(),true,&Palette::default(),&Icons::new(None,false),None);
            (0..4).map(|y|(0..w).map(|x|buf[(x,y)].symbol().to_string()).collect::<String>()).collect::<Vec<_>>().join("\n")};
        let wide=draw(60);assert!(wide.contains("retention")&&wide.contains("management"),"{wide}");
        let narrow=draw(34);assert!(!narrow.contains(" retention ")&&narrow.contains("management")&&narrow.contains("Finished resource"),"{narrow}");
        let tight=draw(24);assert!(!tight.contains("management")&&tight.contains("Finished resource re"),"{tight}");
    }

    #[test]
    fn suppressing_footer_retains_scrolled_group_context() {
        let v=Arc::new(serde_json::json!({"list_footer":false,"items":[{"type":"header","text":"Group","expanded":true,
            "children":(0..20).map(|i|serde_json::json!({"text":format!("item {i}")})).collect::<Vec<_>>()}]}));
        let area=Rect::new(0,0,40,6);let mut buf=Buffer::empty(area);
        let mut st=State{sel:8,top:4,manual_scroll:true,..Default::default()};let mut hits=Hits::default();
        render_list(&mut buf,area,&v,&mut st,true,&Palette::default(),&Icons::default(),&mut hits,true,None);
        let first=(0..40).map(|x|buf[(x,0)].symbol()).collect::<String>();
        assert!(first.contains("Group"),"footer suppression must not remove sticky group context: {first}");
        assert!(!buf.content.iter().any(|cell|cell.symbol()=="Tab: details"));
    }

    #[test]
    fn declared_sort_default_is_first_show_only_and_first_true_wins() {
        let v=serde_json::json!({"pages":[{"title":"One","sorts":[{"key":"a","default":true},{"key":"b","default":true}],"items":[]},
            {"title":"Two","sorts":[{"key":"a","default":"future"},{"key":"b","default":true}],"items":[]}]});
        let mut st=State::default();st.keep_page(&v);assert_eq!(st.sort,Some(0));
        choose_sort(&v,&mut st,None);st.keep_page(&v);assert_eq!(st.sort,None,"given is a real local choice");
        st.page=1;st.keep_page(&v);assert_eq!(st.sort,Some(1));
        choose_sort(&v,&mut st,Some("a"));st.keep_page(&v);assert_eq!(st.sort,Some(0));
    }

    #[test]
    fn compact_controls_wrap_keep_selection_and_ignore_unknown_values() {
        let v=serde_json::json!({"compact_header":{"title":"Items"},"compact_facets":true,"list_footer":false,
            "facets":[{"key":"a","label":"Show"},{"key":"b","label":"Kind"},{"key":"c","label":"Category"}],
            "sorts":[{"key":"name","label":"Name ↑"}],"items":[
            {"id":"b","text":"beta","facets":{"a":"on","b":"runtime","c":"Agents"},"sort":{"name":"beta"}},
            {"id":"a","text":"alpha","facets":{"a":"off","b":"runtime","c":"Agents"},"sort":{"name":"alpha"}}]});
        let mut st=State::default();
        assert_eq!(compact_layout(&v,&st,80).iter().map(|c|c.1).collect::<Vec<_>>(),vec![0,0,1,1]);
        choose_sort(&v,&mut st,Some("name")); assert_eq!(super::rows(&v,&st)[st.sel].id,"b");
        choose_facet(&v,&mut st,"b",Some("runtime")); assert_eq!(super::rows(&v,&st)[st.sel].id,"b");
        choose_facet(&v,&mut st,"a",Some("off")); assert_eq!(super::rows(&v,&st)[st.sel].id,"a");
        let mut legacy=v.clone();legacy["compact_facets"]=serde_json::json!("future");
        assert!(compact_layout(&legacy,&st,80).is_empty());
        assert!(!facet_chips(&legacy,&st,80,&Palette::default()).is_empty());
    }

    #[test]
    fn compact_options_are_page_scoped_below_tabs_and_keep_one_count() {
        let v = Arc::new(serde_json::json!({"pages":[{"title":"Extensions",
            "compact_header":{"title":"Catalogue"},"compact_facets":true,"list_footer":false,
            "facets":[{"key":"kind","label":"Kind"}],"sorts":[{"key":"name","label":"Name ↑"}],
            "list_detail":{"requires":["list_detail"]},"items":[{"id":"a","text":"alpha",
            "facets":{"kind":"interface"},"detail_panel":{"title":"alpha","title_right":"running","title_right_style":"ok","items":[{"text":"purpose"}]}},
            {"id":"b","text":"beta","facets":{"kind":"interface"}}]}, {"title":"Interface","items":[{"text":"plain"}]}]}));
        for width in [80,184] {
            let area=Rect::new(0,0,width,24); let mut buf=Buffer::empty(area); let mut st=State::default();
            let hits=render(&mut buf,area,&v,&mut st,true,&Palette::default(),&Icons::default(),None);
            let line=|y| (0..width).map(|x|buf[(x,y)].symbol()).collect::<String>();
            assert!(line(0).contains("Extensions") && line(0).contains("Interface"));
            assert!(line(2).contains("Catalogue") && line(2).contains("Search /") && line(2).trim_end().ends_with('2'));
            assert!(line(3).contains("Kind: All ▾") && line(3).contains("Sort: given order ▾"));
            assert_eq!(hits.rows[0].0.y,4);
            assert!(!(0..24).any(|y|line(y).contains("Tab: details")));
            assert!((0..24).any(|y|line(y).contains("running")));
            st.page=1; let mut buf=Buffer::empty(area);
            render(&mut buf,area,&v,&mut st,true,&Palette::default(),&Icons::default(),None);
            assert!(!(0..24).any(|y|(0..width).map(|x|buf[(x,y)].symbol()).collect::<String>().contains("Catalogue")));
        }
    }

    #[test]
    fn list_detail_is_responsive_filterable_and_has_an_ordinary_list_fallback() {
        let value=Arc::new(json!({"list_detail":{"requires":["list_detail"]},"items":[{"type":"header","text":"Tools","expanded":true,"children":[
            {"text":"One","summary":"alpha","tags":["search-tag"],"detail_panel":{"title":"One detail","items":[{"type":"text","wrap":true,"focusable":true,"text":"This paragraph remains readable in a narrow panel."}]}},
            {"text":"Two","detail_panel":{"title":"Two detail","items":[]}}
        ]}]}));
        for width in [120,60] {let area=Rect::new(0,0,width,24);let mut buf=Buffer::empty(area);let mut st=State::default();
            let hits=render(&mut buf,area,&value,&mut st,true,&Palette::default(),&Icons::new(None,false),None);let detail=hits.detail_area.unwrap();
            if width==120{assert!(detail.x>0);assert_eq!(detail.y,0);}else{assert_eq!(detail.x,0);assert!(detail.y>0);}
            assert!(!hits.rows.is_empty());assert!(hits.detail.is_some());assert!(st.page_step>0);
        }
        let mut st=State{filter:"search-tag".into(),..Default::default()};let found=super::rows(&value,&st);assert_eq!(found.len(),2);assert_eq!(found[0].item["text"],"Tools");
        let area=Rect::new(0,0,120,24);let mut buf=Buffer::empty(area);render(&mut buf,area,&value,&mut st,true,&Palette::default(),&Icons::new(None,false),None);
        let text=(0..24).map(|y|(0..120).map(|x|buf[(x,y)].symbol()).collect::<String>()).collect::<Vec<_>>().join("\n");assert!(text.contains("1 of 2"));assert!(text.contains("One detail"));
        let mut plain=(*value).clone();plain.as_object_mut().unwrap().remove("list_detail");assert!(missing(&plain).is_empty());assert_eq!(super::rows(&plain,&State::default()).len(),3);
    }

    #[test]
    fn nested_ended_terminal_badge_survives_default_sidebar_width_and_current_gutter() {
        let mut value = json!({"items":[{"text":"Workspace", "expanded":true, "children":[
            {"text":"Tab", "expanded":true, "children":[
                {"text":"terminal-with-a-long-name", "icon":{"name":"terminal", "text":"›"}, "current_when":{"layout":"main"},
                 "badges":[{"text":"ended", "style":"dim", "priority":"status"}]}
            ]}
        ]}]});
        crate::ui_model::window::mark_current(&mut value, Some("main"));
        let value = Arc::new(value);
        // No declared badge icon means neutral clipping, never an invented blocked state.
        let fallback = "…";
        for icon_set in [Value::Null, json!({"glyphs":{"blocked":"?"}}),
            json!({"glyphs":{"blocked":"!!"}})] { for width in [28, 14] {
            let area = Rect::new(0, 0, width, 5);
            let mut buf = Buffer::empty(area);
            let palette = Palette::default();
            render(&mut buf, area, &value, &mut State::default(), true, &palette, &Icons::new(Some(&icon_set), false), None);
            let terminal = (0..area.width).map(|x| buf[(x, 2)].symbol()).collect::<String>();
            if width == 28 {
                assert!(terminal.contains("ended"), "nested status must precede name room: {terminal:?}");
                assert!(terminal.contains('…'), "the name, not status, truncates: {terminal:?}");
            } else {
                let dot = (0..width).rev().find(|x| buf[(*x, 2)].symbol() == fallback).expect("narrow status retains a one-cell icon");
                assert_eq!(buf[(dot, 2)].fg, palette.badge(Some("dim")).fg.unwrap());
            }
        } }
    }

    #[test]
    fn badge_priority_is_explicit_and_status_precedes_informational_badges() {
        let paint = |priority: Value, width| {
            let value = Arc::new(json!({"items":[{"text":"terminal-with-a-long-name", "badges":[
                {"text":"ended", "style":"dim", "priority":priority},
                {"text":"23 working", "style":"info"}
            ]}]}));
            let area = Rect::new(0, 0, width, 2);
            let mut buf = Buffer::empty(area);
            render(&mut buf, area, &value, &mut State::default(), true, &Palette::default(), &Icons::new(None, false), None);
            (0..width).map(|x| buf[(x, 0)].symbol()).collect::<String>()
        };
        let legacy = paint(Value::Null, 19);
        assert_eq!(legacy, paint(json!("future"), 19), "unknown priority preserves legacy packing");
        assert!(!legacy.contains("ended"));
        let status = paint(json!("status"), 19);
        assert!(status.contains("ended"), "status outranks trailing informational badges: {status:?}");
        assert!(!status.contains("working"));
        let wide = paint(json!("status"), 80);
        assert!(wide.find("ended").unwrap() < wide.find("working").unwrap(), "declared order remains intact");
    }

    #[test]
    fn relay124_layouts_only_condition_reserves_the_current_marker_gutter() {
        let mut value = json!({"items":[{"id":"group","text":"Group",
            "current_when":{"layouts":["child"]}}]});
        crate::ui_model::window::mark_current(&mut value, Some("child"));
        let area = Rect::new(0, 0, 24, 4);
        let mut buffer = Buffer::empty(area);
        render(&mut buffer, area, &Arc::new(value), &mut State::default(), false,
            &Palette::default(), &Icons::new(None, false), None);
        assert_eq!(buffer[(0, 0)].symbol(), "*");
        assert_eq!(buffer[(3, 0)].symbol(), "G", "the marker is outside the label");
    }

    #[test]
    fn current_marker_is_accent_not_a_second_selection_and_reserves_cells() {
        for width in [8, 48] { for style in [None, Some("bold"), Some("error")] { for themed in [false, true] {
            let mut value = json!({"items":[
                {"id":"node", "text":"node", "style":style, "current_when":{"layout":"main"}},
                {"id":"models", "text":"models", "current_when":{"layout":"elsewhere"}},
                {"id":"node-copy", "text":"node", "style":style, "current_when":{"layout":"main"}}
            ]});
            crate::ui_model::window::mark_current(&mut value, Some("main"));
            let value = Arc::new(value);
            let area = Rect::new(0, 0, width, 4);
            let mut palette = Palette::default();
            if themed { palette.selection = Some(Color::Blue); palette.selection_text = Some(Color::White); }
            for sel in [0, 1] {
                let mut buffer = Buffer::empty(area);
                let mut state = State::default();
                // Neutral selection now follows current. Marker/style independence is exercised
                // while the user is actively navigating; keep every original visual assertion.
                let mut initial = Buffer::empty(area);
                render(&mut initial, area, &value, &mut state, true, &palette, &Icons::new(None, false), None);
                state.begin_current_navigation();
                state.sel = sel;
                let hits = render(&mut buffer, area, &value, &mut state, true, &palette, &Icons::new(None, false), None);
                assert_eq!(buffer[(0, 0)].symbol(), "*");
                assert_eq!(buffer[(0, 2)].symbol(), "*", "the same current item has the same cue everywhere");
                assert_eq!(buffer[(0, 0)].fg, palette.accent);
                assert!(!buffer[(0, 0)].modifier.contains(Modifier::BOLD));
                assert_eq!(buffer[(0, 1)].symbol(), " ", "non-current reserves the same gutter");
                assert_eq!(buffer[(3, 0)].symbol(), "n");
                assert_eq!(buffer[(3, 1)].symbol(), "m");
                let expected = if sel == 0 && themed { Color::White } else { palette.style(style).fg.unwrap() };
                assert_eq!(buffer[(3, 0)].fg, expected, "current does not restyle the label");
                assert_eq!(buffer[(3, 0)].modifier.contains(Modifier::BOLD), style == Some("bold"));
                assert_eq!(buffer[(3, sel as u16)].modifier.contains(Modifier::REVERSED), !themed);
                assert!(hits.rows.iter().any(|(r, i)| *i == sel && r.x == 0), "marker gutter is clickable");
            }
        } } }
    }

    #[test]
    fn current_marker_keeps_wrapped_body_and_label_style_stable_across_layout_changes() {
        for kind in ["item", "text", "header"] {
            let source = json!({"items":[{"id":"place", "type":kind, "text":"workspace label", "wrap":true,
                "style":"bold", "current_when":{"layout":"main"}}]});
            let area = Rect::new(0, 0, 12, 8);
            let mut marked = source.clone();
            crate::ui_model::window::mark_current(&mut marked, Some("main"));
            let mut active = Buffer::empty(area);
            let mut other = Buffer::empty(area);
            let icons = Icons::new(None, false);
            render(&mut active, area, &Arc::new(marked), &mut State::default(), false, &Palette::default(), &icons, None);
            render(&mut other, area, &Arc::new(source), &mut State::default(), false, &Palette::default(), &icons, None);
            assert_eq!(active[(0, 0)].symbol(), "*");
            for y in 0..area.height { for x in 2..area.width { assert_eq!(active[(x, y)], other[(x, y)]); } }
        }
    }

    #[test]
    fn detail_group_headers_are_semantic_bold_and_remain_readable_when_scrolled() {
        let children=|prefix:&str,n:usize|(0..n).map(|i|json!({"text":format!("{prefix}{i}")})).collect::<Vec<_>>();
        let value=Arc::new(json!({"list_detail":{"requires":["list_detail"]},"items":[{"type":"header","text":"Alpha","expanded":true,"children":children("a",5)},{"type":"header","text":"Beta","expanded":true,"children":children("b",8)}]}));
        let area=Rect::new(0,0,120,8);let mut buffer=Buffer::empty(area);let mut state=State{sel:14,..Default::default()};let palette=Palette::default();
        render(&mut buffer,area,&value,&mut state,true,&palette,&Icons::new(None,false),None);
        assert_eq!(buffer[(0,0)].symbol(),"B");assert_eq!(buffer[(0,0)].fg,palette.accent);assert!(buffer[(0,0)].modifier.contains(Modifier::BOLD));
        let unsupported=json!({"list_detail":{"requires":["future-widget"]},"items":[{"text":"fallback"}]});
        assert!(!list_detail(&unsupported,&State::default()));assert!(missing(&unsupported).is_empty());
    }

    #[test]
    fn multiline_plain_text_selection_is_a_full_width_card() {
        let pal = Palette::default();
        let icons = Icons::new(None, false);
        for item in [
            serde_json::json!({"type":"text","focusable":true,"wrap":true,"text":"alpha beta gamma delta"}),
            serde_json::json!({"type":"text","focusable":true,"format":"markdown","text":"**alpha** beta\n\n- gamma"}),
        ] {
            let expected = if item["format"] == "markdown" { "alpha beta\n\n• gamma" } else { "alpha beta gamma delta" };
            let value = Arc::new(serde_json::json!({"items":[item]}));
            let area = Rect::new(0, 0, 14, 8);
            let mut idle = Buffer::empty(area);
            let idle_hits = render(&mut idle, area, &value, &mut State::default(), false, &pal, &icons, None);
            let mut selected = Buffer::empty(area);
            let hits = render(&mut selected, area, &value, &mut State::default(), true, &pal, &icons, None);
            assert!(hits.text.lines.len() > 1);
            assert_eq!(hits.text, idle_hits.text, "focus must not reflow the reply");
            for line in &hits.text.lines {
                let y = line.rect.y;
                for x in 0..area.width {
                    assert!(selected[(x, y)].modifier.contains(Modifier::REVERSED), "selection covers text and blank cells at {x},{y}");
                    assert_eq!(selected[(x, y)].symbol(), idle[(x, y)].symbol(), "selection adds no gutter or padding");
                }
            }
            let all = hits.text.selected(&super::super::scrollback::Selection {
                head: super::super::scrollback::Pos { row: hits.text.lines.len() - 1, col: u16::MAX },
                dragged: true, ..Default::default()
            });
            assert!(!all.contains('▎'), "no selection gutter remains");
            assert_eq!(all, expected, "selection must not replace or truncate body text");
        }
    }

    #[test]
    fn nested_passive_text_height_and_paint_include_indent_without_gutter() {
        let source = "aaaaaa bbbbb cccccc ddddd";
        for format in ["plain", "markdown"] {
            let child = json!({"type":"text","focusable":true,"wrap":true,"format":format,"text":source});
            let value = Arc::new(json!({"items":[{"text":"parent","expanded":true,"children":[child]}]}));
            let icons = Icons::new(None, false);
            let wanted = height(&value, &State::default(), 14, &icons);
            assert_eq!(wanted, 3, "parent plus two body lines at 14 - 2 indent, without a gutter");
            let area = Rect::new(0, 0, 14, wanted);
            let mut buf = Buffer::empty(area);
            let hits = render(&mut buf, area, &value, &mut State::default(), false, &Palette::default(), &icons, None);
            assert_eq!(hits.text.lines.len(), wanted as usize, "height and painter must agree, without a phantom scrollbar");
            let copied = hits.text.selected(&super::super::scrollback::Selection {
                anchor: super::super::scrollback::Pos { row: 1, col: 0 },
                head: super::super::scrollback::Pos { row: hits.text.lines.len() - 1, col: u16::MAX },
                dragged: true, ..Default::default()
            });
            assert_eq!(copied.split_whitespace().collect::<Vec<_>>().join(" "), source, "full copied body, {format}");
            if format == "plain" { assert_eq!(copied, source, "wrapped plain text keeps its copy joins"); }
            let drawn = (0..wanted).map(|y| (0..14).map(|x| buf[(x, y)].symbol()).collect::<String>()).collect::<Vec<_>>().join("\n");
            for word in source.split_whitespace() { assert!(drawn.contains(word), "missing {word} from {format}: {drawn}"); }

            let mut scrolled = Buffer::empty(Rect::new(0, 0, 14, 2));
            let mut state = State { manual_scroll: true, top: usize::MAX, ..Default::default() };
            render(&mut scrolled, Rect::new(0, 0, 14, 2), &value, &mut state, false, &Palette::default(), &icons, None);
            let tail = (0..2).flat_map(|y| (0..13).map(move |x| (x, y))).map(|p| scrolled[p].symbol()).collect::<String>();
            assert!(tail.contains("ddddd"), "the tail remains reachable with a real scrollbar");
        }
    }

    #[test]
    fn selected_text_cards_cover_fold_parent_indent_and_clipped_lines() {
        let icons = Icons::new(None, false);
        let mut themed = Palette::default();
        themed.selection = Some(themed.surface);
        themed.selection_text = Some(themed.text);
        for pal in [Palette::default(), themed] { for markdown in [false, true] {
            for variant in ["plain", "parent", "fold", "inline", "inline-one"] { for skip in [0, 1] {
                let mut item = json!({"id":"body","type":"text","focusable":true,"wrap":true,
                    "format":if markdown {"markdown"} else {"plain"},
                    "text":if markdown {"**Reply**\n\n| A | B |\n| --- | --- |\n| one | two |"} else {"alpha beta gamma delta\nsecond\nthird"}});
                if variant == "parent" { item["children"] = json!([{"text":"Child"}]); }
                if variant == "fold" || variant.starts_with("inline") { item["fold"] = json!(if variant == "inline-one" { 1 } else { 2 }); }
                if variant.starts_with("inline") { item["fold_style"] = json!("inline"); }
                let value = json!({"items":[{"text":"Outer","expanded":true,"children":[item]}]});
                let st = State::default();
                let r = super::rows(&value, &st)[1].clone();
                for open in [false, true] {
                    let height = if fold(&r.item).is_some() { block_lines(&r, 24, open).len() as u16 }
                        else { row_lines(&r, &st, 24, &icons) };
                    assert!(height > 0);
                    if skip >= height { continue; }
                    let row = Rect::new(2, 1, 24, height.saturating_sub(skip).min(4));
                    let area = Rect::new(0, 0, 28, 16);
                    let mut idle = Buffer::empty(area);
                    let mut idle_hits = Hits::default();
                    draw_row(&mut idle, row, &r, false, 0, 0, skip, &mut idle_hits, &pal, &icons, None, open);
                    let mut selected = Buffer::empty(area);
                    let mut hits = Hits::default();
                    draw_row(&mut selected, row, &r, true, 0, 0, skip, &mut hits, &pal, &icons, None, open);
                    assert_eq!(hits.text, idle_hits.text, "selection must not reflow or change copy cells");
                    for y in row.y..row.bottom() { for x in row.x..row.right() {
                        let cell = &selected[(x, y)];
                        assert_eq!(cell.symbol(), idle[(x, y)].symbol());
                        if let Some(bg) = pal.selected().bg { assert_eq!(cell.bg, bg, "{variant}, markdown={markdown}, open={open}, skip={skip}, {x},{y}"); }
                        else { assert!(cell.modifier.contains(Modifier::REVERSED), "full fallback selection: {variant}, markdown={markdown}, open={open}, skip={skip}, {x},{y}"); }
                    } }
                    assert_eq!(selected[(row.right(), row.y)], idle[(row.right(), row.y)], "fill stays inside row");
                    assert_eq!(selected[(row.x, row.bottom())], idle[(row.x, row.bottom())], "no padding line");
                }
            } }
        } }
    }

    #[test]
    fn folded_multiline_reply_with_one_visible_line_is_a_card() {
        let pal = Palette::default();
        let icons = Icons::new(None, false);
        for format in ["plain", "markdown"] {
            let value = json!({"items":[{"type":"text","focusable":true,"wrap":true,"format":format,
                "text":"first\n\nsecond","fold":1,"fold_style":"inline"}]});
            let st = State::default();
            let r = super::rows(&value, &st)[0].clone();
            assert_eq!(row_lines(&r, &st, 24, &icons), 1, "fold draws only the first body line");
            let row = Rect::new(0, 0, 24, 1);
            let mut buf = Buffer::empty(row);
            draw_row(&mut buf, row, &r, true, 0, 0, 0, &mut Hits::default(), &pal, &icons, None, false);
            assert!((0..row.width).all(|x| buf[(x, 0)].modifier.contains(Modifier::REVERSED)), "the whole multi-line body qualifies, even folded to one line");
        }
    }

    fn assert_single_line_text_selection_matches_before_card_fill(markdown: bool) {
        let icons = Icons::new(None, false);
        let mut themed = Palette::default();
        themed.selection = Some(themed.surface);
        for pal in [Palette::default(), themed] { for variant in ["plain", "parent", "inline"] {
            let mut item = json!({"type":"text","focusable":true,"wrap":true,
                "format":if markdown {"markdown"} else {"plain"},
                "text":if markdown {"**short**"} else {"short"}});
            if variant == "parent" { item["children"] = json!([{"text":"Child"}]); }
            if variant == "inline" { item["fold"] = json!(99); item["fold_style"] = json!("inline"); }
            let value = json!({"items":[item]});
            let r = super::rows(&value, &State::default())[0].clone();
            let area = Rect::new(0, 0, 24, 4);
            let row = Rect::new(2, 1, 20, 1);
            let mut selected = Buffer::empty(area);
            draw_row(&mut selected, row, &r, true, 0, 0, 0, &mut Hits::default(), &pal, &icons, None, false);
            // Pre-e64a05c3 selection semantics, with relay172's blank closed disclosure gutter.
            // Trailing blank cells are untouched, for both explicit selection colours and reverse fallback.
            let mut before_card_fill = Buffer::empty(area);
            let marker = if variant == "plain" { 0 } else { 2 };
            if marker > 0 { before_card_fill.set_string(row.x, row.y, "  ", pal.style(Some("control")).patch(pal.selected())); }
            let style = if markdown { pal.selected().add_modifier(Modifier::BOLD) }
                else if variant == "inline" { pal.style(Some("muted")).patch(pal.selected()) }
                else { pal.selected() };
            before_card_fill.set_string(row.x + marker, row.y, "short", style);
            assert_eq!(selected, before_card_fill, "one-line {variant}, markdown={markdown} must remain cell-for-cell unchanged");
        } }
    }

    #[test]
    fn single_line_plain_selection_matches_before_card_fill() {
        assert_single_line_text_selection_matches_before_card_fill(false);
    }

    #[test]
    fn single_line_markdown_selection_matches_before_card_fill() {
        assert_single_line_text_selection_matches_before_card_fill(true);
    }

    #[test]
    fn single_line_and_actionable_text_keep_their_selection_highlight() {
        let pal = Palette::default();
        let icons = Icons::new(None, false);
        for extra in [
            serde_json::json!({"text":"short"}),
            serde_json::json!({"command":"fixture.run"}),
            serde_json::json!({"actions":[{"text":"Run","command":"fixture.run"}]}),
            serde_json::json!({"menu":[{"text":"Run","command":"fixture.run"}]}),
        ] {
            let mut item = serde_json::json!({"type":"text","focusable":true,"wrap":true,"text":"alpha beta gamma delta"});
            item.as_object_mut().unwrap().extend(extra.as_object().unwrap().clone());
            let value = Arc::new(serde_json::json!({"items":[item]}));
            let area = Rect::new(0, 0, 14, 8);
            let mut idle = Buffer::empty(area);
            render(&mut idle, area, &value, &mut State::default(), false, &pal, &icons, None);
            let mut selected = Buffer::empty(area);
            render(&mut selected, area, &value, &mut State::default(), true, &pal, &icons, None);
            assert_ne!(selected[(0, 0)], idle[(0, 0)], "ordinary/actionable rows retain today's highlight");
            assert_ne!(selected[(0, 0)].symbol(), "▎");
        }
    }

    #[test]
    fn markdown_rows_and_bottom_pinned_rows_render() {
        let value=Arc::new(json!({"items":[
            {"type":"text","format":"markdown","text":"## Plan\nRun `x` and **go**\n- one\n- two"},
            {"text":"filler 1"},{"text":"filler 2"},{"text":"filler 3"},{"text":"filler 4"},{"text":"filler 5"},
            {"text":"Messages: 2 waiting","pin":"bottom"}]}));
        let area=Rect::new(0,0,30,10);let mut buf=Buffer::empty(area);let mut st=State::default();let pal=Palette::default();
        render(&mut buf,area,&value,&mut st,false,&pal,&Icons::new(None,false),None);
        let line=|y:u16|(0..29).map(|x|buf[(x,y)].symbol()).collect::<String>().trim_end().to_string();  // column 29: scrollbar
        assert_eq!(line(0),"Plan");assert_eq!(buf[(0,0)].fg,pal.heading);assert!(buf[(0,0)].modifier.contains(Modifier::BOLD));
        assert_eq!(line(2),"Run x and go");assert!(buf[(10,2)].modifier.contains(Modifier::BOLD));
        assert_eq!(line(3),"");assert_eq!(line(4),"• one");assert_eq!(line(5),"• two");
        assert_eq!(line(9).trim(),"Messages: 2 waiting","pinned at the bottom, never scrolled away");
        assert!(line(8).starts_with("──"));
        assert!((0..8).all(|y|!line(y).contains("Messages")));
    }

    #[test]
    fn extended_markdown_uses_palette_and_attributes_in_text_messages_and_folds() {
        let source = "#### _Heading_\n*Italic* [Docs](https://example.org) `Code`\n> Quote\n---\n| Header | `Code` |\n| --- | --- |\n| cell | [Docs](https://example.org) |";
        for item in [
            json!({"type":"text","format":"markdown","text":source}),
            json!({"type":"text","format":"markdown","text":source,"fold":99,"expanded":true}),
            json!({"type":"message","format":"markdown","title":"Pi","body":source}),
            json!({"type":"message","look":"card","format":"markdown","title":"Pi","body":source}),
        ] {
            let area = Rect::new(0, 0, 60, 30);
            let mut buf = Buffer::empty(area);
            let pal = Palette::default();
            render(&mut buf, area, &Arc::new(json!({"items":[item]})), &mut State::default(), false, &pal, &Icons::new(None, false), None);
            let find = |s: &str| -> (u16, u16) {
                (0..30).flat_map(|y| (0..60u16.saturating_sub(s.len() as u16)).map(move |x| (x, y)))
                    .find(|&(x, y)| (0..s.len() as u16).map(|i| buf[(x + i, y)].symbol()).collect::<String>() == s).unwrap()
            };
            let heading = find("Heading");
            assert_eq!(buf[heading].fg, pal.heading);
            assert!(buf[heading].modifier.contains(Modifier::BOLD | Modifier::ITALIC));
            assert!(buf[find("Italic")].modifier.contains(Modifier::ITALIC));
            let link = find("Docs");
            assert_eq!(buf[link].fg, pal.link);
            assert!(buf[link].modifier.contains(Modifier::UNDERLINED));
            assert_eq!(buf[find("Quote")].fg, pal.dim);
            assert_eq!(buf[find("Code")].fg, pal.muted);
            let header = find("Header");
            assert!(buf[header].modifier.contains(Modifier::BOLD));
            assert_eq!(buf[(header.0 - 1, header.1)].symbol(), " ", "outer padding, not a border");
            assert_eq!(buf[(header.0 + 7, header.1)].symbol(), "│");
            assert_eq!(buf[(header.0 + 7, header.1)].fg, pal.border);
            assert!(buf[(header.0 + 9, header.1)].modifier.contains(Modifier::BOLD), "header inline code is bold too");
            assert_eq!(buf[(header.0 - 1, header.1 + 1)].symbol(), "─");
            assert_eq!(buf[(header.0 - 1, header.1 + 1)].fg, pal.border);
        }
    }

    #[test]
    fn partial_wrapped_rows_scroll_without_underflow_or_losing_text() {
        let value=Arc::new(json!({"items":[{"type":"text","focusable":true,"wrap":true,"text":"one two three four five six seven eight nine ten"}]}));
        let mut st=State{top:2,manual_scroll:true,..Default::default()};let area=Rect::new(0,0,12,3);let mut buf=Buffer::empty(area);
        render(&mut buf,area,&value,&mut st,true,&Palette::default(),&Icons::new(None,false),None);assert!(st.top>0);assert!(buf[(0,0)].symbol()!=" ");
    }

    fn rows() -> Value {
        json!({"items": [
            {"text": "agent", "icon": {"name": ["working", "agent"], "nerd": "\u{f06a9}", "text": "◆"}},
            {"text": "repo", "icon": {"name": "repo", "text": "⎇"}},
            {"text": "plain", "icon": "x"},
            {"type": "chips", "chips": [{"text": "", "icon": {"name": "filter", "text": "/"}}, {"text": "all"}]},
        ]})
    }

    #[test]
    fn no_set_draws_as_before() {
        let lines = draw(&rows(), &Icons::new(None, false), 30);
        assert_eq!(lines[..4], [" ◆ agent", " ⎇ repo", " x plain", " /   all"]);
    }

    #[test]
    fn a_wide_set_keeps_text_aligned() {
        // The set has the state glyph and not `repo`: the repo row falls back but keeps the column.
        let icons = Icons::new(Some(&json!({"name": "emoji", "width": 2, "glyphs": {"working": "⏳", "filter": "🔍"}})), false);
        let lines = draw(&rows(), &icons, 30);
        let col = |l: &str, t: &str| l.find(t).map(|b| icons::width(&l[..b]));
        assert_eq!(col(&lines[0], "agent"), Some(4));
        assert_eq!(col(&lines[1], "repo"), Some(4));
        assert_eq!(col(&lines[2], "plain"), Some(4));
        assert!(lines[0].starts_with(" ⏳"));
        assert!(lines[3].starts_with(" 🔍"));
    }
}
