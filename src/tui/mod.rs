//! `vqro tui`: a client that renders workspace primitives. It holds no workspace behaviour (D17):
//! layout, views, menus, bindings and commands all come from the core and extensions. It owns only
//! mechanism (rendering, focus, mouse mechanics, menus drawn from `menu/*` entries, text prompts,
//! pickers) and recovery that must work when every extension is broken:
//!
//! Prefix: Ctrl-g (setting `doc/settings/tui.prefix`), or click the `vqro` badge. A menu lists every
//!   action; press its key or click it. Default keys: : commands · o/O next/previous pane · 1-9 tab
//!   · u undo · R reset layout · ! safe mode · q quit; the prefix twice sends it to the program.
//!   `binding/*` entries add keys and, with a higher `priority`, override these. Whatever the keymap,
//!   the menu keeps the recovery actions (commands, undo, reset, safe mode, quit).
//!
//! Mouse mechanics: click to focus, click tabs, drag borders (one layout change on release), wheel
//! scrollback, forwarding to programs that asked for the mouse. What other gestures mean comes from
//! bindings such as `{"key": "mouse.right", "where": "pane", "command": "client.menu"}`.
//! Client commands: `client.menu {where}`, `client.prefix`, `client.palette`, `client.focus {dir}`,
//! `client.tab {to}`, `client.layout {name?}`, `client.quit`, `client.none` (unbinds a key).
//!
//! Each window shows its own layout (workspace, `ui_model::window`): it opens on the shared `workspace/active`,
//! then follows only its own switches. Every command it invokes carries that layout in `args.context.layout`.

mod icons;
mod hints;
mod picker;
#[cfg(test)]
mod composer_boundary_tests;
#[cfg(test)]
mod hint_tests;
#[cfg(test)]
mod panel_hint_tests;
mod keys;
#[cfg(all(test, unix))]
mod word_delete_tests;
mod mouse;
mod panel;
mod panel_selection;
mod activation;
#[cfg(test)]
mod activation_tests;
#[cfg(test)]
mod action_identity_tests;
#[cfg(test)]
mod control_fence_tests;
#[cfg(test)]
mod binding_repeat_tests;
#[cfg(test)]
mod relay124_tests;
mod compose;
mod stack;
mod stack_input;
mod clip_buffer;
#[cfg(test)] mod stack_tests;
#[cfg(test)] mod stack_relay128_tests;
#[cfg(test)] mod relay102_tests;
#[cfg(test)] mod feature_tests;
#[cfg(test)] mod tiny_notice_tests;
#[cfg(test)] mod relay133_tests;
#[cfg(test)] mod relay138_tests;
#[cfg(test)] mod plan_3_tests;
#[cfg(test)] mod relay136b_fix_tests;
#[cfg(test)] mod scroll_anchor_tests;
#[cfg(test)] mod transcript_tests;
#[cfg(test)] mod relay174_scroll_clamp_tests;
#[cfg(test)] mod tab_strip_tests;
#[cfg(test)] mod recovery_screen_tests;
#[cfg(test)] mod toast_tests;
#[cfg(test)] mod stack_regressions;
mod probe;
mod emulator;
mod ghostty;
/// For `vqro-rex`: a Rex terminal's initial Ghostty snapshot as a VT repaint.
pub use ghostty::{snapshot_to_vt, Error as GhosttyError, SnapshotRepaint};
mod scrollback;
use emulator::{CursorShape, Effect, Emulator};
mod frame_budget;
#[cfg(any(windows, test))]
mod console_reader;
mod theme;

use std::collections::{BTreeSet, HashMap, HashSet};
use std::path::Path;
use std::sync::{Arc, Mutex};

use anyhow::Result;
use base64::Engine;
use crossterm::event::{Event, KeyCode, KeyEvent, KeyEventKind, KeyModifiers, MouseButton, MouseEvent, MouseEventKind};
use ratatui::buffer::Buffer;
use ratatui::layout::{Constraint, Layout, Position, Rect};
use ratatui::style::{Modifier, Style};
use ratatui::text::{Line, Span};
use ratatui::widgets::{Block, Borders, Clear, List, ListItem, ListState, Paragraph};
use ratatui::Frame;
use serde_json::{json, Value};
use tokio::sync::mpsc;

use crate::client;
use crate::rpc::{Incoming, Peer};
use crate::ui_model::recovery::{self, PrefixRow, SAFE_MODE_VIEW};
use crate::ui_model::window::{self, Settled, Window};
use crate::ui_model::workspace::{Change, Workspace};
use crate::ui_model::composer::{Composer, Editor, Outcome, edit_word_at_end};
use icons::Icons;
use theme::Palette;

const B64: base64::engine::GeneralPurpose = base64::engine::general_purpose::STANDARD;

/// Largest paste the client sends (after bracketed-paste markers). Bigger pastes are refused whole,
/// with a message; nothing is sent. Sent in ordered chunks of at most `PASTE_CHUNK` bytes (the core's
/// per-message input limit), each confirmed before the next.
const MAX_PASTE: usize = 4 * 1024 * 1024;
const PASTE_CHUNK: usize = crate::adapter::MAX_STREAM_CHUNK;
/// How long one chunk may keep meeting a full input queue (`overloaded`) before the paste stops.
/// How long after a `repeat` binding its key (or another `repeat` key) works without the prefix; each use renews it.
const REPEAT_WINDOW: std::time::Duration = std::time::Duration::from_millis(600);
const PASTE_STALL: std::time::Duration = std::time::Duration::from_secs(30);

/// What to send for a paste: the text, wrapped in bracketed-paste markers when the program asked for
/// them (DECSET 2004). Markers inside the text are removed so a paste can't end the bracket early.
fn paste_bytes(text: &str, bracketed: bool) -> Vec<u8> {
    if !bracketed {
        return text.as_bytes().to_vec();
    }
    let clean = text.replace("\x1b[201~", "").replace("\x1b[200~", "");
    let mut out = Vec::with_capacity(clean.len() + 12);
    out.extend_from_slice(b"\x1b[200~");
    out.extend_from_slice(clean.as_bytes());
    out.extend_from_slice(b"\x1b[201~");
    out
}

struct Term {
    resource: String,
    stream: Option<u64>,
    emu: Emulator,
    size: (u16, u16),
    attaching: bool,
    /// Identity of this attach attempt, including across removal and restoration of the same view/resource.
    attachment: u64,
    closed: Option<String>,
    retry_at: Option<std::time::Instant>,
    /// Extended key reporting the program asked for (kitty protocol, modifyOtherKeys), from its output.
    /// Kept across reattach: the program still has it set even though a repaint doesn't repeat it.
    modes: keys::KeyModes,
}

impl Term {
    /// Program output: to the emulator and the key-mode tracker.
    fn feed(&mut self, bytes: &[u8]) {
        self.modes.feed(bytes);
        self.emu.process(bytes);
    }

    fn close(&mut self, reason: String) {
        self.stream = None;
        self.attaching = false;
        self.closed = Some(reason);
        self.retry_at = Some(std::time::Instant::now() + std::time::Duration::from_secs(1));
    }

    fn can_attach(&self, live: bool, now: std::time::Instant) -> bool {
        live && self.stream.is_none() && !self.attaching && self.retry_at.is_none_or(|at| now >= at)
    }

    fn begin_attach(&mut self) {
        self.attaching = true;
        self.closed = None;
        // A gap invalidates the emulator's state. Only the backend's new attach/history repaint can
        // restore it; never concatenate an old partial escape sequence with a fresh stream.
        self.emu = self.emu.fresh();
    }
}

enum Overlay {
    Prefix { sel: usize },
    Palette { query: String, sel: usize },
    /// A menu built from `menu/*` entries for a place (pane, tab, ...), at the pointer.
    /// `query` filters it once it is long (see `SEARCHABLE`); `sel` indexes the filtered rows.
    /// `mouse`: opened by a click (a right-click menu), so it shows no "type to filter" line until something is
    /// typed (human feedback batch 5: right-click menus are for the mouse).
    Menu { items: Vec<Item>, ctx: Value, sel: usize, at: Position, query: String, mouse: bool, title: Option<String>, description: Option<String> },
    /// One line of text for an item that declared `input`.
    Input { prompt: String, text: String, item: Item, ctx: Value, multi: Option<Editor> },
    /// Choose a resource for an item that declared `pick: "resource"`. Filtered like `Menu`.
    Pick { sel: usize, item: Item, ctx: Value, query: String },
    /// An extension's view shown on top, at its request (never a terminal).
    Popup { view: String, width: u16, ctx: Value },
}

trait ClonePopup {
    fn clone_popup(&self) -> Option<Overlay>;
}

impl ClonePopup for Option<Overlay> {
    fn clone_popup(&self) -> Option<Overlay> {
        match self {
            Some(Overlay::Popup { view, width, ctx }) => Some(Overlay::Popup { view: view.clone(), width: *width, ctx: ctx.clone() }),
            _ => None,
        }
    }
}

/// A runnable menu item or binding.
#[derive(Clone)]
struct Item {
    label: String,
    /// Client-local declaration identity, preserved through prompts/pickers, never a wire argument.
    control: Option<String>,
    /// Optional display-only help, never part of invocation equality or arguments.
    hint: Option<String>,
    /// Trusted client-local origin, not producer metadata or part of invocation equality.
    option_picker: bool,
    /// Logical owner, resolved against each fresh frame rather than captured pixels.
    option_anchor: Option<Arc<picker::Anchor>>,
    /// Drawn before the label where items are shown (status bar, tab bar, menus); see `icons.rs`.
    icon: Value,
    /// Draw the icon right after the label instead (a compact `+◆` button).
    icon_after: bool,
    command: String,
    args: Value,
    input: Option<String>,
    pick: Option<String>,
    /// For status items: take the label (and style) from this view's live content.
    view: Option<String>,
    /// Explicit initial input text: a string, or {context: field} read from invocation context.
    prefill: Value,
    /// For status items: take the label from this window's context (`layout`, `layout_title`).
    label_context: Option<String>,
    /// A multi-line prompt (feature multiline), and its size limit in bytes.
    multiline: bool,
    max_bytes: Option<u64>,
    /// Menus draw a thin rule where consecutive items' `group` differs (e.g. a pane's own items, then an agent's).
    group: Option<String>,
    /// Keep an option declaration intact through menu/inline/cell activation.
    options: Option<Value>,
    /// Client-local overflow continuation: exact originating pane and captured title action, not an index.
    title_action: Option<(String, Value)>,
}


impl Item {
    /// Equal activation, even when two menu scopes describe it with different chrome.
    fn same_action(&self, other: &Self) -> bool {
        !self.command.is_empty() && self.command == other.command && self.args == other.args
            && self.input == other.input && self.pick == other.pick && self.prefill == other.prefill
            && self.multiline == other.multiline && self.max_bytes == other.max_bytes
            && option_action(&self.options) == option_action(&other.options) && self.title_action == other.title_action
    }

    fn from_entry(v: &Value) -> Item {
        Item {
            label: v["label"].as_str().unwrap_or("").to_string(),
            control: v["id"].as_str().map(String::from),
            hint: hints::text(&v["hint"]),
            option_picker: false,
            option_anchor: None,
            options: v["options"].is_array().then(||v.clone()),
            title_action: None,
            icon: v["icon"].clone(),
            icon_after: v["icon_after"].as_bool().unwrap_or(false),
            command: v["command"].as_str().unwrap_or("").to_string(),
            args: v["args"].clone(),
            input: v["input"].as_str().map(String::from),
            pick: v["pick"].as_str().map(String::from),
            view: v["view"].as_str().map(String::from),
            prefill: v["prefill"].clone(),
            label_context: v["label_context"].as_str().map(String::from),
            multiline: v["multiline"] == true,
            max_bytes: v["max_bytes"].as_u64(),
            group: v["group"].as_str().map(String::from),
        }
    }
}

/// Ignore only the new display-only hints, never a `hint` key inside an actual value/args payload.
fn option_action(options: &Option<Value>) -> Option<Value> {
    let mut value = options.clone()?;
    if let Some(object) = value.as_object_mut() { object.remove("hint"); }
    if let Some(options) = value["options"].as_array_mut() {
        for option in options { if let Some(object) = option.as_object_mut() { object.remove("hint"); } }
    }
    Some(value)
}

/// The exact client-local draft a command reply belongs to (including a detail pane's owner).
struct ComposerSend { key: String, row: String, text: String, send_id: u64, detail_for: Option<String>, queued: bool }

const COMPOSER_UNKNOWN: &str = "Outcome unknown — not resent";

enum Msg {
    Attached { connection: u64, attachment: u64, view: String, resource: String, size:(u16,u16), result: Result<u64, String> },
    Resized {connection:u64,view:String,stream:u64,size:(u16,u16),request:u64,result:crate::rpc::RpcResult},
    Info(String),
    /// A command finished: say so unless something newer took the status line.
    Done(String),
    /// Apply reply hints and composer completion together, fenced to the originating connection.
    CommandReply { connection: u64, name: String, ctx: Value, composer: Option<ComposerSend>, resize: Option<ResizePreview>, result: crate::rpc::RpcResult },
    ControlCommandReply { command: u64, reply: Box<Msg> },
    Snapshot { generation: u64, result: crate::rpc::RpcResult },
    ClearOverrides,
    /// A command's reply asked this client to show a view as a popup, optionally revealing a row.
    Popup { view: String, width: u16, ctx: Value, reveal: Option<String> },
    ClosePopup,
    /// A command's reply (or this window's reset) asked this window to show a layout.
    ShowLayout(String),
    /// A stream's ordered input sender found its queue empty after `n` items: if nothing was queued
    /// since, its input can go direct again.
    InputIdle { connection: u64, view: String, stream: u64, done: u64, epoch: u64 },
}

/// Where things were drawn last frame, for mouse hit-testing.
#[derive(Default)]
struct Hit {
    source: (Option<String>, Option<u64>),
    viewports: HashMap<String, stack::Viewport>,
    stacks: Vec<stack::ContainerHit>,
    leaves: Vec<(String, Rect, Rect)>,
    /// Layout path of each leaf, aligned with `leaves`.
    leaf_paths: Vec<Vec<usize>>,
    tabs: Vec<(Vec<usize>, usize, Rect)>,
    tab_overflows: Vec<(Vec<usize>, Rect)>,
    /// Clickable menu items drawn inline (tab bar, status bar), with their context.
    buttons: Vec<(Rect, Item, Value)>,
    dividers: Vec<Divider>,
    badge: Rect,
    status: Rect,
    /// Panel hit areas by panel key (view id, or "@popup").
    panels: HashMap<String, panel::Hits>,
    terminals_ready: HashSet<String>,
    input_epochs: HashMap<String,u64>,
    /// A panel's `title_actions` drawn in its frame: (where, the panel's view, the action).
    title_actions: Vec<(Rect, String, Value)>,
    overlay: Option<(Rect, Rect, usize)>,
    /// When a menu draws group rules: which item each line of the list is (`None`: a rule).
    overlay_lines: Vec<Option<usize>>,
    overlay_hint: Option<Rect>,
    /// Picker explanation cells and ? marks focus an option but never choose it.
    overlay_option_hints: Vec<(Rect, usize)>,
}

#[derive(Clone)]
struct Divider {
    path: Vec<usize>,
    index: usize,
    side_by_side: bool,
    parent: Rect,
    children: Vec<Rect>,
}

/// Small buffer-backed painter also usable for a clipped logical child viewport.
struct Paint<'a>(&'a mut Buffer);
impl Paint<'_> {
    fn buffer_mut(&mut self) -> &mut Buffer { self.0 }
    fn render_widget(&mut self, widget: impl ratatui::widgets::Widget, area: Rect) { widget.render(area,self.0); }
}

#[derive(Debug)]
struct ResizePreview {
    generation: u64,
    layout: String,
    target: ResizeTarget,
    /// Raw applies retain geometry until their committed layout event (or a no-op reply).
    await_layout: bool,
}

#[derive(Debug, Clone)]
enum ResizeTarget {
    Split(Vec<usize>),
    Collection(String, String),
}

struct Drag {
    div: Divider,
    sizes: Vec<u16>,
    moved: bool,
    source: (Option<String>, Option<u64>), // the layout/version whose geometry was captured at press
}

/// A left press on a tab chip, for the `mouse.drag` tab gesture: (tab group path, tab index).
type TabPress = (Vec<usize>, usize);

struct App {
    peer: Peer,
    tx: mpsc::UnboundedSender<Msg>,
    /// The renderer-independent model: the workspace cache and its contributions.
    ws: Workspace,
    /// Safe-mode chooser choices not applied yet (this client's UI state).
    safe_selected: BTreeSet<String>,
    /// This connection resolved no owner at hello; cache refreshes cannot retag it.
    owner_unset: bool,
    /// Exact connection attribution from hello, to suppress this window's own layout notice.
    actual_author: Option<String>,
    terms: HashMap<String, Term>,
    stream_view: HashMap<u64, String>,
    early: HashMap<u64, Vec<Vec<u8>>>,
    early_closed: HashMap<u64, String>,
    /// The stream last typed into and when: its output right after is an echo, drawn at once (`echo`).
    typed: Option<(u64, std::time::Instant)>,
    leaves: Vec<String>,
    focus: usize,
    overlay: Option<Overlay>,
    /// One outstanding choice per popup occurrence; never replayed on timeout or reconnect.
    pending_controls: HashMap<u64, activation::PendingControl>,
    next_control_command: u64,
    popup_generation: u64,
    action_depth: usize,
    action_id: Option<String>,
    keymap_dispatch: bool,
    picker_hints: hints::State,
    picker_blocked: bool,
    /// Client-side panel state (selection, expansion, page, filter, scroll) by panel key.
    pstate: HashMap<String, panel::State>,
    /// Panel key whose filter is being typed in the status bar.
    filtering: Option<String>,
    /// The filter being typed applies to the panel's detail pane, not its list.
    filter_detail: bool,
    /// A transient notification: text, style, until.
    toast: Option<(String, Option<String>, std::time::Instant)>,
    /// When each view last showed a bell notice (rate limit).
    bells: HashMap<String, std::time::Instant>,
    /// Text selected in terminal views (by mouse), and the view a selecting drag is in.
    selections: HashMap<String, scrollback::Selection>,
    selecting: Option<String>,
    /// Panel text gestures defer activation until release, so a drag never runs a row command.
    panel_selections: HashMap<String, panel_selection::Selected>,
    panel_press: Option<(String, String, Position, Value)>,
    last_panel_press: Option<(std::time::Instant, String, String, bool, scrollback::Pos, u8)>,
    /// The last left press in a terminal: when, where and how many in a row (double and triple clicks).
    last_press: Option<(std::time::Instant, String, scrollback::Pos, u8)>,
    /// The clock multi-click detection reads: real time, or one frozen instant in unit tests, where a loaded host can
    /// take longer than the double-click window between two simulated presses.
    input_clock: Option<std::time::Instant>,
    scroll_mode: Option<ScrollMode>,
    /// Nesting of panel key/click handling: only the outermost reports lazy rows opened or closed (`fire_toggles`).
    toggle_depth: usize,
    /// Engine fallbacks already reported (each reason once per session).
    engine_notes: HashSet<String>,
    /// A popup whose view hasn't arrived yet: view, width, context, deadline and optional reveal row.
    pending_popup: Option<(String, u16, Value, std::time::Instant, Option<String>)>,
    pending_popup_reveal: Option<(String, Value)>, // popup view and reveal args; no deadline
    /// The cursor shape the focused terminal's program asked for, and the one last sent to the outer terminal.
    cursor_style: CursorShape,
    cursor_sent: CursorShape,
    frame_cursor: Option<(u16, u16)>,
    /// Merged immutable panel values; invalidate only on this view's entry/live update or snapshot.
    panel_values: Mutex<stack_input::Cache<Arc<Value>>>,
    panel_effective: Mutex<stack_input::Cache<stack::Effective>>,
    panel_input_models: Mutex<stack_input::Cache<Value>>,
    panel_revision: u64,
    panel_revisions: Mutex<HashMap<String,u64>>,
    panel_dependencies: Mutex<HashMap<String, HashSet<String>>>,
    hit: Hit,
    spinner: crate::ui_model::spinner::Clock,
    drag: Option<Drag>,
    resize_generation: u64,
    collection_overrides: HashMap<(String, String), u16>,
    stacks: HashMap<String, stack::State>,
    occurrences: HashMap<String, stack::Occurrence>,
    occurrence_generations: HashMap<String,u64>,
    plain_occurrence_claims: HashMap<String,String>,
    retired_inputs: HashSet<String>,
    stack_title: Option<(String,String)>,
    stack_drag: Option<stack::Resize>,
    pointer: Option<Position>,
    overrides: HashMap<Vec<usize>, Vec<u16>>,
    mouse_owner: Option<String>,
    mouse_on: bool,
    /// A popup waiting under a menu, prompt or picker opened from it; it comes back when that closes.
    under: Option<Overlay>,
    /// Streams with a paste in progress: all their input goes through this ordered sender until idle.
    input_queues: HashMap<String, (mpsc::UnboundedSender<Vec<u8>>, u64)>,
    input_tasks: HashMap<String, tokio::task::JoinHandle<()>>,
    input_fences: HashMap<String,Arc<std::sync::atomic::AtomicU64>>,
    terminal_sizes: HashMap<String,stack_input::SizeQualification>,
    next_terminal_resize:u64,
    next_attachment: u64,
    next_composer_send: u64,
    composer_closed: Option<String>,
    /// Each terminal view's current stream, shared with paste senders so a paste interrupted by a
    /// reattach (a gap ends a stream) continues on the view's new stream.
    view_streams: Arc<Mutex<HashMap<String, u64>>>,
    /// The pane shown alone (`client.zoom`): this window's presentation only, never workspace state.
    zoomed: Option<String>,
    zoom_return: Option<HashMap<String,stack::ReturnState>>,
    /// The focused view composer `autofocus` last looked at (it acts once per focus change).
    autofocused: Option<String>,
    /// The layout (workspace) this window shows: window state, never workspace state (`ui_model::window`).
    window: Window,
    /// Focus this view on the next draw (after leaving zoom the leaves are recomputed).
    pending_focus: Option<String>,
    pending_view_focus: Option<(Value,Value)>,
    normal_visible: HashSet<String>,
    /// A tab chip pressed with the left button, while a `mouse.drag` tab gesture is bound.
    tab_press: Option<TabPress>,
    /// After a `repeat` binding ran from the prefix: until this instant, a key with a `repeat` binding runs again
    /// without the prefix (tmux's `-r`); any other key ends it and goes where it would have.
    repeat_until: Option<std::time::Instant>,
    /// The terminal whose selecting press had Ctrl: released without a drag over a link, it runs `mouse.link`.
    link_click: Option<String>,
    /// The focused view at the last draw, and the one focused before it (`client.focus {dir: "last"}`).
    focus_now: Option<String>,
    focus_last: Option<String>,
    /// What each resource reported when its tab was last shown (`ui_model::tabbar::seen_of`), for tab marks.
    seen: HashMap<String, Value>,
    /// The terminal speaks the kitty keyboard protocol; used only while the prefix menu is open.
    kbd_enhance: bool,
    /// Modifiers held after the prefix (reported only with keyboard enhancement), shown live.
    held: KeyModifiers,
    message: String,
    #[cfg(test)]
    copied: Vec<u8>,
    /// Synchronous submission barrier for tests: records even command tasks not yet polled by Tokio.
    #[cfg(test)]
    command_submissions: Vec<(String, Value)>,
    /// A native hint template; only its key ids are formatted, never arbitrary message text.
    key_hint: Option<(String, String, String)>,
    quit: bool,
    connected: bool,
    connection: u64,
    /// Incremented on snapshot requests and disconnects to fence late replies.
    generation: u64,
    resyncing: bool,
    buffered: Vec<Value>,
    buffered_bytes: usize,
    recovery_only: bool,
    retry_snapshot: Option<std::time::Instant>,
    snapshot_retries: u32,
}

/// The installed binary's identity, to notice a reinstall.
fn exe_stamp() -> Option<(std::path::PathBuf, std::time::SystemTime)> {
    let exe = client::executable_path().ok()?;
    let modified = std::fs::metadata(&exe).ok()?.modified().ok()?;
    Some((exe, modified))
}

type Connection = (Peer, crate::rpc::IncomingReceiver, Value);

fn cover_panel_spinners(panels: &mut HashMap<String, panel::Hits>, area: Rect) {
    for hits in panels.values_mut() { hits.cover_spinners(area); }
}

enum UiInput {
    Incoming(Option<Incoming>),
    Message(Msg),
    Key(Event),
    Reconnected(Connection),
    Tick,
    Spinner,
    Frame,
    Closed,
}

/// Drain a bounded burst of queued wheel input before painting once. Keep every delta (including
/// terminal mouse forwarding) and preserve the first non-wheel event in order; never eat a release.
fn wheel_batch(first: Event, keys: &mut mpsc::UnboundedReceiver<Event>, pending: &mut Option<Event>) -> Vec<Event> {
    let wheel = |event: &Event| match event {
        Event::Mouse(m) if matches!(m.kind, MouseEventKind::ScrollUp | MouseEventKind::ScrollDown) => Some(*m),
        _ => None,
    };
    let mut batch = vec![first];
    let Some(direction) = wheel(&batch[0]) else { return batch };
    for _ in 1..64 {
        let Ok(event) = keys.try_recv() else { break };
        // Draw/clamp before a direction or target changes. Otherwise Down past the end
        // followed by Up could cancel against an unclamped, out-of-range scroll position.
        if wheel(&event) != Some(direction) { *pending = Some(event); break; }
        batch.push(event);
    }
    batch
}

/// A captured resize needs the latest pending pointer, not a full frame for every packet.
/// Drain only the queue snapshot and stop before any release/key/gesture boundary.
fn resize_drag_latest(mut latest: Event, keys: &mut mpsc::UnboundedReceiver<Event>, pending: &mut Option<Event>) -> Event {
    let modifiers = match latest {
        Event::Mouse(m) if m.kind == MouseEventKind::Drag(MouseButton::Left) => m.modifiers,
        _ => return latest,
    };
    for _ in 0..keys.len() {
        let Ok(next) = keys.try_recv() else { break };
        if !matches!(next, Event::Mouse(m) if m.kind == MouseEventKind::Drag(MouseButton::Left) && m.modifiers == modifiers) {
            *pending = Some(next);
            break;
        }
        latest = next;
    }
    latest
}

/// In particular, a pending reconnect must never take the key receiver out of this select.
async fn next_input(
    app: &App,
    incoming: &mut crate::rpc::IncomingReceiver,
    messages: &mut mpsc::UnboundedReceiver<Msg>,
    keys: &mut mpsc::UnboundedReceiver<Event>,
    reconnecting: &mut Option<tokio::task::JoinHandle<Connection>>,
    redraw: Option<std::time::Instant>,
) -> Result<UiInput> {
    let maintenance = app.maintenance_deadline();
    Ok(tokio::select! {
        biased;
        Some(ev) = keys.recv() => UiInput::Key(ev),
        _ = tokio::time::sleep_until(tokio::time::Instant::from_std(redraw.unwrap_or_else(std::time::Instant::now))), if redraw.is_some() => UiInput::Frame,
        result = async { reconnecting.as_mut().unwrap().await }, if reconnecting.is_some() => UiInput::Reconnected(result?),
        _ = tokio::time::sleep_until(tokio::time::Instant::from_std(maintenance.unwrap_or_else(std::time::Instant::now))), if maintenance.is_some() => UiInput::Tick,
        _ = tokio::time::sleep_until(tokio::time::Instant::from_std(app.spinner.deadline.unwrap_or_else(std::time::Instant::now))), if app.spinner.deadline.is_some() => UiInput::Spinner,
        // An absolute deadline ahead of incoming events cannot be reset/starved by a storm.
        _ = tokio::time::sleep_until(tokio::time::Instant::from_std(app.retry_snapshot.unwrap_or_else(std::time::Instant::now))), if app.retry_snapshot.is_some() => UiInput::Tick,
        Some(m) = messages.recv() => UiInput::Message(m),
        m = incoming.recv(), if app.connected => UiInput::Incoming(m),
        else => UiInput::Closed,
    })
}

fn recovery_snapshot(hello: &Value, notice: &str) -> Value {
    json!({"epoch":hello["epoch"], "seq":hello["seq"], "recovery_only":true,
        "recovery_notice":format!("RECOVERY ONLY: {notice}; use undo/safe mode or CLI apply/delete, then retry"),
        "entries":{}, "resources":[], "live":{},
        "commands":crate::core::BUILTINS.iter().map(|(name,title)| json!({"name":name,"title":title,"available":true,"owner":"core"})).collect::<Vec<_>>()})
}

/// How long after typing into a stream its output counts as the key's echo (drawn at once). Beyond it,
/// output is background and coalesced to the frame budget, so a program streaming after Enter can't
/// make every chunk a frame.
const ECHO_WINDOW: std::time::Duration = std::time::Duration::from_millis(100);

const SNAPSHOT_TIMEOUT: std::time::Duration = std::time::Duration::from_secs(5);

fn snapshot_transient(error: &crate::rpc::RpcError) -> bool {
    matches!(error.kind(), "overloaded" | "unavailable" | "timeout")
}

/// Bounded exponential backoff with independent jitter: 0.5–3 seconds, never a hot retry loop.
fn snapshot_retry_delay(attempt: u32) -> std::time::Duration {
    let base = 250_u64 << attempt.clamp(1,3);
    let mut bytes = [0; 8];
    let _ = getrandom::fill(&mut bytes);
    std::time::Duration::from_millis(base + u64::from_ne_bytes(bytes) % (base / 2 + 1))
}

async fn snapshot_for_client(peer: &Peer, hello: &Value) -> Result<Value> {
    let result:Result<Value>=match peer.call_with_timeout("workspace.snapshot", Value::Null, SNAPSHOT_TIMEOUT).await {
        Ok(snapshot) => Ok(snapshot),
        Err(error) if error.kind() == "too_large" => Ok(recovery_snapshot(hello, &error.message)),
        Err(error) if snapshot_transient(&error) => {
            let mut snap = recovery_snapshot(hello, &error.message);
            snap["recovery_notice"] = json!(format!("core busy: {error}; retrying snapshot (input is not replayed)"));
            snap["retry_snapshot"] = json!(true);
            Ok(snap)
        }
        Err(error) => Err(error.into()),
    };
    result.map(|mut snap|{
        snap["client_owner_unset"]=json!(hello["owner_unset"].as_bool().unwrap_or(false));
        snap["client_actual_author"]=hello["actual_author"].clone();
        snap
    })
}

/// This client's `hello`: name, build, profiles and the panel features it renders (D29).
fn hello_params() -> Value {
    let mut hello=crate::ui_model::hello("tui", client::build_stamp(), crate::ui_model::PROFILES, panel::SUPPORTED);
    hello["identity"]=match std::env::var("VQRO_PRINCIPAL").ok().filter(|id|id!=crate::principal::UNDECLARED){Some(principal)=>json!({"kind":"principal","principal":principal}),None=>json!({"kind":"owner"})};
    hello
}

/// Carries a window's shown layout across its re-exec into a new build (read only at start).
const LAYOUT_ENV: &str = "VQRO_TUI_LAYOUT";

pub async fn run(socket: &Path) -> Result<()> {
    let started_as = exe_stamp();
    let mut reexec = false;
    let (peer, mut incoming, hello) = client::connect_with(socket, hello_params()).await?;
    let snap = snapshot_for_client(&peer, &hello).await?;
    let seq = snap["seq"].as_u64().unwrap_or(0);
    let (tx, mut rx) = mpsc::unbounded_channel();
    let mut app = App::new(peer.clone(), tx);
    // A UI restarting into a new build keeps showing its window's workspace.
    app.window.pinned = std::env::var(LAYOUT_ENV).ok().filter(|s| !s.is_empty());
    app.load(&snap);
    if let Some(notice)=snap["recovery_notice"].as_str() {app.message=notice.into();}
    else if app.owner_unset {app.message=crate::principal::OWNER_NOTICE.into();}
    else {app.set_key_hint("click vqro or press ", &app.prefix(), " for the menu");}
    peer.call("events.subscribe", json!({"from": seq, "epoch": snap["epoch"], "partial_resources": true})).await?;

    let mut terminal = ratatui::init();
    // Asked before the input thread starts reading: the query reads the terminal's reply.
    app.kbd_enhance = crossterm::terminal::supports_keyboard_enhancement().unwrap_or(false);
    keys::set_shift_enter_reported(app.kbd_enhance);
    let restore_hook = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |info| {
        keys::enhance(keys::Enhance::Off);
        restore_hook(info)
    }));
    let (key_tx, mut keys) = mpsc::unbounded_channel();
    #[cfg(windows)]
    let mut console_reader = console_reader::ConsoleReader::start(move |timeout| {
        // poll(true) guarantees the next read will not block; this thread is the sole reader.
        // Bounded polling lets shutdown join even when no console event arrives.
        if crossterm::event::poll(timeout)? {
            key_tx.send(crossterm::event::read()?).map_err(|_| std::io::Error::other("console event receiver closed"))?;
        }
        Ok(())
    });
    #[cfg(unix)]
    std::thread::spawn(move || {
        while let Ok(ev) = crossterm::event::read() {
            if key_tx.send(ev).is_err() {
                break;
            }
        }
    });

    let _ = crossterm::execute!(std::io::stdout(), crossterm::event::EnableBracketedPaste, crossterm::event::EnableMouseCapture);
    let mut reconnecting = None;
    let mut probe = probe::Probe::from_env();
    let result: Result<()> = async {
        let mut dirty = true;
        let mut interactive = false;
        let mut pending_key = None;
        let mut animation_only = false;
        let mut previous_frame: Option<(Buffer, usize)> = None;
        let mut frames = frame_budget::FrameBudget::new();
        loop {
            let now = std::time::Instant::now();
            if frames.ready(dirty, interactive && app.drag.is_none() && app.stack_drag.is_none(), now) {
                let frame = probe.draw(interactive, || terminal.draw(|f| {
                    if let Some((buffer, frame)) = previous_frame.as_ref().filter(|_| animation_only) {
                        app.draw_spinner_frame(f, buffer, *frame);
                    } else { app.draw(f); }
                }))?;
                previous_frame = app.spinner.deadline.map(|_| (frame.buffer.clone(), app.spinner.frame));
                animation_only = false;
                app.sync_cursor_style();
                frames.drawn(now);
                dirty = false;
            }
            if app.quit {
                return Ok(());
            }
            let input = if let Some(event) = pending_key.take() { UiInput::Key(event) }
                else { next_input(&app, &mut incoming, &mut rx, &mut keys, &mut reconnecting, frames.deadline(dirty)).await? };
            let key_input = matches!(input, UiInput::Key(_));
            let echo = matches!(&input, UiInput::Incoming(Some(m)) if app.echo(m));
            let changed = match input {
                UiInput::Incoming(m) => match m {
                    Some(m) => { probe.incoming(&m, app.connection); app.on_incoming(m); true }
                    None => {
                        // The core went away (restart, reinstall): bring it back and reconnect.
                        app.disconnected();
                        reconnecting = Some(tokio::spawn(reconnect(socket.to_path_buf(), app.tx.clone())));
                        true
                    }
                },
                UiInput::Reconnected((peer, new_incoming, snap)) => {
                    reconnecting = None;
                    incoming = new_incoming;
                    app.reconnected(peer, &snap);
                    // The next draw recreates terminal views and attaches with backend history.
                    if exe_stamp() != started_as {
                        reexec = true;
                        return Ok(());
                    }
                    true
                },
                UiInput::Message(m) => { app.on_queued_message(m, &mut incoming, &mut probe); true }
                UiInput::Key(ev) => {
                    let ev = if app.drag.is_some() || app.stack_drag.is_some() {
                        resize_drag_latest(ev, &mut keys, &mut pending_key)
                    } else { ev };
                    wheel_batch(ev, &mut keys, &mut pending_key).into_iter()
                        .fold(false, |changed, event| app.on_event(event) || changed)
                },
                UiInput::Tick => { app.retry_snapshot_if_due(); true },
                UiInput::Spinner => false, // the due timer is dispatched once at the batch boundary below
                UiInput::Frame => false,
                UiInput::Closed => return Ok(()),
            };
            if changed { animation_only = false; dirty = true; }
            if app.restore_under() { animation_only = false; dirty = true; }
            // Drain whatever else is ready before redrawing.
            for _ in 0..if key_input { 0 } else { 64 } {
                if !keys.is_empty() || app.spinner.deadline.is_some_and(|at| std::time::Instant::now() >= at) { break; }
                let Ok(m) = incoming.try_recv() else { break };
                probe.incoming(&m, app.connection);
                app.on_incoming(m);
                animation_only = false;
                dirty = true;
            }
            // Dispatch a due local timer once after every bounded input/event batch. Keys retain
            // priority even on slow frames, while a continuous key stream cannot starve animation.
            let now = std::time::Instant::now();
            if app.maintenance_deadline().is_some_and(|at| now >= at) { animation_only = false; dirty = true; }
            let tick = app.spinner.tick(now);
            if tick && !dirty { animation_only = true; }
            dirty |= tick;
            interactive = (key_input || echo) && dirty;
            // Richer key reports while the prefix menu is open; "disambiguate" only while the focused
            // program asked for extended keys (so Shift-Enter and the like can reach it). Otherwise the
            // outer terminal's keyboard reporting is left as it was.
            let prefix_open = matches!(app.overlay, Some(Overlay::Prefix { .. }));
            if app.kbd_enhance {
                keys::enhance(if prefix_open {
                    keys::Enhance::Full
                } else if app.focused_extended() != keys::Extended::Legacy || app.typing_lines() {
                    keys::Enhance::Disambiguate
                } else {
                    keys::Enhance::Off
                });
            }
            if !prefix_open {
                app.held = KeyModifiers::NONE;
            }
            // Client options from the settings document.
            let want = app.setting("mouse");
            if want != app.mouse_on {
                app.mouse_on = want;
                let _ = if want {
                    crossterm::execute!(std::io::stdout(), crossterm::event::EnableMouseCapture)
                } else {
                    crossterm::execute!(std::io::stdout(), crossterm::event::DisableMouseCapture)
                };
            }
        }
    }
    .await;
    let shown = app.window.shown(&app.ws);
    if let Some(task) = reconnecting {
        task.abort();
    }
    // Every way out (quit, error, re-exec) passes here; pop before leaving the alternate screen.
    keys::enhance(keys::Enhance::Off);
    if app.cursor_sent != CursorShape::Default { let _ = crossterm::execute!(std::io::stdout(), crossterm::cursor::SetCursorStyle::DefaultUserShape); }
    let _ = crossterm::execute!(std::io::stdout(), crossterm::event::DisableMouseCapture, crossterm::event::DisableBracketedPaste);
    ratatui::restore();
    if reexec {
        if let Some((exe, _)) = exe_stamp() {
            let mut cmd = std::process::Command::new(exe);
            #[cfg(unix)]
            { let args: Vec<String> = std::env::args().skip(1).collect(); cmd.args(args); }
            #[cfg(windows)]
            cmd.args(std::env::args_os().skip(1));
            // The restarted UI keeps showing this window's workspace; all other env is inherited.
            if let Some(layout) = &shown { cmd.env(LAYOUT_ENV, layout); }
            #[cfg(unix)]
            {
                use std::os::unix::process::CommandExt;
                let err = cmd.exec();
                anyhow::bail!("could not restart into the new vqro: {err}");
            }
            #[cfg(windows)]
            {
                // Stop and join the predecessor's sole console reader before spawn. Then inherit
                // stdin/stdout/stderr, wait for the replacement UI, and exit with its status.
                let status = console_reader.stop_then(|| {
                    // The waiting predecessor is no longer an active UI client, including after
                    // reconnect (app.peer can differ from the initial connection).
                    app.peer.close();
                    peer.close();
                    cmd.status()
                }).map_err(|error| anyhow::anyhow!("could not restart into the new vqro: {error}"))?;
                std::process::exit(status.code().unwrap_or(1));
            }
        }
    }
    result
}

/// Runs outside the UI state: neither connection attempts nor retry sleeps block keys or drawing.
async fn reconnect(socket: std::path::PathBuf, tx: mpsc::UnboundedSender<Msg>) -> Connection {
    loop {
        let attempt: Result<_> = async {
            client::ensure_core().await?;
            let (peer, incoming, hello) = client::connect_with(&socket, hello_params()).await?;
            let snap = snapshot_for_client(&peer, &hello).await?;
            peer.call("events.subscribe", json!({"from": snap["seq"], "epoch": snap["epoch"], "partial_resources": true})).await?;
            Ok((peer, incoming, snap))
        }.await;
        match attempt {
            Ok(connection) => return connection,
            Err(e) => {
                let _ = tx.send(Msg::Info(format!("reconnecting: {e}")));
                tokio::time::sleep(std::time::Duration::from_secs(1)).await;
            }
        }
    }
}

impl App {
    fn new(peer: Peer, tx: mpsc::UnboundedSender<Msg>) -> Self {
        Self {
            peer, tx, ws: Workspace::default(), safe_selected: BTreeSet::new(), owner_unset:false, actual_author:None,
            terms: HashMap::new(), stream_view: HashMap::new(), early: HashMap::new(), early_closed: HashMap::new(), typed: None,
            leaves: Vec::new(), focus: 0, overlay: None, pending_controls: HashMap::new(), next_control_command: 0, popup_generation: 0, action_depth: 0, action_id: None, keymap_dispatch: false, picker_hints: hints::State::default(), picker_blocked: false, pstate: HashMap::new(),
            #[cfg(test)] copied: Vec::new(),
            #[cfg(test)] command_submissions: Vec::new(),
            filtering: None, filter_detail: false, toast: None, bells: HashMap::new(), selections: HashMap::new(), selecting: None, panel_selections: HashMap::new(), panel_press: None, last_panel_press: None, last_press: None, input_clock: cfg!(test).then(std::time::Instant::now), scroll_mode: None, toggle_depth: 0, engine_notes: HashSet::new(), pending_popup: None, pending_popup_reveal: None, cursor_style: CursorShape::Default, cursor_sent: CursorShape::Default, frame_cursor: None, panel_values: Mutex::new(stack_input::Cache::new(128)), panel_effective: Mutex::new(stack_input::Cache::new(64)), panel_input_models: Mutex::new(stack_input::Cache::new(512)), panel_revision: 0, panel_revisions: Mutex::new(HashMap::new()), panel_dependencies: Mutex::new(HashMap::new()), hit: Hit::default(),
            drag: None, resize_generation: 0, collection_overrides: HashMap::new(), stacks: HashMap::new(), occurrences: HashMap::new(), occurrence_generations: HashMap::new(), plain_occurrence_claims: HashMap::new(), retired_inputs: HashSet::new(), stack_title: None, stack_drag: None, pointer: None, overrides: HashMap::new(), mouse_owner: None, mouse_on: true,
            under: None, input_queues: HashMap::new(), input_tasks: HashMap::new(), input_fences: HashMap::new(), terminal_sizes: HashMap::new(), next_terminal_resize:0, next_attachment: 0, next_composer_send: 0, composer_closed: None, view_streams: Arc::default(), zoomed: None, zoom_return: None, autofocused: None, window: Window::default(), pending_focus: None, pending_view_focus: None, normal_visible: HashSet::new(), tab_press: None, link_click: None, repeat_until: None, focus_now: None, focus_last: None, seen: HashMap::new(), kbd_enhance: false,
            held: KeyModifiers::NONE, message: String::new(), key_hint: None, spinner: Default::default(),
            quit: false, connected: true, connection: 0,
            generation: 0, resyncing: false, buffered: Vec::new(), buffered_bytes: 0, recovery_only: false, retry_snapshot: None, snapshot_retries: 0,
        }
    }

    fn disconnected(&mut self) {
        let captured=self.child_capture();self.cancel_child_capture("core disconnected");
        self.drag = None;
        self.clear_resize_previews(); // Unconfirmed geometry belongs to the lost connection, not the saved layout.
        fn end_sends(st: &mut panel::State) -> bool {
            let mut pending = false;
            for retired in &st.retired_composers{let mut c=retired.input.lock().unwrap();for recovery in &mut c.recoveries{recovery.pending=false;}let queued=c.sending.as_ref().is_some_and(|row|row["clear_on_submit"]==true);if c.sending.take().is_some(){c.notice=if queued{None}else{Some(COMPOSER_UNKNOWN.into())};pending |= !queued;}}
            for c in st.composers.values_mut().chain(st.detail_composers.values_mut().flat_map(|rows| rows.values_mut())) {
                for recovery in &mut c.recoveries { recovery.pending = false; }
                let queued = c.sending.as_ref().is_some_and(|row| row["clear_on_submit"] == true);
                if c.sending.take().is_some() { c.notice = if queued { None } else { Some(COMPOSER_UNKNOWN.into()) }; pending |= !queued; }
            }
            if let Some(detail) = st.detail.as_deref_mut() { pending |= end_sends(detail); }
            pending
        }
        let pending = self.pstate.values_mut().fold(false, |pending, st| end_sends(st) || pending);
        self.message = if pending { format!("core disconnected, reconnecting…; {COMPOSER_UNKNOWN}") } else { "core disconnected, reconnecting…".into() };
        if captured{self.message.push_str("; mouse capture ended, nothing replayed");}
        self.connected = false;
        for (_, task) in self.input_tasks.drain() { task.abort(); }
        self.input_queues.clear();
        self.view_streams.lock().unwrap().clear();
        self.connection += 1;
        self.action_id = None;
        self.generation += 1;
        self.resyncing = false;
        self.buffered.clear();
        self.buffered_bytes = 0;
        self.retry_snapshot = None;
        self.snapshot_retries = 0;
    }

    fn reconnected(&mut self, peer: Peer, snap: &Value) {
        let lost_replies = self.pending_controls.len();
        self.pending_controls.clear(); // Drops the sole read-only leases; no invocation is replayed.
        self.action_id = None;
        self.peer = peer;
        self.connected = true;
        self.typed = None; // stream ids belong to a connection
        for (_, task) in self.input_tasks.drain() { task.abort(); }
        self.input_queues.clear();
        self.view_streams.lock().unwrap().clear();
        self.terms.clear();
        self.stream_view.clear();
        self.early.clear();
        self.early_closed.clear();
        self.message = snap["recovery_notice"].as_str().unwrap_or(if self.owner_unset {crate::principal::OWNER_NOTICE}else{"reconnected"}).into();
        self.load(snap);
        if lost_replies > 0 { self.message.push_str("; pending control replies lost, nothing resent"); }
    }

    /// Open a popup a command reply asked for. A command may write the view and reply at once; the reply and the
    /// entries event travel separately, so a view this client doesn't know yet waits for the next events (up to
    /// `POPUP_WAIT`, or until the user does something) instead of being refused.
    fn open_popup(&mut self, view: String, width: u16, ctx: Value, reveal: Option<String>) {
        if self.child_capture()&&view!=SAFE_MODE_VIEW{self.message="Finish the current mouse gesture before opening a popup".into();return;}
        self.drop_popup_reveal(false);
        self.pending_popup = None;
        match self.view_kind(&view).as_str() {
            "" => {
                self.message = format!("opening {view}…");
                self.pending_popup = Some((view, width, ctx, std::time::Instant::now() + POPUP_WAIT, reveal));
            }
            "terminal" => self.message = "popup refused: terminals never pop up".into(),
            _ => {
                self.pending_popup = None;
                // Asked again for the popup already shown (a second `settings.open`, a late reply): keep where the
                // user is in it (filter, page, selection) instead of starting over.
                let same = matches!(&self.overlay, Some(Overlay::Popup { view: shown, .. }) if *shown == view);
                if !same {
                    let Some(generation) = self.popup_generation.checked_add(1) else {
                        self.message = "Not opened: popup identity exhausted".into(); return;
                    };
                    self.popup_generation = generation;
                    self.under = None;
                    self.pstate.insert("@popup".into(), panel::State::default());
                    self.panel_selections.remove("@popup");
                }
                self.set_overlay(Some(Overlay::Popup { view: view.clone(), width, ctx }));
                if self.message.starts_with("opening ") { self.message.clear(); }
                if let Some(row) = reveal {
                    self.pending_popup_reveal = Some((view, json!({"action":"reveal","row":row})));
                    self.settle_popup_reveal();
                }
            }
        }
    }

    fn drop_popup_reveal(&mut self, report: bool) {
        if let Some((_, args)) = self.pending_popup_reveal.take() {
            let row = args["row"].as_str().unwrap_or("");
            if report { self.message = format!("client.panel: no row {row}"); }
            else if self.message == format!("finding {row}…") { self.message.clear(); }
        }
    }

    /// A reply can beat live content even for an already-known view. Retry only on content updates, not time.
    fn settle_popup_reveal(&mut self) {
        let Some((view, args)) = self.pending_popup_reveal.take() else { return };
        if ![&self.overlay, &self.under].into_iter().any(|o| matches!(o, Some(Overlay::Popup { view: shown, .. }) if shown == &view)) {
            self.pending_popup_reveal = Some((view, args));
            self.drop_popup_reveal(false);
            return;
        }
        let finding = format!("finding {}…", args["row"].as_str().unwrap_or(""));
        if self.reveal_panel("@popup", &view, &args) {
            if self.message == finding { self.message.clear(); }
        } else {
            self.message = finding;
            self.pending_popup_reveal = Some((view, args));
        }
    }

    /// After events arrive (or on input): open the waiting popup if its view is known now; past its wait, say so.
    fn settle_pending_popup(&mut self) {
        let Some((view, width, ctx, until, reveal)) = self.pending_popup.take() else { return };
        if !self.view_kind(&view).is_empty() { return self.open_popup(view, width, ctx, reveal); }
        if std::time::Instant::now() >= until { self.message = format!("popup: no view {view}"); }
        else { self.pending_popup = Some((view, width, ctx, until, reveal)); }
    }

    fn load(&mut self, snap: &Value) {
        self.invalidate_all_inputs("workspace snapshot replaced",true);
        if let Some(unset)=snap["client_owner_unset"].as_bool(){self.owner_unset=unset;}
        if let Some(author)=snap["client_actual_author"].as_str(){self.actual_author=Some(author.into());}
        self.recovery_only = snap["recovery_only"].as_bool().unwrap_or(false);
        self.snapshot_retries = u32::from(snap["retry_snapshot"] == true);
        self.retry_snapshot = (self.snapshot_retries > 0).then(|| std::time::Instant::now() + snapshot_retry_delay(self.snapshot_retries));
        self.panel_revision=self.panel_revision.saturating_add(1);self.panel_revisions.lock().unwrap().clear();self.panel_input_models.lock().unwrap().clear();
        self.panel_values.lock().unwrap().clear();
        self.panel_effective.lock().unwrap().clear();
        self.panel_dependencies.lock().unwrap().clear();
        self.panel_selections.clear();
        for state in self.pstate.values_mut() { state.prepared = None; }
        let was_safe = self.ws.load(snap);
        self.collect_occurrences();
        self.retire_stale_terminals();
        self.resync_lazy_panels(None);
        self.safe_mode_changed(self.ws.safe_mode, was_safe);
        self.settle_pending_popup();
        self.settle_popup_reveal();
        self.settle_window();
        if let Some(notice) = self.composer_closed.take() { self.message = notice; }
    }

    /// Entering safe mode opens the built-in chooser; leaving it closes the chooser.
    fn safe_mode_changed(&mut self, on: bool, was: bool) {
        if on && !was { self.open_safe_chooser(); }
        if !on && matches!(&self.overlay,Some(Overlay::Popup{view,..}) if view==SAFE_MODE_VIEW) { self.set_overlay(None); }
    }

    /// Output of the stream just typed into, shortly after the input: the program's echo or answer to a
    /// key. Drawn like a key press (at once), not held for the background frame budget.
    fn echo(&self, m: &Incoming) -> bool {
        let Some((sid, at)) = self.typed else { return false };
        matches!(m, Incoming::Notification { method, params } if method == "stream.data" && params["stream"].as_u64() == Some(sid))
            && at.elapsed() < ECHO_WINDOW
    }

    fn on_incoming(&mut self, m: Incoming) {
        let Incoming::Notification { method, params } = m else { return };
        match method.as_str() {
            "stream.data" => {
                let (Some(sid), Some(data)) = (params["stream"].as_u64(), params["data"].as_str()) else { return };
                let Ok(bytes) = B64.decode(data) else { return };
                match self.stream_view.get(&sid).and_then(|v| self.terms.get_mut(v)) {
                    Some(t) => {
                        t.feed(&bytes);
                        let effects = t.emu.take_effects();
                        if !effects.is_empty() { let view = self.stream_view[&sid].clone(); self.pass_effects(&view, effects); }
                    }
                    None => {
                        if self.early_closed.contains_key(&sid) { return; }
                        if !self.terms.values().any(|t| t.attaching) { self.peer.notify("stream.close", json!({"stream":sid})); return; }
                        let charged = |chunks: &Vec<Vec<u8>>| chunks.iter().map(|b| b.len().max(64)).sum::<usize>();
                        let total: usize = self.early.values().map(charged).sum();
                        let pane = self.early.get(&sid).map(charged).unwrap_or(0);
                        if pane + bytes.len().max(64) > crate::adapter::STREAM_BUFFER_BYTES || total + bytes.len().max(64) > crate::rpc::STREAM_OUTBOUND_BYTES {
                            self.early.remove(&sid);
                            self.remember_early_close(sid, "slow_consumer".into());
                            self.peer.notify("stream.close", json!({"stream":sid}));
                        } else { self.early.entry(sid).or_default().push(bytes); }
                    },
                }
            }
            "stream.closed" | "stream.gap" => {
                let Some(sid) = params["stream"].as_u64() else { return };
                let reason = params["reason"]["reason"].as_str().or_else(|| params["reason"].as_str()).unwrap_or("closed").to_string();
                self.early.remove(&sid);
                if method == "stream.gap" { self.peer.notify("stream.close", json!({"stream": sid})); }
                if let Some(view) = self.stream_view.remove(&sid) {
                    self.invalidate_inputs(vec![view.clone()],"terminal stream ended",true);
                    if let Some(t) = self.terms.get_mut(&view) { t.close(reason); }
                } else if self.terms.values().any(|t| t.attaching) {
                    // Output/closure can race the attach reply's delivery to the UI task.
                    self.remember_early_close(sid, reason);
                }
            }
            "stream.error" => {let reason=params["error"]["message"].as_str().unwrap_or("stream operation refused").to_string();if let Some(view)=params["stream"].as_u64().and_then(|sid|self.stream_view.get(&sid)).cloned(){self.invalidate_inputs(vec![view.clone()],"provider refused terminal operation",true);self.terminal_sizes.insert(view,stack_input::SizeQualification::Refused(reason.clone()));}self.message=format!("Input paused — provider rejected terminal operation ({reason}); Zoom / enlarge; nothing replayed");},
            "missed" => self.resync(),
            "event" => {
                // The next snapshot subsumes these events. Do not mutate a stale cache or
                // let an event storm bypass admission backoff while waiting to retry.
                if self.retry_snapshot.is_some() { return; }
                if self.recovery_only && !self.resyncing {
                    self.retry_snapshot.get_or_insert_with(|| std::time::Instant::now() + std::time::Duration::from_secs(1));
                    return;
                }
                if self.resyncing {
                    let bytes = crate::limits::encoded_bytes(&params).max(64);
                    // Bound recovery memory. A fresh snapshot subsumes a discarded batch.
                    if bytes > crate::core::LOG_BYTES { self.resync(); return; }
                    if self.buffered.len() == 10_000 || self.buffered_bytes + bytes > crate::core::LOG_BYTES { self.resync(); }
                    self.buffered_bytes += bytes;
                    self.buffered.push(params);
                } else {
                    self.on_event_record(&params);
                }
            }
            _ => {}
        }
    }

    fn remember_early_close(&mut self, sid: u64, reason: String) {
        if self.early_closed.len() >= crate::rpc::MAX_PENDING_CALLS && !self.early_closed.contains_key(&sid) { self.peer.close(); return; }
        self.early_closed.insert(sid, reason);
    }

    fn retry_snapshot_if_due(&mut self) {
        if self.retry_snapshot.is_some_and(|at| std::time::Instant::now() >= at) && !self.resyncing {
            self.retry_snapshot = None;
            self.resync();
        }
    }

    fn resync(&mut self) {
        if self.retry_snapshot.is_some() { return; }
        self.generation += 1;
        self.resyncing = true;
        self.buffered.clear();
        self.buffered_bytes = 0;
        let generation = self.generation;
        let (peer, tx) = (self.peer.clone(), self.tx.clone());
        tokio::spawn(async move {
            let result = peer.call_with_timeout("workspace.snapshot", Value::Null, SNAPSHOT_TIMEOUT).await;
            let _ = tx.send(Msg::Snapshot { generation, result });
        });
    }

    fn on_event_record(&mut self, ev: &Value) {
        let changes = self.ws.apply(ev);
        let layout_changed = changes.contains(&Change::Layout);
        let captured=self.child_capture();let program_capture=self.mouse_owner.is_some();
        // Resolve after the whole transaction, once: fallback ancestors can change any leaf's target.
        if changes.iter().any(|change| matches!(change, Change::View(_))) { self.retire_stale_terminals(); }
        for change in changes {
            match change {
                Change::Resync => return self.resync(),
                Change::View(view) => {
                    let (affected,input_changed) = self.invalidate_panel(&view);
                    if !input_changed.is_empty(){self.invalidate_inputs(input_changed.iter().cloned().collect(),"view input context changed",true);}
                    for (key,viewport) in &mut self.hit.viewports{if input_changed.contains(key){viewport.safe=false;}}
                    self.hit.terminals_ready.retain(|key|!input_changed.contains(key));
                    if self.mouse_owner.as_ref().is_some_and(|key|input_changed.contains(key)){self.cancel_child_capture("view context changed");}
                    if self.pending_popup.as_ref().is_some_and(|p| p.0 == view) { self.settle_pending_popup(); }
                    if self.pending_popup_reveal.as_ref().is_some_and(|p| affected.contains(&p.0)) { self.settle_popup_reveal(); }
                }
                // The committed layout replaces any local drag preview.
                Change::Layout => {self.invalidate_all_inputs("layout changed",true);self.clear_resize_previews();self.cancel_child_capture("layout changed");for viewport in self.hit.viewports.values_mut(){viewport.safe=false;}self.collect_occurrences();},
                Change::ChangedBy { author, .. } => {
                    if self.actual_author.as_deref() != Some(author.as_str()) {
                        // Every connection (CLI and extensions too) has a client:* actual author. Only
                        // explicit extension attribution supplies a label; never guess another window.
                        let extension = ev["data"]["actor"].as_str().and_then(|actor| actor.strip_prefix("extension:"))
                            .or_else(|| author.strip_prefix("ext:")).filter(|name| !name.is_empty());
                        let subject = if layout_changed { "layout" } else { "workspace" };
                        self.message = if let Some(name) = extension {
                            let label = self.ws.extensions.get(name).and_then(|state| state["manifest"]["title"].as_str())
                                .filter(|title| !title.trim().is_empty()).unwrap_or(name);
                            format!("{label} changed the {subject}")
                        } else {
                            format!("{} changed elsewhere", if layout_changed { "Layout" } else { "Workspace" })
                        };
                    }
                    self.settle_window();
                }
                Change::Resource { id, available, live, restored } => {
                    for term in self.terms.values_mut().filter(|t| t.resource == id) {
                        if !available {
                            if let Some(stream) = term.stream.take() {
                                self.stream_view.remove(&stream);
                                self.peer.notify("stream.close", json!({"stream": stream}));
                            }
                            term.close("resource unavailable".into());
                        } else if live {
                            term.closed = None;
                            if restored { term.retry_at = Some(std::time::Instant::now()); }
                        }
                    }
                }
                Change::ExtensionFailed { name, reason } => self.message = format!("extension {name} failed: {reason}"),
                Change::SafeMode { on, was } => self.safe_mode_changed(on, was),
                Change::Notify { text, style } => self.toast = Some((text, style, std::time::Instant::now() + std::time::Duration::from_secs(4))),
                Change::BackendDisconnected { name, error } => self.message = format!("backend {} disconnected: {error}", json!(name)),
            }
        }
        if let Some(notice) = self.composer_closed.take() { self.message = notice; }
        if captured&&program_capture&&!self.child_capture()&&!self.message.contains("capture ended"){self.message.push_str(" · mouse capture ended; nothing replayed");}
    }

    fn on_queued_message(&mut self, m: Msg, incoming: &mut crate::rpc::IncomingReceiver, probe: &mut probe::Probe) {
        // Peer routes notifications and replies separately. Apply already-arrived facts before the reply hint.
        // Snapshot the count once: a producer refilling the queue cannot extend this drain or starve input.
        let queued = incoming.len();
        for _ in 0..queued {
            let Ok(event) = incoming.try_recv() else { break };
            probe.incoming(&event, self.connection);
            self.on_incoming(event);
        }
        probe.message(&m, self.connection, self.connected);
        self.on_msg(m);
    }

    fn on_msg(&mut self, m: Msg) {
        match m {
            Msg::Info(s) => self.message = s,
            Msg::Done(name) => {
                if self.recovery_only && !self.resyncing { self.resync(); }
                if self.message == format!("running {name}…") {
                    self.message = format!("{name}: done");
                }
            }
            Msg::Snapshot { generation, result } => {
                if generation != self.generation || !self.connected {
                    return;
                }
                match result {
                    Ok(s) => {
                        let was_busy = self.snapshot_retries > 0;
                        self.load(&s);
                        if was_busy && self.message.starts_with("core busy:") { self.message = "core synchronized".into(); }
                        self.resyncing = false;
                        self.buffered_bytes = 0;
                        for ev in std::mem::take(&mut self.buffered) {
                            if ev["epoch"].as_str() == Some(self.ws.epoch.as_str()) {
                                self.on_event_record(&ev);
                            }
                        }
                    }
                    Err(e) if snapshot_transient(&e) => {
                        self.resyncing = false;
                        self.buffered.clear(); self.buffered_bytes = 0;
                        self.snapshot_retries = self.snapshot_retries.saturating_add(1);
                        self.retry_snapshot = Some(std::time::Instant::now() + snapshot_retry_delay(self.snapshot_retries));
                        self.message = format!("core busy: {e}; retrying snapshot (input is not replayed)");
                    }
                    Err(e) if e.kind() == "too_large" => {
                        self.snapshot_retries = 0;
                        self.recovery_only = true;
                        self.resyncing = false;
                        self.buffered.clear(); self.buffered_bytes = 0;
                        self.message = format!("RECOVERY ONLY: {e}; use undo/safe mode or CLI delete");
                    }
                    Err(e) => {
                        // A local RPC deadline does not close the transport. Close it explicitly
                        // so the responsive reconnect state machine can recover (never replay input).
                        self.message = format!("resync failed: {e}");
                        self.peer.close();
                    }
                }
            }
            Msg::ClearOverrides => {self.clear_resize_previews();self.pending_focus=None;},
            Msg::ControlCommandReply { command, reply } => self.control_command_reply(command, *reply),
            Msg::CommandReply { connection, name, ctx, composer, resize, result } => {
                if connection != self.connection { return; }
                let resized = resize.is_some();
                if let Some(preview) = resize {
                    let no_op = result.as_ref().ok().is_some_and(|r| r["changes"].as_array().is_some_and(Vec::is_empty));
                    if !preview.await_layout || result.is_err() || no_op {
                        self.finish_resize_preview(&preview);
                    }
                }
                if !self.connected { return; }
                if let Some(sent) = composer {
                    let Some(root) = self.pstate.get_mut(&sent.key) else { return };
                    let retired=root.retired_composers.iter().find(|old|old.owner.as_deref()==sent.detail_for.as_deref()&&old.row==sent.row&&{let c=old.input.lock().unwrap();c.send_id==sent.send_id||c.recoveries.iter().any(|r|r.id==sent.send_id)}).map(|old|old.input.clone());
                    if let Some(retired)=retired {
                        let mut c=retired.lock().unwrap();
                        if sent.queued{
                            if !c.recoveries.iter().any(|r|r.id==sent.send_id){return;}
                            let admitted=result.is_ok()||result.as_ref().err().and_then(|e|e.data.as_ref()).is_some_and(|data|data["queue_entry"].is_string());c.settle_send(sent.send_id,admitted);
                            if c.send_id==sent.send_id{c.sending=None;c.notice=None;}
                            self.message="Retired input reply received; inspect the original message queue, nothing replayed".into();
                        }else{
                            if c.sending.is_none(){return;}c.sending=None;
                            match &result{Ok(reply)=>{if c.editor.string()==sent.text{c.editor.text.clear();c.editor.cursor=0;}c.notice=crate::ui_model::composer::reply_text(reply);},Err(error)=>{c.notice=Some(if matches!(error.kind(),"disconnected"|"timeout"|"io"){format!("{COMPOSER_UNKNOWN}: {error}")}else{error.to_string()});}}
                            self.message=format!("{}: {} (retired input; nothing replayed)",c.label,c.notice.as_deref().unwrap_or("reply received"));
                        }
                        return; // A retired identity never applies popup/focus/close hints to a new input.
                    }
                    let Some(c) = root.composer_mut(sent.detail_for.as_deref(), &sent.row) else { return };
                    if sent.queued {
                        if !c.recoveries.iter().any(|r| r.id == sent.send_id) { return; }
                        let admitted = result.is_ok() || result.as_ref().err().and_then(|error| error.data.as_ref())
                            .and_then(|data| data["queue_entry"].as_str()).is_some();
                        c.settle_send(sent.send_id, admitted);
                        c.notice = None;
                        // Every reply settles its own recovery, even when newer submissions exist.
                        if c.send_id != sent.send_id { return; }
                        c.sending = None;
                        if result.is_err() {
                            self.message = "Check the message queue; nothing resent. Composer recover lists unconfirmed submissions.".into();
                            return;
                        }
                        if self.message == format!("running {name}…") { self.message.clear(); }
                    } else {
                        if c.send_id != sent.send_id || c.sending.is_none() { return; }
                        c.sending = None;
                        match &result {
                            Ok(reply) => {
                                if c.editor.string() == sent.text { c.editor.text.clear(); c.editor.cursor = 0; }
                                c.notice = crate::ui_model::composer::reply_text(reply);
                                if self.message == activation::PENDING || self.message == format!("running {name}…") {
                                    self.message = format!("{name}: {}", c.notice.as_deref().unwrap_or("done"));
                                }
                            }
                            Err(e) => {
                                c.notice = Some(if matches!(e.kind(), "disconnected" | "timeout" | "io") {
                                    format!("{COMPOSER_UNKNOWN}: {e}")
                                } else { e.to_string() });
                                self.message = format!("{name}: {}", c.notice.as_deref().unwrap_or(""));
                                return;
                            }
                        }
                    }
                }
                match result {
                    Ok(r) => {
                        if let Some(view) = r["client"]["popup"]["view"].as_str() {
                            self.on_msg(Msg::Popup { view: view.into(), width: r["client"]["popup"]["width"].as_u64().unwrap_or(60) as u16,
                                ctx: ctx.clone(), reveal: r["client"]["popup"]["reveal"].as_str().map(String::from) });
                        }
                        if r["client"]["composer"].is_object() { self.composer_command(&r["client"]["composer"], &ctx); }
                        if r["client"]["close"] == true { self.on_msg(Msg::ClosePopup); }
                        let mut navigation=ctx.clone();
                        if let Some(layout) = window::reply_layout(&name, &r) { self.on_msg(Msg::ShowLayout(layout));navigation["layout"]=json!(self.window.shown(&self.ws)); }
                        if r["client"]["reveal"].is_object()&&r["client"]["focus"].is_object(){self.unzoom();self.pending_focus=None;}
                        let revealed=if r["client"]["reveal"].is_object(){self.reveal_occurrence(&r["client"]["reveal"],&navigation)}else{None};
                        if r["client"]["focus"]["view"].is_string() || r["client"]["focus"]["occurrence"].is_object() {
                            if let Some(revealed)=revealed {
                                if let Some(focus)=self.occurrence_target("client.stack",&r["client"]["focus"],&navigation,"view") {
                                    if focus["view"]==revealed{self.unzoom();self.stack_title=None;self.pending_focus=Some(revealed);}else{self.run_command("client.focus",r["client"]["focus"].clone(),navigation.clone(),None);}
                                }
                            }else if !r["client"]["reveal"].is_object(){self.run_command("client.focus",r["client"]["focus"].clone(),navigation.clone(),None);}
                        }
                        if r["client"]["zoom"].is_object(){self.run_command("client.zoom",r["client"]["zoom"].clone(),navigation,None);}
                        self.on_msg(Msg::Done(name));
                    }
                    Err(e) => self.message = if resized {
                        format!("{name}: {}", e.to_string().split_whitespace().collect::<Vec<_>>().join(" "))
                    } else { format!("{name}: {e}") },
                }
            }
            Msg::Popup { view, width, ctx, reveal } => self.open_popup(view, width, ctx, reveal),
            Msg::ShowLayout(name) => self.show_layout(&name),
            Msg::InputIdle { connection, view, stream, done, epoch } => {
                // Ignore completion from a retired queue, including across reconnect.
                if connection == self.connection && epoch==self.input_epoch(&view) && self.stream_view.get(&stream) == Some(&view)
                    && self.input_queues.get(&view).is_some_and(|(_, queued)| *queued == done) {
                    self.input_queues.remove(&view);
                    self.input_tasks.remove(&view);
                }
            }
            Msg::ClosePopup => {
                self.pending_popup = None;
                self.drop_popup_reveal(false);
                if matches!(self.overlay, Some(Overlay::Popup { .. })) {
                    self.set_overlay(None);
                }
            }
            Msg::Resized{connection,view,stream,size,request,result}=>self.resize_reply(connection,view,stream,size,request,result),
            Msg::Attached { connection, attachment, view, resource, size, result } => {
                // Stream ids are scoped to a connection. Never close or adopt a stale id on the new peer.
                if connection != self.connection || !self.connected {
                    return;
                }
                if !self.is_current_terminal(&view, &resource)
                    || !self.terms.get(&view).is_some_and(|t| t.resource == resource && t.attachment == attachment) {
                    if let Ok(sid) = result {
                        self.early.remove(&sid);
                        self.early_closed.remove(&sid);
                        self.peer.notify("stream.close", json!({"stream": sid}));
                    }
                    return;
                }
                self.invalidate_inputs(vec![view.clone()],"terminal attachment changed",true);
                let mut corrective=None;
                let t = self.terms.get_mut(&view).unwrap();
                t.attaching = false;
                match result {
                    Ok(sid) => {
                        if let Some(reason) = self.early_closed.remove(&sid) {
                            self.early.remove(&sid);
                            t.close(reason);
                        } else {
                            t.stream = Some(sid);
                            if size!=t.size{corrective=Some((sid,t.size));}
                            t.retry_at = None;
                            t.closed = None;
                            self.view_streams.lock().unwrap().insert(view.clone(), sid);
                            self.terminal_sizes.insert(view.clone(),stack_input::SizeQualification::Pending{size:t.size,stream:sid,request:0,dispatched:size==t.size,painted:false});
                            self.stream_view.insert(sid, view.clone());
                            for bytes in self.early.remove(&sid).unwrap_or_default() {
                                t.feed(&bytes);
                            }
                            // Output from before the attach reply is the backend's history repaint: never re-run a
                            // copy, bell or notification from it.
                            t.emu.take_effects();
                        }
                    }
                    Err(e) => t.close(e),
                }
                if let Some((stream,size))=corrective{self.request_terminal_resize(&view,stream,size);}
            }
        }
    }

    // ---- input -------------------------------------------------------------------------------

    /// Returns whether a redraw is needed.
    fn on_event(&mut self, ev: Event) -> bool {
        if matches!(&ev,Event::Key(k) if k.kind!=KeyEventKind::Release)||matches!(&ev,Event::Paste(_)|Event::Mouse(MouseEvent{kind:MouseEventKind::Down(_)|MouseEventKind::ScrollUp|MouseEventKind::ScrollDown,..})){self.pending_focus=None;}
        self.settle_pending_popup();
        match ev {
            // Bare modifiers (keyboard enhancement, prefix menu open): live feedback only.
            Event::Key(KeyEvent { code: KeyCode::Modifier(m), kind, modifiers, .. }) => {
                self.held = if kind == KeyEventKind::Release { modifiers - keys::modifier_of(m) } else { modifiers };
                matches!(self.overlay, Some(Overlay::Prefix { .. }))
            }
            Event::Key(k) if k.kind != KeyEventKind::Release => {
                self.on_key(k);
                true
            }
            Event::Mouse(m) => self.on_mouse(m),
            Event::Paste(text) => {
                if !self.paste_text(&text) { self.paste(&text); }
                true
            }
            Event::Resize(..) => {self.invalidate_all_inputs("window resized",true);self.cancel_child_capture("window resized");self.stack_drag=None;self.drag=None;self.clear_resize_previews();for viewport in self.hit.viewports.values_mut(){viewport.safe=false;}for hits in self.hit.panels.values_mut(){hits.invalidate_input();}self.hit.terminals_ready.clear();true},
            _ => false,
        }
    }

    /// Extended key reporting asked for by the program in the focused terminal (Legacy otherwise).
    fn focused_extended(&self) -> keys::Extended {
        self.leaves.get(self.focus).and_then(|v| self.terms.get(v)).map(|t| t.modes.extended()).unwrap_or_default()
    }

    fn send_to_focused(&mut self, bytes: Vec<u8>) {
        let Some(view) = self.leaves.get(self.focus).cloned() else { return };
        if !self.current_terminal_input(&view) { return; }
        if let Some(t) = self.terms.get_mut(&view) {
            t.emu.set_scroll_offset(0);
            if let Some(sid) = t.stream {
                self.send_input(sid, bytes);
            } else {
                // No stream (attaching, closed, or waiting to reattach): the key goes nowhere. Say so rather than
                // drop it silently; it is never kept to send later (no replay).
                self.message = match (&t.closed, t.attaching) {
                    (Some(why), _) => format!("not sent: this terminal's stream is closed ({why})"),
                    (None, true) => "not sent: still attaching to this terminal".into(),
                    (None, false) => "not sent: this terminal is not attached".into(),
                };
            }
        }
    }

    /// Input for a stream, in order. Direct, unless a paste is still being sent on that stream: then
    /// it queues behind the paste so keys never overtake it.
    fn send_input(&mut self, sid: u64, bytes: Vec<u8>) {
        let Some(view) = self.stream_view.get(&sid).cloned() else {
            self.message = "not sent: this terminal stream is no longer current".into();
            return;
        };
        if !self.stack_mouse_input_allowed(&view)||!self.current_terminal_input(&view) { return; }
        if self.terms.get(&view).and_then(|t| t.stream) != Some(sid) {
            self.message = "not sent: this terminal stream is no longer current".into();
            return;
        }
        self.typed = Some((sid, std::time::Instant::now()));
        if let Some((tx, queued)) = self.input_queues.get_mut(&view) {
            if tx.send(bytes.clone()).is_ok() {
                *queued += 1;
                return;
            }
            self.input_queues.remove(&view);
        }
        self.peer.notify("stream.input", json!({"stream": sid, "data": B64.encode(bytes)}));
    }

    /// A paste into the focused terminal: bracketed when its program enabled bracketed paste (DECSET
    /// 2004), raw otherwise, like a terminal. Small pastes go as one input; large ones in ordered chunks,
    /// each confirmed by the core (a full input queue is waited out, never dropped). Over `MAX_PASTE`
    /// nothing is sent. A failure part-way says how much was sent; nothing is resent after an error.
    fn paste(&mut self, text: &str) {
        if self.overlay.is_some(){self.message="paste not sent: a client overlay is open".into();return;}
        let Some(view) = self.leaves.get(self.focus).cloned() else { return };
        if !self.stack_mouse_input_allowed(&view){return;}
        if !self.current_terminal_input(&view) { return; }
        let Some(t) = self.terms.get_mut(&view) else { return };
        let Some(sid) = t.stream else {
            self.message = "paste not sent: the terminal is not attached".into();
            return;
        };
        t.emu.set_scroll_offset(0);
        let bytes = paste_bytes(text, t.emu.bracketed_paste());
        if bytes.len() > MAX_PASTE {
            self.message = format!("paste not sent: {} bytes is over the {} MiB limit", bytes.len(), MAX_PASTE / (1024 * 1024));
            return;
        }
        // Small, or behind a paste still being sent (the queue chunks it): the ordinary path.
        if bytes.len() <= PASTE_CHUNK || self.input_queues.contains_key(&view) {
            return self.send_input(sid, bytes);
        }
        let (tx, mut rx) = mpsc::unbounded_channel::<Vec<u8>>();
        let total = bytes.len();
        let _ = tx.send(bytes);
        self.input_queues.insert(view.clone(), (tx, 1));
        let (peer, msgs) = (self.peer.clone(), self.tx.clone());let streams=self.view_streams.clone();
        let fence=self.input_fences.entry(view.clone()).or_insert_with(||Arc::new(std::sync::atomic::AtomicU64::new(0))).clone();let epoch=fence.load(std::sync::atomic::Ordering::SeqCst);
        let connection = self.connection;
        let task_view = view.clone();
        let task = tokio::spawn(async move {
            let mut done: u64 = 0;
            loop {
                let item = match rx.try_recv() {
                    Ok(item) => item,
                    Err(mpsc::error::TryRecvError::Empty) => {
                        let _ = msgs.send(Msg::InputIdle { connection, view: view.clone(), stream: sid, done, epoch });
                        match rx.recv().await {
                            Some(item) => item,
                            None => break,
                        }
                    }
                    Err(mpsc::error::TryRecvError::Disconnected) => break,
                };
                done += 1;
                // Each queued input is tried once in order; an error ends only that input (never resent).
                let mut failed = false;
                let mut sent = 0;
                for chunk in item.chunks(PASTE_CHUNK) {
                    let started = std::time::Instant::now();
                    loop {
                        if fence.load(std::sync::atomic::Ordering::SeqCst)!=epoch||streams.lock().unwrap().get(&view)!=Some(&sid){let _=msgs.send(Msg::Info(format!("paste stopped after {sent} of {} bytes: context changed; remainder and queued keys not sent or replayed",item.len())));return;}
                        match peer.call("stream.input", json!({"stream": sid, "data": B64.encode(chunk)})).await {
                            Ok(_) => break,
                            // A full input queue rejects without effect: wait and offer the same chunk again.
                            Err(e) if e.kind() == "overloaded" && started.elapsed() < PASTE_STALL => {
                                tokio::time::sleep(std::time::Duration::from_millis(20)).await;
                            }
                            Err(e) => {
                                failed = true;
                                let _ = msgs.send(Msg::Info(format!("paste stopped after {sent} of {} bytes ({}); the rest was not sent", item.len(), e)));
                                break;
                            }
                        }
                    }
                    if failed {
                        break;
                    }
                    sent += chunk.len();
                }
                if !failed && item.len() == total && total > PASTE_CHUNK {
                    let _ = msgs.send(Msg::Info(format!("pasted {total} bytes")));
                }
            }
        });
        self.input_tasks.insert(task_view, task);
    }

    fn on_key(&mut self, k: KeyEvent) {
        self.user_action(|app| app.on_key_event(k));
    }

    fn on_key_event(&mut self, k: KeyEvent) {
        if self.repeated_activation(&k) { return; }
        let pending = self.pending_popup_reveal.is_some();
        self.drop_popup_reveal(true);
        let report = pending.then(|| self.message.clone());
        self.on_key_inner(k);
        if let Some(report) = report { self.message = report; }
    }

    fn on_key_inner(&mut self, k: KeyEvent) {
        if k.code==KeyCode::Esc && self.stack_drag.take().is_some(){self.invalidate_all_inputs("viewport resize cancelled",true);return;}
        if let Some((key, ..)) = self.panel_press.take() { self.panel_selections.remove(&key); }
        let is_prefix = keys::name(&k) == Some(self.prefix());
        if is_prefix{self.cancel_child_capture("recovery opened");}
        // The prefix reaches recovery from popups, filters and anything opened over them (a drop-down,
        // prompt or picker is cancelled; a popup waiting underneath returns when the prefix menu closes).
        if is_prefix && (self.filtering.is_some() || matches!(self.overlay,Some(Overlay::Popup{..}|Overlay::Menu{..}|Overlay::Input{..}|Overlay::Pick{..}|Overlay::Palette{..}))) {self.filtering=None;self.set_overlay(Some(Overlay::Prefix{sel:0}));return;}
        if self.filtering.is_some() {
            return self.on_filter_key(k);
        }
        if self.scroll_mode.is_some() && self.overlay.is_none() {
            if is_prefix || self.scroll_mode.as_ref().is_some_and(|m| self.leaves.get(self.focus) != Some(&m.view)) {
                self.leave_scroll_mode();
            } else {
                return self.on_scroll_key(k);
            }
        }
        match self.overlay {
            Some(Overlay::Popup { .. }) => return self.on_popup_key(k),
            Some(Overlay::Prefix { .. }) => return self.on_prefix_key(k, is_prefix),
            Some(_) => return self.on_overlay_key(k),
            None => {}
        }
        if k.code==KeyCode::Esc && self.zoomed.is_some() && !self.child_capture() {
            let editing = self.leaves.get(self.focus).and_then(|v|self.pstate.get(v)).is_some_and(|s|
                s.editing.is_some() || !s.search.is_empty() || (s.detail_focus && s.detail.as_deref().is_some_and(|d|d.editing.is_some() || !d.search.is_empty())));
            if !editing { self.unzoom(); return; }
        }
        if let Some(until) = self.repeat_until.take() {
            let repeat = keys::name(&k).filter(|_| std::time::Instant::now() < until && !is_prefix)
                .and_then(|n| self.binding_for(&n, &self.ctx_leaf(self.focus))).filter(|b| b["repeat"] == true);
            if let Some(b) = repeat {
                self.run_binding(&b);
                self.arm_repeat(&b);
                return;
            }
        }
        if is_prefix {
            self.invalidate_all_inputs("recovery opened",false);
            self.set_overlay(Some(Overlay::Prefix { sel: 0 }));
            return;
        }
        if let Some((stack,entry))=self.stack_title.clone() {
            if k.code==KeyCode::Menu||k.code==KeyCode::F(10)&&k.modifiers.contains(KeyModifiers::SHIFT){self.stack_title_menu();return;}
            let action=match k.code{KeyCode::Up=>"prev",KeyCode::Down=>"next",KeyCode::Left=>"collapse",KeyCode::Right=>"expand",KeyCode::Enter=>"enter",_=>return};
            if let Some(id)=self.hit.stacks.iter().find(|s|s.key==stack).map(|s|s.id.clone()){
                self.stack_command(&json!({"action":action,"stack_id":id,"entry_id":entry}),&json!({}));
            }
            return;
        }
        let Some(view) = self.leaves.get(self.focus).cloned() else { return };
        match self.view_kind(&view).as_str() {
            "terminal" => {
                if !self.stack_input_allowed(&view){return;}
                let Some(t) = self.terms.get(&view) else { return };
                if let Some(bytes) = keys::encode(&k, t.emu.application_cursor(), t.modes.extended()) {
                    self.selections.remove(&view);
                    self.send_to_focused(bytes);
                }
            }
            "panel" => {
                let typing=self.pstate.get(&view).is_some_and(|s|s.editing.is_some() ||
                    (s.detail_focus && s.detail.as_deref().is_some_and(|detail|detail.editing.is_some())));
                if typing&&!matches!(k.code,KeyCode::Esc|KeyCode::Tab|KeyCode::PageUp|KeyCode::PageDown){
                    if !self.stack_input_allowed(&view){return;}
                    if self.has_stack_ancestor(&view)&&!self.panel_context_visible(&view){self.message=if self.hit.viewports.get(&view).is_some_and(|v|!v.fits){self.panel_context_notice(&view).into()}else{"Input paused — Zoom this occurrence / resize body; draft retained".into()};return;}
                }
                let ctx = self.ctx_leaf(self.focus);
                // Pane- and composer-scoped bindings (D29): keys without the prefix, before the panel's own keys.
                if let Some(name) = keys::name(&k) {
                    if let Some(b) = self.ws.scoped_binding(&name, if typing { "composer" } else { "pane" }, &ctx) {
                        let mut c = ctx.clone();
                        c["panel"] = json!(view);
                        c["panel_view"] = json!(view);
                        self.activate_item(Item::from_entry(&b), c, None);
                        return;
                    }
                }
                self.panel_key(&view.clone(), &view, k, ctx);
            }
            _ => {}
        }
    }

    /// Only the currently resolved terminal authorizes effects; a cached emulator is not authority.
    fn terminal_resource(&self, view: &str) -> Option<&str> {
        let shown = self.shown_view(view).0?;
        let value = self.ws.entries.get(&format!("view/{shown}"))?;
        (value["kind"] == "terminal").then(|| value["resource"].as_str()).flatten()
    }

    fn is_current_terminal(&self, view: &str, resource: &str) -> bool {
        self.terminal_resource(view) == Some(resource)
    }

    fn current_terminal_input(&mut self, view: &str) -> bool {
        if let Some(size)=self.terminal_sizes.get(view){self.message=match size{stack_input::SizeQualification::Pending{..}=>"not sent: Input paused — terminal resize awaiting dispatch / paint".into(),stack_input::SizeQualification::Refused(why)=>format!("not sent: Input paused — provider rejected terminal operation ({why}); Zoom / enlarge")};return false;}
        if self.overlay.is_some()||!self.input_paint_current(view){self.message="not sent: Input paused — current terminal presentation is awaiting paint".into();return false;}
        if !self.stack_input_allowed(view) {return false;}
        if self.hit.source.0.is_some()&&!self.hit.viewports.contains_key(view)&&!self.hit.terminals_ready.contains(view){self.message="not sent: Input paused — complete terminal context is not painted; Zoom / enlarge window".into();return false;}
        if self.terms.get(view).is_some_and(|t| self.is_current_terminal(view, &t.resource)) { return true; }
        self.message = "not sent: this view is no longer that terminal".into();
        false
    }

    fn retire_terminal(&mut self, view: &str) {
        self.invalidate_inputs(vec![view.into()],"terminal retired",true);
        self.terminal_sizes.remove(view);
        // Cancel the worker, not just its sender: it may already be sending a large queued paste.
        if let Some(task) = self.input_tasks.remove(view) { task.abort(); }
        self.input_queues.remove(view);
        self.view_streams.lock().unwrap().remove(view);
        let term = self.terms.remove(view);
        let mut streams: HashSet<_> = self.stream_view.iter().filter(|(_, v)| v.as_str() == view).map(|(sid, _)| *sid).collect();
        streams.extend(term.and_then(|t| t.stream));
        for sid in streams {
            self.stream_view.remove(&sid);
            self.early.remove(&sid);
            self.early_closed.remove(&sid);
            if self.typed.is_some_and(|(typed, _)| typed == sid) { self.typed = None; }
            self.peer.notify("stream.close", json!({"stream":sid}));
        }
        if self.mouse_owner.as_deref() == Some(view) { self.mouse_owner = None; }
    }

    fn retire_stale_terminals(&mut self) {
        let stale: Vec<_> = self.terms.iter().filter(|(view, t)| !self.is_current_terminal(view, &t.resource)).map(|(view, _)| view.clone()).collect();
        for view in stale { self.retire_terminal(&view); }
    }

    /// The kind actually drawn for a view: its own, or its fallback's when this client can't render it.
    fn view_kind(&self, view: &str) -> String {
        if view == SAFE_MODE_VIEW || view == panel::SIZE_DETAILS_VIEW || view.starts_with("@status:") { return "panel".into(); }
        let Some(shown) = self.shown_view(view).0 else {
            // Keep existing unsupported views distinct from missing views (popup replies may await the latter).
            return if self.ws.entries.contains_key(&format!("view/{}",self.real_view(view))) { "placeholder".into() } else { String::new() };
        };
        self.ws.entries.get(&format!("view/{shown}")).and_then(|v| v["kind"].as_str()).unwrap_or("").to_string()
    }

    /// View-kind fallback (D29): the view drawn for `view`, and the views its chain visited.
    fn shown_view(&self, view: &str) -> (Option<String>, Vec<String>) {
        let view = self.real_view(view);
        let (entries, live) = (&self.ws.entries, &self.ws.live);
        let stored = |id: &str| entries.get(&format!("view/{id}"))
            .map(|value| crate::ui_model::view::resolution_metadata(value, None));
        let renders = |v: &Value| crate::ui_model::view::renders(v, &["terminal", "panel"], panel::SUPPORTED);
        let persisted = crate::ui_model::view::shown(view, &stored, &renders);
        // Pin the entire persisted path, not only its final terminal node. Live changes to an
        // ancestor's fallback/requires may neither displace nor activate an executable terminal.
        if persisted.0.as_deref().and_then(&stored).is_some_and(|v| v["kind"] == "terminal") {
            return persisted;
        }
        let presentation = |id: &str| {
            let value = entries.get(&format!("view/{id}"))?;
            let content = if value["kind"] == "terminal" { None } else { live.get(id) };
            Some(crate::ui_model::view::resolution_metadata(value, content))
        };
        let candidate = crate::ui_model::view::shown(view, &presentation, &renders);
        if candidate.0.as_deref().and_then(&presentation).is_some_and(|v| v["kind"] == "terminal") {
            persisted
        } else { candidate } // panel-only live presentation/fallback stays dynamic
    }

    fn open_safe_chooser(&mut self) {
        self.pending_popup = None;
        self.drop_popup_reveal(false);
        self.safe_selected=self.ws.safe_mode_allow.clone();
        self.pstate.remove("@popup");
        self.set_overlay(Some(Overlay::Popup { view:SAFE_MODE_VIEW.into(),width:76,ctx:json!({}) }));
    }

    /// Recovery UI is the shared model's content (`ui_model::recovery`), never published or supplied by an extension.
    fn safe_chooser_value(&self) -> Value {
        recovery::safe_chooser(&self.ws, &self.safe_selected)
    }

    /// A panel's value: the view entry with its live content merged over it.
    fn panel_value(&self, view: &str) -> Arc<Value> { self.panel_value_for(view,view) }

    /// Row projection is shared by paint, hit testing and keyboard navigation. Only a painted title control
    /// authorizes lifting; popups and unpaintable/narrow titles retain their ordinary inline rows.
    fn panel_value_for(&self, key: &str, view: &str) -> Arc<Value> {
        self.status_projection(key,self.effective_panel(key,self.panel_source(view)))
    }

    fn status_projection(&self, key: &str, value: Arc<Value>) -> Arc<Value> {
        if self.hit.title_actions.iter().any(|(_,view,a)|view==key&&a["args"]["action"]=="status") {return value;}
        let pages=value["pages"].as_array().map(Vec::len).unwrap_or(1).max(1);
        let has_status=(0..pages).any(|page|!panel::status_items(&value,&panel::State{page,..Default::default()}).is_empty());
        if has_status {Arc::new(panel::inline_status(&value))}else{value}
    }

    fn input_source_id(&self,key:&str)->String{if key=="@popup"{if let Some(Overlay::Popup{view,..})=self.overlay.as_ref().filter(|o|matches!(o,Overlay::Popup{..})).or(self.under.as_ref()){return self.real_view(view).into();}}self.real_view(key).into()}

    fn panel_source(&self, view: &str) -> Arc<Value> {
        if view=="@popup"{let source=self.input_source_id(view);if source!=view{return self.panel_source(&source);}}
        if let Some(source) = view.strip_prefix("@status:") {
            let value = self.effective_panel(source,self.panel_source(source));
            let state = self.pstate.get(source).cloned().unwrap_or_default();
            return Arc::new(panel::status_panel(&panel::status_items(&value, &state)));
        }
        if view==panel::SIZE_DETAILS_VIEW { return Arc::new(panel::size_details()); }
        if view==SAFE_MODE_VIEW { return Arc::new(self.safe_chooser_value()); }
        if let Some(value) = self.panel_values.lock().unwrap().get(view).cloned() { return value; }
        // A pane keeps its view id; its content may come from the view's fallback (D29).
        let (shown, chain) = self.shown_view(view);
        let (mut v, mut deps) = compose::resolve(shown.as_deref().unwrap_or(view), &self.ws.entries, &self.ws.live);
        deps.extend(chain);
        self.panel_dependencies.lock().unwrap().insert(view.into(), deps);
        window::mark_current(&mut v, self.window.shown(&self.ws).as_deref());
        let v = Arc::new(v);
        let source=self.input_source_id(view);if !self.panel_input_models.lock().unwrap().contains_key(&source){let signature=stack_input::signature(&v);let cost=crate::limits::encoded_bytes(&signature);self.panel_input_models.lock().unwrap().insert(source,signature,cost);}
        let bytes=crate::limits::encoded_bytes(&v);self.panel_values.lock().unwrap().insert(view.to_string(),v.clone(),bytes);
        v
    }

    fn invalidate_panel(&mut self, source: &str) -> (HashSet<String>,HashSet<String>) {
        let affected = {
            let mut deps = self.panel_dependencies.lock().unwrap();
            let mut values = self.panel_values.lock().unwrap();
            let mut affected = HashSet::from([source.to_string()]);
            affected.extend(deps.iter().filter(|(_,d)|d.contains(source)).map(|(view,_)|view.clone()));
            affected.extend(self.occurrences.iter().filter(|(_,o)|o.view==source).map(|(key,_)|key.clone()));
            if [&self.overlay,&self.under].iter().any(|o|matches!(o,Some(Overlay::Popup{view,..}) if affected.contains(view))){affected.insert("@popup".into());}
            values.retain(|view,_|!affected.contains(view));
            deps.retain(|view,_|self.occurrences.contains_key(view)||self.ws.entries.contains_key(&format!("view/{view}")));
            affected
        };
        let sources:HashSet<_>=affected.iter().map(|key|self.input_source_id(key)).collect();let mut changed_sources=HashSet::new();
        for view in sources{let old=self.panel_input_models.lock().unwrap().get(&view).cloned();let next=stack_input::signature(&self.panel_source(&view));if old.as_ref()!=Some(&next){changed_sources.insert(view.clone());}let cost=crate::limits::encoded_bytes(&next);self.panel_input_models.lock().unwrap().insert(view.clone(),next,cost);if !self.ws.entries.contains_key(&format!("view/{view}")){self.panel_values.lock().unwrap().remove(&view);self.panel_input_models.lock().unwrap().remove(&view);}}
        let input_changed:HashSet<_>=affected.iter().filter(|key|changed_sources.contains(&self.input_source_id(key))).cloned().collect();
        self.panel_revision=self.panel_revision.saturating_add(1);
        {let mut revisions=self.panel_revisions.lock().unwrap();for key in &input_changed{revisions.insert(key.clone(),self.panel_revision);}}
        self.resync_lazy_panels(Some(&affected));
        // Events can be followed by mouse release before the next frame. Validate against fresh rendered
        // cells now, not stale hits, without discarding a gesture for an unrelated row's publication.
        let selected: Vec<_> = self.panel_selections.iter().filter(|(_, s)| affected.contains(&s.view))
            .filter_map(|(key, s)| self.hit.panels.get(key).map(|h| (key.clone(), s.view.clone(), h.area))).collect();
        let icons = Icons::new(if self.ws.safe_mode { None } else { self.ws.entries.get(icons::ENTRY) }, self.nerd_icons());
        for (key, view, area) in selected {
            let value = self.panel_value_for(&key,&view);
            let mut state = self.pstate.get(&key).cloned().unwrap_or_default();
            let hits = self.render_panel(&key, &mut Buffer::empty(area), area, &value, &mut state, false,
                &Palette::default(), &icons);
            // The validation render already prepared this publication. Keep its row caches for
            // the real frame, without persisting the render-only selection hold or follow state.
            if let Some(stored) = self.pstate.get_mut(&key) { stored.prepared = state.prepared; }
            self.refresh_panel_selection(&key, &hits);
        }
        (affected,input_changed)
    }

    fn resync_lazy_panels(&mut self, affected: Option<&HashSet<String>>) {
        let panels: Vec<_> = self.pstate.keys().filter_map(|key| {
            if self.retired_inputs.contains(key){return None;}
            let view = if key == "@popup" {
                [&self.overlay, &self.under].into_iter().find_map(|o| match o {
                    Some(Overlay::Popup { view, .. }) => Some(view.clone()), _ => None,
                })?
            } else { key.clone() };
            affected.is_none_or(|views| views.contains(&view)).then(|| (key.clone(), view))
        }).collect();
        for (key, view) in panels {
            let drawable = self.view_kind(&view) == "panel";
            let value = if drawable { self.panel_source(&view) } else { Arc::new(Value::Null) };
            if let Some(state) = self.pstate.get_mut(&key) {
                if !drawable { state.release_presentation(); }
                state.resync_lazy_for(&value, panel::SUPPORTED);
                if let Some(notice) = state.retire_composers_for(&value, panel::SUPPORTED).last() { self.composer_closed = Some(notice.clone()); }
            }
        }
    }

    /// Keys for a panel (in a pane or a popup). Returns whether it used the key.
    fn row_hint_key(&self, key: &str, value: &Value, state: &mut panel::State, k: &KeyEvent, detail: bool) -> bool {
        let was_hint = state.hint_focus.is_some();
        state.bind_hint_epoch(self.input_epoch(key));
        if !self.input_paint_current(key) { return was_hint && k.code == KeyCode::Enter; }
        let hits = self.hit.panels.get(key).and_then(|hits| if detail { hits.detail.as_deref() } else { Some(hits) });
        let targets = hits.map(|hits| hits.hints.iter().map(|(_, target)| target.clone()).collect::<Vec<_>>()).unwrap_or_default();
        hints::row_key(value, state, k, &targets)
    }

    fn panel_key(&mut self, key: &str, view: &str, k: KeyEvent, ctx: Value) -> bool {
        let value = self.panel_value_for(key, view);
        self.pstate.entry(key.into()).or_default().prepare_for(&value, panel::SUPPORTED);
        let before = self.toggle_watch(key, view);
        let handled = self.panel_key_inner(key, view, k, ctx.clone());
        if let Some(state) = self.pstate.get_mut(key) {
            state.remember_selection();
            state.sync_hints(&panel::rows(&value, state));
            if let Some((_, detail)) = panel::selected_detail(&value, state) {
                if let Some(dst) = state.detail.as_deref_mut() { dst.sync_hints(&panel::rows(&detail, dst)); }
            }
        }
        self.fire_toggles(key, view, before, ctx);
        handled
    }

    /// Rows whose opening or closing their panel wants to hear about (`on_toggle`, feature `lazy_children`), and
    /// whether each is open now; None while an outer call already watches (only the outermost one reports).
    fn toggle_watch(&mut self, key: &str, view: &str) -> Option<HashMap<String, bool>> {
        self.toggle_depth += 1;
        if self.toggle_depth > 1 { return None; }
        Some(self.watched_rows(key, view).into_iter().filter(|r| r.item["on_toggle"].is_object() && panel::disclosable(r)).map(|r| (r.id, r.expanded)).collect())
    }

    /// A panel's rows and, when a list row with a detail panel is selected, that detail's rows, for
    /// `toggle_watch`/`fire_toggles`: a lazy row may sit in either. Keys are scoped so they never collide, whatever
    /// characters ids hold: `r<id>` for the list, `d<len>:<owner><id>` for the detail of the selected list row
    /// `<owner>` (its byte length first, so owner and id cannot trade characters). Selecting another row changes the
    /// owner, so it is never a toggle.
    fn watched_rows(&self, key: &str, view: &str) -> Vec<panel::Flat> {
        let value = self.panel_value_for(key,view);
        let st = self.pstate.get(key).cloned().unwrap_or_default();
        let mut rows: Vec<panel::Flat> = panel::rows(&value, &st).into_iter().map(|mut r| { r.id = format!("r{}", r.id); r }).collect();
        if let Some((owner, detail)) = panel::selected_detail(&value, &st) {
            let mut root = st.clone();
            panel::sync_detail(&mut root, &owner);
            let dst = root.detail.as_deref().cloned().unwrap_or_default();
            rows.extend(panel::rows(&Arc::new(detail), &dst).into_iter().map(|mut r| { r.id = format!("d{}:{owner}{}", owner.len(), r.id); r }));
        }
        rows
    }

    /// Runs `on_toggle` for each watched row the user opened or closed, in the panel's context.
    fn fire_toggles(&mut self, key: &str, view: &str, before: Option<HashMap<String, bool>>, ctx: Value) {
        self.toggle_depth = self.toggle_depth.saturating_sub(1);
        let Some(before) = before else { return };
        if before.is_empty() { return; }
        let mut ctx = ctx;
        ctx["panel"] = json!(key);
        ctx["panel_view"] = json!(view);
        for r in self.watched_rows(key, view) {
            if before.get(&r.id).is_some_and(|was| *was != r.expanded) {
                if let Some((command, args)) = panel::toggle_command(&r.item, r.expanded) { self.run_command(&command, args, ctx.clone(), None); }
            }
        }
    }

    fn panel_key_inner(&mut self, key: &str, view: &str, k: KeyEvent, ctx: Value) -> bool {
        let mut ctx = ctx;
        ctx["panel"] = json!(key);
        ctx["panel_view"] = json!(view);
        let value = self.panel_value_for(key,view);
        let mut container = self.pstate.get(key).cloned().unwrap_or_default();
        container.prepare_for(&value, panel::SUPPORTED);
        // The focused pane is a full panel: its own pages, filter, facets and sort (core-protocol.md, list_detail).
        let focused_detail = container.detail_focus.then(|| panel::selected_detail(&value, &container)).flatten();
        let (active, active_state) = match &focused_detail {
            Some((_, detail)) => (detail, container.detail.as_deref().unwrap_or(&container)),
            None => (value.as_ref(), &container),
        };
        if k.code == KeyCode::Char('f') && k.modifiers.is_empty() && active_state.editing.is_none()
            && panel::option(active, active_state, "compact_facets") == true {
            let count = panel::facet_counts(active, active_state, panel::SUPPORTED).len();
            let choices = panel::compact_menus(active, active_state).into_iter().take(count).enumerate().map(|(i, menu)|
                json!({"label":menu["text"],"command":"client.panel","args":{"action":"compact_menu","index":i}})).collect::<Vec<_>>();
            if !choices.is_empty() {
                ctx["panel_pane"] = json!(if focused_detail.is_some() { "detail" } else { "list" });
                self.row_menu(&json!({"menu":choices}), ctx, None);
                return true;
            }
        }
        if let Some((id, detail)) = focused_detail.clone() {
            panel::sync_detail(&mut container, &id);
            let dst = container.detail.get_or_insert_with(Box::default);
            dst.prepare_for(&Arc::new(detail.clone()), panel::SUPPORTED);
            if self.row_hint_key(key, &detail, dst, &k, true) || pane_key(&detail, dst, &k, true) { self.pstate.insert(key.into(), container); return true; }
            if k.code == KeyCode::Char('/') && dst.editing.is_none() { self.pstate.insert(key.into(), container); self.filtering = Some(key.into()); self.filter_detail = true; return true; }
        } else if self.row_hint_key(key, &value, &mut container, &k, false) || pane_key(&value, &mut container, &k, false) {
            container.detail_focus = false;
            self.pstate.insert(key.into(), container);
            return true;
        }
        let pages = panel::page_titles(&value).len();
        // Typing in a composer: every key edits the draft (below), none switches pages, filters or searches.
        let typing = container.editing.is_some();
        // An active search: n/N step through matches, Esc ends it (feature search).
        if !typing && !container.search.is_empty() && matches!(k.code, KeyCode::Char('n') | KeyCode::Char('N') | KeyCode::Esc) {
            if k.code == KeyCode::Esc { container.search.clear(); container.end_current_navigation(); self.message.clear(); self.pstate.insert(key.into(), container); }
            else { self.pstate.insert(key.into(), container); self.search_step(key, view, if k.code == KeyCode::Char('n') { 1 } else { -1 }); }
            return true;
        }
        if !typing && k.code == KeyCode::Esc && container.end_current_navigation() {
            self.pstate.insert(key.into(), container);
            return true;
        }
        if !typing && pages>0 && matches!(k.code,KeyCode::Char('[')|KeyCode::Char(']')) {
            container.page=if k.code==KeyCode::Char(']'){(container.page+1)%pages}else{(container.page+pages-1)%pages};container.sel=0;container.top=0;container.clear_navigation_anchors();container.detail_focus=false;
            self.pstate.insert(key.into(),container);return true;
        }
        if let Some((id,_))=panel::selected_detail(&value,&container) {
            if !typing && matches!(k.code,KeyCode::Tab|KeyCode::BackTab) {
                panel::sync_detail(&mut container,&id);container.detail_focus=!container.detail_focus;self.pstate.insert(key.into(),container);return true;
            }
        }
        if !typing && k.code==KeyCode::Char('/') {
            // `/` searches panels that ask for it (`search: true`), else filters.
            container.detail_focus=false;container.searching=value["search"]==true;
            if container.searching { container.search.clear(); container.search_hit=0; }
            self.pstate.insert(key.into(),container);self.filtering=Some(key.into());self.filter_detail=false;return true;
        }
        let selected=panel::selected_detail(&value,&container);
        let in_detail=container.detail_focus && selected.is_some();
        let composer_owner = in_detail.then(|| selected.as_ref().unwrap().0.clone());
        let (value,mut st)=if in_detail {let(id,v)=selected.unwrap();panel::sync_detail(&mut container,&id);(Arc::new(v),*container.detail.take().unwrap_or_default())}else{(value,container.clone())};
        st.prepare_for(&value, panel::SUPPORTED);
        let was_scrolling=st.manual_scroll;
        let rows = panel::rows(&value, &st);
        let transcript = rows.get(st.sel).is_some_and(|r| panel::kind(&r.item) == "terminal");
        if !transcript { st.manual_scroll=false; }
        let save=|mut root:panel::State,state:panel::State|{if in_detail{root.detail=Some(Box::new(state));root}else{state}};
        if transcript && st.editing.is_none() {
            let page = self.hit.panels.get(key).and_then(|hits| if in_detail { hits.detail.as_deref() } else { Some(hits) })
                .map(|hits| hits.text.lines.len().max(1)).unwrap_or(st.page_step.max(1));
            let top = match k.code {
                KeyCode::PageUp => Some(st.top.saturating_sub(page)),
                KeyCode::PageDown => Some(st.top.saturating_add(page)),
                KeyCode::Home => Some(0), KeyCode::End => Some(u16::MAX as usize),
                KeyCode::Up | KeyCode::Char('k') if panel::single_transcript(&rows) => Some(st.top.saturating_sub(1)),
                KeyCode::Down | KeyCode::Char('j') if panel::single_transcript(&rows) => Some(st.top.saturating_add(1)),
                _ => None,
            };
            if let Some(top) = top {
                st.manual_scroll = true; st.top = top;
                self.pstate.insert(key.into(), save(container, st)); return true;
            }
            // A transcript is data, including any accidentally supplied root command.
            if matches!(k.code, KeyCode::Enter | KeyCode::Char(' ')) { return true; }
        }
        // A wheel-scrolled pane may have moved its selection out of view: reveal before activating.
        // Not while typing: Enter/Space then belong to the draft (relay-153).
        if was_scrolling && st.editing.is_none() && matches!(k.code,KeyCode::Enter|KeyCode::Char(' ')){self.pstate.insert(key.into(),save(container,st));return true;}
        // Composer (feature composer): while typing, keys edit its draft (the prefix was handled before).
        if let Some(id) = st.editing.clone() {
            // PgUp/PgDn while typing scroll the conversation above the composer (the editor has no use for them).
            if matches!(k.code, KeyCode::PageUp | KeyCode::PageDown) {
                let page = st.page_step.max(1);
                st.manual_scroll = true;
                st.top = if k.code == KeyCode::PageUp { st.top.saturating_sub(page) } else { st.top.saturating_add(page) };
                self.pstate.insert(key.to_string(), save(container, st));
                return true;
            }
            if let Some(item) = rows.iter().find(|r| r.id == id && panel::kind(&r.item) == "composer").map(|r| r.item.clone()) {
                if item["_tui_tiny"]==true{self.message=panel::PANE_TOO_SMALL.into();return true;}
                let name = keys::name(&k).unwrap_or_default();
                let width = self.hit.panels.get(key)
                    .and_then(|h| if in_detail { h.detail.as_deref() } else { Some(h) })
                    .and_then(|h| h.composers.iter().find(|(_, i, _)| rows.get(*i).is_some_and(|r| r.id == id)))
                    .map(|(r, _, _)| r.width as usize);
                let comp = st.composers.entry(id.clone()).or_insert_with(|| Composer::new(&item));
                let mut send = None;
                if !comp.read_only() { comp.notice = None; }
                if name == "Tab" { st.editing = None; st.chip = if item["_tui_compact"]==true{0}else{1}; }
                else if comp.read_only() {
                    if name == "Esc" { st.editing = None; }
                    else if name == if comp.editor.submit_ctrl { "C-Enter" } else { "Enter" } {
                        send = Some(comp.submit_args(&item)); // Send admission belongs only to the shared fence.
                    } else { self.message = activation::PENDING.into(); }
                } else {
                    match width.map(|w| comp.key_wrapped(&name, w)).unwrap_or_else(|| comp.key(&name)) {
                        Outcome::Submit => send = Some(comp.submit_args(&item)),
                        Outcome::Leave => st.editing = None,
                        Outcome::Refused => self.message = "too long: the composer's size limit".into(),
                        _ => {}
                    }
                }
                // relay-153: editing the draft (typing, deleting, cursor moves, new lines, paste, leaving the editor)
                // never moves the conversation: a scrolled-up reader stays where it was. Only sending follows the end.
                if send.is_none() { st.manual_scroll = was_scrolling; }
                self.pstate.insert(key.to_string(), save(container, st));
                if let Some(args) = send { self.send_composer(key, &id, &item, args, ctx, composer_owner); }
                return true;
            }
            st.editing = None;
        }
        // Editing above may have retired a stale draft identity; a repeat still cannot fall into a row control.
        if k.kind != KeyEventKind::Press && matches!(k.code, KeyCode::Enter | KeyCode::Char(' ')) { return true; }
        if matches!(k.code, KeyCode::Up | KeyCode::Down | KeyCode::PageUp | KeyCode::PageDown | KeyCode::Home | KeyCode::End
            | KeyCode::Left | KeyCode::Right | KeyCode::Char('j' | 'k' | 'h' | 'l' | 'g' | 'G')) {
            st.begin_current_navigation();
        }
        // No neutral band means no implicit row target. Editing and explicit mouse controls keep their paths.
        if st.current_hidden { self.pstate.insert(key.into(), save(container, st)); return true; }
        if let Some(r) = rows.get(st.sel).filter(|r| panel::kind(&r.item) == "composer") {
            let (item, id) = (r.item.clone(), r.id.clone());
            if item["_tui_tiny"]==true||(self.has_stack_ancestor(key)&&!self.panel_context_visible(key)){self.message=if item["_tui_tiny"]==true{panel::PANE_TOO_SMALL}else{self.panel_context_notice(key)}.into();return true;}
            let compact=item["_tui_compact"]==true;
            if compact{st.chip=0;}
            let buttons = if compact{Vec::new()}else{crate::ui_model::composer::buttons(&item)};
            let c = st.composers.entry(id.clone()).or_insert_with(|| Composer::new(&item));
            if !c.read_only() { c.notice = None; }
            let mut handled = true;
            match k.code {
                KeyCode::Left => st.chip = st.chip.saturating_sub(1),
                KeyCode::Right => st.chip = (st.chip + 1).min(buttons.len()),
                KeyCode::Enter | KeyCode::Char(' ') | KeyCode::Char('i') if st.chip == 0 => { st.editing = Some(id.clone()); }
                KeyCode::Enter | KeyCode::Char(' ') => {
                    use crate::ui_model::composer::Button;
                    let Some(pressed) = buttons.get(st.chip - 1).cloned() else { return true };
                    let pos = self.row_position(key, st.sel);
                    let button_index=st.chip;
                    let comp = st.composers.get_mut(&id).unwrap();
                    if comp.read_only() && !matches!(&pressed, Button::Send) {
                        self.message = activation::PENDING.into();
                        self.pstate.insert(key.to_string(), save(container, st));
                        return true;
                    }
                    match pressed {
                    Button::Send => {
                        let args = comp.submit_args(&item);
                        let empty = comp.editor.string().trim().is_empty();
                        self.pstate.insert(key.to_string(), save(container, st));
                        if empty { self.message = "nothing to send".into(); } else { self.send_composer(key, &id, &item, args, ctx, composer_owner); }
                        return true;
                    }
                    Button::Command(b) => {
                        // Runs in the panel's context, like a row's action; the draft stays.
                        self.pstate.insert(key.to_string(), save(container, st));
                        let mut ctx = ctx;
                        ctx["panel"] = json!(key);
                        ctx["panel_view"] = json!(view);
                        ctx["row"]=json!(id);
                        ctx["panel_pane"]=json!(if in_detail { "detail" } else { "list" });
                        ctx["panel_detail_owner"]=json!(composer_owner);
                        ctx["_tui_control"]=json!(["composer.button",button_index]);
                        self.activate_item(Item::from_entry(&b), ctx, pos);
                        return true;
                    }
                    Button::Choice(arg, v) => { comp.values.insert(arg, v); }
                    Button::Select(arg) => if let Some(ctl) = crate::ui_model::composer::controls(&item).into_iter().find(|c| c["arg"] == arg.as_str()) {
                        // A select control: pick a value for this composer only (client-local until Send).
                        let menu = json!({"command": "client.composer", "args": {"action": "set", "panel": key, "row": id, "arg": arg},
                            "value": comp.values.get(&arg).cloned().unwrap_or(Value::Null), "options": ctl["options"].clone(),
                            "text":ctl["text"],"options_title":ctl["options_title"],"options_description":ctl["options_description"]});
                        self.pstate.insert(key.to_string(), save(container, st));
                        let anchor=Arc::new(picker::Anchor {panel:key.to_string(),row:id,detail:composer_owner});
                        self.options_menu_anchored(&menu, ctx, pos, Some(anchor));
                        return true;
                    }
                    }
                }
                _ => handled = false,
            }
            if handled { self.pstate.insert(key.to_string(), save(container, st)); return true; }
        }
        let mut run = None;
        let chips = rows.get(st.sel).filter(|r| panel::kind(&r.item) == "chips").map(|r| r.item["chips"].as_array().map(|a| a.len()).unwrap_or(0));
        match k.code {
            KeyCode::Left | KeyCode::Char('h') if chips.is_some() => st.chip = st.chip.saturating_sub(1),
            KeyCode::Right | KeyCode::Char('l') if chips.is_some() => st.chip = (st.chip + 1).min(chips.unwrap_or(1).saturating_sub(1)),
            KeyCode::Up | KeyCode::Char('k') => st.sel = panel::step(&rows, st.sel, -1),
            KeyCode::Down | KeyCode::Char('j') => st.sel = panel::step(&rows, st.sel, 1),
            KeyCode::PageUp => st.sel = panel::step(&rows, st.sel, -(st.page_step.max(1) as i64)),
            KeyCode::PageDown => st.sel = panel::step(&rows, st.sel, st.page_step.max(1) as i64),
            KeyCode::Home | KeyCode::Char('g') => st.sel = panel::first(&rows),
            KeyCode::End | KeyCode::Char('G') => st.sel = panel::last(&rows),
            KeyCode::Left | KeyCode::Char('h') => panel::left(&rows, &mut st),
            KeyCode::Right | KeyCode::Char('l') => panel::right(&rows, &mut st),
            KeyCode::Char(']') | KeyCode::Tab if pages > 0 => {
                st.page = (st.page + 1) % pages;
                st.sel = 0;
                st.top = 0;
                st.clear_navigation_anchors();
            }
            KeyCode::Char('[') | KeyCode::BackTab if pages > 0 => {
                st.page = (st.page + pages - 1) % pages;
                st.sel = 0;
                st.top = 0;
                st.clear_navigation_anchors();
            }
            KeyCode::Char('/') => {
                self.filtering = Some(key.to_string());
            }
            KeyCode::Char('m') => {
                if let Some(r) = rows.get(st.sel) {
                    let item = r.item.clone();
                    ctx["row"] = json!(r.id);
                    ctx["panel_pane"] = json!(if in_detail { "detail" } else { "list" });
                    if in_detail { ctx["panel_detail_owner"] = json!(composer_owner); }
                    ctx["_tui_control"]=json!("row.menu");
                    self.pstate.insert(key.to_string(), save(container,st));
                    self.row_menu(&item, ctx, None);
                    return true;
                }
            }
            KeyCode::Enter | KeyCode::Char(' ') => {
                st.end_current_navigation();
                let at = st.sel;
                run = panel::activate(&rows, &mut st, at);
            }
            _ => return false,
        }
        let sel = st.sel;
        let chip = st.chip;
        self.pstate.insert(key.to_string(), save(container,st));
        if let Some(item) = run {
            if let Some(row)=rows.get(sel) {
                ctx["row"]=json!(row.id);
                ctx["panel_pane"]=json!(if in_detail { "detail" } else { "list" });
                if in_detail { ctx["panel_detail_owner"]=json!(composer_owner); }
                ctx["_tui_control"]=if panel::kind(&row.item)=="chips" {json!(["chip",chip])} else {json!("row")};
            }
            if item["options"].is_array() {
                let at = self.row_position(key, sel);
                self.options_menu(&item, ctx, at);
            } else {
                self.activate_item(Item::from_entry(&json!({"label": item["text"], "command": item["command"], "args": item["args"], "input": item["input"], "pick": item["pick"], "prefill": item["prefill"]})), ctx, None);
            }
        }
        true
    }

    /// Send a composer's draft: its command with args, control values and text; the draft is cleared only after
    /// a successful reply (on an error it stays, and the error is shown).
    fn send_composer(&mut self, key: &str, id: &str, item: &Value, args: Value, ctx: Value, detail_for: Option<String>) {
        if item["_tui_tiny"]==true {self.message=panel::PANE_TOO_SMALL.into();return;}
        let guarded=self.occurrences.contains_key(key)||self.panel_source(key)["adaptive"].is_object();
        if guarded {if !self.composer_input_allowed(key,id,detail_for.as_deref()){return;}}else if !self.stack_input_allowed(key){return;}
        let Some(command) = item["command"].as_str().map(String::from) else { self.message = "composer has no command".into(); return };
        if !self.connected { self.message = "core disconnected; nothing sent".into(); return; }
        let Some(root) = self.pstate.get(key) else { return };
        if let Some(owner) = detail_for.as_deref() {
            if root.detail_for != owner || root.detail.is_none() { return; }
        }
        let mut ctx = ctx;
        ctx["panel"] = json!(key);
        ctx["panel_view"] = json!(self.panel_view_for(key));
        ctx["panel_pane"] = json!(if detail_for.is_some() { "detail" } else { "list" });
        ctx["panel_detail_owner"] = json!(detail_for);
        ctx["row"] = json!(id);
        ctx["_tui_control"] = json!("composer.send");
        let Ok(control) = self.begin_control_command(&command, &args, &ctx) else { return };
        let read_only = self.control_read_only(control);
        let root = self.pstate.get_mut(key).unwrap();
        let st = if detail_for.is_some() { root.detail.as_deref_mut().unwrap() } else { root };
        let c = st.composers.entry(id.into()).or_insert_with(|| Composer::new(item));
        self.next_composer_send += 1;
        c.send_id = self.next_composer_send;
        if let Err(message) = c.begin_send(item) {
            self.pending_controls.remove(&control);
            self.message = message.into(); return;
        }
        c.pending_send = if item["clear_on_submit"] == true { Default::default() } else { read_only };
        let sent = ComposerSend { key: key.into(), row: id.into(), text: args["text"].as_str().unwrap_or("").into(), send_id: c.send_id, detail_for, queued: item["clear_on_submit"] == true };
        if let Some(context) = ctx.as_object_mut() { context.remove("send_id"); }
        if let Some(id) = crate::send_timing::new_send_id() { ctx["send_id"] = json!(id); }
        let args = with_arg(&args, "context", ctx);
        self.invoke_with_control(&command, args, Some(sent), None, Some(control));
    }

    /// `client.composer {action: set {panel, row, arg, value} | focus | send {set?}}` (client-local).
    fn composer_command(&mut self, args: &Value, ctx: &Value) {
        let Some(resolved)=self.occurrence_target("client.composer",args,ctx,"panel")else{return};
        let args=&resolved;
        let requested = args["panel"].as_str().or_else(|| ctx["panel"].as_str()).or_else(|| self.leaves.get(self.focus).map(String::as_str)).unwrap_or("").to_string();
        let popup = self.overlay.clone_popup().or_else(|| self.under.clone_popup());
        let popup_view = match &popup { Some(Overlay::Popup {view,..}) => Some(view.as_str()), _ => None };
        let key = if requested == "@popup" || popup_view == Some(requested.as_str()) { "@popup".to_string() } else { requested };
        let view = if key == "@popup" {
            let Some(view) = popup_view else { self.message = "input target is not available".into(); return; };
            if !args["panel"].is_string() && ctx["panel_view"].as_str().is_some_and(|old| old != view) {
                self.message = "input target is not available".into(); return;
            }
            view.to_string()
        } else if args["panel"].is_string() { key.clone() } else { ctx["panel_view"].as_str().unwrap_or(&key).to_string() };
        if matches!(args["action"].as_str(),Some("edit"|"recover"|"forget"|"previous"|"next")) && key != "@popup" && !self.leaves.contains(&key) {
            self.message = "input target is not available".into(); return;
        }
        let value = self.panel_value_for(&key,&view);
        let mut root = self.pstate.get(&key).cloned().unwrap_or_default();
        let detail = root.detail_focus.then(|| panel::selected_detail(&value, &root)).flatten();
        let in_detail = detail.is_some();
        let (value, mut st) = if let Some((owner, value)) = detail {
            panel::sync_detail(&mut root, &owner);
            (Arc::new(value), *root.detail.take().unwrap_or_default())
        } else { (value, root.clone()) };
        let rows = panel::rows(&value, &st);
        let Some((at, r)) = rows.iter().enumerate().find(|(_, r)| panel::kind(&r.item) == "composer" && args["row"].as_str().is_none_or(|id| id == r.id)) else {
            self.message = "no composer here".into();
            return;
        };
        let (item, id) = (r.item.clone(), r.id.clone());
        if matches!(args["action"].as_str(), Some("previous" | "next")) {
            if item["_tui_tiny"] == true { self.message = panel::PANE_TOO_SMALL.into(); return; }
            let guarded = self.occurrences.contains_key(&key) || self.panel_source(&key)["adaptive"].is_object();
            if guarded {
                let owner = in_detail.then_some(root.detail_for.as_str());
                if !self.composer_input_allowed(&key, &id, owner) { return; }
            } else if !self.stack_input_allowed(&key) { return; }
        }
        let comp = st.composers.entry(id.clone()).or_insert_with(|| Composer::new(&item));
        let read_only=comp.read_only();
        if read_only && args["action"] != "send" { self.message = activation::PENDING.into(); return; }
        if !read_only {
            comp.notice = None;
            for (k, v) in args["set"].as_object().into_iter().flatten() { comp.values.insert(k.clone(), v.clone()); }
        }
        let mut send = None;
        let mut recovery_menu = None;
        let mut focus_target = false;
        match args["action"].as_str().unwrap_or("focus") {
            "forget" => {
                let submission = args["submission"].as_u64();
                comp.recoveries.retain(|r| Some(r.id) != submission);
                self.message = "Local recovery copy removed; queued input was not cancelled".into();
            }
            "edit" | "recover" => {
                if args["action"] == "recover" && args["submission"].is_null() && comp.recoveries.len() > 1 {
                    let items = comp.recoveries.iter().flat_map(|r| {
                        let preview: String = r.text.replace('\n', " ").chars().take(70).collect();
                        [json!({"label":format!("Edit {} submission · {preview}", if r.pending {"pending"} else {"unconfirmed"}),
                                "command":"client.composer","args":{"panel":key,"row":id,"action":"recover","submission":r.id}}),
                         json!({"label":"Remove local recovery copy (does not cancel a send)","command":"client.composer",
                                "args":{"panel":key,"row":id,"action":"forget","submission":r.id}})]
                    }).map(|item| Item::from_entry(&item)).collect();
                    recovery_menu = Some(items);
                } else {
                    let recovery = match args["submission"].as_u64() {
                        Some(submission) => comp.recoveries.iter().find(|r| r.id == submission),
                        None => comp.recoveries.first(),
                    };
                    let text = if args["action"] == "recover" { recovery.map(|r| r.text.clone()) } else { args["text"].as_str().map(String::from) };
                    match text.as_deref().ok_or("no submitted text retained").and_then(|text| comp.edit_text(text)) {
                        Ok(()) => { st.sel = at; st.editing = Some(id.clone()); st.chip = 0; focus_target = true; }
                        Err(message) => { self.message = message.into(); }
                    }
                }
            }
            "previous" | "next" => {
                if comp.navigate_history(if args["action"] == "previous" { -1 } else { 1 }) == Outcome::Refused {
                    self.message = "history entry exceeds the input size limit; draft unchanged".into();
                }
                st.sel = at; st.editing = Some(id.clone()); st.chip = 0;
            }
            "set" => { if let Some(arg) = args["arg"].as_str() { comp.values.insert(arg.into(), args["value"].clone()); } }
            "send" => { if comp.editor.string().trim().is_empty() { self.message = "nothing to send".into(); } else { send = Some(comp.submit_args(&item)); } }
            _ => { st.sel = at; st.editing = Some(id.clone()); st.chip = 0; }
        }
        let owner = in_detail.then(|| root.detail_for.clone());
        if in_detail { root.detail = Some(Box::new(st)); } else { root = st; }
        self.pstate.insert(key.clone(), root);
        if let Some(items) = recovery_menu {
            self.open_over(Overlay::Menu {items,ctx:ctx.clone(),sel:0,at:Position::default(),query:String::new(),mouse:false,title:None,description:None});
        }
        if focus_target {
            self.pending_popup = None; self.drop_popup_reveal(false); self.under = None;
            if key == "@popup" { self.set_overlay(popup); self.pending_focus = None; }
            else {
                self.set_overlay(None); self.unzoom();
                if let Some(at) = self.leaves.iter().position(|view| view == &key) { self.focus = at; }
                self.pending_focus = Some(key.clone());
            }
        }
        if let Some(a) = send { self.send_composer(&key, &id, &item, a, ctx.clone(), owner); }
    }

    /// Composer `autofocus`: when a pane gains focus, typing goes straight into its composer.
    fn autofocus(&mut self) {
        let Some(view) = self.leaves.get(self.focus).cloned() else { return };
        if self.autofocused.as_deref() == Some(view.as_str()) { return; }
        self.autofocused = Some(view.clone());
        if self.view_kind(&view) != "panel" { return; }
        let value = self.panel_value(&view);
        let mut st = self.pstate.get(&view).cloned().unwrap_or_default();
        let rows = panel::rows(&value, &st);
        if let Some((at, r)) = rows.iter().enumerate().find(|(_, r)| panel::kind(&r.item) == "composer" && r.item["autofocus"] == true) {
            st.sel = at;
            st.editing = Some(r.id.clone());
            self.pstate.insert(view, st);
        }
    }

    /// Paste into the multi-line prompt or the composer being typed into; true when it went there.
    fn paste_text(&mut self, text: &str) -> bool {
        if let Some(Overlay::Input { multi, text: line, .. }) = self.overlay.as_mut() {
            match multi {
                Some(ed) => { if ed.insert(text) == Outcome::Refused { self.message = "paste refused: over the prompt's size limit".into(); } }
                None => line.push_str(&text.replace(['\n', '\r'], " ")),
            }
            return true;
        }
        if self.overlay.is_some() { return false; }
        let Some(view) = self.leaves.get(self.focus).cloned() else { return false };
        if self.stack_title.is_some(){self.message="Paste refused: child title has focus; nothing retained or replayed".into();return true;}
        if self.view_kind(&view)=="panel" && self.has_stack_ancestor(&view) && (!self.stack_mouse_input_allowed(&view)||!self.panel_context_visible(&view)){self.message=if self.hit.viewports.get(&view).is_some_and(|v|!v.fits){self.panel_context_notice(&view).into()}else{"Paste refused: complete target/input context is not visible; nothing retained or replayed".into()};return true;}
        if let Some(st) = self.pstate.get(&view) {
            if let Some(id) = st.editing.as_deref() {
                if panel::rows(&self.panel_value(&view),st).iter().any(|row|row.id==id&&row.item["_tui_tiny"]==true) {
                    self.message=panel::PANE_TOO_SMALL.into();return true;
                }
            }
        }
        let Some(st) = self.pstate.get_mut(&view) else { return false };
        let Some(id) = st.editing.clone() else { return false };
        match st.composers.get_mut(&id) {
            Some(c) => {
                if c.read_only() { self.message = activation::PENDING.into(); }
                else {
                    c.notice = None;
                    if c.insert(text) == Outcome::Refused { self.message = "paste refused: over the composer's size limit".into(); }
                }
                true
            }
            None => false,
        }
    }

    /// Where a panel row was drawn, for anchoring dropdowns under it.
    fn row_position(&self, key: &str, row: usize) -> Option<Position> {
        let root_hits = self.hit.panels.get(key)?;
        let state=self.pstate.get(key);
        let detail=state.is_some_and(|s|s.detail_focus);
        let hits=if detail{root_hits.detail.as_deref()?}else{root_hits};
        let chip = state.map(|s|if detail{s.detail.as_deref().map(|s|s.chip).unwrap_or(0)}else{s.chip}).unwrap_or(0);
        let r = hits.chips.iter().find(|(_, r, c)| *r == row && *c == chip).map(|x| x.0).or_else(|| hits.rows.iter().find(|(_, i)| *i == row).map(|x| x.0))?;
        Some(Position { x: r.x, y: r.y + 1 })
    }

    fn picker_surface(&self, anchor: &picker::Anchor) -> Option<Rect> {
        let state=self.pstate.get(&anchor.panel)?;
        if anchor.detail.as_deref().is_some_and(|owner|state.detail_for.as_str()!=owner) {return None;}
        let hits=self.hit.panels.get(&anchor.panel)?;
        let hits=if anchor.detail.is_some() {hits.detail.as_deref()?} else {hits};
        let index=hits.row_ids.iter().find(|(_,id)|id.as_str()==anchor.row.as_str()).map(|(index,_)|*index)?;
        hits.surfaces.iter().find(|(_,row,complete)|*row==index && *complete).map(|(rect,_,_)|*rect)
    }

    /// A pick-one menu for anything with `options`: choosing runs its command with `value` added.
    fn options_menu(&mut self, item: &Value, ctx: Value, at: Option<Position>) {
        self.options_menu_anchored(item,ctx,at,None);
    }

    fn options_menu_anchored(&mut self, item: &Value, ctx: Value, at: Option<Position>, anchor: Option<Arc<picker::Anchor>>) {
        let current = item["value"].clone();
        let items: Vec<Item> = item["options"]
            .as_array()
            .into_iter()
            .flatten()
            .enumerate().map(|(index,o)| {
                let mark = if o["value"] == current { "● " } else { "  " };
                Item {
                    label: format!("{mark}{}", o["label"].as_str().or_else(|| o["value"].as_str()).unwrap_or("?")),
                    control: Some(format!("option:{index}")),
                    hint: hints::text(&o["hint"]),
                    option_picker: true,
                    option_anchor: anchor.clone(),
                    icon: Value::Null,
                    icon_after: false,
                    command: item["command"].as_str().unwrap_or("").to_string(),
                    args: with_arg(&item["args"], "value", o["value"].clone()),
                    // An option with `input` asks for its value instead (e.g. "custom…"), as `text`.
                    input: o["input"].as_str().map(String::from),
                    pick: None,
                    view: None,
                    prefill: o.get("prefill").or_else(|| item.get("prefill")).cloned().unwrap_or(Value::Null),
                    label_context: None,
                    multiline: o["multiline"] == true || item["multiline"] == true,
                    max_bytes: item["max_bytes"].as_u64(),
                    group: None,
                    options: None,
                    title_action: None,
                }
            })
            .collect();
        if items.is_empty() || item["command"].as_str().is_none() {
            return;
        }
        // A select's options (a left click or Enter), not a right-click menu: long lists keep their filter line.
        let at = at.unwrap_or_default();
        self.open_over(Overlay::Menu { items, ctx, sel: 0, at, query: String::new(), mouse: false,
            title: item["options_title"].as_str().or_else(||item["text"].as_str()).filter(|s|!s.is_empty()).map(String::from),
            description: item["options_description"].as_str().filter(|s|!s.is_empty()).map(String::from) });
    }

    /// Reveal in a cloned pane state: unknown ids must not even reset a detail pane's owner or create state.
    fn reveal_panel(&mut self, key: &str, view: &str, args: &Value) -> bool {
        let value = self.panel_value_for(key,view);
        let mut root = self.pstate.get(key).cloned().unwrap_or_default();
        let detail = match args["pane"].as_str() { Some("detail") => true, Some("list") => false, _ => root.detail_focus };
        let selected = if detail { panel::selected_detail(&value, &root) } else { None };
        let (value, st) = match &selected {
            Some((id, v)) => { panel::sync_detail(&mut root, id); (Arc::new(v.clone()), root.detail.get_or_insert_with(Box::default).as_mut()) }
            None => (value, &mut root),
        };
        let row = args["row"].as_str().unwrap_or("");
        match panel::reveal(&value, st, row) {
            Some(notices) => {
                st.begin_current_navigation();
                if !notices.is_empty() { self.message = notices.join("; "); }
                self.pstate.insert(key.to_string(), root);
                true
            }
            None => { self.message = format!("client.panel: no row {row}"); false }
        }
    }

    /// Run one of a panel's `title_actions` (a click on it, or `client.panel {action: "title"}`): its menu, or its
    /// command in the panel's context.
    fn status_action(&mut self, view: &str, mut ctx: Value, at: Option<Position>) {
        let value = self.effective_panel(view,self.panel_source(view));
        let state = self.pstate.get(view).cloned().unwrap_or_default();
        let items = panel::status_items(&value, &state);
        ctx["panel"] = json!(view); ctx["panel_view"] = json!(self.real_view(view));
        if let Some(action) = items.first().filter(|_|items.len()==1).and_then(panel::status_action) { self.activate_item(Item::from_entry(&action), ctx, at); }
        else if !items.is_empty() {
            self.pstate.remove("@popup");
            self.open_over(Overlay::Popup { view:format!("@status:{view}"), width:72, ctx });
        }
    }

    fn title_action(&mut self, view: &str, action: &Value, ctx: Value, at: Option<Position>) {
        let mut ctx = ctx;
        let originals=self.panel_value(view)["title_actions"].as_array().cloned().unwrap_or_default();
        let index=ctx["_tui_title_index"].as_u64().map(|i|i as usize).or_else(|| {
            // Equal declarations still identify different controls. Mouse geometry only resolves their
            // declaration ordinal here; it is never part of the pending key.
            let before=at.map(|at|self.hit.title_actions.iter()
                .take_while(|(rect,key,_)|!((key==view||key=="@popup")&&rect.contains(at)))
                .filter(|(_,key,value)|(key==view||key=="@popup")&&value==action).count()).unwrap_or(0);
            originals.iter().enumerate().filter(|(_,value)|*value==action).nth(before).map(|(i,_)|i)
        });
        ctx["panel"] = json!(view);
        ctx["panel_view"] = json!(view);
        ctx["_tui_control"]=json!(["title",action["id"],index]);
        if let Some(actions) = action["_tui_title_overflow"].as_array() {
            let items = actions.iter().enumerate().map(|(i,action)| {
                let remaining=actions[i+1..].iter().filter(|value|*value==action).count();
                let index=originals.iter().enumerate().rev().filter(|(_,value)|*value==action).nth(remaining).map(|(i,_)|i);
                let mut item = Item::from_entry(action);
                item.control=index.map(|i|format!("title:{i}"));
                item.label = action["text"].as_str().unwrap_or("").to_string();
                item.title_action = Some((view.to_string(), action.clone()));
                item
            }).collect();
            let mouse = at.is_some();
            let at = at.or_else(|| self.hit.leaves.get(self.focus).map(|(_, rect, _)| Position { x: rect.x + 2, y: rect.y + 2 })).unwrap_or_default();
            self.open_over(Overlay::Menu { items, ctx, sel: 0, at, query: String::new(), mouse, title: Some("More actions".into()), description: None });
        } else if action["menu"].is_array() { self.row_menu(action, ctx, at) } else { self.activate_item(Item::from_entry(action), ctx, at) }
    }

    fn row_menu(&mut self, item: &Value, ctx: Value, at: Option<Position>) {
        let table_menu = panel::table_action_menu(item);
        let item = table_menu.as_ref().unwrap_or(item);
        let items: Vec<Item> = item["menu"].as_array().into_iter().flatten().enumerate().map(|(index,value)| {
            let mut item=Item::from_entry(value);
            if item.control.is_none() { item.control=Some(format!("menu:{index}")); }
            item
        }).filter(|i| !i.command.is_empty()).collect();
        if items.is_empty() {
            return;
        }
        let mouse = at.is_some();
        let at = at.or_else(|| self.hit.leaves.get(self.focus).map(|(_, o, _)| Position { x: o.x + 2, y: o.y + 2 })).unwrap_or_default();
        self.open_over(Overlay::Menu { items, ctx, sel: 0, at, query: String::new(), mouse, title:None, description:None });
    }

    fn on_filter_key(&mut self, k: KeyEvent) {
        let Some(key) = self.filtering.clone() else { return };
        if !self.filter_detail && self.pstate.get(&key).is_some_and(|s| s.searching) { return self.on_search_key(&key, k); }
        let view = self.panel_view_for(&key);
        let value = self.panel_value_for(&key,&view);
        let root = self.pstate.entry(key).or_default();
        let value = if self.filter_detail { panel::selected_detail(&value, root).map(|(_,v)| Arc::new(v)).unwrap_or(value) } else { value };
        let st = if self.filter_detail { root.detail.get_or_insert_with(Box::default).as_mut() } else { root };
        st.prepare_for(&value, panel::SUPPORTED);
        let keep = (panel::option(&value, st, "compact_facets") == true).then(|| panel::rows(&value, st).get(st.sel).map(|r|r.id.clone())).flatten();
        if !matches!(k.code, KeyCode::Enter) { st.clear_navigation_anchors(); }
        if !keys::name(&k).is_some_and(|name| edit_word_at_end(&mut st.filter, &name)) { match k.code {
            KeyCode::Esc => {
                st.filter.clear();
                self.filtering = None;
            }
            KeyCode::Enter => self.filtering = None,
            KeyCode::Backspace => {
                st.filter.pop();
            }
            KeyCode::Char(c) => {
                st.filter.push(c);
                st.sel = 0;
                st.top = 0;
            }
            _ => {}
        }
        }
        if panel::option(&value, st, "compact_facets") == true { panel::retain_selection(&value, st, keep.as_deref()); }
    }

    /// Typing a search (feature search): each change jumps to the first match; Enter keeps it for n/N, Esc ends it.
    fn on_search_key(&mut self, key: &str, k: KeyEvent) {
        let st = self.pstate.entry(key.to_string()).or_default();
        if !keys::name(&k).is_some_and(|name| edit_word_at_end(&mut st.search, &name)) { match k.code {
            KeyCode::Esc => { st.search.clear(); st.searching = false; self.filtering = None; self.message.clear(); return; }
            KeyCode::Enter => { st.searching = false; self.filtering = None; return; }
            KeyCode::Backspace => { st.search.pop(); }
            KeyCode::Char(c) => st.search.push(c),
            _ => return,
        } }
        st.search_hit = 0;
        let view = self.panel_view_for(key);
        self.search_step(key, &view, 0);
    }

    /// Show search match `search_hit + delta` (wrapping): open the rows around it and select it.
    fn search_step(&mut self, key: &str, view: &str, delta: i64) {
        let value = self.panel_value_for(key,view);
        let st = self.pstate.entry(key.to_string()).or_default();
        let hits = panel::search(&value, st, &st.search, panel::SUPPORTED);
        if hits.is_empty() {
            self.message = if st.search.is_empty() { String::new() } else { format!("/{}: no match", st.search) };
            return;
        }
        let n = hits.len() as i64;
        st.search_hit = (st.search_hit as i64 + delta).rem_euclid(n) as usize;
        let (id, open) = &hits[st.search_hit];
        for a in open { st.open.insert(a.clone(), true); }
        st.prepare_for(&value, panel::SUPPORTED);
        if let Some(i) = panel::rows(&value, st).iter().position(|r| r.id == *id) { st.sel = i; st.manual_scroll = false; }
        self.message = format!("/{}  {} of {}  n/N  Esc", st.search, st.search_hit + 1, n);
    }

    /// The view a panel state key shows (the key itself, or the popup's view).
    fn panel_view_for(&self, key: &str) -> String {
        if key == "@popup" {
            if let Some(view) = [&self.overlay,&self.under].into_iter().find_map(|o| match o {
                Some(Overlay::Popup {view,..}) => Some(view.clone()), _ => None,
            }) { return view; }
        }
        key.to_string()
    }

    /// Typing in a composer or a multi-line prompt: the outer terminal should report Shift-Enter apart from Enter.
    fn typing_lines(&self) -> bool {
        let editing = |key: &str| self.pstate.get(key).is_some_and(|s| s.editing.is_some());
        matches!(&self.overlay, Some(Overlay::Input { multi: Some(_), .. }))
            || (matches!(&self.overlay, Some(Overlay::Popup { .. })) && editing("@popup"))
            || self.leaves.get(self.focus).is_some_and(|v| editing(v))
    }

    /// `doc/settings/tui.terminal_engine`: the built-in engine new and reattached terminal panes use.
    /// An engine name this client doesn't know (a newer setting, a typo) uses the default, and says so once.
    fn terminal_engine(&mut self) -> emulator::EngineKind {
        let named = self.ws.entries.get("doc/settings/tui").and_then(|s| s["terminal_engine"].as_str()).map(String::from);
        match named.as_deref().map(|n| (n, emulator::EngineKind::parse(n))) {
            Some((_, Some(kind))) => kind,
            Some((name, None)) => {
                let note = format!("terminal engine {name:?} is not built into this client; using {}", emulator::EngineKind::DEFAULT.name());
                if self.engine_notes.insert(note.clone()) { self.message = note; }
                emulator::EngineKind::DEFAULT
            }
            None => emulator::EngineKind::DEFAULT,
        }
    }

    /// `doc/settings/tui.scrollback_lines`, bounded (see `SCROLLBACK_RANGE`); new and reattached panes use it.
    fn scrollback_lines(&self) -> usize {
        let v = self.ws.entries.get("doc/settings/tui").and_then(|s| s["scrollback_lines"].as_u64()).map(|n| n as usize);
        v.map(|n| n.clamp(*SCROLLBACK_RANGE.start(), *SCROLLBACK_RANGE.end())).unwrap_or(DEFAULT_SCROLLBACK)
    }

    /// Copy text through the user's terminal (OSC 52). Terminals report nothing back: say what was sent.
    fn copy_text(&mut self, t: &str) {
        use base64::Engine;
        use std::io::Write;
        let b64 = base64::engine::general_purpose::STANDARD.encode(t.as_bytes());
        let bytes = effect_bytes(&Effect::Clipboard(b"c".to_vec(), b64.into_bytes()));
        #[cfg(test)]
        { self.copied = bytes.clone(); }
        let mut out = std::io::stdout();
        let _ = out.write_all(&bytes).and_then(|_| out.flush());
        self.message = format!("copy: sent {} characters to the terminal clipboard (OSC 52; some terminals ignore it)", t.chars().count());
    }

    /// A part selector is scoped to a current row; it must never fall back to another selection.
    fn copy_transcript(&mut self, args: &Value, ctx: &Value) {
        let text = (|| {
            if args.get("text").is_some() { return None; }
            let part = args["part"].as_str().filter(|p| matches!(*p, "command" | "output"))?;
            let key = ctx["panel"].as_str()?;
            let view = ctx["panel_view"].as_str()?;
            if self.input_source_id(key) != self.real_view(view) || !self.hit.panels.contains_key(key) { return None; }
            let value = self.panel_value_for(key, view);
            let state = self.pstate.get(key)?.clone();
            let (value, state) = if ctx["panel_pane"] == "detail" {
                let (_, detail) = panel::selected_detail(&value, &state)?;
                (Arc::new(detail), *state.detail?)
            } else { (value, state) };
            let id = ctx["row"].as_str()?;
            let rows = panel::rows(&value, &state);
            let row = rows.iter().find(|row| row.id == id)?;
            row.body.terminal_copy(&row.item, part)
        })();
        if let Some(text) = text { self.copy_text(&text); }
        else { self.message = "Copy unavailable".into(); }
    }

    /// The text selected in a terminal view, if any.
    fn selection_text(&mut self, view: &str) -> Option<String> {
        let sel = self.selections.get(view).filter(|s| s.dragged || s.unit != scrollback::Unit::Cell)?.clone();
        let t = self.terms.get_mut(view)?;
        let scrolled = t.emu.scrolled();
        let (a, b) = sel.ordered();
        Some(scrollback::text(&mut t.emu, scrolled, a, b)).filter(|s| !s.is_empty())
    }

    /// A mouse position in a terminal view's text, if it is inside the view.
    fn terminal_pos(&self, view: &str, pos: Position, clamp: bool) -> Option<scrollback::Pos> {
        let (_, _, inner) = self.hit.leaves.iter().find(|(v, _, _)| v == view)?;
        if !clamp && !inner.contains(pos) { return None; }
        let t = self.terms.get(view)?;
        let mut y = pos.y.clamp(inner.y, inner.bottom().saturating_sub(1)) - inner.y;
        let mut x = pos.x.clamp(inner.x, inner.right().saturating_sub(1)) - inner.x;
        if let Some(v)=self.hit.viewports.get(view){y=y.saturating_add(v.crop.y.saturating_sub(v.input.y));x=x.saturating_add(v.crop.x.saturating_sub(v.input.x));}
        let scrolled = t.emu.scrolled();
        Some(scrollback::Pos { row: scrollback::top(&t.emu, scrolled) + y as usize, col: x })
    }

    /// A left press in a terminal that vqro handles: start a selection (a double press selects a word, a triple
    /// press a line, each copied at once when `copy_on_select` is on).
    fn selection_press(&mut self, view: &str, pos: Position) {
        let Some(p) = self.terminal_pos(view, pos, false) else { return };
        let now = self.input_now();
        let count = match &self.last_press {
            Some((at, v, q, n)) if v == view && q.row == p.row && q.col.abs_diff(p.col) <= 1 && now.duration_since(*at) < std::time::Duration::from_millis(400) => n % 3 + 1,
            _ => 1,
        };
        self.last_press = Some((now, view.to_string(), p, count));
        let unit = [scrollback::Unit::Cell, scrollback::Unit::Word, scrollback::Unit::Line][count as usize - 1];
        let mut sel = scrollback::Selection { anchor: p, head: p, unit, ..Default::default() };
        if unit != scrollback::Unit::Cell {
            if let Some(t) = self.terms.get_mut(view) {
                let scrolled = t.emu.scrolled();
                scrollback::widen(&mut t.emu, scrolled, &mut sel);
            }
        }
        self.selections.insert(view.to_string(), sel);
        self.selecting = Some(view.to_string());
    }

    /// The selecting drag moved: extend to the pointer (past the top or bottom edge, scroll a line that way).
    fn selection_drag(&mut self, view: &str, pos: Position) {
        if let (Some((_, _, inner)), Some(t)) = (self.hit.leaves.iter().find(|(v, _, _)| v == view).cloned(), self.terms.get_mut(view)) {
            let at = t.emu.scroll_offset();
            if pos.y < inner.y { t.emu.set_scroll_offset(at + 1); }
            else if pos.y >= inner.bottom() { t.emu.set_scroll_offset(at.saturating_sub(1)); }
        }
        let Some(p) = self.terminal_pos(view, pos, true) else { return };
        let Some(mut sel) = self.selections.get(view).cloned() else { return };
        sel.head = p;
        sel.dragged = true;
        if sel.unit != scrollback::Unit::Cell {
            if let Some(t) = self.terms.get_mut(view) {
                let scrolled = t.emu.scrolled();
                scrollback::widen(&mut t.emu, scrolled, &mut sel);
            }
        }
        self.selections.insert(view.to_string(), sel);
    }

    /// The selecting press ended: a click (no drag, single) clears the selection; otherwise it stays shown and is
    /// copied when `copy_on_select` is on (default).
    fn selection_release(&mut self, view: &str) {
        self.selecting = None;
        let ctrl = self.link_click.take().as_deref() == Some(view);
        let Some(sel) = self.selections.get_mut(view) else { return };
        if !sel.dragged && sel.unit == scrollback::Unit::Cell {
            let at = sel.anchor;
            self.selections.remove(view);
            if ctrl {
                self.open_link(view, at);
            }
            return;
        }
        let copy = self.ws.entries.get("doc/settings/tui").and_then(|s| s["copy_on_select"].as_bool()).unwrap_or(true);
        if copy {
            if let Some(t) = self.selection_text(view) { self.copy_text(&t); }
        }
    }

    fn leave_scroll_mode(&mut self) {
        if let Some(m) = self.scroll_mode.take() {
            if let Some(t) = self.terms.get_mut(&m.view) { t.emu.set_scroll_offset(0); }
            self.message.clear();
        }
    }

    /// Keys in scroll mode: arrows/j/k a line, PgUp/PgDn (b/f, Space) a page, g/G (Home/End) the oldest/newest
    /// line, `/` search, n/N the next match up/down, y copy the selection, Esc or q leave. Other keys do nothing.
    fn on_scroll_key(&mut self, k: KeyEvent) {
        let Some(mut m) = self.scroll_mode.take() else { return };
        let Some(t) = self.terms.get_mut(&m.view) else { return };
        let scrolled = t.emu.scrolled();
        if m.typing {
            if !keys::name(&k).is_some_and(|name| edit_word_at_end(&mut m.query, &name)) { match k.code {
                KeyCode::Esc => { m.typing = false; m.query.clear(); m.hits.clear(); }
                KeyCode::Enter => m.typing = false,
                KeyCode::Backspace => { m.query.pop(); }
                KeyCode::Char(c) if !k.modifiers.intersects(KeyModifiers::CONTROL | KeyModifiers::ALT) => m.query.push(c),
                _ => {}
            }
            }
            if !matches!(k.code, KeyCode::Enter | KeyCode::Esc) {
                // Each change searches again and shows the nearest match at or above the bottom of the view.
                m.hits = scrollback::search(&mut t.emu, scrolled, &m.query);
                let bottom = scrollback::top(&t.emu, scrolled) + usize::from(t.emu.rows()) - 1;
                m.at = m.hits.iter().rposition(|h| h.row <= bottom).unwrap_or(m.hits.len().saturating_sub(1));
                if let Some(h) = m.hits.get(m.at) { scrollback::reveal(&mut t.emu, scrolled, h.row); }
            }
        } else {
            let rows = usize::from(t.emu.rows());
            let at = t.emu.scroll_offset();
            let len = t.emu.scrollback_len();
            let mut set = |to: usize| t.emu.set_scroll_offset(to.min(len));
            match (k.code, keys::name(&k).unwrap_or_default().as_str()) {
                (KeyCode::Esc, _) | (_, "q") => { self.scroll_mode = Some(m); return self.leave_scroll_mode(); }
                (KeyCode::Up, _) | (_, "k") => set(at + 1),
                (KeyCode::Down, _) | (_, "j") => set(at.saturating_sub(1)),
                (KeyCode::PageUp, _) | (_, "b") | (_, "C-b") => set(at + rows.saturating_sub(1)),
                (KeyCode::PageDown, _) | (_, "f") | (_, "C-f") | (_, "Space") => set(at.saturating_sub(rows.saturating_sub(1))),
                (KeyCode::Home, _) | (_, "g") => set(len),
                (KeyCode::End, _) | (_, "G") => set(0),
                (_, "/") | (_, "?") => { m.typing = true; m.query.clear(); m.hits.clear(); }
                (_, "n") | (_, "N") if !m.hits.is_empty() => {
                    let n = m.hits.len();
                    m.at = if keys::name(&k).as_deref() == Some("n") { (m.at + n - 1) % n } else { (m.at + 1) % n };
                    let row = m.hits[m.at].row;
                    scrollback::reveal(&mut t.emu, scrolled, row);
                }
                (_, "y") => {
                    let view = m.view.clone();
                    self.scroll_mode = Some(m);
                    match self.selection_text(&view) {
                        Some(text) => self.copy_text(&text),
                        None => self.message = "copy: select text with the mouse first".into(),
                    }
                    return;
                }
                _ => {}
            }
        }
        self.scroll_mode = Some(m);
        self.scroll_status();
    }

    /// The status line in scroll mode: where the view is, and the search's count.
    fn scroll_status(&mut self) {
        let Some(m) = &self.scroll_mode else { return };
        let Some(t) = self.terms.get(&m.view) else { return };
        let (at, len) = (t.emu.scroll_offset(), t.emu.scrollback_len());
        let found = if m.query.is_empty() { String::new() }
            else if m.hits.is_empty() { format!("  /{}: no match", m.query) }
            else { format!("  /{}  {} of {}  n/N", m.query, m.hits.len() - m.at, m.hits.len()) };
        self.message = if m.typing { found.trim_start().to_string() }
            else { format!("scroll ↑{at} of {len}{found}  ·  ↑↓ PgUp/PgDn g/G  / search  y copy  Esc") };
    }

    /// Pass a program's clipboard writes, bells and notifications on to the outer terminal, and say what happened:
    /// the terminal reports nothing back. A bell in a pane that isn't focused also shows its name (once a second).
    fn pass_effects(&mut self, view: &str, effects: Vec<Effect>) {
        use std::io::Write;
        let mut out = std::io::stdout();
        for e in &effects {
            let _ = out.write_all(&effect_bytes(e));
        }
        let _ = out.flush();
        let focused = self.leaves.get(self.focus).is_some_and(|v| v == view);
        for e in effects {
            match e {
                Effect::Clipboard(_, data) => self.message = format!("{}: sent {} bytes to the terminal clipboard (OSC 52; some terminals ignore it)", self.view_title(view), data.len() / 4 * 3),
                Effect::Bell if !focused => {
                    let now = std::time::Instant::now();
                    if self.bells.get(view).is_none_or(|at| now.duration_since(*at) >= std::time::Duration::from_secs(1)) {
                        self.bells.insert(view.to_string(), now);
                        self.message = format!("bell in {}", self.view_title(view));
                    }
                }
                _ => {}
            }
        }
    }

    fn on_popup_key(&mut self, k: KeyEvent) {
        let Some(Overlay::Popup { view, ctx, .. }) = self.overlay.clone_popup() else { return };
        match k.code {
            KeyCode::Esc | KeyCode::Char('q') => {
                let st = self.pstate.entry("@popup".into()).or_default();
                if st.filter.is_empty() {
                    self.set_overlay(None);
                } else {
                    st.filter.clear();
                }
            }
            _ => {
                self.panel_key("@popup", &view, k, ctx);
            }
        }
    }

    fn set_key_hint(&mut self, before: &str, keys: &str, after: &str) {
        self.message=format!("{before}{keys}{after}");
        self.key_hint=Some((before.into(),keys.into(),after.into()));
    }

    fn message_label(&self) -> String {
        if let Some((before,keys,after))=&self.key_hint {
            if self.message==format!("{before}{keys}{after}") {
                return format!("{before}{}{after}",self.key_labels(keys));
            }
        }
        self.message.clone()
    }

    fn key_labels(&self, text: &str) -> String {
        keys::display_labels(text, self.ws.entries.get("doc/settings/tui").and_then(|s|s["key_labels"].as_str()))
    }

    /// The prefix key in canonical form; Ctrl-g if the setting is missing or unusable.
    fn prefix(&self) -> String {
        keys::prefix(self.ws.entries.get("doc/settings/tui").and_then(|s| s["prefix"].as_str()))
    }

    /// The binding a key (canonical name) runs on the focused pane, if any (`ui_model::workspace`).
    fn binding_for(&self, key: &str, ctx: &Value) -> Option<Value> { self.ws.binding_for(key, ctx) }

    /// A binding for this key that applies only on other panes (its `when` does not hold here).
    fn bound_elsewhere(&self, key: &str, ctx: &Value) -> Option<Value> { self.ws.bound_elsewhere(key, ctx) }

    /// The prefix menu, including recovery whatever the keymap: the shared model's content.
    fn prefix_items(&self) -> Vec<PrefixRow> {
        let mut rows=recovery::prefix_rows(&self.ws, &self.ctx_leaf(self.focus), &|key| self.key_labels(key));
        if !self.hit.stacks.is_empty(){for (action,label) in [("next","Next child"),("prev","Previous child"),("reveal","Reveal focused child"),("choose","Choose child")]{rows.push(PrefixRow{key:None,label:label.into(),binding:json!({"command":"client.stack","args":{"action":action}})});}}
        rows.extend(self.retired_input_rows());
        rows
    }

    fn binding_label(&self, b: &Value) -> String { self.ws.binding_label(b) }

    fn on_prefix_key(&mut self, k: KeyEvent, is_prefix: bool) {
        if is_prefix {
            // The prefix twice sends it to the program.
            self.set_overlay(None);
            let (app_cursor, ext) = self.leaves.get(self.focus).and_then(|v| self.terms.get(v)).map(|t| (t.emu.application_cursor(), t.modes.extended())).unwrap_or_default();
            if let Some(bytes) = keys::encode(&k, app_cursor, ext) {
                self.send_to_focused(bytes);
            }
            return;
        }
        let name = keys::name(&k);
        let ctx = self.ctx_leaf(self.focus);
        // A bound key runs; otherwise arrows and Enter work the menu.
        if let Some((n, b)) = name.as_deref().and_then(|n| Some((n, self.binding_for(n, &ctx)?))) {
            self.set_overlay(None);
            self.run_binding(&b);
            self.arm_repeat(&b);
            // Echo what ran, unless the binding opened a prompt that owns the status line.
            if self.overlay.is_none() {
                self.set_key_hint("", &format!("{} {n}",self.prefix()), &format!(" → {}",self.binding_label(&b)));
            }
            return;
        }
        let n = self.prefix_items().len();
        if let Some(Overlay::Prefix { sel }) = self.overlay.as_mut() {
            match k.code {
                KeyCode::Up => return *sel = sel.saturating_sub(1),
                KeyCode::Down => return *sel = (*sel + 1).min(n.saturating_sub(1)),
                KeyCode::Enter => return self.activate_overlay(),
                _ => {}
            }
        }
        self.set_overlay(None);
        if let Some(name) = name.filter(|n| n != "Esc") {
            // Say so before anything prompts: a pane-specific key does nothing here, harmlessly.
            match self.bound_elsewhere(&name, &ctx) {
                Some(b) => self.set_key_hint("nothing for ", &format!("{} {name}",self.prefix()), &format!(" on this pane ({} works on other panes)",self.binding_label(&b))),
                None => self.set_key_hint("no binding for ", &format!("{} {name}",self.prefix()), ""),
            }
        }
    }

    /// Run a key binding on the focused pane (prompting or picking first if it asks to).
    /// A `repeat` binding that ran (and opened nothing) keeps its keys live without the prefix for REPEAT_WINDOW.
    fn arm_repeat(&mut self, b: &Value) {
        if b["repeat"] == true && self.overlay.is_none() {
            self.repeat_until = Some(std::time::Instant::now() + REPEAT_WINDOW);
        }
    }

    fn run_binding(&mut self, b: &Value) { self.activate_binding(b, true); }

    fn activate_binding(&mut self, b: &Value, keymap: bool) {
        let ctx = self.ctx_leaf(self.focus);
        let at = self.hit.leaves.get(self.focus).map(|(_, o, _)| Position { x: o.x + 1, y: o.y + 1 });
        self.with_keymap_dispatch(keymap, |app| app.activate_item_inner(Item::from_entry(b), ctx, at));
    }

    fn overlay_len(&self) -> usize {
        match &self.overlay {
            Some(Overlay::Prefix { .. }) => self.prefix_items().len(),
            Some(Overlay::Palette { .. }) => self.palette_items().len(),
            Some(Overlay::Pick { .. }) | Some(Overlay::Menu { .. }) => self.pick_matches().len(),
            Some(Overlay::Input { .. }) | Some(Overlay::Popup { .. }) | None => 0,
        }
    }

    /// One line per resource offered by the resource picker, in `resources` order.
    fn pick_lines(&self) -> Vec<String> {
        self.ws.resources
            .values()
            .map(|r| format!("{}  {}  {}", r["id"].as_str().unwrap_or(""), r["name"].as_str().unwrap_or_else(|| crate::ui_model::tabbar::command_label(r)), r["state"].as_str().unwrap_or("")))
            .collect()
    }

    /// The open pick-one list (menu or resource picker): every row's text and the current query.
    fn pick_list(&self) -> Option<(Vec<String>, &str)> {
        match &self.overlay {
            Some(Overlay::Menu { items, query, .. }) => Some((items.iter().map(|i| i.label.clone()).collect(), query)),
            Some(Overlay::Pick { query, .. }) => Some((self.pick_lines(), query)),
            _ => None,
        }
    }

    /// Indices of the rows the query keeps (all of them for a short list or an empty query).
    fn pick_matches(&self) -> Vec<usize> {
        self.pick_list().map(|(rows, query)| filter_rows(&rows, query)).unwrap_or_default()
    }

    /// Whether the open pick-one list is long enough to type into.
    fn pick_searchable(&self) -> bool {
        self.pick_list().is_some_and(|(rows, _)| rows.len() > SEARCHABLE)
    }

    fn pick_query(&mut self) -> Option<&mut String> {
        match self.overlay.as_mut()? {
            Overlay::Menu { query, .. } | Overlay::Pick { query, .. } => Some(query),
            _ => None,
        }
    }

    fn overlay_sel(&mut self) -> Option<&mut usize> {
        match self.overlay.as_mut()? {
            Overlay::Prefix { sel } | Overlay::Palette { sel, .. } | Overlay::Pick { sel, .. } | Overlay::Menu { sel, .. } => Some(sel),
            Overlay::Input { .. } | Overlay::Popup { .. } => None,
        }
    }

    fn activate_overlay(&mut self) {
        if self.picker_blocked && matches!(self.overlay,Some(Overlay::Menu {..})) { return; }
        let palette = self.palette_items();
        let resources: Vec<String> = self.ws.resources.keys().cloned().collect();
        let prefix = self.prefix_items();
        // `sel` of a menu or picker counts the rows its query keeps.
        let matches = self.pick_matches();
        match self.take_overlay() {
            Some(Overlay::Prefix { sel }) => {
                if let Some(row) = prefix.get(sel) {
                    self.activate_binding(&row.binding, false);
                }
            }
            Some(Overlay::Palette { sel, query }) => {
                let (typed, rest) = match query.trim().split_once(' ') {
                    Some((n, r)) => (n.to_string(), r.trim().to_string()),
                    None => (query.trim().to_string(), String::new()),
                };
                let name = if self.ws.commands.contains_key(&typed) { Some(typed) } else { palette.get(sel).cloned() };
                let Some(name) = name else { return };
                let ctx = self.ctx_leaf(self.focus);
                if !rest.is_empty() {
                    // Inline arguments: JSON, or plain text passed as `text`.
                    let args = if rest.starts_with('{') {
                        match serde_json::from_str::<Value>(&rest) {
                            Ok(v) => v,
                            Err(e) => return self.message = format!("bad JSON args: {e}"),
                        }
                    } else {
                        json!({"text": rest})
                    };
                    return self.run_command(&name, args, ctx, None);
                }
                if self.ws.commands.get(&name).and_then(|c| c["input"].as_str()).is_some_and(|s| !s.trim().is_empty()) {
                    self.set_overlay(Some(Overlay::Palette { query: format!("{name} "), sel: 0 }));
                    return;
                }
                // A command with a menu entry asks for what it needs (prompt, pick) like the menu does.
                let item = self.ws.entries.iter().filter(|(k, v)| k.starts_with("menu/") && v["command"] == name.as_str() && self.visible(v)).map(|(_, v)| Item::from_entry(v)).next();
                match item {
                    Some(item) => self.activate_item(item, ctx, None),
                    None => self.run_command(&name, Value::Null, ctx, None),
                }
            }
            Some(Overlay::Menu { items, sel, ctx, at, .. }) => {
                if let Some(item) = matches.get(sel).and_then(|&i| items.get(i)).cloned() {
                    self.activate_item(item, ctx, Some(at));
                }
            }
            Some(Overlay::Input { text, item, ctx, .. }) => {
                let args = with_arg(&item.args, "text", json!(text));
                self.run_command(&item.command, args, ctx, None);
            }
            Some(Overlay::Popup { .. }) => {}
            Some(Overlay::Pick { sel, item, ctx, .. }) => {
                if let Some(r) = matches.get(sel).and_then(|&i| resources.get(i)) {
                    let args = with_arg(&item.args, "picked", json!(r));
                    self.run_command(&item.command, args, ctx, None);
                }
            }
            None => {}
        }
    }

    fn on_overlay_key(&mut self, k: KeyEvent) {
        let has_hints = matches!(&self.overlay, Some(Overlay::Menu { items, .. }) if !items.iter().any(|item| item.option_picker) && items.iter().any(|item| item.hint.is_some()));
        if has_hints {
            let filtering = self.pick_searchable();
            if self.picker_hints.key(&k, filtering) { return; }
        }
        // A multi-line prompt (feature multiline): the shared editor; Enter sends, Alt-Enter/Ctrl-J add a line.
        if let Some(Overlay::Input { multi: Some(ed), item, ctx, .. }) = self.overlay.as_mut() {
            let Some(name) = keys::name(&k) else { return };
            match ed.key(&name) {
                Outcome::Submit => {
                    let (args, ctx, command) = (with_arg(&item.args, "text", json!(ed.string())), ctx.clone(), item.command.clone());
                    self.set_overlay(None);
                    self.restore_under();
                    self.run_command(&command, args, ctx, None);
                }
                Outcome::Leave => { self.set_overlay(None); self.restore_under(); }
                Outcome::Refused => self.message = "too long: the prompt's size limit".into(),
                _ => {}
            }
            return;
        }
        // Append-only prompts and filters share Editor's word boundaries; multiline prompts returned above.
        if let Some(name) = keys::name(&k) {
            let handled = match self.overlay.as_mut() {
                Some(Overlay::Input { text, .. }) => edit_word_at_end(text, &name),
                Some(Overlay::Palette { query, sel }) => {
                    let handled = edit_word_at_end(query, &name);
                    if handled { *sel = 0; }
                    handled
                }
                _ => false,
            };
            if handled { return; }
            if self.pick_searchable() && self.pick_query().is_some_and(|query| edit_word_at_end(query, &name)) {
                if let Some(sel) = self.overlay_sel() { *sel = 0; }
                return;
            }
        }
        // A long menu or picker: typing filters it, Backspace edits, Esc clears the query first.
        if self.pick_list().is_some() {
            let searchable = self.pick_searchable();
            let plain = !k.modifiers.intersects(KeyModifiers::CONTROL | KeyModifiers::ALT);
            let edit = match k.code {
                KeyCode::Esc => self.pick_query().is_some_and(|q| !q.is_empty()).then(String::new),
                KeyCode::Backspace if searchable => self.pick_query().map(|q| { let mut q = q.clone(); q.pop(); q }),
                KeyCode::Char(c) if searchable && plain => self.pick_query().map(|q| format!("{q}{c}")),
                _ => None,
            };
            if let Some(text) = edit {
                if let Some(q) = self.pick_query() {
                    *q = text;
                }
                if let Some(sel) = self.overlay_sel() {
                    *sel = 0;
                }
                return;
            }
            if k.code == KeyCode::Enter && self.overlay_len() == 0 && self.pick_query().is_some_and(|q| !q.is_empty()) {
                return; // nothing matches: keep the menu and the text, so it can be corrected
            }
        }
        let n = self.overlay_len();
        match k.code {
            KeyCode::Esc => self.set_overlay(None),
            KeyCode::Up => {
                if let Some(sel) = self.overlay_sel() {
                    *sel = sel.saturating_sub(1);
                }
            }
            KeyCode::Down => {
                if let Some(sel) = self.overlay_sel() {
                    *sel = (*sel + 1).min(n.saturating_sub(1));
                }
            }
            KeyCode::Enter => self.activate_overlay(),
            KeyCode::Tab => {
                let items = self.palette_items();
                if let Some(Overlay::Palette { query, sel }) = self.overlay.as_mut() {
                    if let Some(name) = items.get(*sel) {
                        *query = format!("{name} ");
                        *sel = 0;
                    }
                }
            }
            KeyCode::Backspace => match self.overlay.as_mut() {
                Some(Overlay::Palette { query, sel }) => {
                    query.pop();
                    *sel = 0;
                }
                Some(Overlay::Input { text, .. }) => {
                    text.pop();
                }
                _ => {}
            },
            KeyCode::Char(c) => match self.overlay.as_mut() {
                Some(Overlay::Palette { query, sel }) => {
                    query.push(c);
                    *sel = 0;
                }
                Some(Overlay::Input { text, .. }) => text.push(c),
                _ => {}
            },
            _ => {}
        }
    }

    // ---- contributions: menus, bindings, context ---------------------------------------------

    /// Whether a contributed entry is live (`ui_model::workspace`).
    fn visible(&self, e: &Value) -> bool { self.ws.visible(e) }

    /// The binding a gesture runs in a place: the same precedence as keys.
    fn gesture(&self, key: &str, place: &str) -> Option<Value> { self.ws.gesture(key, place) }

    /// Menu items for a place, filtered by `when` against the context, in `order`.
    fn menu_items(&self, place: &str, ctx: &Value) -> Vec<Item> {
        self.ws.menu_controls(place, ctx).into_iter().map(|(key,value)| {
            let mut item=Item::from_entry(&value); item.control=Some(key); item
        }).collect()
    }

    /// Context for a pane: what commands invoked on it are told.
    fn ctx_leaf(&self, idx: usize) -> Value {
        if let Some(ctx)=self.stack_title_context(){return ctx;}
        let Some((view, _, _)) = self.hit.leaves.get(idx) else { return json!({}) };
        let (layout, version) = self.active_layout_key();
        let v = self.ws.entries.get(&format!("view/{}",self.real_view(view))).cloned().unwrap_or(Value::Null);
        let resource = v["resource"].as_str();
        let live = resource.and_then(|r| self.ws.resources.get(r)).map(|r| r["state"] == "live").unwrap_or(false);
        // Lets `when` select by what the pane shows, e.g. {"resource_kind": "agent"}.
        let resource_kind = resource.and_then(|r| self.ws.resources.get(r)).map(|r| r["kind"].clone()).unwrap_or(Value::Null);
        let path = self.occurrences.get(view).map(|o|o.path.clone()).unwrap_or_else(||self.hit.leaf_paths.get(idx).cloned().unwrap_or_default());
        let mut ctx = json!({
            "layout": layout, "layout_version": version, "path": path,
            "view": self.real_view(view), "kind": v["kind"], "resource": resource, "resource_kind": resource_kind, "live": live, "title": self.view_title(view),
            // Lets a menu offer "Zoom" or "Unzoom" (`when: {"zoomed": true}`).
            "zoomed": self.zoomed.is_some(),
        });
        // Drawn through its fallback (D29): commands still address the pane's own view.
        if let Some(shown) = self.shown_view(view).0.filter(|s| s != self.real_view(view)) { ctx["shown_view"] = json!(shown); }
        // A panel's `menu_context` (live, changes without transactions) joins the context as `menu.<key>`, so a
        // menu item can show only while it applies (`when: {"menu.agent_working": true}`).
        if self.view_kind(view) == "panel" {
            if let Some(extra) = self.panel_value(view)["menu_context"].as_object() {
                for (k, x) in extra.iter().filter(|(_, x)| !x.is_object() && !x.is_array()) { ctx[format!("menu.{k}")] = x.clone(); }
            }
        }
        // The innermost tab holding this pane, so tab commands work from the keyboard too.
        if let Some((_, mut root)) = self.active_layout() {
            for depth in (0..path.len()).rev() {
                if node_at_mut(&mut root, &path[..depth]).map(|n| n.get("tabs").is_some() && n["presentation"] != "stack").unwrap_or(false) {
                    ctx["tab_path"] = json!(path[..depth]);
                    ctx["tab_index"] = json!(path[depth]);
                    break;
                }
            }
        }
        if let Some(occurrence)=self.occurrences.get(view) {
            ctx["occurrence"]=Self::occurrence_selector(occurrence);
            if let Some((id,entry,path))=occurrence.stacks.last(){ctx["stack_id"]=json!(id);ctx["stack_entry_id"]=json!(entry);ctx["stack_path"]=json!(path);}
        }
        ctx["tab_title"] = json!(self.tab_title(&ctx));
        ctx
    }

    fn ctx_tab(&self, path: &[usize], i: usize) -> Value {
        let (layout, version) = self.active_layout_key();
        let mut ctx = json!({"layout": layout, "layout_version": version, "tab_path": path, "tab_index": i});
        ctx["tab_title"] = json!(self.tab_title(&ctx));
        ctx
    }

    /// A pane's context plus the link under a screen position, if any: `link` `{kind, text, line?, column?}` and
    /// `link_kind`, so menu items can match `when: {"link_kind": "url"}`.
    fn ctx_link(&mut self, idx: usize, pos: Position) -> Value {
        let mut ctx = self.ctx_leaf(idx);
        let view = self.hit.leaves.get(idx).map(|(v, _, _)| v.clone()).unwrap_or_default();
        if let Some(link) = self.terminal_pos(&view, pos, false).and_then(|p| self.link_at(&view, p)) {
            ctx["link"] = link.context();
            ctx["link_kind"] = json!(link.kind);
        }
        ctx
    }

    /// The link (`ui_model::links`) at a cell of a terminal's text, read from its logical line (rows the terminal
    /// wrapped are joined, so a long URL is whole).
    fn link_at(&mut self, view: &str, p: scrollback::Pos) -> Option<crate::ui_model::links::Link> {
        let t = self.terms.get_mut(view)?;
        let scrolled = t.emu.scrolled();
        // An OSC 8 hyperlink the program put on this cell (engines that keep links) wins over text detection.
        let top = scrollback::top(&t.emu, scrolled);
        if let Some(uri) = p.row.checked_sub(top).and_then(|r| u16::try_from(r).ok()).and_then(|r| t.emu.hyperlink_at(r, p.col)) {
            return Some(crate::ui_model::links::Link { kind: "url", end: uri.chars().count(), text: uri, start: 0, line: None, column: None });
        }
        let (first, last) = scrollback::line(&mut t.emu, scrolled, p.row);
        let (mut text, mut cells) = (String::new(), Vec::new());
        for at in first.row..=last.row {
            let Some((chars, starts, _)) = scrollback::row(&mut t.emu, scrolled, at) else { continue };
            for (c, col) in chars.into_iter().zip(starts) {
                text.push(c);
                cells.push((at, col, c));
            }
        }
        let i = cells.iter().rposition(|&(r, col, c)| r == p.row && col <= p.col && p.col < col + icons::width(&c.to_string()).max(1))?;
        crate::ui_model::links::at(&text, i)
    }

    /// Ctrl-click (no drag) in a terminal: run the `mouse.link` pane gesture when a link is at that cell.
    fn open_link(&mut self, view: &str, at: scrollback::Pos) {
        let Some(b) = self.gesture("mouse.link", "pane") else { return };
        let Some(link) = self.link_at(view, at) else { return };
        let Some(idx) = self.hit.leaves.iter().position(|(v, _, _)| v == view) else { return };
        let mut ctx = self.ctx_leaf(idx);
        ctx["link"] = link.context();
        ctx["link_kind"] = json!(link.kind);
        self.run_command(b["command"].as_str().unwrap_or(""), b["args"].clone(), ctx, None);
    }

    fn active_layout_key(&self) -> (Option<String>, Option<u64>) {
        let name = self.window.shown(&self.ws);
        let version = name.as_ref().and_then(|n| self.ws.versions.get(&format!("layout/{n}")).copied());
        (name, version)
    }

    fn view_title(&self, view: &str) -> String {
        if let Some(o)=self.occurrences.get(view){if let Some((_,entry,path))=o.stacks.last(){if let Some(mut root)=self.ws.entries.get(&format!("layout/{}",o.layout)).cloned(){if let Some(title)=node_at_mut(&mut root,path).and_then(|node|node["tabs"].as_array()).and_then(|tabs|tabs.iter().find(|t|t["id"]==entry.as_str())).and_then(|t|t["title"].as_str()){return title.into();}}}}
        let view=self.real_view(view);
        let v = self.ws.entries.get(&format!("view/{view}")).cloned().unwrap_or(Value::Null);
        if let Some(t) = v["title"].as_str() {
            return t.to_string();
        }
        let r = v["resource"].as_str().and_then(|r| self.ws.resources.get(r));
        r.and_then(resource_name).unwrap_or_else(|| view.to_string())
    }

    /// Run an item: prompt or pick first if it asks to.
    fn activate_item(&mut self, item: Item, ctx: Value, at: Option<Position>) {
        self.with_keymap_dispatch(false, |app| app.activate_item_inner(item, ctx, at));
    }

    fn activate_item_inner(&mut self, item: Item, ctx: Value, at: Option<Position>) {
        let mut ctx=ctx;
        if let Some(control)=&item.control { ctx["_tui_control"]=json!([ctx["_tui_control"],control]); }
        if let Some((view, action)) = item.title_action.as_ref() {
            if let Some(index)=item.control.as_deref().and_then(|id|id.strip_prefix("title:")).and_then(|id|id.parse::<usize>().ok()) {
                ctx["_tui_title_index"]=json!(index);
            }
            self.title_action(view, action, ctx, at);
            return;
        }
        let mut ctx = ctx;
        if let Some(source) = ctx["panel_view"].as_str().and_then(|s| s.strip_prefix("@status:")).map(String::from) {
            ctx["panel"] = json!(source); ctx["panel_view"] = json!(self.real_view(&source));
        }
        if let Some(declaration)=item.options.as_ref() {
            self.options_menu(declaration,ctx,at);
            return;
        }
        if let Some(prompt) = item.input.clone() {
            // Input is empty unless its author explicitly supplies text or a context source.
            let text = item.prefill.as_str().or_else(|| item.prefill["context"].as_str().and_then(|field| ctx[field].as_str())).unwrap_or_default().to_string();
            let multi = item.multiline.then(|| Editor::new(&text, item.max_bytes, None));
            self.open_over(Overlay::Input { prompt, text, item, ctx, multi });
        } else if item.pick.as_deref() == Some("resource") {
            self.open_over(Overlay::Pick { sel: 0, item, ctx, query: String::new() });
        } else {
            self.run_command(&item.command, item.args.clone(), ctx, at);
        }
    }

    /// Replace each tab's title with the name it shows (`ui_model::tabbar::tab_title`: program titles).
    fn shown_tab_titles(&self, node: &mut Value) {
        let setting = self.ws.entries.get(crate::ui_model::tabbar::ENTRY);
        let stack=node["presentation"]=="stack";
        if let Some(children) = node.get_mut("children").and_then(Value::as_array_mut) {
            children.iter_mut().for_each(|c| self.shown_tab_titles(c));
        }
        let Some(tabs) = node.get_mut("tabs").and_then(Value::as_array_mut) else { return };
        for tab in tabs {
            let resource = tab["node"]["view"].as_str()
                .and_then(|v| self.ws.entries.get(&format!("view/{v}")))
                .and_then(|v| v["resource"].as_str())
                .and_then(|r| self.ws.resources.get(r));
            if !stack {if let Some(title) = tab["title"].as_str() {
                tab["title"] = json!(crate::ui_model::tabbar::tab_title(setting, title, resource));
            }}
            self.shown_tab_titles(&mut tab["node"]);
        }
    }

    /// Mark inactive tabs (`tab["mark"]`, `ui_model::tabbar::tab_mark`) and remember what the shown tabs' resources
    /// report now. Client-local: nothing is written.
    fn tab_marks(&mut self, node: &mut Value) {
        if node["presentation"]=="stack"{if let Some(tabs)=node["tabs"].as_array_mut(){for tab in tabs{self.tab_marks(&mut tab["node"]);}}return;}
        if let Some(children) = node.get_mut("children").and_then(Value::as_array_mut) {
            children.iter_mut().for_each(|c| self.tab_marks(c));
        }
        let active = node["active"].as_u64().unwrap_or(0) as usize;
        let Some(tabs) = node.get_mut("tabs").and_then(Value::as_array_mut) else { return };
        let setting = self.ws.entries.get(crate::ui_model::tabbar::ENTRY).cloned();
        let shown = active.min(tabs.len().saturating_sub(1));
        for (i, tab) in tabs.iter_mut().enumerate() {
            let rids: Vec<String> = views_of(&tab["node"]).iter()
                .filter_map(|v| self.ws.entries.get(&format!("view/{v}"))?["resource"].as_str().map(String::from))
                .filter(|r| self.ws.resources.contains_key(r))
                .collect();
            if i == shown {
                for r in &rids {
                    self.seen.insert(r.clone(), crate::ui_model::tabbar::seen_of(&self.ws.resources[r]));
                    self.ws.reached.remove(r);
                }
            } else {
                for r in &rids {  // first sight: nothing happened yet
                    self.seen.entry(r.clone()).or_insert_with(|| crate::ui_model::tabbar::seen_of(&self.ws.resources[r]));
                }
                let now: Vec<&Value> = rids.iter().map(|r| &self.ws.resources[r]).collect();
                let seen: Vec<&Value> = rids.iter().map(|r| &self.seen[r]).collect();
                let reached: Vec<Option<&str>> = rids.iter().map(|r| self.ws.reached.get(r).copied()).collect();
                if let Some(mark) = crate::ui_model::tabbar::tab_mark(setting.as_ref(), &now, &seen, &reached) {
                    tab["mark"] = json!(mark);
                }
            }
            self.tab_marks(&mut tab["node"]);
        }
    }

    fn tab_title(&self, ctx: &Value) -> Option<String> {
        let (_, mut root) = self.active_layout()?;
        let path: Vec<usize> = ctx["tab_path"].as_array()?.iter().filter_map(|x| x.as_u64().map(|n| n as usize)).collect();
        let i = ctx["tab_index"].as_u64()? as usize;
        node_at_mut(&mut root, &path)?["tabs"][i]["title"].as_str().map(String::from)
    }

    /// `client.*` commands are mechanism handled here; everything else goes to the core with context.
    fn run_command(&mut self, name: &str, args: Value, ctx: Value, at: Option<Position>) {
        self.user_action(|app| app.run_command_inner(name, args, ctx, at));
    }

    fn run_command_inner(&mut self, name: &str, args: Value, ctx: Value, at: Option<Position>) {
        let mut ctx=ctx;
        if name=="client.panel"&&ctx["panel"].is_null() {
            if let Some(key)=self.leaves.get(self.focus).cloned().filter(|key|self.view_kind(key)=="panel") {
                ctx["panel"]=json!(key);ctx["panel_view"]=json!(self.real_view(&key));
            }
        }
        let args=if name=="client.panel"{let Some(args)=self.occurrence_target(name,&args,&ctx,"panel")else{return};args}else{args};
        // Detail row ids are local to their owner. Never retarget a stale menu to another owner's same id.
        if matches!(name, "client.copy" | "client.panel") {
            if let Some(owner) = ctx["panel_detail_owner"].as_str() {
                let shown = ctx["panel"].as_str().and_then(|key| {
                    let st = self.pstate.get(key)?;
                    let view = ctx["panel_view"].as_str().unwrap_or(key);
                    panel::selected_detail(&self.panel_value_for(key,view), st).map(|(id, _)| id)
                });
                if shown.as_deref() != Some(owner) {
                    self.message = format!("{name}: that row is no longer shown");
                    return;
                }
            }
        }
        match name {
            "client.menu" => {
                if self.child_capture(){self.message="Finish the current mouse gesture before opening a menu".into();return;}
                let place = args["where"].as_str().unwrap_or("pane").to_string();
                let title = self.stack_title_context().is_some_and(|title|
                    ["layout", "layout_version", "path", "stack_id", "stack_entry_id"].iter()
                        .all(|key| title[*key] == ctx[*key]));
                if place == "pane" && title { self.stack_title_menu(); return; }
                let items = self.menu_items(&place, &ctx);
                if items.is_empty() {
                    self.message = format!("no {place} menu items (are their extensions on?)");
                    return;
                }
                let mouse = at.is_some();
                let at = at.or_else(|| self.hit.leaves.get(self.focus).map(|(_, o, _)| Position { x: o.x + 1, y: o.y + 1 })).unwrap_or_default();
                self.open_over(Overlay::Menu { items, ctx, sel: 0, at, query: String::new(), mouse, title:None, description:None });
            }
            "client.prefix" => self.set_overlay(Some(Overlay::Prefix { sel: 0 })),
            "client.zoom" => {
                if self.child_capture(){self.message="Finish the current mouse gesture before zooming".into();return;}
                let explicit=args["occurrence"].is_object()||args["view"].is_string();
                if !explicit&&args["enabled"]==false{self.unzoom();return;}
                if !explicit&&args["enabled"].is_null()&&self.zoomed.is_some(){self.unzoom();return;}
                if !explicit&&self.zoom_structural(&ctx){return;}
                let target=if !explicit&&self.stack_title.is_none(){self.leaves.get(self.focus).cloned()}else{
                    let Some(resolved)=self.occurrence_target("client.zoom",&args,&ctx,"view")else{return};resolved["view"].as_str().map(String::from)
                };
                if let Some(target)=target{
                    if args["enabled"]==false{if self.zoomed.as_deref()==Some(target.as_str()){self.unzoom();}else{self.message="That occurrence is not the current zoom target".into();}}
                    else{self.begin_zoom();self.reveal_occurrence(&json!({"view":target}),&json!({}));self.zoom_occurrence(&target);}
                }
            }
            "client.panel" => {
                // Act on a panel's client-side state: the panel the command came from.
                let target = args["panel"].as_str().filter(|_| args["action"] == "reveal");
                let (key, view) = if let Some(target) = target {
                    if matches!(&self.overlay, Some(Overlay::Popup { view, .. }) if view == target) {
                        ("@popup".to_string(), target.to_string())
                    } else if self.leaves.iter().any(|v| v == target) && self.view_kind(target) == "panel" {
                        (target.to_string(), target.to_string())
                    } else { self.message = format!("client.panel: panel {target} is not shown"); return; }
                } else {
                    let Some(key) = ctx["panel"].as_str().map(String::from) else { return };
                    let view = ctx["panel_view"].as_str().unwrap_or(&key).to_string();
                    (key, view)
                };
                if args["action"] == "reveal" {
                    if key == "@popup" { self.drop_popup_reveal(false); }
                    self.reveal_panel(&key, &view, &args);
                    return;
                }
                let value = self.panel_value_for(&key,&view);
                let root = self.pstate.entry(key.clone()).or_default();
                // `pane`: "list" or "detail"; by default the focused one.
                let detail = match args["pane"].as_str().or_else(|| ctx["panel_pane"].as_str()) { Some("detail") => true, Some("list") => false, _ => root.detail_focus };
                if ctx["row"].is_string() { root.detail_focus = detail; }
                let selected = if detail { panel::selected_detail(&value, root) } else { None };
                if ctx["row"].is_string() && detail && selected.is_none() {
                    self.message = format!("client.panel: no row {}", ctx["row"].as_str().unwrap_or(""));
                    return;
                }
                let (value, st) = match &selected {
                    Some((id, v)) => { panel::sync_detail(root, id); (Arc::new(v.clone()), root.detail.get_or_insert_with(Box::default).as_mut()) }
                    None => (value, root),
                };
                // A row menu owns its target even if drawing normalized keyboard selection meanwhile.
                if let Some(row) = ctx["row"].as_str() {
                    let Some(i) = panel::rows(&value, st).iter().position(|r| r.id == row) else {
                        self.message = format!("client.panel: no row {row}");
                        return;
                    };
                    st.sel = i;
                }
                if args["action"] == "compact_menu" {
                    let menu = panel::compact_menus(&value, st).get(args["index"].as_u64().unwrap_or(0) as usize).cloned();
                    if let Some(menu) = menu { self.row_menu(&menu, ctx, None); }
                    return;
                }
                match args["action"].as_str().unwrap_or("") {
                    "expand_all" | "collapse_all" => {
                        let open = args["action"] == "expand_all";
                        for id in panel::parent_ids(&value, st) {
                            st.open.insert(id, open);
                        }
                    }
                    "filter" => { self.filtering = Some(key); self.filter_detail = selected.is_some(); }
                    "clear_filter" => st.filter.clear(),
                    "search" => { st.searching = true; st.search.clear(); st.search_hit = 0; self.filtering = Some(key); }
                    "search_next" | "search_prev" => { let d = if args["action"] == "search_next" { 1 } else { -1 }; self.search_step(&key, &view, d); }
                    // Navigation for pane-scoped keys (D29): j/k, Home/End, next/previous matching row, expand.
                    action @ ("down" | "up" | "first" | "last" | "end" | "next" | "prev" | "toggle") => {
                        let rows = panel::rows(&value, st);
                        if panel::single_transcript(&rows) && matches!(action, "up" | "down" | "first" | "last" | "end") {
                            st.manual_scroll = true;
                            st.top = match action { "up" => st.top.saturating_sub(1), "down" => st.top.saturating_add(1),
                                "first" => 0, _ => u16::MAX as usize };
                            return;
                        }
                        st.begin_current_navigation();
                        st.manual_scroll = false;
                        match action {
                            "down" => st.sel = panel::step(&rows, st.sel, 1),
                            "up" => st.sel = panel::step(&rows, st.sel, -1),
                            "first" => st.sel = panel::first(&rows),
                            "last" => st.sel = panel::last(&rows),
                            "end" => { st.sel = rows.iter().rposition(|r| panel::selectable(&r.item) && !r.pinned && !r.bottom).unwrap_or(st.sel); st.follow_end = None; }
                            "next" | "prev" => if let Some(i) = panel::find_row(&rows, st.sel, action == "next", &args["match"]) { st.sel = i; },
                            _ => if let Some(r) = rows.get(st.sel).filter(|r| panel::disclosable(r)) { st.open.insert(r.id.clone(), !r.expanded); },
                        }
                    }
                    "activate" => { let (key, view) = (key.clone(), view.clone()); self.panel_key(&key, &view, KeyEvent::new(KeyCode::Enter, KeyModifiers::NONE), ctx.clone()); }
                    "status" => { self.status_action(&key.clone(), ctx.clone(), None); }
                    "size_details" => {self.pstate.remove("@popup");self.open_over(Overlay::Popup{view:panel::SIZE_DETAILS_VIEW.into(),width:48,ctx:ctx.clone()});}
                    // One of the panel's `title_actions` (`index`, default the first), for a key.
                    "title" => {
                        let i = args["index"].as_u64().unwrap_or(0) as usize;
                        match self.panel_value(&view)["title_actions"].get(i).cloned() {
                            Some(a) => { let at = self.hit.title_actions.iter().find(|(_, v, x)| *v == view && *x == a).map(|(r, _, _)| Position { x: r.x, y: r.y + 1 });
                                let mut title_ctx=ctx.clone();title_ctx["_tui_title_index"]=json!(i);
                                self.title_action(&view, &a, title_ctx, at) }
                            None => self.message = format!("client.panel: this panel has no title action {i}"),
                        }
                    }
                    "facet" => if let Some(k) = args["key"].as_str() { panel::choose_facet(&value, st, k, args["value"].as_str()); },
                    "sort" => panel::choose_sort(&value, st, args["key"].as_str()),
                    other => self.message = format!("client.panel: unknown action {other}"),
                }
            }
            "client.copy" => {
                if args.get("part").is_some() {
                    self.copy_transcript(&args, &ctx);
                    return;
                }
                // Copy `text`, or the selected row's `copy` (else its text), through the terminal (OSC 52). The
                // terminal reports nothing back, so the notice says what was sent, not that it arrived.
                let text = args["text"].as_str().map(String::from).or_else(|| {
                    let key = ctx["panel"].as_str().map(String::from).or_else(|| self.hit.leaves.get(self.focus).map(|l| l.0.clone()))?;
                    let view = ctx["panel_view"].as_str().map(String::from).unwrap_or_else(|| key.clone());
                    if self.view_kind(&view) != "panel" { return None; }
                    let value = self.panel_value_for(&key,&view);
                    let mut root = self.pstate.get(&key).cloned().unwrap_or_default();
                    let (value, st) = if ctx["panel_pane"] == "detail" {
                        let (id, value) = panel::selected_detail(&value, &root)?;
                        panel::sync_detail(&mut root, &id);
                        (Arc::new(value), *root.detail.take().unwrap_or_default())
                    } else { (value, root) };
                    let rows = panel::rows(&value, &st);
                    let row = match ctx["row"].as_str() { Some(id) => rows.iter().find(|r| r.id == id), None => rows.get(st.sel) }?;
                    let item = &row.item;
                    item["copy"].as_str().or(item["text"].as_str()).map(String::from)
                });
                // A focused terminal: its selection, but never as a substitute for a missing menu target.
                let text = text.or_else(|| {
                    if ctx["row"].is_string() { return None; }
                    let view = self.leaves.get(self.focus)?.clone();
                    self.selection_text(&view)
                });
                match text {
                    Some(t) => self.copy_text(&t),
                    None => self.message = "copy: nothing selected".into(),
                }
            }
            "client.scroll" => {
                // Scroll mode for the focused terminal (keys read its history; `/` searches it).
                let Some(view) = self.leaves.get(self.focus).cloned().filter(|v| self.view_kind(v) == "terminal" && self.terms.contains_key(v)) else {
                    self.message = "scroll: focus a terminal first".into();
                    return;
                };
                self.scroll_mode = Some(ScrollMode { view, query: String::new(), typing: args["action"] == "search", hits: Vec::new(), at: 0 });
                self.scroll_status();
            }
            "client.palette" => self.set_overlay(Some(Overlay::Palette { query: String::new(), sel: 0 })),
            "client.focus" => {
                if self.hit.source.0.is_none()&&self.hit.leaves.is_empty(){self.pending_view_focus=Some((args,ctx));return;}
                if args["view"].is_string()||args["occurrence"].is_object(){
                    let Some(args)=self.occurrence_target(name,&args,&ctx,"view")else{return};
                    if let Some(key)=args["view"].as_str().filter(|key|if self.zoomed.is_some(){self.normal_visible.contains(*key)}else{self.hit.leaves.iter().any(|(v,r,_)|v==key&&r.width>0&&r.height>0)}){let key=key.to_string();self.unzoom();self.return_occurrence_focus(&key);}
                }else{self.stack_title=None;self.focus_to(args["dir"].as_str().unwrap_or("next"));}
            }
            "client.tab" => self.tab_to(&args["to"], &ctx),
            "client.stack" => self.stack_command(&args,&ctx),
            "client.safe_mode" => {
                if self.ws.safe_mode { self.open_safe_chooser(); } else { self.invoke("vqro.safe_mode",json!({"on":true})); }
            }
            "client.safe_mode.toggle" => {
                if let Some(name)=args["name"].as_str() { if !self.safe_selected.remove(name) { self.safe_selected.insert(name.to_string()); } }
            }
            "client.safe_mode.apply" => {
                let selected=self.safe_selected.clone(); let names:Vec<_>=self.ws.entries.keys().filter_map(|key|key.strip_prefix("extension/").map(String::from)).collect();
                let(peer,tx)=(self.peer.clone(),self.tx.clone());
                tokio::spawn(async move {
                    for name in names {
                        if let Err(error)=peer.call("command.invoke",json!({"name":"vqro.safe_mode.allow","args":{"on":selected.contains(&name),"name":name}})).await { let _=tx.send(Msg::Info(error.to_string())); return; }
                    }
                    let _=tx.send(Msg::Info("Safe-mode choices applied; enabled declarations were not changed".into()));
                });
            }
            "client.safe_mode.leave" => self.invoke("vqro.safe_mode",json!({"on":false})),
            "client.quit" => self.quit = true,
            // Show a layout in this window only; without a name, the shared default.
            "client.layout" => match self.window.client_layout(&self.ws, &args) {
                Ok(true) => self.window_changed(),
                Ok(false) => {}
                Err(message) => self.message = message,
            },
            "client.composer" => self.composer_command(&args, &ctx),
            "client.none" => {}
            // Never sent to the core: a client that doesn't know one says so.
            other if other.starts_with("client.") => self.message = format!("{other}: not supported by this client"),
            _ => {
                // Every invocation names this window's layout (palette, status bar and popups too).
                let control = if self.keymap_dispatch { None } else {
                    let Ok(control) = self.begin_control_command(name, &args, &ctx) else { return };
                    Some(control)
                };
                let args = with_arg(&args, "context", self.window.invocation_context(&self.ws, ctx));
                self.invoke_with_control(name, args, None, None, control);
            }
        }
    }

    /// Leave zoom, keeping focus on the pane that was zoomed.
    fn unzoom(&mut self) {
        if self.zoomed.is_some(){self.invalidate_all_inputs("temporary zoom ended",true);}
        self.restore_zoom();
        if let Some(z) = self.zoomed.take() {self.return_occurrence_focus(&z);}
    }

    /// `client.focus {dir}`: next/prev cycle panes; left/right/up/down go to the adjacent pane; last goes back to
    /// the pane focused before this one.
    fn focus_to(&mut self, dir: &str) {
        self.unzoom();
        let n = self.leaves.len().max(1);
        self.focus = match dir {
            "next" => (self.focus + 1) % n,
            "prev" => (self.focus + n - 1) % n,
            "left" | "right" | "up" | "down" => {
                let rects: Vec<Rect> = self.hit.leaves.iter().map(|(_, r, _)| *r).collect();
                match neighbour(&rects, self.focus, dir) {
                    Some(i) => i,
                    None => return,
                }
            }
            "last" => match self.focus_last.as_ref().and_then(|v| self.leaves.iter().position(|l| l == v)) {
                Some(i) => i,
                None => return self.message = "no other pane was focused here".into(),
            },
            other => return self.message = format!("client.focus: unknown dir {other}"),
        };
    }

    /// `client.tab {to: next|prev|n}` (n counts from 1) in the tab group holding the focused pane,
    /// or the first tab bar.
    fn tab_to(&mut self, to: &Value, ctx: &Value) {
        let path = match ctx["tab_path"].as_array() {
            Some(p) => p.iter().filter_map(|x| x.as_u64().map(|n| n as usize)).collect(),
            None => match self.hit.tabs.first() {
                Some((p, _, _)) => p.clone(),
                None => return,
            },
        };
        let Some((_, mut root)) = self.active_layout() else { return };
        let Some(group) = node_at_mut(&mut root, &path) else { return };
        let n = group["tabs"].as_array().map(|t| t.len()).unwrap_or(0);
        if n == 0 {
            return;
        }
        let active = group["active"].as_u64().unwrap_or(0) as usize;
        let i = match (to.as_str(), to.as_u64()) {
            (Some("next"), _) => (active + 1) % n,
            (Some("prev"), _) => (active + n - 1) % n,
            (_, Some(k)) if k >= 1 => k as usize - 1,
            _ => return self.message = format!("client.tab: unknown target {to}"),
        };
        self.select_tab(&path, i);
    }

    /// Overflow uses the existing pick-one menu and tab-selection command, scoped to this tab group.
    fn tab_choices(&mut self, path: &[usize], at: Position) {
        let Some((_, mut root)) = self.active_layout() else { return };
        let Some(group) = node_at_mut(&mut root, path) else { return };
        let Some(tabs) = group["tabs"].as_array().filter(|tabs| !tabs.is_empty()) else { return };
        let active = (group["active"].as_u64().unwrap_or(0) as usize).min(tabs.len() - 1);
        let style = crate::ui_model::tabbar::Style::from_setting(self.ws.entries.get(crate::ui_model::tabbar::ENTRY));
        let items = tabs.iter().enumerate().map(|(i, tab)| Item::from_entry(&json!({
            "label": style.label(i, tab["title"].as_str().unwrap_or("tab")).trim(),
            "command": "client.tab", "args": {"to": i + 1}
        }))).collect();
        self.open_over(Overlay::Menu { items, ctx: self.ctx_tab(path, active), sel: active, at,
            query: String::new(), mouse: false, title: Some("Tabs".into()), description: None });
    }

    /// Open a menu, prompt or picker. From inside a popup, the popup waits underneath and returns.
    fn open_over(&mut self, ov: Overlay) {
        if self.child_capture(){self.message="Finish the current mouse gesture before opening an overlay".into();return;}
        if matches!(self.overlay, Some(Overlay::Popup { .. })) {let under=self.take_overlay();self.under=under;}
        self.picker_hints = hints::State::default();
        self.picker_blocked = matches!(&ov,Overlay::Menu {items,..} if items.iter().any(|item|item.option_anchor.is_some()));
        self.set_overlay(Some(ov));
    }

    /// Bring back a popup once whatever was opened over it has closed.
    fn restore_under(&mut self) -> bool {
        if self.overlay.is_none() && self.under.is_some() {
            let under=self.under.take();self.set_overlay(under);
            return true;
        }
        false
    }

    /// Nerd Font icons: the `icons` setting (`nerd`, `text`, or `auto`). Fonts can't be detected from
    /// a terminal, so `auto` trusts terminals that bundle the Nerd Font symbols (Ghostty, WezTerm), or
    /// `VQRO_NERD_FONT=1`.
    fn nerd_icons(&self) -> bool {
        match self.ws.entries.get("doc/settings/tui").and_then(|s| s["icons"].as_str()) {
            Some("nerd") => true,
            Some("text") => false,
            _ => {
                std::env::var("VQRO_NERD_FONT").map(|v| v == "1").unwrap_or(false)
                    || matches!(std::env::var("TERM_PROGRAM").as_deref(), Ok("ghostty") | Ok("WezTerm"))
            }
        }
    }

    fn setting(&self, key: &str) -> bool {
        self.ws.entries.get("doc/settings/tui").and_then(|s| s[key].as_bool()).unwrap_or(true)
    }

    // ---- mouse ---    // ---- mouse -------------------------------------------------------------------------------

    fn on_mouse(&mut self, m: MouseEvent) -> bool {
        self.user_action(|app| app.on_mouse_event(m))
    }

    fn on_mouse_event(&mut self, m: MouseEvent) -> bool {
        let pending = self.pending_popup_reveal.is_some()
            && matches!(m.kind, MouseEventKind::Down(_) | MouseEventKind::ScrollUp | MouseEventKind::ScrollDown)
            && matches!(self.overlay, Some(Overlay::Popup { .. }));
        if pending { self.drop_popup_reveal(true); }
        let report = pending.then(|| self.message.clone());
        let before=self.message.clone();
        let before_focus=(self.focus,self.stack_title.clone());
        let changed = self.on_mouse_inner(m);
        if let Some(report) = report { self.message = report; }
        changed||self.message!=before||before_focus!=(self.focus,self.stack_title.clone())
    }

    fn on_mouse_inner(&mut self, m: MouseEvent) -> bool {
        let pos = Position { x: m.column, y: m.row };

        // A Stack child's title is outside its body leaf. Its explicit status control takes precedence over
        // the surrounding title's collapse action, but never over an overlay or a captured gesture.
        if self.overlay.is_none() && self.stack_drag.is_none() && !self.child_capture() && matches!(m.kind,MouseEventKind::Down(MouseButton::Left))
            && !self.hit.leaves.iter().any(|(_,outer,_)|outer.contains(pos)) {
            if let Some((_,view,action))=self.hit.title_actions.iter().find(|(r,_,_)|r.contains(pos)).cloned() {
                let ctx=if let Some(idx)=self.hit.leaves.iter().position(|(key,_,_)|key==&view){self.focus=idx;self.stack_title=None;self.ctx_leaf(idx)}else{json!({"view":self.real_view(&view)})};
                self.title_action(&view,&action,ctx,Some(pos));return true;
            }
        }
        if let Some(changed)=self.stack_mouse(m){return changed;}

        // Resizing a split: preview locally, commit once on release.
        if self.drag.is_some() {
            match m.kind {
                MouseEventKind::Drag(MouseButton::Left) => {
                    self.drag_to(pos);
                    return true;
                }
                MouseEventKind::Up(_) => {
                    self.end_drag();
                    return true;
                }
                _ => return false,
            }
        }

        // A panel press owns its gesture even in popups or after content changes cancel its selection.
        if let Some((key, view, press, ctx)) = self.panel_press.clone() {
            match m.kind {
                MouseEventKind::Drag(MouseButton::Left) => {
                    if let Some(selected) = self.panel_selections.get_mut(&key) {
                        // A one-column wobble is still a click (not a text selection).
                        if pos.y != press.y || pos.x.abs_diff(press.x) >= 2 || selected.range.dragged {
                            if let Some(head) = selected.text.position(pos, true) {
                                selected.range.head = head;
                                selected.range.dragged = true;
                                selected.text.widen(&mut selected.range);
                                self.last_panel_press = None;
                            }
                        }
                    }
                    return true;
                }
                MouseEventKind::Up(MouseButton::Left) => {
                    self.panel_press = None;
                    self.prune_hidden_panel_selections();
                    if let Some(selected) = self.panel_selections.get(&key) {
                        if selected.range.dragged || selected.range.unit != scrollback::Unit::Cell {
                            let text = selected.text.selected(&selected.range);
                            if self.setting("copy_on_select") && !text.is_empty() { self.copy_text(&text); }
                        } else {
                            self.panel_selections.remove(&key);
                            self.panel_click(&key, &view, press, MouseButton::Left, ctx);
                        }
                    }
                    return true;
                }
                MouseEventKind::Moved => return false,
                _ => { self.panel_press = None; self.panel_selections.remove(&key); }
            }
        }

        if matches!(self.overlay, Some(Overlay::Popup { .. })) {
            let Some((outer, _, _)) = self.hit.overlay else { return false };
            match m.kind {
                MouseEventKind::Down(button) => {
                    if !outer.contains(pos) {
                        self.set_overlay(None);
                        return true;
                    }
                    if let Some(Overlay::Popup { view, ctx, .. }) = self.overlay.clone_popup() {
                        if button == MouseButton::Left {
                            if let Some((_, _, action)) = self.hit.title_actions.iter()
                                .find(|(rect, key, _)| key == "@popup" && rect.contains(pos)).cloned() {
                                self.title_action(&view, &action, ctx, Some(pos));
                                return true;
                            }
                        }
                        self.panel_mouse_press("@popup", &view, pos, button, ctx);
                    }
                    return true;
                }
                MouseEventKind::ScrollUp | MouseEventKind::ScrollDown => {
                    if let Some(Overlay::Popup{view,ctx,..})=self.overlay.clone_popup(){self.panel_scroll("@popup",&view,pos,m.kind==MouseEventKind::ScrollUp,ctx);}
                },
                _ => return false,
            }
            return true;
        }

        if self.overlay.is_some() {
            let Some((outer, list, offset)) = self.hit.overlay else { return false };
            if m.kind == MouseEventKind::Down(MouseButton::Left)
                && matches!(&self.overlay, Some(Overlay::Menu { items, .. }) if items.iter().any(|item| item.option_picker)) {
                if let Some(index) = self.hit.overlay_option_hints.iter().find(|(rect, _)| rect.contains(pos)).map(|(_, index)| *index) {
                    if let Some(sel) = self.overlay_sel() { *sel = index; }
                    return true;
                }
            }
            if m.kind == MouseEventKind::Down(MouseButton::Left)
                && self.hit.overlay_hint.is_some_and(|rect| rect.contains(pos))
                && matches!(&self.overlay,Some(Overlay::Menu{items,..}) if items.iter().any(|item| item.hint.is_some())) {
                self.picker_hints.toggle();
                self.picker_hints.focused = true;
                return true;
            }
            match m.kind {
                MouseEventKind::Down(MouseButton::Left) => {
                    if list.contains(pos) {
                        // With group rules drawn, a line is an item or a rule (`overlay_lines`).
                        let line = (pos.y - list.y) as usize;
                        let i = if self.hit.overlay_lines.is_empty() { Some(offset + line) } else { self.hit.overlay_lines.get(line).copied().flatten() };
                        if let Some(i) = i.filter(|&i| i < self.overlay_len()) {
                            if let Some(sel) = self.overlay_sel() {
                                *sel = i;
                            }
                            self.activate_overlay();
                        }
                    } else if !outer.contains(pos) {
                        self.set_overlay(None);
                    }
                    return true;
                }
                MouseEventKind::ScrollUp | MouseEventKind::ScrollDown => {
                    let n = self.overlay_len();
                    let up = m.kind == MouseEventKind::ScrollUp;
                    if let Some(sel) = self.overlay_sel() {
                        *sel = if up { sel.saturating_sub(1) } else { (*sel + 1).min(n.saturating_sub(1)) };
                    }
                    return true;
                }
                _ => return false,
            }
        }

        // Dragging a tab chip: released over another chip of the same bar runs the `mouse.drag` tab gesture with
        // the dragged tab's context plus `drop_index` (core-protocol.md, `binding/<id>`).
        if let Some((path, from)) = self.tab_press.clone() {
            match m.kind {
                MouseEventKind::Drag(MouseButton::Left) => return false,
                MouseEventKind::Up(_) => {
                    self.tab_press = None;
                    let drop = self.hit.tabs.iter().find(|(p, _, r)| *p == path && r.contains(pos)).map(|(_, i, _)| *i);
                    if let (Some(to), Some(b)) = (drop.filter(|to| *to != from), self.gesture("mouse.drag", "tab")) {
                        let mut ctx = self.ctx_tab(&path, from);
                        ctx["drop_index"] = json!(to);
                        self.run_command(b["command"].as_str().unwrap_or(""), b["args"].clone(), ctx, Some(pos));
                    }
                    return true;
                }
                _ => self.tab_press = None,
            }
        }

        // A selecting drag in a terminal gets the rest of the gesture.
        if let Some(view) = self.selecting.clone() {
            match m.kind {
                MouseEventKind::Drag(MouseButton::Left) => { self.selection_drag(&view, pos); return true; }
                MouseEventKind::Up(_) => { self.selection_release(&view); return true; }
                _ => self.selecting = None,
            }
        }

        // A program that took a press gets the rest of the gesture.
        if let Some(owner) = self.mouse_owner.clone() {
            if matches!(m.kind, MouseEventKind::Drag(_) | MouseEventKind::Up(_)) {
                self.forward_mouse(&owner, &m);
                if matches!(m.kind, MouseEventKind::Up(_)) {
                    self.mouse_owner = None;
                }
                return false;
            }
        }

        match m.kind {
            MouseEventKind::Down(button) => {
                if self.hit.badge.contains(pos) {
                    self.invalidate_all_inputs("recovery opened",false);
                    self.cancel_child_capture("recovery opened");
                    self.set_overlay(Some(Overlay::Prefix { sel: 0 }));
                    return true;
                }
                if button == MouseButton::Left {
                    if let Some(div) = self.hit.dividers.iter().find(|d| on_divider(d, pos)).cloned() {
                        if self.child_capture(){self.message="Finish the current mouse gesture before resizing".into();return true;}
                        let sizes = div.children.iter().map(|r| if div.side_by_side { r.width } else { r.height }).collect();
                        self.invalidate_all_inputs("viewport resize preview began",true);
                        self.begin_resize();
                        self.drag = Some(Drag { div, sizes, moved: false, source: self.hit.source.clone() });
                        return true;
                    }
                    if let Some((_, item, ctx)) = self.hit.buttons.iter().find(|(r, _, _)| r.contains(pos)).cloned() {
                        self.activate_item(item, ctx, Some(pos));
                        return true;
                    }
                }
                if button == MouseButton::Left {
                    if let Some((path, _)) = self.hit.tab_overflows.iter().find(|(_, r)| r.contains(pos)).cloned() {
                        self.tab_choices(&path, pos);
                        return true;
                    }
                }
                let gesture = match button {
                    MouseButton::Right => Some("mouse.right"),
                    MouseButton::Middle => Some("mouse.middle"),
                    MouseButton::Left => None,
                };
                if let Some((path, i, _)) = self.hit.tabs.iter().find(|(_, _, r)| r.contains(pos)).cloned() {
                    match gesture {
                        None => {
                            self.select_tab(&path, i);
                            if self.gesture("mouse.drag", "tab").is_some() {
                                self.tab_press = Some((path.clone(), i));
                            }
                        }
                        Some(g) => {
                            if let Some(b) = self.gesture(g, "tab") {
                                let ctx = self.ctx_tab(&path, i);
                                self.run_command(b["command"].as_str().unwrap_or(""), b["args"].clone(), ctx, Some(pos));
                            }
                        }
                    }
                    return true;
                }
                let Some(idx) = self.hit.leaves.iter().position(|(_, outer, _)| outer.contains(pos)) else { return false };
                let changed_focus = self.focus != idx || self.stack_title.is_some();
                if changed_focus { self.last_panel_press = None; }
                self.focus = idx;
                self.stack_title = None; // A body press addresses this leaf, never a previously focused sibling title.
                if button == MouseButton::Left {
                    if let Some((_, view, action)) = self.hit.title_actions.iter().find(|(r, _, _)| r.contains(pos)).cloned() {
                        let ctx = self.ctx_leaf(idx);
                        self.title_action(&view, &action, ctx, Some(pos));
                        return true;
                    }
                }
                let (view, _, inner) = self.hit.leaves[idx].clone();
                if button == MouseButton::Right && self.view_kind(&view) == "panel" {
                    let ctx = self.ctx_leaf(idx);
                    if self.panel_click(&view.clone(), &view, pos, button, ctx) {
                        return true;
                    }
                }
                if let Some(g) = gesture {
                    // Programs that asked for the mouse get it first; Ctrl/Alt makes it vqro's.
                    let force = m.modifiers.intersects(KeyModifiers::CONTROL | KeyModifiers::ALT);
                    if !force && inner.contains(pos) && self.view_kind(&view) == "terminal" {
                        if let Some(sent)=self.forward_mouse(&view,&m){if sent{self.mouse_owner=Some(view);}return !sent;}
                    }
                    if let Some(b) = self.gesture(g, "pane") {
                        let ctx = self.ctx_link(idx, pos);
                        self.run_command(b["command"].as_str().unwrap_or(""), b["args"].clone(), ctx, Some(pos));
                    }
                    return true;
                }
                match self.view_kind(&view).as_str() {
                    "terminal" if inner.contains(pos) => {
                        // A program that asked for the mouse gets it; otherwise (or with Alt or Ctrl) the press selects
                        // text.
                        let force = m.modifiers.intersects(KeyModifiers::ALT | KeyModifiers::CONTROL);
                        if !force {
                            if let Some(sent)=self.forward_mouse(&view,&m){if sent{self.mouse_owner=Some(view);}return !sent;}
                        }
                        if button == MouseButton::Left {
                            self.link_click = m.modifiers.contains(KeyModifiers::CONTROL).then(|| view.clone());
                            self.selection_press(&view, pos);
                        }
                    }
                    "panel" => {
                        let ctx = self.ctx_leaf(idx);
                        self.panel_mouse_press(&view.clone(), &view, pos, button, ctx);
                        // A focus click may still drag, but never starts a double-click sequence.
                        if changed_focus { self.last_panel_press = None; }
                    }
                    _ => {}
                }
                true
            }
            MouseEventKind::ScrollUp | MouseEventKind::ScrollDown => {
                let Some((view, _, inner)) = self.hit.leaves.iter().find(|(_, outer, _)| outer.contains(pos)).cloned() else { return false };
                let up = m.kind == MouseEventKind::ScrollUp;
                match self.view_kind(&view).as_str() {
                    "terminal" => {
                        if !inner.contains(pos) { return false; } // notice and border are not stream input
                        if let Some(sent)=self.forward_mouse(&view,&m){return !sent;}
                        let Some(t) = self.terms.get_mut(&view) else { return false };
                        let arrows = self.ws.entries.get("doc/settings/tui").and_then(|s| s["wheel_arrows"].as_bool()).unwrap_or(true);
                        if t.emu.alternate_screen() && arrows {
                            // Full-screen program without mouse support: arrows scroll it.
                            let key = KeyEvent::new(if up { KeyCode::Up } else { KeyCode::Down }, KeyModifiers::NONE);
                            let bytes = keys::encode(&key, t.emu.application_cursor(), keys::Extended::Legacy).unwrap_or_default().repeat(3);
                            if let Some(sid) = t.stream {
                                self.send_input(sid, bytes);
                            }
                            false
                        } else {
                            let cur = t.emu.scroll_offset();
                            let next = if up { cur + 3 } else { cur.saturating_sub(3) };
                            t.emu.set_scroll_offset(next);
                            self.scroll_status();
                            true
                        }
                    }
                    "panel" => {
                        let ctx = self.ctx_leaf(self.focus);
                        self.panel_scroll(&view,&view,pos,up,ctx);
                        true
                    }
                    _ => false,
                }
            }
            MouseEventKind::Moved => {
                if let Some((view, _, _)) = self.hit.leaves.iter().find(|(_, _, inner)| inner.contains(pos)).cloned() {
                    self.forward_mouse(&view, &m);
                }
                false
            }
            _ => false,
        }
    }

    /// Capture only text presses. Controls in panel chrome retain their ordinary click path.
    fn input_now(&self) -> std::time::Instant {
        self.input_clock.unwrap_or_else(std::time::Instant::now)
    }

    fn panel_mouse_press(&mut self, key: &str, view: &str, pos: Position, button: MouseButton, ctx: Value) {
        self.panel_selections.remove(key);
        if button == MouseButton::Left {
            if self.hit.panels.get(key).is_some_and(|hits| hits.hints.iter().chain(hits.detail.iter().flat_map(|detail| detail.hints.iter())).any(|(rect, _)| rect.contains(pos))) {
                self.panel_click(key, view, pos, button, ctx);
                return;
            }
            if let Some(hits) = self.hit.panels.get(key) {
                let detail = hits.detail_area.is_some_and(|r| r.contains(pos));
                let hits = if detail { hits.detail.as_deref() } else { Some(hits) };
                if let Some(hits) = hits {
                    let text = &hits.text;
                    // A closed parent's icon/indent is also a release-only body target. Reuse the
                    // selection gesture, clamping its anchor to copyable text, never to a control.
                    let anchor = text.position(pos, false).or_else(|| {
                        let control = hits.expanders.iter().chain(&hits.toggles).chain(&hits.action_overflows).any(|(r, _)| r.contains(pos))
                            || hits.actions.iter().chain(&hits.column_actions).chain(&hits.chips).chain(&hits.composers).any(|(r, _, _)| r.contains(pos))
                            || hits.column_sorts.iter().any(|(r, _, _)| r.contains(pos))
                            || hits.zooms.iter().chain(&hits.tiny_details).any(|r| r.contains(pos));
                        if control { return None; }
                        let i = hits.rows.iter().find(|(r, _)| r.contains(pos))?.1;
                        let value = self.panel_value_for(key, view);
                        let root = self.pstate.get(key).cloned().unwrap_or_default();
                        let (value, state) = if detail {
                            (Arc::new(panel::selected_detail(&value, &root)?.1), root.detail.as_deref()?)
                        } else { (value, &root) };
                        let rows = panel::rows(&value, state);
                        let row = rows.get(i)?;
                        if !panel::disclosable(row) || row.expanded || row.item["command"].is_string() { return None; }
                        text.position(pos, true).filter(|anchor| text.lines[anchor.row].rect.y == pos.y)
                    });
                    if let Some(anchor) = anchor {
                        let now = self.input_now();
                        let count = match &self.last_panel_press {
                            Some((at, panel, clicked_view, was_detail, p, n)) if panel == key && clicked_view == view && *was_detail == detail
                                && p.row == anchor.row && p.col.abs_diff(anchor.col) <= 1 && now.duration_since(*at) < std::time::Duration::from_millis(400) => n % 3 + 1,
                            _ => 1,
                        };
                        self.last_panel_press = Some((now, key.into(), view.into(), detail, anchor, count));
                        let unit = [scrollback::Unit::Cell, scrollback::Unit::Word, scrollback::Unit::Line][count as usize - 1];
                        let mut range = scrollback::Selection { anchor, head: anchor, unit, ..Default::default() };
                        text.widen(&mut range);
                        self.panel_selections.insert(key.into(), panel_selection::Selected {
                            text: text.clone(), detail, view: view.into(), range,
                        });
                        self.panel_press = Some((key.into(), view.into(), pos, ctx));
                        return;
                    }
                }
            }
        }
        self.panel_click(key, view, pos, button, ctx);
    }

    /// Hidden panels never keep text snapshots. Keep the press tombstone until release so cancellation cannot
    /// turn into activation of a replacement row.
    fn prune_hidden_panel_selections(&mut self) {
        let panels = &self.hit.panels;
        let leaves = &self.leaves;
        let overlay = &self.overlay;
        self.panel_selections.retain(|key, selected| {
            panels.contains_key(key) && if key == "@popup" {
                matches!(overlay, Some(Overlay::Popup { view, .. }) if view == &selected.view)
            } else { leaves.contains(key) }
        });
    }

    /// A live tail must not scroll the text out from under a selection (including an unreleased press).
    fn hold_panel_selection(&self, key: &str, state: &mut panel::State) {
        if let Some(selected) = self.panel_selections.get(key) {
            state.manual_scroll = true;
            if selected.detail {
                if let Some(detail) = state.detail.as_deref_mut() { detail.manual_scroll = true; }
            }
        }
    }

    /// Selection's viewport hold is a render-only projection, not evidence of wheel scrolling.
    /// Persist the renderer's geometry/drafts, but retain the real input state so a clicked control's
    /// synthetic Enter is not consumed by the keyboard's reveal-before-activation guard.
    fn render_panel(&self, key: &str, buf: &mut Buffer, area: Rect, value: &Arc<Value>, state: &mut panel::State,
        focused: bool, pal: &Palette, icons: &Icons) -> panel::Hits {
        state.prepare_for(value, panel::SUPPORTED);
        state.bind_hint_epoch(self.input_epoch(key));
        let holding = self.panel_selections.contains_key(key);
        let scrolling = state.manual_scroll;
        let detail_scrolling = state.detail.as_ref().map(|detail| (state.detail_for.clone(), detail.manual_scroll));
        self.hold_panel_selection(key, state);
        let render = if key == "@popup" { panel::render_popup } else { panel::render };
        let mut hits = render(buf, area, value, state, focused, pal, icons,
            self.ws.entries.get("doc/settings/tui").and_then(|s| s["key_labels"].as_str()));
        hits.revision=self.panel_revision_for(key);
        if holding {
            state.manual_scroll = scrolling;
            if let Some((_, scrolling)) = detail_scrolling.filter(|(owner, _)| owner == &state.detail_for) {
                if let Some(detail) = state.detail.as_deref_mut() { detail.manual_scroll = scrolling; }
            }
        }
        hits
    }

    fn refresh_panel_selection(&mut self, key: &str, hits: &panel::Hits) {
        let Some(selected) = self.panel_selections.get_mut(key) else { return };
        let hits = if selected.detail { hits.detail.as_deref() } else { Some(hits) };
        if !hits.is_some_and(|h| selected.refresh(&h.text, &h.spinners)) {
            self.panel_selections.remove(key);
            self.last_panel_press = None;
            self.message = "selection ended: the text changed".into();
            // Keep panel_press as a tombstone: release must neither copy stale text nor activate a row.
        }
    }

    /// Unrelated rows and animation never invalidate the selected rendered cells.
    fn highlight_panel(&mut self, key: &str, hits: &panel::Hits, buf: &mut Buffer) {
        self.refresh_panel_selection(key, hits);
        if let Some(selected) = self.panel_selections.get(key) { selected.text.highlight(buf, &selected.range); }
    }

    fn panel_scroll(&mut self,key:&str,view:&str,pos:Position,up:bool,ctx:Value) {
        let detail=self.hit.panels.get(key).and_then(|h|h.detail_area).is_some_and(|r|r.contains(pos));
        if detail {let root=self.pstate.entry(key.into()).or_default();root.detail_focus=true;let st=root.detail.get_or_insert_with(Box::default);st.manual_scroll=true;st.top=if up{st.top.saturating_sub(3)}else{st.top.saturating_add(3)};}
        else {
            // The wheel scrolls the list's view, whatever has the keys: a composer being typed in (agent panes
            // autofocus theirs) would otherwise take Up/Down and the conversation could not be scrolled. Scrolling
            // stops `follow` until a key is pressed; scrolled back to the end, following resumes.
            let _ = (view, ctx);
            let st = self.pstate.entry(key.into()).or_default();
            st.detail_focus = false;
            st.manual_scroll = true;
            st.top = if up { st.top.saturating_sub(3) } else { st.top.saturating_add(3) };
        }
    }

    /// A click in a panel: page tabs, expanders, rows (left activates, right opens the row's menu).
    /// Returns whether it hit something.
    fn panel_click(&mut self, key: &str, view: &str, pos: Position, button: MouseButton, ctx: Value) -> bool {
        let before = self.toggle_watch(key, view);
        let handled = self.panel_click_inner(key, view, pos, button, ctx.clone());
        self.fire_toggles(key, view, before, ctx);
        handled
    }

    fn panel_click_inner(&mut self, key: &str, view: &str, pos: Position, button: MouseButton, ctx: Value) -> bool {
        // Every click path (inline actions, a row's menu, chips, rows) runs in the panel's context, as keys do.
        let mut ctx = ctx;
        ctx["panel"] = json!(key);
        ctx["panel_view"] = json!(view);
        let Some(root_hits) = self.hit.panels.get(key) else { return false };
        let details = root_hits.tiny_details.iter().chain(root_hits.detail.iter().flat_map(|hits| &hits.tiny_details)).any(|rect|rect.contains(pos));
        if details {
            if button==MouseButton::Left {self.pstate.remove("@popup");self.open_over(Overlay::Popup{view:panel::SIZE_DETAILS_VIEW.into(),width:48,ctx});}
            return true;
        }
        let zoom = root_hits.zooms.iter().chain(root_hits.detail.iter().flat_map(|hits| &hits.zooms)).any(|rect|rect.contains(pos));
        if zoom {
            if button==MouseButton::Left {self.run_command("client.zoom",json!({"view":key}),ctx,Some(pos));}
            return true;
        }
        let compact = root_hits.detail.as_deref().filter(|h| h.compact_controls.iter().any(|(r,_)|r.contains(pos)) || h.compact_search.is_some_and(|r|r.contains(pos)));
        let controls = compact.unwrap_or(root_hits);
        let mut compact_ctx = ctx.clone();
        compact_ctx["panel_pane"] = json!(if compact.is_some() { "detail" } else { "list" });
        if let Some(menu) = controls.compact_controls.iter().find(|(rect,_)| rect.contains(pos)).map(|(_,menu)| menu.clone()) {
            if button == MouseButton::Left { self.row_menu(&menu, compact_ctx, Some(Position { x: pos.x, y: pos.y.saturating_add(1) })); }
            return true;
        }
        if controls.compact_search.is_some_and(|rect| rect.contains(pos)) {
            self.run_command("client.panel", json!({"action":"filter"}), compact_ctx, None);
            return true;
        }
        let in_detail=root_hits.detail_area.is_some_and(|r|r.contains(pos));
        let hits=if in_detail {let Some(h)=root_hits.detail.as_deref()else{return false};h}else{root_hits};
        if let Some(target) = hits.hints.iter().find(|(rect, _)| rect.contains(pos)).map(|(_, target)| target.clone()) {
            if !self.input_paint_current(key) { return true; }
            let hint_epoch = self.input_epoch(key);
            if button == MouseButton::Left {
                let value = self.panel_value_for(key, view);
                let root = self.pstate.entry(key.into()).or_default();
                root.detail_focus = in_detail;
                let value = if in_detail { panel::selected_detail(&value, root).map(|(_, detail)| Arc::new(detail)).unwrap_or(value) } else { value };
                let state = if in_detail { root.detail.get_or_insert_with(Box::default).as_mut() } else { root };
                let rows = panel::rows(&value, state);
                state.bind_hint_epoch(hint_epoch);
                state.sync_hints(&rows);
                if rows.iter().any(|row| crate::ui_model::panel_hint::target(row).as_ref() == Some(&target)) { state.toggle_hint(target); }
            }
            return true;
        }
        if let Some((_, page)) = hits.pages.iter().find(|(r, _)| r.contains(pos)).copied() {
            let root = self.pstate.entry(key.to_string()).or_default();
            root.detail_focus = in_detail;
            let st = if in_detail { root.detail.get_or_insert_with(Box::default).as_mut() } else { root };
            st.page = page;
            st.sel = 0;
            st.top = 0;
            st.clear_navigation_anchors();
            return true;
        }
        let cell = hits.column_actions.iter().find(|(r, _, _)| r.contains(pos)).copied();
        let inline = hits.actions.iter().find(|(r, _, _)| r.contains(pos)).copied();
        let overflow = hits.action_overflows.iter().find(|(r, _)| r.contains(pos)).copied();
        if let Some((_, row, ai)) = cell.filter(|_| button == MouseButton::Left).or(inline).or(overflow.map(|(r, i)| (r, i, 0))) {
            // Cell and inline actions share row selection, context and the normal command/prompt path.
            let value = self.panel_value_for(key,view);
            let root = self.pstate.entry(key.to_string()).or_default();
            root.detail_focus = in_detail;
            let value = if in_detail { panel::selected_detail(&value, root).map(|(_, v)| Arc::new(v)).unwrap_or(value) } else { value };
            let detail_owner = root.detail_for.clone();
            let st = if in_detail { root.detail.get_or_insert_with(Box::default).as_mut() } else { root };
            st.sel = row;
            // Inline buttons select their row and pane for every button, but only a left click invokes them.
            if button != MouseButton::Left { return true; }
            let st = st.clone();
            if overflow.is_some() {
                if let Some(row) = panel::rows(&value, &st).get(row) {
                    ctx["row"] = json!(row.id);
                    ctx["panel_pane"] = json!(if in_detail { "detail" } else { "list" });
                    if in_detail { ctx["panel_detail_owner"] = json!(detail_owner); }
                    self.row_menu(&row.item, ctx, Some(pos));
                }
                return true;
            }
            let field = if cell.is_some() { "column_actions" } else { "actions" };
            if let Some((id, a)) = panel::rows(&value, &st).get(row)
                .and_then(|r| r.item[field].get(ai).cloned().map(|a| (r.id.clone(), a))) {
                ctx["row"] = json!(id);
                ctx["panel_pane"] = json!(if in_detail { "detail" } else { "list" });
                if in_detail { ctx["panel_detail_owner"] = json!(detail_owner); }
                ctx["_tui_control"]=json!([field,ai]);
                if let Some(actions) = a.as_array() {
                    let items: Vec<Value> = actions.iter().map(|a| { let mut a = a.clone(); if a.is_object() { a["label"] = a["text"].clone(); } a }).collect();
                    self.row_menu(&json!({"menu":items}), ctx, Some(pos));
                } else { self.activate_item(Item::from_entry(&a), ctx, Some(pos)); }
            }
            return true;
        }
        if hits.latest.is_some_and(|r| r.contains(pos)) && !in_detail {
            // "↓ Latest · End": back to the newest row, following again.
            self.run_command("client.panel", json!({"action": "end"}), json!({"panel": key, "panel_view": view}), None);
            if let Some(st) = self.pstate.get_mut(key) { st.manual_scroll = false; }
            return true;
        }
        let facet = hits.facets.iter().find(|(r, _, _)| r.contains(pos)).map(|(_, k, v)| (k.clone(), v.clone()));
        let sort = hits.sort.is_some_and(|r| r.contains(pos));
        let column = hits.column_sorts.iter().find(|(r, _, _)| r.contains(pos)).map(|(_, group, i)| (group.clone(), *i));
        if facet.is_some() || sort || column.is_some() {
            let value = self.panel_value_for(key,view);
            let root = self.pstate.entry(key.to_string()).or_default();
            root.detail_focus = in_detail;
            let selected = if in_detail { panel::selected_detail(&value, root) } else { None };
            let (value, st) = match &selected {
                Some((id, v)) => { panel::sync_detail(root, id); (Arc::new(v.clone()), root.detail.get_or_insert_with(Box::default).as_mut()) }
                None => (value, root),
            };
            if let Some((group, i)) = column {
                if button == MouseButton::Left { panel::cycle_column_sort(&value, st, group.as_deref(), i); }
            } else {
                match facet { Some((k, v)) => panel::choose_facet(&value, st, &k, v.as_deref()), None => panel::cycle_sort(&value, st) }
            }
            return true;
        }
        // Draft hit geometry comes from the same cursor-following visual layout as drawing.
        if button == MouseButton::Left {
            if let Some((rect, i, first)) = hits.composers.iter().find(|(r, _, _)| r.contains(pos)).copied() {
                let value = self.panel_value_for(key,view);
                let root = self.pstate.entry(key.to_string()).or_default();
                root.detail_focus = in_detail;
                let value = if in_detail { panel::selected_detail(&value, root).map(|(_, v)| Arc::new(v)).unwrap_or(value) } else { value };
                let st = if in_detail { root.detail.get_or_insert_with(Box::default).as_mut() } else { root };
                if let Some(row) = panel::rows(&value, st).get(i) {
                    let c = st.composers.entry(row.id.clone()).or_insert_with(|| Composer::new(&row.item));
                    if !c.read_only() {
                        c.editor.cursor = c.editor.layout(rect.width as usize).offset(first + (pos.y - rect.y) as usize, (pos.x - rect.x) as usize);
                    }
                    st.sel = i; st.chip = 0; st.editing = Some(row.id.clone());
                    return true;
                }
            }
        }
        let toggle=hits.toggles.iter().any(|(r,_)|r.contains(pos));
        if let Some((_, row, chip)) = hits.chips.iter().find(|(r, _, _)| r.contains(pos)).copied() {
            let composer_row = {
                let value = self.panel_value_for(key, view);
                let root = self.pstate.get(key).cloned().unwrap_or_default();
                let kind = |value: &Value, st: &panel::State| panel::rows(value, st).get(row).map(|r| panel::kind(&r.item) == "composer");
                if in_detail { panel::selected_detail(&value, &root).and_then(|(_, v)| kind(&v, root.detail.as_deref().unwrap_or(&panel::State::default()))) }
                else { kind(&value, &root) }
            }.unwrap_or(false);
            let root = self.pstate.entry(key.to_string()).or_default();root.detail_focus=in_detail;
            let st=if in_detail{root.detail.get_or_insert_with(Box::default).as_mut()}else{root};
            st.sel = row;
            st.chip = chip;
            // relay-158: the clicked chip is on screen, so skip the keyboard's reveal-before-Enter guard and keep the
            // reader where they are afterwards (a pager chip pages; the conversation never jumps). A composer's own
            // controls keep their behaviour (sending follows the end).
            let was_scrolling = std::mem::replace(&mut st.manual_scroll, false);
            // A composer's control (or Send) acts as that control, never as a key for the draft being typed: a click
            // on [steer] while typing must choose steer, not send the draft. Typing goes on after a choice.
            let typing = st.editing.take();
            if button == MouseButton::Left {
                self.panel_key(key, view, KeyEvent::new(KeyCode::Enter, KeyModifiers::NONE), ctx);
            }
            let root = self.pstate.entry(key.to_string()).or_default();
            let st = if in_detail { root.detail.get_or_insert_with(Box::default).as_mut() } else { root };
            if let Some(id) = typing {
                if st.editing.is_none() { st.editing = Some(id); st.chip = 0; }
            }
            if !composer_row && was_scrolling { st.manual_scroll = true; }
            return true;
        }
        if let Some((_, i)) = hits.expanders.iter().find(|(r, _)| r.contains(pos)) {
            // Carets change only open state, never selection, focus, scrolling or composer editing.
            let value = self.panel_value_for(key,view);
            let root = self.pstate.entry(key.to_string()).or_default();
            let (value, st) = if in_detail {
                let Some((_, value)) = panel::selected_detail(&value, root) else { return false };
                (Arc::new(value), root.detail.get_or_insert_with(Box::default).as_mut())
            } else { (value, root) };
            if let Some(r) = panel::rows(&value, st).get(*i) {
                let open = if !r.has_children && panel::fold(&r.item).is_some() { !panel::unfolded(r, st) } else { !r.expanded };
                st.open.insert(r.id.clone(), open);
            }
            return true;
        }
        let Some(i) = hits.rows.iter().find(|(r, _)| r.contains(pos)).map(|x| x.1) else { return false };
        let value=self.panel_value_for(key,view);
        let mut container=self.pstate.get(key).cloned().unwrap_or_default();container.detail_focus=in_detail;
        let (value,mut st)=if in_detail {let Some((id,v))=panel::selected_detail(&value,&container)else{return false};panel::sync_detail(&mut container,&id);(Arc::new(v),*container.detail.take().unwrap_or_default())}else{(value,container.clone())};
        let rows=panel::rows(&value,&st);
        let save=|mut root:panel::State,state:panel::State|{if in_detail{root.detail=Some(Box::new(state));root}else{state}};
        // A plain release opens a closed commandless parent, without changing selection/focus/scroll/editing.
        // Open parents and passive folds stay selection surfaces; own commands and controls keep their paths.
        if button == MouseButton::Left
            && rows.get(i).is_some_and(|r| !r.item["command"].is_string()
                && (r.has_children || panel::fold(&r.item).is_some() || panel::passive_text(&r.item))) {
            if let Some(row) = rows.get(i).filter(|row| panel::disclosable(row) && !row.expanded) {
                let root = self.pstate.entry(key.to_string()).or_default();
                let state = if in_detail { root.detail.get_or_insert_with(Box::default).as_mut() } else { root };
                state.open.insert(row.id.clone(), true);
            }
            return true;
        }
        // While typing in the composer (agent panes autofocus it), a click on another row acts on that row without
        // the view jumping back to the end or the keys leaving the draft: the view stays where it is (as if
        // scrolled) and typing goes on; a key typed into the draft follows the end again.
        let typing = st.editing.clone().filter(|_| rows.get(i).is_some_and(|r| panel::kind(&r.item) != "composer"));
        // relay-158: a click on an on-screen row keeps a scrolled-up reader where they are (only the input row
        // returns to the end, relay-151).
        let composer_row = rows.get(i).is_some_and(|r| panel::kind(&r.item) == "composer");
        let was_scrolling = st.manual_scroll && !composer_row;
        // A right click only opens the row's menu: nothing to reveal, the reader stays put.
        st.sel = i;st.manual_scroll = typing.is_some() || (was_scrolling && button == MouseButton::Right);
        st.current_hidden = false;
        st.current_navigation = false;
        if button == MouseButton::Right {
            if let Some(r) = rows.get(i) {
                ctx["row"] = json!(r.id);
                ctx["panel_pane"] = json!(if in_detail { "detail" } else { "list" });
                if in_detail { ctx["panel_detail_owner"] = json!(container.detail_for); }
            }
        }
        // A click on a composer's text while typing keeps typing (as a key, Enter would send the draft).
        if st.editing.is_some() && rows.get(i).is_some_and(|r| panel::kind(&r.item) == "composer") { self.pstate.insert(key.to_string(), save(container,st)); return true; }
        if let Some(id) = typing.filter(|_| !in_detail) {
            // Activate the clicked row as Enter would, but not through the draft (Enter there sends it).
            // This target is already visible: bypass the keyboard's reveal-before-Enter guard,
            // then restore manual scrolling below so expansion does not jump to the composer.
            st.editing = None;
            st.manual_scroll = false;
            self.pstate.insert(key.to_string(), save(container, st));
            if button == MouseButton::Left { self.panel_key(key, view, KeyEvent::new(KeyCode::Enter, KeyModifiers::NONE), ctx); }
            else if button == MouseButton::Right {
                let item = rows.get(i).map(|r| r.item.clone()).unwrap_or(Value::Null);
                if item["menu"].is_array() || panel::table_action_menu(&item).is_some() { self.row_menu(&item, ctx, Some(pos)); }
            }
            let st = self.pstate.entry(key.to_string()).or_default();
            if st.editing.is_none() { st.editing = Some(id); }
            st.manual_scroll = true;
            return true;
        }
        self.pstate.insert(key.to_string(), save(container,st));
        if !in_detail && !toggle && button==MouseButton::Left && rows.get(i).is_some_and(|r|r.item["detail_panel"].is_object()){return true;}
        match button {
            MouseButton::Right => {
                let item = rows.get(i).map(|r| r.item.clone()).unwrap_or(Value::Null);
                if item["menu"].is_array() || panel::table_action_menu(&item).is_some() {
                    self.row_menu(&item, ctx, Some(pos));
                    return true;
                }
                false
            }
            _ => {
                self.panel_key(key, view, KeyEvent::new(KeyCode::Enter, KeyModifiers::NONE), ctx);
                if was_scrolling {
                    let root = self.pstate.entry(key.to_string()).or_default();
                    let st = if in_detail { root.detail.get_or_insert_with(Box::default).as_mut() } else { root };
                    st.manual_scroll = true;
                }
                true
            }
        }
    }

    /// None: the program did not request this event; Some(false): consumed/refused, never a selection fallback.
    fn forward_mouse(&mut self, view: &str, m: &MouseEvent) -> Option<bool> {
        let (_, _, inner) = self.hit.leaves.iter().find(|(v, _, _)| v == view).cloned()?;
        let t = self.terms.get(view)?;
        let mut col = m.column.saturating_sub(inner.x).min(inner.width.saturating_sub(1));
        let mut row = m.row.saturating_sub(inner.y).min(inner.height.saturating_sub(1));
        if let Some(v)=self.hit.viewports.get(view){row=row.saturating_add(v.crop.y.saturating_sub(v.input.y));col=col.saturating_add(v.crop.x.saturating_sub(v.input.x));}
        let (mode, encoding) = t.emu.mouse();
        let bytes = mouse::encode(m, col, row, mode, encoding)?;
        let sid = t.stream;
        if !self.stack_mouse_input_allowed(view)||!self.current_terminal_input(view) { return Some(false); }
        let Some(sid)=sid else{self.cancel_child_capture("terminal stream is not attached");self.message="not sent: this terminal is not attached; mouse capture ended".into();return Some(false);};
        self.send_input(sid, bytes);
        Some(true)
    }

    fn drag_to(&mut self, pos: Position) {
        let Some(d) = self.drag.as_mut() else { return };
        let i = d.div.index;
        let (p, origin) = if d.div.side_by_side { (pos.x, d.div.parent.x) } else { (pos.y, d.div.parent.y) };
        let start: u16 = d.sizes[..i].iter().sum();
        let total = d.sizes[i] + d.sizes[i + 1];
        let min = 3.min(total / 2);
        let a = (p.saturating_sub(origin) + 1).saturating_sub(start).clamp(min, total - min);
        d.moved |= d.sizes[i] != a;
        d.sizes[i] = a;
        d.sizes[i + 1] = total - a;
        self.overrides.insert(d.div.path.clone(), d.sizes.clone());
    }

    fn end_drag(&mut self) {
        self.invalidate_all_inputs("viewport resize preview ended",true);
        let Some(d) = self.drag.take() else { return };
        if !d.moved {
            self.overrides.remove(&d.div.path);
            return; // a press/release must not persist a temporarily shrunken requested width
        }
        let Some((name, mut root)) = self.active_layout() else { return };
        if d.source.0.as_deref() != Some(name.as_str()) {
            self.overrides.remove(&d.div.path);
            self.message = "layout changed; resize again".into();
            return;
        }
        let Some(node) = node_at_mut(&mut root, &d.div.path) else { return };
        let old_sizes = node["sizes"].as_array().cloned().unwrap_or_default();
        let sizes = crate::ui_model::split::resized(&old_sizes, &d.sizes, d.div.index);
        let command = node["resize"]["command"].as_str().map(String::from)
            .filter(|name| self.ws.commands.get(name).is_some_and(|c| c["available"] == true));
        let key = format!("layout/{name}");
        let expect = d.source.1;
        let preview = ResizePreview { generation: self.resize_generation, layout: name.clone(),
            target: ResizeTarget::Split(d.div.path.clone()), await_layout: command.is_none() };
        if let Some(command) = command {
            self.invoke_with_preview(&command, json!({"sizes": sizes, "divider_index": d.div.index,
                "context": {"layout": name, "layout_version": expect, "path": d.div.path}}), None, Some(preview));
        } else {
            node["sizes"] = json!(sizes);
            self.apply_resize("resize", json!([{"op": "set", "key": key, "value": root, "expect": expect}]), preview);
        }
    }

    fn clear_resize_previews(&mut self) {
        self.overrides.clear();
        self.collection_overrides.clear();
    }

    fn begin_resize(&mut self) {
        self.resize_generation = self.resize_generation.wrapping_add(1);
        self.clear_resize_previews();
    }

    fn finish_resize_preview(&mut self, preview: &ResizePreview) {
        // A late reply owns only its gesture, never a newer drag/window or connection.
        if preview.generation != self.resize_generation
            || self.window.shown(&self.ws).as_deref() != Some(preview.layout.as_str()) { return; }
        match &preview.target {
            ResizeTarget::Split(path) => { self.overrides.remove(path); }
            ResizeTarget::Collection(stack, entry) => { self.collection_overrides.remove(&(stack.clone(), entry.clone())); }
        }
    }

    fn apply_resize(&mut self, note: &str, ops: Value, preview: ResizePreview) {
        let (peer, tx, connection, name) = (self.peer.clone(), self.tx.clone(), self.connection, note.to_string());
        tokio::spawn(async move {
            let result = peer.call("workspace.apply", json!({"ops":ops,"note":name,"durability":crate::store::Durability::Durable})).await;
            let _ = tx.send(Msg::CommandReply { connection, name, ctx:Value::Null, composer:None, resize:Some(preview), result });
        });
    }

    // ---- actions (all through public primitives) ---------------------------------------------

    fn palette_items(&self) -> Vec<String> {
        let q = match &self.overlay {
            Some(Overlay::Palette { query, .. }) => query.split_whitespace().next().unwrap_or("").to_lowercase(),
            _ => String::new(),
        };
        self.ws.commands
            .values()
            .filter(|c| c["available"] == true)
            .filter(|c| q.is_empty() || c["name"].as_str().unwrap_or("").to_lowercase().contains(&q) || c["title"].as_str().unwrap_or("").to_lowercase().contains(&q))
            .filter_map(|c| c["name"].as_str().map(String::from))
            .collect()
    }

    fn invoke(&mut self, name: &str, args: Value) { self.invoke_then(name, args, None) }

    /// Invoke asynchronously; the app applies a reply only on its originating connection.
    fn invoke_then(&mut self, name: &str, args: Value, composer: Option<ComposerSend>) {
        self.invoke_with_preview(name, args, composer, None);
    }

    fn invoke_with_preview(&mut self, name: &str, args: Value, composer: Option<ComposerSend>, resize: Option<ResizePreview>) {
        let control = if self.keymap_dispatch { None } else {
            let Ok(control) = self.begin_control_command(name, &args, &args["context"]) else { return };
            Some(control)
        };
        self.invoke_with_control(name, args, composer, resize, control);
    }

    fn invoke_with_control(&mut self, name: &str, mut args: Value, composer: Option<ComposerSend>, resize: Option<ResizePreview>, control: Option<u64>) {
        if !self.connected { self.message="core disconnected; nothing sent".into(); return; }
        let Some(action_id) = self.user_action_id() else {
            // Definitively not submitted: settle only local preparation, never leave a false pending send.
            let reply = Msg::CommandReply { connection: self.connection, name: name.into(), ctx: args["context"].clone(),
                composer, resize, result: Err(crate::rpc::RpcError::new("unavailable", "not sent: user-action identity unavailable")) };
            if let Some(control)=control { self.control_command_reply(control, reply); } else { self.on_msg(reply); }
            return;
        };
        if !args.is_object() { args = json!({}); }
        if !args["context"].is_object() { args["context"] = json!({}); }
        if let Some(context) = args["context"].as_object_mut() {
            context.remove("_tui_control");
            context.remove("_tui_title_index");
        }
        args["context"]["action_id"] = json!(action_id);
        #[cfg(test)] self.command_submissions.push((name.into(), args.clone()));
        let (peer, tx, name, connection) = (self.peer.clone(), self.tx.clone(), name.to_string(), self.connection);
        self.message = format!("running {name}…");
        let timing = composer.as_ref().and_then(|_| args["context"]["send_id"].as_str())
            .map(|id| crate::send_timing::Trace::new(crate::send_timing::Layer::Client, id));
        tokio::spawn(async move {
            let ctx = args["context"].clone();
            let result = peer.call("command.invoke", json!({"name": name, "args": args})).await;
            if let Some(mut timing) = timing { timing.mark(crate::send_timing::Stage::Reply); timing.finish(); }
            let reply = Msg::CommandReply { connection, name, ctx, composer, resize, result };
            let reply = match control {
                Some(command)=>Msg::ControlCommandReply {command,reply:Box::new(reply)},
                None=>reply,
            };
            let _ = tx.send(reply);
        });
    }

    fn apply(&mut self, note: &str, ops: Value, durability:crate::store::Durability) {
        let (peer, tx) = (self.peer.clone(), self.tx.clone());
        let note = note.to_string();
        tokio::spawn(async move {
            if let Err(e) = peer.call("workspace.apply", json!({"ops": ops, "note": note, "durability":durability})).await {
                let _ = tx.send(Msg::Info(format!("{note}: {e}")));
                let _ = tx.send(Msg::ClearOverrides);
            }
        });
    }

    fn active_layout(&self) -> Option<(String, Value)> {
        let name = self.window.shown(&self.ws)?;
        let v = self.ws.entries.get(&format!("layout/{name}"))?.clone();
        Some((name, v))
    }

    /// Redraw for another layout in this window: leave zoom, drop previews and `current_when` marks.
    fn window_changed(&mut self) {
        self.invalidate_all_inputs("workspace changed",true);
        self.cancel_child_capture("workspace changed");
        self.unzoom();
        self.pending_focus=None;
        self.clear_resize_previews();
        self.stack_title=None;
        self.stack_drag=None;
        for state in self.pstate.values_mut() { state.end_current_navigation(); }
        self.panel_values.lock().unwrap().clear();
    }

    /// Show `name` in this window only (a reply hint, `client.layout`, this window's reset).
    fn show_layout(&mut self, name: &str) {
        match self.window.show(&self.ws, name) {
            Ok(true) => self.window_changed(),
            Ok(false) => {}
            Err(message) => self.message = message,
        }
    }

    /// Keep this window on an existing layout (after a snapshot or a workspace change).
    fn settle_window(&mut self) {
        match self.window.settle(&self.ws) {
            Settled::Same => {}
            Settled::Took(_) => self.window_changed(),
            Settled::Closed { was, now } => {
                self.message = match now { Some(now) => format!("workspace {was} closed; showing {now}"), None => format!("workspace {was} closed") };
                self.window_changed();
            }
        }
    }

    fn select_tab(&mut self, path: &[usize], i: usize) {
        if self.child_capture(){self.message="Finish the current mouse gesture before selecting a tab".into();return;}
        let Some((name, mut root)) = self.active_layout() else { return };
        let Some(tabs) = node_at_mut(&mut root, path) else { return };
        let n = tabs["tabs"].as_array().map(|t| t.len()).unwrap_or(0);
        if i >= n || tabs["active"].as_u64() == Some(i as u64) {
            return;
        }
        tabs["active"] = json!(i);
        let key = format!("layout/{name}");
        let expect = self.ws.versions.get(&key).copied();
        self.apply("select tab", json!([{"op": "set", "key": key, "value": root, "expect": expect}]), crate::store::Durability::Deferred);
    }

    // ---- drawing -----------------------------------------------------------------------------

    fn maintenance_deadline(&self) -> Option<std::time::Instant> {
        let toast = self.toast.as_ref().map(|(_, _, until)| *until);
        let retry = self.terms.values().filter(|term| self.connected && term.stream.is_none() && !term.attaching
            && self.ws.resources.get(&term.resource).is_some_and(|r| r["state"] == "live" && r["available"] != false))
            .filter_map(|term| term.retry_at).min();
        toast.into_iter().chain(retry).min()
    }

    fn draw_spinner_frame(&mut self, f: &mut Frame, previous: &Buffer, previous_frame: usize) {
        if previous.area != f.area() || self.maintenance_deadline().is_some_and(|at| std::time::Instant::now() >= at) {
            self.draw(f); return;
        }
        f.buffer_mut().clone_from(previous);
        let glyph = crate::ui_model::spinner::FRAMES[previous_frame];
        let painted: usize = self.hit.panels.values_mut().map(|hits|
            hits.paint_spinners(f.buffer_mut(), glyph, self.spinner.frame)).sum();
        self.spinner.visible(painted > 0, std::time::Instant::now());
        if let Some(cursor) = self.frame_cursor { f.set_cursor_position(cursor); }
    }

    fn draw(&mut self, f: &mut Frame) {
        self.frame_cursor = None;
        // Resolved every frame, so a theme or icon set change shows on the next redraw. Safe mode uses
        // the built-in palette and no icon set, so neither can lock anyone out.
        let pal = if self.ws.safe_mode { Palette::default() } else { Palette::from_theme(self.ws.entries.get(theme::ENTRY)) };
        let icons = Icons::new(if self.ws.safe_mode { None } else { self.ws.entries.get(icons::ENTRY) }, self.nerd_icons());
        let [main, status] = Layout::vertical([Constraint::Fill(1), Constraint::Length(1)]).areas(f.area());
        let mut hit = Hit { source: self.active_layout_key(), ..Hit::default() };
        self.normal_visible.clear();
        // Only a focused terminal's cursor carries its program's shape; anything else gets the user's default.
        self.cursor_style = CursorShape::Default;
        match self.active_layout() {
            Some((_, mut root)) => {
                self.collect_occurrences();
                self.tab_marks(&mut root);
                self.shown_tab_titles(&mut root);
                let tabbar = self.menu_items("tabbar", &json!({}));
                let tabstyle = crate::ui_model::tabbar::Style::from_setting(self.ws.entries.get(crate::ui_model::tabbar::ENTRY));
                match self.zoomed.clone() {
                    None => self.walk_stacks(&root,main.width,main.height,i64::from(main.x),i64::from(main.y),main,&mut vec![],&mut vec![],&mut vec![],None,&mut hit,f.buffer_mut(),&pal,&icons,&tabbar,&tabstyle),
                    Some(z) => {
                        // Lay out normally off-screen to find the pane, then give it the whole area.
                        let mut scratch = Buffer::empty(main);
                        self.walk_stacks(&root,main.width,main.height,i64::from(main.x),i64::from(main.y),main,&mut vec![],&mut vec![],&mut vec![],None,&mut hit,&mut scratch,&pal,&icons,&tabbar,&tabstyle);
                        self.normal_visible=hit.leaves.iter().filter(|(_,r,_)|r.width>0&&r.height>0).map(|(v,_,_)|v.clone()).collect();
                        match hit.leaves.iter().position(|(v, _, _)| *v == z) {
                            Some(i) => {
                                let path = hit.leaf_paths[i].clone();
                                hit = Hit{source:self.active_layout_key(),..Hit::default()};
                                hit.leaves.push((z, main, Block::bordered().inner(main)));
                                hit.leaf_paths.push(path);
                                self.focus = 0;
                            }
                            None if self.occurrences.get(&z).is_some_and(|o|Some(o.layout.as_str())==self.window.shown(&self.ws).as_deref())=>{
                                let path=self.occurrences[&z].path.clone();
                                hit=Hit{source:self.active_layout_key(),..Hit::default()};hit.leaves.push((z,main,Block::bordered().inner(main)));hit.leaf_paths.push(path);self.focus=0;
                            }
                            None => {
                                // The zoomed pane is gone: stop zooming.
                                self.unzoom();self.pending_focus=None;
                                hit = Hit{source:self.active_layout_key(),..Hit::default()};
                                self.walk_stacks(&root,main.width,main.height,i64::from(main.x),i64::from(main.y),main,&mut vec![],&mut vec![],&mut vec![],None,&mut hit,f.buffer_mut(),&pal,&icons,&tabbar,&tabstyle);
                            }
                        }
                    }
                }
            }
            None => {
                if self.recovery_only {
                    let menu = format!("Click vqro or press {} for the menu", self.key_labels(&self.prefix()));
                    let text = vec![Line::from("Workspace not loaded (core busy)"), Line::styled(menu, pal.style(Some("dim")))];
                    f.render_widget(Paragraph::new(text).style(pal.style(None)), main);
                } else {
                    let text = format!("No layout yet.\n\nClick vqro (bottom left) or press {} for the menu:\n  n  open a shell\n  R  one tab per terminal\n  :  all commands", self.key_labels(&self.prefix()));
                    f.render_widget(Paragraph::new(text).style(pal.style(None)).block(Block::bordered().title(" vqro ").border_style(pal.border(true))), main);
                }
            }
        }
        if self.zoomed.is_none(){self.normal_visible=hit.leaves.iter().filter(|(_,r,_)|r.width>0&&r.height>0).map(|(v,_,_)|v.clone()).collect();}
        self.hit=hit;
        let previous=self.leaves.get(self.focus).cloned();
        self.leaves = self.hit.leaves.iter().map(|(v, _, _)| v.clone()).collect();
        if let Some((args,ctx))=self.pending_view_focus.take(){self.run_command("client.focus",args,ctx,None);}
        if let Some(previous)=previous {
            if let Some(index)=self.leaves.iter().position(|v|v==&previous){self.focus=index;}
            else if let Some(o)=self.occurrences.get(&previous){if let Some((id,entry,_))=o.stacks.last(){if let Some(s)=self.hit.stacks.iter().find(|s|&s.id==id){self.stack_title=Some((s.key.clone(),entry.clone()));}}}
        }
        if let Some(v)=self.pending_focus.clone(){
            if let Some(i)=self.hit.leaves.iter().position(|(key,_,_)|key==&v){self.focus=i;self.stack_title=None;self.pending_focus=None;}
            else if !self.occurrences.contains_key(&v){self.pending_focus=None;self.message="Focus target is no longer declared".into();}
        }
        if self.focus >= self.leaves.len() {
            self.focus = 0;
        }
        // An initially all-collapsed collection has no body to inherit focus
        // from. Its first visible title remains the usable expansion control.
        if self.stack_title.is_none() && self.leaves.is_empty() {
            self.stack_title=self.hit.stacks.iter().flat_map(|stack|&stack.entries)
                .filter(|entry|entry.body_rows==0&&entry.title.width>0&&entry.title.height>0)
                .min_by_key(|entry|(entry.title.y,entry.title.x))
                .map(|entry|(entry.stack.clone(),entry.entry.clone()));
        }
        let now = self.leaves.get(self.focus).cloned();
        if now.is_some() && now != self.focus_now {
            self.focus_last = std::mem::replace(&mut self.focus_now, now);
        }
        if self.stack_title.is_none() { self.autofocus(); }
        self.paint_stack_frames(f.buffer_mut(), &pal);
        // Drop terminals no longer shown.
        let gone: Vec<String> = self.terms.keys().filter(|v| !self.leaves.contains(v) && !self.occurrences.contains_key(*v)).cloned().collect();
        for v in gone { self.retire_terminal(&v); }
        let mut cursor = None;
        let panel_focus = match self.overlay.as_ref() {
            Some(Overlay::Popup { .. }) => Some("@popup".to_string()),
            Some(_) => None,
            None => self.leaves.get(self.focus).cloned().filter(|_| self.stack_title.is_none()),
        };
        for (key, state) in &mut self.pstate {
            if panel_focus.as_deref() != Some(key.as_str()) { state.end_current_navigation(); }
        }
        let leaves = self.hit.leaves.clone();
        for (i, (view, rect, _)) in leaves.iter().enumerate() {
            if rect.width==0 || rect.height==0 {continue;}
            let focused=i==self.focus && self.stack_title.is_none();
            if let Some(viewport)=self.hit.viewports.get(view).cloned() {
                let mut buffer=Buffer::empty(viewport.crop);
                let action_start=self.hit.title_actions.len();
                let c=self.draw_view_buffer(&mut Paint(&mut buffer),view,viewport.logical,focused,&pal,&icons);
                let dx=i64::from(viewport.screen.x)-i64::from(viewport.crop.x);
                let dy=i64::from(viewport.screen.y)-i64::from(viewport.crop.y);
                let actions=self.hit.title_actions.split_off(action_start);
                for (rect,key,action) in actions {
                    let rect=rect.intersection(viewport.crop);
                    if rect.width>0&&rect.height>0{self.hit.title_actions.push((Rect::new((i64::from(rect.x)+dx) as u16,(i64::from(rect.y)+dy) as u16,rect.width,rect.height),key,action));}
                }
                self.record_stack_safety(view,&viewport);
                if self.view_kind(view)=="panel"&&self.hit.viewports.get(view).is_some_and(|v|!v.fits){self.pause_panel_input(view,&mut buffer,&pal);}
                stack::copy_buffer(&buffer,f.buffer_mut(),dx,dy,viewport.screen);
                if let Some(hits)=self.hit.panels.get_mut(view){hits.clip_translate(viewport.crop,dx,dy);}
                if let Some(hits)=self.hit.panels.remove(view){self.highlight_panel(view,&hits,f.buffer_mut());self.hit.panels.insert(view.clone(),hits);}
                if let Some((_,_,inner))=self.hit.leaves.iter_mut().find(|(id,_,_)|id==view) {
                    *inner=stack::visible(i64::from(inner.x)+dx,i64::from(inner.y)+dy,inner.width,inner.height,viewport.screen);
                }
                if let Some((x,y))=c.filter(|&(x,y)|viewport.crop.contains(Position::new(x,y))){cursor=Some(((i64::from(x)+dx) as u16,(i64::from(y)+dy) as u16));}
            } else {
                if let Some(c) = self.draw_view(f, view, *rect, focused, &pal, &icons) { cursor = Some(c); }
                if self.view_kind(view)=="panel"&&self.has_stack_ancestor(view)&&!self.panel_context_visible(view){self.pause_panel_input(view,f.buffer_mut(),&pal);}
            }
        }
        self.draw_status(f, status, &pal, &icons);
        self.draw_overlay(f, main, &pal, &icons);
        self.prune_hidden_panel_selections();
        // Disposable paint caches stay bounded independently of drafts/uncertain effects.
        let painted:Vec<_>=self.hit.leaves.iter().map(|(key,..)|key.clone()).chain(self.hit.panels.keys().cloned()).collect();for key in painted{let epoch=self.input_epoch(&key);self.hit.input_epochs.insert(key,epoch);}
        let source_keys:HashMap<_,_>=self.panel_values.lock().unwrap().iter().map(|(key,value)|(key.clone(),value["adaptive"].is_object()||value["presentation"].is_object())).collect();
        let effective_keys:HashSet<_>=self.panel_effective.lock().unwrap().keys().cloned().collect();
        for (key, state) in &mut self.pstate {
            let retained=match source_keys.get(key){Some(true)=>effective_keys.contains(key),Some(false)=>true,None=>false};
            if !self.hit.panels.contains_key(key)||!retained { state.release_presentation(); }
        }
        self.panel_effective.lock().unwrap().retain(|key,_|self.hit.panels.contains_key(key));
        self.draw_toast(f, main, &pal);
        let glyph = crate::ui_model::spinner::FRAMES[self.spinner.frame];
        let visible = self.hit.panels.values().any(|hits| hits.spinner_visible(f.buffer_mut(), glyph));
        self.spinner.visible(visible, std::time::Instant::now());
        if let (Some(c), None) = (cursor, &self.overlay) {
            self.frame_cursor = Some(c);
            f.set_cursor_position(c);
        } else {
            self.cursor_style = CursorShape::Default;
        }
    }

    /// After a frame: send the cursor shape the focused program asked for (DECSCUSR), only when it changed.
    fn sync_cursor_style(&mut self) {
        if self.cursor_style == self.cursor_sent { return; }
        self.cursor_sent = self.cursor_style;
        let _ = crossterm::execute!(std::io::stdout(), cursor_shape(self.cursor_style));
    }

    fn draw_view(&mut self, f: &mut Frame, view: &str, rect: Rect, focused: bool, pal: &Palette, icons: &Icons) -> Option<(u16, u16)> {
        self.draw_view_buffer(&mut Paint(f.buffer_mut()),view,rect,focused,pal,icons)
    }

    fn draw_view_buffer(&mut self, f: &mut Paint, view: &str, rect: Rect, focused: bool, pal: &Palette, icons: &Icons) -> Option<(u16, u16)> {
        // Choosing a kind/fallback must not copy a panel's entire published body.
        // Terminal painting needs a small owned descriptor so App can mutate below.
        fn drawing_metadata(value: &Value) -> Value {
            let mut metadata = crate::ui_model::view::resolution_metadata(value, None);
            if value["kind"] == "terminal" {
                let fields = metadata.as_object_mut().expect("resolution metadata object");
                for key in ["resource", "title", "notice"] {
                    if let Some(value) = value.get(key) { fields.insert(key.into(), value.clone()); }
                }
            }
            metadata
        }
        let border = pal.border(focused);
        let zoomed = self.zoomed.as_deref() == Some(view);
        let unframed=self.hit.viewports.get(view).is_some_and(|v|v.unframed);
        let frame_title_visible=self.hit.viewports.get(view).is_none_or(|v|v.crop.y==0);
        let Some(original) = self.ws.entries.get(&format!("view/{}",self.real_view(view))).map(drawing_metadata) else {
            f.render_widget(Paragraph::new(format!("view {view} is missing")).block(Block::bordered().border_style(border)), rect);
            return None;
        };
        // Draw the view's fallback when this client can't render it; the pane keeps the original view id.
        let (shown, v) = match self.shown_view(view).0 {
            Some(shown) => {
                let value = self.ws.entries.get(&format!("view/{shown}")).map(drawing_metadata).unwrap_or(original);
                (shown, value)
            },
            None => {
                // Exhausting the fallback chain is a placeholder, never authority to attach the original.
                let missing = panel::missing_for(&original, panel::SUPPORTED);
                let reason = if missing.is_empty() {
                    format!("kind `{}` is not supported by this client", original["kind"].as_str().unwrap_or(""))
                } else { format!("unsupported requirements: {}", missing.join(", ")) };
                f.render_widget(Paragraph::new(format!("view {view}: {reason}")).block(Block::bordered().border_style(border)), rect);
                return None;
            }
        };
        match v["kind"].as_str().unwrap_or("") {
            "terminal" => {
                let rid = v["resource"].as_str().unwrap_or("").to_string();
                let res = self.ws.resources.get(&rid).cloned();
                let scroll = self.terms.get(view).map(|t| t.emu.scroll_offset()).unwrap_or(0);
                let title = match &res {
                    Some(r) => {
                        let name = v["title"].as_str().map(String::from).or_else(|| resource_name(r)).unwrap_or_else(|| rid.clone());
                        let status = r["status"]["state"].as_str().map(|s| format!(" [{s}]")).unwrap_or_default();
                        let fin = if r["available"] == false { " (unavailable)" } else if r["state"] == "finished" { " (finished)" } else { "" };
                        let sc = if scroll > 0 { format!(" ↑{scroll}") } else { String::new() };
                        format!(" {name}{status}{fin}{sc} ")
                    }
                    None => format!(" {rid} (gone) "),
                };
                let title_style = if title.contains("unknown command") { Style::new().fg(pal.dim) } else { Style::new() };
                let mut block = if unframed {Block::default()}else if frame_title_visible{Block::bordered().title(Span::styled(title, title_style)).border_style(border)}else{Block::bordered().border_style(border)};
                if zoomed && !unframed && frame_title_visible && rect.width >= 14 {
                    let label = if rect.width >= 30 { " [Unzoom] Esc back " } else { " [Unzoom] " };
                    let start = rect.right().saturating_sub(label.len() as u16 + 1);
                    block = block.title(Line::styled(label,pal.style(Some("control"))).right_aligned());
                    self.hit.title_actions.push((Rect::new(start+1,rect.y,8,1),view.into(),json!({"command":"client.zoom","args":{"enabled":false}})));
                }
                let mut inner = block.inner(rect);
                let (block,frame_rect)=clip_frame(block,rect,f.buffer_mut().area,unframed);
                f.render_widget(block, frame_rect);
                // Generic live notice: rendered beside the stream, never fed into its emulator/input.
                let notice = self.ws.live.get(&shown).and_then(|live| live.get("notice")).unwrap_or(&v["notice"]);
                if let Some(text) = notice["text"].as_str().filter(|text| !text.is_empty()) {
                    if inner.height > 1 {
                        f.render_widget(Paragraph::new(text).style(pal.style(notice["style"].as_str())), Rect { height: 1, ..inner });
                        inner.y += 1;
                        inner.height -= 1;
                    }
                }
                if let Some((_, _, hit_inner)) = self.hit.leaves.iter_mut().find(|(id, _, _)| id == view) {
                    *hit_inner = inner; // transformed to screen coordinates after clipped rendering
                }
                if inner.width == 0 || inner.height == 0 {
                    return None;
                }
                let available = res.as_ref().is_some_and(|r| r["available"] != false);
                let live = res.as_ref().map(|r| r["state"] == "live").unwrap_or(false) && available;
                let dragging = self.drag.is_some() || self.stack_drag.is_some();
                let lines = self.scrollback_lines();
                let engine = self.terminal_engine();
                let cols=inner.width.min(9999);let rows=inner.height.min(9999);
                if !dragging&&self.terms.get(view).is_some_and(|t|t.size!=(cols,rows)){if let Some(stream)=self.terms.get(view).and_then(|t|t.stream){self.request_terminal_resize(view,stream,(cols,rows));}else{self.invalidate_inputs(vec![view.into()],"terminal assignment changed",true);self.terminal_sizes.insert(view.into(),stack_input::SizeQualification::Pending{size:(cols,rows),stream:0,request:0,dispatched:false,painted:false});}}
                let t = self.terms.entry(view.to_string()).or_insert_with(|| Term {
                    resource: rid.clone(),
                    stream: None,
                    emu: Emulator::with_engine(engine, cols, rows, lines),
                    size: (cols, rows),
                    attaching: false,
                    attachment: 0,
                    closed: None,
                    retry_at: None, modes: Default::default(),
                });
                // Another resource, or another engine chosen in Settings: start over and reattach (the backend's history
                // repaints it). Never while an attach is in flight: its reply belongs to the current state.
                if t.resource != rid || (t.emu.wanted() != engine && !t.attaching) {
                    if let Some(sid) = t.stream.take() {
                        self.stream_view.remove(&sid);
                        self.peer.notify("stream.close", json!({"stream": sid}));
                    }
                    *t = Term { resource: rid.clone(), stream: None, emu: Emulator::with_engine(engine, cols, rows, lines), size: (cols, rows), attaching: false, attachment: 0, closed: None, retry_at: None, modes: Default::default() };
                }
                if let Some(why) = t.emu.fallback() {
                    // Say once per reason that the chosen engine isn't running (the pane still works on vt100).
                    let note = format!("terminal engine {}: {why}; using {}", t.emu.wanted().name(), t.emu.engine().name());
                    if self.engine_notes.insert(note.clone()) { self.message = note; }
                }
                if !available && (t.stream.is_some() || t.attaching) {
                    if let Some(stream) = t.stream.take() {
                        self.stream_view.remove(&stream);
                        self.peer.notify("stream.close", json!({"stream": stream}));
                    }
                    t.close("resource unavailable".into());
                }
                // While a border is being dragged, programs keep their size; they resize once on release.
                if t.size != (cols, rows) && !dragging {
                    t.size = (cols, rows);
                    t.emu.resize(cols, rows);
                    // Row numbers hold only between resizes (an engine may reflow its history): a selection is
                    // dropped, and a search finds its matches again.
                    self.selections.remove(view);
                    if let Some(m) = self.scroll_mode.as_mut().filter(|m| m.view == view && !m.query.is_empty()) {
                        let scrolled = t.emu.scrolled();
                        m.hits = scrollback::search(&mut t.emu, scrolled, &m.query);
                        m.at = m.at.min(m.hits.len().saturating_sub(1));
                    }
                }
                if self.connected && !dragging && t.can_attach(live, std::time::Instant::now()) {
                    t.begin_attach();
                    self.next_attachment += 1;
                    t.attachment = self.next_attachment;
                    let attachment = t.attachment;
                    let (peer, tx, view, rid) = (self.peer.clone(), self.tx.clone(), view.to_string(), rid.clone());
                    let connection = self.connection;
                    let history = t.emu.scrollback_capacity();
                    tokio::spawn(async move {
                        let result = peer
                            .call("resource.attach", json!({"resource": rid, "cols": cols, "rows": rows, "history": history}))
                            .await
                            .map(|r| r["stream"].as_u64().unwrap_or(0))
                            .map_err(|e| e.to_string());
                        let _ = tx.send(Msg::Attached { connection, attachment, view, resource: rid, size:(cols,rows), result });
                    });
                }
                t.emu.draw(f.buffer_mut(), inner);
                let qualified=match self.terminal_sizes.get_mut(view){Some(stack_input::SizeQualification::Pending{size,dispatched,painted,..})if *size==t.size=>{*painted=true;*dispatched},_=>false};if qualified{self.terminal_sizes.remove(view);}
                if !self.hit.viewports.contains_key(view)&&rect.width>2&&rect.height>2&&rect.intersection(f.buffer_mut().area)==rect{self.hit.terminals_ready.insert(view.into());}
                // The selection and search matches, by row so they stay on their text while output scrolls.
                let scrolled = t.emu.scrolled();
                let top = scrollback::top(&t.emu, scrolled);
                let buf = f.buffer_mut();
                if let Some(sel) = self.selections.get(view) {
                    let visible=inner.intersection(buf.area);
                    for r in visible.y.saturating_sub(inner.y)..visible.bottom().saturating_sub(inner.y) {
                        for c in visible.x.saturating_sub(inner.x)..visible.right().saturating_sub(inner.x) {
                            if sel.contains(scrollback::Pos { row: top + r as usize, col: c }) {
                                if let Some(cell) = buf.cell_mut((inner.x + c, inner.y + r)) { cell.set_style(pal.selected()); }
                            }
                        }
                    }
                }
                if let Some(sm) = self.scroll_mode.as_ref().filter(|m| m.view == view) {
                    for (i, h) in sm.hits.iter().enumerate().filter(|(_, h)| h.row >= top && h.row < top + inner.height as usize) {
                        let style = if i == sm.at { pal.selected() } else { Style::new().add_modifier(Modifier::UNDERLINED | Modifier::BOLD) };
                        for c in h.col..(h.col + h.width).min(inner.width) {
                            if let Some(cell) = buf.cell_mut((inner.x + c, inner.y + (h.row - top) as u16)) { cell.set_style(style); }
                        }
                    }
                }
                if let Some(reason) = &t.closed {
                    let line = Line::from(Span::styled(format!(" stream closed: {reason} "), pal.style(Some("warn"))));
                    f.render_widget(Paragraph::new(line), Rect { height: 1, ..inner });
                }
                if let Some((r, c, shape)) = t.emu.cursor().filter(|_| focused) {
                    if r < inner.height && c < inner.width {
                        self.cursor_style = shape;
                        return Some((inner.x + c, inner.y + r));
                    }
                }
                None
            }
            "panel" => {
                let v = self.effective_panel(view,self.panel_source(view));
                let title = v["title"].as_str().unwrap_or(view).to_string();
                let mut block = Block::bordered().border_style(border);
                // The frame's right end: `title_actions` as small buttons, then `title_right`, a short status (an
                // agent's state) in `title_right_style`. One right-aligned title, so the buttons' cells are known.
                let mut actions: Vec<Value> = v["title_actions"].as_array().into_iter().flatten()
                    .filter(|a| a["text"].as_str().is_some_and(|t| !t.is_empty()) && (a["command"].is_string() || a["menu"].is_array())).cloned().collect();
                if zoomed {
                    actions.retain(|a|a["command"]!="client.zoom");
                    actions.insert(0,json!({"text":"Unzoom","style":"control","command":"client.zoom","args":{"enabled":false}}));
                }
                // Reuse only the content/state projection, never painted geometry or selection.
                // Body wrapping remains width-keyed and all hit/style placement is recomputed below.
                let mut st = self.pstate.remove(view).unwrap_or_default();
                st.spinner_frame = self.spinner.frame;
                let prepared = st.preview_for(&v, panel::SUPPORTED);
                let tiny = prepared.rows.iter().any(|r|panel::kind(&r.item)=="composer"&&r.item["_tui_tiny"]==true);
                let tiny_title = tiny && !unframed && frame_title_visible && rect.width >= 32 + icons::width(v["title_right"].as_str().unwrap_or(""));
                if tiny_title {
                    if !zoomed {actions.insert(0,json!({"text":"Zoom","style":"control","command":"client.zoom","args":{"view":view,"enabled":true}}));}
                    actions.push(json!({"text":"Details","style":"control","command":"client.panel","args":{"action":"size_details"}}));
                }
                let status = &prepared.statuses;
                let reserved = unicode_width::UnicodeWidthStr::width(v["title_right"].as_str().unwrap_or("")) + 10
                    + actions.iter().map(|a|unicode_width::UnicodeWidthStr::width(a["text"].as_str().unwrap_or(""))+3).sum::<usize>();
                if let Some(control)=panel::status_control(&status,(rect.width as usize).saturating_sub(reserved),rect.width<60,icons) {actions.push(control);}
                let right_status = v["title_right"].as_str().unwrap_or("");
                let status_width = icons::width(right_status).saturating_add(u16::from(!right_status.is_empty()));
                let actions = panel::fit_title_actions(&actions, rect.width.saturating_sub(6).saturating_sub(status_width));
                let hint_width: usize = actions.iter().map(|a| unicode_width::UnicodeWidthStr::width(a["text"].as_str().unwrap_or(""))+3).sum::<usize>()
                    + usize::from(status_width) + 14;
                let zoom_hint = zoomed && rect.width as usize > hint_width;
                let mut run = panel::title_controls(&actions, right_status, v["title_right_style"].as_str(), zoom_hint, pal);
                if zoom_hint && u32::from(run.width) + 4 >= u32::from(rect.width) {
                    run = panel::title_controls(&actions, right_status, v["title_right_style"].as_str(), false, pal);
                }
                let title_budget = rect.width.saturating_sub(4).saturating_sub(run.width);
                let mut tiny_title_drawn = false;
                if !run.spans.is_empty() && !unframed && frame_title_visible {
                    let start = rect.right().saturating_sub(run.width.saturating_add(1));
                    if u32::from(rect.width) > u32::from(run.width) + 4 {
                        for (dx, w, a) in run.spots {
                            tiny_title_drawn |= a["args"]["action"] == "size_details";
                            self.hit.title_actions.push((Rect::new(start + dx, rect.y, w, 1), view.to_string(), a));
                        }
                    }
                    block = block.title(Line::from(run.spans).right_aligned());
                }
                if frame_title_visible { block = block.title(format!(" {} ", icons::truncate(&title, usize::from(title_budget)))); }
                if unframed {block=Block::default();}
                let inner = block.inner(rect);
                if let Some((_,_,hit_inner))=self.hit.leaves.iter_mut().find(|(id,_,_)|id==view){*hit_inner=inner;}
                let (block,frame_rect)=clip_frame(block,rect,f.buffer_mut().area,unframed);
                f.render_widget(block, frame_rect);
                let v = if prepared.statuses.is_empty() && v["pages"].as_array().is_none_or(|p| p.len() <= 1) {
                    v
                } else { self.status_projection(view,v) };
                let v = if tiny_title_drawn {Arc::new(panel::title_recovery(&v))}else{v};
                let inline_status = !status.is_empty() && !self.hit.title_actions.iter().any(|(_, key, action)| key == view && action["args"]["action"] == "status");
                if st.painted_inline_status.is_some_and(|was| was != inline_status) { st.forget_selection_identity(); }
                st.painted_inline_status = Some(inline_status);
                let hits = self.render_panel(view, f.buffer_mut(), inner, &v, &mut st, focused, pal, icons);
                if !self.hit.viewports.contains_key(view) {self.highlight_panel(view, &hits, f.buffer_mut());}
                self.pstate.insert(view.to_string(), st);
                self.hit.panels.insert(view.to_string(), hits);
                None
            }
            other => {
                let msg = format!("view {view}: kind `{other}` is not supported by this client");
                f.render_widget(Paragraph::new(msg).block(Block::bordered().border_style(border)), rect);
                None
            }
        }
    }

    fn draw_status(&mut self, f: &mut Frame, area: Rect, pal: &Palette, icons: &Icons) {
        // Keyboard modes turn the bar into an input line, like a multiplexer's prompt.
        let filtering = self.filtering.as_ref().map(|k| self.pstate.get(k).map(|s| if self.filter_detail { s.detail.as_ref().map(|d| d.filter.clone()).unwrap_or_default() } else if s.searching { s.search.clone() } else { s.filter.clone() }).unwrap_or_default());
        let prompt = match &self.overlay {
            _ if filtering.is_some() => Some(("/".to_string(), filtering.clone().unwrap_or_default())),
            Some(Overlay::Prefix { .. }) => Some((self.key_labels(&self.prefix()), self.key_labels(&keys::held_words(self.held)))),
            Some(Overlay::Palette { query, .. }) => Some((":".to_string(), query.clone())),
            Some(Overlay::Input { prompt, multi: Some(_), .. }) => Some((format!("{prompt}:"), "(multi-line, above)".to_string())),
            Some(Overlay::Input { prompt, text, .. }) => Some((format!("{prompt}:"), text.clone())),
            _ => None,
        };
        let open = prompt.is_some();
        let badge = if open { " vqro ▴ " } else { " vqro ▾ " };
        self.hit.badge = Rect { x: area.x, y: area.y, width: badge.chars().count() as u16, height: 1 };
        self.hit.status = area;
        let mut spans = vec![Span::styled(badge, Style::new().bg(if open { pal.prompt } else { pal.accent }).fg(pal.badge_text))];
        if self.snapshot_retries > 0 { spans.push(Span::styled(" core busy ", pal.badge(Some("warn")))); }
        else if self.recovery_only { spans.push(Span::styled(" recovery only ", pal.badge(Some("warn")))); }
        if !self.connected {
            spans.push(Span::styled(" reconnecting ", pal.badge(Some("warn"))));
        }
        if let Some((label, text)) = prompt {
            spans.push(Span::styled(format!(" {label} "), Style::new().fg(pal.prompt).add_modifier(Modifier::BOLD)));
            // Held modifiers after the prefix are a hint, not input: greyed out.
            let text_style = if matches!(self.overlay, Some(Overlay::Prefix { .. })) && self.filtering.is_none() { pal.style(Some("dim")) } else { pal.style(None) };
            spans.push(Span::styled(text, text_style));
            let x = area.x + spans.iter().map(|s| s.content.chars().count() as u16).sum::<u16>();
            f.render_widget(Paragraph::new(Line::from(spans)), area);
            let cursor = (x.min(area.right().saturating_sub(1)), area.y);
            self.frame_cursor = Some(cursor);
            f.set_cursor_position(cursor);
            return;
        }
        if panel::is_context_notice(&self.message) {
            // Recovery badge stays reachable; the refusal itself must precede
            // long backend/contributed segments even in a 50-column window.
            spans.truncate(1);
            if self.ws.safe_mode {spans.push(Span::styled(" SAFE MODE ",pal.badge(Some("warn"))));}
            let used = spans.iter().map(|span| icons::width(&span.content)).fold(0u16, u16::saturating_add);
            let notice = icons::truncate(&format!(" {}", self.message), usize::from(area.width.saturating_sub(used)));
            spans.push(Span::styled(notice, pal.style(Some("warn"))));
            f.render_widget(Paragraph::new(Line::from(spans)),area);
            return;
        }
        // Compact recovery chrome must not erase declared command controls and their hit targets.
        let status_items = self.menu_items("status", &json!({}));
        if status_items.is_empty() && area.width <= 40 && self.connected && !self.ws.safe_mode && !self.owner_unset && !self.recovery_only && self.snapshot_retries==0
            && self.ws.backend_notice.is_none() && self.ws.extensions.values().all(|e|e["status"]!="failed") && self.message.is_empty()
            && self.leaves.get(self.focus).and_then(|v|self.hit.viewports.get(v)).is_none_or(|v|v.safe) {
            spans.truncate(1);
            let hint = format!("{} menu", self.key_labels(&self.prefix()));
            let used = spans.iter().map(|span| icons::width(&span.content)).fold(0u16, u16::saturating_add);
            spans.push(Span::styled(icons::truncate(&hint, usize::from(area.width.saturating_sub(used))), pal.style(Some("muted"))));
            f.render_widget(Paragraph::new(Line::from(spans)),area); return;
        }
        if self.ws.safe_mode {
            spans.push(Span::styled(" SAFE MODE ", pal.badge(Some("warn"))));
        }
        if self.zoomed.is_some() {
            spans.push(Span::styled(" ZOOM ", pal.badge(Some("accent"))));
        }
        let failed = self.ws.extensions.values().filter(|e| e["status"] == "failed").count();
        if failed > 0 {
            let label=format!(" {failed} extension(s) failed · recover ");
            let x=area.x+spans.iter().map(|s|s.content.chars().count() as u16).sum::<u16>();
            let width=(label.chars().count() as u16).min(area.right().saturating_sub(x));
            if width>0 {self.hit.buttons.push((Rect{x,y:area.y,width,height:1},Item::from_entry(&json!({"label":"Recover failed extensions","command":"client.prefix"})),json!({})));}
            spans.push(Span::styled(label, pal.badge(Some("error"))));
        }
        if !self.ws.safe_mode {
            if let Some(notice) = &self.ws.backend_notice {
                spans.push(Span::styled(format!(" {notice} "), pal.style(Some("warn"))));
            }
        }
        if self.owner_unset {
            spans.push(Span::styled(" OWNER UNSET: bootstrap + reconnect ",pal.style(Some("warn"))));
        }
        if self.stack_title.is_none() && self.leaves.get(self.focus).and_then(|v|self.hit.viewports.get(v)).is_some_and(|v|!v.safe) {
            let used = spans.iter().map(|span| icons::width(&span.content)).fold(0u16, u16::saturating_add);
            let hint = icons::truncate(" Input paused — reveal focused child ", usize::from(area.width.saturating_sub(used)));
            spans.push(Span::styled(hint,pal.style(Some("warn"))));
        }
        // Contributed status-bar buttons.
        let mut x = area.x + spans.iter().map(|s| s.content.chars().count() as u16).sum::<u16>();
        let window = self.window.context(&self.ws);
        for item in status_items {
            // A segment may name this window's own state, e.g. the workspace it shows; empty hides it.
            if let Some(field) = &item.label_context {
                let value = window[field.as_str()].as_str().unwrap_or("");
                if value.is_empty() { continue; }
                let label = format!(" {} ", icons.label(&item.icon, value));
                let w = icons::width(&label);
                if x + w > area.right() { break; }
                self.hit.buttons.push((Rect { x, y: area.y, width: w, height: 1 }, item, json!({})));
                x += w;
                spans.push(Span::styled(label, pal.style(Some("muted"))));
                continue;
            }
            // Live segments take their label, icon and style from a view's live content. An empty
            // label hides a live segment (nothing to report), whatever its icon.
            let (text, style) = match item.view.as_deref().and_then(|v| self.ws.live.get(v)) {
                Some(l) => match l["label"].as_str().unwrap_or(&item.label) {
                    "" => continue,
                    t => (icons.label(if l["icon"].is_null() { &item.icon } else { &l["icon"] }, t), pal.style(Some(l["style"].as_str().unwrap_or("info")))),
                },
                None if item.view.is_some() => continue,
                None => (icons.item_label(&item.icon, &item.label, item.icon_after), pal.style(Some("control"))),
            };
            if text.is_empty() {
                continue;
            }
            let label = format!(" {text} ");
            let w = icons::width(&label);
            if x + w > area.right() {
                break;
            }
            self.hit.buttons.push((Rect { x, y: area.y, width: w, height: 1 }, item, json!({})));
            x += w;
            spans.push(Span::styled(label, style));
        }
        if !self.ws.safe_mode && self.ws.backend_notice.is_none() && self.ws.backends_connected.is_empty() {
            spans.push(Span::styled(" No backend connected; prefix ! opens recovery choices.",pal.style(Some("warn"))));
        }
        let used: u16 = spans.iter().map(|s| icons::width(&s.content)).fold(0u16, u16::saturating_add);
        let mut message = format!(" {}", self.message_label());
        if let Some((before, keys, after)) = &self.key_hint {
            // Only the structured startup hint may compact; real messages retain their meaning.
            if before == "click vqro or press " && after == " for the menu"
                && self.message == format!("{before}{keys}{after}")
                && icons::width(&message) > area.width.saturating_sub(used) {
                let gap = if spans.last().is_some_and(|s| s.content.ends_with(' ')) { "" } else { " " };
                message = format!("{gap}{} menu", self.key_labels(keys));
            }
        }
        spans.push(Span::styled(icons::truncate(&message, usize::from(area.width.saturating_sub(used))), pal.style(Some("muted"))));
        f.render_widget(Paragraph::new(Line::from(spans)), area);
    }

    fn draw_toast(&mut self, f: &mut Frame, area: Rect, pal: &Palette) {
        let Some((text, style, until)) = &self.toast else { return };
        if std::time::Instant::now() >= *until {
            self.toast = None;
            return;
        }
        // Notifications own no overlay or input surface. Use this frame's visible pane body,
        // not the window origin (which can be a pane's title row when a tab bar is present).
        if self.overlay.is_some() || self.stack_title.is_some() { return; }
        let Some((_, _, body)) = self.hit.leaves.get(self.focus) else { return };
        let body = body.intersection(area);
        let Some(w) = icons::width(text).checked_add(4) else { return };
        if w > body.width || body.height < 3 { return; }
        let rect = Rect { x: body.right() - w, y: body.y, width: w, height: 3 };
        fn covers_input(hits: &panel::Hits, rect: Rect) -> bool {
            hits.composers.iter().any(|(input, _, _)| {
                let overlap = input.intersection(rect);
                overlap.width > 0 && overlap.height > 0
            }) || hits.detail.as_deref().is_some_and(|detail| covers_input(detail, rect))
        }
        if self.hit.panels.values().any(|hits| covers_input(hits, rect)) { return; }
        let edge = match style.as_deref() {
            Some(s @ ("error" | "warn" | "ok")) => pal.style(Some(s)),
            _ => pal.style(Some("info")),
        };
        cover_panel_spinners(&mut self.hit.panels, rect);
        f.render_widget(Clear, rect);
        let block = Block::bordered().border_type(ratatui::widgets::BorderType::Rounded).border_style(edge);
        let inner = block.inner(rect);
        f.render_widget(block, rect);
        f.render_widget(Paragraph::new(text.as_str()).style(pal.style(None)), inner);
    }

    fn draw_overlay(&mut self, f: &mut Frame, area: Rect, pal: &Palette, icons: &Icons) {
        if self.overlay.is_some() {
            f.buffer_mut().set_style(area, Style::new().add_modifier(Modifier::DIM));
        }
        if let Some(Overlay::Popup { view, width, .. }) = &self.overlay {
            let (view, width) = (view.clone(), *width);
            self.draw_popup(f, area, pal, icons, &view, width);
            return;
        }
        // A menu, prompt or picker opened from a popup is drawn over it: the popup stays visible
        // underneath (it waits in `under` and takes input again when the menu closes).
        if let Some(Overlay::Popup { view, width, .. }) = &self.under {
            let (view, width) = (view.clone(), *width);
            self.draw_popup(f, area, pal, icons, &view, width);
        }
        self.draw_menu_overlay(f, area, pal, icons);
        self.draw_editor(f, area, pal);
    }

    /// A multi-line prompt (feature multiline): a box above the status bar with the draft and the cursor.
    fn draw_editor(&mut self, f: &mut Frame, area: Rect, pal: &Palette) {
        let Some(Overlay::Input { prompt, multi: Some(ed), .. }) = &self.overlay else { return };
        let (lines, (cl, cc)) = ed.lines();
        let w = area.width.saturating_sub(4).clamp(10, 100);
        let rows = (lines.len() as u16).clamp(3, 10);
        let r = Rect { x: area.x + (area.width.saturating_sub(w)) / 2, y: area.bottom().saturating_sub(rows + 3), width: w, height: rows + 2 };
        cover_panel_spinners(&mut self.hit.panels, r);
        f.render_widget(Clear, r);
        let block = Block::bordered().title(format!(" {prompt} ")).title_bottom(if keys::shift_enter_reported() { " Enter send · Shift-Enter new line · Esc close " } else { " Enter send · Alt-Enter new line · Esc close " }).border_style(Style::new().fg(pal.prompt));
        let inner = block.inner(r);
        f.render_widget(block, r);
        let first = cl.saturating_sub(inner.height as usize - 1);
        let buf = f.buffer_mut();
        for (dy, line) in lines.iter().skip(first).take(inner.height as usize).enumerate() {
            buf.set_string(inner.x, inner.y + dy as u16, icons::truncate(line, inner.width as usize), Style::new().fg(pal.text));
        }
        let before: String = lines.get(cl).map(|l| l.chars().take(cc).collect()).unwrap_or_default();
        let x = inner.x + icons::width(&before).min(inner.width.saturating_sub(1));
        let y = inner.y + (cl - first) as u16;
        let under = lines.get(cl).and_then(|l| l.chars().nth(cc)).map(String::from).unwrap_or(" ".into());
        buf.set_string(x, y, under, Style::new().add_modifier(Modifier::REVERSED));
    }

    fn draw_popup(&mut self, f: &mut Frame, area: Rect, pal: &Palette, icons: &Icons, view: &str, width: u16) {
        {
            let view = view.to_string();
            let v = self.panel_value_for("@popup",&view);
            let mut st = self.pstate.remove("@popup").unwrap_or_default();
            let w = width.max(20).min(area.width.saturating_sub(2));
            // Size to the largest page so switching pages doesn't jump.
            let tallest = (0..panel::page_titles(&v).len().max(1))
                .map(|p| panel::height(&v, &panel::State { page: p, filter: st.filter.clone(), open: st.open.clone(), ..Default::default() }, w.saturating_sub(4), icons))
                .max()
                .unwrap_or(1);
            let h = tallest.saturating_add(4).saturating_add(u16::from(!st.filter.is_empty())).min(area.height);
            let rect = Rect { x: area.x + (area.width - w) / 2, y: area.y + (area.height.saturating_sub(h)) / 3, width: w, height: h };
            cover_panel_spinners(&mut self.hit.panels, rect);
            f.render_widget(Clear, rect);
            let title = v["title"].as_str().unwrap_or(&view).to_string();
            let right_status = v["title_right"].as_str().unwrap_or("");
            let status_width = icons::width(right_status).saturating_add(u16::from(!right_status.is_empty()));
            let actions: Vec<Value> = v["title_actions"].as_array().into_iter().flatten()
                .filter(|action| action["text"].as_str().is_some_and(|text| !text.is_empty())
                    && (action["command"].is_string() || action["menu"].is_array())).cloned().collect();
            let actions = panel::fit_title_actions(&actions, w.saturating_sub(6).saturating_sub(status_width));
            let run = panel::title_controls(&actions, right_status, v["title_right_style"].as_str(), false, pal);
            let title_budget = w.saturating_sub(4).saturating_sub(run.width);
            let footer = panel::popup_footer(&v,&st,w);
            let mut block = Block::bordered()
                .border_type(ratatui::widgets::BorderType::Rounded)
                .title(Span::styled(format!(" {} ", icons::truncate(&title, usize::from(title_budget))), pal.style(Some("heading")).add_modifier(Modifier::BOLD)))
                .title_bottom(Line::from(Span::styled(icons::truncate(footer, usize::from(w.saturating_sub(2))), pal.style(Some("dim")))).right_aligned())
                .border_style(pal.border(true));
            if !run.spans.is_empty() {
                let start = rect.right().saturating_sub(run.width.saturating_add(1));
                if u32::from(w) > u32::from(run.width) + 4 {
                    for (dx, width, action) in run.spots {
                        self.hit.title_actions.push((Rect::new(start + dx, rect.y, width, 1), "@popup".into(), action));
                    }
                }
                block = block.title(Line::from(run.spans).right_aligned());
            }
            let inner = block.inner(rect);
            f.render_widget(block, rect);
            let body = Rect { x: inner.x + 1, y: inner.y + 1, width: inner.width.saturating_sub(2), height: inner.height.saturating_sub(1) };
            st.spinner_frame = self.spinner.frame;
            let hits = self.render_panel("@popup", f.buffer_mut(), body, &v, &mut st, true, pal, icons);
            self.highlight_panel("@popup", &hits, f.buffer_mut());
            self.pstate.insert("@popup".into(), st);
            self.hit.panels.insert("@popup".into(), hits);
            self.hit.overlay = Some((rect, Rect::default(), 0));
        }
    }

    /// Menus, prompts, pickers, the prefix menu and the palette (everything but popups).
    fn draw_menu_overlay(&mut self, f: &mut Frame, area: Rect, pal: &Palette, icons: &Icons) {
        // `all`: every row of a filtered list, so its size doesn't jump while typing.
        self.hit.overlay_lines.clear();
        self.hit.overlay_hint = None;
        self.hit.overlay_option_hints.clear();
        self.picker_blocked = false;
        let focused_picker = matches!(&self.overlay, Some(Overlay::Menu { items, .. }) if items.iter().any(|item| item.option_picker));
        let mut breaks: Vec<usize> = Vec::new();
        let (title, items, sel, query, all) = match &self.overlay {
            Some(Overlay::Popup { .. }) => return,
            None => {
                self.hit.overlay = None;
                return;
            }
            Some(Overlay::Prefix { sel }) => {
                // Recovery actions that lost their key show `·`: click or Enter runs them.
                let rows = self.prefix_items();
                let w = rows.iter().filter_map(|r| r.key.as_ref()).map(|k| k.chars().count()).max().unwrap_or(1).max(2);
                let items: Vec<String> = rows.into_iter().map(|r| format!(" {:>w$}  {}", r.key.unwrap_or_else(|| "·".into()), r.label)).collect();
                (" vqro (press a key or click) ".to_string(), items.clone(), *sel, None::<String>, items)
            }
            Some(Overlay::Palette { query, sel }) => {
                let items: Vec<String> = self.palette_items().into_iter().map(|n| format!("{n}  {}", self.ws.commands[&n]["title"].as_str().unwrap_or(""))).collect();
                let input = query.split_once(' ').and_then(|(name, _)| self.ws.commands.get(name))
                    .and_then(|c| c["input"].as_str()).filter(|s| !s.trim().is_empty());
                let title = input.map(|hint| format!(" commands · {hint} ")).unwrap_or_else(|| " commands (type to filter) ".into());
                (title, items.clone(), *sel, None, items)
            }
            Some(Overlay::Pick { sel, query, .. }) => {
                let rows = self.pick_lines();
                let keep = filter_rows(&rows, query);
                let (title, query) = pick_title(" pick a terminal ", keep.len(), rows.len(), query);
                (title, keep.into_iter().map(|i| rows[i].clone()).collect(), *sel, query, rows)
            }
            Some(Overlay::Menu { items, sel, query, mouse, .. }) => {
                // Filter on the labels; draw menu_lines (icons, padding).
                let rows = menu_lines(items, icons);
                let labels: Vec<String> = items.iter().map(|i| i.label.clone()).collect();
                let keep = filter_rows(&labels, query);
                let (title, line) = pick_title(" ", keep.len(), labels.len(), query);
                // A right-click menu shows no filter line until something is typed.
                let (title, line) = if *mouse && query.is_empty() { (" ".to_string(), None) } else { (title, line) };
                if query.is_empty() { breaks = group_breaks(items); }
                (title, keep.into_iter().filter_map(|i| rows.get(i).cloned()).collect(), *sel, line, rows)
            }
            Some(Overlay::Input { .. }) => {
                // Typed in the status bar; clicking anywhere else cancels.
                self.hit.overlay = Some((self.hit.status, Rect::default(), 0));
                return;
            }
        };
        let items: Vec<String> = items;
        let heading = match &self.overlay {
            Some(Overlay::Menu { title, description, .. }) => (title.as_deref(), description.as_deref()),
            _ => (None,None),
        };
        let (all_hints, kept_hints): (Vec<Option<String>>, Vec<Option<String>>) = match &self.overlay {
            Some(Overlay::Menu { items, .. }) => {
                let all: Vec<_> = items.iter().map(|item| item.hint.clone()).collect();
                let kept = self.pick_matches().into_iter().map(|index| all[index].clone()).collect();
                (all, kept)
            }
            _ => (Vec::new(), Vec::new()),
        };
        let has_hints = all_hints.iter().any(Option::is_some);
        let shown = has_hints && !focused_picker && self.picker_hints.shown;
        let narrow = area.width <= 40;
        let mut wanted = all.iter().map(|i| icons::width(i)).max().unwrap_or(10).max(icons::width(&title))
            .max(heading.0.map(icons::width).unwrap_or(0)).saturating_add(4);
        if shown || focused_picker {
            wanted = wanted.max(all.iter().zip(&all_hints).map(|(label,hint)| hints::wanted(label,hint.as_deref(),if focused_picker { false } else { narrow }))
                .max().unwrap_or(0).saturating_add(4));
        }
        if has_hints { wanted = wanted.max(7); }
        let w = if matches!(self.overlay,Some(Overlay::Menu{..})) {wanted.min(area.width.saturating_sub(2))} else {area.width.saturating_sub(2).min(64)};
        let hinted_rows: Vec<Vec<Line<'static>>> = if shown { items.iter().zip(&kept_hints)
            .map(|(label,hint)| hints::lines(label,hint.as_deref(),w.saturating_sub(2),narrow,pal)).collect() } else { Vec::new() };
        let total_rows = if shown { all.iter().zip(&all_hints)
            .map(|(label,hint)| hints::lines(label,hint.as_deref(),w.saturating_sub(2),narrow,pal).len()).sum() } else { all.len().max(items.len()) };
        let mut heading_lines=Vec::new();
        for (value,role) in [(heading.0,"heading"),(heading.1,"dim")] {
            if let Some(value)=value {for line in panel::wrap_text(value,w.saturating_sub(4)) {heading_lines.push(Line::styled(line,pal.style(Some(role))));}}
        }
        // Resolve the logical input owner from this frame, including Stack/detail moves and resize.
        let mut area=area;
        let anchor=match &self.overlay { Some(Overlay::Menu {items,..}) => items.iter().find_map(|item|item.option_anchor.clone()), _=>None };
        if let Some(anchor)=anchor {
            let wanted=(total_rows.saturating_add(heading_lines.len()).saturating_add(2+usize::from(query.is_some()))).min(u16::MAX as usize) as u16;
            if let Some(viewport)=self.picker_surface(&anchor).and_then(|owner|picker::viewport(area,owner,wanted,2)) {area=viewport;}
            else {
                self.picker_blocked=true;
                self.hit.overlay=Some((area,Rect::default(),0));
                f.render_widget(Paragraph::new("Choices need more room · Esc close").style(pal.style(Some("warn"))),Rect {height:area.height.min(1),..area});
                return;
            }
        }
        // Leave room for at least one choice. A bounded viewport clips long context with an explicit ellipsis.
        let max_heading=area.height.saturating_sub(4+query.is_some() as u16) as usize;
        if heading_lines.len()>max_heading {heading_lines.truncate(max_heading);if let Some(last)=heading_lines.last_mut(){*last=Line::styled("…",pal.style(Some("dim")));}}
        let heading_h=heading_lines.len() as u16;
        let h = (total_rows as u16 + 2 + query.is_some() as u16 + heading_h).min(area.height).max(3);
        // Group rules only when the whole menu fits, including expanded display-only hints.
        if (items.len() + breaks.len()) as u16 + 2 > area.height
            || shown && (hinted_rows.iter().map(Vec::len).sum::<usize>() + breaks.len()) as u16 + 2 + heading_h + query.is_some() as u16 > area.height { breaks.clear(); }
        let h = (h + breaks.len() as u16).min(area.height);
        let rect = if matches!(self.overlay, Some(Overlay::Prefix { .. }) | Some(Overlay::Palette { .. })) {
            // Anchored above the prompt line it belongs to.
            let w = if matches!(self.overlay, Some(Overlay::Prefix { .. })) { w.min(44) } else { w };
            Rect { x: area.x, y: area.bottom().saturating_sub(h), width: w, height: h }
        } else if let Some(Overlay::Menu { at, .. }) = &self.overlay {
            // At the pointer, kept on screen.
            let x = at.x.max(area.x+1).min(area.right().saturating_sub(w+1));
            let y = at.y.max(area.y).min(area.bottom().saturating_sub(h));
            Rect { x, y, width: w, height: h }
        } else {
            Rect { x: area.x + (area.width - w) / 2, y: area.y + (area.height - h) / 3, width: w, height: h }
        };
        cover_panel_spinners(&mut self.hit.panels, rect);
        f.render_widget(Clear, rect);
        let mut block = Block::bordered().title(title).border_style(pal.border(true));
        if !focused_picker { block = block.title_bottom(Line::from(" Esc close ").right_aligned()); }
        if has_hints && !focused_picker && rect.width >= 5 {
            let style = pal.style(Some(if self.picker_hints.focused { "accent" } else { "dim" }));
            block = block.title(Line::from(Span::styled(" ? ", style)).right_aligned());
            self.hit.overlay_hint = Some(Rect::new(rect.right().saturating_sub(4),rect.y,3,1));
        }
        let inner = block.inner(rect);
        f.render_widget(block, rect);
        if heading_h>0 {f.render_widget(Paragraph::new(heading_lines),Rect{x:inner.x+1,width:inner.width.saturating_sub(2),height:heading_h,..inner});}
        // menu_lines already supplies the one-column text inset; do not take it twice from choices.
        let inner=Rect{y:inner.y+heading_h,height:inner.height.saturating_sub(heading_h),..inner};
        let list_area = match query {
            Some(q) => {
                f.render_widget(Paragraph::new(format!("> {q}")).style(pal.style(None)), Rect { height: 1, ..inner });
                Rect { y: inner.y + 1, height: inner.height.saturating_sub(1), ..inner }
            }
            None => inner,
        };
        if focused_picker {
            let choices = items.iter().enumerate().map(|(index, label)|
                hints::option_line(label, kept_hints.get(index).and_then(Option::as_deref), index == sel, list_area.width, pal)).collect::<Vec<_>>();
            let mut state = ListState::default();
            state.select(Some(sel));
            let list = List::new(choices.iter().map(|(line, _)| ListItem::new(line.clone())).collect::<Vec<_>>())
                .style(pal.style(None)).highlight_style(pal.selected());
            f.render_stateful_widget(list, list_area, &mut state);
            for (index, (_, hint)) in choices.iter().enumerate().skip(state.offset()).take(list_area.height as usize) {
                let y = list_area.y + (index - state.offset()) as u16;
                self.hit.overlay_lines.push(Some(index));
                if let Some((offset, width)) = hint {
                    let rect = Rect::new(list_area.x + *offset, y, *width, 1);
                    if index == sel { f.buffer_mut().set_style(rect, pal.style(Some("dim"))); }
                    self.hit.overlay_option_hints.push((rect, index));
                }
            }
            self.hit.overlay = Some((rect, list_area, state.offset()));
            return;
        }
        if shown {
            let selected = if self.picker_hints.focused { pal.style(None) } else { pal.selected() };
            if !breaks.is_empty() {
                let mut lines = Vec::new();
                for (index, rows) in hinted_rows.into_iter().enumerate() {
                    if breaks.contains(&index) {
                        lines.push(Line::styled("─".repeat(list_area.width as usize),pal.border(false)));
                        self.hit.overlay_lines.push(None);
                    }
                    for (part, mut line) in rows.into_iter().enumerate() {
                        let padding=(list_area.width as usize).saturating_sub(line.width());
                        line.spans.push(Span::raw(" ".repeat(padding)));
                        lines.push(line.style(if index==sel { selected } else { pal.style(None) }));
                        self.hit.overlay_lines.push((part==0).then_some(index));
                    }
                }
                f.render_widget(Paragraph::new(lines),list_area);
                self.hit.overlay=Some((rect,list_area,0));
            } else {
                let mut state=ListState::default();state.select(Some(sel));
                let list=List::new(hinted_rows.iter().cloned().map(ListItem::new).collect::<Vec<_>>())
                    .style(pal.style(None)).highlight_style(selected);
                f.render_stateful_widget(list,list_area,&mut state);
                for (index, rows) in hinted_rows.iter().enumerate().skip(state.offset()) {
                    for part in 0..rows.len() {
                        if self.hit.overlay_lines.len() >= list_area.height as usize { break; }
                        self.hit.overlay_lines.push((part==0).then_some(index));
                    }
                    if self.hit.overlay_lines.len() >= list_area.height as usize { break; }
                }
                self.hit.overlay=Some((rect,list_area,state.offset()));
            }
            return;
        }
        if !breaks.is_empty() {
            // Items and rules as lines; the selected item highlighted by hand (no scrolling: it all fits).
            let rule = "─".repeat(list_area.width as usize);
            let mut lines = Vec::new();
            self.hit.overlay_lines.clear();
            for (i, text) in items.into_iter().enumerate() {
                if breaks.contains(&i) { lines.push(Line::styled(rule.clone(), pal.border(false))); self.hit.overlay_lines.push(None); }
                let style = if i == sel { pal.selected() } else { pal.style(None) };
                let text=icons::truncate(&text,list_area.width as usize);
                lines.push(Line::styled(format!("{text:<width$}", width = list_area.width as usize), style));
                self.hit.overlay_lines.push(Some(i));
            }
            f.render_widget(Paragraph::new(lines), list_area);
            self.hit.overlay = Some((rect, list_area, 0));
            return;
        }
        self.hit.overlay_lines.clear();
        let mut state = ListState::default();
        state.select(Some(sel));
        let picking = matches!(self.overlay, Some(Overlay::Pick { .. }));
        let list = List::new(items.into_iter().map(|text| {
            let style = pal.style(if picking && text.contains("  unknown command  ") { Some("dim") } else { None });
            ListItem::new(icons::truncate(&text,list_area.width as usize)).style(style)
        }).collect::<Vec<_>>()).style(pal.style(None)).highlight_style(pal.selected());
        f.render_stateful_widget(list, list_area, &mut state);
        self.hit.overlay = Some((rect, list_area, state.offset()));
    }
}

/// A clipped ordinary subtree frame keeps its logical edges; clipping never invents a new top/bottom.
fn clip_frame(block:Block<'_>,logical:Rect,clip:Rect,unframed:bool)->(Block<'_>,Rect) {
    let visible=logical.intersection(clip);
    if unframed{return (block,visible);}
    let mut borders=Borders::NONE;
    if visible.x==logical.x{borders|=Borders::LEFT;}
    if visible.right()==logical.right(){borders|=Borders::RIGHT;}
    if visible.y==logical.y{borders|=Borders::TOP;}
    if visible.bottom()==logical.bottom(){borders|=Borders::BOTTOM;}
    (block.borders(borders),visible)
}

/// The pane next to `from` in a direction: among panes on that side that overlap it across the
/// direction, the nearest, then the best aligned.
fn neighbour(rects: &[Rect], from: usize, dir: &str) -> Option<usize> {
    let a = *rects.get(from)?;
    let span = |lo: u16, hi: u16, blo: u16, bhi: u16| blo < hi && bhi > lo;
    let mid = |lo: u16, len: u16| 2 * lo as i32 + len as i32;
    rects
        .iter()
        .enumerate()
        .filter(|(i, _)| *i != from)
        .filter_map(|(i, b)| {
            let (gap, offset) = match dir {
                "left" if b.right() <= a.x && span(a.y, a.bottom(), b.y, b.bottom()) => (a.x - b.right(), mid(a.y, a.height) - mid(b.y, b.height)),
                "right" if b.x >= a.right() && span(a.y, a.bottom(), b.y, b.bottom()) => (b.x - a.right(), mid(a.y, a.height) - mid(b.y, b.height)),
                "up" if b.bottom() <= a.y && span(a.x, a.right(), b.x, b.right()) => (a.y - b.bottom(), mid(a.x, a.width) - mid(b.x, b.width)),
                "down" if b.y >= a.bottom() && span(a.x, a.right(), b.x, b.right()) => (b.y - a.bottom(), mid(a.x, a.width) - mid(b.x, b.width)),
                _ => return None,
            };
            Some(((gap, offset.abs()), i))
        })
        .min()
        .map(|(_, i)| i)
}

/// Keys a pane's own declarations add, on the focused pane: `[`/`]` its pages (`own_pages`: a detail pane; the list's
/// pages keep their handling in `panel_key`), `f` its first facet, `s` its sort. Returns whether the key was used; a
/// pane without pages, facets or sorts leaves these keys alone.
fn pane_key(v: &Value, st: &mut panel::State, k: &KeyEvent, own_pages: bool) -> bool {
    if st.editing.is_some() { return false; }  // a composer being typed into takes every key
    let pages = panel::page_titles(v).len();
    match k.code {
        KeyCode::Char('[') | KeyCode::Char(']') if own_pages && pages > 0 => {
            st.page = if k.code == KeyCode::Char(']') { (st.page + 1) % pages } else { (st.page + pages - 1) % pages };
            st.sel = 0; st.top = 0;
            st.clear_navigation_anchors();
            true
        }
        KeyCode::Char('f') if k.modifiers.is_empty() && panel::declared(v, st, "facets").is_some_and(|f| !f.is_empty()) => { panel::cycle_facet(v, st, panel::SUPPORTED); true }
        KeyCode::Char('s') if k.modifiers.is_empty() && panel::declared(v, st, "sorts").is_some_and(|f| !f.is_empty()) => { panel::cycle_sort(v, st); true }
        _ => false,
    }
}

fn with_arg(args: &Value, key: &str, v: Value) -> Value {
    let mut a = if args.is_object() { args.clone() } else { json!({}) };
    a[key] = v;
    a
}

fn on_divider(d: &Divider, p: Position) -> bool {
    let (a, b) = (d.children[d.index], d.children[d.index + 1]);
    if d.side_by_side {
        p.y >= d.parent.y && p.y < d.parent.bottom() && (p.x + 1 == a.right() || p.x == b.x)
    } else {
        p.x >= d.parent.x && p.x < d.parent.right() && (p.y + 1 == a.bottom() || p.y == b.y)
    }
}

/// The node at a path of child indices (split children or tab nodes).
fn node_at_mut<'a>(root: &'a mut Value, path: &[usize]) -> Option<&'a mut Value> {
    let mut n = root;
    for &i in path {
        n = if n.get("children").is_some() {
            n.get_mut("children")?.get_mut(i)?
        } else if n.get("tabs").is_some() {
            n.get_mut("tabs")?.get_mut(i)?.get_mut("node")?
        } else {
            return None;
        };
    }
    Some(n)
}

/// Lay out a layout node: tabs, splits and view leaves, recording hit areas.
#[allow(clippy::too_many_arguments)]
/// Every view a layout node shows or holds (all tabs, all panes), depth-first.
fn views_of(node: &Value) -> Vec<String> {
    let mut out: Vec<String> = node["view"].as_str().map(String::from).into_iter().collect();
    for c in node["children"].as_array().into_iter().flatten() {
        out.extend(views_of(c));
    }
    for t in node["tabs"].as_array().into_iter().flatten() {
        out.extend(views_of(&t["node"]));
    }
    out
}

fn walk(node: &Value, area: Rect, path: &mut Vec<usize>, overrides: &HashMap<Vec<usize>, Vec<u16>>, tabbar: &[Item], tabstyle: &crate::ui_model::tabbar::Style, hit: &mut Hit, buf: &mut Buffer, pal: &Palette, icons: &Icons) {
    if area.width == 0 || area.height == 0 {
        return;
    }
    if let Some(v) = node["view"].as_str() {
        let inner = Block::bordered().inner(area);
        hit.leaves.push((v.to_string(), area, inner));
        hit.leaf_paths.push(path.clone());
    } else if let Some(children) = node["children"].as_array() {
        let side_by_side = node["split"] != "v";
        let sizes = node["sizes"].as_array().filter(|s| s.len() == children.len()).cloned().unwrap_or_else(|| vec![json!(1); children.len()]);
        let constraints: Vec<Constraint> = if let Some(o) = overrides.get(path.as_slice()).filter(|o| o.len() == children.len()) {
            o.iter().map(|n| Constraint::Length(*n)).collect()
        } else if sizes.iter().any(|s| crate::ui_model::split::cells(s).is_some()) {
            crate::ui_model::split::lengths(&sizes, if side_by_side { area.width } else { area.height })
                .into_iter().map(Constraint::Length).collect()
        } else {
            sizes.iter().map(|s| Constraint::Fill(s.as_u64().unwrap_or(1).clamp(1, 10_000) as u16)).collect()
        };
        let rects = if side_by_side { Layout::horizontal(constraints).split(area) } else { Layout::vertical(constraints).split(area) };
        for i in 0..children.len().saturating_sub(1) {
            hit.dividers.push(Divider { path: path.clone(), index: i, side_by_side, parent: area, children: rects.to_vec() });
        }
        for (i, (c, r)) in children.iter().zip(rects.iter()).enumerate() {
            path.push(i);
            walk(c, *r, path, overrides, tabbar, tabstyle, hit, buf, pal, icons);
            path.pop();
        }
    } else if let Some(tabs) = node["tabs"].as_array() {
        let active = (node["active"].as_u64().unwrap_or(0) as usize).min(tabs.len().saturating_sub(1));
        let [bar, body] = Layout::vertical([Constraint::Length(1), Constraint::Fill(1)]).areas(area);
        let mut spans = Vec::new();
        let mut x = bar.x;
        // Measure complete labels (including marks), then draw only the shared model's active-containing window.
        let labels: Vec<_> = tabs.iter().enumerate().map(|(i, t)| {
            let label = tabstyle.label(i, t["title"].as_str().unwrap_or("tab"));
            let mark = t["mark"].as_str().map(|m| {
                let (text, style) = match m { "blocked" => ("⚠", "warn"), "error" => ("✗", "error"), "done" => ("✓", "ok"), _ => ("•", "accent") };
                (icons.resolve(&json!({"name": m, "text": text})).unwrap_or(text).to_string(), style)
            });
            let w = (icons::width(&label) as usize).saturating_add(mark.as_ref().map(|(g, _)| icons::width(g) as usize + 1).unwrap_or(0));
            (label, mark, w)
        }).collect();
        let widths: Vec<_> = labels.iter().map(|(_, _, w)| *w).collect();
        let strip = crate::ui_model::tabbar::layout(&widths, active, if bar.height == 0 { 0 } else { bar.width as usize }, tabstyle.gap());
        for chip in strip {
            let left = bar.x.saturating_add(chip.x as u16);
            spans.push(Span::raw(" ".repeat(left.saturating_sub(x) as usize)));
            let rect = Rect::new(left, bar.y, chip.width as u16, 1);
            x = rect.right();
            let Some(i) = chip.index else {
                spans.push(Span::styled(format!("+{}", chip.hidden), pal.style(Some("control"))));
                hit.tab_overflows.push((path.clone(), rect));
                continue;
            };
            hit.tabs.push((path.clone(), i, rect));
            let (label, mark, natural) = &labels[i];
            let t = &tabs[i];
            // A tab whose programs ended (`state` hint from the tabs extension) is drawn dim, its title unchanged.
            let ended = crate::ui_model::tabbar::tab_state(t).is_some() || t["title"] == "unknown command";
            let style = match (i == active, tabstyle.chips) {
                (true, _) if ended => Style::new().bg(pal.tab_active).fg(pal.tab_active_text).add_modifier(Modifier::DIM),
                (true, _) => Style::new().bg(pal.tab_active).fg(pal.tab_active_text).add_modifier(Modifier::BOLD),
                (false, true) => Style::new().bg(pal.surface).fg(if ended { pal.dim } else { pal.muted }),
                (false, false) => pal.style(Some(if ended { "dim" } else { "muted" })),
            };
            if chip.width < *natural {
                let text = match mark {
                    Some((glyph, _)) => label.trim_end_matches(' ').to_string() + " " + glyph + " ",
                    None => label.clone(),
                };
                let clipped = icons::truncate(&text, chip.width);
                let padding = chip.width.saturating_sub(icons::width(&clipped) as usize);
                spans.push(Span::styled(clipped + &" ".repeat(padding), style));
                continue;
            }
            match mark {
                Some((glyph, name)) => {
                    spans.push(Span::styled(label.trim_end_matches(' ').to_string() + " ", style));
                    let fg = pal.style(Some(*name)).fg.unwrap_or(pal.muted);
                    spans.push(Span::styled(glyph.clone(), style.fg(fg)));
                    spans.push(Span::styled(" ", style));
                }
                None => spans.push(Span::styled(label.clone(), style)),
            }
        }
        if tabstyle.chips && !tabbar.is_empty() {
            spans.push(Span::raw(" "));
            x = x.saturating_add(1);
        }
        // Contributed tab-bar buttons (e.g. `+` from the tabs extension), on the first tab bar.
        if !hit.buttons.iter().any(|(_, _, c)| c.get("tab_path").is_some()) {
            for item in tabbar {
                let label = format!(" {} ", icons.item_label(&item.icon, &item.label, item.icon_after));
                let w = icons::width(&label);
                if w > bar.right().saturating_sub(x) || bar.height == 0 {
                    break;
                }
                hit.buttons.push((Rect { x, y: bar.y, width: w, height: 1 }, item.clone(), json!({"tab_path": path.clone()})));
                x += w;
                spans.push(Span::styled(label, pal.style(Some("control"))));
            }
        }
        // The whole row gets the tab-bar band, not just the labels.
        ratatui::widgets::Widget::render(Paragraph::new(Line::from(spans)).style(Style::new().bg(pal.tab_bar)), bar, buf);
        if let Some(t) = tabs.get(active) {
            path.push(active);
            walk(&t["node"], body, path, overrides, tabbar, tabstyle, hit, buf, pal, icons);
            path.pop();
        }
    }
}

/// A menu's lines. When any item has an icon, every label starts after one shared icon column.
/// Pick-one lists (menus, option drop-downs, the resource picker) with more rows than this can be
/// filtered by typing. Shorter ones keep plain arrows/Enter, so typing never hides a short menu.
const SEARCHABLE: usize = 10;

/// Indices of `rows` containing `query` (case-insensitive); all rows for an empty query.
fn filter_rows(rows: &[String], query: &str) -> Vec<usize> {
    let query = query.to_lowercase();
    rows.iter().enumerate().filter(|(_, row)| query.is_empty() || row.to_lowercase().contains(&query)).map(|(i, _)| i).collect()
}

/// Title and query line of a pick-one list: long lists say "n of m" and show what was typed.
fn pick_title(title: &str, kept: usize, total: usize, query: &str) -> (String, Option<String>) {
    if total <= SEARCHABLE {
        return (title.to_string(), None);
    }
    let hint = if query.is_empty() { "type to filter" } else { "Esc clears" };
    let name = title.trim();
    let name = if name.is_empty() { String::new() } else { format!("{name} · ") };
    (format!(" {name}{kept} of {total} · {hint} "), Some(query.to_string()))
}

/// Indices of the items a group rule goes above: where an item's `group` differs from the one before it.
fn group_breaks(items: &[Item]) -> Vec<usize> {
    (1..items.len()).filter(|&i| items[i].group != items[i - 1].group).collect()
}

fn menu_lines(items: &[Item], icons: &Icons) -> Vec<String> {
    let glyphs: Vec<Option<&str>> = items.iter().map(|i| icons.resolve(&i.icon)).collect();
    let column = glyphs.iter().flatten().map(|g| icons.cell(g).1).max();
    items
        .iter()
        .zip(glyphs)
        .map(|(i, g)| match (column, g) {
            (None, _) => format!(" {}", i.label),
            (Some(c), g) => {
                let (cell, cells) = g.map(|g| icons.cell(g)).unwrap_or_default();
                format!(" {cell}{} {}", " ".repeat((c - cells) as usize), i.label)
            }
        })
        .collect()
}

/// A terminal's name: one the user gave, else the title its program set (OSC 0/2, as the backend reports it), else
/// its command.
fn resource_name(r: &Value) -> Option<String> {
    Some(r["name"].as_str().or_else(|| r["title"].as_str().filter(|t| !t.trim().is_empty())).unwrap_or_else(|| crate::ui_model::tabbar::command_label(r)).to_string())
}

#[cfg(test)]
fn new_parser(cols: u16, rows: u16) -> Emulator {
    Emulator::new(cols, rows, DEFAULT_SCROLLBACK)
}

/// Scrollback lines per terminal pane (`doc/settings/tui.scrollback_lines`): each line costs 32 bytes per column,
/// about 6 MB per 1000 lines in a 200-column pane, so the setting is bounded.
const DEFAULT_SCROLLBACK: usize = 2000;
const SCROLLBACK_RANGE: std::ops::RangeInclusive<usize> = 100..=20_000;

/// How long a popup waits for its view's entries event (see `App::open_popup`).
const POPUP_WAIT: std::time::Duration = std::time::Duration::from_secs(2);

/// Where a terminal view's scroll mode is: reading its history with keys, and searching it.
struct ScrollMode {
    view: String,
    query: String,
    /// The search line is being typed.
    typing: bool,
    hits: Vec<scrollback::Hit>,
    at: usize,
}

fn cursor_shape(s: CursorShape) -> crossterm::cursor::SetCursorStyle {
    use crossterm::cursor::SetCursorStyle as C;
    match s {
        CursorShape::Default => C::DefaultUserShape,
        CursorShape::BlinkBlock => C::BlinkingBlock,
        CursorShape::SteadyBlock => C::SteadyBlock,
        CursorShape::BlinkUnderline => C::BlinkingUnderScore,
        CursorShape::SteadyUnderline => C::SteadyUnderScore,
        CursorShape::BlinkBar => C::BlinkingBar,
        CursorShape::SteadyBar => C::SteadyBar,
    }
}

/// The bytes that pass a program's effect on to the outer terminal.
fn effect_bytes(e: &Effect) -> Vec<u8> {
    // Whatever the engine, nothing that could end the sequence and start another reaches the outer terminal: a
    // notification is well-formed UTF-8 without C0, DEL or C1, a clipboard write is a selection name and base64
    // (ghostty-audit P1-1 and its P3 follow-up, defence in depth).
    match e {
        Effect::Clipboard(ty, data) if !emulator::clipboard_safe(ty, data) => Vec::new(),
        Effect::Notify(body) if !emulator::outer_safe(body) => Vec::new(),
        Effect::Clipboard(ty, data) => [b"\x1b]52;".as_slice(), ty, b";", data, b"\x07"].concat(),
        Effect::Bell => b"\x07".to_vec(),
        Effect::Notify(body) => [b"\x1b]".as_slice(), body, b"\x07"].concat(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ui_model::workspace::{builtin_bindings, resolve, BUILTIN};

    #[tokio::test]
    async fn review_history_detail_composer_binding_must_win() {
        let (mut app, _) = app();
        app.load(&json!({"epoch":"e","seq":1,"entries":{
            "view/p":{"value":{"kind":"panel","list_detail":true,"items":[{"id":"owner","text":"Owner","detail_panel":{"items":[{"type":"composer","id":"c","prefill":"draft"}]}}]}},
            "binding/review.up":{"value":{"key":"Up","scope":"composer","command":"client.palette"}}
        }}));
        app.leaves=vec!["p".into()];
        app.pstate.entry("p".into()).or_default().detail_focus=true;
        app.composer_command(&json!({"panel":"p","action":"focus"}), &json!({}));
        let c=app.pstate.get_mut("p").unwrap().detail.as_deref_mut().unwrap().composers.get_mut("c").unwrap();
        c.record_submission("old");c.editor.cursor=0;
        app.on_event(Event::Key(KeyEvent::new(KeyCode::Up,KeyModifiers::NONE)));
        assert_eq!(app.pstate["p"].detail.as_deref().unwrap().composers["c"].editor.string(),"draft","composer-scoped Up must take precedence in detail");
        assert!(matches!(app.overlay,Some(Overlay::Palette{..})),"the scoped command must actually run");
    }

    pub(super) fn app() -> (App, mpsc::UnboundedReceiver<Msg>) {
        let (peer, _) = Peer::spawn(tokio::io::empty(), tokio::io::sink());
        let (tx, rx) = mpsc::unbounded_channel();
        (App::new(peer, tx), rx)
    }

    #[tokio::test]
    async fn spinner_and_input_batches_make_reciprocal_progress_when_always_due() {
        let (peer, mut incoming) = Peer::spawn(tokio::io::empty(), tokio::io::sink());
        let (tx, mut messages) = mpsc::unbounded_channel();
        let mut app = App::new(peer, tx);
        app.spinner.deadline = Some(std::time::Instant::now() - std::time::Duration::from_millis(1));
        let (tx, mut keys) = mpsc::unbounded_channel();
        for _ in 0..100 { tx.send(Event::Mouse(MouseEvent { kind: MouseEventKind::ScrollUp,
            column: 10, row: 4, modifiers: KeyModifiers::NONE })).unwrap(); }
        let mut reconnecting = None;
        for batch in 0..100 {
            app.spinner.deadline = Some(std::time::Instant::now() - std::time::Duration::from_millis(1));
            let input = next_input(&app, &mut incoming, &mut messages, &mut keys, &mut reconnecting,
                Some(std::time::Instant::now())).await.unwrap();
            assert!(matches!(input, UiInput::Key(_)), "due animation cannot preempt queued input");
            assert_eq!(keys.len(), 99 - batch);
            let dispatch = std::time::Instant::now();
            assert!(app.spinner.tick(dispatch), "the batch also dispatches a due local tick");
            assert!(!app.spinner.tick(dispatch), "one tick at most per batch");
        }
    }

    #[test]
    fn wheel_batches_preserve_deltas_release_order_and_bound_work() {
        let wheel = Event::Mouse(MouseEvent { kind: MouseEventKind::ScrollUp, column: 10, row: 4, modifiers: KeyModifiers::NONE });
        let release = Event::Mouse(MouseEvent { kind: MouseEventKind::Up(MouseButton::Left), column: 10, row: 4, modifiers: KeyModifiers::NONE });
        let (tx, mut keys) = mpsc::unbounded_channel();
        for _ in 0..4 { tx.send(wheel.clone()).unwrap(); }
        tx.send(release.clone()).unwrap();
        tx.send(wheel.clone()).unwrap();
        let mut pending = None;
        let batch = wheel_batch(wheel.clone(), &mut keys, &mut pending);
        assert_eq!(batch, vec![wheel.clone(); 5]);
        assert_eq!(pending.take(), Some(release.clone()));
        assert_eq!(keys.try_recv().unwrap(), wheel);
        for _ in 0..100 { tx.send(wheel.clone()).unwrap(); }
        assert_eq!(wheel_batch(wheel, &mut keys, &mut pending).len(), 64);
        assert_eq!(keys.len(), 37);
        assert!(pending.is_none());
        assert_eq!(wheel_batch(release.clone(), &mut keys, &mut pending), vec![release]);
        assert_eq!(keys.len(), 37);
    }

    #[tokio::test]
    async fn wheel_reversal_at_bottom_matches_sequential_clamped_steps() {
        for (popup, detail) in [(false, false), (true, false), (false, true)] {
            let rows: Vec<_> = (0..120).map(|n| json!({"id":format!("r{n}"),"type":"text","text":format!("row {n}"),"focusable":true})).collect();
            let panel = if detail { json!({"kind":"panel","list_detail":{"requires":["list_detail"]},"items":[{
                "id":"owner","text":"Details","detail_panel":{"follow":true,"items":rows}}]}) }
                else { json!({"kind":"panel","follow":true,"items":rows}) };
            let (mut app, _) = app();
            app.load(&json!({"epoch":"e","seq":0,"entries":{
                "layout/main":{"value":{"view":"p"}},"view/p":{"value":panel}
            }}));
            if popup { app.overlay = Some(Overlay::Popup { view:"p".into(), width:60, ctx:json!({}) }); }
            draw_test_workspace(&mut app);
            let key = if popup { "@popup" } else { "p" };
            let top = |app: &App| { let root = &app.pstate[key]; if detail { root.detail.as_ref().unwrap().top } else { root.top } };
            let start = top(&app);
            assert!(start > 3);
            let area = if detail { app.hit.panels[key].detail_area.unwrap() } else { app.hit.panels[key].area };
            let pos = Position::new(area.x + 1, area.y + 1);
            let event = |kind| Event::Mouse(MouseEvent {kind,column:pos.x,row:pos.y,modifiers:KeyModifiers::NONE});
            let (tx, mut keys) = mpsc::unbounded_channel();
            tx.send(event(MouseEventKind::ScrollUp)).unwrap();
            let mut pending = None;
            let batch = wheel_batch(event(MouseEventKind::ScrollDown), &mut keys, &mut pending);
            for ev in batch { if let Event::Mouse(m) = ev { app.panel_scroll(key,"p",pos,m.kind == MouseEventKind::ScrollUp,json!({})); } }
            draw_test_workspace(&mut app);
            if let Some(Event::Mouse(m)) = pending { app.panel_scroll(key,"p",pos,m.kind == MouseEventKind::ScrollUp,json!({})); draw_test_workspace(&mut app); }
            assert_eq!(top(&app), start - 3, "popup={popup} detail={detail}: reversal must move up after downward clamp");
        }
    }

    #[tokio::test]
    async fn presentation_caches_retire_for_removed_and_undrawn_views() {
        let (mut app, _) = app();
        app.load(&json!({"epoch":"e","seq":0,"entries":{
            "layout/main":{"value":{"view":"p"}},"view/p":{"value":{"kind":"panel","items":[{"text":"cached"}]}},
            "view/q":{"value":{"kind":"panel","items":[{"text":"other"}]}}
        }}));
        draw_test_workspace(&mut app);
        assert!(app.pstate["p"].prepared.is_some());
        app.ws.entries.get_mut("layout/main").unwrap()["view"] = json!("q");
        draw_test_workspace(&mut app);
        assert!(app.pstate["p"].prepared.is_none(), "interaction state must not retain an undrawn presentation");
        assert!(app.pstate["q"].prepared.is_some());
        app.on_event_record(&json!({"epoch":"e","seq":1,"type":"entries","data":{"changes":[{"key":"view/q","value":null,"version":2}]}}));
        assert!(app.pstate["q"].prepared.is_none(), "removed views retire before the next draw");
    }

    #[tokio::test]
    async fn tab_selection_defers_but_resize_helper_keeps_durable_writes() {
        let (a,b)=tokio::io::duplex(1<<16);
        let (ar,aw)=tokio::io::split(a);let (br,bw)=tokio::io::split(b);
        let (client,_)=Peer::spawn(ar,aw);let (server,mut incoming)=Peer::spawn(br,bw);
        let (tx,_rx)=mpsc::unbounded_channel();let mut app=App::new(client,tx);
        let root=json!({"tabs":[{"title":"a","node":{"view":"a"}},{"title":"b","node":{"view":"b"}}],"active":0});
        app.load(&json!({"epoch":"test","seq":1,"entries":{
            "view/a":{"version":1,"value":{"kind":"panel"}},"view/b":{"version":2,"value":{"kind":"panel"}},
            "layout/main":{"version":3,"value":root},"workspace/active":{"version":4,"value":{"layout":"main"}}
        }}));
        app.select_tab(&[],1);
        let request=tokio::time::timeout(std::time::Duration::from_secs(3),incoming.recv()).await.unwrap().unwrap();
        let Incoming::Request {id,method,params}=request else {panic!("expected selection apply");};
        assert_eq!(method,"workspace.apply");assert_eq!(params["durability"],"deferred");
        let mut expected=root.clone();expected["active"]=json!(1);
        assert_eq!(params["ops"],json!([{"op":"set","key":"layout/main","value":expected,"expect":3}]));
        server.respond(id,Ok(json!({"durability":"deferred"})));
        // The same generic helper's structural resize path must not inherit navigation durability.
        app.apply("resize",json!([{"op":"set","key":"layout/main","value":root}]),crate::store::Durability::Durable);
        let request=tokio::time::timeout(std::time::Duration::from_secs(3),incoming.recv()).await.unwrap().unwrap();
        let Incoming::Request {id,params,..}=request else {panic!("expected durable resize");};
        assert_eq!(params["durability"],"durable");server.respond(id,Ok(json!({})));
    }

    #[tokio::test]
    async fn layout_notice_uses_changed_keys_and_evidenced_extension_labels() {
        let (mut app, _) = app();
        app.load(&json!({"epoch":"e","seq":0,"entries":{},"client_actual_author":"client:self:12",
            "extensions":{"workspaces":{"manifest":{"title":"Workspaces"}}}}));
        for (index, (author, actor, key, expected)) in [
            ("client:e:25", "p:owner", "layout/main", "Layout changed elsewhere"),
            ("client:e:26", "p:owner", "doc/settings/theme", "Workspace changed elsewhere"),
            ("client:e:27", "extension:workspaces", "layout/main", "Workspaces changed the layout"),
            ("client:e:27", "extension:workspaces", "doc/folders", "Workspaces changed the workspace"),
            ("ext:workspaces", "", "layout/main", "Workspaces changed the layout"),
            ("client:self:12", "p:owner", "layout/main", "keep"),
            ("client:self:12", "p:owner", "doc/settings/theme", "keep"),
            ("tui:other", "", "doc/settings/theme", "Workspace changed elsewhere"),
        ].into_iter().enumerate() {
            app.message = "keep".into();
            let seq = index + 1;
            app.on_event_record(&json!({"epoch":"e","seq":seq,"type":"entries",
                "data":{"author":author,"actor":actor,"txn":1827,"changes":[{"key":key,"value":{},"version":seq}]}}));
            assert_eq!(app.message, expected, "author={author} actor={actor} key={key}");
        }
    }

    #[test]
    fn fixed_cell_walk_honors_wide_narrow_and_vertical_splits() {
        for (axis, span, want) in [("h", 120, [30, 90]), ("h", 20, [17, 3]), ("h", 6, [3, 3]), ("h", 2, [1, 1]), ("v", 50, [30, 20])] {
            let node = json!({"split": axis, "sizes": [{"cells": 30}, 1], "children": [{"view":"side"}, {"view":"body"}]});
            let area = if axis == "h" { Rect::new(0, 0, span, 10) } else { Rect::new(0, 0, 10, span) };
            let mut hit = Hit::default();
            walk(&node, area, &mut vec![], &HashMap::new(), &[], &crate::ui_model::tabbar::Style::from_setting(None),
                &mut hit, &mut Buffer::empty(area), &Palette::default(), &Icons::new(None, false));
            let lengths: Vec<_> = hit.leaves.iter().map(|(_, r, _)| if axis == "h" { r.width } else { r.height }).collect();
            assert_eq!(lengths, want, "{axis} {span}");
        }
    }

    fn rendered_split_hit(app: &App) -> Hit {
        let (_, root) = app.active_layout().unwrap();
        let area = Rect::new(0, 0, 160, 10);
        let mut hit = Hit::default();
        walk(&root, area, &mut vec![], &app.overrides, &[], &crate::ui_model::tabbar::Style::from_setting(None),
            &mut hit, &mut Buffer::empty(area), &Palette::default(), &Icons::new(None, false));
        hit
    }

    #[tokio::test]
    async fn delegated_drag_keeps_rendered_preview_until_commit_or_reply() {
        for outcome in ["commit", "refused", "noop", "disconnect"] {
            let (a, b) = tokio::io::duplex(8192);
            let (ar, aw) = tokio::io::split(a); let (br, bw) = tokio::io::split(b);
            let (peer, _) = Peer::spawn(ar, aw); let (server, mut incoming) = Peer::spawn(br, bw);
            let (tx, mut rx) = mpsc::unbounded_channel();
            let mut app = App::new(peer, tx);
            let root = json!({"split":"h", "children":[{"view":"side"},{"view":"body"}],
                "sizes":[{"cells":38},1], "resize":{"command":"example.resize"}});
            app.load(&json!({"epoch":"e","seq":0,"entries":{
                "layout/main":{"value":root.clone(),"version":7},
                "view/side":{"value":{"kind":"panel"},"version":1},
                "view/body":{"value":{"kind":"panel"},"version":1}}}));
            app.ws.commands.insert("example.resize".into(), json!({"available":true}));
            app.hit.source = (Some("main".into()), Some(7));
            app.hit.dividers = rendered_split_hit(&app).dividers;
            panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), 37, 3);
            for width in [40, 44, 48, 52] {
                app.drag_to(Position::new(width - 1, 3));
                assert_eq!(rendered_split_hit(&app).leaves[0].1.width, width);
                assert!(incoming.try_recv().is_err(), "motion must not submit a request");
            }
            app.end_drag();
            let request = tokio::time::timeout(std::time::Duration::from_secs(2), incoming.recv()).await.unwrap().unwrap();
            let Incoming::Request { id, method, params, .. } = request else { panic!("resize request") };
            assert_eq!(method, "command.invoke");
            assert_eq!(params["name"], "example.resize");
            for _ in 0..3 {
                assert_eq!(rendered_split_hit(&app).leaves[0].1.width, 52, "released preview survives a delayed callback");
                assert!(incoming.try_recv().is_err(), "one request for the whole gesture");
                tokio::task::yield_now().await;
            }
            if outcome == "commit" {
                let mut committed = root.clone();
                committed["sizes"] = json!([{"cells":52},1]);
                app.on_event_record(&json!({"epoch":"e","seq":1,"type":"entries","data":{"txn":1,
                    "changes":[{"key":"layout/main","value":committed,"version":8}]}}));
                assert!(app.overrides.is_empty(), "committed geometry replaces the local preview");
                assert_eq!(rendered_split_hit(&app).leaves[0].1.width, 52);
            }
            if outcome == "disconnect" {
                app.disconnected();
                assert_eq!(rendered_split_hit(&app).leaves[0].1.width, 38);
            }
            server.respond(id, if outcome == "refused" || outcome == "disconnect" {
                Err(crate::rpc::RpcError::new("refused", "fixture refused\nnext: resize again"))
            } else { Ok(json!({})) });
            let reply = tokio::time::timeout(std::time::Duration::from_secs(2), rx.recv()).await.unwrap().unwrap();
            assert!(matches!(reply, Msg::ControlCommandReply { .. }));
            app.on_msg(reply);
            assert!(app.overrides.is_empty(), "a reply must not strand a preview, including no-op replies");
            assert_eq!(rendered_split_hit(&app).leaves[0].1.width, if outcome == "commit" {52} else {38});
            if outcome == "refused" {
                assert!(app.message.contains("fixture refused"));
                assert!(!app.message.contains('\n'), "refusal reason is one line");
            }
        }
    }

    #[tokio::test]
    async fn delegated_drag_late_reply_cannot_clear_a_newer_gesture() {
        let (a, b) = tokio::io::duplex(8192);
        let (ar, aw) = tokio::io::split(a); let (br, bw) = tokio::io::split(b);
        let (peer, _) = Peer::spawn(ar, aw); let (server, mut incoming) = Peer::spawn(br, bw);
        let (tx, mut rx) = mpsc::unbounded_channel();
        let mut app = App::new(peer, tx);
        app.ws.entries.insert("layout/main".into(), json!({"split":"h", "children":[{"view":"side"},{"view":"body"}],
            "sizes":[{"cells":38},1], "resize":{"command":"example.resize"}}));
        app.ws.versions.insert("layout/main".into(), 7);
        app.ws.commands.insert("example.resize".into(), json!({"available":true}));
        app.hit.source = (Some("main".into()), Some(7));
        app.hit.dividers = rendered_split_hit(&app).dividers;
        panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), 37, 3);
        app.drag_to(Position::new(51, 3));
        app.end_drag();
        let request = tokio::time::timeout(std::time::Duration::from_secs(2), incoming.recv()).await.unwrap().unwrap();
        let Incoming::Request { id, .. } = request else { panic!("first resize request") };
        app.hit.dividers = rendered_split_hit(&app).dividers;
        panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), 51, 3);
        app.drag_to(Position::new(55, 3));
        assert_eq!(rendered_split_hit(&app).leaves[0].1.width, 56);
        server.respond(id, Err(crate::rpc::RpcError::new("refused", "older resize refused")));
        let reply = tokio::time::timeout(std::time::Duration::from_secs(2), rx.recv()).await.unwrap().unwrap();
        app.on_msg(reply);
        assert_eq!(rendered_split_hit(&app).leaves[0].1.width, 56, "old callback does not own the newer preview");
    }

    #[tokio::test]
    async fn fixed_cell_walk_honors_wide_narrow_and_vertical_splits_drag_commits_cells() {
        for delegated in [false, true] {
            let (a, b) = tokio::io::duplex(8192);
            let (ar, aw) = tokio::io::split(a); let (br, bw) = tokio::io::split(b);
            let (peer, _) = Peer::spawn(ar, aw); let (_server, mut incoming) = Peer::spawn(br, bw);
            let (tx, _rx) = mpsc::unbounded_channel();
            let mut app = App::new(peer, tx);
            app.ws.entries.insert("layout/main".into(), json!({"split":"h", "children":[{"view":"side"},{"view":"body"}],
                "sizes":[{"cells":30}, 1], "resize":{"command":"example.resize"}}));
            app.ws.versions.insert("layout/main".into(), 7);
            if delegated { app.ws.commands.insert("example.resize".into(), json!({"available":true})); }
            let div = Divider { path:vec![], index:0, side_by_side:true, parent:Rect::new(0,0,120,10),
                children:vec![Rect::new(0,0,30,10), Rect::new(30,0,90,10)] };
            app.hit.source = (Some("main".into()), Some(7));
            app.hit.dividers = vec![div];
            panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), 29, 0);
            app.drag_to(Position::new(29, 0));
            app.end_drag();
            assert!(incoming.try_recv().is_err(), "an unmoved divider writes nothing");
            assert!(app.overrides.is_empty());
            // The hit geometry still names version 7, even if an event precedes the next draw.
            app.ws.versions.insert("layout/main".into(), 8);
            panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), 29, 0);
            app.drag_to(Position::new(36, 0));
            // Events during a drag must not stamp old geometry with a newer version either.
            app.ws.entries.get_mut("layout/main").unwrap()["sizes"][1] = json!(99);
            app.end_drag();
            let request = tokio::time::timeout(std::time::Duration::from_secs(2), incoming.recv()).await.unwrap().unwrap();
            let Incoming::Request { method, params, .. } = request else { panic!("resize request") };
            if delegated {
                assert_eq!(method, "command.invoke");
                assert_eq!(params["name"], "example.resize");
                assert_eq!(params["args"]["sizes"], json!([{"cells":37},83]));
                assert_eq!(params["args"]["context"]["path"], json!([]));
                assert_eq!(params["args"]["context"]["layout_version"], 7);
            } else {
                assert_eq!(method, "workspace.apply");
                assert_eq!(params["ops"][0]["value"]["sizes"], json!([{"cells":37},83]));
                assert_eq!(params["ops"][0]["expect"], 7);
            }
        }
    }

    #[test]
    fn program_effects_are_collected_bounded_and_passed_on_verbatim() {
        let mut p = new_parser(80, 24);
        p.process(b"a\x07b\x07\x1b]52;c;aGk=\x07\x1b]52;c;?\x07\x1b]9;done\x07\x1b]9;4;1;50\x07\x1b]777;notify;T;B\x07\x1b]777;other\x07\x1b]8;;http://x\x07");
        let mut out = p.take_effects();
        // Kinds may queue in a different order per engine: compare in a fixed one.
        let rank = |e: &Effect| match e { Effect::Bell => 0, Effect::Clipboard(..) => 1, Effect::Notify(..) => 2 };
        out.sort_by_key(rank);
        assert_eq!(out, vec![Effect::Bell, Effect::Clipboard(b"c".to_vec(), b"aGk=".to_vec()), Effect::Notify(b"9;done".to_vec()), Effect::Notify(b"777;notify;T;B".to_vec())],
            "one bell per parse; clipboard reads and progress OSC 9;4 are not passed on");
        assert_eq!(effect_bytes(&out[1]), b"\x1b]52;c;aGk=\x07");
        assert_eq!(effect_bytes(&out[3]), b"\x1b]777;notify;T;B\x07");
        for _ in 0..100 { p.process(b"\x1b]9;x\x07"); }
        assert_eq!(p.take_effects().len(), emulator::MAX_EFFECTS);
        // Dim is drawn; the cursor shape a program sets is tracked for the outer terminal.
        let mut p = new_parser(10, 2);
        p.process(b"\x1b[2mD\x1b[5 q");
        let mut buf = Buffer::empty(Rect::new(0, 0, 10, 2));
        p.draw(&mut buf, Rect::new(0, 0, 10, 2));
        assert!(buf[(0, 0)].modifier.contains(Modifier::DIM));
        assert_eq!(p.cursor().map(|c| c.2), Some(CursorShape::BlinkBar));
    }

    fn draw_test_panel(app: &mut App) -> Buffer {
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(60, 12)).unwrap();
        app.hit.leaves = vec![("p".into(), Rect::new(0, 0, 60, 12), Rect::new(1, 1, 58, 10))];
        terminal.draw(|f| { app.draw_view(f, "p", Rect::new(0, 0, 60, 12), true, &Palette::default(), &Icons::new(None, false)); }).unwrap();
        terminal.backend().buffer().clone()
    }

    pub(super) fn panel_mouse(app: &mut App, kind: MouseEventKind, x: u16, y: u16) {
        app.on_mouse(MouseEvent { kind, column: x, row: y, modifiers: KeyModifiers::NONE });
    }

    #[tokio::test]
    async fn panel_mouse_drag_copies_without_activating_and_clicks_still_work() {
        let (mut app, _) = app();
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","items":[
            {"text":"alpha","command":"client.copy","args":{"text":"clicked"},"actions":[{"text":"copy","command":"client.copy","args":{"text":"button"}}]},
            {"type":"text","text":"beta"}
        ]}}}}));
        app.leaves = vec!["p".into()];
        let before = draw_test_panel(&mut app)[(2, 1)].modifier;
        panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), 2, 1);
        assert!(app.message.is_empty(), "a press must not activate before we know whether it drags");
        panel_mouse(&mut app, MouseEventKind::Drag(MouseButton::Left), 4, 2);
        let buf = draw_test_panel(&mut app);
        assert_ne!(buf[(2, 1)].modifier, before, "dragged text is visibly selected even on a reversed row");
        panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), 4, 2);
        assert!(app.message.starts_with("copy: sent 10 characters"), "{}", app.message);
        assert_eq!(app.copied, b"\x1b]52;c;YWxwaGEKYmV0YQ==\x07");
        // A plain click still activates; inline buttons keep their own command.
        panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), 2, 1);
        panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), 2, 1);
        assert!(app.message.starts_with("copy: sent 7 characters"), "{}", app.message);
        draw_test_panel(&mut app);
        let button = app.hit.panels["p"].actions[0].0;
        panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), button.x, button.y);
        panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), button.x, button.y);
        assert!(app.message.starts_with("copy: sent 6 characters"), "{}", app.message);
    }

    fn foldable_click_items() -> Vec<Value> {
        vec![
            json!({"text":"alpha beta","children":[{"text":"Child"}]}),
            json!({"type":"text","text":"alpha beta","focusable":true,"children":[{"text":"Child"}]}),
            json!({"text":"alpha beta","has_children":true}),
            json!({"type":"text","text":"alpha beta\nsecond\nthird","wrap":true,"fold":1}),
            json!({"type":"text","text":"alpha beta\nsecond\nthird","wrap":true,"fold":1,"fold_style":"inline"}),
            json!({"type":"text","format":"markdown","text":"alpha beta\n\nsecond\n\nthird","fold":1,"fold_style":"inline"}),
            json!({"type":"message","text":"Summary","body":"alpha beta\nsecond\nthird","fold":1}),
            json!({"type":"message","look":"card","text":"Summary","body":"alpha beta\nsecond\nthird","fold":1}),
        ]
    }

    fn foldable_click_app(mut item: Value) -> App {
        let (mut app, _) = app();
        item["id"] = json!("foldable");
        item["menu"] = json!([{"label":"Copy","command":"client.copy"}]);
        app.ws.entries.insert("view/p".into(), json!({"kind":"panel","items":[{"text":"First"},item]}));
        app.leaves = vec!["p".into()];
        draw_test_panel(&mut app);
        app
    }

    #[tokio::test]
    async fn foldable_row_single_click_opens_closed_parents_but_not_passive_folds() {
        for item in foldable_click_items() { for target in ["text", "padding", "label"] {
            let mut app = foldable_click_app(item.clone());
            let lines = &app.hit.panels["p"].text.lines;
            let label = if target == "label" && item["type"] == "message" { "Summary" } else { "alpha beta" };
            let line = lines.iter().find(|l| l.cells.iter().map(|(_, s)| s.as_str()).collect::<String>().contains(label)).unwrap();
            let pos = Position::new(if target == "padding" { line.rect.right() - 1 } else { line.rect.x + 1 }, line.rect.y);
            let before = app.pstate["p"].clone();
            panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), pos.x, pos.y);
            panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), pos.x, pos.y);
            assert_eq!(app.pstate["p"].sel, before.sel, "{item}: a foldable body must not select its row");
            let mut expected = before.open.clone();
            if item["has_children"] == true || item["children"].as_array().is_some_and(|children| !children.is_empty()) {
                expected.insert("foldable".into(), true);
            }
            assert_eq!(app.pstate["p"].open, expected, "{item}: a plain release opens only a closed parent");
            assert!(!app.quit, "{item}: no row command");
            assert!(app.copied.is_empty(), "{item}: no copy on a single click");
            assert!(!app.panel_selections.contains_key("p"));
        } }
    }

    #[tokio::test]
    async fn foldable_row_multiclick_copies_text_without_row_selection_or_activation() {
        for item in foldable_click_items() {
            let mut app = foldable_click_app(item.clone());
            let line = app.hit.panels["p"].text.lines.iter().find(|l| l.cells.iter().map(|(_, s)| s.as_str()).collect::<String>().contains("alpha beta")).unwrap();
            let pos = Position::new(line.rect.x + 1, line.rect.y);
            let rendered_line: String = line.cells.iter().map(|(_, s)| s.as_str()).collect();
            let before = app.pstate["p"].clone();
            for count in 1..=3 {
                panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), pos.x, pos.y);
                panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), pos.x, pos.y);
                assert_eq!(app.pstate["p"].sel, before.sel, "{item}: text selection is not row selection");
                let mut expected = before.open.clone();
                if item["has_children"] == true || item["children"].as_array().is_some_and(|children| !children.is_empty()) {
                    expected.insert("foldable".into(), true);
                }
                assert_eq!(app.pstate["p"].open, expected);
                assert!(!app.quit);
                if count == 2 {
                    assert_eq!(app.copied, b"\x1b]52;c;YWxwaGE=\x07", "only the word alpha is copied");
                    let selected = &app.panel_selections["p"];
                    assert_eq!(selected.range.unit, scrollback::Unit::Word);
                    assert_eq!(selected.text.selected(&selected.range), "alpha");
                    let buf = draw_test_panel(&mut app);
                    assert!(buf[(pos.x, pos.y)].modifier.contains(Modifier::REVERSED), "the word is highlighted");
                    assert!(!buf[(pos.x + 6, pos.y)].modifier.contains(Modifier::REVERSED), "the rest of the row is not highlighted");
                } else if count == 3 {
                    let selected = &app.panel_selections["p"];
                    assert_eq!(selected.range.unit, scrollback::Unit::Line);
                    assert_eq!(selected.text.selected(&selected.range), rendered_line);
                }
            }
        }
    }

    #[tokio::test]
    async fn relay172_header_group_has_visible_table_children_and_no_click_or_disclosure() {
        for width in [80, 40] {
            let (mut app, _) = app();
            app.ws.entries.insert("view/p".into(), json!({"kind":"panel","items":[
                {"id":"h","type":"header","text":"Queue","expanded":false,
                 "child_table":{"max_width":32,"columns":[{"width":10},{"width":"fill"}]},
                 "children":[{"id":"one","text":"one","columns":["one","tail one"]},
                    {"id":"two","text":"two","columns":["two","tail two"]}]}]}));
            app.leaves = vec!["p".into()];
            app.pstate.entry("p".into()).or_default().open.insert("h".into(), false);
            let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(width, 16)).unwrap();
            app.hit.leaves = vec![("p".into(), Rect::new(0, 0, width, 16), Rect::new(1, 1, width - 2, 14))];
            terminal.draw(|f| { app.draw_view(f, "p", Rect::new(0, 0, width, 16), true, &Palette::default(), &Icons::new(None, false)); }).unwrap();
            let hits = &app.hit.panels["p"];
            assert!(hits.expanders.is_empty());
            assert!(hits.rows.iter().all(|(_, index)| *index != 0));
            let text: Vec<_> = hits.text.lines.iter().map(|line| line.cells.iter().map(|(_, s)| s.as_str()).collect::<String>()).collect();
            assert!(text.iter().any(|line| line.trim() == "Queue"));
            assert!(text.iter().any(|line| line.contains("one") && line.contains("tail one")));
            assert!(text.iter().any(|line| line.contains("two") && line.contains("tail two")));
            let header = hits.text.lines.iter().find(|line| line.cells.iter().map(|(_, s)| s.as_str()).collect::<String>().trim() == "Queue").unwrap().rect;
            let before = app.pstate["p"].clone();
            panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), header.x + 1, header.y);
            assert!(app.panel_press.is_some(), "the header click must reach its text gesture, not miss the pane");
            panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), header.x + 1, header.y);
            assert_eq!(app.pstate["p"].open, before.open);
            assert_eq!(app.pstate["p"].sel, before.sel);
        }
    }

    #[tokio::test]
    async fn relay172_closed_parent_click_opens_only_on_release_and_drag_keeps_selection() {
        for width in [80, 40] { for typed in [false, true] { for target in ["text", "padding", "icon"] { for drag in [false, true] {
            let mut item = json!({"text":"alpha beta","icon":{"text":"◷"},"children":[{"text":"Child"}]});
            if typed { item["type"] = json!("text"); }
            let mut app = foldable_click_app(item);
            app.ws.entries.get_mut("view/p").unwrap()["items"].as_array_mut().unwrap().push(json!({"id":"draft","type":"composer","text":"Message"}));
            let draw = |app: &mut App| {
                let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(width, 32)).unwrap();
                app.hit.leaves = vec![("p".into(), Rect::new(0, 0, width, 32), Rect::new(1, 1, width - 2, 30))];
                terminal.draw(|f| { app.draw_view(f, "p", Rect::new(0, 0, width, 32), true, &Palette::default(), &Icons::new(None, false)); }).unwrap();
            };
            app.invalidate_panel("p");
            draw(&mut app);
            let state = app.pstate.get_mut("p").unwrap();
            state.manual_scroll = true;
            state.editing = Some("draft".into());
            let before = state.clone();
            let hits = &app.hit.panels["p"];
            let line = hits.text.lines.iter().find(|line| line.cells.iter().map(|(_, s)| s.as_str()).collect::<String>().contains("alpha beta")).unwrap();
            let pos = Position::new(match target { "padding" => line.rect.right() - 1, "icon" => hits.expanders[0].0.x + 2, _ => line.rect.x + 1 }, line.rect.y);
            panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), pos.x, pos.y);
            assert!(app.panel_press.is_some(), "{width}/{typed}/{target}: press must reach the row, not miss its pane");
            assert!(app.pstate["p"].open.is_empty(), "{width}/{typed}/{target}: not on press");
            if drag { panel_mouse(&mut app, MouseEventKind::Drag(MouseButton::Left), pos.x.saturating_sub(4), pos.y); }
            panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), pos.x, pos.y);
            assert_eq!(app.pstate["p"].open.get("foldable"), (!drag).then_some(&true), "{width}/{typed}/{target}/drag={drag}");
            let after = &app.pstate["p"];
            assert_eq!((after.sel, after.top, after.manual_scroll, &after.editing), (before.sel, before.top, before.manual_scroll, &before.editing));
            if !drag {
                draw(&mut app);
                app.last_panel_press = None;
                panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), pos.x, pos.y);
                panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), pos.x, pos.y);
                assert_eq!(app.pstate["p"].open.get("foldable"), Some(&true), "opened body never closes");
                let caret = app.hit.panels["p"].expanders[0].0;
                panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), caret.x, caret.y);
                panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), caret.x, caret.y);
                assert_eq!(app.pstate["p"].open.get("foldable"), Some(&false), "existing gutter closes");
            }
        }}}}
    }

    fn assert_caret_only_folds(items: Vec<Value>) {
        let draw = |app: &mut App| {
            let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(80, 32)).unwrap();
            terminal.draw(|f| { app.draw_view(f, "p", Rect::new(0, 0, 80, 32), true, &Palette::default(), &Icons::new(None, false)); }).unwrap();
        };
        for item in items { for detail in [false, true] { for typing in [false, true] {
            let mut app = foldable_click_app(item.clone());
            if detail {
                let items = app.ws.entries["view/p"]["items"].clone();
                app.ws.entries.insert("view/p".into(), json!({"kind":"panel","list_detail":{"requires":["list_detail"]},
                    "items":[{"id":"owner","text":"Owner","detail_panel":{"items":items}}]}));
                app.pstate.remove("p");
                app.invalidate_panel("p");
            }
            draw(&mut app);
            for expected in [true, false] {
                let root = app.pstate.get_mut("p").unwrap();
                root.detail_focus = !detail;
                let st = if detail { root.detail.as_deref_mut().unwrap() } else { root };
                st.manual_scroll = !typing;
                st.editing = typing.then(|| "draft".into());
                let before = app.pstate["p"].clone();
                let hits = &app.hit.panels["p"];
                let hits = if detail { hits.detail.as_deref().unwrap() } else { hits };
                let marker = hits.expanders.first().unwrap_or_else(|| panic!("missing expander for {item}, detail={detail}, typing={typing}, expected={expected}")).0;
                assert!(app.panel_click("p", "p", Position::new(marker.x, marker.y), MouseButton::Left, json!({})));
                let root = &app.pstate["p"];
                assert_eq!(root.detail_focus, before.detail_focus, "{item}: caret must not move detail focus");
                let st = if detail { root.detail.as_deref().unwrap() } else { root };
                let before = if detail { before.detail.as_deref().unwrap() } else { &before };
                assert_eq!(st.open.get("foldable"), Some(&expected), "{item}");
                assert_eq!(st.sel, before.sel, "{item}: caret must not select its row");
                assert_eq!(st.manual_scroll, before.manual_scroll, "{item}: caret must not change scroll mode");
                assert_eq!(st.editing, before.editing, "{item}: caret must not change editing");
                assert!(app.message.is_empty(), "no Enter or command: {}", app.message);
                draw(&mut app);
            }
        } } }
    }

    #[tokio::test]
    async fn caret_only_folds_inline_reply() {
        assert_caret_only_folds(vec![json!({"type":"text","format":"markdown","text":"Reply\n\n| A | B |\n| --- | --- |\n| one | two |","fold":1,"fold_style":"inline"})]);
    }

    #[tokio::test]
    async fn caret_only_folds_text_parent() {
        assert_caret_only_folds(vec![json!({"type":"text","text":"Parent","children":[{"text":"Child"}]})]);
    }

    #[tokio::test]
    async fn caret_only_folds_tree_parent() {
        assert_caret_only_folds(vec![json!({"text":"Parent","children":[{"text":"Child"}]})]);
    }

    #[tokio::test]
    async fn caret_only_folds_activity_summary() {
        assert_caret_only_folds(vec![json!({"text":"Activity · 1 tool","children":[{"text":"✓ read README.md"}]})]);
    }

    #[tokio::test]
    async fn caret_only_folds_all_expander_kinds() {
        assert_caret_only_folds(foldable_click_items());
    }

    #[tokio::test]
    async fn foldable_row_expanders_actions_and_right_click_keep_working() {
        for item in foldable_click_items() {
            let mut app = foldable_click_app(item.clone());
            for expected in [true, false] {
                let expander = app.hit.panels["p"].expanders[0].0;
                panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), expander.x, expander.y);
                panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), expander.x, expander.y);
                assert_eq!(app.pstate["p"].open.get("foldable"), Some(&expected), "{item}");
                assert!(!app.quit);
                draw_test_panel(&mut app);
            }
            app.pstate.get_mut("p").unwrap().sel = 0;
            let rect = app.hit.panels["p"].text.lines.iter().find(|l| l.cells.iter().map(|(_, s)| s.as_str()).collect::<String>().contains("alpha beta")).unwrap().rect;
            panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Right), rect.x + 1, rect.y);
            assert_eq!(app.pstate["p"].sel, 1, "{item}: right click selects its row at {rect:?}");
            assert!(matches!(app.overlay, Some(Overlay::Menu { .. })), "{item}: right click opens its menu");
            assert!(!app.quit);
        }
        let mut app = foldable_click_app(json!({"text":"alpha beta","expanded":true,"children":[{"text":"Child"}],
            "actions":[{"text":"Table","command":"client.copy","args":{"text":"button"}}]}));
        let rect = app.hit.panels["p"].actions[0].0;
        panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), rect.x, rect.y);
        panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), rect.x, rect.y);
        assert_eq!(app.copied, b"\x1b]52;c;YnV0dG9u\x07");
        assert!(!app.quit);
    }

    #[tokio::test]
    async fn foldable_row_popup_and_detail_clicks_do_not_select_or_activate() {
        for detail in [false, true] {
            let mut app = foldable_click_app(json!({"text":"alpha beta","children":[{"text":"Child"}]}));
            let items = app.ws.entries["view/p"]["items"].clone();
            let key = if detail {
                app.ws.entries.insert("view/p".into(), json!({"kind":"panel","list_detail":{"requires":["list_detail"]},
                    "items":[{"id":"owner","text":"Owner","detail_panel":{"items":items}}]}));
                app.pstate.remove("p");
                app.invalidate_panel("p");
                draw_test_panel(&mut app);
                "p"
            } else {
                app.open_popup("p".into(), 50, json!({}), None);
                let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(80, 24)).unwrap();
                terminal.draw(|f| app.draw_popup(f, Rect::new(0, 0, 80, 24), &Palette::default(), &Icons::new(None, false), "p", 50)).unwrap();
                "@popup"
            };
            let hits = &app.hit.panels[key];
            let hits = if detail { hits.detail.as_deref().unwrap() } else { hits };
            let rect = hits.text.lines[1].rect;
            for count in 1..=2 {
                panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), rect.x + 1, rect.y);
                panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), rect.x + 1, rect.y);
                let root = &app.pstate[key];
                let st = if detail { root.detail.as_deref().unwrap() } else { root };
                assert_eq!(st.sel, 0);
                assert_eq!(st.open.get("foldable"), Some(&true), "closed parent opens; its next body click only selects text");
                assert!(!app.quit);
                if count == 1 { assert!(app.copied.is_empty()); }
                else { assert_eq!(app.copied, b"\x1b]52;c;YWxwaGE=\x07"); }
            }
        }
    }

    #[tokio::test]
    async fn foldable_row_chips_and_cell_actions_still_run() {
        for cell in [false, true] {
            let mut app = foldable_click_app(if cell {
                json!({"text":"alpha beta","children":[{"text":"Child"}],"columns":["Copy"],
                    "column_actions":[{"text":"Copy","command":"client.copy","args":{"text":"control"}}]})
            } else {
                json!({"type":"chips","text":"alpha beta","children":[{"text":"Child"}],
                    "chips":[{"text":"Copy","command":"client.copy","args":{"text":"control"}}]})
            });
            if cell {
                app.ws.entries.get_mut("view/p").unwrap()["columns"] = json!([{"width":20}]);
                app.invalidate_panel("p");
                draw_test_panel(&mut app);
            }
            let hits = &app.hit.panels["p"];
            let rect = if cell { hits.column_actions[0].0 } else { hits.chips[0].0 };
            panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), rect.x, rect.y);
            panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), rect.x, rect.y);
            assert_eq!(app.copied, b"\x1b]52;c;Y29udHJvbA==\x07");
            assert!(app.pstate["p"].open.is_empty());
            assert!(!app.quit);
        }
    }

    #[tokio::test]
    async fn foldable_row_with_own_command_selects_and_runs_like_sidebar_agent() {
        let mut app = foldable_click_app(json!({"text":"Agent","command":"client.copy","args":{"text":"focused"},
            "children":[{"text":"Bridge terminal","command":"client.quit"}]}));
        let rect = app.hit.panels["p"].text.lines[1].rect;
        panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), rect.x + 1, rect.y);
        panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), rect.x + 1, rect.y);
        assert_eq!(app.pstate["p"].sel, 1, "the agent row is selected despite having a bridge child");
        assert_eq!(app.copied, b"\x1b]52;c;Zm9jdXNlZA==\x07", "the row command runs");
        assert!(app.pstate["p"].open.is_empty(), "running the command does not fold");
        assert!(!app.quit, "the bridge child command does not run");
    }

    #[tokio::test]
    async fn passive_text_row_clicks_select_text_not_the_row_but_right_click_selects() {
        for focusable in [true, false] { for format in ["plain", "markdown"] {
            let mut app = foldable_click_app(json!({"type":"text","text":"alpha beta","focusable":focusable,"format":format}));
            let rect = app.hit.panels["p"].text.lines[1].rect;
            for count in 1..=3 {
                panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), rect.x + 1, rect.y);
                panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), rect.x + 1, rect.y);
                assert_eq!(app.pstate["p"].sel, 0, "passive text never takes row selection");
                assert!(!app.quit);
                if count == 1 { assert!(app.copied.is_empty()); }
                else {
                    let selected = &app.panel_selections["p"];
                    assert_eq!(selected.text.selected(&selected.range), if count == 2 { "alpha" } else { "alpha beta" });
                    assert!(!app.copied.is_empty());
                }
            }
            panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Right), rect.x + 1, rect.y);
            assert_eq!(app.pstate["p"].sel, 1, "right click selects even non-focusable passive text");
            assert!(matches!(app.overlay, Some(Overlay::Menu { .. })));
        } }
    }

    #[tokio::test]
    async fn passive_text_row_menu_copy_keeps_its_target_after_redraw() {
        let mut app = foldable_click_app(json!({"type":"text","text":"alpha beta"}));
        let rect = app.hit.panels["p"].text.lines[1].rect;
        panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Right), rect.x + 1, rect.y);
        assert_eq!(app.pstate["p"].sel, 1);
        draw_test_panel(&mut app);
        assert_eq!(app.pstate["p"].sel, 0, "redraw still normalizes keyboard selection");
        app.activate_overlay();
        assert_eq!(app.copied, b"\x1b]52;c;YWxwaGEgYmV0YQ==\x07", "the row menu copies its original target, not First");
        app.panel_key("p", "p", KeyEvent::new(KeyCode::Down, KeyModifiers::NONE), json!({}));
        assert_eq!(app.pstate["p"].sel, 0, "keyboard navigation still skips passive non-focusable text");
        app.copied.clear();
        panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Right), rect.x + 1, rect.y);
        app.ws.entries.get_mut("view/p").unwrap()["items"].as_array_mut().unwrap().pop();
        app.invalidate_panel("p");
        draw_test_panel(&mut app);
        app.activate_overlay();
        assert!(app.copied.is_empty(), "a removed menu target must not fall back to First");
        assert_eq!(app.message, "copy: nothing selected");
    }

    #[tokio::test]
    async fn passive_text_row_menu_copy_uses_popup_and_detail_scope() {
        for detail in [false, true] {
            let mut app = foldable_click_app(json!({"type":"text","text":"alpha beta"}));
            let items = app.ws.entries["view/p"]["items"].clone();
            if detail {
                app.ws.entries.insert("view/p".into(), json!({"kind":"panel","list_detail":{"requires":["list_detail"]},
                    "items":[{"id":"owner","text":"Owner","detail_panel":{"items":items}}]}));
                app.pstate.remove("p");
                app.invalidate_panel("p");
            } else { app.open_popup("p".into(), 50, json!({}), None); }
            let draw = |app: &mut App| {
                if detail { draw_test_panel(app); }
                else {
                    let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(80, 24)).unwrap();
                    terminal.draw(|f| app.draw_popup(f, Rect::new(0, 0, 80, 24), &Palette::default(), &Icons::new(None, false), "p", 50)).unwrap();
                }
            };
            draw(&mut app);
            let key = if detail { "p" } else { "@popup" };
            let hits = &app.hit.panels[key];
            let hits = if detail { hits.detail.as_deref().unwrap() } else { hits };
            let rect = hits.text.lines[1].rect;
            panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Right), rect.x + 1, rect.y);
            draw(&mut app);
            app.activate_overlay();
            assert_eq!(app.copied, b"\x1b]52;c;YWxwaGEgYmV0YQ==\x07", "copy uses the menu row in its original pane scope");
        }
    }

    fn detail_menu_owner_case(command: &str, change: &str) {
        let (mut app, _) = app();
        let owner = |id: &str, text: &str| json!({"id":id,"text":id,"detail_panel":{"items":[
            {"id":"shared","type":"text","text":text,"children":[{"text":"Child"}],
                "menu":[{"label":"Act","command":command,"args":if command == "client.panel" { json!({"action":"toggle"}) } else { json!({}) }}]}
        ]}});
        let alpha = owner("A", "Alpha");
        let beta = owner("B", "Beta");
        app.ws.entries.insert("view/p".into(), json!({"kind":"panel","list_detail":{"requires":["list_detail"]},"items":[alpha,beta]}));
        app.leaves = vec!["p".into()];
        draw_test_panel(&mut app);
        let rect = app.hit.panels["p"].detail.as_deref().unwrap().text.lines[0].rect;
        panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Right), rect.x + 1, rect.y);
        match change {
            "replaced" => {
                app.ws.entries.get_mut("view/p").unwrap()["items"] = json!([owner("B", "Beta")]);
                app.invalidate_panel("p");
            }
            "removed" => {
                app.ws.entries.get_mut("view/p").unwrap()["items"] = json!([]);
                app.invalidate_panel("p");
            }
            "selected_other" => app.pstate.get_mut("p").unwrap().sel = 1,
            "filtered_other" => app.pstate.get_mut("p").unwrap().filter = "B".into(),
            "child_removed" => {
                app.ws.entries.get_mut("view/p").unwrap()["items"][0]["detail_panel"]["items"] = json!([]);
                app.invalidate_panel("p");
            }
            "same" => {}
            _ => panic!("unknown case"),
        }
        draw_test_panel(&mut app);
        let selected = app.pstate["p"].sel;
        let filter = app.pstate["p"].filter.clone();
        app.activate_overlay();
        assert_eq!(app.pstate["p"].filter, filter, "menu activation never changes list filtering");
        if change == "same" {
            if command == "client.copy" { assert_eq!(app.copied, b"\x1b]52;c;QWxwaGE=\x07"); }
            else { assert_eq!(app.pstate["p"].detail.as_deref().unwrap().open.get("shared"), Some(&true)); }
        } else {
            assert!(app.copied.is_empty(), "{command}/{change}: never copy Beta from another owner");
            assert!(!app.pstate["p"].detail.as_deref().is_some_and(|st| st.open.contains_key("shared")), "{command}/{change}: never toggle in another owner");
            assert!(!app.message.is_empty(), "refusal explains why the menu target is unavailable");
            assert_eq!(app.pstate["p"].sel, selected, "refusal does not change list selection");
        }
    }

    #[tokio::test]
    async fn detail_menu_copy_refuses_replaced_or_removed_owner_and_keeps_same_owner() {
        for change in ["replaced", "removed", "selected_other", "filtered_other", "child_removed", "same"] { detail_menu_owner_case("client.copy", change); }
    }

    #[tokio::test]
    async fn detail_menu_toggle_refuses_replaced_or_removed_owner_and_keeps_same_owner() {
        for change in ["replaced", "removed", "selected_other", "filtered_other", "child_removed", "same"] { detail_menu_owner_case("client.panel", change); }
    }

    #[tokio::test]
    async fn passive_text_row_menu_toggle_keeps_its_target_after_redraw() {
        let mut app = foldable_click_app(json!({"type":"text","text":"alpha beta","children":[{"text":"Child"}]}));
        app.ws.entries.get_mut("view/p").unwrap()["items"][1]["menu"] = json!([
            {"label":"Toggle","command":"client.panel","args":{"action":"toggle"}}
        ]);
        app.invalidate_panel("p");
        draw_test_panel(&mut app);
        let rect = app.hit.panels["p"].text.lines[1].rect;
        panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Right), rect.x + 1, rect.y);
        draw_test_panel(&mut app);
        assert_eq!(app.pstate["p"].sel, 0);
        app.activate_overlay();
        assert_eq!(app.pstate["p"].open.get("foldable"), Some(&true), "toggle targets the menu row, not First");
    }

    #[tokio::test]
    async fn text_rows_with_actions_or_own_command_keep_body_click_behavior() {
        for command in [false, true] {
            let mut app = foldable_click_app(if command {
                json!({"type":"text","text":"alpha beta","focusable":true,"command":"client.quit"})
            } else {
                json!({"type":"text","text":"alpha beta","focusable":true,
                    "actions":[{"text":"Copy","command":"client.copy","args":{"text":"button"}}]})
            });
            let rect = app.hit.panels["p"].text.lines[1].rect;
            panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), rect.x + 1, rect.y);
            panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), rect.x + 1, rect.y);
            assert_eq!(app.pstate["p"].sel, 1, "interactive text keeps row selection");
            assert_eq!(app.quit, command, "only the own command runs");
            assert!(app.copied.is_empty(), "body clicks do not run inline actions");
        }
    }

    #[tokio::test]
    async fn non_foldable_row_single_click_still_selects_and_runs() {
        for command in [false, true] {
            let mut item = json!({"text":"alpha beta"});
            if command { item["command"] = json!("client.quit"); }
            let mut app = foldable_click_app(item);
            let line = app.hit.panels["p"].text.lines[1].rect;
            panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), line.x + 1, line.y);
            panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), line.x + 1, line.y);
            assert_eq!(app.pstate["p"].sel, 1, "ordinary list rows still select, with or without a command");
            assert_eq!(app.quit, command);
            assert!(app.copied.is_empty());
        }
    }

    #[tokio::test]
    async fn panel_mouse_one_cell_jitter_is_a_click_not_a_selection() {
        for dx in [-1i16, 1] {
            let (mut app, _) = app();
            app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","items":[
                {"type":"text","focusable":true,"format":"markdown","text":"alpha beta\n\nsecond line"}
            ]}}}}));
            app.leaves = vec!["p".into()];
            draw_test_panel(&mut app);
            let end = (4 + dx) as u16;
            panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), 4, 1);
            panel_mouse(&mut app, MouseEventKind::Drag(MouseButton::Left), end, 1);
            assert!(!app.panel_selections["p"].range.dragged, "one column is pointer jitter");
            panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), end, 1);
            assert!(app.copied.is_empty(), "jitter must not send OSC 52");
            assert!(!app.panel_selections.contains_key("p"));
            assert_eq!(app.pstate["p"].sel, 0, "the click may select its row");
        }
    }

    #[tokio::test]
    async fn panel_mouse_two_columns_or_another_row_is_a_real_drag() {
        for (x, y, expected) in [(6, 1, "ha "), (2, 1, "lph"), (4, 2, "ha beta\nbeta")] {
            let (mut app, _) = app();
            app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","items":[
                {"type":"text","text":"alpha beta"}, {"type":"text","text":"beta"}
            ]}}}}));
            app.leaves = vec!["p".into()];
            draw_test_panel(&mut app);
            panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), 4, 1);
            panel_mouse(&mut app, MouseEventKind::Drag(MouseButton::Left), x, y);
            assert!(app.panel_selections["p"].range.dragged);
            panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), x, y);
            let selected = &app.panel_selections["p"];
            assert_eq!(selected.text.selected(&selected.range), expected);
            assert!(!app.copied.is_empty());
        }
    }

    #[tokio::test]
    async fn panel_mouse_focus_click_does_not_start_a_double_click() {
        let (mut app, _) = app();
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","items":[
            {"type":"text","text":"alpha vqro_setup-testing"}
        ]}}}}));
        app.leaves = vec!["q".into(), "p".into()];
        draw_test_panel(&mut app);
        app.hit.leaves.insert(0, ("q".into(), Rect::new(60, 0, 10, 12), Rect::new(61, 1, 8, 10)));
        assert_eq!(app.focus, 0);
        for count in 1..=3 {
            panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), 10, 1);
            panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), 10, 1);
            assert_eq!(app.focus, 1);
            if count < 3 {
                assert!(app.copied.is_empty(), "focus click + click is not a double-click");
            } else {
                let selected = &app.panel_selections["p"];
                assert_eq!(selected.range.unit, scrollback::Unit::Word);
                assert_eq!(selected.text.selected(&selected.range), "vqro_setup-testing");
                assert!(app.message.starts_with("copy: sent 18 characters"));
            }
        }
    }

    #[tokio::test]
    async fn multiclick_tests_do_not_depend_on_host_speed() {
        // A loaded host can take longer than the 400 ms double-click window between two simulated presses
        // (seen in gates at load 14-25); unit tests read a frozen input clock, so the second press still counts.
        let (mut app, _) = app();
        app.load(&json!({"epoch":"e","seq":1,"entries":{
            "view/p":{"value":{"kind":"panel","items":[{"type":"text","text":"alpha beta"}]}}
        }}));
        app.leaves = vec!["p".into()];
        draw_test_panel(&mut app);
        app.panel_mouse_press("p", "p", Position { x: 2, y: 1 }, MouseButton::Left, json!({}));
        panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), 2, 1);
        std::thread::sleep(std::time::Duration::from_millis(450)); // models the stalled host, not a wait for anything
        app.panel_mouse_press("p", "p", Position { x: 2, y: 1 }, MouseButton::Left, json!({}));
        assert_eq!(app.panel_selections["p"].range.unit, scrollback::Unit::Word);
    }

    #[tokio::test]
    async fn panel_mouse_multiclick_requires_the_same_panel_and_row() {
        let (mut app, _) = app();
        app.load(&json!({"epoch":"e","seq":1,"entries":{
            "view/p":{"value":{"kind":"panel","items":[{"type":"text","text":"alpha"},{"type":"text","text":"beta"}]}}
        }}));
        app.leaves = vec!["p".into()];
        draw_test_panel(&mut app);
        for (key, y) in [("p", 1), ("p", 2), ("@popup", 2)] {
            if key == "@popup" { app.hit.panels.insert(key.into(), panel::Hits { text: app.hit.panels["p"].text.clone(), ..Default::default() }); }
            app.panel_mouse_press(key, "p", Position { x: 2, y }, MouseButton::Left, json!({}));
            assert_eq!(app.panel_selections[key].range.unit, scrollback::Unit::Cell);
            panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), 2, y);
            assert!(app.copied.is_empty());
        }
    }

    #[tokio::test]
    async fn panel_mouse_selection_respects_copy_setting_and_clears_on_content_change() {
        let (mut app, _) = app();
        app.load(&json!({"epoch":"e","seq":1,"entries":{
            "doc/settings/tui":{"value":{"copy_on_select":false}},
            "view/p":{"value":{"kind":"panel","items":[{"type":"text","text":"alpha"},{"type":"text","text":"beta"}]}}
        }}));
        app.leaves = vec!["p".into()];
        draw_test_panel(&mut app);
        panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), 1, 1);
        panel_mouse(&mut app, MouseEventKind::Drag(MouseButton::Left), 4, 2);
        panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), 4, 2);
        assert!(app.message.is_empty());
        assert!(draw_test_panel(&mut app)[(1, 2)].modifier.contains(Modifier::REVERSED));
        app.on_event_record(&json!({"epoch":"e","seq":2,"type":"entries","data":{"changes":[{"key":"view/p","value":{"kind":"panel","items":[{"type":"text","text":"changed"}]},"version":2}]}}));
        draw_test_panel(&mut app);
        assert!(!app.panel_selections.contains_key("p"));
        assert!(app.copied.is_empty());
    }

    fn draw_test_workspace(app: &mut App) -> Buffer {
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(60, 12)).unwrap();
        terminal.draw(|f| app.draw(f)).unwrap();
        terminal.backend().buffer().clone()
    }

    #[tokio::test]
    async fn toolbar_prompt_click_is_not_consumed_by_selection_viewport_hold() {
        for popup in [false, true] {
            let (mut app, _) = app();
            app.load(&json!({"epoch":"e","seq":0,"entries":{
                "view/p":{"value":{"kind":"panel","toolbar":[{"type":"chips","chips":[
                    {"text":"Show: all","command":"client.none"},
                    {"text":"/","command":"client.copy","input":"Search the sidebar"}
                ]}],"items":[{"type":"text","text":"sidebar rows"}]}}
            }}));
            app.leaves = vec!["p".into()];
            if popup { app.overlay = Some(Overlay::Popup { view: "p".into(), width: 60, ctx: json!({}) }); }
            let draw = |app: &mut App| { if popup { draw_test_workspace(app) } else { draw_test_panel(app) } };
            draw(&mut app);
            let key = if popup { "@popup" } else { "p" };
            let rect = app.hit.panels[key].chips.iter().find(|(_, _, chip)| *chip == 1).unwrap().0;
            panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), rect.x, rect.y);
            // A real TUI can paint the pressed selection before mouse release. Holding that viewport must
            // not masquerade as wheel scrolling and swallow the chip's synthetic Enter activation.
            draw(&mut app);
            assert!(!app.pstate[key].manual_scroll, "holding a selection is not wheel input");
            panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), rect.x, rect.y);
            assert!(matches!(&app.overlay, Some(Overlay::Input { prompt, text, .. })
                if prompt == "Search the sidebar" && text.is_empty()), "the click must open the prompt, not just focus the chip");
            for c in "loose".chars() { app.on_key(KeyEvent::new(KeyCode::Char(c), KeyModifiers::NONE)); }
            assert!(matches!(&app.overlay, Some(Overlay::Input { text, .. }) if text == "loose"));
            app.on_key(KeyEvent::new(KeyCode::Enter, KeyModifiers::NONE));
            assert!(app.overlay.is_none());
            assert_eq!(app.copied, b"\x1b]52;c;bG9vc2U=\x07");
        }
    }

    fn live_selection_app() -> App {
        let (mut app, _) = app();
        app.load(&json!({"epoch":"e","seq":0,"entries":{
            "layout/main":{"value":{"view":"p"}},
            "view/p":{"value":{"kind":"panel","items":[
                {"type":"text","text":"Working","spinner":true},
                {"type":"text","text":"alpha beta"},
                {"type":"text","text":"gamma delta"},
                {"type":"text","text":"streaming 0"}
            ]}}
        }}));
        draw_test_workspace(&mut app);
        app
    }

    fn publish_selection_tail(app: &mut App, seq: u64, changed: bool) {
        app.on_event_record(&json!({"epoch":"e","seq":seq,"type":"view.content","data":{
            "view":"p","content":{"items":[
                {"type":"text","text":"Working","spinner":true},
                {"type":"text","text":if changed { "changed text" } else { "alpha beta" }},
                {"type":"text","text":"gamma delta"},
                {"type":"text","text":format!("streaming {seq}")}
            ]}
        }}));
    }

    #[tokio::test]
    async fn animation_does_not_patch_an_ordinary_overlay_over_a_marker() {
        let (mut app, _) = app();
        app.load(&json!({"epoch":"e","seq":0,"entries":{
            "layout/main":{"value":{"view":"p"}},"view/p":{"value":{"kind":"panel","items":[
                {"type":"text","text":"one"},{"type":"text","text":"two"},
                {"text":"group","expanded":true,"children":[{"type":"text","text":"Working","spinner":true}]}]}}
        }}));
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(60,12)).unwrap();
        terminal.draw(|f| app.draw(f)).unwrap();
        let (x,y) = app.hit.panels["p"].spinners[0];
        app.overlay = Some(Overlay::Menu {title:None,description:None,items:vec![Item::from_entry(&json!({"label":"⠋ literal","command":"client.none"}))],
            ctx:json!({}),sel:0,at:Position::new(x-2,y-1),query:String::new(),mouse:true});
        let before = terminal.draw(|f| app.draw(f)).unwrap().buffer.clone();
        assert_eq!(before[(x,y)].symbol(), "⠋");
        app.spinner.frame = 1;
        let animated = terminal.draw(|f| app.draw_spinner_frame(f,&before,0)).unwrap().buffer.clone();
        let expected = terminal.draw(|f| app.draw(f)).unwrap().buffer.clone();
        assert_eq!(animated, expected, "the overlay owns the covering literal glyph");
    }

    #[tokio::test]
    async fn due_toast_maintenance_precedes_animation_and_expires_on_a_fast_frame() {
        let mut app = live_selection_app();
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(60,12)).unwrap();
        app.toast = Some(("temporary".into(),None,std::time::Instant::now() + std::time::Duration::from_secs(4)));
        let before = terminal.draw(|f| app.draw(f)).unwrap().buffer.clone();
        let past = std::time::Instant::now() - std::time::Duration::from_secs(1);
        app.toast.as_mut().unwrap().2 = past;
        app.spinner.deadline = Some(past + std::time::Duration::from_millis(100));
        let (peer, mut incoming) = Peer::spawn(tokio::io::empty(), tokio::io::sink());
        let (_tx, mut messages) = mpsc::unbounded_channel();
        let (_tx, mut keys) = mpsc::unbounded_channel();
        let mut reconnecting = None;
        let input = next_input(&app,&mut incoming,&mut messages,&mut keys,&mut reconnecting,None).await.unwrap();
        drop(peer);
        assert!(matches!(input,UiInput::Tick), "past toast expiry cannot be postponed by another animation wakeup");
        app.spinner.frame = 1;
        terminal.draw(|f| app.draw_spinner_frame(f,&before,0)).unwrap();
        assert!(app.toast.is_none(), "expired maintenance invalidates animation-only reuse");
        assert!(app.maintenance_deadline().is_none(), "expiry retires the deadline, not just its pixels");
        let next = next_input(&app,&mut incoming,&mut messages,&mut keys,&mut reconnecting,None).await.unwrap();
        assert!(matches!(next,UiInput::Spinner), "the next wake is animation, not a repeated maintenance Tick");
    }

    #[tokio::test]
    async fn due_terminal_retry_invalidates_animation_only_reuse() {
        let (mut app, _) = app();
        app.load(&json!({"epoch":"e","seq":0,"entries":{
            "layout/main":{"value":{"split":"h","children":[{"view":"term"},{"view":"p"}]}},
            "view/term":{"value":{"kind":"terminal","resource":"r1"}},
            "view/p":{"value":{"kind":"panel","items":[{"type":"text","text":"Working","spinner":true}]}}
        }}));
        app.ws.resources.insert("r1".into(), json!({"id":"r1","state":"live","available":true}));
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(100,20)).unwrap();
        let before = terminal.draw(|f| app.draw(f)).unwrap().buffer.clone();
        let term = app.terms.get_mut("term").unwrap();
        term.stream = None; term.attaching = false; term.closed = Some("fixture".into());
        term.retry_at = Some(std::time::Instant::now() - std::time::Duration::from_secs(1));
        app.spinner.frame = 1;
        terminal.draw(|f| app.draw_spinner_frame(f,&before,0)).unwrap();
        assert!(app.terms["term"].attaching, "a due reattach must run despite continuous animation");
    }

    #[tokio::test]
    async fn spinner_only_popup_frames_do_not_remeasure_any_page() {
        let _fixture = crate::ui_model::panel_body::large_fixture();
        let (mut app, _) = app();
        let body = "Long **synthetic** reply with `code`. ".repeat(100);
        let items: Vec<_> = (0..240).map(|i| json!({"id":format!("r{i}"),"type":"message","body":body,"format":"markdown","look":"card"})).collect();
        app.load(&json!({"epoch":"e","seq":0,"entries":{
            "layout/main":{"value":{"view":"p"}},"view/p":{"value":{"kind":"panel","follow":true,"items":items,
                "toolbar":[{"id":"working","type":"text","text":"Working","spinner":true}]}}
        }}));
        app.overlay = Some(Overlay::Popup {view:"p".into(),width:100,ctx:json!({})});
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(120,36)).unwrap();
        let before = terminal.draw(|f| app.draw(f)).unwrap().buffer.clone();
        let previous_frame = app.spinner.frame;
        assert!(app.spinner.tick(app.spinner.deadline.unwrap()));
        crate::ui_model::panel_body::LAYOUTS.with(|n| n.set(0));
        let after = terminal.draw(|f| app.draw_spinner_frame(f, &before, previous_frame)).unwrap().buffer.clone();
        assert_eq!(crate::ui_model::panel_body::LAYOUTS.with(|n| n.get()), 0, "an animation-only frame must bypass popup sizing and all row layout");
        let changes = before.diff(&after);
        assert!(!changes.is_empty());
        assert!(changes.iter().all(|(_, _, cell)| cell.symbol() == crate::ui_model::spinner::FRAMES[app.spinner.frame]));
    }

    fn typing_samples(require_cached: bool) {
        use crate::ui_model::panel_body::LAYOUTS as COUNTER;
        let _fixture = crate::ui_model::panel_body::large_fixture();
        let paragraph = "A synthetic reply with **bold**, *emphasis*, `code`, and a [link](https://example.org). ".repeat(40);
        let body = format!("## Reply\n\n{paragraph}\n\n```rust\nfn example() {{ println!(\"synthetic\"); }}\n```\n\n| Name | Value |\n| --- | ---: |\n| alpha | 42 |\n| beta | 123 |\n");
        let mut items = Vec::new();
        for i in 0..240 {
            items.push(json!({"id":format!("reply-{i}"),"type":"message","title":"Assistant","body":body,"format":"markdown","look":"card"}));
            items.push(json!({"id":format!("tool-{i}"),"text":"Read synthetic source","detail":"0.1 s"}));
        }
        assert!((900_000..983_040).contains(&serde_json::to_string(&items).unwrap().len()));
        let prefill = "word ".repeat(23);
        items.push(json!({"id":"input","type":"composer","pin":"bottom","autofocus":true,"rows":8,"prefill":prefill}));
        let (mut app, _) = app();
        app.load(&json!({"epoch":"e","seq":0,"entries":{
            "layout/main":{"value":{"view":"p"}},"view/p":{"value":{"kind":"panel","follow":true,"items":items}}
        }}));
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(120,36)).unwrap();
        terminal.draw(|f| app.draw(f)).unwrap();
        assert_eq!(app.pstate["p"].editing.as_deref(), Some("input"));
        let mut typed = prefill;
        for (step, ch) in "abcdefghijklmnopqrstuvwx".chars().enumerate() {
            COUNTER.with(|n| n.set(0));
            let start = std::time::Instant::now();
            app.on_key(KeyEvent::new(KeyCode::Char(ch), KeyModifiers::NONE));
            let handled = start.elapsed();
            terminal.draw(|f| app.draw(f)).unwrap();
            let layouts = COUNTER.with(|n| n.get());
            eprintln!("typing step={step} total_ms={:.3} handler_ms={:.3} transcript_layouts={layouts}", start.elapsed().as_secs_f64()*1000., handled.as_secs_f64()*1000.);
            if require_cached { assert_eq!(layouts, 0, "a draft key cannot relayout the transcript"); }
            typed.push(ch);
            assert_eq!(app.pstate["p"].composers["input"].editor.string(), typed);
        }
        let width = app.hit.panels["p"].composers[0].0.width as usize;
        assert!(app.pstate["p"].composers["input"].editor.layout(width).rows.len() > 1, "the fixture crosses a soft-wrap boundary");
    }

    #[tokio::test]
    async fn typing_keys_leave_transcript_layouts_cached() { typing_samples(true); }

    #[tokio::test]
    #[ignore = "release diagnostic: per-key client work, not a wall-clock gate"]
    async fn typing_release_measurement() { typing_samples(false); }

    #[tokio::test]
    async fn live_selection_layout_work_is_bounded_by_visible_rows() {
        let _fixture = crate::ui_model::panel_body::large_fixture();
        let body = "Long **synthetic** reply with `code`. ".repeat(100);
        let mut items: Vec<Value> = (0..240).map(|i| json!({"id":format!("reply-{i}"),"type":"message",
            "title":"Assistant","body":body,"format":"markdown","look":"card"})).collect();
        let (mut app, _) = app();
        app.load(&json!({"epoch":"e","seq":0,"entries":{
            "layout/main":{"value":{"view":"p"}},
            "view/p":{"value":{"kind":"panel","follow":true,"items":items}}
        }}));
        let draw = |app: &mut App| {
            let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(120, 36)).unwrap();
            terminal.draw(|f| app.draw(f)).unwrap();
        };
        draw(&mut app);
        let line = app.hit.panels["p"].text.lines[2].rect;
        panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), line.x, line.y);
        panel_mouse(&mut app, MouseEventKind::Drag(MouseButton::Left), line.x + 4, line.y);
        for seq in 1..=8 {
            crate::ui_model::panel_body::LAYOUTS.with(|n| n.set(0));
            items[0]["body"] = json!(format!("{seq:04} {body}"));
            let start = std::time::Instant::now();
            app.on_event_record(&json!({"epoch":"e","seq":seq,"type":"view.content","data":{
                "view":"p","content":{"items":items}
            }}));
            draw(&mut app);
            let layouts = crate::ui_model::panel_body::LAYOUTS.with(|n| n.get());
            eprintln!("selection step={seq} ms={:.3} layouts={layouts}", start.elapsed().as_secs_f64()*1000.);
            assert!(layouts <= 2, "unchanged offscreen bodies were laid out again: {layouts}");
            assert!(app.panel_selections.contains_key("p"));
        }
    }

    #[tokio::test]
    async fn live_selection_drag_survives_spinner_and_unrelated_publishes() {
        let mut app = live_selection_app();
        let line = app.hit.panels["p"].text.lines[1].rect;
        panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), line.x, line.y);
        // Updates must preserve even the press, before the first drag event arrives.
        for seq in 1..=4 {
            assert!(app.spinner.tick(app.spinner.deadline.unwrap()));
            draw_test_workspace(&mut app);
            publish_selection_tail(&mut app, seq, false);
            draw_test_workspace(&mut app);
            assert!(app.panel_selections.contains_key("p"), "live publish cancelled the press/drag");
            panel_mouse(&mut app, MouseEventKind::Drag(MouseButton::Left), line.x + 3, line.y + 1);
        }
        panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), line.x + 3, line.y + 1);
        assert_eq!(app.copied, b"\x1b]52;c;YWxwaGEgYmV0YQpnYW1t\x07");
        let selected = &app.panel_selections["p"];
        assert_eq!(selected.text.selected(&selected.range), "alpha beta\ngamm");
    }

    #[tokio::test]
    async fn live_selection_survives_an_unrelated_row_growing_above_it() {
        let mut app = live_selection_app();
        let line = app.hit.panels["p"].text.lines[1].rect;
        panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), line.x, line.y);
        panel_mouse(&mut app, MouseEventKind::Drag(MouseButton::Left), line.x + 3, line.y + 1);
        app.on_event_record(&json!({"epoch":"e","seq":1,"type":"view.content","data":{
            "view":"p","content":{"items":[
                {"type":"text","text":"Working\nmore status","wrap":true,"spinner":true},
                {"type":"text","text":"alpha beta"},
                {"type":"text","text":"gamma delta"},
                {"type":"text","text":"streaming 1"}
            ]}
        }}));
        draw_test_workspace(&mut app);
        let selected = app.panel_selections.get("p").expect("an unrelated row grew above the selection");
        assert_eq!(selected.text.selected(&selected.range), "alpha beta\ngamm");
        assert_eq!(selected.text.lines[selected.range.anchor.row].rect.y, line.y + 1);
        panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), line.x + 3, line.y + 1);
        assert_eq!(app.copied, b"\x1b]52;c;YWxwaGEgYmV0YQpnYW1t\x07");
    }

    #[tokio::test]
    async fn live_selection_drag_extends_into_fresh_text_without_waiting_for_redraw() {
        let mut app = live_selection_app();
        let line = app.hit.panels["p"].text.lines[1].rect;
        panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), line.x, line.y);
        publish_selection_tail(&mut app, 1, false);
        panel_mouse(&mut app, MouseEventKind::Drag(MouseButton::Left), line.x + 10, line.y + 2);
        panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), line.x + 10, line.y + 2);
        let text = "alpha beta\ngamma delta\nstreaming 1";
        assert_eq!(app.copied, format!("\x1b]52;c;{}\x07", B64.encode(text)).as_bytes());
    }

    #[tokio::test]
    async fn live_selection_multiclick_survives_updates_and_spinner_row_animation() {
        for row in [0, 1] {
            let mut app = live_selection_app();
            let line = app.hit.panels["p"].text.lines[row].rect;
            for count in 1..=3 {
                panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), line.x + 3, line.y);
                panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), line.x + 3, line.y);
                if count == 1 { continue; }
                let before = app.panel_selections["p"].clone();
                assert!(app.spinner.tick(app.spinner.deadline.unwrap()));
                draw_test_workspace(&mut app);
                publish_selection_tail(&mut app, count, false);
                draw_test_workspace(&mut app);
                let selected = app.panel_selections.get("p").expect("word/line selection ended on an unrelated update");
                assert_eq!(selected.range.unit, before.range.unit);
                assert_eq!(selected.text.selected(&selected.range), before.text.selected(&before.range));
            }
        }
    }

    #[tokio::test]
    async fn live_selection_changed_row_ends_with_notice_even_before_redraw() {
        for redraw in [false, true] {
            let mut app = live_selection_app();
            let line = app.hit.panels["p"].text.lines[1].rect;
            panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), line.x, line.y);
            panel_mouse(&mut app, MouseEventKind::Drag(MouseButton::Left), line.x + 3, line.y + 1);
            publish_selection_tail(&mut app, 1, true);
            if redraw { draw_test_workspace(&mut app); }
            assert!(!app.panel_selections.contains_key("p"));
            assert_eq!(app.message, "selection ended: the text changed");
            assert!(app.panel_press.is_some(), "release must not activate a replacement row");
            panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), line.x + 3, line.y + 1);
            assert!(app.copied.is_empty());
            assert_eq!(app.message, "selection ended: the text changed");
        }
    }

    #[tokio::test]
    async fn live_selection_tail_growth_does_not_scroll_selected_text() {
        let mut app = live_selection_app();
        app.ws.entries.get_mut("view/p").unwrap()["follow"] = json!(true);
        app.invalidate_panel("p");
        draw_test_workspace(&mut app);
        let line = app.hit.panels["p"].text.lines[1].rect;
        panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), line.x, line.y);
        panel_mouse(&mut app, MouseEventKind::Drag(MouseButton::Left), line.x + 3, line.y + 1);
        let mut items = app.ws.entries["view/p"]["items"].as_array().unwrap().clone();
        items.extend((0..30).map(|n| json!({"type":"text","text":format!("new transcript row {n}")})));
        app.on_event_record(&json!({"epoch":"e","seq":1,"type":"view.content","data":{"view":"p","content":{"items":items}}}));
        assert!(app.panel_selections.contains_key("p"), "tail growth must not cancel the drag before redraw");
        draw_test_workspace(&mut app);
        assert!(app.panel_selections.contains_key("p"), "the following viewport must stay put");
        panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), line.x + 3, line.y + 1);
        assert_eq!(app.copied, b"\x1b]52;c;YWxwaGEgYmV0YQpnYW1t\x07");
    }

    #[tokio::test]
    async fn spinner_clock_follows_only_cells_visible_in_the_final_frame() {
        let (mut app, _) = app();
        app.load(&json!({"epoch":"e","seq":0,"entries":{
            "workspace/active":{"value":{"layout":"main"}},
            "layout/main":{"value":{"view":"p"}},
            "view/p":{"value":{"kind":"panel","items":[{"type":"text","text":"Working","spinner":true}]}},
            "view/idle":{"value":{"kind":"panel","items":[{"text":"Idle"}]}}
        }}));
        let first = draw_test_workspace(&mut app);
        assert!(app.spinner.deadline.is_some());
        let frame = app.spinner.frame;
        let deadline = app.spinner.deadline;
        assert_eq!(draw_test_workspace(&mut app), first, "redraws alone never advance frames");
        assert_eq!(app.spinner.frame, frame);
        assert_eq!(app.spinner.deadline, deadline);
        assert!(app.spinner.tick(deadline.unwrap()));
        assert_ne!(draw_test_workspace(&mut app), first, "client tick advances glyph without any publication");
        app.pstate.get_mut("p").unwrap().filter = "not present".into();
        draw_test_workspace(&mut app);
        assert!(app.spinner.deadline.is_none(), "filtered spinner has no timer");
        app.pstate.get_mut("p").unwrap().filter.clear();
        draw_test_workspace(&mut app);
        assert!(app.spinner.deadline.is_some());
        replace_test_layout(&mut app, 1, "idle");
        draw_test_workspace(&mut app);
        assert!(app.spinner.deadline.is_none(), "hidden pane has no timer");
    }

    fn replace_test_layout(app: &mut App, seq: u64, view: &str) {
        app.on_event_record(&json!({"epoch":"e","seq":seq,"type":"entries","data":{"changes":[
            {"key":"layout/main","value":{"view":view},"version":seq}
        ]}}));
    }

    #[tokio::test]
    async fn panel_mouse_layout_replacement_cancels_drag_without_copy_or_activation() {
        for redraw in [true, false] {
            let (mut app, _) = app();
            app.load(&json!({"epoch":"e","seq":1,"entries":{
                "layout/main":{"value":{"view":"p"}},
                "view/p":{"value":{"kind":"panel","items":[{"text":"old text","command":"client.copy","args":{"text":"old activation"}}]}},
                "view/q":{"value":{"kind":"panel","items":[{"text":"new text","command":"client.copy","args":{"text":"new activation"}}]}}
            }}));
            draw_test_workspace(&mut app);
            let line = app.hit.panels["p"].text.lines[0].rect;
            panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), line.x, line.y);
            panel_mouse(&mut app, MouseEventKind::Drag(MouseButton::Left), line.x + 3, line.y);
            replace_test_layout(&mut app, 2, "q");
            if redraw {
                draw_test_workspace(&mut app);
                assert_eq!(app.leaves, ["q"]);
                assert!(!app.panel_selections.contains_key("p"));
                assert!(app.panel_press.is_some(), "cancelled release must still be consumed");
            } else {
                // Independently exercise release-time validation of the current panel hit map.
                app.hit.panels.remove("p");
            }
            let message = app.message.clone();
            panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), line.x + 3, line.y);
            assert!(app.copied.is_empty(), "hidden panel text or a row command reached OSC 52");
            assert_eq!(app.message, message, "release must not activate either row");
            assert!(app.panel_press.is_none());
        }
    }

    #[tokio::test]
    async fn panel_mouse_hide_and_show_never_restores_an_old_highlight() {
        let (mut app, _) = app();
        app.load(&json!({"epoch":"e","seq":1,"entries":{
            "layout/main":{"value":{"view":"p"}},
            "view/p":{"value":{"kind":"panel","items":[{"type":"text","text":"old text"}]}},
            "view/q":{"value":{"kind":"panel","items":[{"type":"text","text":"new text"}]}}
        }}));
        let before = draw_test_workspace(&mut app);
        let line = app.hit.panels["p"].text.lines[0].rect;
        panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), line.x, line.y);
        panel_mouse(&mut app, MouseEventKind::Drag(MouseButton::Left), line.x + 3, line.y);
        panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), line.x + 3, line.y);
        assert_ne!(draw_test_workspace(&mut app)[(line.x, line.y)].modifier, before[(line.x, line.y)].modifier);
        replace_test_layout(&mut app, 2, "q");
        draw_test_workspace(&mut app);
        replace_test_layout(&mut app, 3, "p");
        let shown = draw_test_workspace(&mut app);
        assert!(!app.panel_selections.contains_key("p"));
        assert_eq!(shown[(line.x, line.y)].modifier, before[(line.x, line.y)].modifier);
    }

    #[tokio::test]
    async fn panel_mouse_double_triple_clicks_and_cancelled_gestures() {
        let (mut app, _) = app();
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","items":[{"type":"text","text":"alpha beta"}]}}}}));
        app.leaves = vec!["p".into()];
        draw_test_panel(&mut app);
        for count in 1..=3 {
            panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), 8, 1);
            panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), 8, 1);
            match count {
                1 => assert!(app.copied.is_empty()),
                2 => assert_eq!(app.copied, b"\x1b]52;c;YmV0YQ==\x07"),
                _ => assert_eq!(app.copied, b"\x1b]52;c;YWxwaGEgYmV0YQ==\x07"),
            }
        }
        app.last_panel_press = None;
        app.copied.clear();
        panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), 1, 1);
        // A synthetic motion in the same cell is still just a click.
        panel_mouse(&mut app, MouseEventKind::Drag(MouseButton::Left), 1, 1);
        assert!(!app.panel_selections["p"].range.dragged);
        panel_mouse(&mut app, MouseEventKind::Drag(MouseButton::Left), 4, 1);
        app.on_event_record(&json!({"epoch":"e","seq":2,"type":"entries","data":{"changes":[{"key":"view/p","value":{"kind":"panel","items":[{"text":"new","command":"client.copy","args":{"text":"must not activate"}}]},"version":2}]}}));
        panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), 4, 1);
        assert!(app.copied.is_empty(), "content changing mid-drag cancels both copying and activation");
    }

    #[tokio::test]
    async fn panel_mouse_popup_replacement_starts_a_fresh_click_sequence() {
        let (mut app, _) = app();
        app.load(&json!({"epoch":"e","seq":1,"entries":{
            "view/a":{"value":{"kind":"panel","items":[{"type":"text","text":"alpha token"}]}},
            "view/b":{"value":{"kind":"panel","items":[{"type":"text","text":"bravo token"}]}}
        }}));
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(80, 24)).unwrap();
        for view in ["a", "b"] {
            app.open_popup(view.into(), 50, json!({}), None);
            terminal.draw(|f| app.draw_popup(f, Rect::new(0, 0, 80, 24), &Palette::default(), &Icons::new(None, false), view, 50)).unwrap();
            let line = app.hit.panels["@popup"].text.lines[0].rect;
            panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), line.x + 1, line.y);
            assert_eq!(app.panel_selections["@popup"].range.unit, scrollback::Unit::Cell, "a different popup view owns a new gesture");
            panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), line.x + 1, line.y);
            assert!(app.copied.is_empty(), "first click in popup {view} must not copy");
        }
        let line = app.hit.panels["@popup"].text.lines[0].rect;
        panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), line.x + 1, line.y);
        panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), line.x + 1, line.y);
        assert_eq!(app.copied, b"\x1b]52;c;YnJhdm8=\x07", "same-popup double click still copies bravo");
    }

    #[tokio::test]
    async fn panel_mouse_list_and_detail_own_separate_click_sequences() {
        let (mut app, _) = app();
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","list_detail":{"requires":["list_detail"]},"items":[
            {"text":"list alpha","detail_panel":{"items":[{"type":"text","text":"detail beta"}]}}
        ]}}}}));
        app.leaves = vec!["p".into()];
        draw_test_panel(&mut app);
        let list = app.hit.panels["p"].text.lines[0].rect;
        let detail = app.hit.panels["p"].detail.as_ref().unwrap().text.lines[0].rect;
        let x = list.x + 1; // Both text maps' first row, at exactly the same screen column.
        assert!(detail.contains(Position { x, y: detail.y }));
        for line in [list, detail] {
            panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), x, line.y);
            assert_eq!(app.panel_selections["p"].range.unit, scrollback::Unit::Cell, "list/detail switch starts a fresh click sequence");
            panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), x, line.y);
            assert!(app.copied.is_empty());
        }
        panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), x, detail.y);
        panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), x, detail.y);
        assert_eq!(app.copied, b"\x1b]52;c;ZGV0YWls\x07", "same-detail double click still copies detail");
    }

    #[tokio::test]
    async fn panel_mouse_popup_and_detail_text_use_their_own_cells() {
        let (mut app, _) = app();
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","list_detail":{"requires":["list_detail"]},"items":[
            {"text":"list row","detail_panel":{"items":[{"type":"text","text":"detail alpha"},{"type":"text","text":"detail beta"}]}}
        ]}}}}));
        app.leaves = vec!["p".into()];
        draw_test_panel(&mut app);
        let text = app.hit.panels["p"].detail.as_ref().unwrap().text.clone();
        let start = text.lines[0].rect;
        let end = text.lines[1].rect;
        panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), start.x, start.y);
        panel_mouse(&mut app, MouseEventKind::Drag(MouseButton::Left), end.x + 10, end.y);
        draw_test_panel(&mut app);
        panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), end.x + 10, end.y);
        assert_eq!(app.panel_selections["p"].text.selected(&app.panel_selections["p"].range), "detail alpha\ndetail beta");
        assert!(app.message.starts_with("copy: sent 24 characters"), "{}", app.message);
        app.overlay = Some(Overlay::Popup { view: "p".into(), width: 50, ctx: json!({}) });
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(80, 24)).unwrap();
        terminal.draw(|f| app.draw_popup(f, Rect::new(0, 0, 80, 24), &Palette::default(), &Icons::new(None, false), "p", 50)).unwrap();
        let text = app.hit.panels["@popup"].text.clone();
        let line = text.lines[0].rect;
        panel_mouse(&mut app, MouseEventKind::Down(MouseButton::Left), line.x, line.y);
        panel_mouse(&mut app, MouseEventKind::Drag(MouseButton::Left), line.x + 7, line.y);
        panel_mouse(&mut app, MouseEventKind::Up(MouseButton::Left), line.x + 7, line.y);
        assert!(app.message.starts_with("copy: sent 8 characters"), "{}", app.message);
        assert!(app.panel_selections.contains_key("@popup"));
    }

    #[tokio::test]
    async fn terminal_selection_scroll_mode_and_search() {
        let (mut app, _) = app();
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/v":{"value":{"kind":"terminal","resource":"r1"}}},"resources":[{"id":"r1","kind":"terminal","state":"live"}]}));
        let mut emu = Emulator::new(20, 3, 100);
        emu.process(b"one alpha\r\ntwo /tmp/x.log\r\nthree alpha\r\nfour\r\nfive alpha");
        app.terms.insert("v".into(), Term { resource: "r1".into(), stream: None, emu, size: (20, 3), attaching: false, attachment: 0, closed: None, retry_at: None, modes: Default::default() });
        app.leaves = vec!["v".into()];
        let inner = Rect::new(1, 1, 20, 3);
        app.hit.leaves = vec![("v".into(), Rect::new(0, 0, 22, 5), inner)];
        let at = |x: u16, y: u16| Position { x: inner.x + x, y: inner.y + y };
        // Screen rows now: three alpha / four / five alpha (rows 2-4; rows 0-1 in the scrollback).
        app.selection_press("v", at(0, 0));
        app.selection_drag("v", at(3, 1));
        app.selection_release("v");
        assert!(app.message.starts_with("copy: sent 16 characters"), "{}", app.message);
        assert_eq!(app.selection_text("v").as_deref(), Some("three alpha\nfour"));
        // A click clears it; a double click selects a word (a path stays whole), a triple click the line.
        app.last_press = None;
        app.selection_press("v", at(2, 1)); app.selection_release("v");
        assert!(!app.selections.contains_key("v"));
        app.last_press = None;
        app.run_command("client.scroll", json!({}), json!({}), None);
        assert!(app.message.starts_with("scroll ↑0 of 2"), "{}", app.message);
        app.on_key(KeyEvent::new(KeyCode::Char('g'), KeyModifiers::NONE));
        assert_eq!(app.terms["v"].emu.scroll_offset(), 2, "g: the oldest line");
        app.selection_press("v", at(6, 1)); app.selection_press("v", at(6, 1)); app.selection_release("v");
        assert_eq!(app.selection_text("v").as_deref(), Some("/tmp/x.log"));
        app.selection_press("v", at(6, 1)); app.selection_release("v");
        assert_eq!(app.selection_text("v").as_deref(), Some("two /tmp/x.log"), "third press: the line");
        // Search from the bottom up: the nearest match first, n goes further up, N back down.
        app.on_key(KeyEvent::new(KeyCode::Char('G'), KeyModifiers::NONE));
        app.on_key(KeyEvent::new(KeyCode::Char('/'), KeyModifiers::NONE));
        for c in "ALPHA".chars() { app.on_key(KeyEvent::new(KeyCode::Char(c), KeyModifiers::SHIFT)); }
        assert_eq!(app.message, "/ALPHA  1 of 3  n/N");
        app.on_key(KeyEvent::new(KeyCode::Enter, KeyModifiers::NONE));
        app.on_key(KeyEvent::new(KeyCode::Char('n'), KeyModifiers::NONE));
        app.on_key(KeyEvent::new(KeyCode::Char('n'), KeyModifiers::NONE));
        assert!(app.message.contains("/ALPHA  3 of 3"), "{}", app.message);
        assert_eq!(app.terms["v"].emu.scroll_offset(), 2, "the oldest match is in view");
        // A resize (an engine may reflow, so row numbers hold only between resizes) drops the selection and finds
        // the search's matches again.
        assert!(app.selections.contains_key("v"));
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(30, 6)).unwrap();
        terminal.draw(|f| { app.draw_view(f, "v", Rect::new(0, 0, 30, 6), true, &Palette::default(), &Icons::new(None, false)); }).unwrap();
        assert_eq!(app.terms["v"].size, (28, 4));
        assert!(!app.selections.contains_key("v"), "the selection is dropped on a resize");
        assert_eq!(app.scroll_mode.as_ref().map(|m| m.hits.len()), Some(3), "the matches are found again");
        app.on_key(KeyEvent::new(KeyCode::Esc, KeyModifiers::NONE));
        assert!(app.scroll_mode.is_none());
        assert_eq!(app.terms["v"].emu.scroll_offset(), 0, "leaving returns to the live screen");
        // The setting is bounded.
        app.ws.entries.insert("doc/settings/tui".into(), json!({"scrollback_lines": 10_000_000}));
        assert_eq!(app.scrollback_lines(), 20_000);
    }

    #[tokio::test]
    async fn a_popup_reply_before_its_view_waits_for_the_entries_event() {
        let (mut app, _) = app();
        app.load(&json!({"epoch":"e","seq":1,"entries":{}}));
        // The reply arrives first: the view is unknown, so it waits instead of being refused.
        app.on_msg(Msg::Popup { view: "req".into(), width: 50, ctx: json!({}), reveal: None });
        assert!(app.overlay.is_none());
        assert_eq!(app.message, "opening req…");
        app.on_event_record(&json!({"epoch":"e","seq":2,"type":"entries","data":{"changes":[{"key":"view/req","value":{"kind":"panel","items":[{"text":"answer?"}]},"version":1}]}}));
        assert!(matches!(&app.overlay, Some(Overlay::Popup { view, .. }) if view == "req"), "opened when its view arrived");
        assert!(!app.message.starts_with("opening"), "{}", app.message);
        // A view that never comes: past the wait, the next event or input says so and opens nothing.
        app.overlay = None;
        app.on_msg(Msg::Popup { view: "never".into(), width: 50, ctx: json!({}), reveal: None });
        app.pending_popup.as_mut().unwrap().3 = std::time::Instant::now();
        app.on_event(Event::FocusGained);
        assert!(app.pending_popup.is_none() && app.overlay.is_none());
        assert_eq!(app.message, "popup: no view never");
        // Asked again for the popup already open (a late reply): the user's filter and place in it stay.
        app.on_msg(Msg::Popup { view: "req".into(), width: 50, ctx: json!({}), reveal: None });
        app.pstate.get_mut("@popup").unwrap().filter = "ans".into();
        app.on_msg(Msg::Popup { view: "req".into(), width: 60, ctx: json!({}), reveal: None });
        assert_eq!(app.pstate["@popup"].filter, "ans");
    }

    #[tokio::test]
    async fn a_composer_grows_with_its_draft_and_names_the_new_line_key_that_works() {
        let (mut app, _) = app();
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","items":[
            {"text":"conversation"},{"type":"composer","id":"c","text":"Message","rows":5,"pin":"bottom","command":"x"}]}}}}));
        app.leaves = vec!["p".into()];
        let draw = |app: &mut App| {
            let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(70, 24)).unwrap();
            let mut out = Vec::new();
            terminal.draw(|f| { app.draw_view(f, "p", Rect::new(0, 0, 70, 24), true, &Palette::default(), &Icons::new(None, false));
                let b = f.buffer_mut(); out = (0..24).map(|y| (0..70).map(|x| b[(x, y)].symbol().to_string()).collect::<String>()).collect(); }).unwrap();
            out
        };
        let composer_rows = |app: &App| app.hit.panels["p"].rows.iter().find(|(_, i)| *i == 1).unwrap().0.height;
        keys::set_shift_enter_reported(false);
        let screen = draw(&mut app);
        assert_eq!(composer_rows(&app), 1, "an empty composer is one line: {screen:#?}");
        assert!(!screen.iter().any(|l| l.contains("Enter send")), "no key hint while not editing");
        app.pstate.get_mut("p").unwrap().editing = Some("c".into());
        let screen = draw(&mut app);
        assert!(screen.iter().any(|l| l.contains("Alt-Enter new line")));
        let st = app.pstate.get_mut("p").unwrap();
        st.composers.entry("c".into()).or_insert_with(|| crate::ui_model::composer::Composer::new(&json!({"type":"composer"}))).editor =
            crate::ui_model::composer::Editor::new("one\ntwo\nthree", None, None);
        keys::set_shift_enter_reported(true);
        let screen = draw(&mut app);
        assert_eq!(composer_rows(&app), 3, "it grows with the draft: {screen:#?}");
        assert!(screen.iter().any(|l| l.contains("Shift-Enter new line")), "the terminal reports Shift-Enter");
        st_cap(&mut app);
        keys::set_shift_enter_reported(false);
    }

    /// A draft longer than `rows` stops growing at `rows`.
    fn st_cap(app: &mut App) {
        let st = app.pstate.get_mut("p").unwrap();
        st.composers.get_mut("c").unwrap().editor = crate::ui_model::composer::Editor::new("1\n2\n3\n4\n5\n6\n7", None, None);
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(70, 24)).unwrap();
        terminal.draw(|f| { app.draw_view(f, "p", Rect::new(0, 0, 70, 24), true, &Palette::default(), &Icons::new(None, false)); }).unwrap();
        let text = app.hit.panels["p"].rows.iter().find(|(_, i)| *i == 1).unwrap().0;
        assert_eq!(text.height, 5);
        let b = terminal.backend().buffer();
        let visible = (text.y..text.bottom()).map(|y| (text.x + 1..text.right()).map(|x| b[(x, y)].symbol()).collect::<String>().trim().to_string()).collect::<Vec<_>>();
        assert_eq!(visible, ["3", "4", "5", "6", "7"], "the capped editor keeps its cursor/end visible");
    }

    #[tokio::test]
    async fn the_engine_setting_switches_open_panes_and_reports_a_fallback_once() {
        let (mut app, _) = app();
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/t":{"value":{"kind":"terminal","resource":"r1"}}},
            "resources":[{"id":"r1","kind":"terminal","state":"live","argv":["/bin/sh"]}]}));
        app.leaves = vec!["t".into()];
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(40, 8)).unwrap();
        let mut draw = |app: &mut App| { terminal.draw(|f| { app.draw_view(f, "t", Rect::new(0, 0, 40, 8), true, &Palette::default(), &Icons::new(None, false)); }).unwrap(); };
        emulator::FAIL_START.with(|f| f.set(Some(emulator::EngineKind::Libghostty)));
        draw(&mut app);
        assert_eq!(app.terms["t"].emu.engine(), emulator::EngineKind::Vt100);
        app.terms.get_mut("t").unwrap().attaching = false;
        app.ws.entries.insert("doc/settings/tui".into(), json!({"terminal_engine": "libghostty"}));
        draw(&mut app);
        assert_eq!(app.terms["t"].emu.wanted(), emulator::EngineKind::Libghostty, "an open pane switches");
        assert!(app.message.starts_with("terminal engine libghostty: "), "{}", app.message);
        app.message.clear();
        app.terms.get_mut("t").unwrap().attaching = false;
        draw(&mut app);
        assert!(app.message.is_empty(), "each fallback reason is reported once");
        emulator::FAIL_START.with(|f| f.set(None));
        // A name this client doesn't know (a newer engine, a typo) uses the default and says so.
        app.ws.entries.insert("doc/settings/tui".into(), json!({"terminal_engine": "alacritty"}));
        app.terms.get_mut("t").unwrap().attaching = false;
        draw(&mut app);
        assert!(app.message.contains("\"alacritty\" is not built into this client"), "{}", app.message);
        assert_eq!(app.terms["t"].emu.wanted(), emulator::EngineKind::DEFAULT);
    }

    #[tokio::test]
    async fn agent_panes_scroll_by_wheel_and_page_keys_while_the_composer_has_the_keys() {
        let (mut app, _) = app();
        let mut items: Vec<Value> = (0..60).map(|i| json!({"type":"text","wrap":true,"text":format!("message {i}")})).collect();
        items.push(json!({"type":"composer","id":"c","text":"Message","pin":"bottom","autofocus":true,"command":"x"}));
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","follow":true,"items":items}}}}));
        app.leaves = vec!["p".into()];
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(40, 16)).unwrap();
        let mut draw = |app: &mut App| -> String {
            let mut out = String::new();
            terminal.draw(|f| { app.draw_view(f, "p", Rect::new(0, 0, 40, 16), true, &Palette::default(), &Icons::new(None, false));
                let b = f.buffer_mut(); out = (0..16).map(|y| (0..40).map(|x| b[(x, y)].symbol().to_string()).collect::<String>() + "\n").collect(); }).unwrap();
            out
        };
        draw(&mut app);
        app.pstate.get_mut("p").unwrap().editing = Some("c".into());  // typing in the composer (autofocus)
        let screen = draw(&mut app);
        assert!(screen.contains("message 59"), "following: the newest message shows\n{screen}");
        // The wheel scrolls the conversation even though the composer has the keys.
        for _ in 0..5 { app.panel_scroll("p", "p", Position { x: 5, y: 3 }, true, json!({})); }
        let screen = draw(&mut app);
        assert!(!screen.contains("message 59") && app.pstate["p"].editing.is_some(), "scrolled back, still typing\n{screen}");
        // PgUp/PgDn while typing scroll it too.
        let top = app.pstate["p"].top;
        app.panel_key("p", "p", KeyEvent::new(KeyCode::PageUp, KeyModifiers::NONE), json!({}));
        draw(&mut app);
        assert!(app.pstate["p"].top < top, "PgUp scrolls up while typing");
        // Back down to the end: following resumes.
        for _ in 0..40 { app.panel_scroll("p", "p", Position { x: 5, y: 3 }, false, json!({})); }
        draw(&mut app);
        assert!(!app.pstate["p"].manual_scroll, "at the end it follows again");
        assert!(draw(&mut app).contains("message 59"));
    }

    #[tokio::test]
    async fn reveal_opens_collapsed_table_and_folded_ancestors_without_changing_unknown_targets() {
        let (mut app, _) = app();
        app.ws.entries.insert("view/content".into(), json!({"kind":"panel","items":[
            {"id":"folded","text":"Folded","fold":1,"children":[
                {"id":"table","text":"Thinking","child_table":{"columns":[{"width":12}]},"children":[
                    {"id":"target","text":"Target","columns":["Target"]}]}]},
            {"id":"other","text":"Other"}]}));
        let st = app.pstate.entry("pane".into()).or_default();
        st.sel = 1; st.top = 8; st.manual_scroll = true;
        st.open.insert("folded".into(), false);
        let ctx = json!({"panel":"pane","panel_view":"content"});
        app.run_command("client.panel", json!({"action":"reveal","row":"missing"}), ctx.clone(), None);
        let st = &app.pstate["pane"];
        assert_eq!((st.sel, st.top, st.manual_scroll), (1, 8, true));
        assert_eq!(st.open.len(), 1);
        assert_eq!(st.open["folded"], false);
        assert!(app.message.contains("missing"));
        app.run_command("client.panel", json!({"action":"reveal","row":"target"}), ctx, None);
        let st = &app.pstate["pane"];
        assert_eq!(st.open.get("folded"), Some(&true));
        assert_eq!(st.open.get("table"), Some(&true));
        assert_eq!(panel::rows(&app.panel_value("content"), st)[st.sel].id, "target");
        assert!(!st.manual_scroll);
    }

    #[tokio::test]
    async fn reveal_targets_shown_panels_detail_and_immediate_or_pending_popups() {
        for late in [false, true] {
            let (a, b) = tokio::io::duplex(1 << 16);
            let (ar, aw) = tokio::io::split(a); let (br, bw) = tokio::io::split(b);
            let (client, _) = Peer::spawn(ar, aw); let (server, mut incoming) = Peer::spawn(br, bw);
            let (tx, mut rx) = mpsc::unbounded_channel();
            let mut app = App::new(client, tx);
            app.load(&json!({"epoch":"e","seq":0,"entries":{}}));
            let view = "agents-thinking-rid";
            let value = json!({"kind":"panel","items":[{"id":"g","text":"Group","children":[{"id":"th:step:1","text":"Target"}]}]});
            if !late { app.ws.entries.insert(format!("view/{view}"), value.clone()); }
            app.run_command("agents.thinking", json!({}), json!({}), None);
            let request = tokio::time::timeout(std::time::Duration::from_secs(5), incoming.recv()).await.unwrap().unwrap();
            let Incoming::Request { id, method, .. } = request else { panic!("expected command request") };
            assert_eq!(method, "command.invoke");
            server.respond(id, Ok(json!({"client":{"popup":{"view":view,"reveal":"th:step:1"}}})));
            let reply = tokio::time::timeout(std::time::Duration::from_secs(5), rx.recv()).await.unwrap().unwrap();
            assert!(matches!(reply, Msg::ControlCommandReply { .. })); app.on_msg(reply);
            if late {
                assert!(app.pending_popup.is_some());
                app.on_event_record(&json!({"epoch":"e","seq":1,"type":"entries","data":{"changes":[{"key":format!("view/{view}"),"value":value,"version":1}]}}));
                assert!(app.pending_popup.is_none(), "the entries event opened the requested popup");
            }
            let st = &app.pstate["@popup"];
            assert_eq!(panel::rows(&app.panel_value(view), st)[st.sel].id, "th:step:1");
            assert_eq!(st.open.get("g"), Some(&true));
            app.run_command("client.panel", json!({"action":"reveal","panel":view,"row":"g"}), json!({}), None);
            assert_eq!(app.pstate["@popup"].sel, 0);
            app.run_command("client.panel", json!({"action":"reveal","panel":"hidden","row":"target"}), json!({}), None);
            assert!(app.message.contains("not shown"));
            assert!(!app.pstate.contains_key("hidden"));
        }
        let (mut app, _) = app();
        app.ws.entries.insert("view/p".into(), json!({"kind":"panel","list_detail":true,"items":[
            {"id":"owner","text":"Owner","detail_panel":{"items":[{"id":"g","text":"Group","children":[{"id":"target","text":"Target"}]}]}}]}));
        app.leaves = vec!["p".into()];
        app.run_command("client.panel", json!({"action":"reveal","panel":"p","pane":"detail","row":"target"}), json!({}), None);
        let st = &app.pstate["p"];
        assert_eq!(st.sel, 0);
        assert_eq!(st.detail.as_ref().unwrap().sel, 1);
        assert_eq!(st.detail.as_ref().unwrap().open.get("g"), Some(&true));
    }

    #[tokio::test]
    async fn popup_reveal_waits_for_content_until_input_or_replacement() {
        for end in ["found", "key", "activate", "click", "replace", "close", "reveal", "missing"] {
            let (mut app, _) = app();
            app.load(&json!({"epoch":"e","seq":0,"entries":{
                "view/p":{"value":{"kind":"panel","items":[{"id":"old","text":"Old","command":"client.panel","args":{"action":"unknown"}}]},"version":1},
                "view/other":{"value":{"kind":"panel","items":[]},"version":1}}}));
            app.open_popup("p".into(), 60, json!({}), Some("th:m18".into()));
            assert_eq!(app.message, "finding th:m18…");
            let before = app.pstate["@popup"].sel;
            app.on_event_record(&json!({"epoch":"e","seq":1,"type":"view.content","data":{"view":"p","content":{"items":[{"id":"old","text":"Old","command":"client.panel","args":{"action":"unknown"}}]}}}));
            assert_eq!(app.message, "finding th:m18…");
            match end {
                "key" => app.on_key(KeyEvent::new(KeyCode::Down, KeyModifiers::NONE)),
                "activate" => app.on_key(KeyEvent::new(KeyCode::Enter, KeyModifiers::NONE)),
                "click" => { app.hit.overlay = Some((Rect::new(1, 1, 30, 10), Rect::new(2, 2, 28, 8), 0)); app.on_mouse(MouseEvent { kind: MouseEventKind::Down(MouseButton::Left), column: 0, row: 0, modifiers: KeyModifiers::NONE }); }
                "replace" => app.open_popup("other".into(), 60, json!({}), None),
                "close" => app.on_msg(Msg::ClosePopup),
                "reveal" | "missing" => app.run_command("client.panel", json!({"action":"reveal","row":if end == "missing" {"absent"} else {"old"}}), json!({"panel":"@popup","panel_view":"p"}), None),
                _ => {}
            }
            if matches!(end, "key" | "activate" | "click") { assert_eq!(app.message, "client.panel: no row th:m18"); }
            if end == "missing" { assert_eq!(app.message, "client.panel: no row absent"); }
            assert_eq!(app.pending_popup_reveal.is_some(), end == "found");
            app.on_event_record(&json!({"epoch":"e","seq":2,"type":"view.content","data":{"view":"p","content":{"items":[{"id":"old","text":"Old"},{"id":"g","text":"Group","children":[{"id":"th:m18","text":"Target"}]}]}}}));
            if end == "found" {
                let st = &app.pstate["@popup"];
                assert_eq!(panel::rows(&app.panel_value("p"), st)[st.sel].id, "th:m18");
                assert!(!app.message.contains("finding"));
            } else {
                assert_eq!(app.pstate["@popup"].sel, before);
                assert!(!app.message.contains("finding"));
            }
        }
    }

    #[tokio::test]
    async fn popup_reveal_retries_when_fallback_or_composed_source_changes() {
        for composed in [false, true] {
            let (mut app, _) = app();
            app.load(&json!({"epoch":"e","seq":0,"entries":{}}));
            let popup = if composed { json!({"kind":"panel","requires":["embedded_views"],"items":[{"type":"view","view":"q","readonly":true}]}) }
                else { json!({"kind":"unsupported","fallback":"q"}) };
            app.ws.entries.insert("view/p".into(), popup);
            app.ws.entries.insert("view/q".into(), json!({"kind":"panel","items":[{"id":"old","text":"Old"}]}));
            app.open_popup("p".into(), 60, json!({}), Some("target".into()));
            assert_eq!(app.message, "finding target…");
            assert!(app.panel_dependencies.lock().unwrap()["p"].contains("q"));
            app.message = "unrelated update must not retry".into();
            app.on_event_record(&json!({"epoch":"e","seq":1,"type":"view.content","data":{"view":"unrelated","content":{"items":[{"id":"target","text":"Not this target"}]}}}));
            assert!(app.pending_popup_reveal.is_some());
            assert_eq!(app.message, "unrelated update must not retry");
            app.on_event_record(&json!({"epoch":"e","seq":2,"type":"view.content","data":{"view":"q","content":{"items":[{"id":"old","text":"Old"},{"id":"target","text":"Target"}]}}}));
            assert!(app.pending_popup_reveal.is_none(), "a rendered dependency update must settle the reveal");
            let st = &app.pstate["@popup"];
            assert_eq!(panel::rows(&app.panel_value("p"), st)[st.sel].id, "target");
        }
    }

    #[tokio::test]
    async fn reveal_switches_pages_and_only_clears_obstructing_filters_and_facets() {
        let (mut app, _) = app();
        app.ws.entries.insert("view/p".into(), json!({"kind":"panel","facets":[{"key":"kind"},{"key":"keep"}],"pages":[
            {"title":"One","items":[]},{"title":"Two","items":[{"id":"target","text":"Target","facets":{"kind":"a","keep":"yes"}}]}]}));
        let st = app.pstate.entry("p".into()).or_default();
        st.filter = "missing".into(); st.facets.insert("kind".into(), "b".into()); st.facets.insert("keep".into(), "yes".into());
        st.column_sort = Some((0, true));
        app.run_command("client.panel", json!({"action":"reveal","row":"target"}), json!({"panel":"p"}), None);
        let st = &app.pstate["p"];
        assert_eq!(st.page, 1); assert!(st.filter.is_empty());
        assert_eq!(st.facets.len(), 1); assert_eq!(st.facets["keep"], "yes");
        assert_eq!(st.column_sort, Some((0, true)));
        assert!(app.message.contains("page changed")); assert!(app.message.contains("filter cleared")); assert!(app.message.contains("facet kind cleared"));
    }

    #[tokio::test]
    async fn column_actions_run_cells_or_mouse_menus_and_leave_other_clicks_alone() {
        for child in [false, true] {
            let (mut app, _) = app();
            let columns = json!([{"width":12},{"width":10},{"width":12}]);
            let data = json!([{"id":"source","text":"Fallback","columns":["Plain","Jump","Choices"],
                "command":"client.quit","column_actions":[null,
                    {"text":"Jump","command":"client.panel","args":{"action":"reveal","row":"target"}},
                    [{"text":"First","command":"client.panel","args":{"action":"first"}},
                     {"text":"Last","command":"client.panel","args":{"action":"last"}}]]},
                {"id":"target","text":"Target","columns":["Target"]}]);
            app.ws.entries.insert("view/p".into(), if child {
                json!({"kind":"panel","items":[{"id":"g","text":"Group","expanded":true,
                    "child_table":{"columns":columns,"max_width":50},"children":data}]})
            } else { json!({"kind":"panel","columns":columns,"items":data}) });
            app.leaves = vec!["p".into()];
            let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(70, 14)).unwrap();
            let mut locate = |app: &mut App, label: &str| {
                let mut at = None;
                terminal.draw(|f| {
                    app.draw_view(f, "p", Rect::new(0, 0, 70, 14), true, &Palette::default(), &Icons::default());
                    for y in 0..14 { let line: String = (0..70).map(|x| f.buffer_mut()[(x,y)].symbol().to_string()).collect();
                        if let Some(x) = line.find(label) { at = Some(Position::new(line[..x].chars().count() as u16, y)); }
                    }
                }).unwrap();
                at.unwrap_or_else(|| panic!("{label} not drawn"))
            };
            let at = locate(&mut app, "Jump");
            app.panel_click("p", "p", at, MouseButton::Left, json!({}));
            assert!(!app.quit, "cell must not run row command");
            assert_eq!(panel::rows(&app.panel_value("p"), &app.pstate["p"])[app.pstate["p"].sel].id, "target");
            let at = locate(&mut app, "Choices");
            app.panel_click("p", "p", at, MouseButton::Left, json!({}));
            match &app.overlay {
                Some(Overlay::Menu { items, ctx, mouse, at: anchor, .. }) => {
                    assert!(*mouse); assert_eq!(*anchor, at);
                    assert_eq!(items.iter().map(|i| i.label.as_str()).collect::<Vec<_>>(), ["First", "Last"]);
                    assert_eq!(ctx["panel"], "p");
                }
                _ => panic!("cell array must open a mouse menu"),
            }
            if let Some(Overlay::Menu { sel, .. }) = app.overlay.as_mut() { *sel = 1; }
            app.activate_overlay();
            assert_eq!(panel::rows(&app.panel_value("p"), &app.pstate["p"])[app.pstate["p"].sel].id, "target");
            let at = locate(&mut app, "Plain");
            app.panel_click("p", "p", at, MouseButton::Left, json!({}));
            assert!(app.quit, "plain cell keeps ordinary row activation");
        }
    }

    #[tokio::test]
    async fn table_action_overflow_opens_the_row_menu_with_every_action() {
        let (mut app, _) = app();
        let actions: Vec<Value> = (0..5).map(|i| json!({"text":if i == 0 {"copy".to_string()} else {format!("Step {}",i+1)},
            "command":if i == 4 {"client.quit"} else {"client.copy"},"args":{"text":format!("action-{i}")}})).collect();
        app.ws.entries.insert("view/p".into(), json!({"kind":"panel","list_footer":false,
            "columns":[{"width":8},{"width":"fill","min_width":16}],
            "items":[{"id":"source","text":"fallback","columns":["read","long table body text"],"command":"client.quit",
                      "actions":actions,"menu":[{"label":"Existing","command":"client.copy","args":{"text":"existing"}}]}]}));
        app.leaves = vec!["p".into()];
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(48, 12)).unwrap();
        terminal.draw(|f| {
            app.draw_view(f, "p", Rect::new(0, 0, 48, 12), true, &Palette::default(), &Icons::default());
        }).unwrap();
        let (rect,_)=app.hit.panels["p"].action_overflows.first().expect("overflow label must be drawn");
        let at=Position::new(rect.x,rect.y);
        assert!(app.panel_click("p", "p", at, MouseButton::Left, json!({})));
        assert!(!app.quit, "overflow opens the menu, never the row's command");
        match &app.overlay {
            Some(Overlay::Menu { items, ctx, at: anchor, mouse, .. }) => {
                assert!(*mouse); assert_eq!(*anchor, at); assert_eq!(ctx["row"], "source");
                assert_eq!(items.iter().map(|i| i.label.as_str()).collect::<Vec<_>>(), ["Existing","copy","Step 2","Step 3","Step 4","Step 5"]);
                assert_eq!(items[1].args["text"], "action-0");
            }
            _ => panic!("overflow must open a row menu"),
        }
        if let Some(Overlay::Menu { sel, .. }) = app.overlay.as_mut() { *sel = 5; }
        app.activate_overlay();
        assert!(app.quit, "even the final hidden action remains reachable");
    }

    #[tokio::test]
    async fn non_left_inline_button_clicks_select_the_row_without_running_it() {
        for detail in [false, true] { for button in [MouseButton::Right, MouseButton::Middle] {
            let (mut app, _) = app();
            let items = json!([{"id":"first","text":"First"}, {"id":"second","text":"Second",
                "actions":[{"text":"Run","command":"client.quit"}]}]);
            app.ws.entries.insert("view/p".into(), if detail {
                json!({"kind":"panel","list_detail":true,"items":[{"id":"owner","text":"Owner","detail_panel":{"items":items}}]})
            } else { json!({"kind":"panel","items":items}) });
            app.leaves = vec!["p".into()];
            let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(100, 16)).unwrap();
            terminal.draw(|f| { app.draw_view(f, "p", Rect::new(0, 0, 100, 16), true, &Palette::default(), &Icons::default()); }).unwrap();
            let hits = &app.hit.panels["p"];
            let hits = if detail { hits.detail.as_deref().unwrap() } else { hits };
            let (rect, row, _) = hits.actions[0];
            assert_eq!(row, 1);
            assert!(app.panel_click("p", "p", Position::new(rect.x, rect.y), button, json!({})));
            let root = &app.pstate["p"];
            assert_eq!(root.detail_focus, detail);
            let st = if detail { root.detail.as_deref().unwrap() } else { root };
            assert_eq!(st.sel, 1, "a non-left inline click still selects its row");
            assert!(!app.quit); assert!(app.overlay.is_none());
        } }
    }

    #[tokio::test]
    async fn column_sort_header_clicks_reorder_without_activating_or_losing_the_row() {
        for child in [false, true] {
            let (mut app, _) = app();
            let columns = json!([{"label":"Name","width":16,"sortable":true}]);
            let data = json!([{"id":"b","text":"beta","columns":["beta"],"command":"client.quit"},
                {"id":"a","text":"alpha","columns":["alpha"],"command":"client.quit"}]);
            let mut value = if child {
                let mut children = vec![json!({"id":"h","text":"Name","table_header":true,"columns":["Name"]})];
                children.extend(data.as_array().unwrap().iter().cloned());
                json!({"kind":"panel","items":[{"id":"g","text":"Group","expanded":true,"child_table":{"columns":columns},"children":children}]})
            } else { json!({"kind":"panel","columns":columns,"items":data}) };
            value["follow"] = json!(true);
            app.ws.entries.insert("view/p".into(), value);
            app.leaves = vec!["p".into()];
            let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(60, 14)).unwrap();
            let mut draw = |app: &mut App| { terminal.draw(|f| { app.draw_view(f, "p", Rect::new(0, 0, 60, 14), true, &Palette::default(), &Icons::default()); }).unwrap(); };
            draw(&mut app);
            let value = app.panel_value("p");
            app.pstate.get_mut("p").unwrap().sel = panel::rows(&value, &app.pstate["p"]).iter().position(|r| r.id == "b").unwrap();
            for expected in [Some((0, false)), Some((0, true)), None] {
                draw(&mut app);
                let (rect, _, _) = app.hit.panels["p"].column_sorts[0].clone();
                let pos = Position::new(rect.x, rect.y);
                assert!(app.panel_click("p", "p", pos, MouseButton::Left, json!({})));
                draw(&mut app);
                let st = &app.pstate["p"];
                assert_eq!(if child { st.child_column_sorts.get("g").copied() } else { st.column_sort }, expected);
                let rows = panel::rows(&value, st);
                assert_eq!(rows[st.sel].id, "b", "selection follows the same row even in a following panel");
                assert_eq!(rows.iter().find(|r| ["a", "b"].contains(&r.id.as_str())).unwrap().id,
                    if expected == Some((0, false)) { "a" } else { "b" });
                assert!(!app.quit, "a header click must not activate a data row");
            }
        }
    }

    #[tokio::test]
    async fn composer_wrapped_clicks_and_arrows_use_the_drawn_viewport_in_list_and_detail() {
        for detail in [false, true] {
            let (mut app, _) = app();
            let items = json!([{"type":"composer","id":"c","rows":3,"prefill":"abcdefghijklmnopqrstuvwx"}]);
            app.ws.entries.insert("view/p".into(), if detail {
                json!({"kind":"panel","list_detail":true,"items":[{"id":"owner","text":"Owner","detail_panel":{"items":items}}]})
            } else { json!({"kind":"panel","items":items}) });
            app.leaves = vec!["p".into()];
            let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(14, 24)).unwrap();
            terminal.draw(|f| { app.draw_view(f, "p", Rect::new(0, 0, 14, 24), true, &Palette::default(), &Icons::default()); }).unwrap();
            let hits = &app.hit.panels["p"];
            let hits = if detail { hits.detail.as_deref().unwrap() } else { hits };
            let (rect, _, first) = hits.composers[0];
            let clicked_row = first + 1;
            let st = &app.pstate["p"];
            let st = if detail { st.detail.as_deref().unwrap() } else { st };
            let expected = st.composers["c"].editor.layout(rect.width as usize).offset(clicked_row, 2);
            assert!(app.panel_click("p", "p", Position::new(rect.x + 2, rect.y + 1), MouseButton::Left, json!({})));
            let st = &app.pstate["p"];
            let st = if detail { st.detail.as_deref().unwrap() } else { st };
            assert_eq!(st.composers["c"].editor.cursor, expected);
            assert_eq!(st.editing.as_deref(), Some("c"));
            assert!(app.panel_key("p", "p", KeyEvent::new(KeyCode::Up, KeyModifiers::NONE), json!({})));
            let st = &app.pstate["p"];
            let st = if detail { st.detail.as_deref().unwrap() } else { st };
            assert_eq!(st.composers["c"].editor.layout(rect.width as usize).cursor.0, clicked_row - 1);
            assert!(app.panel_key("p", "p", KeyEvent::new(KeyCode::Down, KeyModifiers::NONE), json!({})));
            let st = &app.pstate["p"];
            let st = if detail { st.detail.as_deref().unwrap() } else { st };
            assert_eq!(st.composers["c"].editor.cursor, expected);
        }
    }

    #[tokio::test]
    async fn clicking_a_composer_control_while_typing_chooses_it_and_never_sends() {
        let (mut app, _rx) = app();
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","items":[{"text":"conversation"},
            {"type":"composer","id":"c","text":"Message","pin":"bottom","command":"agents.send",
             "controls":[{"type":"chips","arg":"mode","chips":[{"text":"auto","value":"auto","checked":true},{"text":"steer","value":"steer"}]}]}]}}}}));
        app.leaves = vec!["p".into()];
        app.hit.leaves = vec![("p".into(), Rect::new(0, 0, 60, 10), Rect::new(1, 1, 58, 8))];
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(60, 10)).unwrap();
        let mut find = |app: &mut App, label: &str| -> Position {
            let mut at = None;
            terminal.draw(|f| { app.draw_view(f, "p", Rect::new(0, 0, 60, 10), true, &Palette::default(), &Icons::new(None, false));
                let b = f.buffer_mut();
                for y in 0..10 { let line: String = (0..60).map(|x| b[(x, y)].symbol().to_string()).collect();
                    if let Some(x) = line.find(label) { at = Some(Position { x: line[..x].chars().count() as u16 + 1, y }); } } }).unwrap();
            at.unwrap_or_else(|| panic!("{label} not drawn"))
        };
        find(&mut app, "steer");
        let st = app.pstate.get_mut("p").unwrap();
        st.editing = Some("c".into());
        st.composers.entry("c".into()).or_insert_with(|| Composer::new(&json!({"type":"composer"}))).editor = crate::ui_model::composer::Editor::new("abc", None, None);
        let steer = find(&mut app, "steer");
        app.panel_click("p", "p", steer, MouseButton::Left, json!({}));
        let st = &app.pstate["p"];
        assert_eq!(st.composers["c"].values.get("mode"), Some(&json!("steer")), "the click chose steer");
        assert_eq!(st.composers["c"].editor.string(), "abc", "the draft is kept");
        assert_eq!(st.editing.as_deref(), Some("c"), "typing goes on");
        assert!(app.command_submissions.is_empty(), "no async command was submitted");
        assert!(!app.message.starts_with("running "), "no command ran: {}", app.message);
        // A click on the draft's text while typing keeps typing and sends nothing.
        let text = find(&mut app, "abc");
        app.message.clear();
        app.panel_click("p", "p", text, MouseButton::Left, json!({}));
        assert_eq!(app.pstate["p"].composers["c"].editor.string(), "abc");
        assert!(app.message.is_empty(), "{}", app.message);
        // [Send] still sends.
        let send = find(&mut app, "[Send]");
        app.panel_click("p", "p", send, MouseButton::Left, json!({}));
        assert!(app.message.starts_with("running agents.send"), "{}", app.message);
    }

    #[tokio::test]
    async fn text_parent_expander_clicks_toggle_without_running_its_command() {
        for markdown in [false, true] {
            let (mut app, _) = app();
            app.ws.entries.insert("view/p".into(), json!({"kind":"panel","items":[{"id":"parent","type":"text","text":"Parent","wrap":true,
                "format":if markdown {"markdown"} else {"plain"},"command":"client.panel","args":{"action":"unknown"},"children":[{"text":"Child"}]}]}));
            for expanded in [false, true, false] {
                let buf = draw_test_panel(&mut app);
                let hits = &app.hit.panels["p"];
                let marker = hits.expanders.first().expect("text parents have an expander hit").0;
                assert_eq!(buf[(marker.x, marker.y)].symbol(), if expanded {"▾"} else {" "});
                assert_eq!(panel::rows(&app.panel_value("p"), &app.pstate["p"])[0].expanded, expanded);
                app.panel_click("p", "p", Position::new(marker.x, marker.y), MouseButton::Left, json!({}));
                assert!(!app.message.contains("unknown"), "expander must not activate the row command");
            }
        }
    }

    #[tokio::test]
    async fn inline_fold_marker_click_and_enter_share_fold_state() {
        for markdown in [false, true] {
            let (mut app, _) = app();
            app.ws.entries.insert("view/p".into(), json!({"kind":"panel","items":[{"id":"fold","type":"text","text":if markdown {"one\n\ntwo\n\nthree"} else {"one\ntwo\nthree"},
                "format":if markdown {"markdown"} else {"plain"},"wrap":true,"fold":1,"fold_style":"inline"}]}));
            for expanded in [false, true, false, true, false] {
                let buf = draw_test_panel(&mut app);
                let row = app.hit.panels["p"].rows[0].0;
                assert_eq!(row.height, if expanded {if markdown {5} else {3}} else {1});
                assert_eq!(buf[(row.x, row.y)].symbol(), if expanded {"▾"} else {" "});
                assert_eq!(panel::unfolded(&panel::rows(&app.panel_value("p"), &app.pstate["p"])[0], &app.pstate["p"]), expanded);
                if expanded { app.panel_key("p", "p", KeyEvent::new(KeyCode::Enter, KeyModifiers::NONE), json!({})); }
                else { app.panel_click("p", "p", Position::new(row.x, row.y), MouseButton::Left, json!({})); }
            }
        }
    }

    #[tokio::test]
    async fn message_blocks_use_left_bars_and_long_text_folds() {
        let (mut app, _) = app();
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","items":[
            {"type":"text","text":"Pi · 21:08","style":"bold"},
            {"type":"text","id":"think","text":"one\ntwo\nthree\nfour","wrap":true,"fold":2,"style":"dim"},
            {"type":"message","id":"m","text":"Message from coord","title":"Message from coord · 21:11 · follow-up","body":"a\nb\nc\nd\ne\nf","fold":4}]}}}}));
        app.leaves = vec!["p".into()];
        app.hit.leaves = vec![("p".into(), Rect::new(0, 0, 50, 20), Rect::new(1, 1, 48, 18))];
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(50, 20)).unwrap();
        let mut draw = |app: &mut App| -> Vec<String> {
            let mut out = Vec::new();
            terminal.draw(|f| { app.draw_view(f, "p", Rect::new(0, 0, 50, 20), true, &Palette::default(), &Icons::new(None, false));
                let b = f.buffer_mut(); out = (0..20).map(|y| (0..50).map(|x| b[(x, y)].symbol().to_string()).collect::<String>()).collect(); }).unwrap();
            out
        };
        let screen = draw(&mut app);
        let has = |s: &[String], t: &str| s.iter().any(|l| l.contains(t));
        assert!(has(&screen, "┃ Message from coord · 21:11 · follow-up") && has(&screen, "┃ d") && !has(&screen, "┃ e") && has(&screen, "┃ ▸ 2 more lines"), "{screen:#?}");
        assert!(!screen.iter().any(|l| l.contains("┏━") || l.contains("┗━")), "no message box strokes: {screen:#?}");
        assert!(has(&screen, "two") && !has(&screen, "three") && has(&screen, "▸ 2 more lines"), "the text row shows 2 lines and its fold line");
        // A click on a fold line unfolds that row; again folds it.
        let y = screen.iter().position(|l| l.contains("┃ ▸ 2 more lines")).unwrap() as u16;
        let x = screen[y as usize].find("▸").map(|i| screen[y as usize][..i].chars().count() as u16).unwrap();
        app.panel_click("p", "p", Position { x, y }, MouseButton::Left, json!({}));
        let screen = draw(&mut app);
        assert!(has(&screen, "┃ f") && has(&screen, "┃ ▾ less"), "{screen:#?}");
        // Enter on the selected folding text row unfolds it too.
        let st = app.pstate.get_mut("p").unwrap();
        st.sel = 1;
        app.panel_key("p", "p", KeyEvent::new(KeyCode::Enter, KeyModifiers::NONE), json!({}));
        let screen = draw(&mut app);
        assert!(has(&screen, "four"), "{screen:#?}");
    }

    #[tokio::test]
    async fn card_messages_fill_the_width_with_padding_and_left_bars() {
        let (mut app, _) = app();
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","items":[
            {"type":"message","id":"u","text":"User · 16:42","body":"hello","look":"card"},
            {"type":"text","text":"Pi · 16:42"},
            {"type":"message","id":"o","text":"coord · 16:43","body":"from another agent","look":"card","frame":true},
            {"type":"message","id":"f","text":"framed","body":"today's block"}]}}}}));
        app.leaves = vec!["p".into()];
        let pal = Palette { card: ratatui::style::Color::Rgb(1, 2, 3), ..Palette::default() };
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(40, 20)).unwrap();
        let (mut text, mut bg) = (Vec::new(), Vec::new());
        terminal.draw(|f| { app.draw_view(f, "p", Rect::new(0, 0, 40, 20), false, &pal, &Icons::new(None, false));
            let b = f.buffer_mut();
            text = (0..20).map(|y| (0..40).map(|x| b[(x, y)].symbol().to_string()).collect::<String>()).collect::<Vec<_>>();
            bg = (0..20).map(|y| (1..39).all(|x| b[(x, y)].bg == pal.card)).collect::<Vec<_>>(); }).unwrap();
        let at = |t: &str| text.iter().position(|l| l.contains(t)).unwrap_or_else(|| panic!("{t} not drawn: {text:#?}"));
        // Your message: padding above/below and one clear column before its sender/body bars; no box.
        let u = at("User · 16:42");
        assert!(bg[u - 1] && bg[u] && bg[u + 1] && bg[u + 2], "the card spans the pane's width with padding: {text:#?}");
        assert!(text[u].starts_with("│ ┃ User · 16:42") && text[u + 1].starts_with("│ ┃ hello"), "one clear column before the bar: {text:#?}");
        assert!(!text[u - 1..=u + 2].iter().any(|l| l.contains("┏━") || l.contains("┗━")), "no box: {text:#?}");
        // The agent's reply stays plain.
        assert!(!bg[at("Pi · 16:42")]);
        // An explicit frame hint still gets bars, full card fill and padding, never a closing-box row.
        let o = at("coord · 16:43");
        assert!(text[o].contains("┃ coord · 16:43") && bg[o] && bg[o - 1] && text[o + 1].contains("┃ from another agent") && bg[o + 1] && bg[o + 2], "{text:#?}");
        assert!(!text.iter().any(|l| l.contains("┏━") || l.contains("┗━")), "no message box strokes: {text:#?}");
        // Without `look`, today's bar block stays on the plain background.
        let f = at("┃ framed");
        assert!(!bg[f] && !bg[f + 1], "{text:#?}");
        // A nested card fills from its indent: the two indent columns keep the pane's background.
        app.load(&json!({"epoch":"e","seq":2,"entries":{"view/p":{"value":{"kind":"panel","items":[
            {"text":"group","expanded":true,"children":[{"type":"message","id":"n","text":"nested · 16:44","body":"inside","look":"card"}]}]}}}}));
        let mut cells = Vec::new();
        terminal.draw(|f| { app.draw_view(f, "p", Rect::new(0, 0, 40, 20), false, &pal, &Icons::new(None, false));
            let b = f.buffer_mut();
            cells = (0..20).map(|y| ((0..40).map(|x| b[(x, y)].symbol().to_string()).collect::<String>(), (0..40).map(|x| b[(x, y)].bg == pal.card).collect::<Vec<_>>())).collect::<Vec<_>>(); }).unwrap();
        let n = cells.iter().position(|(l, _)| l.contains("nested · 16:44")).unwrap_or_else(|| panic!("{cells:#?}"));
        assert!(!cells[n].1[1] && !cells[n].1[2] && cells[n].1[3] && cells[n].1[38], "fill starts at the indent: {:?}", cells[n]);
        assert!(cells[n].0.starts_with("│   ┃ nested"), "{:?}", cells[n].0);
    }

    #[tokio::test]
    async fn toolbar_parts_frame_status_latest_hint_and_short_labels() {
        let (mut app, _) = app();
        let chips = json!([{"text":"Stop…","short":"■","command":"x"},{"text":"⚙ Settings","short":"⚙","command":"x"},
            {"text":"Thinking","align":"right","command":"x"},{"text":"/ search","short":"/","align":"right","command":"x"}]);
        let mut items: Vec<Value> = (0..40).map(|i| json!({"type":"text","text":format!("message {i}"),"focusable":true})).collect();
        items.push(json!({"type":"composer","id":"c","text":"Message","pin":"bottom","command":"x"}));
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","title":"Pi r52 · ~/vqro","title_right":"● idle","title_right_style":"ok",
            "follow":true,"toolbar":[{"type":"chips","chips":chips}],"items":items}}}}));
        app.leaves = vec!["p".into()];
        let draw = |app: &mut App, w: u16| -> Vec<String> {
            let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(w, 16)).unwrap();
            let mut out = Vec::new();
            terminal.draw(|f| { app.draw_view(f, "p", Rect::new(0, 0, w, 16), true, &Palette::default(), &Icons::new(None, false));
                let b = f.buffer_mut(); out = (0..16).map(|y| (0..w).map(|x| b[(x, y)].symbol().to_string()).collect::<String>()).collect(); }).unwrap();
            out
        };
        let wide = draw(&mut app, 80);
        assert!(wide[0].contains(" Pi r52 · ~/vqro ") && wide[0].trim_end_matches(['┐', '─']).ends_with("● idle "), "frame title and status: {}", wide[0]);
        let bar = &wide[1];
        assert!(bar.find("Stop…").unwrap() < bar.find("⚙ Settings").unwrap() && bar.find("Thinking").unwrap() > 40 && bar.trim_end_matches(['│', ' ']).ends_with("/ search"),
            "buttons left, filters right: {bar}");
        let narrow = draw(&mut app, 34);
        assert!(narrow[1].contains(" ■ ") && narrow[1].contains(" ⚙ ") && !narrow[1].contains("Settings"), "short labels when narrow: {}", narrow[1]);
        // Following: no hint at the end; scrolled up, "↓ Latest · End", and a click on it returns.
        assert!(!wide.iter().any(|l| l.contains("↓ Latest")));
        for _ in 0..5 { app.panel_scroll("p", "p", Position { x: 5, y: 5 }, true, json!({})); }
        let up = draw(&mut app, 80);
        let y = up.iter().position(|l| l.contains("↓ Latest · End")).expect("hint when scrolled up") as u16;
        let x = up[y as usize].find("↓").map(|i| up[y as usize][..i].chars().count() as u16).unwrap();
        app.panel_click("p", "p", Position { x, y }, MouseButton::Left, json!({}));
        let back = draw(&mut app, 80);
        assert!(back.iter().any(|l| l.contains("message 39")) && !back.iter().any(|l| l.contains("↓ Latest")), "{back:#?}");
    }

    #[tokio::test]
    async fn inline_row_actions_are_drawn_on_the_right_and_run_on_a_click() {
        let (mut app, _) = app();
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","items":[
            {"text":"✓ read   README.md · lines 1–40","detail":"0.1 s","actions":[{"text":"open","command":"links.open","args":{"path":"README.md"}},{"text":"copy","command":"client.copy","args":{"text":"x"}}],
             "menu":[{"label":"Open","command":"links.open"}]}]}}}}));
        app.leaves = vec!["p".into()];
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(70, 6)).unwrap();
        let mut line = String::new();
        terminal.draw(|f| { app.draw_view(f, "p", Rect::new(0, 0, 70, 6), true, &Palette::default(), &Icons::new(None, false));
            let b = f.buffer_mut(); line = (0..70).map(|x| b[(x, 1)].symbol().to_string()).collect(); }).unwrap();
        assert!(line.trim_end_matches(['│', ' ']).ends_with("0.1 s [open] [copy]"), "{line}");
        let x = line.find("[open]").map(|i| line[..i].chars().count() as u16).unwrap();
        app.panel_click("p", "p", Position { x: x + 1, y: 1 }, MouseButton::Left, json!({}));
        assert!(app.message.starts_with("running links.open"), "{}", app.message);
        let x = line.find("[copy]").map(|i| line[..i].chars().count() as u16).unwrap();
        app.panel_click("p", "p", Position { x: x + 1, y: 1 }, MouseButton::Left, json!({}));
        assert!(app.message.starts_with("copy: sent 1 character"), "{}", app.message);
        // An action that acts on its panel (client.panel) gets the panel in its context, as a key would: the
        // mouse caller's context names only the pane (vqro-lead-secondary's probe).
        app.load(&json!({"epoch":"e","seq":2,"entries":{"view/p":{"value":{"kind":"panel","items":[
            {"text":"first","actions":[{"text":"last","command":"client.panel","args":{"action":"last"}}]},{"text":"second"},{"text":"third"}]}}}}));
        let mut line = String::new();
        terminal.draw(|f| { app.draw_view(f, "p", Rect::new(0, 0, 70, 6), true, &Palette::default(), &Icons::new(None, false));
            let b = f.buffer_mut(); line = (0..70).map(|x| b[(x, 1)].symbol().to_string()).collect(); }).unwrap();
        let x = line.find("[last]").map(|i| line[..i].chars().count() as u16).unwrap();
        app.panel_click("p", "p", Position { x: x + 1, y: 1 }, MouseButton::Left, json!({"view": "p"}));
        assert_eq!(app.pstate["p"].sel, 2, "client.panel from an inline action acted on this panel");
    }

    #[tokio::test]
    async fn after_text_row_action_runs_at_its_compact_drawn_position() {
        for (label, badges) in [("Activity · 1 tool", json!([{"text":"✓ bash","style":"ok"}])), ("A", json!([]))] {
            let (mut app, _) = app();
            app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","items":[
                {"text":label,"suffix_position":"after_text","badges":badges,
                 "actions":[{"text":"copy","command":"client.copy","args":{"text":"copied"}}]}]}}}}));
            app.leaves = vec!["p".into()];
            let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(180, 6)).unwrap();
            let mut line = String::new();
            terminal.draw(|f| {
                app.draw_view(f, "p", Rect::new(0, 0, 180, 6), true, &Palette::default(), &Icons::new(None, false));
                let b = f.buffer_mut(); line = (0..180).map(|x| b[(x, 1)].symbol().to_string()).collect();
            }).unwrap();
            let at = line.find("[copy]").unwrap_or_else(|| panic!("{label}: {line}"));
            let x = icons::width(&line[..at]);
            assert!(x < 50, "{line}");
            app.panel_click("p", "p", Position { x: x + 1, y: 1 }, MouseButton::Left, json!({}));
            assert!(app.message.starts_with("copy: sent 6 characters"), "{}", app.message);
        }
    }

    #[tokio::test]
    async fn a_composer_without_a_send_button_and_a_select_control() {
        let (mut app, _) = app();
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","items":[
            {"type":"composer","id":"c","text":"Message","command":"x","send_button":false,
             "controls":[{"type":"select","arg":"mode","text":"Input","value":"auto","options":[{"label":"auto","value":"auto"},{"label":"steer","value":"steer"}]}]}]}}}}));
        app.leaves = vec!["p".into()];
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(70, 8)).unwrap();
        let mut screen = String::new();
        terminal.draw(|f| { app.draw_view(f, "p", Rect::new(0, 0, 70, 8), true, &Palette::default(), &Icons::new(None, false));
            let b = f.buffer_mut(); screen = (0..8).map(|y| (0..70).map(|x| b[(x, y)].symbol().to_string()).collect::<String>() + "\n").collect(); }).unwrap();
        assert!(screen.contains("Input: auto ▾") && !screen.contains("[Send]"), "one select button, no Send: {screen}");
        // The select is the only control: Tab reaches it and Enter opens its options; Enter in the draft still sends.
        app.pstate.get_mut("p").unwrap().sel = 0;
        app.panel_key("p", "p", KeyEvent::new(KeyCode::Right, KeyModifiers::NONE), json!({}));
        app.panel_key("p", "p", KeyEvent::new(KeyCode::Enter, KeyModifiers::NONE), json!({}));
        assert!(matches!(app.overlay, Some(Overlay::Menu { .. })), "the select's options open");
    }

    #[tokio::test]
    async fn a_composer_button_runs_its_command_by_key_or_click_and_keeps_the_draft() {
        let (mut app, _) = app();
        let menu = json!([{"label":"Stop","command":"agents.stop"}]);
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","items":[
            {"text":"first"},{"text":"second"},
            {"type":"composer","id":"c","text":"Message","command":"x","send_button":false,"pin":"bottom",
             "controls":[{"type":"select","arg":"mode","text":"Input","value":"auto","options":[{"label":"auto","value":"auto"}]},
                         {"type":"button","icon":{"name":"settings","text":"⚙"},"command":"client.panel","args":{"action":"first"}},
                         {"type":"button","text":"Pane","menu":menu},
                         {"type":"x.future","text":"unknown control"}]}]}}}}));
        app.leaves = vec!["p".into()];
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(70, 8)).unwrap();
        let mut draw = |app: &mut App| -> Vec<String> {
            let mut out = Vec::new();
            terminal.draw(|f| { app.draw_view(f, "p", Rect::new(0, 0, 70, 8), true, &Palette::default(), &Icons::new(None, false));
                let b = f.buffer_mut(); out = (0..8).map(|y| (0..70).map(|x| b[(x, y)].symbol().to_string()).collect::<String>()).collect(); }).unwrap();
            out
        };
        let screen = draw(&mut app);
        let line = screen.iter().find(|l| l.contains("Input: auto ▾")).expect("the control line").clone();
        assert!(line.contains("Input: auto ▾ ⚙") && !line.contains("Pane") && !line.contains("unknown"),
            "the select, then the icon button; a button without a command and unknown controls are skipped: {line}");
        // By key: Right past the select reaches the button; Enter runs its command in the panel's context.
        app.pstate.get_mut("p").unwrap().sel = 2;
        for _ in 0..2 { app.panel_key("p", "p", KeyEvent::new(KeyCode::Right, KeyModifiers::NONE), json!({})); }
        app.panel_key("p", "p", KeyEvent::new(KeyCode::Enter, KeyModifiers::NONE), json!({}));
        assert_eq!(app.pstate["p"].sel, 0, "client.panel first ran on this panel");
        // By click while typing a draft: it runs, the draft stays and typing goes on.
        let st = app.pstate.get_mut("p").unwrap();
        st.sel = 2; st.chip = 0; st.editing = Some("c".into());
        st.composers.get_mut("c").unwrap().editor = crate::ui_model::composer::Editor::new("draft", None, None);
        let screen = draw(&mut app);
        let y = screen.iter().position(|l| l.contains('⚙')).unwrap();
        let x = screen[y].find('⚙').map(|i| screen[y][..i].chars().count() as u16).unwrap();
        app.panel_click("p", "p", Position { x, y: y as u16 }, MouseButton::Left, json!({}));
        assert_eq!(app.pstate["p"].sel, 0);
        assert_eq!(app.pstate["p"].editing.as_deref(), Some("c"), "typing goes on");
        assert_eq!(app.pstate["p"].composers["c"].editor.string(), "draft");
    }

    #[tokio::test]
    async fn a_lazy_row_opens_before_its_children_arrive_and_reports_open_and_close() {
        let (mut app, _) = app();
        let lazy = json!({"id":"ws:big","text":"big","has_children":true,"expanded":false,"on_toggle":{"command":"x.toggle","args":{"id":"ws:big"}}});
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","items":[lazy.clone(),{"text":"after"}]}}}}));
        app.leaves = vec!["p".into()];
        let rows = |app: &App| panel::rows(&app.panel_value("p"), &app.pstate.get("p").cloned().unwrap_or_default());
        assert!(rows(&app)[0].has_children && !rows(&app)[0].expanded, "an expander without children yet");
        // → opens it: the client shows it open and asks the panel for its children.
        app.panel_key("p", "p", KeyEvent::new(KeyCode::Right, KeyModifiers::NONE), json!({}));
        assert!(rows(&app)[0].expanded);
        assert_eq!(app.message, "running x.toggle…");
        // The children arrive; ← closes it and reports that too; a nested key (a click's Enter) reports once.
        app.message.clear();
        let mut open = lazy.clone();
        open["expanded"] = json!(true);
        open["children"] = json!([{"text":"child"}]);
        app.load(&json!({"epoch":"e","seq":2,"entries":{"view/p":{"value":{"kind":"panel","items":[open,{"text":"after"}]}}}}));
        assert_eq!(rows(&app)[1].item["text"], "child");
        app.panel_key("p", "p", KeyEvent::new(KeyCode::Left, KeyModifiers::NONE), json!({}));
        assert!(!rows(&app)[0].expanded);
        assert_eq!(app.message, "running x.toggle…");
        assert_eq!(app.toggle_depth, 0);
        // A row without on_toggle runs nothing.
        assert_eq!(panel::toggle_command(&json!({"text":"x"}), true), None);
        assert_eq!(panel::toggle_command(&lazy, false), Some(("x.toggle".into(), json!({"id":"ws:big","open":false}))));
    }

    /// A later deliberate fixture action follows its own observed completion, never a publication.
    fn acknowledge_last_control(app: &mut App, name: &str) {
        let command=app.next_control_command;
        assert!(app.pending_controls.contains_key(&command));
        let reply=Msg::CommandReply {connection:app.connection,name:name.into(),ctx:json!({}),
            composer:None,resize:None,result:Ok(json!({}))};
        app.on_msg(Msg::ControlCommandReply {command,reply:Box::new(reply)});
        assert!(!app.pending_controls.contains_key(&command));
    }

    #[tokio::test]
    async fn a_lazy_row_published_closed_resyncs_local_open_state() {
        let (mut app, _) = app();
        let lazy = json!({"id":"ws:big","text":"big","has_children":true,"expanded":false,
            "on_toggle":{"command":"x.toggle"}});
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","items":[lazy.clone()]}}}}));
        app.panel_key("p", "p", KeyEvent::new(KeyCode::Right, KeyModifiers::NONE), json!({}));
        assert_eq!(app.pstate["p"].open.get("ws:big"), Some(&true), "optimistic until publication");
        app.message.clear();
        app.on_event_record(&json!({"epoch":"e","seq":2,"type":"view.content",
            "data":{"view":"unrelated","content":{"items":[]}}}));
        assert_eq!(app.pstate["p"].open.get("ws:big"), Some(&true), "unrelated publications cannot cancel an opening");
        app.on_event_record(&json!({"epoch":"e","seq":3,"type":"view.content",
            "data":{"view":"p","content":{"items":[lazy.clone()]}}}));
        let rows = panel::rows(&app.panel_value("p"), &app.pstate["p"]);
        assert!(!rows[0].expanded, "a new closed publication must not leave an empty down-arrow");
        assert_ne!(app.pstate["p"].open.get("ws:big"), Some(&true));
        assert!(app.message.is_empty(), "publication is not a user toggle");
        assert!(app.pending_controls.contains_key(&app.next_control_command), "publication is not a command reply");
        acknowledge_last_control(&mut app, "x.toggle");
        app.message.clear();
        app.panel_key("p", "p", KeyEvent::new(KeyCode::Right, KeyModifiers::NONE), json!({}));
        assert_eq!(app.message, "running x.toggle…", "the opener works again");
        app.load(&json!({"epoch":"e","seq":4,"entries":{"view/p":{"value":{"kind":"panel","items":[lazy]}}}}));
        assert!(!panel::rows(&app.panel_value("p"), &app.pstate["p"])[0].expanded, "snapshots reconcile too");
    }

    fn lazy_page_closure_case(snapshot: bool, page_change: &str) {
        let (mut app, _) = app();
        let lazy = json!({"id":"q","text":"lazy","has_children":true,"expanded":false,"on_toggle":{"command":"x.toggle"}});
        let page = |title: &str, items| json!({"title":title,"items":items});
        let a = page("A", json!([]));
        let b = page("B", json!([lazy]));
        let panel = |pages| json!({"kind":"panel","pages":pages});
        let original = if page_change == "remove" { panel(json!([page("X", json!([])), a.clone(), b.clone()])) }
            else { panel(json!([a.clone(), b.clone()])) };
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":original}}}));
        app.pstate.entry("p".into()).or_default().page = if page_change == "remove" { 2 } else { 1 };
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(40, 8)).unwrap();
        let draw = |app: &mut App, terminal: &mut ratatui::Terminal<ratatui::backend::TestBackend>| {
            terminal.draw(|f| { app.draw_view(f, "p", Rect::new(0, 0, 40, 8), false, &Palette::default(), &Icons::new(None, false)); }).unwrap();
        };
        draw(&mut app, &mut terminal); // Real prepare records the selected page's title.
        app.panel_key("p", "p", KeyEvent::new(KeyCode::Right, KeyModifiers::NONE), json!({}));
        assert_eq!(app.pstate["p"].open.get("q"), Some(&true));
        if page_change == "none" {
            app.pstate.get_mut("p").unwrap().page = 0; // Opening lives on another page when its close arrives.
            draw(&mut app, &mut terminal);
        }
        app.message.clear();
        let published = match page_change {
            "insert" => panel(json!([page("X", json!([])), a, b])),
            "reorder" => panel(json!([b, a])),
            _ => panel(json!([a, b])),
        };
        if snapshot {
            app.load(&json!({"epoch":"e","seq":2,"entries":{"view/p":{"value":published}}}));
        } else {
            app.on_event_record(&json!({"epoch":"e","seq":2,"type":"view.content","data":{"view":"p","content":published}}));
        }
        assert!(app.message.is_empty(), "publication/snapshot must not invoke a toggle");
        if page_change == "none" { app.pstate.get_mut("p").unwrap().page = 1; }
        draw(&mut app, &mut terminal); // Page identity and the expander now follow the real renderer path.
        assert_eq!(app.pstate["p"].page, match page_change { "insert" => 2, "reorder" => 0, _ => 1 });
        let rows = panel::rows(&app.panel_value("p"), &app.pstate["p"]);
        assert_eq!(rows[0].id, "q");
        assert!(!rows[0].expanded, "an explicit closure must reach the row across page selection and reordering");
        app.panel_key("p", "p", KeyEvent::new(KeyCode::Right, KeyModifiers::NONE), json!({}));
        draw(&mut app, &mut terminal);
        draw(&mut app, &mut terminal);
        assert_eq!(app.pstate["p"].open.get("q"), Some(&true), "ordinary redraw cannot cancel the next optimistic opening");
    }

    #[tokio::test]
    async fn lazy_closed_publication_follows_page_title_after_insertion() { lazy_page_closure_case(false, "insert"); }

    #[tokio::test]
    async fn lazy_closed_snapshot_follows_page_title_after_insertion() { lazy_page_closure_case(true, "insert"); }

    #[tokio::test]
    async fn lazy_closed_publication_follows_page_title_after_removal() { lazy_page_closure_case(false, "remove"); }

    #[tokio::test]
    async fn lazy_closed_snapshot_follows_page_title_after_removal() { lazy_page_closure_case(true, "remove"); }

    #[tokio::test]
    async fn lazy_closed_publication_follows_page_title_after_reordering() { lazy_page_closure_case(false, "reorder"); }

    #[tokio::test]
    async fn lazy_closed_snapshot_follows_page_title_after_reordering() { lazy_page_closure_case(true, "reorder"); }

    #[tokio::test]
    async fn lazy_closed_publication_reaches_an_off_page_row_before_switching_back() { lazy_page_closure_case(false, "none"); }

    #[tokio::test]
    async fn lazy_closed_snapshot_reaches_an_off_page_row_before_switching_back() { lazy_page_closure_case(true, "none"); }

    #[tokio::test]
    async fn selecting_another_list_row_is_not_a_toggle_of_its_detail_rows() {
        // vqro-lead-secondary (255): rows of two details shared ids, so selecting B "changed" A's row.
        let (mut app, _) = app();
        let detail = |command: &str, expanded| json!({"items":[{"id":"deep","text":"deep","has_children":true,"expanded":expanded,"on_toggle":{"command":command}}]});
        app.ws.entries.insert("view/test".into(), json!({"kind":"panel","list_detail":{"requires":["list_detail"]},
            "items":[{"id":"a","text":"A","detail_panel":detail("x.a",false)},
                     {"id":"b","text":"B","detail_panel":detail("x.b",true)}]}));
        assert!(app.panel_key("test", "test", KeyEvent::new(KeyCode::Down, KeyModifiers::NONE), json!({})));
        assert!(app.message.is_empty(), "selection without toggle invoked a callback: {}", app.message);
    }

    #[tokio::test]
    async fn list_and_detail_row_ids_cannot_alias() {
        // vqro-lead-secondary (255): a list row with id "detail:deep" and a detail row "deep" shared one key.
        let (mut app, _) = app();
        app.ws.entries.insert("view/test".into(), json!({"kind":"panel","list_detail":{"requires":["list_detail"]},
            "items":[{"id":"detail:deep","text":"root","expanded":true,"on_toggle":{"command":"x.root"},
                "children":[{"text":"child"}],
                "detail_panel":{"items":[{"id":"deep","text":"deep","has_children":true,"expanded":false,"on_toggle":{"command":"x.detail"}}]}}]}));
        assert!(!app.panel_key("test", "test", KeyEvent::new(KeyCode::Char('z'), KeyModifiers::NONE), json!({})));
        assert!(app.message.is_empty(), "unchanged unhandled key invoked a callback: {}", app.message);
    }

    #[tokio::test]
    async fn detail_owner_and_row_ids_cannot_trade_characters() {
        // vqro-lead-secondary (cef follow-up): owner "a" + row "b\0c" and owner "a\0b" + row "c" made one key.
        let (mut app, _) = app();
        let detail = |id: &str, command: &str, expanded| json!({"items":[{"id":id,"text":"deep","has_children":true,"expanded":expanded,"on_toggle":{"command":command}}]});
        app.ws.entries.insert("view/test".into(), json!({"kind":"panel","list_detail":{"requires":["list_detail"]},
            "items":[{"id":"a","text":"A","detail_panel":detail("b\0c","x.a",false)},
                     {"id":"a\0b","text":"B","detail_panel":detail("c","x.b",true)}]}));
        assert!(app.panel_key("test", "test", KeyEvent::new(KeyCode::Down, KeyModifiers::NONE), json!({})));
        assert!(app.message.is_empty(), "owner/id fields aliased on selection: {}", app.message);
    }

    #[tokio::test]
    async fn a_lazy_row_in_a_detail_panel_reports_too() {
        // vqro-lead-secondary (239): the watcher saw only the list's rows, not the selected detail's.
        let (mut app, _) = app();
        let lazy = json!({"id":"deep","text":"deep","has_children":true,"on_toggle":{"command":"x.detail","args":{}}});
        app.ws.entries.insert("view/test".into(), json!({"kind":"panel","list_detail":{"requires":["list_detail"]},
            "items":[{"id":"e","text":"Ext","detail_panel":{"items":[lazy]}}]}));
        let key = |app: &mut App, code| app.panel_key("test", "test", KeyEvent::new(code, KeyModifiers::NONE), json!({}));
        key(&mut app, KeyCode::Tab);
        assert!(app.pstate["test"].detail_focus);
        key(&mut app, KeyCode::Right);
        assert_eq!(app.message, "running x.detail…");
        app.message.clear();
        key(&mut app, KeyCode::Left);
        assert_eq!(app.message, "running x.detail…");
    }

    #[tokio::test]
    async fn place_row_body_clicks_and_enter_run_its_own_command() {
        // Command-bearing place rows activate on click even when they have children.
        let (mut app, _) = app();
        let ws = json!({"id":"ws:vqro","text":"vqro","command":"workspaces.open","args":{"path":"/p"},"expanded":false,
            "on_toggle":{"command":"sidebar.place","args":{"id":"ws:vqro"}},"children":[{"text":"tab"}]});
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","items":[ws]}}}}));
        app.leaves = vec!["p".into()];
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(40, 6)).unwrap();
        let mut line = String::new();
        terminal.draw(|f| { app.draw_view(f, "p", Rect::new(0, 0, 40, 6), true, &Palette::default(), &Icons::new(None, false));
            let b = f.buffer_mut(); line = (0..40).map(|x| b[(x, 1)].symbol().to_string()).collect(); }).unwrap();
        let x = line.find("vqro").map(|i| line[..i].chars().count() as u16).unwrap();
        for _ in 0..2 {
            app.panel_click("p", "p", Position { x: x + 1, y: 1 }, MouseButton::Left, json!({}));
            assert_eq!(app.message, "running workspaces.open…", "the row has its own command");
            acknowledge_last_control(&mut app, "workspaces.open");
            app.message.clear();
        }
        let rows = panel::rows(&app.panel_value("p"), &app.pstate["p"]);
        assert!(!rows[0].expanded, "only the expander opens");
        app.panel_key("p", "p", KeyEvent::new(KeyCode::Enter, KeyModifiers::NONE), json!({}));
        assert_eq!(app.message, "running workspaces.open…", "keyboard activation is unchanged");
    }

    #[tokio::test]
    async fn shipped_status_prefix_binding_reaches_focused_panel_without_stealing_enter() {
        let fixture:Value=serde_json::from_str(include_str!("../../tests/fixtures/client/problems-binding.json")).unwrap();
        for count in [0,1,2] {
            let (mut app,_)=app();
            let mut items=vec![json!({"id":"ordinary","text":"Ordinary action","command":"client.palette"})];
            for n in 0..count {items.push(json!({"id":format!("condition{n}"),"text":"Tests unavailable","display_hint":"status","command":"client.prefix"}));}
            items.push(json!({"id":"draft","type":"composer","command":"send","prefill":"retained draft"}));
            app.load(&json!({"epoch":"e","seq":1,"entries":{"extension/keys":{"value":{"enabled":true}},"binding/keys.problems":{"value":fixture["binding"]},"view/p":{"value":{"kind":"panel","items":items}}}}));
            let mut terminal=ratatui::Terminal::new(ratatui::backend::TestBackend::new(80,18)).unwrap();
            terminal.draw(|f|{app.draw_view(f,"p",Rect::new(0,0,80,18),true,&Palette::default(),&Icons::default());}).unwrap();
            app.leaves=vec!["p".into()];app.hit.leaves=vec![("p".into(),Rect::new(0,0,80,18),Rect::new(1,1,78,16))];
            app.pstate.get_mut("p").unwrap().editing=Some("draft".into());
            app.on_key(KeyEvent::new(KeyCode::Char('g'),KeyModifiers::CONTROL));
            assert!(app.prefix_items().iter().any(|r|r.label=="Status"&&r.key.as_deref()==Some("B")));
            app.on_key(KeyEvent::new(KeyCode::Char('B'),KeyModifiers::NONE));
            assert!(match count{0=>app.overlay.is_none(),1=>matches!(app.overlay,Some(Overlay::Prefix{..})),_=>matches!(app.overlay,Some(Overlay::Popup{..}))},"prefix binding must dispatch from focused-panel context (count={count})");
            let selected=app.prefix_items().iter().position(|r|r.label=="Status").unwrap();
            app.overlay=Some(Overlay::Prefix{sel:selected});app.on_key(KeyEvent::new(KeyCode::Enter,KeyModifiers::NONE));
            assert!(match count{0=>app.overlay.is_none(),1=>matches!(app.overlay,Some(Overlay::Prefix{..})),_=>matches!(app.overlay,Some(Overlay::Popup{..}))},"prefix-menu Enter dispatch (count={count})");
            assert_eq!(app.pstate["p"].composers["draft"].editor.string(),"retained draft");assert!(app.command_submissions.is_empty());
            app.overlay=None;app.pstate.get_mut("p").unwrap().editing=None;app.pstate.get_mut("p").unwrap().sel=0;
            app.on_key(KeyEvent::new(KeyCode::Enter,KeyModifiers::NONE));assert!(matches!(app.overlay,Some(Overlay::Palette{..})),"plain Enter retains row activation");
        }
        let (mut app,_)=app();app.ws.entries.insert("view/t".into(),json!({"kind":"terminal"}));app.leaves=vec!["t".into()];
        app.run_command("client.panel",json!({"action":"status"}),json!({}),None);assert!(app.overlay.is_none(),"no focused-panel fallback from a terminal");
    }

    #[tokio::test]
    async fn status_contract_fallback_activation_uses_the_resolved_action() {
        let fixture:Value=serde_json::from_str(include_str!("../../tests/fixtures/client/status-fallbacks.json")).unwrap();
        for (index,case) in fixture["cases"].as_array().unwrap().iter().take(2).enumerate() {
            let (mut app,_)=app();let mut panel=case["panel"].clone();panel["kind"]=json!("panel");
            app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":panel}}}));
            let mut terminal=ratatui::Terminal::new(ratatui::backend::TestBackend::new(80,12)).unwrap();
            terminal.draw(|f|{app.draw_view(f,"p",Rect::new(0,0,80,12),true,&Palette::default(),&Icons::default());}).unwrap();
            let lifted=app.hit.title_actions.iter().any(|(_,_,a)|a["args"]["action"]=="status");
            assert_eq!(lifted,index==1,"{}",case["name"]);
            if lifted {app.status_action("p",json!({}),None);}else{app.panel_key("p","p",KeyEvent::new(KeyCode::Enter,KeyModifiers::NONE),json!({}));}
            assert!(matches!(app.overlay,Some(Overlay::Prefix{..})),"the resolved action must win over unsupported original");
        }
        let (mut app,_)=app();
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","items":[{"text":"Not shown","display_hint":"status","requires_absent":["layout_stack@1"],"command":"client.palette"}]}}}}));
        let mut terminal=ratatui::Terminal::new(ratatui::backend::TestBackend::new(80,12)).unwrap();
        terminal.draw(|f|{app.draw_view(f,"p",Rect::new(0,0,80,12),true,&Palette::default(),&Icons::default());}).unwrap();
        assert!(app.hit.title_actions.is_empty(),"use the full TUI feature set when collecting statuses");
    }

    #[tokio::test]
    async fn status_contract_intermediate_width_keeps_the_whole_condition_inline() {
        for width in [24,40] {
            let (mut app,_)=app();
            app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","items":[{"id":"condition","display_hint":"status","text":"Lengthy condition","short":"Long condition","command":"client.prefix"}]}}}}));
            let mut terminal=ratatui::Terminal::new(ratatui::backend::TestBackend::new(width,12)).unwrap();
            terminal.draw(|f|{app.draw_view(f,"p",Rect::new(0,0,width,12),true,&Palette::default(),&Icons::default());}).unwrap();
            let lifted=app.hit.title_actions.iter().any(|(_,_,a)|a["args"]["action"]=="status");
            assert_eq!(lifted,width==40,"a clipped condition must remain inline");
            assert_eq!(app.hit.panels["p"].row_ids.values().any(|id|id=="condition"),width==24);
        }
    }

    #[tokio::test]
    async fn inline_status_keyboard_uses_the_same_rows_as_paint() {
        for popup in [false,true] {
            let (mut app,_)=app();
            app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","items":[
                {"id":"condition","text":"Tests unavailable","style":"warn","display_hint":"status","command":"client.prefix"},
                {"id":"other","text":"Other action","command":"client.palette"}]}}}}));
            let key=if popup{"@popup"}else{"p"};
            if popup {app.overlay=Some(Overlay::Popup{view:"p".into(),width:40,ctx:json!({})});}
            let mut terminal=ratatui::Terminal::new(ratatui::backend::TestBackend::new(80,24)).unwrap();
            terminal.draw(|f|{if popup{app.draw_popup(f,Rect::new(0,0,80,24),&Palette::default(),&Icons::new(None,false),"p",40);}else{app.draw_view(f,"p",Rect::new(0,0,12,12),true,&Palette::default(),&Icons::new(None,false));}}).unwrap();
            assert_eq!(app.hit.panels[key].row_ids.get(&app.pstate[key].sel).map(String::as_str),Some("condition"));
            app.panel_key(key,"p",KeyEvent::new(KeyCode::Enter,KeyModifiers::NONE),json!({"panel":key,"panel_view":"p"}));
            assert!(matches!(app.overlay,Some(Overlay::Prefix{..})),"Enter must run the highlighted inline status, not the next action (popup={popup})");
        }
    }

    #[tokio::test]
    async fn inline_status_projection_changes_only_with_the_paint_after_resize() {
        for before in [12,80] {
            let (mut app,_)=app();
            app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","items":[
                {"id":"condition","text":"Tests unavailable","display_hint":"status","command":"client.prefix"},
                {"id":"other","text":"Other action","command":"client.palette"}]}}}}));
            let paint=|app:&mut App,width|{
                app.hit=Hit::default();
                let mut terminal=ratatui::Terminal::new(ratatui::backend::TestBackend::new(width,12)).unwrap();
                terminal.draw(|f|{app.draw_view(f,"p",Rect::new(0,0,width,12),true,&Palette::default(),&Icons::default());}).unwrap();
            };
            paint(&mut app,before);
            let selected=app.hit.panels["p"].row_ids[&app.pstate["p"].sel].clone();
            let after=if before==12{80}else{12};app.on_event(Event::Resize(after,12));
            assert_eq!(panel::rows(&app.panel_value("p"),&app.pstate["p"])[app.pstate["p"].sel].id,selected,"resize cannot flip the row projection before paint");
            paint(&mut app,after);
            let selected=&app.hit.panels["p"].row_ids[&app.pstate["p"].sel];
            assert_eq!(selected,if after==12{"condition"}else{"other"});
            app.panel_key("p","p",KeyEvent::new(KeyCode::Enter,KeyModifiers::NONE),json!({}));
            assert!(if after==12{matches!(app.overlay,Some(Overlay::Prefix{..}))}else{matches!(app.overlay,Some(Overlay::Palette{..}))});
        }
    }

    #[tokio::test]
    async fn zoom_title_and_narrow_footer_name_the_way_back() {
        let (mut app, _) = app();
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","title":"Pi","items":[{"text":"Hello"}]}}}}));
        app.leaves=vec!["p".into()]; app.zoomed=Some("p".into());
        for width in [20,40,80] {
            app.hit=Hit::default();
            let mut terminal=ratatui::Terminal::new(ratatui::backend::TestBackend::new(width,10)).unwrap();
            terminal.draw(|f| {app.draw_view(f,"p",Rect::new(0,0,width,9),true,&Palette::default(),&Icons::new(None,false));app.draw_status(f,Rect::new(0,9,width,1),&Palette::default(),&Icons::new(None,false));}).unwrap();
            let line=|y| (0..width).map(|x|terminal.backend().buffer()[(x,y)].symbol()).collect::<String>();
            assert!(line(0).contains("[Unzoom]"),"{}",line(0)); assert!(!line(0).contains("[Zoom]"));
            assert_eq!(line(0).contains("Esc back"),width>=30);
            if width==40 {assert!(line(9).contains("vqro ▾ Ctrl-g menu"),"{}",line(9));}
            let rect=app.hit.title_actions.iter().find(|(_,_,a)|a["command"]=="client.zoom").unwrap().0;
            app.hit.leaves=vec![("p".into(),Rect::new(0,0,width,9),Rect::new(1,1,width-2,7))];
            app.on_mouse(MouseEvent{kind:MouseEventKind::Down(MouseButton::Left),column:rect.x,row:rect.y,modifiers:KeyModifiers::NONE});
            assert!(app.zoomed.is_none(),"Unzoom click");app.zoomed=Some("p".into());
        }
        app.on_key(KeyEvent::new(KeyCode::Esc,KeyModifiers::NONE));assert!(app.zoomed.is_none());
    }

    #[tokio::test]
    async fn status_chip_is_in_top_border_click_and_pane_key_open_same_list() {
        let (mut app, _) = app();
        let fixture: Value = serde_json::from_str(include_str!("../../tests/fixtures/client/status-chip.json")).unwrap();
        let mut panel = fixture["panel"].clone(); panel["kind"] = json!("panel"); panel["title_right"] = json!("● idle");
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":panel}}}));
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(40, 10)).unwrap();
        terminal.draw(|f| { app.draw_view(f,"p",Rect::new(0,0,40,10),true,&Palette::default(),&Icons::new(None,false)); }).unwrap();
        let top: String = (0..40).map(|x| terminal.backend().buffer()[(x,0)].symbol()).collect();
        assert!(top.contains("[✗ Send failed +2]"),"{top}");
        assert!(top.find("Send failed").unwrap()<top.find("● idle").unwrap());
        let (r,_,a) = app.hit.title_actions.iter().find(|(_,_,a)|a["args"]["action"]=="status").cloned().expect("status hit");
        app.hit.leaves = vec![("p".into(),Rect::new(0,0,40,10),Rect::new(1,1,38,8))];
        app.on_mouse(MouseEvent{kind:MouseEventKind::Down(MouseButton::Left),column:r.x,row:r.y,modifiers:KeyModifiers::NONE});
        assert!(matches!(app.overlay,Some(Overlay::Popup{..})),"several items open a client-local panel");
        app.on_key(KeyEvent::new(KeyCode::Esc,KeyModifiers::NONE)); assert!(app.overlay.is_none());
        app.leaves=vec!["p".into()];
        app.ws.entries.insert("binding/status".into(),json!({"scope":"pane","key":"Enter","command":"client.panel","args":{"action":"status"}}));
        app.on_key(KeyEvent::new(KeyCode::Enter,KeyModifiers::NONE));
        assert!(matches!(app.overlay,Some(Overlay::Popup{..})));
        app.overlay=None;
        app.ws.live.insert("p".into(),json!({"items":[{"id":"one","display_hint":"status","text":"Tests unavailable","style":"warn","command":"client.panel","args":{"action":"last"}},{"id":"a","text":"a"},{"id":"b","text":"b"}]}));
        app.invalidate_panel("p");
        app.title_action("p",&a,json!({"panel":"p","panel_view":"p"}),None);
        assert!(app.overlay.is_none()); assert_eq!(app.pstate["p"].sel,1);
        app.ws.live.insert("p".into(),json!({"items":[{"id":"one","display_hint":"status","text":"Tests unavailable","short":"⚠ Tests unavail.","style":"warn","command":"testing.show"}]}));
        app.invalidate_panel("p"); app.hit=Hit::default();
        terminal.draw(|f| {app.draw_view(f,"p",Rect::new(0,0,40,10),true,&Palette::default(),&Icons::new(None,false));}).unwrap();
        let top: String=(0..40).map(|x|terminal.backend().buffer()[(x,0)].symbol()).collect();
        assert!(top.contains("[⚠ Tests unavail.]"),"{top}");assert!(!top.contains("⚠ ⚠"));
    }

    #[tokio::test]
    async fn narrow_title_overflow_keeps_original_input_menu_and_context_at_80_and_40() {
        for width in [80u16, 40] {
            let (mut app, _) = app();
            let actions = json!([
                {"text":"Clear failed and unconfirmed…","command":"example.clear","args":{"resource":"r2","rev":7},"input":"Confirm"},
                {"text":"Settings","menu":[{"label":"Inspect settings","command":"example.settings","args":{"resource":"r2"}}]}
            ]);
            app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel",
                "title":format!("Long synthetic title {}", "界".repeat(40)),"title_right":"● idle",
                "title_actions":actions.clone(),"items":[{"text":"Body"}]}}}}));
            let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(width, 7)).unwrap();
            let mut left = String::new();
            terminal.draw(|frame| {
                app.draw_view(frame, "p", Rect::new(0, 0, width, 7), true, &Palette::default(), &Icons::new(None, false));
                let start = app.hit.title_actions.iter().map(|(rect, _, _)| rect.x).min().unwrap();
                left = (0..start).map(|x| frame.buffer_mut()[(x, 0)].symbol().to_string()).collect();
            }).unwrap();
            app.hit.leaves = vec![("p".into(), Rect::new(0, 0, width, 7), Rect::new(1, 1, width - 2, 5))];
            assert!(left.contains('…'), "title must mark clipping, not rely on the overflow button: {left}");
            let hit = if width == 40 {
                app.hit.title_actions.iter().find(|(_, _, action)| action["_tui_title_overflow"].is_array()).unwrap().clone()
            } else {
                app.hit.title_actions.iter().find(|(_, _, action)| action["command"] == "example.clear").unwrap().clone()
            };
            assert!(hit.0.width > 0 && hit.0.right() <= width);
            app.on_mouse(MouseEvent { kind:MouseEventKind::Down(MouseButton::Left),column:hit.0.x,row:hit.0.y,modifiers:KeyModifiers::NONE });
            if width == 40 {
                let (items, ctx) = match &app.overlay {
                    Some(Overlay::Menu { items, ctx, .. }) => (items.clone(), ctx.clone()),
                    _ => panic!("overflow opens a menu, never executes an action"),
                };
                assert_eq!(items.len(), 2);
                assert_eq!(ctx["panel"], "p");
                assert_eq!(items[0].title_action, Some(("p".into(), actions[0].clone())));
                // A publication may replace the declaration while this menu is open. Do not rebind by index.
                app.ws.entries.get_mut("view/p").unwrap()["title_actions"][0] = json!({"text":"Other","command":"example.other"});
                app.activate_item(items[0].clone(), ctx.clone(), None);
                match &app.overlay {
                    Some(Overlay::Input { item, ctx, .. }) => {
                        assert_eq!(item.command, "example.clear");
                        assert_eq!(item.args, json!({"resource":"r2","rev":7}));
                        assert_eq!(ctx["panel"], "p");
                    }
                    _ => panic!("the original input declaration survives overflow"),
                }
                app.overlay = None;
                app.activate_item(items[1].clone(), ctx, None);
                match &app.overlay {
                    Some(Overlay::Menu { items, ctx, .. }) => {
                        assert_eq!(items[0].command, "example.settings");
                        assert_eq!(ctx["panel"], "p");
                    }
                    _ => panic!("a dropped menu action still opens its own menu"),
                }
            } else {
                assert!(matches!(&app.overlay, Some(Overlay::Input { item, .. }) if item.command == "example.clear"));
            }
        }
    }

    #[tokio::test]
    async fn popup_title_actions_and_ellipsis_use_the_popup_context_at_80_and_40() {
        for width in [80u16, 40] {
            let (mut app, _) = app();
            app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel",
                "title":"Long popup title ".repeat(12),"title_right":"● idle","title_actions":[{"text":"Clear failed and unconfirmed…",
                    "command":"example.clear","args":{"resource":"r2"},"input":"Confirm"}],"items":[{"text":"Body"}]}}}}));
            app.overlay = Some(Overlay::Popup { view:"p".into(),width,ctx:json!({"resource":"r2","layout":"main","path":[4]}) });
            let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(width, 12)).unwrap();
            let mut left = String::new();
            terminal.draw(|frame| {
                app.draw_popup(frame, Rect::new(0, 0, width, 12), &Palette::default(), &Icons::new(None, false), "p", width);
                let (rect, _, _) = app.hit.title_actions.iter().find(|(_, key, _)| key == "@popup").unwrap();
                left = (0..rect.x).map(|x| frame.buffer_mut()[(x, rect.y)].symbol().to_string()).collect();
            }).unwrap();
            assert!(left.contains('…'), "popup title must mark clipping: {left}");
            let (rect, _, _) = app.hit.title_actions.iter().find(|(_, key, _)| key == "@popup").unwrap().clone();
            app.on_mouse(MouseEvent { kind:MouseEventKind::Down(MouseButton::Left),column:rect.x,row:rect.y,modifiers:KeyModifiers::NONE });
            if width == 40 {
                let (item, ctx) = match &app.overlay {
                    Some(Overlay::Menu { items, ctx, .. }) => (items[0].clone(), ctx.clone()),
                    _ => panic!("narrow popup exposes its dropped action"),
                };
                app.activate_item(item, ctx, None);
            }
            match &app.overlay {
                Some(Overlay::Input { item, ctx, .. }) => {
                    assert_eq!(item.command, "example.clear");
                    assert_eq!(ctx["panel_view"], "p");
                    assert_eq!(ctx["resource"], "r2");
                    assert_eq!(ctx["layout"], "main");
                    assert_eq!(ctx["path"], json!([4]));
                }
                _ => panic!("popup action preserves its input and originating context"),
            }
        }
    }

    #[tokio::test]
    async fn title_actions_sit_in_the_frame_and_run_by_click_or_key() {
        let (mut app, _) = app();
        let menu = json!([{"label":"Stop","command":"agents.stop"},{"label":"Bridge terminal","command":"agents.bridge"}]);
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","title":"Pi","title_right":"● idle","title_right_style":"ok",
            "title_actions":[{"text":"⚙","menu":menu},{"text":"↓","command":"client.panel","args":{"action":"last"}},{"text":""},{"text":"no command"}],
            "items":[{"text":"first"},{"text":"second"},{"text":"third"}]}}}}));
        let draw = |app: &mut App, w: u16| -> String {
            app.hit = Hit::default();
            let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(w, 6)).unwrap();
            let mut top = String::new();
            terminal.draw(|f| { app.draw_view(f, "p", Rect::new(0, 0, w, 6), true, &Palette::default(), &Icons::new(None, false));
                let b = f.buffer_mut(); top = (0..w).map(|x| b[(x, 0)].symbol().to_string()).collect(); }).unwrap();
            app.hit.leaves = vec![("p".into(), Rect::new(0, 0, w, 6), Rect::new(1, 1, w - 2, 4))];
            top
        };
        let top = draw(&mut app, 40);
        assert!(top.trim_end_matches(['┐', '─']).ends_with(" [⚙] [↓] ● idle "), "buttons, then the status, at the frame's right end: {top}");
        assert_eq!(app.hit.title_actions.len(), 2, "entries without a label or a command/menu are skipped");
        let cell = |top: &str, s: &str| top.find(s).map(|i| top[..i].chars().count() as u16).unwrap();
        let click = |app: &mut App, x: u16| { app.on_mouse(MouseEvent { kind: MouseEventKind::Down(MouseButton::Left), column: x, row: 0, modifiers: KeyModifiers::NONE }); };
        // A command runs in the panel's context (client.panel acts on this panel); the frame takes no extra line.
        click(&mut app, cell(&top, "[↓]") + 1);
        assert_eq!(app.pstate["p"].sel, 2);
        // A menu opens; its entries carry the panel's context.
        click(&mut app, cell(&top, "[⚙]") + 1);
        match &app.overlay { Some(Overlay::Menu { items, ctx, .. }) => {
            assert_eq!(items.iter().map(|i| i.command.as_str()).collect::<Vec<_>>(), ["agents.stop", "agents.bridge"]);
            assert_eq!(ctx["panel"], "p");
        } _ => panic!("the ⚙ menu opens") }
        // By key: client.panel {action: "title", index}, the first by default.
        app.overlay = None;
        app.run_command("client.panel", json!({"action":"title"}), json!({"panel":"p","panel_view":"p"}), None);
        assert!(matches!(app.overlay, Some(Overlay::Menu { .. })), "the first title action by key");
        app.run_command("client.panel", json!({"action":"title","index":7}), json!({"panel":"p","panel_view":"p"}), None);
        assert!(app.message.contains("no title action 7"), "{}", app.message);
        // Too narrow for the title: the buttons are not drawn clickable over a cut-off title.
        draw(&mut app, 12);
        assert!(app.hit.title_actions.is_empty());
    }

    #[tokio::test]
    async fn while_typing_a_click_on_a_scrolled_up_row_opens_it_in_place() {
        let (mut app, _) = app();
        let mut items: Vec<Value> = (0..40).map(|i| json!({"type":"text","text":format!("message {i}"),"focusable":true})).collect();
        items.insert(10, json!({"id":"act","text":"Activity · 7 tools","children":[{"text":"✓ bash ls"},{"text":"✓ read README.md"}]}));
        items.push(json!({"type":"composer","id":"c","text":"Message","pin":"bottom","command":"agents.send"}));
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","follow":true,"items":items}}}}));
        app.leaves = vec!["p".into()];
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(60, 16)).unwrap();
        let mut draw = |app: &mut App| -> Vec<String> {
            let mut out = Vec::new();
            terminal.draw(|f| { app.draw_view(f, "p", Rect::new(0, 0, 60, 16), true, &Palette::default(), &Icons::new(None, false));
                let b = f.buffer_mut(); out = (0..16).map(|y| (0..60).map(|x| b[(x, y)].symbol().to_string()).collect::<String>()).collect(); }).unwrap();
            out
        };
        draw(&mut app);
        let st = app.pstate.get_mut("p").unwrap();
        st.editing = Some("c".into());
        st.composers.entry("c".into()).or_insert_with(|| Composer::new(&json!({"type":"composer"}))).editor = crate::ui_model::composer::Editor::new("draft", None, None);
        draw(&mut app);
        // Scroll to the actual rendered group, not a fixed wheel count tied to
        // the composer's old height (the box now reserves two rule rows).
        let screen = (0..40).find_map(|_| {
            app.panel_scroll("p", "p", Position { x: 3, y: 4 }, true, json!({}));
            let screen = draw(&mut app);
            // Leave room for its children: a group on the last visible line
            // legitimately scrolls when it expands, changing the click's y.
            screen.iter().position(|l| l.contains("Activity · 7 tools")).is_some_and(|y| y <= 4).then_some(screen)
        }).expect("the group is in view after scrolling up");
        let y = screen.iter().position(|l| l.contains("Activity · 7 tools")).unwrap() as u16;
        for (x, expanded) in [(1u16, true), (6, true), (1, false)] { // caret opens, text is inert, caret closes
            let top = app.pstate["p"].top;
            app.panel_click("p", "p", Position { x, y }, MouseButton::Left, json!({}));
            let after = draw(&mut app);
            assert_eq!(app.pstate["p"].top, top, "opening the group does not scroll the view");
            assert!(after[y as usize].contains("Activity · 7 tools"), "group moved from y={y} after click x={x}; before={screen:#?}; after={after:#?}");
            assert!(after.iter().any(|l| l.contains("Activity · 7 tools")), "the view stays where it was: {after:#?}");
            assert_eq!(app.pstate["p"].editing.as_deref(), Some("c"), "typing goes on");
            assert_eq!(app.pstate["p"].composers["c"].editor.string(), "draft", "the draft is not sent");
            assert!(!app.message.starts_with("running agents.send"), "{}", app.message);
            assert_eq!(after.iter().any(|l| l.contains("✓ bash ls")), expanded, "only caret clicks toggle: {after:#?}");
        }
    }

    /// relay-158: clicking a control inside the conversation (a pager chip, a row with a command) while scrolled up
    /// runs that control and never moves the conversation, typing or not; new output arriving afterwards (a busy
    /// agent) does not pull the reader to the end either.
    #[tokio::test]
    async fn clicking_controls_in_a_scrolled_up_conversation_never_moves_it_at_80_and_40() {
        for width in [80u16, 40] {
            for typing in [false, true] {
                for target in ["chip", "row", "menu"] {
                    let (mut app, _) = app();
                    let items = |n: usize| -> Vec<Value> {
                        let mut items: Vec<Value> = (0..n).map(|i| json!({"type":"text","id":format!("m{i:02}"),"text":format!("message {i:02}"),"focusable":true})).collect();
                        items.insert(20, json!({"id":"pager:t","type":"chips","text":"3-11 of 11 tools","chips":[
                            {"text":"‹ Prev","short":"‹","command":"x.table_page","args":{"direction":"prev"}},
                            {"text":"· 3-11 of 11 ·","style":"dim"},{"text":"Next ›","style":"dim"}]}));
                        items.insert(22, json!({"id":"act","text":"Open the table","command":"x.open","menu":[{"label":"Copy output","command":"x.copy"}]}));
                        items.push(json!({"type":"composer","id":"c","text":"Message","pin":"bottom","command":"agents.send"}));
                        items
                    };
                    app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","follow":true,"items":items(60)}}}}));
                    app.leaves = vec!["p".into()];
                    let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(width, 16)).unwrap();
                    let mut draw = |app: &mut App| -> Vec<String> {
                        let mut out = Vec::new();
                        terminal.draw(|f| { app.draw_view(f, "p", Rect::new(0, 0, width, 16), true, &Palette::default(), &Icons::new(None, false));
                            let b = f.buffer_mut(); out = (0..16).map(|y| (0..width).map(|x| b[(x, y)].symbol().to_string()).collect::<String>()).collect(); }).unwrap();
                        out
                    };
                    let first = |screen: &[String]| screen.iter().find_map(|l| l.find("message ").map(|x| l[x..x + 10].to_string()));
                    draw(&mut app);
                    if typing { app.pstate.get_mut("p").unwrap().editing = Some("c".into()); draw(&mut app); }
                    let needle = if target == "chip" { "Prev" } else { "Open the table" };
                    let screen = (0..60).find_map(|_| {
                        app.panel_scroll("p", "p", Position { x: 3, y: 4 }, true, json!({}));
                        let screen = draw(&mut app);
                        screen.iter().position(|l| l.contains(needle)).is_some_and(|y| (2..8).contains(&y)).then_some(screen)
                    }).expect("the control is in view after scrolling up");
                    let case = format!("{target} typing={typing} width={width}");
                    assert!(app.pstate["p"].manual_scroll, "{case}: scrolled up");
                    let top = app.pstate["p"].top;
                    let pos = if target == "chip" {
                        let rect = app.hit.panels["p"].chips.iter().find(|(_, _, chip)| *chip == 0).expect("pager chip hit").0;
                        Position::new(rect.x, rect.y)
                    } else {
                        let y = screen.iter().position(|l| l.contains(needle)).unwrap() as u16;
                        Position::new(screen[y as usize].find(needle).unwrap() as u16 + 2, y)
                    };
                    let button = if target == "menu" { MouseButton::Right } else { MouseButton::Left };
                    app.panel_click("p", "p", pos, button, json!({}));
                    if target == "menu" { assert!(app.overlay.is_some(), "{case}: the row menu opened"); app.overlay = None; }
                    else {
                        let command = if target == "chip" { "x.table_page" } else { "x.open" };
                        assert_eq!(app.message, format!("running {command}…"), "{case}: the control ran");
                    }
                    let after = draw(&mut app);
                    assert!(app.pstate["p"].manual_scroll, "{case}: still scrolled up");
                    assert_eq!(app.pstate["p"].top, top, "{case}: the conversation did not move");
                    assert_eq!(first(&after), first(&screen), "{case}: same first message");
                    assert_eq!(app.pstate["p"].editing.as_deref(), typing.then_some("c"), "{case}: typing state kept");
                    // A busy agent keeps publishing output: the reader stays where they are.
                    app.on_event_record(&json!({"epoch":"e","seq":2,"type":"view.content","data":{"view":"p","content":{"kind":"panel","follow":true,"items":items(64)}}}));
                    let streamed = draw(&mut app);
                    assert_eq!(first(&streamed), first(&screen), "{case}: new output does not pull the reader to the end\n{streamed:#?}");
                }
            }
        }
    }

    /// relay-153: typing, deleting, moving the caret, new lines and paste in the input never move a scrolled-up
    /// conversation; at the end the last message stays visible. Only sending follows the end.
    #[tokio::test]
    async fn editing_the_input_never_moves_the_conversation_at_80_and_40() {
        for width in [80u16, 40] {
            for scrolled in [false, true] {
                let (mut app, _) = app();
                let mut items: Vec<Value> = (0..60).map(|i| json!({"type":"text","text":format!("message {i:02}"),"focusable":true})).collect();
                items.push(json!({"type":"composer","id":"c","text":"Message","pin":"bottom","command":"agents.send","rows":3}));
                app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","follow":true,"items":items}}}}));
                app.leaves = vec!["p".into()];
                let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(width, 16)).unwrap();
                let mut draw = |app: &mut App| -> Vec<String> {
                    let mut out = Vec::new();
                    terminal.draw(|f| { app.draw_view(f, "p", Rect::new(0, 0, width, 16), true, &Palette::default(), &Icons::new(None, false));
                        let b = f.buffer_mut(); out = (0..16).map(|y| (0..width).map(|x| b[(x, y)].symbol().to_string()).collect::<String>()).collect(); }).unwrap();
                    out
                };
                let first = |screen: &[String]| screen.iter().find_map(|l| l.find("message ").map(|x| l[x..x + 10].to_string()));
                draw(&mut app);
                app.pstate.get_mut("p").unwrap().editing = Some("c".into());
                draw(&mut app);
                if scrolled { for _ in 0..6 { app.panel_scroll("p", "p", Position { x: 3, y: 4 }, true, json!({})); } }
                let before = draw(&mut app);
                let (top, manual) = (app.pstate["p"].top, app.pstate["p"].manual_scroll);
                assert_eq!(manual, scrolled, "width{width}");
                let keys = [KeyEvent::new(KeyCode::Char('h'), KeyModifiers::NONE), KeyEvent::new(KeyCode::Char(' '), KeyModifiers::NONE),
                    KeyEvent::new(KeyCode::Char('x'), KeyModifiers::NONE), KeyEvent::new(KeyCode::Backspace, KeyModifiers::NONE),
                    KeyEvent::new(KeyCode::Backspace, KeyModifiers::ALT), KeyEvent::new(KeyCode::Backspace, KeyModifiers::CONTROL),
                    KeyEvent::new(KeyCode::Char('h'), KeyModifiers::CONTROL | KeyModifiers::ALT),
                    KeyEvent::new(KeyCode::Char('h'), KeyModifiers::CONTROL), KeyEvent::new(KeyCode::Char('\x08'), KeyModifiers::CONTROL),
                    KeyEvent::new(KeyCode::Char('w'), KeyModifiers::CONTROL), KeyEvent::new(KeyCode::Char('d'), KeyModifiers::ALT),
                    KeyEvent::new(KeyCode::Delete, KeyModifiers::CONTROL),
                    KeyEvent::new(KeyCode::Left, KeyModifiers::NONE), KeyEvent::new(KeyCode::Right, KeyModifiers::NONE),
                    KeyEvent::new(KeyCode::Home, KeyModifiers::NONE), KeyEvent::new(KeyCode::End, KeyModifiers::NONE),
                    KeyEvent::new(KeyCode::Enter, KeyModifiers::SHIFT), KeyEvent::new(KeyCode::Up, KeyModifiers::NONE)];
                for k in keys {
                    app.panel_key("p", "p", k, json!({}));
                    let after = draw(&mut app);
                    assert_eq!(app.pstate["p"].editing.as_deref(), Some("c"), "{k:?}: still typing");
                    assert_eq!(app.pstate["p"].manual_scroll, scrolled, "{k:?} width{width}: scroll mode kept");
                    if scrolled {
                        assert_eq!(app.pstate["p"].top, top, "{k:?} width{width}: a scrolled-up reader stays put");
                        assert_eq!(first(&after), first(&before), "{k:?} width{width}: same first message\n{after:#?}");
                    } else {
                        assert!(after.iter().any(|l| l.contains("message 59")), "{k:?} width{width}: the end stays visible\n{after:#?}");
                    }
                }
                app.paste_text("pasted\nlines");
                let after = draw(&mut app);
                if scrolled { assert_eq!(first(&after), first(&before), "paste width{width}"); }
                else { assert!(after.iter().any(|l| l.contains("message 59")), "paste width{width}"); }
            }
        }
    }

    #[tokio::test]
    async fn terminal_live_notice_draws_beside_stream_and_clears_without_mutating_entry() {
        let (mut app, _) = app();
        let entry=json!({"kind":"terminal","resource":"r1"});
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/t":{"value":entry}},
            "resources":[{"id":"r1","kind":"terminal","state":"finished","argv":["sh"]}],
            "live":{"t":{"notice":{"text":"new shell after restart","style":"warn"}}}}));
        app.hit.leaves.push(("t".into(),Rect::new(0,0,60,6),Rect::new(1,1,58,4)));
        let mut terminal=ratatui::Terminal::new(ratatui::backend::TestBackend::new(60,6)).unwrap();
        terminal.draw(|frame| {app.draw_view(frame,"t",Rect::new(0,0,60,6),true,&Palette::default(),&Icons::new(None,false));}).unwrap();
        let screen:String=terminal.backend().buffer().content.iter().map(|cell|cell.symbol()).collect();
        assert!(screen.contains("new shell after restart"),"{screen}");
        assert_eq!(app.ws.entries["view/t"],entry);
        assert_eq!(app.terms["t"].size,(58,3),"notice reserves a line rather than injecting output");
        assert_eq!(app.hit.leaves[0].2,Rect::new(1,2,58,3));
        assert!(app.terminal_pos("t",Position{x:1,y:1},false).is_none(),"notice clicks are not terminal input coordinates");
        app.ws.live.insert("t".into(),json!({"notice":null}));
        terminal.draw(|frame| {app.draw_view(frame,"t",Rect::new(0,0,60,6),true,&Palette::default(),&Icons::new(None,false));}).unwrap();
        let screen:String=terminal.backend().buffer().content.iter().map(|cell|cell.symbol()).collect();
        assert!(!screen.contains("new shell after restart"));
        assert_eq!(app.terms["t"].size,(58,4));
    }

    #[tokio::test]
    async fn terminal_live_notice_cannot_rebind_attach_keys_or_paste_even_through_fallback() {
        for fallback in [false, true] {
            for live_kind in ["panel", "unsupported"] {
                let (a, b) = tokio::io::duplex(1 << 16);
                let (ar, aw) = tokio::io::split(a); let (br, bw) = tokio::io::split(b);
                let (client, _) = Peer::spawn(ar, aw); let (server, mut incoming) = Peer::spawn(br, bw);
                let (tx, mut rx) = mpsc::unbounded_channel();
                let mut app = App::new(client, tx);
                let stored = json!({"kind":"terminal","resource":"r1"});
                let shown = if fallback { "f" } else { "t" };
                let entries = if fallback {
                    json!({"view/t":{"value":{"kind":"x.unknown","fallback":"f"}},"view/f":{"value":stored}})
                } else { json!({"view/t":{"value":stored}}) };
                let mut live = json!({});
                live[shown] = json!({"resource":"r2","kind":live_kind,"notice":{"text":"read-only notice"}});
                app.load(&json!({"epoch":"e","seq":1,"entries":entries,"live":live,
                    "resources":[{"id":"r1","kind":"terminal","state":"live"},{"id":"r2","kind":"terminal","state":"live"}]}));
                app.connected = true; app.overlay = None; app.leaves = vec!["t".into()];
                app.hit.leaves.push(("t".into(),Rect::new(0,0,60,6),Rect::new(1,1,58,4)));
                let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(60,6)).unwrap();
                terminal.draw(|f| { app.draw_view(f,"t",Rect::new(0,0,60,6),true,&Palette::default(),&Icons::new(None,false)); }).unwrap();
                assert_eq!(app.terms["t"].resource, "r1");
                assert_eq!(app.view_kind("t"), "terminal");
                let screen:String = terminal.backend().buffer().content.iter().map(|cell|cell.symbol()).collect();
                assert!(screen.contains("read-only notice"));
                let request = tokio::time::timeout(std::time::Duration::from_secs(5), incoming.recv()).await.unwrap().unwrap();
                let Incoming::Request { id, method, params } = request else { panic!("attach request expected") };
                assert_eq!(method, "resource.attach"); assert_eq!(params["resource"], "r1");
                server.respond(id, Ok(json!({"stream":17})));
                app.on_msg(tokio::time::timeout(std::time::Duration::from_secs(5), rx.recv()).await.unwrap().unwrap());
                assert_eq!(app.terms["t"].stream, Some(17));
                terminal.draw(|f|{app.draw_view(f,"t",Rect::new(0,0,60,6),true,&Palette::default(),&Icons::new(None,false));}).unwrap();
                app.on_event(Event::Key(KeyEvent::new(KeyCode::Char('k'), KeyModifiers::NONE)));
                app.paste("paste");
                for expected in [b"k".as_slice(), b"paste".as_slice()] {
                    let message = tokio::time::timeout(std::time::Duration::from_secs(5), incoming.recv()).await.unwrap().unwrap();
                    let Incoming::Notification { method, params } = message else { panic!("input notification expected") };
                    assert_eq!(method, "stream.input"); assert_eq!(params["stream"], 17);
                    assert_eq!(B64.decode(params["data"].as_str().unwrap()).unwrap(), expected);
                }
                assert_eq!(app.ws.entries[&format!("view/{shown}")], stored);
            }
        }
    }

    #[tokio::test]
    async fn terminal_ancestor_live_fallback_or_requires_cannot_change_attach_keys_or_paste() {
        for change in ["fallback", "requires_displace", "requires_activate"] {
            let (a, b) = tokio::io::duplex(1 << 16);
            let (ar, aw) = tokio::io::split(a); let (br, bw) = tokio::io::split(b);
            let (client, _) = Peer::spawn(ar, aw); let (server, mut incoming) = Peer::spawn(br, bw);
            let (tx, mut rx) = mpsc::unbounded_channel();
            let mut app = App::new(client, tx);
            let ancestor = match change {
                "fallback" => json!({"kind":"x.unknown","fallback":"f1"}),
                "requires_displace" => json!({"kind":"panel","requires":["x.unsupported"],"fallback":"f1"}),
                _ => json!({"kind":"panel","fallback":"f1","items":[{"text":"persisted panel"}]}),
            };
            let live = if change == "requires_activate" { json!({"fallback":"f2","requires":["x.unsupported"]}) }
                else { json!({"fallback":"f2","requires":[]}) };
            app.load(&json!({"epoch":"e","seq":1,"entries":{
                "view/t":{"value":ancestor},
                "view/f1":{"value":{"kind":"terminal","resource":"r1"}},
                "view/f2":{"value":{"kind":"terminal","resource":"r2"}}},
                "live":{"t":live},
                "resources":[{"id":"r1","kind":"terminal","state":"live"},{"id":"r2","kind":"terminal","state":"live"}]}));
            app.connected = true; app.overlay = None; app.leaves = vec!["t".into()];
            app.hit.leaves.push(("t".into(),Rect::new(0,0,60,6),Rect::new(1,1,58,4)));
            let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(60,6)).unwrap();
            terminal.draw(|f| { app.draw_view(f,"t",Rect::new(0,0,60,6),true,&Palette::default(),&Icons::new(None,false)); }).unwrap();
            if change == "requires_activate" {
                assert_eq!(app.shown_view("t").0.as_deref(), Some("t"));
                assert_eq!(app.view_kind("t"), "panel");
                assert!(!app.terms.contains_key("t"));
                app.on_event(Event::Key(KeyEvent::new(KeyCode::Char('k'), KeyModifiers::NONE)));
                app.paste("paste");
                assert!(tokio::time::timeout(std::time::Duration::from_millis(50), incoming.recv()).await.is_err(),
                        "live requires may not activate a terminal or send key/paste input");
            } else {
                assert_eq!(app.shown_view("t").0.as_deref(), Some("f1"));
                assert_eq!(app.terms["t"].resource, "r1");
                let request = tokio::time::timeout(std::time::Duration::from_secs(5), incoming.recv()).await.unwrap().unwrap();
                let Incoming::Request { id, method, params } = request else { panic!("attach request expected") };
                assert_eq!(method, "resource.attach"); assert_eq!(params["resource"], "r1");
                server.respond(id, Ok(json!({"stream":17})));
                app.on_msg(tokio::time::timeout(std::time::Duration::from_secs(5), rx.recv()).await.unwrap().unwrap());
                terminal.draw(|f|{app.draw_view(f,"t",Rect::new(0,0,60,6),true,&Palette::default(),&Icons::new(None,false));}).unwrap();
                app.on_event(Event::Key(KeyEvent::new(KeyCode::Char('k'), KeyModifiers::NONE)));
                app.paste("paste");
                for expected in [b"k".as_slice(), b"paste".as_slice()] {
                    let message = tokio::time::timeout(std::time::Duration::from_secs(5), incoming.recv()).await.unwrap().unwrap();
                    let Incoming::Notification { method, params } = message else { panic!("input notification expected") };
                    assert_eq!(method, "stream.input"); assert_eq!(params["stream"], 17);
                    assert_eq!(B64.decode(params["data"].as_str().unwrap()).unwrap(), expected);
                }
            }
            assert_eq!(app.ws.entries["view/t"], ancestor);
        }
    }

    #[tokio::test]
    async fn panel_only_live_fallback_requires_and_presentation_remain_dynamic() {
        for ancestor in [json!({"kind":"x.unknown","fallback":"p1"}),
                         json!({"kind":"panel","fallback":"p1","items":[{"text":"old root"}]})] {
            let (mut app, _) = app();
            app.load(&json!({"epoch":"e","seq":1,"entries":{
                "view/t":{"value":ancestor},
                "view/p1":{"value":{"kind":"panel","items":[{"text":"old fallback"}]}},
                "view/p2":{"value":{"kind":"panel","items":[{"text":"stored rows"}]}}},
                "live":{"t":{"fallback":"p2","requires":["x.unsupported"]},
                        "p2":{"title":"live panel","items":[{"text":"live rows"}]}}}));
            assert_eq!(app.shown_view("t").0.as_deref(), Some("p2"));
            assert_eq!(app.view_kind("t"), "panel");
            assert_eq!(app.panel_value("t")["title"], "live panel");
            assert_eq!(app.panel_value("t")["items"][0]["text"], "live rows");
        }
    }

    #[tokio::test]
    async fn terminal_notice_rejects_fresh_wheel_motion_but_keeps_owned_drag_release() {
        async fn input(incoming: &mut crate::rpc::IncomingReceiver) -> Vec<u8> {
            let next = tokio::time::timeout(std::time::Duration::from_secs(5), incoming.recv()).await.unwrap().unwrap();
            let Incoming::Notification { method, params } = next else { panic!("stream input expected") };
            assert_eq!(method, "stream.input"); assert_eq!(params["stream"], 41);
            B64.decode(params["data"].as_str().unwrap()).unwrap()
        }
        for tracking in [true, false] {
            let (a, b) = tokio::io::duplex(1 << 16);
            let (ar, aw) = tokio::io::split(a); let (br, bw) = tokio::io::split(b);
            let (client, _) = Peer::spawn(ar, aw); let (_server, mut incoming) = Peer::spawn(br, bw);
            let (tx, _) = mpsc::unbounded_channel();
            let mut app = App::new(client, tx);
            app.load(&json!({"epoch":"e","seq":1,"entries":{"view/t":{"value":{"kind":"terminal","resource":"r1"}},
                "doc/settings/tui":{"value":{"terminal_engine":"vt100","wheel_arrows":true}}},
                "resources":[{"id":"r1","kind":"terminal","state":"live"}],
                "live":{"t":{"notice":{"text":"read-only notice"}}}}));
            app.connected = false; app.overlay = None; app.leaves = vec!["t".into()];
            app.hit.leaves.push(("t".into(),Rect::new(0,0,60,6),Rect::new(1,1,58,4)));
            let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(60,6)).unwrap();
            terminal.draw(|f| { app.draw_view(f,"t",Rect::new(0,0,60,6),true,&Palette::default(),&Icons::new(None,false)); }).unwrap();
            let term = app.terms.get_mut("t").unwrap(); term.stream = Some(41);
            term.emu.process(if tracking { b"\x1b[?1003h\x1b[?1006h" } else { b"\x1b[?1049h" });
            app.stream_view.insert(41, "t".into());
            let event = |kind, row| MouseEvent {kind,column:1,row,modifiers:KeyModifiers::NONE};
            for kind in [MouseEventKind::ScrollUp, MouseEventKind::ScrollDown, MouseEventKind::Moved] {
                app.on_mouse(event(kind, 1)); // read-only notice, before the stream's first row
            }
            assert!(app.typed.is_none(), "notice generated no mouse bytes or alternate-screen arrow input");
            assert!(tokio::time::timeout(std::time::Duration::from_millis(50), incoming.recv()).await.is_err());
            app.on_mouse(event(MouseEventKind::ScrollDown, 2));
            let wheel = input(&mut incoming).await;
            if tracking {
                assert!(wheel.starts_with(b"\x1b[<65;1;1"));
                app.on_mouse(event(MouseEventKind::Moved, 2));
                assert!(input(&mut incoming).await.starts_with(b"\x1b[<"));
                app.on_mouse(event(MouseEventKind::Down(MouseButton::Left), 2));
                input(&mut incoming).await;
                assert_eq!(app.mouse_owner.as_deref(), Some("t"));
                app.on_mouse(event(MouseEventKind::Drag(MouseButton::Left), 1));
                assert!(input(&mut incoming).await.starts_with(b"\x1b[<"), "owned drag still clamps onto stream");
                app.on_mouse(event(MouseEventKind::Up(MouseButton::Left), 1));
                assert!(input(&mut incoming).await.ends_with(b"m"), "owned release is delivered");
                assert!(app.mouse_owner.is_none());
            } else {
                assert_eq!(wheel, b"\x1b[B\x1b[B\x1b[B", "inner alternate-screen wheel still sends arrows");
            }
        }
    }

    #[tokio::test]
    async fn pane_titles_fall_back_to_the_programs_title() {
        let (mut app, _) = app();
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/t":{"value":{"kind":"terminal","resource":"r1"}}},
            "resources":[{"id":"r1","kind":"terminal","state":"live","argv":["/bin/bash"],"title":"vim notes.md"}]}));
        assert_eq!(app.view_title("t"), "vim notes.md");
        app.leaves = vec!["t".into()];
        let backend = ratatui::backend::TestBackend::new(60, 6);
        let mut terminal = ratatui::Terminal::new(backend).unwrap();
        let mut buf = Buffer::empty(Rect::new(0, 0, 60, 6));
        terminal.draw(|f| { app.draw_view(f, "t", Rect::new(0, 0, 60, 5), true, &Palette::default(), &Icons::new(None, false)); buf = f.buffer_mut().clone(); }).unwrap();
        let top: String = (0..60).map(|x| buf[(x, 0)].symbol().to_string()).collect();
        assert!(top.contains(" vim notes.md "), "the border shows the program's title: {top}");
        app.load(&json!({"epoch":"e","seq":2,"entries":{"view/t":{"value":{"kind":"terminal","resource":"r1"}}},
            "resources":[{"id":"r1","kind":"terminal","state":"live","argv":["/bin/bash"],"title":" ","name":"build"}]}));
        assert_eq!(app.view_title("t"), "build", "a name the user gave wins; a blank title is no title");
    }

    #[tokio::test]
    async fn disconnected_command_events_drop_cached_names() {
        let(mut app,_)=app();let epoch=app.ws.epoch.clone();
        app.on_event_record(&json!({"epoch":epoch,"seq":1,"type":"command","data":{"name":"temporary","available":true}}));
        assert!(app.ws.commands.contains_key("temporary"));
        app.on_event_record(&json!({"epoch":epoch,"seq":2,"type":"command","data":{"name":"temporary","available":false}}));
        assert!(!app.ws.commands.contains_key("temporary"));
    }

    #[tokio::test]
    async fn text_inputs_require_explicit_prefill_and_preserve_rename_context() {
        let (mut app, _) = app();
        app.ws.entries.insert("workspace/active".into(), json!({"layout": "main"}));
        app.ws.entries.insert("layout/main".into(), json!({"tabs": [{"title": "Named tab", "node": {"view": "form"}}], "active": 0}));
        app.ws.entries.insert("view/form".into(), json!({"kind": "panel", "title": "Agent r8", "items": []}));
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(80, 24)).unwrap();
        terminal.draw(|frame| app.draw(frame)).unwrap();
        let pane = app.ctx_leaf(0);
        for (entry, expected) in [
            (json!({"command": "any.prompt", "input": "Prompt"}), ""),
            (json!({"command": "any.prompt", "input": "Prompt", "prefill": "explicit text"}), "explicit text"),
            (json!({"command": "any.prompt", "input": "Prompt", "prefill": ""}), ""),
            (json!({"command": "any.rename", "input": "Name", "prefill": {"context": "title"}}), "Agent r8"),
            (json!({"command": "any.prompt", "input": "Prompt", "prefill": {"context": "missing"}}), ""),
        ] {
            app.activate_item(Item::from_entry(&entry), pane.clone(), None);
            assert!(matches!(&app.overlay, Some(Overlay::Input { text, .. }) if text == expected));
        }
        let tab = app.ctx_tab(&[], 0);
        assert_eq!(tab["tab_title"], "Named tab");
        assert_eq!(pane["tab_title"], "Named tab");
        app.activate_item(Item::from_entry(&json!({"command": "any.rename", "input": "Name", "prefill": {"context": "tab_title"}})), tab, None);
        assert!(matches!(&app.overlay, Some(Overlay::Input { text, .. }) if text == "Named tab"));
        app.ws.entries.insert("view/row-form".into(), json!({"kind": "panel", "items": [{"text": "Edit", "command": "any.edit", "input": "Value", "prefill": "row initial value"}]}));
        app.panel_key("row-form", "row-form", KeyEvent::new(KeyCode::Enter, KeyModifiers::NONE), pane.clone());
        assert!(matches!(&app.overlay, Some(Overlay::Input { text, .. }) if text == "row initial value"));
        app.options_menu(&json!({"command": "any.option", "value": "implicit value", "options": [{"label": "Custom", "input": "Value"}]}), pane.clone(), None);
        app.activate_overlay();
        assert!(matches!(&app.overlay, Some(Overlay::Input { text, .. }) if text.is_empty()));
        app.options_menu(&json!({"command": "any.option", "value": "implicit value", "options": [{"label": "Custom", "input": "Value", "prefill": "explicit option"}]}), pane, None);
        app.activate_overlay();
        assert!(matches!(&app.overlay, Some(Overlay::Input { text, .. }) if text == "explicit option"));
    }

    #[tokio::test]
    async fn owner_unset_hello_reaches_the_real_snapshot_and_renderer() {
        let root=tempfile::Builder::new().prefix("own-ui").tempdir().unwrap();let socket=crate::transport::test_endpoint(root.path());
        let core=crate::server::start(socket.clone(),root.path().join("st"),false,crate::server::Backend::Fake,None).unwrap();
        let(owner,_,_)=client::connect_as(&socket,"owner","owner").await.unwrap();
        owner.call("workspace.apply",json!({"ops":[{"op":"delete","key":crate::principal::OWNER_KEY}]})).await.unwrap();
        let(peer,_,hello)=client::connect_with_identity(&socket,"owner-ui",Some(crate::principal::Identity::Owner)).await.unwrap();
        let snap=snapshot_for_client(&peer,&hello).await.unwrap();assert_eq!(snap["client_owner_unset"],true);
        let(tx,_)=mpsc::unbounded_channel();let mut app=App::new(peer,tx);app.load(&snap);
        let mut terminal=ratatui::Terminal::new(ratatui::backend::TestBackend::new(120,30)).unwrap();terminal.draw(|f|app.draw(f)).unwrap();
        let screen:String=terminal.backend().buffer().content.iter().map(|c|c.symbol()).collect();assert!(screen.contains("OWNER UNSET"));
        crate::server::shutdown(&core).await;
    }

    #[tokio::test]
    async fn owner_unset_notice_is_visible_without_extensions_and_in_safe_mode() {
        let(mut app,_)=app();
        app.load(&json!({"epoch":"boot","seq":1,"entries":{},"client_owner_unset":true}));
        let mut terminal=ratatui::Terminal::new(ratatui::backend::TestBackend::new(120,30)).unwrap();
        for safe in [false,true] {
            app.ws.safe_mode=safe;terminal.draw(|f|app.draw(f)).unwrap();
            let screen:String=terminal.backend().buffer().content.iter().map(|c|c.symbol()).collect();
            assert!(screen.contains("OWNER UNSET"),"safe={safe}: {screen}");assert!(screen.contains("bootstrap"));
        }
        // A cache refresh is not a new hello and must not silently assign this connection an owner.
        app.load(&json!({"epoch":"boot","seq":2,"entries":{}}));
        terminal.draw(|f|app.draw(f)).unwrap();
        let screen:String=terminal.backend().buffer().content.iter().map(|c|c.symbol()).collect();assert!(screen.contains("OWNER UNSET"));
        app.load(&json!({"epoch":"boot","seq":3,"entries":{},"client_owner_unset":false}));
        terminal.draw(|f|app.draw(f)).unwrap();
        let screen:String=terminal.backend().buffer().content.iter().map(|c|c.symbol()).collect();assert!(!screen.contains("OWNER UNSET"));
    }

    #[tokio::test]
    async fn backend_notice_is_drawn_even_with_an_alternative_backend_and_tracks_events() {
        let (mut app, _) = app();
        app.load(&json!({"epoch":"boot","seq":1,"entries":{},"providers":{
            "alternative":{"role":"backend","connected":true}},"backend_notice":"Configured backend is unreachable"}));
        let mut terminal=ratatui::Terminal::new(ratatui::backend::TestBackend::new(100,24)).unwrap();
        terminal.draw(|f|app.draw(f)).unwrap();
        let screen:String=terminal.backend().buffer().content.iter().map(|c|c.symbol()).collect();
        assert!(screen.contains("Configured backend is unreachable"),"{screen}");
        app.on_event_record(&json!({"epoch":"boot","seq":2,"type":"provider","data":{
            "name":"configured","state":{"role":"backend","connected":true},"backend_notice":null}}));
        terminal.draw(|f|app.draw(f)).unwrap();
        let screen:String=terminal.backend().buffer().content.iter().map(|c|c.symbol()).collect();
        assert!(!screen.contains("Configured backend is unreachable"));
        app.on_event_record(&json!({"epoch":"boot","seq":3,"type":"entries","data":{
            "changes":[],"backend_notice":"New default is unavailable"}}));
        terminal.draw(|f|app.draw(f)).unwrap();
        let screen:String=terminal.backend().buffer().content.iter().map(|c|c.symbol()).collect();
        assert!(screen.contains("New default is unavailable"),"{screen}");
    }

    #[tokio::test]
    async fn connecting_notice_is_drawn_and_extension_expiry_replaces_it() {
        let (mut app, _) = app();
        app.load(&json!({"epoch":"boot","seq":1,"entries":{},"backend_notice":"connecting to herdr…"}));
        let mut terminal=ratatui::Terminal::new(ratatui::backend::TestBackend::new(100,24)).unwrap();
        terminal.draw(|f|app.draw(f)).unwrap();
        let screen:String=terminal.backend().buffer().content.iter().map(|c|c.symbol()).collect();
        assert!(screen.contains("connecting to herdr…"),"{screen}");
        app.on_event_record(&json!({"epoch":"boot","seq":2,"type":"extension","data":{
            "name":"herdr","state":{"status":"running"},"backend_notice":"herdr is not connected"}}));
        terminal.draw(|f|app.draw(f)).unwrap();
        let screen:String=terminal.backend().buffer().content.iter().map(|c|c.symbol()).collect();
        assert!(!screen.contains("connecting to herdr…"));
        assert!(screen.contains("herdr is not connected"),"{screen}");
    }

    #[tokio::test]
    async fn clipped_status_message_marks_the_cut_without_replacing_its_meaning() {
        for width in [40u16, 80] {
            let (mut app, _) = app();
            app.connected = true;
            app.owner_unset = false;
            app.ws.backends_connected.insert("fixture".into());
            app.message = format!("Status {}", "long message ".repeat(30));
            let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(width, 1)).unwrap();
            terminal.draw(|frame| app.draw_status(frame, Rect::new(0, 0, width, 1), &Palette::default(), &Icons::default())).unwrap();
            let text: String = terminal.backend().buffer().content.iter().map(|cell| cell.symbol()).collect();
            assert!(text.contains("vqro ▾") && text.contains("Status"), "recovery badge and original message start remain: {text}");
            assert!(text.trim_end().ends_with('…'), "cut message must not look complete: {text}");
            assert!(!text.contains(" menu"), "an actual message must not become startup guidance");
            assert!(app.hit.badge.right() <= width);
        }
    }

    #[tokio::test]
    async fn r105_followup_startup_key_hint_compacts_by_fit_not_real_messages() {
        for setting in ["full","short"] {for width in [40,45,80] {
            let (mut app,_)=app();app.connected=true;app.owner_unset=false;app.ws.backends_connected.insert("fixture".into());
            app.ws.entries.insert("doc/settings/tui".into(),json!({"key_labels":setting}));
            app.set_key_hint("click vqro or press ",&app.prefix()," for the menu");
            let prefix=app.key_labels(&app.prefix());let full=app.message_label();
            let compact=9+icons::width(&full)>width;
            let mut terminal=ratatui::Terminal::new(ratatui::backend::TestBackend::new(width,1)).unwrap();
            terminal.draw(|f|app.draw_status(f,Rect::new(0,0,width,1),&Palette::default(),&Icons::default())).unwrap();
            let text:String=terminal.backend().buffer().content.iter().map(|c|c.symbol()).collect();
            if compact {assert_eq!(text.trim(),format!("vqro ▾ {prefix} menu"));}
            else {assert!(text.contains(&full),"wide startup hint stays complete: {text}");}
            if width==80 {
                app.ws.backends_connected.clear();
                terminal.draw(|f|app.draw_status(f,Rect::new(0,0,width,1),&Palette::default(),&Icons::default())).unwrap();
                let text:String=terminal.backend().buffer().content.iter().map(|c|c.symbol()).collect();
                assert!(text.contains(&format!("choices. {prefix} menu")),"backend warning is preserved with a separated compact hint: {text}");
                app.ws.backends_connected.insert("fixture".into());
            }
            app.message="Real status: backend C-g unavailable".into();
            terminal.draw(|f|app.draw_status(f,Rect::new(0,0,width,1),&Palette::default(),&Icons::default())).unwrap();
            let text:String=terminal.backend().buffer().content.iter().map(|c|c.symbol()).collect();
            assert!(text.contains("Real status: backend C-g"),"real messages are not replaced: {text}");assert!(!text.contains(&format!("{prefix} menu")));
        }}
    }

    #[tokio::test]
    async fn key_labels_default_full_short_and_unknown_work_without_extensions() {
        let (mut app,_)=app();
        app.ws.safe_mode=true;
        app.ws.entries.insert("binding/modified".into(),json!({"key":"C-S-Left","command":"client.focus","label":"modified"}));
        app.on_key(KeyEvent::new(KeyCode::Char('g'),KeyModifiers::CONTROL));
        let mut terminal=ratatui::Terminal::new(ratatui::backend::TestBackend::new(100,24)).unwrap();
        for (setting,prefix,modified) in [(None,"Ctrl-g","Ctrl-Shift-Left"),(Some("short"),"C-g","C-S-Left"),(Some("unknown"),"Ctrl-g","Ctrl-Shift-Left")] {
            if let Some(setting)=setting {app.ws.entries.insert("doc/settings/tui".into(),json!({"key_labels":setting}));}
            terminal.draw(|f|app.draw(f)).unwrap();
            let screen:String=terminal.backend().buffer().content.iter().map(|c|c.symbol()).collect();
            assert!(screen.contains(prefix),"{screen}");
            assert!(screen.contains(modified),"{screen}");
        }
        assert_eq!(app.prefix(),"C-g","matching/storage remains canonical");
        app.set_key_hint("", "C-g ,", " → settings");
        assert_eq!(app.message_label(),"Ctrl-g , → settings");
        app.ws.entries.insert("doc/settings/tui".into(),json!({"key_labels":"short"}));
        assert_eq!(app.message_label(),"C-g , → settings","cached hints follow the current choice");
        app.ws.entries.insert("doc/settings/tui".into(),json!({"key_labels":"full"}));
        app.message="backend C-g unavailable".into();
        assert_eq!(app.message_label(),"backend C-g unavailable","identifiers in arbitrary messages are not key hints");
    }

    #[tokio::test]
    async fn failed_extensions_have_builtin_restart_recovery_without_settings() {
        let (mut app,_)=app();
        app.load(&json!({"epoch":"boot","seq":1,"entries":{"extension/pi":{"version":1,"value":{"argv":["missing"],"enabled":true}}},
            "extensions":{"pi":{"status":"failed","crashes":0,"crashes_total":3,"last_exit":"signal9",
                "failure":{"kind":"crash_budget","at_ms":1234,"crashes":3,"window_seconds":300}}}}));
        let rows=app.prefix_items();
        let restart=rows.iter().find(|r|r.binding["command"]=="vqro.extension.restart" && r.binding["args"]["name"]=="pi").expect("built-in recovery restart row");
        assert!(restart.label.contains("restart pi"));
        let mut terminal=ratatui::Terminal::new(ratatui::backend::TestBackend::new(100,24)).unwrap();
        terminal.draw(|f|app.draw(f)).unwrap();
        let badge=app.hit.buttons.iter().find(|(_,item,_)|item.command=="client.prefix").expect("failed recovery badge").0;
        app.on_mouse(MouseEvent {kind:MouseEventKind::Down(MouseButton::Left),column:badge.x,row:badge.y,modifiers:KeyModifiers::NONE});
        assert!(matches!(app.overlay,Some(Overlay::Prefix{..})),"failed badge opens built-in recovery without an extension");
        app.ws.safe_mode=true;
        assert!(app.prefix_items().iter().any(|r|r.binding["command"]=="vqro.extension.restart"),"recovery remains reachable; core still controls safe-mode admission");
    }

    #[tokio::test]
    async fn command_focus_targets_a_visible_view_without_kind_policy() {
        let (mut app, _) = app();
        app.ws.entries.insert("workspace/active".into(), json!({"layout": "test"}));
        app.ws.entries.insert("layout/test".into(), json!({"split": "h", "children": [{"view": "list"}, {"view": "detail"}]}));
        for view in ["list", "detail"] {
            app.ws.entries.insert(format!("view/{view}"), json!({"kind": "panel", "items": []}));
        }
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(80, 24)).unwrap();
        app.run_command("client.focus",json!({"view":"detail"}),json!({}),None);
        terminal.draw(|frame| app.draw(frame)).unwrap();
        assert_eq!(app.leaves[app.focus], "detail");
        app.run_command("client.focus",json!({"view":"missing"}),json!({}),None);
        terminal.draw(|frame| app.draw(frame)).unwrap();
        assert_eq!(app.leaves[app.focus], "detail", "a hidden/missing view is ignored, never opened");
    }

    fn snapshot(seq: u64, value: &str) -> Value {
        json!({"epoch": "boot", "seq": seq, "entries": {"doc/test/value": {"version": seq, "value": value}}})
    }

    fn delta(seq: u64, value: &str) -> Incoming {
        Incoming::Notification { method: "event".into(), params: json!({
            "epoch": "boot", "seq": seq, "type": "entries", "data": {"changes": [
                {"key": "doc/test/value", "version": seq, "value": value}
            ]}
        }) }
    }

    fn resource_event(seq: u64, data: Value, partial: bool) -> Incoming {
        let mut params = json!({"epoch": "boot", "seq": seq, "type": "resource", "data": data});
        if partial {
            params["partial"] = json!(true);
        }
        Incoming::Notification { method: "event".into(), params }
    }

    #[tokio::test]
    async fn compact_popup_f_reaches_each_facet_without_new_shortcuts() {
        let(mut app,_)=app();
        app.ws.entries.insert("view/test".into(),json!({"kind":"panel","pages":[{"title":"Extensions","compact_facets":true,
            "facets":[{"key":"show","label":"Show"},{"key":"kind","label":"Kind"},{"key":"category","label":"Category"}],
            "items":[{"id":"a","text":"alpha","facets":{"show":"On","kind":"runtime","category":"Agents"}}]}]}));
        app.overlay=Some(Overlay::Popup{view:"test".into(),width:80,ctx:json!({})});
        app.on_popup_key(KeyEvent::new(KeyCode::Char('f'),KeyModifiers::NONE));
        let Some(Overlay::Menu{items,ctx,..})=&app.overlay else {panic!("facet chooser missing")};
        assert_eq!(items.len(),3);assert!(items[2].label.contains("Category"));
        let (command,args,ctx)=(items[2].command.clone(),items[2].args.clone(),ctx.clone());
        app.run_command(&command,args,ctx,None);
        let Some(Overlay::Menu{items,..})=&app.overlay else {panic!("value menu missing")};
        assert!(items.iter().any(|item| item.label=="Agents"));
    }

    #[tokio::test]
    async fn the_focused_detail_is_a_full_panel_with_pages_filter_facets_and_sort() {
        let(mut app,_)=app();
        let provides=json!({"title":"Provides","facets":[{"key":"kind","label":"Show"}],"sorts":[{"key":"name","label":"name"}],"items":[
            {"text":"command · b","facets":{"kind":"command"},"sort":{"name":"b"}},{"text":"view · a","facets":{"kind":"view"},"sort":{"name":"a"}}]});
        let detail=json!({"title":"Ext","pages":[{"title":"About","items":[{"type":"text","text":"about","focusable":true}]},provides]});
        app.ws.entries.insert("view/test".into(),json!({"kind":"panel","list_detail":{"requires":["list_detail"]},"pages":[{"title":"P1","items":[{"id":"e","text":"Ext","detail_panel":detail}]},{"title":"P2","items":[]}]}));
        let key=|app:&mut App,code|app.panel_key("test","test",KeyEvent::new(code,KeyModifiers::NONE),json!({}));
        key(&mut app,KeyCode::Tab);assert!(app.pstate["test"].detail_focus);
        key(&mut app,KeyCode::Char(']'));
        let st=&app.pstate["test"];assert_eq!((st.page,st.detail.as_ref().unwrap().page,st.detail_focus),(0,1,true),"] moves the detail's pages, not the list's");
        key(&mut app,KeyCode::Char('f'));assert_eq!(app.pstate["test"].detail.as_ref().unwrap().facets.get("kind").map(String::as_str),Some("command"));
        key(&mut app,KeyCode::Char('s'));assert_eq!(app.pstate["test"].detail.as_ref().unwrap().sort,Some(0));
        key(&mut app,KeyCode::Char('/'));assert!(app.filtering.is_some()&&app.filter_detail);
        app.on_filter_key(KeyEvent::new(KeyCode::Char('b'),KeyModifiers::NONE));
        let st=&app.pstate["test"];assert_eq!((st.filter.as_str(),st.detail.as_ref().unwrap().filter.as_str()),("","b"),"/ filters the focused detail");
        app.on_filter_key(KeyEvent::new(KeyCode::Enter,KeyModifiers::NONE));
        key(&mut app,KeyCode::BackTab);assert!(!app.pstate["test"].detail_focus);
        key(&mut app,KeyCode::Char(']'));assert_eq!(app.pstate["test"].page,1,"with the list focused, ] moves the list's pages");
        // client.panel names a pane and acts on its facets and sort.
        let ctx=json!({"panel":"test","panel_view":"test"});
        app.pstate.get_mut("test").unwrap().page=0;
        app.run_command("client.panel",json!({"action":"facet","pane":"detail","key":"kind","value":"view"}),ctx.clone(),None);
        assert_eq!(app.pstate["test"].detail.as_ref().unwrap().facets.get("kind").map(String::as_str),Some("view"));
        app.run_command("client.panel",json!({"action":"sort","pane":"detail"}),ctx,None);assert_eq!(app.pstate["test"].detail.as_ref().unwrap().sort,None);
    }

    #[tokio::test]
    async fn generic_details_keep_chip_keys_paging_and_prefix_recovery() {
        let(mut app,_)=app();
        let items=(0..10).map(|i|json!({"id":format!("row{i}"),"text":format!("Row {i}"),"detail_panel":{"items":[],"toolbar":[{"type":"chips","chips":[{"text":"one","command":"client.quit"},{"text":"two"}]}]}})).collect::<Vec<_>>();
        app.ws.entries.insert("view/test".into(),json!({"kind":"panel","list_detail":{"requires":["list_detail"]},"items":items}));
        app.pstate.entry("test".into()).or_default().page_step=3;
        app.panel_key("test","test",KeyEvent::new(KeyCode::PageDown,KeyModifiers::NONE),json!({}));assert_eq!(app.pstate["test"].sel,3);
        app.panel_key("test","test",KeyEvent::new(KeyCode::Tab,KeyModifiers::NONE),json!({}));assert!(app.pstate["test"].detail_focus);
        app.panel_key("test","test",KeyEvent::new(KeyCode::Right,KeyModifiers::NONE),json!({}));assert_eq!(app.pstate["test"].detail.as_ref().unwrap().chip,1);
        app.panel_key("test","test",KeyEvent::new(KeyCode::Left,KeyModifiers::NONE),json!({}));assert_eq!(app.pstate["test"].detail.as_ref().unwrap().chip,0);assert!(app.pstate["test"].detail_focus);
        app.pstate.get_mut("test").unwrap().detail.as_mut().unwrap().manual_scroll=true;
        app.panel_key("test","test",KeyEvent::new(KeyCode::Enter,KeyModifiers::NONE),json!({}));assert!(!app.quit,"off-screen action must be revealed before execution");
        app.panel_key("test","test",KeyEvent::new(KeyCode::BackTab,KeyModifiers::NONE),json!({}));assert!(!app.pstate["test"].detail_focus);
        app.overlay=Some(Overlay::Popup{view:"test".into(),width:100,ctx:json!({})});app.filtering=Some("@popup".into());
        app.on_key(KeyEvent::new(KeyCode::Char('g'),KeyModifiers::CONTROL));assert!(matches!(app.overlay,Some(Overlay::Prefix{..})));assert!(app.filtering.is_none());
    }

    #[tokio::test]
    async fn safe_snapshot_and_reconnect_preserve_unapplied_choices_and_dismissal() {
        let (mut app,_) = app();let snap=json!({"epoch":"one","seq":1,"safe_mode":true,"safe_mode_allow":[],"entries":{"extension/draft":{"value":{"argv":["false"]}}}});
        app.load(&snap);app.safe_selected.insert("draft".into());app.load(&snap);
        assert!(app.safe_selected.contains("draft"));
        app.overlay=None;let mut later=snap.clone();later["epoch"]=json!("two");
        app.reconnected(app.peer.clone(),&later);assert!(app.overlay.is_none(),"reconnect must not steal focus");assert!(app.safe_selected.contains("draft"));
    }

    #[tokio::test]
    async fn slow_composer_reply_cannot_write_through_the_global_client_sink() {
        // No sender means no global file write is possible; do not inspect or mutate the real HOME to prove it.
        assert!(crate::send_timing::unit_global_client_sink_disabled());
        let (a,b)=tokio::io::duplex(1<<16);
        let (ar,aw)=tokio::io::split(a);let (br,bw)=tokio::io::split(b);
        let (client,_)=Peer::spawn(ar,aw);let (server,mut incoming)=Peer::spawn(br,bw);
        let (tx,mut rx)=mpsc::unbounded_channel();let mut app=App::new(client.clone(),tx);
        let sent=ComposerSend {key:"fixture".into(),row:"compose".into(),text:"private fixture draft".into(),send_id:1,detail_for:None,queued:false};
        let started=std::time::Instant::now();
        app.invoke_then("fixture.send",json!({"text":"private fixture draft","context":{"send_id":"d:00000000000000000000000000000001"}}),Some(sent));
        let completed=tokio::time::timeout(std::time::Duration::from_secs(30),async {
            let Some(Incoming::Request {id,method,..})=incoming.recv().await else {panic!("missing composer invocation")};
            assert_eq!(method,"command.invoke");
            tokio::time::sleep(std::time::Duration::from_millis(1100)).await;
            server.respond(id,Ok(json!({"outcome":"accepted"})));
            loop {
                let Some(message)=rx.recv().await else {panic!("missing command reply")};
                let message=match message {Msg::ControlCommandReply {reply,..}=>*reply,other=>other};
                if let Msg::CommandReply {result,..}=message {break result;}
            }
        }).await;
        client.close();server.close();
        assert!(completed.expect("bounded slow composer workflow expired").is_ok());
        assert!(started.elapsed()>std::time::Duration::from_secs(1));
        assert!(crate::send_timing::unit_global_client_sink_disabled());
    }

    #[tokio::test]
    async fn crowded_pinned_statuses_keep_the_composer_and_controls_visible() {
        let (mut app,_) = app();
        let mut items:Vec<Value>=(0..12).map(|n|json!({"text":format!("Delivered {n}")})).collect();
        items.extend([json!({"text":"6 more queued","pin":"bottom"}),json!({"text":"Queued A","pin":"bottom"}),
            json!({"text":"Queued B","pin":"bottom"}),json!({"type":"composer","id":"c","pin":"bottom","placeholder":"Message human","command":"fixture.queue"})]);
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","items":items}}}}));
        app.leaves=vec!["p".into()];
        let buffer=draw_test_panel(&mut app);
        let text:String=buffer.content.iter().map(|cell|cell.symbol()).collect();
        assert!(text.contains("Message human"),"{text}");assert!(text.contains("Send"),"{text}");
        assert!(!app.hit.panels["p"].composers.is_empty());
    }

    #[tokio::test]
    async fn explicit_edit_uses_the_target_content_limit_and_lifetime() {
        for maximum in [None,Some(3),Some(32)] {
            let (mut app,_) = app();
            app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","items":[{"type":"composer","id":"c","max_bytes":65536}]}}}}));
            if let Some(maximum)=maximum {app.ws.entries.insert("view/q".into(),json!({"kind":"panel","items":[{"type":"composer","id":"c","max_bytes":maximum}]}));}
            app.leaves=vec!["p".into(),"q".into()];
            app.composer_command(&json!({"panel":"q","row":"c","action":"edit","text":"four"}),&json!({"panel_view":"p"}));
            if maximum.is_none() {assert!(!app.pstate.contains_key("q"));}
            else {assert_eq!(app.pstate["q"].composers["c"].editor.string(),if maximum==Some(3){""}else{"four"});}
        }
    }

    #[tokio::test]
    async fn popup_edit_uses_the_displayed_input_for_declared_view_and_popup_key() {
        for target in ["q","@popup"] {
            let (mut app,_) = app();
            app.load(&json!({"epoch":"e","seq":1,"entries":{
                "view/p":{"value":{"kind":"panel","items":[]}},
                "view/q":{"value":{"kind":"panel","items":[{"type":"composer","id":"c","command":"fixture.queue"}]}}
            }}));
            app.leaves=vec!["p".into()];
            app.overlay=Some(Overlay::Popup {view:"q".into(),width:70,ctx:json!({})});
            app.composer_command(&json!({"panel":"@popup","row":"c"}),&json!({"panel_view":"q"}));
            app.composer_command(&json!({"panel":target,"row":"c","action":"edit","text":"popup draft"}),&json!({"panel":"@popup","panel_view":"q"}));
            assert_eq!(app.pstate["@popup"].composers["c"].editor.string(),"popup draft");
            assert!(!app.pstate.contains_key("q"));
            assert!(matches!(&app.overlay,Some(Overlay::Popup{view,..}) if view=="q"));
            app.on_event(Event::Key(KeyEvent::new(KeyCode::Char('x'),KeyModifiers::NONE)));
            assert_eq!(app.pstate["@popup"].composers["c"].editor.string(),"popup draftx");
        }
    }

    #[tokio::test]
    async fn queue_popup_edit_transfers_keyboard_focus_only_after_success() {
        for newer in [false,true] {
            let (mut app,_) = app();
            app.load(&json!({"epoch":"e","seq":1,"entries":{
                "view/p":{"value":{"kind":"panel","items":[{"type":"composer","id":"c","command":"fixture.queue"}]}},
                "view/queue":{"value":{"kind":"panel","items":[{"text":"Edit","command":"agents.send_edit"}]}}
            }}));
            app.leaves=vec!["p".into()];
            app.composer_command(&json!({"panel":"p","row":"c"}),&json!({}));
            if newer {app.pstate.get_mut("p").unwrap().composers.get_mut("c").unwrap().editor.insert("newer");}
            app.overlay=Some(Overlay::Popup {view:"queue".into(),width:70,ctx:json!({})});
            app.on_msg(Msg::CommandReply {connection:app.connection,name:"agents.send_edit".into(),ctx:json!({"panel":"@popup","panel_view":"queue"}),composer:None,resize:None,
                result:Ok(json!({"client":{"composer":{"panel":"p","row":"c","action":"edit","text":"restored"}}}))});
            assert_eq!(app.pstate["p"].composers["c"].editor.string(),if newer {"newer"}else{"restored"});
            if newer {assert!(matches!(app.overlay,Some(Overlay::Popup{..})));}
            else {
                assert!(app.overlay.is_none());
                app.on_event(Event::Key(KeyEvent::new(KeyCode::Char('x'),KeyModifiers::NONE)));
                assert_eq!(app.pstate["p"].composers["c"].editor.string(),"restoredx");
            }
        }
    }

    #[tokio::test]
    async fn history_keys_and_commands_recall_only_the_focused_input_without_sending() {
        let (mut app,_) = app();
        app.load(&json!({"epoch":"e","seq":1,"entries":{
            "view/p":{"value":{"kind":"panel","items":[{"type":"composer","id":"c","prefill":"draft"}]}},
            "view/q":{"value":{"kind":"panel","items":[{"type":"composer","id":"c"}]}}
        }}));
        app.leaves=vec!["p".into(),"q".into()];
        app.composer_command(&json!({"panel":"p"}),&json!({}));
        app.pstate.get_mut("p").unwrap().composers.get_mut("c").unwrap().record_submission("old\nmessage");
        for code in [KeyCode::Up,KeyCode::Up] {app.on_event(Event::Key(KeyEvent::new(code,KeyModifiers::NONE)));}
        assert_eq!(app.pstate["p"].composers["c"].editor.string(),"old\nmessage");
        assert_eq!(app.pstate["p"].composers["c"].editor.cursor,0);
        app.on_event(Event::Key(KeyEvent::new(KeyCode::Esc,KeyModifiers::NONE)));
        app.composer_command(&json!({"panel":"p","action":"next"}),&json!({}));
        assert_eq!(app.pstate["p"].composers["c"].editor.string(),"draft");
        app.composer_command(&json!({"panel":"q","action":"previous"}),&json!({}));
        assert_eq!(app.pstate["q"].composers["c"].editor.string(),"");
        app.composer_command(&json!({"panel":"p","action":"previous"}),&json!({}));
        app.on_event(Event::Paste("edited ".into()));
        app.composer_command(&json!({"panel":"p","action":"next"}),&json!({}));
        assert_eq!(app.pstate["p"].composers["c"].editor.string(),"edited old\nmessage");
        assert!(app.command_submissions.is_empty());
    }

    #[tokio::test]
    async fn queued_replies_settle_their_own_recoveries_in_both_orders() {
        for reverse in [false,true] {
            let (mut app,_) = app();
            let row=json!({"type":"composer","id":"c","command":"fixture.queue","clear_on_submit":true});
            app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","items":[row]}}}}));
            app.composer_command(&json!({"panel":"p"}),&json!({}));
            app.leaves=vec!["p".into()];
            let c=app.pstate.get_mut("p").unwrap().composers.get_mut("c").unwrap();
            c.send_id=1;c.editor.insert("A");c.begin_send(&row).unwrap();
            c.send_id=2;c.editor.insert("B");c.begin_send(&row).unwrap();
            for id in if reverse {[2,1]}else{[1,2]} {
                let result=if id==1 {Err(crate::rpc::RpcError::new("overloaded","not admitted"))}else{Ok(json!({"outcome":"recorded"}))};
                app.on_msg(Msg::CommandReply {connection:app.connection,name:"fixture.queue".into(),ctx:json!({}),resize:None,
                    composer:Some(ComposerSend {key:"p".into(),row:"c".into(),text:if id==1{"A"}else{"B"}.into(),send_id:id,detail_for:None,queued:true}),result});
            }
            let c=&app.pstate["p"].composers["c"];
            assert_eq!(c.recoveries.len(),1);assert_eq!(c.recoveries[0].text,"A");assert!(!c.recoveries[0].pending);
            app.composer_command(&json!({"panel":"p","row":"c","action":"recover","submission":1}),&json!({}));
            assert_eq!(app.pstate["p"].composers["c"].editor.string(),"A");
            assert!(app.command_submissions.is_empty());
        }
    }

    #[tokio::test]
    async fn queue_first_composer_clears_before_reply_and_keeps_newer_input() {
        let (a, b) = tokio::io::duplex(1 << 16);
        let (ar, aw) = tokio::io::split(a); let (br, bw) = tokio::io::split(b);
        let (client, _) = Peer::spawn(ar, aw); let (server, mut incoming) = Peer::spawn(br, bw);
        let (tx, mut rx) = mpsc::unbounded_channel();
        let mut app = App::new(client, tx);
        let item = json!({"type":"composer","id":"c","command":"fixture.queue","clear_on_submit":true,"prefill":"first"});
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","items":[item]}}}}));
        app.leaves = vec!["p".into()];
        app.composer_command(&json!({"panel":"p"}), &json!({}));
        let args = app.pstate["p"].composers["c"].submit_args(&item);
        app.send_composer("p", "c", &item, args, json!({}), None);
        assert_eq!(app.pstate["p"].composers["c"].editor.string(), "");
        assert!(!app.pstate["p"].composers["c"].read_only());
        app.on_event(Event::Paste("newer".into()));
        app.composer_command(&json!({"panel":"p","action":"edit","text":"first"}), &json!({}));
        assert_eq!(app.pstate["p"].composers["c"].editor.string(), "newer");
        const WAIT: std::time::Duration = std::time::Duration::from_secs(5);
        let request = tokio::time::timeout(WAIT, incoming.recv()).await.unwrap().unwrap();
        let Incoming::Request {id,params,..} = request else {panic!("expected submission")};
        assert_eq!(params["args"]["text"], "first");
        server.respond(id, Ok(json!({"outcome":"recorded","delivery":"d:fixture"})));
        loop {
            let message = tokio::time::timeout(WAIT, rx.recv()).await.unwrap().unwrap();
            let reply = matches!(message, Msg::ControlCommandReply {..});
            app.on_msg(message);
            if reply {break;}
        }
        assert_eq!(app.pstate["p"].composers["c"].editor.string(), "newer");
        assert!(app.pstate["p"].composers["c"].notice.is_none());
        assert!(!app.message.contains("recorded"));
    }

    /// Composer to wire, through the real key/paste path and a local peer that holds each reply until the test
    /// answers: edits, newlines and pastes send nothing; Enter sends exactly one `command.invoke` with the draft;
    /// sending is immediate and read-only, duplicate submissions never invoke again; errors and disconnects
    /// keep the editable draft, successes clear it, and reconnection never replays input.
    #[tokio::test]
    async fn composer_to_wire_sends_once_keeps_drafts_and_never_resends() {
        let (a, b) = tokio::io::duplex(1 << 16);
        let (ar, aw) = tokio::io::split(a); let (br, bw) = tokio::io::split(b);
        let (client, _) = Peer::spawn(ar, aw); let (server, mut incoming) = Peer::spawn(br, bw);
        let (req_tx, mut requests) = mpsc::unbounded_channel::<(Value, String, Value)>();
        tokio::spawn(async move {
            while let Some(m) = incoming.recv().await {
                if let Incoming::Request { id, method, params } = m { let _ = req_tx.send((id, method, params)); }
            }
        });
        let (tx, mut rx) = mpsc::unbounded_channel();
        let mut app = App::new(client, tx);
        let composer = json!({"type":"composer","id":"c","command":"agents.send","args":{"resource":"r2"},"autofocus":true,
            "controls":[{"type":"chips","arg":"mode","chips":[{"text":"auto","value":"auto","checked":true},{"text":"steer","value":"steer"}]}]});
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","items":[{"text":"conversation"},composer]}}}}));
        app.leaves = vec!["p".into()];
        app.focus = 0;
        let press = |app: &mut App, code: KeyCode, m: KeyModifiers| { app.on_event(Event::Key(KeyEvent::new(code, m))); };
        // Positive wire/reply events are awaited. Every synchronous UI handler returns past invoke_then's
        // submission ledger, so negative assertions include even async tasks Tokio has not polled.
        const WAIT: std::time::Duration = std::time::Duration::from_secs(5);
        async fn next(requests: &mut mpsc::UnboundedReceiver<(Value, String, Value)>) -> (Value, String, Value) {
            tokio::time::timeout(WAIT, requests.recv()).await.expect("a call reaches the peer").expect("peer open")
        }
        /// Hand the app every message up to the command's reply.
        async fn outcome(app: &mut App, rx: &mut mpsc::UnboundedReceiver<Msg>) {
            loop {
                let m = tokio::time::timeout(WAIT, rx.recv()).await.expect("the reply reaches the app").expect("channel open");
                let last = matches!(m, Msg::ControlCommandReply { .. });
                app.on_msg(m);
                if last { return; }
            }
        }
        let draft = |app: &App| app.pstate["p"].composers["c"].editor.string();
        let none = KeyModifiers::NONE;

        // Start typing, then edit: characters, Alt-Enter and Ctrl-j newlines, a multi-line paste, Backspace, Left.
        press(&mut app, KeyCode::Down, none);
        press(&mut app, KeyCode::Enter, none);
        assert_eq!(app.pstate["p"].editing.as_deref(), Some("c"), "Enter on the composer row starts typing; it sends nothing");
        for c in "hi".chars() { press(&mut app, KeyCode::Char(c), none); }
        press(&mut app, KeyCode::Enter, KeyModifiers::ALT);
        press(&mut app, KeyCode::Char('j'), KeyModifiers::CONTROL);
        app.on_event(Event::Paste("line1\nline2\r\n".into()));
        press(&mut app, KeyCode::Char('x'), none);
        press(&mut app, KeyCode::Backspace, none);
        press(&mut app, KeyCode::Left, none);
        press(&mut app, KeyCode::Right, none);
        assert!(app.command_submissions.is_empty(), "editing, newlines and paste submit no command tasks");
        let text = draft(&app);
        assert!(text.starts_with("hi\n\nline1\nline2"), "{text:?}");

        // Sending is visible synchronously, before the peer even receives the invocation.
        press(&mut app, KeyCode::Enter, none);
        let buf = draw_test_panel(&mut app);
        let screen: String = buf.content.iter().map(|c| c.symbol()).collect();
        assert!(screen.contains("Sending…"), "immediate feedback in the composer's controls: {screen}");
        assert!(screen.contains("line1"), "the pending draft remains visible");
        let cursor = app.pstate["p"].composers["c"].editor.cursor;
        let rect = app.hit.panels["p"].composers[0].0;
        app.panel_click("p", "p", Position::new(rect.x, rect.y), MouseButton::Left, json!({}));
        assert_eq!(app.pstate["p"].composers["c"].editor.cursor, cursor, "wrapped mouse hits cannot edit the pending cursor");
        let (id, method, params) = next(&mut requests).await;
        assert_eq!(method, "command.invoke");
        assert_eq!(params["name"], "agents.send");
        let send_id = params["args"]["context"]["send_id"].as_str().expect("generic per-submit diagnostic id").to_string();
        assert_eq!(send_id.len(), 34); assert!(send_id.starts_with("d:"));
        assert_eq!((&params["args"]["resource"], &params["args"]["mode"], params["args"]["text"].as_str()), (&json!("r2"), &json!("auto"), Some(text.as_str())));
        // All submission paths are fenced, including Send click and a scoped command with new control values.
        press(&mut app, KeyCode::Enter, none);
        assert_eq!(app.message, activation::PENDING);
        app.run_command("client.composer", json!({"action":"send","panel":"p","set":{"mode":"steer"}}), json!({}), None);
        assert_eq!(app.message, activation::PENDING);
        let send = app.hit.panels["p"].chips.iter().find(|(_, _, chip)| *chip == 3).unwrap().0;
        app.panel_click("p", "p", Position::new(send.x, send.y), MouseButton::Left, json!({}));
        assert_eq!(app.message, activation::PENDING);
        press(&mut app, KeyCode::Char('!'), none);
        app.on_event(Event::Paste("must not enter pending draft".into()));
        assert_eq!(app.pstate["p"].composers["c"].values["mode"], "auto");
        assert_eq!(app.command_submissions.len(), 1, "all duplicate handlers returned without submitting another command task");
        assert_eq!(draft(&app), text, "the draft is read-only until the reply");
        // Another pane still accepts keys while the first command is pending.
        app.ws.entries.insert("view/other".into(), json!({"kind":"panel","items":[{"type":"composer","id":"other","command":"x"}]}));
        app.panel_key("other", "other", KeyEvent::new(KeyCode::Enter, none), json!({}));
        app.panel_key("other", "other", KeyEvent::new(KeyCode::Char('z'), none), json!({}));
        assert_eq!(app.pstate["other"].composers["other"].editor.string(), "z");

        // An error reply keeps the draft and shows the error; nothing is retried.
        server.respond(id, Err(crate::rpc::RpcError::new("failed", "agent busy")));
        outcome(&mut app, &mut rx).await;
        assert_eq!(draft(&app), text, "an error keeps the draft");
        assert!(app.message.contains("agent busy"), "{}", app.message);
        assert_eq!(app.command_submissions.len(), 1, "an error submits no retry");

        // Errors restore editing unchanged; a deliberate resubmit clears only on an OK reply.
        press(&mut app, KeyCode::Char('!'), none);
        let newer = draft(&app);
        assert_eq!(newer, format!("{text}!"));
        press(&mut app, KeyCode::Enter, none);
        let (id, _, params) = next(&mut requests).await;
        assert_eq!(params["args"]["text"].as_str(), Some(newer.as_str()));
        assert_ne!(params["args"]["context"]["send_id"], send_id, "deliberate sends get distinct diagnostic ids");
        server.respond(id, Ok(json!({"outcome":"dispatched"})));
        outcome(&mut app, &mut rx).await;
        assert_eq!(draft(&app), "", "a success clears the unchanged draft");
        let screen: String = draw_test_panel(&mut app).content.iter().map(|c| c.symbol()).collect();
        assert!(screen.contains("dispatched"), "actual reply outcome replaces Sending: {screen}");
        assert!(!screen.contains("Sending…"));

        // Disconnect with a send in flight: the call fails, the draft stays, and reconnecting resends nothing.
        for c in "last".chars() { press(&mut app, KeyCode::Char(c), none); }
        assert!(app.pstate["p"].composers["c"].notice.is_none(), "the next composer key dismisses the reply text");
        press(&mut app, KeyCode::Enter, none);
        let (_unanswered, method, _) = next(&mut requests).await;
        assert_eq!(method, "command.invoke");
        server.close();
        outcome(&mut app, &mut rx).await;
        assert!(app.message.contains("unknown"), "the lost reply has an unknown outcome: {}", app.message);
        let buf = draw_test_panel(&mut app);
        let screen: String = buf.content.iter().map(|c| c.symbol()).collect();
        assert!(!screen.contains("Sending…"));
        assert!(screen.contains("unknown"), "unknown outcome stays with the draft: {screen}");
        assert_eq!(draft(&app), "last", "a lost reply keeps the draft");
        let (a, b) = tokio::io::duplex(1 << 16);
        let (ar, aw) = tokio::io::split(a); let (br, bw) = tokio::io::split(b);
        let (client, _) = Peer::spawn(ar, aw); let (_server, _incoming) = Peer::spawn(br, bw);
        app.reconnected(client, &json!({"epoch":"e2","seq":1,"entries":{"view/p":{"value":{"kind":"panel","items":[{"text":"conversation"},composer]}}}}));
        assert_eq!(app.command_submissions.len(), 3, "only the three deliberate sends were submitted; reconnection cannot enqueue a replay");
        assert_eq!(draft(&app), "last", "the draft survives reconnecting");
    }

    #[tokio::test]
    async fn composer_disconnect_ends_sending_and_fences_late_success() {
        let (a, b) = tokio::io::duplex(1 << 16);
        let (ar, aw) = tokio::io::split(a); let (br, bw) = tokio::io::split(b);
        let (client, _) = Peer::spawn(ar, aw); let (server, mut incoming) = Peer::spawn(br, bw);
        let (tx, mut rx) = mpsc::unbounded_channel();
        let mut app = App::new(client, tx);
        let snap = json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","items":[
            {"type":"composer","id":"c","command":"x","prefill":"keep","autofocus":true}]}}}});
        app.load(&snap); app.leaves = vec!["p".into()]; app.autofocus();
        app.composer_command(&json!({"action":"send","panel":"p"}), &json!({}));
        let Some(Incoming::Request { id, .. }) = tokio::time::timeout(std::time::Duration::from_secs(5), incoming.recv()).await.unwrap() else { panic!("invoke") };
        // The connection event can beat the callback, even when the old peer later returns OK.
        app.disconnected();
        assert!(app.message.contains("unknown"));
        let screen: String = draw_test_panel(&mut app).content.iter().map(|c| c.symbol()).collect();
        assert!(!screen.contains("Sending…")); assert!(screen.contains("unknown"));
        app.reconnected(app.peer.clone(), &snap);
        app.on_event(Event::Key(KeyEvent::new(KeyCode::Char('!'), KeyModifiers::NONE)));
        assert_eq!(app.pstate["p"].composers["c"].editor.string(), "keep!");
        server.respond(id, Ok(json!({"client":{"popup":{"view":"stale-popup"}}})));
        let reply = tokio::time::timeout(std::time::Duration::from_secs(5), rx.recv()).await.unwrap().unwrap();
        assert!(matches!(reply, Msg::ControlCommandReply { .. }), "exercise the actual stale reply");
        app.on_msg(reply);
        assert_eq!(app.pstate["p"].composers["c"].editor.string(), "keep!");
        assert!(app.pending_popup.is_none(), "old reply hints must not apply to the new connection");
    }

    fn composer_peer() -> (App, mpsc::UnboundedReceiver<Msg>, Peer, crate::rpc::IncomingReceiver) {
        let (a, b) = tokio::io::duplex(1 << 16);
        let (ar, aw) = tokio::io::split(a); let (br, bw) = tokio::io::split(b);
        let (client, _) = Peer::spawn(ar, aw); let (server, incoming) = Peer::spawn(br, bw);
        let (tx, rx) = mpsc::unbounded_channel();
        (App::new(client, tx), rx, server, incoming)
    }

    async fn composer_reply(app: &mut App, rx: &mut mpsc::UnboundedReceiver<Msg>) {
        let reply = tokio::time::timeout(std::time::Duration::from_secs(5), rx.recv()).await.unwrap().unwrap();
        assert!(matches!(reply, Msg::ControlCommandReply { .. }));
        app.on_msg(reply);
    }

    #[tokio::test]
    async fn pending_detail_composer_survives_owner_selection_and_offscreen_failure() {
        let (mut app, mut rx, server, mut incoming) = composer_peer();
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","list_detail":true,"items":[
            {"id":"a","text":"A","detail_panel":{"items":[{"type":"composer","id":"c","command":"x"}]}},
            {"id":"b","text":"B","detail_panel":{"items":[{"type":"composer","id":"c","command":"x"}]}}]}}}}));
        app.leaves = vec!["p".into()];
        draw_test_panel(&mut app);
        app.pstate.get_mut("p").unwrap().detail_focus = true;
        app.composer_command(&json!({"panel":"p"}), &json!({}));
        for ch in "typed A".chars() { app.panel_key("p", "p", KeyEvent::new(KeyCode::Char(ch), KeyModifiers::NONE), json!({})); }
        app.panel_key("p", "p", KeyEvent::new(KeyCode::Left, KeyModifiers::NONE), json!({}));
        app.composer_command(&json!({"panel":"p","action":"send"}), &json!({}));
        let Some(Incoming::Request { id, .. }) = tokio::time::timeout(std::time::Duration::from_secs(5), incoming.recv()).await.unwrap() else { panic!("invoke") };
        for selected in [1, 0] {
            let root = app.pstate.get_mut("p").unwrap(); root.sel = selected; root.detail_focus = false;
            draw_test_panel(&mut app);
        }
        let c = &app.pstate["p"].detail.as_ref().unwrap().composers["c"];
        assert_eq!(c.editor.string(), "typed A"); assert_eq!(c.editor.cursor, 6); assert!(c.sending.is_some());
        app.pstate.get_mut("p").unwrap().detail_focus = true;
        app.composer_command(&json!({"panel":"p","action":"send"}), &json!({}));
        assert_eq!(app.message, activation::PENDING);
        // Receive the failure while B is shown, then return through the real render path.
        { let root = app.pstate.get_mut("p").unwrap(); root.sel = 1; root.detail_focus = false; }
        draw_test_panel(&mut app);
        server.respond(id, Err(crate::rpc::RpcError::new("failed", "A refused")));
        composer_reply(&mut app, &mut rx).await;
        app.pstate.get_mut("p").unwrap().sel = 0; draw_test_panel(&mut app);
        let c = &app.pstate["p"].detail.as_ref().unwrap().composers["c"];
        assert_eq!(c.editor.string(), "typed A"); assert_eq!(c.editor.cursor, 6);
        assert!(c.sending.is_none()); assert!(c.notice.as_deref().unwrap().contains("A refused"));
        assert_eq!(app.command_submissions.len(), 1, "owner switches, duplicates and an offscreen error submit no second command task");
    }

    #[tokio::test]
    async fn removed_composer_identity_cannot_leak_pending_state_or_reply_hints() {
        for remove_view in [false, true] {
            let (mut app, mut rx, server, mut incoming) = composer_peer();
            let old = json!({"kind":"panel","items":[{"type":"composer","id":"c","command":"x","args":{"target":"a"},"prefill":"old draft"}]});
            let new = json!({"kind":"panel","items":[{"type":"composer","id":"c","command":"x","args":{"target":"b"},"prefill":"new draft"}]});
            app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":old}}})); app.leaves = vec!["p".into()];
            app.composer_command(&json!({"panel":"p","action":"send"}), &json!({}));
            let Some(Incoming::Request { id, .. }) = tokio::time::timeout(std::time::Duration::from_secs(5), incoming.recv()).await.unwrap() else { panic!("invoke") };
            if remove_view { app.on_event_record(&json!({"epoch":"e","seq":2,"type":"entries","data":{"changes":[{"key":"view/p","value":null}]}})); }
            else { app.on_event_record(&json!({"epoch":"e","seq":2,"type":"view.content","data":{"view":"p","content":{"items":[]}}})); }
            assert!(app.message.contains("draft/outcome retained copy-only (its input box closed)"), "{}", app.message);
            assert_eq!(app.pstate["p"].retired_composers.len(),1);
            draw_test_panel(&mut app);
            if remove_view { app.on_event_record(&json!({"epoch":"e","seq":3,"type":"entries","data":{"changes":[{"key":"view/p","value":new,"version":2}]}})); }
            else { app.on_event_record(&json!({"epoch":"e","seq":3,"type":"view.content","data":{"view":"p","content":new}})); }
            draw_test_panel(&mut app);
            let c = &app.pstate["p"].composers["c"];
            assert_eq!(c.editor.string(), "new draft"); assert!(c.sending.is_none());
            // A replacement may send independently; A's token must not clear its pending state or apply hints.
            app.composer_command(&json!({"panel":"p","action":"send"}), &json!({}));
            let Some(Incoming::Request { id: new_id, .. }) = tokio::time::timeout(std::time::Duration::from_secs(5), incoming.recv()).await.unwrap() else { panic!("new invoke") };
            server.respond(id, Ok(json!({"client":{"popup":{"view":"old-popup"},"focus":{"view":"old"},"close":true}})));
            composer_reply(&mut app, &mut rx).await;
            assert_eq!(app.pstate["p"].composers["c"].editor.string(), "new draft");
            assert!(app.pstate["p"].composers["c"].sending.is_some());
            assert!(app.pending_popup.is_none()); assert!(app.pending_focus.is_none());
            server.respond(new_id, Ok(json!({}))); composer_reply(&mut app, &mut rx).await;
            assert_eq!(app.pstate["p"].composers["c"].editor.string(), "");
        }
    }

    #[tokio::test]
    async fn root_composer_after_detail_removal_owns_its_pending_guard() {
        let (mut app, mut rx, server, mut incoming) = composer_peer();
        let root = json!({"type":"composer","id":"root","text":"Root","command":"x","prefill":"root draft"});
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","list_detail":true,"items":[root,
            {"id":"owner","text":"Owner","detail_panel":{"items":[{"type":"composer","id":"detail","command":"x"}]}}]}}}}));
        app.leaves = vec!["p".into()];
        { let st = app.pstate.entry("p".into()).or_default(); st.sel = 1; st.detail_focus = true; }
        draw_test_panel(&mut app);
        app.on_event_record(&json!({"epoch":"e","seq":2,"type":"view.content","data":{"view":"p","content":{"kind":"panel","list_detail":false,"items":[root]}}}));
        assert!(app.pstate["p"].detail_focus, "exercise the stale focus flag");
        app.composer_command(&json!({"panel":"p","action":"send"}), &json!({}));
        assert!(app.pstate["p"].composers["root"].sending.is_some(), "the resolved root, not the vanished detail, owns this send");
        let Some(Incoming::Request { id, .. }) = tokio::time::timeout(std::time::Duration::from_secs(5), incoming.recv()).await.unwrap() else { panic!("invoke") };
        draw_test_panel(&mut app);
        let hit = app.hit.panels["p"].chips.iter().find(|(_, _, chip)| *chip == 1).unwrap().0;
        app.panel_click("p", "p", Position::new(hit.x, hit.y), MouseButton::Left, json!({}));
        assert_eq!(app.message, activation::PENDING);
        app.panel_key("p", "p", KeyEvent::new(KeyCode::Enter, KeyModifiers::NONE), json!({}));
        assert_eq!(app.message, activation::PENDING);
        app.composer_command(&json!({"panel":"p","action":"send"}), &json!({}));
        assert_eq!(app.message, activation::PENDING);
        app.composer_command(&json!({"panel":"p"}), &json!({}));
        app.panel_key("p", "p", KeyEvent::new(KeyCode::Char('!'), KeyModifiers::NONE), json!({}));
        assert_eq!(app.pstate["p"].composers["root"].editor.string(), "root draft");
        assert_eq!(app.command_submissions.len(), 1, "all duplicate submit handlers have returned without creating a second task");
        server.respond(id, Ok(json!({}))); composer_reply(&mut app, &mut rx).await;
        assert_eq!(app.pstate["p"].composers["root"].editor.string(), "");
    }

    #[tokio::test]
    async fn composer_in_detail_uses_the_same_pending_draft_for_scoped_commands() {
        let (mut app, _) = app();
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","list_detail":true,"items":[
            {"id":"owner","text":"Owner","detail_panel":{"items":[{"type":"composer","id":"c","command":"x","prefill":"detail draft"}]}}]}}}}));
        app.pstate.entry("p".into()).or_default().detail_focus = true;
        app.composer_command(&json!({"panel":"p","action":"send"}), &json!({}));
        let st = &app.pstate["p"];
        assert!(st.composers.is_empty(), "the draft belongs to the detail, not the containing list");
        assert!(st.detail.as_ref().unwrap().composers["c"].sending.is_some());
        app.composer_command(&json!({"panel":"p","action":"send","set":{"target":"different"}}), &json!({}));
        assert_eq!(app.message, activation::PENDING);
        assert_eq!(app.pstate["p"].detail.as_ref().unwrap().composers["c"].editor.string(), "detail draft");
    }

    #[tokio::test]
    async fn composer_rows_edit_choose_controls_and_multiline_prompts() {
        let (mut app,_) = app();
        let composer = json!({"type":"composer","id":"c","command":"x.send","args":{"to":"r2"},"autofocus":true,
            "controls":[{"type":"chips","arg":"mode","chips":[{"text":"auto","value":"auto","checked":true},{"text":"steer","value":"steer"}]}]});
        app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","items":[{"text":"msg"},composer]}}}}));
        let key = |c: KeyCode, m: KeyModifiers| KeyEvent::new(c, m);
        let (none, alt) = (KeyModifiers::NONE, KeyModifiers::ALT);
        // Not editing yet: Enter on the composer row starts typing.
        app.panel_key("p","p",key(KeyCode::Down,none),json!({}));
        app.panel_key("p","p",key(KeyCode::Enter,none),json!({}));
        assert_eq!(app.pstate["p"].editing.as_deref(),Some("c"));
        for c in "hi".chars() { app.panel_key("p","p",key(KeyCode::Char(c),none),json!({})); }
        app.panel_key("p","p",key(KeyCode::Enter,alt),json!({}));
        app.panel_key("p","p",key(KeyCode::Char('j'),KeyModifiers::CONTROL),json!({}));
        app.panel_key("p","p",key(KeyCode::Char('x'),none),json!({}));
        // `/`, `[` and `]` are text while typing, not filter or page keys.
        for c in "/[]".chars() { app.panel_key("p","p",key(KeyCode::Char(c),none),json!({})); }
        assert!(app.filtering.is_none());
        for _ in 0..3 { app.panel_key("p","p",key(KeyCode::Backspace,none),json!({})); }
        assert_eq!(app.pstate["p"].composers["c"].editor.string(),"hi\n\nx");
        // Esc leaves with the draft kept; the control chip sets a client-local value.
        app.panel_key("p","p",key(KeyCode::Esc,none),json!({}));
        assert!(app.pstate["p"].editing.is_none());
        app.panel_key("p","p",key(KeyCode::Right,none),json!({}));
        app.panel_key("p","p",key(KeyCode::Right,none),json!({}));
        app.panel_key("p","p",key(KeyCode::Enter,none),json!({}));
        let comp=&app.pstate["p"].composers["c"];
        assert_eq!(comp.values["mode"],"steer");
        assert_eq!(comp.submit_args(&composer),json!({"to":"r2","mode":"steer","text":"hi\n\nx"}));
        // client.composer (bindings use it): set and focus.
        app.run_command("client.composer",json!({"action":"set","panel":"p","arg":"mode","value":"auto"}),json!({}),None);
        assert_eq!(app.pstate["p"].composers["c"].values["mode"],"auto");
        app.run_command("client.composer",json!({"panel":"p"}),json!({}),None);
        assert_eq!(app.pstate["p"].editing.as_deref(),Some("c"));
        assert!(app.paste_text("pasted\ntwo") || app.leaves.is_empty(), "paste goes to the composer being typed into (when its pane is focused)");
        // client.panel navigation (what pane-scoped keys run): next/previous matching row, first/last.
        app.load(&json!({"epoch":"e","seq":2,"entries":{"view/p":{"value":{"kind":"panel","items":[
            {"text":"you: a","role":"user"},{"text":"pi: b"},{"text":"pi: c"},{"text":"you: d","role":"user"},{"text":"pi: e"}]}}}}));
        app.pstate.insert("p".into(), panel::State::default());
        let ctx = json!({"panel":"p","panel_view":"p"});
        app.run_command("client.panel",json!({"action":"next","match":{"role":"user"}}),ctx.clone(),None);
        assert_eq!(app.pstate["p"].sel,3);
        app.run_command("client.panel",json!({"action":"prev","match":{"role":"user"}}),ctx.clone(),None);
        assert_eq!(app.pstate["p"].sel,0);
        app.run_command("client.panel",json!({"action":"down"}),ctx.clone(),None);
        assert_eq!(app.pstate["p"].sel,1);
        app.run_command("client.panel",json!({"action":"end"}),ctx.clone(),None);
        assert_eq!(app.pstate["p"].sel,4);
        // Search (feature search): `/` on a panel with search: true, matches inside collapsed rows, n/N, Esc.
        app.load(&json!({"epoch":"e","seq":3,"entries":{"view/p":{"value":{"kind":"panel","search":true,"items":[
            {"text":"you: lockfile?"},{"id":"act","text":"Activity","children":[{"text":"cargo update lockfile"}]},{"text":"pi: done"}]}}}}));
        app.pstate.insert("p".into(), panel::State::default());
        app.panel_key("p","p",KeyEvent::new(KeyCode::Char('/'),KeyModifiers::NONE),json!({}));
        assert_eq!(app.filtering.as_deref(),Some("p"));
        for c in "lock".chars() { app.on_key(KeyEvent::new(KeyCode::Char(c),KeyModifiers::NONE)); }
        assert_eq!((app.pstate["p"].sel, app.message.as_str()), (0, "/lock  1 of 2  n/N  Esc"));
        app.on_key(KeyEvent::new(KeyCode::Enter,KeyModifiers::NONE));
        assert!(app.filtering.is_none());
        app.panel_key("p","p",KeyEvent::new(KeyCode::Char('n'),KeyModifiers::NONE),json!({}));
        assert_eq!(app.pstate["p"].open.get("act"),Some(&true),"the match's collapsed block opens");
        assert_eq!((app.pstate["p"].sel, app.message.as_str()), (2, "/lock  2 of 2  n/N  Esc"));
        app.panel_key("p","p",KeyEvent::new(KeyCode::Char('n'),KeyModifiers::NONE),json!({}));
        assert_eq!(app.pstate["p"].sel, 0, "n wraps");
        app.panel_key("p","p",KeyEvent::new(KeyCode::Esc,KeyModifiers::NONE),json!({}));
        assert!(app.pstate["p"].search.is_empty());
        // client.copy with text: the notice reports what was sent.
        app.run_command("client.copy",json!({"text":"héllo"}),json!({}),None);
        assert!(app.message.starts_with("copy: sent 5 characters"), "{}", app.message);
        // A multi-line prompt: the shared editor in an overlay.
        app.activate_item(Item::from_entry(&json!({"command":"x.answer","input":"Answer","multiline":true})),json!({}),None);
        for c in "a".chars() { app.on_overlay_key(key(KeyCode::Char(c),none)); }
        app.on_overlay_key(key(KeyCode::Enter,alt));
        app.on_overlay_key(key(KeyCode::Char('b'),none));
        assert!(matches!(&app.overlay,Some(Overlay::Input{multi:Some(ed),..}) if ed.string()=="a\nb"));
        app.on_overlay_key(key(KeyCode::Esc,none));
        assert!(app.overlay.is_none());
    }

    #[tokio::test]
    async fn unknown_view_kinds_draw_their_fallback_and_follow_its_live_content() {
        let (mut app,_) = app();
        app.load(&json!({"epoch":"e","seq":1,"entries":{
            "view/canvas":{"value":{"kind":"x.acme.canvas","fallback":"canvas.rows"}},
            "view/canvas.rows":{"value":{"kind":"panel","items":[{"text":"static"}]}},
            "view/odd":{"value":{"kind":"x.acme.odd"}}}}));
        assert_eq!(app.view_kind("canvas"),"panel");
        assert_eq!(app.panel_value("canvas")["items"][0]["text"],"static");
        assert_eq!(app.view_kind("odd"),"placeholder","no fallback: the labelled placeholder");
        // Live content of the fallback view invalidates the pane that shows it.
        app.on_event_record(&json!({"epoch":"e","seq":2,"type":"view.content","data":{"view":"canvas.rows","content":{"items":[{"text":"live"}]}}}));
        assert_eq!(app.panel_value("canvas")["items"][0]["text"],"live");
        // A newer client claims the kind; this one keeps the fallback, and the original changing is seen too.
        app.on_event_record(&json!({"epoch":"e","seq":3,"type":"entries","data":{"author":"x","txn":1,"changes":[
            {"key":"view/canvas","version":2,"value":{"kind":"panel","items":[{"text":"now a panel"}]}}]}}));
        assert_eq!(app.panel_value("canvas")["items"][0]["text"],"now a panel");
    }

    #[tokio::test]
    async fn safe_chooser_names_needs_and_keeps_them_across_runtime_events() {
        let (mut app,_) = app();
        let deps=json!({"needs":[{"cap":"command/tabs.show","providers":[{"name":"tabs"}]},{"cap":"ability/vqro.terminals","providers":[{"name":"herdr"},{"name":"tmux"}]},
            {"cap":"ability/x.gpu","suggest":"gpu","providers":[]},{"cap":"command/vqro.revert","providers":[{"name":"vqro"}]},{"cap":"ui/vqro.items"}]});
        app.load(&json!({"epoch":"boot","seq":1,"safe_mode":true,"safe_mode_allow":[],"entries":{"extension/agents":{"value":{"description":"Agent controls","argv":["false"]}}},
            "extensions":{"agents":{"status":"stopped","dependencies":deps}}}));
        let row=|app:&App|app.panel_value("@vqro-safe-mode")["items"].as_array().unwrap().iter().find(|r|r["text"]=="[ ] agents").cloned().unwrap();
        assert_eq!(row(&app)["description"],"Agent controls -- needs tabs, herdr or tmux, gpu");
        app.on_event_record(&json!({"epoch":"boot","seq":2,"type":"extension","data":{"name":"agents","state":{"status":"stopped"}}}));
        assert!(row(&app)["description"].as_str().unwrap().ends_with("needs tabs, herdr or tmux, gpu"),"runtime events keep static dependency facts");
        assert!(app.safe_selected.is_empty(),"naming needs selects nothing");
    }

    #[tokio::test]
    async fn safe_chooser_is_builtin_grouped_and_temporary_even_with_no_extensions_running() {
        let (mut app,_) = app();
        app.load(&json!({"epoch":"boot","seq":1,"safe_mode":true,"safe_mode_allow":["ui"],"provider_extensions":["remembered"],"entries":{
            "extension/herdr":{"value":{"kind":"provider","default":true,"description":"Backend connection","enabled":false,"argv":["vqro-herdr"]}},
            "extension/tmux":{"value":{"kind":"provider","description":"Optional tmux backend","enabled":false,"argv":["vqro-tmux"]}},
            "extension/remembered":{"value":{"description":"Registered provider","argv":["false"]}},
            "extension/ui":{"value":{"description":"User interface","enabled":false,"argv":["false"]}}
        }}));
        assert!(matches!(&app.overlay,Some(Overlay::Popup{view,..}) if view=="@vqro-safe-mode"));
        let panel=app.panel_value("@vqro-safe-mode");let rows=panel["items"].as_array().unwrap();
        let at=|text:&str| rows.iter().position(|r|r["text"].as_str()==Some(text)).unwrap();
        assert!(at("Providers / backends")<at("[ ] herdr"));
        assert!(at("[ ] tmux")<at("UI extensions"));
        assert!(at("[ ] remembered")<at("UI extensions"));
        assert!(at("UI extensions")<at("[x] ui"));
        assert!(app.visible(&json!({"owner":"ui","command":"client.none"})),"explicit safe allowance overrides saved disabled without changing it");
        app.run_command("client.safe_mode.toggle",json!({"name":"herdr"}),Value::Null,None);
        assert!(app.safe_selected.contains("herdr"));assert!(!app.ws.safe_mode_allow.contains("herdr"));
        assert_eq!(app.ws.entries["extension/herdr"]["enabled"],false);
        app.on_key(KeyEvent::new(KeyCode::Char('g'),KeyModifiers::CONTROL));
        assert!(matches!(app.overlay,Some(Overlay::Prefix{..})),"prefix recovery remains reachable inside chooser");
        assert!(app.prefix_items().iter().any(|r|r.binding["command"]=="client.safe_mode"));
    }

    #[tokio::test]
    async fn unchanged_panel_values_share_storage_and_all_content_paths_invalidate() {
        let (mut app, _) = app();
        let snap=json!({"epoch":"boot","seq":1,"entries":{"view/p":{"version":1,"value":{"kind":"panel","title":"base","items":[{"text":"base"}]}}},"live":{"p":{"items":[{"text":"live"}]}}});
        app.load(&snap);
        let first=app.panel_value("p"); assert!(Arc::ptr_eq(&first,&app.panel_value("p")));
        app.on_incoming(resource_event(2,json!({"id":"r1","state":"live"}),false));
        assert!(Arc::ptr_eq(&first,&app.panel_value("p")),"unrelated resource/flood updates do not rebuild panels");
        app.on_event_record(&json!({"epoch":"boot","seq":3,"type":"view.content","data":{"view":"p","content":{"items":[{"text":"new live"}]}}}));
        let live=app.panel_value("p"); assert!(!Arc::ptr_eq(&first,&live)); assert_eq!(live["items"][0]["text"],"new live");
        app.on_event_record(&json!({"epoch":"boot","seq":4,"type":"entries","data":{"changes":[{"key":"view/p","version":2,"value":{"kind":"panel","title":"new base","items":[{"text":"new base"}]}}]}}));
        let entry=app.panel_value("p"); assert!(!Arc::ptr_eq(&live,&entry)); assert_eq!(entry["title"],"new base");
        app.on_event_record(&json!({"epoch":"boot","seq":5,"type":"view.content","data":{"view":"p","content":null}}));
        assert_eq!(app.panel_value("p")["items"][0]["text"],"new base");
        let before_reload=app.panel_value("p"); app.load(&snap);
        assert!(!Arc::ptr_eq(&before_reload,&app.panel_value("p")));
        app.on_event_record(&json!({"epoch":"boot","seq":2,"type":"entries","data":{"changes":[{"key":"view/p","value":null}]}}));
        assert!(!app.panel_values.lock().unwrap().contains_key("p"));
    }

    #[tokio::test]
    async fn source_updates_invalidate_composed_panels_but_unrelated_views_do_not() {
        let (mut app, _) = app();
        app.load(&json!({"epoch":"boot","seq":1,"entries":{
            "view/root":{"version":1,"value":{"kind":"panel","items":[{"type":"view","view":"source","readonly":true}]}},
            "view/source":{"version":1,"value":{"kind":"panel","items":[{"text":"fallback"}]}}},
            "live":{"source":{"items":[{"text":"native"}]}}}));
        let first = app.panel_value("root");
        assert_eq!(first["items"][0]["text"],"native");
        app.on_event_record(&json!({"epoch":"boot","seq":2,"type":"view.content","data":{"view":"unrelated","content":{"items":[]}}}));
        assert!(Arc::ptr_eq(&first,&app.panel_value("root")));
        app.on_event_record(&json!({"epoch":"boot","seq":3,"type":"view.content","data":{"view":"source","content":{"items":[{"text":"changed"}]}}}));
        let changed = app.panel_value("root");
        assert!(!Arc::ptr_eq(&first,&changed));
        assert_eq!(changed["items"][0]["text"],"changed");
        app.on_event_record(&json!({"epoch":"boot","seq":4,"type":"view.content","data":{"view":"source","content":null}}));
        assert_eq!(app.panel_value("root")["items"][0]["text"],"fallback");
    }

    #[tokio::test]
    async fn queued_key_beats_both_ready_background_input_and_frame_deadline() {
        let (app, _) = app();
        let (_,mut incoming)=Peer::spawn(tokio::io::empty(),tokio::io::sink());
        let (_,mut messages)=mpsc::unbounded_channel(); let (key_tx,mut keys)=mpsc::unbounded_channel();
        key_tx.send(Event::Key(KeyEvent::new(KeyCode::Char('x'),KeyModifiers::NONE))).unwrap();
        let mut reconnecting=None;
        assert!(matches!(next_input(&app,&mut incoming,&mut messages,&mut keys,&mut reconnecting,Some(std::time::Instant::now())).await.unwrap(),UiInput::Key(_)));
    }

    #[tokio::test]
    async fn queued_content_is_applied_before_a_ready_popup_reply() {
        let (a, b) = tokio::io::duplex(1 << 16);
        let (ar, aw) = tokio::io::split(a); let (br, bw) = tokio::io::split(b);
        let (client, mut incoming) = Peer::spawn(ar, aw); let (server, _) = Peer::spawn(br, bw);
        let (tx, _) = mpsc::unbounded_channel();
        let mut app = App::new(client, tx);
        app.load(&json!({"epoch":"e","seq":0,"entries":{"view/p":{"value":{"kind":"panel","items":[]},"version":1}}}));
        server.notify("event", json!({"epoch":"e","seq":1,"type":"view.content","data":{"view":"p","content":{"items":[{"id":"target","text":"Target"}]}}}));
        // Wait only for test setup to put the earlier notification in the actual ingress queue.
        tokio::time::timeout(std::time::Duration::from_secs(1), async {
            while incoming.is_empty() { tokio::task::yield_now().await; }
        }).await.unwrap();
        app.on_queued_message(Msg::Popup { view:"p".into(), width:60, ctx:json!({}), reveal:Some("target".into()) }, &mut incoming, &mut probe::Probe::from_env());
        assert!(app.pending_popup_reveal.is_none(), "already-arrived content is applied before the reply, not after opening");
        assert!(incoming.is_empty());
        let st = &app.pstate["@popup"];
        assert_eq!(panel::rows(&app.panel_value("p"), st)[st.sel].id, "target");
    }

    #[tokio::test]
    async fn partial_resource_events_merge_onto_the_known_record() {
        let (mut app, _) = app();
        app.load(&snapshot(1, "x"));
        app.on_incoming(resource_event(2, json!({"id": "r1", "argv": ["pi"], "state": "live", "status": {"state": "idle"}}), false));
        app.on_incoming(resource_event(3, json!({"id": "r1", "status": {"state": "working"}}), true));
        assert_eq!(app.ws.resources["r1"]["status"]["state"], "working");
        assert_eq!(app.ws.resources["r1"]["argv"][0], "pi", "unchanged fields are kept");
        let before = app.generation;
        app.on_incoming(resource_event(4, json!({"id": "r9", "status": null}), true));
        assert!(!app.ws.resources.contains_key("r9"));
        assert!(app.resyncing && app.generation > before, "a partial event without a base forces a resync");
    }

    #[tokio::test]
    async fn partial_status_cannot_restore_an_unavailable_terminal_but_availability_can() {
        let (mut app, _) = app();
        app.load(&snapshot(1, "x"));
        app.on_incoming(resource_event(2, json!({"id": "r1", "state": "live", "available": true, "status": null}), false));
        app.terms.insert("view".into(), Term { resource: "r1".into(), stream: Some(9), emu: new_parser(80, 24), size: (80, 24), attaching: false, attachment: 0, closed: None, retry_at: None, modes: Default::default() });
        app.stream_view.insert(9, "view".into());
        app.on_incoming(resource_event(3, json!({"id": "r1", "available": false, "stale": true}), true));
        assert!(app.terms["view"].stream.is_none());
        assert!(app.terms["view"].closed.is_some());
        app.on_incoming(resource_event(4, json!({"id": "r1", "status": {"state": "working"}}), true));
        assert_eq!(app.ws.resources["r1"]["available"], false);
        assert!(app.terms["view"].closed.is_some(), "partial live status must not clear unavailability");
        app.on_incoming(resource_event(5, json!({"id": "r1", "available": true, "stale": false}), true));
        assert!(app.terms["view"].closed.is_none());
        assert!(app.terms["view"].can_attach(true, std::time::Instant::now()));
    }

    #[tokio::test]
    async fn oversized_legacy_snapshot_starts_a_usable_recovery_ui() {
        let (a, b) = tokio::io::duplex(4096);
        let (ar, aw) = tokio::io::split(a); let (br, bw) = tokio::io::split(b);
        let (client, _) = Peer::spawn(ar, aw); let (server, mut incoming) = Peer::spawn(br, bw);
        server.set_max_record_bytes(1024).unwrap();
        tokio::spawn(async move {
            while let Some(Incoming::Request { id, method, .. }) = incoming.recv().await {
                server.respond(id, Ok(if method == "workspace.snapshot" { json!("x".repeat(2048)) } else { json!({"reverted":true}) }));
            }
        });
        let snap = snapshot_for_client(&client, &json!({"epoch":"boot","seq":1})).await.unwrap();
        assert_eq!(snap["recovery_only"], true);
        let (tx, _) = mpsc::unbounded_channel();
        let mut app = App::new(client.clone(), tx); app.load(&snap);
        assert!(app.prefix_items().iter().any(|r| r.binding["command"] == "vqro.revert"));
        assert!(app.prefix_items().iter().any(|r| r.binding["command"] == "client.quit"));
        assert!(client.call("command.invoke", json!({"name":"vqro.revert"})).await.is_ok());
        assert!(!client.is_closed());
        app.run_command("client.quit", Value::Null, Value::Null, None);
        assert!(app.quit);
    }

    pub(super) fn terminal_input_app() -> (App, mpsc::UnboundedReceiver<Msg>, Peer, crate::rpc::IncomingReceiver) {
        let (a, b) = tokio::io::duplex(65536);
        let (ar, aw) = tokio::io::split(a); let (br, bw) = tokio::io::split(b);
        let (peer, _) = Peer::spawn(ar, aw); let (server, incoming) = Peer::spawn(br, bw);
        let (tx, messages) = mpsc::unbounded_channel();
        let mut app = App::new(peer, tx);
        app.load(&json!({"epoch":"boot","seq":1,"entries":{
            "workspace/active":{"value":{"layout":"main"}},
            "layout/main":{"value":{"view":"t"}},
            "view/t":{"value":{"kind":"terminal","resource":"r1"}}
        },"resources":[{"id":"r1","kind":"terminal","state":"live","available":true}]}));
        (app, messages, server, incoming)
    }

    fn change_terminal_view(app: &mut App, value: Value) {
        app.on_event_record(&json!({"epoch":"boot","seq":app.ws.seq+1,"type":"entries","data":{
            "author":"test","txn":app.ws.seq+1,"changes":[{"key":"view/t","version":app.ws.seq+1,"value":value}]
        }}));
    }

    async fn next_terminal_call(incoming: &mut crate::rpc::IncomingReceiver) -> Incoming {
        tokio::time::timeout(std::time::Duration::from_secs(1), incoming.recv()).await.unwrap().unwrap()
    }

    #[tokio::test]
    async fn terminal_with_unmet_outer_requires_is_a_placeholder_without_attach_or_input() {
        let (mut app, _messages, _server, mut incoming) = terminal_input_app();
        app.ws.entries.insert("view/t".into(), json!({"kind":"terminal","resource":"r1","requires":["x.example.unsupported@1"]}));
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(100, 24)).unwrap();
        terminal.draw(|f| app.draw(f)).unwrap();
        let screen: String = terminal.backend().buffer().content.iter().map(|c| c.symbol()).collect();
        assert!(screen.contains("view t: unsupported requirements: x.example.unsupported@1"), "{screen}");
        assert_eq!(app.view_kind("t"), "placeholder", "a placeholder is not terminal key dispatch");
        assert!(!app.terms.contains_key("t"));
        app.on_event(Event::Paste("must not send".into()));
        app.on_event(Event::Key(KeyEvent::new(KeyCode::Char('x'), KeyModifiers::NONE)));
        assert!(app.message.contains("not sent"));
        assert!(tokio::time::timeout(std::time::Duration::from_millis(20), incoming.recv()).await.is_err(), "no attach or input");
    }

    #[tokio::test]
    async fn terminal_outer_requires_supported_and_terminal_fallback_still_attach() {
        for fallback in [false, true] {
            let (mut app, mut messages, server, mut incoming) = terminal_input_app();
            if fallback {
                app.ws.entries.insert("view/t".into(), json!({"kind":"terminal","resource":"r2","requires":["x.example.unsupported@1"],"fallback":"f"}));
                app.ws.entries.insert("view/f".into(), json!({"kind":"terminal","resource":"r1","requires":["fold"]}));
            } else {
                app.ws.entries.insert("view/t".into(), json!({"kind":"terminal","resource":"r1","requires":["fold"]}));
            }
            let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(80, 24)).unwrap();
            terminal.draw(|f| app.draw(f)).unwrap();
            let Incoming::Request { id, method, params } = next_terminal_call(&mut incoming).await else { panic!("supported attach") };
            assert_eq!(method, "resource.attach"); assert_eq!(params["resource"], "r1");
            server.respond(id, Ok(json!({"stream":17}))); app.on_msg(messages.recv().await.unwrap());
            terminal.draw(|f|app.draw(f)).unwrap();
            app.on_event(Event::Paste("supported".into()));
            let Incoming::Notification { method, params } = next_terminal_call(&mut incoming).await else { panic!("supported input") };
            assert_eq!(method, "stream.input"); assert_eq!(params["stream"], 17);
        }
    }

    #[tokio::test]
    async fn terminal_view_retirement_closes_input_and_attaches_fresh_when_restored() {
        for replacement in [json!({"kind":"panel","items":[{"type":"text","text":"plain panel"}]}), Value::Null,
            json!({"kind":"terminal","resource":"r2"})] {
            let (mut app, mut messages, server, mut incoming) = terminal_input_app();
            let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(80, 24)).unwrap();
            terminal.draw(|f| app.draw(f)).unwrap();
            let Incoming::Request { id, method, .. } = next_terminal_call(&mut incoming).await else { panic!("attach request") };
            assert_eq!(method, "resource.attach"); server.respond(id, Ok(json!({"stream":17})));
            app.on_msg(messages.recv().await.unwrap());
            terminal.draw(|f|app.draw(f)).unwrap();
            app.on_event(Event::Paste("normal".into()));
            let Incoming::Notification { method, params } = next_terminal_call(&mut incoming).await else { panic!("input notification") };
            assert_eq!(method, "stream.input"); assert_eq!(params["stream"], 17); assert_eq!(params["data"], B64.encode("normal"));
            change_terminal_view(&mut app, replacement);
            assert!(!app.terms.contains_key("t"), "retire on the transaction, before drawing");
            assert!(!app.stream_view.contains_key(&17));
            assert!(!app.view_streams.lock().unwrap().contains_key("t"));
            assert!(!app.input_queues.contains_key("t"));
            terminal.draw(|f| app.draw(f)).unwrap();
            app.on_event(Event::Paste("must not reach r1".into()));
            let Incoming::Notification { method, params } = next_terminal_call(&mut incoming).await else { panic!("close notification") };
            assert_eq!(method, "stream.close"); assert_eq!(params["stream"], 17);
            assert!(tokio::time::timeout(std::time::Duration::from_millis(20), incoming.recv()).await.is_err(), "no stale input");
            change_terminal_view(&mut app, json!({"kind":"terminal","resource":"r1"}));
            terminal.draw(|f| app.draw(f)).unwrap();
            let Incoming::Request { method, params, .. } = next_terminal_call(&mut incoming).await else { panic!("fresh attach") };
            assert_eq!(method, "resource.attach"); assert_eq!(params["resource"], "r1");
            assert!(app.terms["t"].stream.is_none(), "old stream is never reused");
        }
    }

    #[tokio::test]
    async fn terminal_view_retirement_rejects_late_attach_and_snapshot_changes() {
        for snapshot in [false, true] {
            let (mut app, mut messages, server, mut incoming) = terminal_input_app();
            let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(80, 24)).unwrap();
            terminal.draw(|f| app.draw(f)).unwrap();
            let Incoming::Request { id, .. } = next_terminal_call(&mut incoming).await else { panic!("attach request") };
            if snapshot {
                app.load(&json!({"epoch":"boot","seq":2,"entries":{
                    "workspace/active":{"value":{"layout":"main"}},"layout/main":{"value":{"view":"t"}},
                    "view/t":{"value":{"kind":"panel","items":[]}}
                }}));
            } else { change_terminal_view(&mut app, json!({"kind":"panel","items":[]})); }
            terminal.draw(|f| app.draw(f)).unwrap();
            server.respond(id, Ok(json!({"stream":19})));
            app.on_msg(messages.recv().await.unwrap());
            app.on_event(Event::Paste("late".into()));
            assert!(!app.terms.contains_key("t"));
            assert!(!app.stream_view.contains_key(&19));
            let Incoming::Notification { method, params } = next_terminal_call(&mut incoming).await else { panic!("close late stream") };
            assert_eq!(method, "stream.close"); assert_eq!(params["stream"], 19);
            assert!(tokio::time::timeout(std::time::Duration::from_millis(20), incoming.recv()).await.is_err());
        }
    }

    #[tokio::test]
    async fn terminal_view_retirement_cancels_an_inflight_paste_without_replay() {
        let (mut app, mut messages, server, mut incoming) = terminal_input_app();
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(80, 24)).unwrap();
        terminal.draw(|f| app.draw(f)).unwrap();
        let Incoming::Request { id, .. } = next_terminal_call(&mut incoming).await else { panic!("attach") };
        server.respond(id, Ok(json!({"stream":17}))); app.on_msg(messages.recv().await.unwrap());
        terminal.draw(|f|app.draw(f)).unwrap();
        app.on_event(Event::Paste("x".repeat(PASTE_CHUNK * 3)));
        let Incoming::Request { id, method, .. } = next_terminal_call(&mut incoming).await else { panic!("first paste chunk") };
        assert_eq!(method, "stream.input");
        app.send_to_focused(b"queued key".to_vec());
        change_terminal_view(&mut app, json!({"kind":"panel","items":[]}));
        assert!(app.input_queues.is_empty() && app.input_tasks.is_empty());
        server.respond(id, Ok(json!({}))); // A reply to an already dispatched chunk cannot release later chunks.
        let Incoming::Notification { method, .. } = next_terminal_call(&mut incoming).await else { panic!("close") };
        assert_eq!(method, "stream.close");
        assert!(tokio::time::timeout(std::time::Duration::from_millis(30), incoming.recv()).await.is_err());
    }

    #[tokio::test]
    async fn terminal_view_retirement_rejects_an_old_attach_after_restoration() {
        let (mut app, mut messages, server, mut incoming) = terminal_input_app();
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(80, 24)).unwrap();
        terminal.draw(|f| app.draw(f)).unwrap();
        let Incoming::Request { id: old, .. } = next_terminal_call(&mut incoming).await else { panic!("old attach") };
        change_terminal_view(&mut app, json!({"kind":"panel","items":[]}));
        change_terminal_view(&mut app, json!({"kind":"terminal","resource":"r1"}));
        terminal.draw(|f| app.draw(f)).unwrap();
        let Incoming::Request { id: new, .. } = next_terminal_call(&mut incoming).await else { panic!("new attach") };
        server.respond(old, Ok(json!({"stream":17}))); app.on_msg(messages.recv().await.unwrap());
        assert!(app.terms["t"].attaching && app.terms["t"].stream.is_none());
        let Incoming::Notification { method, params } = next_terminal_call(&mut incoming).await else { panic!("close stale attach") };
        assert_eq!(method, "stream.close"); assert_eq!(params["stream"], 17);
        server.respond(new, Ok(json!({"stream":18}))); app.on_msg(messages.recv().await.unwrap());
        assert_eq!(app.terms["t"].stream, Some(18));
    }

    #[tokio::test]
    async fn terminal_input_guard_checks_resolved_kind_resource_and_fallback_before_drawing() {
        for replacement in [json!({"kind":"panel","items":[]}), json!({"kind":"terminal","resource":"r2"}), Value::Null] {
            let (mut app, mut messages, server, mut incoming) = terminal_input_app();
            let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(80, 24)).unwrap();
            terminal.draw(|f| app.draw(f)).unwrap();
            let Incoming::Request { id, .. } = next_terminal_call(&mut incoming).await else { panic!("attach") };
            server.respond(id, Ok(json!({"stream":17}))); app.on_msg(messages.recv().await.unwrap());
            app.terms.get_mut("t").unwrap().feed(b"\x1b[?1000h\x1b[?1006h");
            // Bypass event retirement deliberately to exercise each independent effect guard.
            app.ws.entries.insert("view/t".into(), replacement);
            app.send_to_focused(b"key".to_vec());
            app.on_event(Event::Paste("paste".into()));
            app.send_input(17, b"direct".to_vec());
            let mouse = MouseEvent { kind:MouseEventKind::Down(MouseButton::Left), column:2, row:2, modifiers:KeyModifiers::NONE };
            assert_eq!(app.forward_mouse("t", &mouse),Some(false));
            assert!(app.message.contains("not sent"));
            assert!(tokio::time::timeout(std::time::Duration::from_millis(20), incoming.recv()).await.is_err());
        }
        let (mut app, mut messages, server, mut incoming) = terminal_input_app();
        app.ws.entries.insert("view/t".into(), json!({"kind":"x.unknown","fallback":"f"}));
        app.ws.entries.insert("view/f".into(), json!({"kind":"terminal","resource":"r1"}));
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(80, 24)).unwrap();
        terminal.draw(|f| app.draw(f)).unwrap();
        let Incoming::Request { id, .. } = next_terminal_call(&mut incoming).await else { panic!("fallback attach") };
        server.respond(id, Ok(json!({"stream":17}))); app.on_msg(messages.recv().await.unwrap());
        app.on_event_record(&json!({"epoch":"boot","seq":2,"type":"entries","data":{"changes":[
            {"key":"view/f","value":{"kind":"panel","items":[]},"version":2}
        ]}}));
        assert!(!app.terms.contains_key("t"), "a changed fallback also retires its dependent terminal");
    }

    #[tokio::test]
    async fn public_view_transaction_retires_input_while_leaf_and_resource_stay_alive() {
        use crate::server::{start, Backend};
        for late in [false, true] {
            let dir = tempfile::Builder::new().prefix("pr").tempdir().unwrap();
            let socket = crate::transport::test_endpoint(dir.path());
            let core = start(socket.clone(), dir.path().join("state"), false, Backend::Fake, None).unwrap();
            let (owner, mut events, _) = client::connect(&socket, "test").await.unwrap();
            owner.call("resource.spawn", json!({"argv":["sh"]})).await.unwrap();
            owner.call("workspace.apply", json!({"ops":[
                {"op":"set","key":"workspace/active","value":{"layout":"main"}},
                {"op":"set","key":"layout/main","value":{"view":"t"}},
                {"op":"set","key":"view/t","value":{"kind":"terminal","resource":"r1"}}
            ]})).await.unwrap();
            let snap = owner.call("workspace.snapshot", Value::Null).await.unwrap();
            owner.call("events.subscribe", json!({"epoch":snap["epoch"],"from":snap["seq"]})).await.unwrap();
            let (mut app, mut messages, server, mut incoming) = terminal_input_app();
            app.load(&snap);
            let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(80, 24)).unwrap();
            terminal.draw(|f| app.draw(f)).unwrap();
            let Incoming::Request { id, .. } = next_terminal_call(&mut incoming).await else { panic!("attach") };
            if !late { server.respond(id.clone(), Ok(json!({"stream":17}))); app.on_msg(messages.recv().await.unwrap()); }
            owner.call("workspace.apply", json!({"ops":[{"op":"set","key":"view/t","value":{
                "kind":"panel","items":[{"type":"text","text":"plain panel"}]
            }}]})).await.unwrap();
            tokio::time::timeout(std::time::Duration::from_secs(2), async {
                while app.ws.entries["view/t"]["kind"] != "panel" { app.on_incoming(events.recv().await.unwrap()); }
            }).await.unwrap();
            assert_eq!(app.ws.entries["layout/main"]["view"], "t");
            assert_eq!(app.ws.resources["r1"]["state"], "live");
            terminal.draw(|f| app.draw(f)).unwrap();
            if late { server.respond(id, Ok(json!({"stream":17}))); app.on_msg(messages.recv().await.unwrap()); }
            app.on_event(Event::Paste("must not send".into()));
            let Incoming::Notification { method, params } = next_terminal_call(&mut incoming).await else { panic!("close") };
            assert_eq!(method, "stream.close"); assert_eq!(params["stream"], 17);
            assert!(tokio::time::timeout(std::time::Duration::from_millis(20), incoming.recv()).await.is_err());
            crate::server::shutdown(&core).await;
        }
    }

    #[tokio::test]
    async fn a_key_for_a_terminal_without_a_stream_says_it_was_not_sent() {
        // scale-rca: send_to_focused dropped such keys silently. Never queued for later (no replay).
        let (mut app, _) = app();
        app.leaves = vec!["view".into()];
        app.ws.entries.insert("view/view".into(), json!({"kind":"terminal","resource":"r1"}));
        app.terms.insert("view".into(), Term { resource:"r1".into(), stream:None, emu:new_parser(80,24), size:(80,24), attaching:true, attachment:0, closed:None, retry_at:None, modes:Default::default() });
        app.send_to_focused(b"x".to_vec());
        assert_eq!(app.message, "not sent: still attaching to this terminal");
        app.terms.get_mut("view").unwrap().closed = Some("slow_consumer".into());
        app.send_to_focused(b"x".to_vec());
        assert_eq!(app.message, "not sent: this terminal's stream is closed (slow_consumer)");
        assert!(app.typed.is_none(), "nothing went out");
    }

    #[tokio::test]
    async fn early_attach_buffer_overflow_is_a_gap_not_retained_bytes() {
        let (mut app, _) = app();
        app.ws.entries.insert("view/view".into(), json!({"kind":"terminal","resource":"r1"}));
        app.terms.insert("view".into(), Term { resource:"r1".into(), stream:None, emu:new_parser(80,24), size:(80,24), attaching:true, attachment:0, closed:None, retry_at:None, modes:Default::default() });
        let bytes = B64.encode(vec![b'x'; 65536]);
        for _ in 0..256 { app.on_incoming(Incoming::Notification { method:"stream.data".into(), params:json!({"stream":1,"data":bytes}) }); }
        assert!(!app.early.contains_key(&1));
        assert_eq!(app.early_closed[&1], "slow_consumer");
        app.on_msg(Msg::Attached { connection:app.connection, attachment:0, view:"view".into(), resource:"r1".into(), size:(80,24), result:Ok(1) });
        assert_eq!(app.terms["view"].stream, None);
        assert!(app.terms["view"].retry_at.is_some());
    }

    #[tokio::test]
    async fn busy_snapshot_starts_recovery_and_retries_without_exiting() {
        for kind in ["overloaded","unavailable","timeout"] {
            let (a,b)=tokio::io::duplex(4096);
            let (ar,aw)=tokio::io::split(a);let(br,bw)=tokio::io::split(b);
            let(client,_)=Peer::spawn(ar,aw);let(server,mut incoming)=Peer::spawn(br,bw);
            tokio::spawn(async move {while let Some(Incoming::Request{id,..})=incoming.recv().await {
                server.respond(id,Err(crate::rpc::RpcError::new(kind,"snapshot busy")));
            }});
            let snap=snapshot_for_client(&client,&json!({"epoch":"boot","seq":1})).await.expect("busy startup must reach recovery UI");
            assert_eq!(snap["retry_snapshot"],true);
            let(tx,_)=mpsc::unbounded_channel();let mut app=App::new(client.clone(),tx);app.load(&snap);
            assert!(app.retry_snapshot.is_some(),"startup and reconnect must schedule recovery without waiting for an event");
            let mut terminal=ratatui::Terminal::new(ratatui::backend::TestBackend::new(100,24)).unwrap();
            terminal.draw(|f|app.draw(f)).unwrap();
            assert!(terminal.backend().buffer().content.iter().map(|c|c.symbol()).collect::<String>().contains("core busy"));
            assert!(!client.is_closed());
            app.run_command("client.quit",Value::Null,Value::Null,None);assert!(app.quit);
        }
    }

    #[test]
    fn snapshot_backoff_is_jittered_and_bounded_even_after_long_outage() {
        for attempt in [0,1,2,3,99,u32::MAX] {for _ in 0..16 {
            let delay=snapshot_retry_delay(attempt);
            assert!((std::time::Duration::from_millis(500)..=std::time::Duration::from_secs(3)).contains(&delay));
        }}
    }

    #[tokio::test]
    async fn busy_snapshot_retry_deadline_is_not_starved_by_ready_messages() {
        let(mut app,mut messages)=app();
        app.retry_snapshot=Some(std::time::Instant::now()-std::time::Duration::from_secs(1));
        app.tx.send(Msg::Info("event storm".into())).unwrap();
        let(_,mut incoming)=Peer::spawn(tokio::io::empty(),tokio::io::sink());
        let(key_tx,mut keys)=mpsc::unbounded_channel();let mut reconnecting=None;
        key_tx.send(Event::Key(KeyEvent::new(KeyCode::Char('g'),KeyModifiers::CONTROL))).unwrap();
        let UiInput::Key(key)=next_input(&app,&mut incoming,&mut messages,&mut keys,&mut reconnecting,None).await.unwrap() else{panic!("keys retain priority")};
        app.on_event(key);assert!(matches!(app.overlay,Some(Overlay::Prefix{..})));
        assert!(matches!(next_input(&app,&mut incoming,&mut messages,&mut keys,&mut reconnecting,None).await.unwrap(),UiInput::Tick));
    }

    #[tokio::test]
    async fn transient_snapshot_refusal_retries_in_place_and_preserves_event_fencing() {
        for kind in ["overloaded","unavailable","timeout"] {
            let(mut app,_)=app();app.load(&snapshot(1,"old"));app.resyncing=true;
            app.on_msg(Msg::Snapshot{generation:app.generation,result:Err(crate::rpc::RpcError::new(kind,"snapshot busy"))});
            assert!(!app.peer.is_closed(),"{kind} must not reconnect/reattach terminals");
            assert!(app.retry_snapshot.is_some());
            app.on_incoming(delta(2,"discard-until-snapshot"));
            assert_eq!(app.ws.entries["doc/test/value"],"old","retry wait must remain fenced");
            let before=app.generation;
            app.on_incoming(Incoming::Notification{method:"missed".into(),params:Value::Null});
            assert_eq!(app.generation,before,"events must not bypass backoff");
            app.retry_snapshot=Some(std::time::Instant::now());app.retry_snapshot_if_due();
            assert!(app.resyncing&&app.generation>before);
            app.on_incoming(delta(4,"new"));
            app.on_msg(Msg::Snapshot{generation:app.generation,result:Ok(snapshot(3,"base"))});
            assert_eq!(app.ws.entries["doc/test/value"],"new");assert_eq!(app.ws.seq,4);
            assert!(app.retry_snapshot.is_none());assert!(!app.resyncing);
            assert!(!app.message.contains("core busy"),"busy notice clears once a fresh snapshot arrives");
        }
    }

    #[tokio::test]
    async fn resync_snapshot_cannot_overwrite_newer_entries() {
        let (mut app, _) = app();
        app.load(&snapshot(1, "old"));
        app.on_incoming(Incoming::Notification { method: "missed".into(), params: Value::Null });
        app.on_incoming(delta(2, "new"));
        assert_eq!(app.ws.entries["doc/test/value"], "old", "deltas are fenced while snapshot is in flight");
        app.on_msg(Msg::Snapshot { generation: app.generation, result: Ok(snapshot(1, "old")) });
        assert_eq!(app.ws.entries["doc/test/value"], "new");
        assert_eq!(app.ws.seq, 2);
        app.on_incoming(delta(1, "stale"));
        assert_eq!(app.ws.entries["doc/test/value"], "new", "pre-snapshot events cannot regress state");
    }

    #[tokio::test]
    async fn resync_discards_subsumed_events_and_late_snapshot_replies() {
        let (mut app, _) = app();
        app.load(&snapshot(1, "old"));
        app.resync();
        let first = app.generation;
        app.resync();
        app.on_incoming(delta(2, "older-than-snapshot"));
        app.on_msg(Msg::Snapshot { generation: first, result: Ok(snapshot(1, "stale")) });
        assert!(app.resyncing);
        app.on_msg(Msg::Snapshot { generation: app.generation, result: Ok(snapshot(3, "current")) });
        assert_eq!(app.ws.entries["doc/test/value"], "current");
        app.disconnected();
        app.on_msg(Msg::Snapshot { generation: first, result: Ok(snapshot(1, "stale")) });
        assert_eq!(app.ws.entries["doc/test/value"], "current");
    }

    #[tokio::test]
    async fn recovery_buffer_is_bounded_and_overflow_requests_a_new_snapshot() {
        let (mut app, _) = app();
        app.load(&snapshot(0, "old"));
        app.resync();
        let first = app.generation;
        for seq in 1..=10_001 {
            app.on_incoming(delta(seq, "new"));
        }
        assert!(app.generation > first);
        assert_eq!(app.buffered.len(), 1);
    }

    #[tokio::test]
    async fn reconnect_pending_still_selects_prefix_and_quit_without_a_pty() {
        let (mut app, mut messages) = app();
        app.disconnected();
        assert!(app.message.contains("reconnecting"));
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(80, 24)).unwrap();
        terminal.draw(|f| app.draw(f)).unwrap();
        let screen: String = terminal.backend().buffer().content.iter().map(|c| c.symbol()).collect();
        assert!(screen.contains("reconnecting"));
        let (_, mut incoming) = Peer::spawn(tokio::io::empty(), tokio::io::sink()); // Closed old connection must not starve keys.
        let (keys_tx, mut keys) = mpsc::unbounded_channel();
        let task = tokio::spawn(std::future::pending::<Connection>());
        let mut reconnecting = Some(task);
        for key in [KeyEvent::new(KeyCode::Char('g'), KeyModifiers::CONTROL), KeyEvent::new(KeyCode::Char('q'), KeyModifiers::NONE)] {
            keys_tx.send(Event::Key(key)).unwrap();
            let input = tokio::time::timeout(std::time::Duration::from_secs(1), next_input(&app, &mut incoming, &mut messages, &mut keys, &mut reconnecting, None)).await.unwrap().unwrap();
            let UiInput::Key(ev) = input else { panic!("key must stay reachable") };
            app.on_event(ev);
        }
        assert!(app.quit);
        reconnecting.unwrap().abort();
    }

    #[tokio::test]
    async fn stale_attach_reply_cannot_adopt_or_close_a_new_connections_stream() {
        use tokio::io::AsyncBufReadExt;
        let (mut app, _) = app();
        let old_connection = app.connection;
        app.disconnected();
        let (local, remote) = tokio::io::duplex(4096);
        let (reader, writer) = tokio::io::split(local);
        let (peer, _) = Peer::spawn(reader, writer);
        app.reconnected(peer, &snapshot(1, "current"));
        app.ws.entries.insert("view/view".into(), json!({"kind":"terminal","resource":"r1"}));
        app.terms.insert("view".into(), Term {
            resource: "r1".into(), stream: None, emu: new_parser(80, 24),
            size: (80, 24), attaching: true, attachment: 0, closed: None, retry_at: None, modes: Default::default(),
        });
        app.on_msg(Msg::Attached { connection: old_connection, attachment: 0, view: "view".into(), resource: "r1".into(), size:(80,24), result: Ok(1) });
        assert!(app.terms["view"].attaching);
        assert_eq!(app.terms["view"].stream, None);
        // Even a removed view's stale successful reply must not close the same id on the new peer.
        app.on_msg(Msg::Attached { connection: old_connection, attachment: 0, view: "removed".into(), resource: "r1".into(), size:(80,24), result: Ok(1) });
        let mut lines = tokio::io::BufReader::new(remote).lines();
        assert!(tokio::time::timeout(std::time::Duration::from_millis(20), lines.next_line()).await.is_err());
        app.on_msg(Msg::Attached { connection: app.connection, attachment: 0, view: "view".into(), resource: "r1".into(), size:(80,24), result: Ok(1) });
        assert_eq!(app.terms["view"].stream, Some(1));
    }

    #[tokio::test]
    async fn reconnect_draw_reattaches_terminal_and_repaints_backend_output() {
        use crate::server::{start, Backend};
        let dir = tempfile::Builder::new().prefix("pr").tempdir().unwrap();
        assert_eq!(dir.path().parent(), Some(std::env::temp_dir().as_path()), "fixture must respect the platform temp directory");
        let socket = crate::transport::test_endpoint(dir.path());
        let core = start(socket.clone(), dir.path().join("state"), false, Backend::Fake, None).unwrap();
        let (peer, mut incoming, _) = client::connect(&socket, "test").await.unwrap();
        peer.call("resource.spawn", json!({"argv": ["sh"]})).await.unwrap();
        peer.call("command.invoke", json!({"name": "vqro.layout.reset"})).await.unwrap();
        let snap = peer.call("workspace.snapshot", Value::Null).await.unwrap();
        let (mut app, mut messages) = app();
        app.terms.insert("term-r1".into(), Term {
            resource: "r1".into(), stream: Some(99), emu: new_parser(80, 24),
            size: (80, 24), attaching: false, attachment: 0, closed: None, retry_at: None, modes: Default::default(),
        });
        app.stream_view.insert(99, "term-r1".into());
        app.early.insert(99, vec![b"stale".to_vec()]);
        app.disconnected();
        app.reconnected(peer, &snap);
        assert!(app.terms.is_empty());
        assert!(app.stream_view.is_empty());
        assert!(app.early.is_empty());
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(80, 24)).unwrap();
        terminal.draw(|f| app.draw(f)).unwrap();
        tokio::time::timeout(std::time::Duration::from_secs(2), async {
            loop {
                tokio::select! {
                    Some(m) = incoming.recv() => app.on_incoming(m),
                    Some(m) = messages.recv() => app.on_msg(m),
                }
                if app.terms.values().any(|t| t.stream.is_some() && t.emu.contents().contains("fake f1")) {
                    break;
                }
            }
        }).await.unwrap();
        terminal.draw(|f| app.draw(f)).unwrap();
        let screen: String = terminal.backend().buffer().content.iter().map(|c| c.symbol()).collect();
        assert!(screen.contains("fake f1"), "reattached output must be repainted");
        // A stream can close while its resource stays live and emits no new resource event.
        let sid = app.terms["term-r1"].stream.unwrap();
        app.on_incoming(Incoming::Notification { method: "stream.closed".into(), params: json!({"stream": sid, "reason": {"reason": "slow_consumer"}}) });
        assert!(app.terms["term-r1"].stream.is_none());
        app.terms.get_mut("term-r1").unwrap().retry_at = Some(std::time::Instant::now());
        terminal.draw(|f| app.draw(f)).unwrap();
        tokio::time::timeout(std::time::Duration::from_secs(2), async {
            loop {
                tokio::select! {
                    Some(m) = incoming.recv() => app.on_incoming(m),
                    Some(m) = messages.recv() => app.on_msg(m),
                }
                let term = &app.terms["term-r1"];
                if term.stream.is_some_and(|new| new != sid) && term.emu.contents().contains("fake f1") { break; }
            }
        }).await.unwrap();
        crate::server::shutdown(&core).await;
    }

    #[tokio::test]
    async fn closure_before_attach_reply_cannot_adopt_a_closed_stream() {
        let (mut app, _) = app();
        app.ws.entries.insert("view/view".into(), json!({"kind":"terminal","resource":"r1"}));
        app.terms.insert("view".into(), Term {
            resource: "r1".into(), stream: None, emu: new_parser(80, 24),
            size: (80, 24), attaching: true, attachment: 0, closed: None, retry_at: None, modes: Default::default(),
        });
        app.on_incoming(Incoming::Notification { method: "stream.closed".into(), params: json!({"stream": 7, "reason": {"reason": "slow_consumer"}}) });
        app.on_msg(Msg::Attached { connection: app.connection, attachment: 0, view: "view".into(), resource: "r1".into(), size:(80,24), result: Ok(7) });
        assert!(app.terms["view"].stream.is_none());
        assert_eq!(app.terms["view"].closed.as_deref(), Some("slow_consumer"));
        assert!(app.early_closed.is_empty());
    }

    #[test]
    fn closed_live_terminal_retries_without_a_resource_event_and_resets_parser() {
        let mut term = Term {
            resource: "r1".into(), stream: Some(1), emu: new_parser(80, 24),
            size: (80, 24), attaching: false, attachment: 0, closed: None, retry_at: None, modes: Default::default(),
        };
        term.emu.process(b"old\x1b[");
        term.close("slow_consumer".into());
        let now = std::time::Instant::now();
        assert!(!term.can_attach(true, now), "retry is paced");
        assert!(!term.can_attach(false, now + std::time::Duration::from_secs(2)));
        assert!(term.can_attach(true, now + std::time::Duration::from_secs(2)));
        term.begin_attach();
        assert!(term.attaching);
        assert!(term.closed.is_none());
        term.emu.process(b"repaint");
        assert_eq!(term.emu.contents(), "repaint", "fresh attach cannot reuse old VT state");
    }

    #[tokio::test]
    async fn bindings_honour_when_and_fall_through_while_profiles_keep_winning() {
        let (mut app, _) = app();
        app.ws.entries.insert("workspace/active".into(), json!({"layout": "main"}));
        app.ws.entries.insert("layout/main".into(), json!({"split": "h", "children": [{"view": "agents-r8"}, {"view": "t1"}]}));
        app.ws.entries.insert("view/agents-r8".into(), json!({"kind": "panel", "title": "Agent r8", "resource": "r8", "items": []}));
        app.ws.entries.insert("view/t1".into(), json!({"kind": "terminal", "resource": "r1"}));
        app.ws.resources.insert("r8".into(), json!({"id": "r8", "kind": "agent", "state": "live", "available": true}));
        app.ws.resources.insert("r1".into(), json!({"id": "r1", "kind": "terminal", "state": "live", "available": true}));
        app.ws.entries.insert("binding/agents.prompt".into(), json!({"key": "p", "command": "agents.prompt", "input": "Prompt agent", "label": "prompt agent", "when": {"resource_kind": "agent"}}));
        for name in ["agents.prompt", "x.paste"] {
            app.ws.commands.insert(name.into(), json!({"name": name, "available": true}));
        }
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(100, 24)).unwrap();
        terminal.draw(|frame| app.draw(frame)).unwrap();
        let (agent, shell) = (app.hit.leaves.iter().position(|l| l.0 == "agents-r8").unwrap(), app.hit.leaves.iter().position(|l| l.0 == "t1").unwrap());
        let p = KeyEvent::new(KeyCode::Char('p'), KeyModifiers::NONE);
        let on = |app: &App, pane: usize| app.binding_for("p", &app.ctx_leaf(pane)).map(|b| b["command"].as_str().unwrap().to_string());
        let listed = |app: &mut App, pane: usize| { app.focus = pane; app.prefix_items().iter().any(|r| r.binding["command"] == "agents.prompt") };

        assert_eq!(app.ctx_leaf(agent)["resource_kind"], "agent");
        assert_eq!(app.ctx_leaf(shell)["resource_kind"], "terminal");
        assert_eq!(on(&app, agent).as_deref(), Some("agents.prompt"));
        assert_eq!(on(&app, shell), None, "a binding whose `when` fails is no candidate");
        assert!(listed(&mut app, agent) && !listed(&mut app, shell), "the prefix menu shows what the key does here");

        // On a shell pane, p neither prompts nor runs anything; it says why.
        app.focus = shell;
        app.on_prefix_key(p, false);
        assert!(app.overlay.is_none(), "no prompt that would only fail after typing");
        // On the agent pane, p asks for the text first.
        app.focus = agent;
        app.on_prefix_key(p, false);
        assert!(matches!(&app.overlay, Some(Overlay::Input { prompt, item, .. }) if prompt == "Prompt agent" && item.command == "agents.prompt"));
        app.overlay = None;

        // Fall-through: an unconditional binding for the same key serves panes where `when` fails.
        app.ws.entries.insert("binding/z.p".into(), json!({"key": "p", "command": "x.paste"}));
        assert_eq!(on(&app, agent).as_deref(), Some("agents.prompt"), "same priority: lowest id");
        assert_eq!(on(&app, shell).as_deref(), Some("x.paste"));
        // A selected keymap profile (priority 10, no `when`) keeps winning everywhere.
        app.ws.entries.insert("binding/keys.p".into(), json!({"key": "p", "command": "client.tab", "args": {"to": "prev"}, "priority": 10, "owner": "keys"}));
        app.ws.entries.insert("extension/keys".into(), json!({"argv": ["x"]}));
        assert_eq!(on(&app, agent).as_deref(), Some("client.tab"));
        assert_eq!(on(&app, shell).as_deref(), Some("client.tab"));
        // Shift-p is its own key: P opens Agent settings on agent panes while a profile owns p.
        app.ws.entries.insert("binding/agents.config".into(), json!({"key": "P", "command": "agents.config", "label": "agent settings", "when": {"resource_kind": "agent"}}));
        app.ws.commands.insert("agents.config".into(), json!({"name": "agents.config", "available": true}));
        let shift_p = KeyEvent::new(KeyCode::Char('P'), KeyModifiers::SHIFT);
        assert_eq!(keys::name(&shift_p).as_deref(), Some("P"));
        assert_eq!(app.binding_for("P", &app.ctx_leaf(agent)).map(|b| b["command"].clone()), Some(json!("agents.config")));
        assert_eq!(app.binding_for("P", &app.ctx_leaf(shell)), None);
        app.focus = agent;
        assert!(app.prefix_items().iter().any(|r| r.binding["command"] == "agents.config" && r.key.as_deref() == Some("P")));
    }

    #[tokio::test]
    async fn palette_enter_stages_hinted_commands_but_invokes_arguments_and_plain_commands() {
        use tokio::io::{AsyncBufReadExt, BufReader};
        let (client, server) = tokio::io::duplex(8192);
        let (reader, writer) = tokio::io::split(client);
        let (peer, _) = Peer::spawn(reader, writer);
        let (tx, _rx) = mpsc::unbounded_channel();
        let mut app = App::new(peer, tx);
        let mut requests = BufReader::new(server);
        for (name, input) in [("hinted", json!("Folder path")), ("plain", Value::Null), ("unknown", json!({"future":true}))] {
            app.ws.commands.insert(name.into(), json!({"name":name,"title":"Example","available":true,"input":input}));
        }
        // Even a menu contribution must not bypass inline staging for a hinted command.
        app.ws.entries.insert("menu/hinted".into(), json!({"where":"pane","command":"hinted","input":"Old prompt"}));
        app.overlay = Some(Overlay::Palette { query: "hint".into(), sel: 0 });
        app.on_overlay_key(KeyEvent::new(KeyCode::Enter, KeyModifiers::NONE));
        assert!(matches!(&app.overlay, Some(Overlay::Palette { query, sel: 0 }) if query == "hinted "));
        let mut line = String::new();
        assert!(tokio::time::timeout(std::time::Duration::from_millis(20), requests.read_line(&mut line)).await.is_err(), "staging sends no invocation");
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(80, 24)).unwrap();
        terminal.draw(|f| app.draw_menu_overlay(f, Rect::new(0, 0, 80, 23), &Palette::default(), &Icons::new(None, false))).unwrap();
        let screen: String = terminal.backend().buffer().content.iter().map(|c| c.symbol()).collect();
        assert!(screen.contains("Folder path"), "palette renders the input hint");
        // Empty/whitespace arguments keep staging; Tab uses the same inline prompt.
        app.overlay = Some(Overlay::Palette { query: "hinted   ".into(), sel: 0 });
        app.on_overlay_key(KeyEvent::new(KeyCode::Enter, KeyModifiers::NONE));
        assert!(matches!(&app.overlay, Some(Overlay::Palette { query, .. }) if query == "hinted "));
        app.overlay = Some(Overlay::Palette { query: "hint".into(), sel: 0 });
        app.on_overlay_key(KeyEvent::new(KeyCode::Tab, KeyModifiers::NONE));
        assert!(matches!(&app.overlay, Some(Overlay::Palette { query, .. }) if query == "hinted "));
        for (query, name, text) in [("hinted /some folder", "hinted", Some("/some folder")), ("hinted {\"text\":\"json path\"}", "hinted", Some("json path")), ("plain", "plain", None), ("unknown", "unknown", None)] {
            app.overlay = Some(Overlay::Palette { query: query.into(), sel: 0 });
            app.on_overlay_key(KeyEvent::new(KeyCode::Enter, KeyModifiers::NONE));
            assert!(app.overlay.is_none());
            line.clear();
            tokio::time::timeout(std::time::Duration::from_secs(1), requests.read_line(&mut line)).await.unwrap().unwrap();
            let request: Value = serde_json::from_str(&line).unwrap();
            assert_eq!(request["method"], "command.invoke");
            assert_eq!(request["params"]["name"], name);
            assert_eq!(request["params"]["args"]["text"].as_str(), text);
        }
    }

    fn winner(cands: &[(String, Value)], key: &str) -> String {
        cands[resolve(cands)[key]].0.clone()
    }

    #[test]
    fn priority_then_defaults_then_id() {
        let b = |id: &str, v: Value| (id.to_string(), v);
        let mut cands: Vec<(String, Value)> = builtin_bindings().into_iter().map(|v| (format!("{BUILTIN}{}", v["key"].as_str().unwrap()), v)).collect();
        cands.push(b("binding/tabs.new", json!({"key": "n", "command": "tabs.open"})));
        cands.push(b("binding/a.q", json!({"key": "q", "command": "x.y"})));
        cands.push(b("binding/z.n", json!({"key": "n", "command": "x.y"})));
        cands.push(b("binding/keys.n", json!({"key": "n", "command": "client.tab", "priority": 10})));
        cands.push(b("binding/keys.u", json!({"key": "u", "command": "client.none", "priority": 10})));
        cands.push(b("binding/keys.left", json!({"key": "left", "command": "client.focus"})));
        cands.push(b("binding/future", json!({"key": "Hyper-x", "command": "x.y"})));
        assert_eq!(winner(&cands, "q"), "builtin:q", "defaults win ties");
        assert_eq!(winner(&cands, "n"), "binding/keys.n", "priority wins");
        assert_eq!(winner(&cands, "u"), "binding/keys.u", "unbinding is a binding that wins");
        assert_eq!(winner(&cands, "Left"), "binding/keys.left", "named keys are normalized");
        assert!(!resolve(&cands).contains_key("Hyper-x"), "unknown keys are ignored");
        cands.retain(|(id, _)| id != "binding/keys.n");
        assert_eq!(winner(&cands, "n"), "binding/tabs.new", "then the lowest id");
    }

    #[test]
    fn directional_focus() {
        // +---+-----+
        // | 0 |  1  |
        // |   +--+--+
        // |   |2 |3 |
        // +---+--+--+
        let r = |x, y, w, h| Rect { x, y, width: w, height: h };
        let rects = [r(0, 0, 10, 20), r(10, 0, 20, 10), r(10, 10, 10, 10), r(20, 10, 10, 10)];
        assert_eq!(neighbour(&rects, 0, "right"), Some(1), "touching panes: the better aligned, then the first");
        assert_eq!(neighbour(&rects, 1, "down"), Some(2));
        assert_eq!(neighbour(&rects, 3, "left"), Some(2));
        assert_eq!(neighbour(&rects, 3, "up"), Some(1));
        assert_eq!(neighbour(&rects, 2, "left"), Some(0));
        assert_eq!(neighbour(&rects, 0, "left"), None);
        assert_eq!(neighbour(&rects, 0, "sideways"), None);
    }

    #[test]
    fn paste_is_bracketed_only_when_the_program_asked_and_cannot_close_the_bracket_early() {
        assert_eq!(paste_bytes("a\nb\n", false), b"a\nb\n".to_vec());
        assert_eq!(paste_bytes("a\nb\n", true), b"\x1b[200~a\nb\n\x1b[201~".to_vec());
        // A paste that contains the end marker must not end the bracket and run the rest as typed input.
        assert_eq!(paste_bytes("x\x1b[201~rm -rf ~\n", true), b"\x1b[200~xrm -rf ~\n\x1b[201~".to_vec());
    }

    #[tokio::test]
    async fn output_right_after_typing_into_its_stream_is_an_echo_drawn_at_once() {
        let (mut app, _) = app();
        let data = |sid: u64| Incoming::Notification { method: "stream.data".into(), params: json!({"stream": sid, "data": "eA=="}) };
        assert!(!app.echo(&data(7)), "nothing typed yet");
        app.ws.entries.insert("view/view".into(), json!({"kind":"terminal","resource":"r1"}));
        app.terms.insert("view".into(), Term { resource:"r1".into(), stream:Some(7), emu:new_parser(80,24), size:(80,24), attaching:false, attachment:0, closed:None, retry_at:None, modes:Default::default() });
        app.stream_view.insert(7, "view".into());
        app.send_input(7, b"x".to_vec());
        assert!(app.echo(&data(7)));
        assert!(!app.echo(&data(8)), "another pane's output stays background");
        assert!(!app.echo(&Incoming::Notification { method: "stream.closed".into(), params: json!({"stream": 7}) }));
        app.typed = Some((7, std::time::Instant::now() - ECHO_WINDOW));
        assert!(!app.echo(&data(7)), "a program streaming after the key is background again");
    }

    #[test]
    fn pick_filter_rows_and_titles() {
        let rows: Vec<String> = ["Alpha", "beta", "GAMMA", "alphabet"].iter().map(|s| s.to_string()).collect();
        assert_eq!(filter_rows(&rows, ""), vec![0, 1, 2, 3]);
        assert_eq!(filter_rows(&rows, "ALPHA"), vec![0, 3], "case-insensitive substring");
        assert_eq!(filter_rows(&rows, "zz"), Vec::<usize>::new());
        assert_eq!(pick_title(" ", 3, 3, ""), (" ".to_string(), None), "short lists stay plain");
        assert_eq!(pick_title(" ", 11, 11, ""), (" 11 of 11 · type to filter ".to_string(), Some(String::new())));
        assert_eq!(pick_title(" pick a terminal ", 2, 40, "r1"), (" pick a terminal · 2 of 40 · Esc clears ".to_string(), Some("r1".into())));
    }

    #[tokio::test]
    async fn long_option_menus_filter_as_you_type_and_esc_clears_before_closing() {
        let (mut app, _) = app();
        let options: Vec<Value> = (0..24).map(|i| json!({"label": format!("Model {i:02}"), "value": format!("m{i:02}"), "input": format!("chosen m{i:02}")})).collect();
        app.options_menu(&json!({"command": "x.model", "value": "m03", "options": options}), json!({}), None);
        let key = |c| KeyEvent::new(c, KeyModifiers::NONE);
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(80, 40)).unwrap();
        terminal.draw(|f| app.draw(f)).unwrap();
        let screen: String = terminal.backend().buffer().content.iter().map(|c| c.symbol()).collect();
        assert!(screen.contains("24 of 24") && screen.contains("type to filter"), "{screen}");
        for c in ['1', '7'] {
            app.on_key(key(KeyCode::Char(c)));
        }
        assert_eq!(app.overlay_len(), 1);
        terminal.draw(|f| app.draw(f)).unwrap();
        let screen: String = terminal.backend().buffer().content.iter().map(|c| c.symbol()).collect();
        assert!(screen.contains("1 of 24") && screen.contains("> 17") && screen.contains("Model 17") && !screen.contains("Model 16"), "{screen}");
        // Backspace widens again; arrows move within the kept rows.
        app.on_key(key(KeyCode::Backspace));
        assert_eq!(app.overlay_len(), 12, "\"1\": 01, 10-19 and 21");
        app.on_key(key(KeyCode::Down));
        app.on_key(key(KeyCode::Enter));
        assert!(matches!(&app.overlay, Some(Overlay::Input { prompt, .. }) if prompt == "chosen m10"), "Enter runs the selected kept row");
        // Esc clears the query first, then closes.
        app.overlay = None;
        app.options_menu(&json!({"command": "x.model", "options": (0..24).map(|i| json!({"label": format!("Model {i:02}"), "value": i})).collect::<Vec<_>>()}), json!({}), None);
        app.on_key(key(KeyCode::Char('z')));
        assert_eq!(app.overlay_len(), 0);
        app.on_key(key(KeyCode::Enter));
        assert!(matches!(&app.overlay, Some(Overlay::Menu { query, .. }) if query == "z"), "Enter with no match runs nothing and keeps the text");
        app.on_key(key(KeyCode::Esc));
        assert!(matches!(&app.overlay, Some(Overlay::Menu { query, .. }) if query.is_empty()));
        assert_eq!(app.overlay_len(), 24);
        app.on_key(key(KeyCode::Esc));
        assert!(app.overlay.is_none());
    }

    #[tokio::test]
    async fn a_panels_menu_context_joins_its_pane_context_for_when() {
        // pane-batch2 / agent-standard-coord (batch 5): agent menu items show only while they apply, from live content.
        let (mut app, _) = app();
        app.ws.entries.insert("workspace/active".into(), json!({"layout": "main"}));
        app.ws.entries.insert("layout/main".into(), json!({"view": "p"}));
        app.ws.entries.insert("view/p".into(), json!({"kind":"panel","items":[{"text":"x"}],"menu_context":{"agent_working":true,"queued":2,"nested":{"no":1}}}));
        app.ws.entries.insert("menu/abort".into(), json!({"where":"pane","label":"Abort","command":"client.zoom","when":{"menu.agent_working":true}}));
        app.ws.entries.insert("menu/clear".into(), json!({"where":"pane","label":"Clear queue","command":"client.zoom","when":{"menu.agent_queued":true}}));
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(80, 20)).unwrap();
        terminal.draw(|f| app.draw(f)).unwrap();
        let ctx = app.ctx_leaf(0);
        assert_eq!((ctx["menu.agent_working"].clone(), ctx["menu.queued"].clone()), (json!(true), json!(2)));
        assert!(ctx.get("menu.nested").is_none(), "only plain values");
        let labels: Vec<String> = app.menu_items("pane", &ctx).into_iter().map(|i| i.label).collect();
        assert_eq!(labels, vec!["Abort"]);
    }

    #[tokio::test]
    async fn right_click_menus_show_no_filter_line_until_typed_and_rule_between_groups() {
        // Human feedback batch 5: a right-click menu is for the mouse.
        let (mut app, _) = app();
        let menu: Vec<Value> = (0..12).map(|i| json!({"label": format!("Item {i:02}"), "command": format!("x.i{i}"),
            "group": if i < 9 { Value::Null } else { json!("agent") }})).collect();
        let row = json!({"menu": menu});
        let screen = |app: &mut App| {
            let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(80, 30)).unwrap();
            terminal.draw(|f| app.draw(f)).unwrap();
            let b = terminal.backend().buffer().clone();
            (0..30u16).map(|y| (0..80u16).map(|x| b[(x, y)].symbol().to_string()).collect::<String>()).collect::<Vec<_>>()
        };
        app.row_menu(&row, json!({}), Some(Position { x: 2, y: 2 }));
        let lines = screen(&mut app);
        assert!(!lines.join("\n").contains("type to filter"), "{lines:#?}");
        // One rule, between the pane's items and the agent's; a click under it reaches the right item.
        let y09 = lines.iter().position(|l| l.contains("Item 09")).unwrap();
        assert!(lines[y09 - 1].contains("──") && lines[y09 - 2].contains("Item 08"), "{lines:#?}");
        let x = lines[y09].find("Item 09").unwrap() as u16;
        app.on_mouse(MouseEvent { kind: MouseEventKind::Down(MouseButton::Left), column: x, row: y09 as u16, modifiers: KeyModifiers::NONE });
        assert!(app.message.contains("x.i9"), "the item under the pointer ran: {}", app.message);
        // Clicking the rule runs nothing.
        app.row_menu(&row, json!({}), Some(Position { x: 2, y: 2 }));
        screen(&mut app);
        app.message.clear();
        app.on_mouse(MouseEvent { kind: MouseEventKind::Down(MouseButton::Left), column: x, row: y09 as u16 - 1, modifiers: KeyModifiers::NONE });
        assert!(app.message.is_empty() && app.overlay.is_some(), "{}", app.message);
        // Typing still filters, and then shows what was typed.
        app.on_key(KeyEvent::new(KeyCode::Char('1'), KeyModifiers::NONE));
        assert!(screen(&mut app).join("\n").contains("> 1"));
        // Opened from the keyboard, the filter line shows as before.
        app.overlay = None;
        app.row_menu(&row, json!({}), None);
        assert!(screen(&mut app).join("\n").contains("type to filter"));
        // A select's long option list is no right-click menu: clicked open, it keeps the line.
        app.overlay = None;
        let options: Vec<Value> = (0..12).map(|i| json!({"label": format!("Model {i:02}"), "value": i})).collect();
        app.options_menu(&json!({"command": "x.model", "options": options}), json!({}), Some(Position { x: 2, y: 2 }));
        assert!(screen(&mut app).join("\n").contains("type to filter"));
    }

    #[tokio::test]
    async fn short_menus_ignore_typing_and_the_resource_picker_filters_too() {
        let (mut app, _) = app();
        app.options_menu(&json!({"command": "x.pick", "options": [{"label": "Alpha", "value": "a"}, {"label": "Beta", "value": "b"}]}), json!({}), None);
        app.on_key(KeyEvent::new(KeyCode::Char('b'), KeyModifiers::NONE));
        assert!(matches!(&app.overlay, Some(Overlay::Menu { query, .. }) if query.is_empty()));
        assert_eq!(app.overlay_len(), 2);
        app.overlay = None;
        for i in 1..=12 {
            app.ws.resources.insert(format!("r{i}"), json!({"id": format!("r{i}"), "name": format!("shell {i}"), "state": "live"}));
        }
        app.activate_item(Item::from_entry(&json!({"command": "x.show", "pick": "resource"})), json!({}), None);
        for c in "shell 12".chars() {
            app.on_key(KeyEvent::new(KeyCode::Char(c), KeyModifiers::NONE));
        }
        let keys: Vec<&String> = app.ws.resources.keys().collect();
        assert_eq!(app.pick_matches().iter().map(|&i| keys[i].as_str()).collect::<Vec<_>>(), vec!["r12"]);
        // Ctrl/Alt chords are not typed into the query.
        app.on_key(KeyEvent::new(KeyCode::Char('x'), KeyModifiers::ALT));
        assert!(matches!(&app.overlay, Some(Overlay::Pick { query, .. }) if query == "shell 12"));
    }

    #[tokio::test]
    async fn option_menu_confirmation_keeps_wrapped_subject_at_forty_columns() {
        let (mut app, _) = app();
        let declaration=json!({"options_title":"Send again: “Keep the existing tests.”?", "options_description":"This message may already have been delivered.", "command":"fixture.send", "options":[{"label":"Don't send again","value":"no"},{"label":"Send again anyway (may duplicate)","value":"yes"}]});
        app.activate_item(Item::from_entry(&declaration),json!({}),Some(Position{x:35,y:20}));
        let mut terminal=ratatui::Terminal::new(ratatui::backend::TestBackend::new(40,24)).unwrap();
        terminal.draw(|f|app.draw(f)).unwrap();
        let (rect,list,_) = app.hit.overlay.unwrap();
        let b=terminal.backend().buffer();
        let screen=(rect.y+1..list.y).map(|y|(rect.x+2..rect.right().saturating_sub(2)).map(|x|b[(x,y)].symbol()).collect::<String>().trim().to_string()).collect::<Vec<_>>().join(" ");
        assert!(screen.contains("Send again:"),"confirmation names the operation");
        assert!(screen.contains("existing tests.”?"),"subject wraps rather than vanishing in border clipping");
        assert!(screen.contains("already have been delivered."),"description wraps inside the menu");
        let choices:String=b.content.iter().map(|c|c.symbol()).collect();
        assert!(choices.contains("Don't send again"));
        assert!(choices.contains("Send again anyway (may duplicate)"),"the narrow affirmative label keeps its duplicate warning");
        app.options_menu(&json!({"text":"Choice","description":"Row description only","command":"fixture.pick","options":[{"label":"One","value":1}]}),json!({}),None);
        assert!(matches!(&app.overlay,Some(Overlay::Menu{title:Some(title),description:None,..}) if title=="Choice"));
    }

    #[tokio::test]
    async fn transient_popup_insets_and_dims_without_background_letters() {
        let (mut app, _) = app();
        app.load(&json!({"epoch":"fixture","seq":1,"entries":{
            "layout/main":{"value":{"view":"p"}},
            "view/p":{"value":{"kind":"panel","items":(0..24).map(|_|json!({"type":"text","text":"B".repeat(40)})).collect::<Vec<_>>()}}
        }}));
        app.ws.entries.insert("view/dialog".into(),json!({"kind":"panel","title":"Dialog","items":[{"text":"Choice"}]}));
        app.overlay=Some(Overlay::Popup{view:"dialog".into(),width:80,ctx:json!({})});
        let mut terminal=ratatui::Terminal::new(ratatui::backend::TestBackend::new(40,24)).unwrap();
        terminal.draw(|f|app.draw(f)).unwrap();
        let (rect,_,_)=app.hit.overlay.unwrap();
        assert!(rect.x>=1&&rect.right()<=39,"one column outside each dialog edge");
        let b=terminal.backend().buffer();
        assert!(b[(0,1)].modifier.contains(Modifier::DIM),"outside cells keep their content but dim");
        for y in rect.y..rect.bottom() {for x in rect.x..rect.right() {assert_ne!(b[(x,y)].symbol(),"B","dialog covers every cell, including padding");}}
    }

    #[tokio::test]
    async fn a_dropdown_is_drawn_over_its_popup_and_the_prefix_reaches_recovery_from_it() {
        let (mut app, _) = app();
        app.ws.entries.insert("view/pop".into(), json!({"kind": "panel", "title": "Popup Title", "items": [
            {"type": "select", "text": "Choice", "value": "a", "command": "x.pick", "options": [{"label": "Alpha", "value": "a"}, {"label": "Beta", "value": "b"}]}]}));
        app.overlay = Some(Overlay::Popup { view: "pop".into(), width: 60, ctx: json!({}) });
        let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(80, 24)).unwrap();
        terminal.draw(|f| app.draw(f)).unwrap();
        app.on_key(KeyEvent::new(KeyCode::Enter, KeyModifiers::NONE));
        assert!(matches!(app.overlay, Some(Overlay::Menu { .. })) && app.under.is_some(), "Enter on a select opens its menu over the popup");
        terminal.draw(|f| app.draw(f)).unwrap();
        let screen: String = terminal.backend().buffer().content.iter().map(|c| c.symbol()).collect();
        assert!(screen.contains("Popup Title"), "the popup stays visible under its drop-down");
        assert!(screen.contains("Beta"), "the drop-down is drawn");
        // Anchored under the row, not at the screen origin.
        let Some(Overlay::Menu { at, .. }) = &app.overlay else { unreachable!() };
        assert!(at.x > 0 && at.y > 0);
        // The prefix cancels the drop-down and opens the prefix menu; the popup returns afterwards.
        app.on_key(KeyEvent::new(KeyCode::Char('g'), KeyModifiers::CONTROL));
        assert!(matches!(app.overlay, Some(Overlay::Prefix { .. })));
        app.on_key(KeyEvent::new(KeyCode::Esc, KeyModifiers::NONE));
        app.restore_under();
        assert!(matches!(&app.overlay, Some(Overlay::Popup { view, .. }) if view == "pop"));
    }
}

#[cfg(test)]
/// vqro-lead-secondary's security controls (lead-secondary/native-fixes/security), kept as regression tests.
mod independent_security_sink_controls {
    use super::*;

    #[test]
    fn independent_sink_valid_unicode_notification_clipboard_and_bell() {
        assert_eq!(effect_bytes(&Effect::Notify(b"9;done".to_vec())), b"\x1b]9;done\x07");
        let body = "777;notify;通知;\u{1f980}".as_bytes().to_vec();
        let expected = [b"\x1b]".as_slice(), body.as_slice(), b"\x07"].concat();
        assert_eq!(effect_bytes(&Effect::Notify(body)), expected);
        assert_eq!(effect_bytes(&Effect::Clipboard(b"c".to_vec(), b"aGk=".to_vec())), b"\x1b]52;c;aGk=\x07");
        // Decoded clipboard content can contain NUL; the *wire* data remains safe base64.
        assert_eq!(effect_bytes(&Effect::Clipboard(b"c".to_vec(), b"AA==".to_vec())), b"\x1b]52;c;AA==\x07");
        assert_eq!(effect_bytes(&Effect::Bell), b"\x07");
        // An empty write (it clears the selection) passes as before: vt100 produces one (the secondary's control).
        assert_eq!(effect_bytes(&Effect::Clipboard(b"c".to_vec(), Vec::new())), b"\x1b]52;c;\x07");
        let mut e = Emulator::with_engine(emulator::EngineKind::Vt100, 20, 2, 10);
        e.process(b"\x1b]52;c;\x07");
        let fx = e.take_effects();
        assert_eq!(fx.iter().map(effect_bytes).collect::<Vec<_>>(), vec![b"\x1b]52;c;\x07".to_vec()]);
    }

    #[test]
    fn independent_sink_rejects_all_c0_and_del_in_every_untrusted_field() {
        for byte in (0u8..=0x1f).chain(std::iter::once(0x7f)) {
            let mut body = b"9;x".to_vec(); body.push(byte);
            assert!(effect_bytes(&Effect::Notify(body)).is_empty(), "notify byte={byte:02x}");
            let mut selector = b"c".to_vec(); selector.push(byte);
            assert!(effect_bytes(&Effect::Clipboard(selector, b"eA==".to_vec())).is_empty(), "selector byte={byte:02x}");
            let mut data = b"eA==".to_vec(); data.push(byte);
            assert!(effect_bytes(&Effect::Clipboard(b"c".to_vec(), data)).is_empty(), "clipboard data byte={byte:02x}");
        }
    }

    #[test]
    fn independent_sink_rejects_raw_c1_notification_breakout_bytes() {
        assert!(effect_bytes(&Effect::Notify(b"9;safe\x9c\x9d52;c;?\x9c".to_vec())).is_empty());
    }
    #[test]
    fn independent_sink_rejects_unicode_c1_and_invalid_utf8() {
        assert!(effect_bytes(&Effect::Notify("9;x\u{009c}y".as_bytes().to_vec())).is_empty());
        assert!(effect_bytes(&Effect::Notify(b"9;x\xff".to_vec())).is_empty());
    }

    // Defence in depth for the clipboard fields: a selection name and base64 only.
    #[test]
    fn independent_sink_clipboard_fields_do_not_accept_c1_or_read_payloads() {
        assert!(effect_bytes(&Effect::Clipboard(b"c\x9c\x9d9;x".to_vec(), b"eA==".to_vec())).is_empty());
        assert!(effect_bytes(&Effect::Clipboard(b"c".to_vec(), b"eA==\x9c".to_vec())).is_empty());
        assert!(effect_bytes(&Effect::Clipboard(b"c".to_vec(), b"?".to_vec())).is_empty());
    }
}
