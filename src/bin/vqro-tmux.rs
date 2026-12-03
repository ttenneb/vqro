//! vqro-tmux: the tmux backend as an out-of-process provider (`docs/spec/provider-v0.md`, section 9).
//!
//! Connects to the core at `$VQRO_SOCKET`, registers one provider for one tmux server, and publishes
//! its panes as `terminal` resources. One control client per session (tmux sends output only for panes
//! linked into a client's session); panes are re-listed after structural notifications and every few
//! seconds, because tmux has no event history or pane-exited notification. OSC 7501 status is observed
//! in the output stream, so it is lossy (`status.osc7501 {lossy: true}`): lost while paused, never
//! stored by tmux. Streams start with a labelled repaint (`capture-pane`), never replayed history; a
//! native pause ends the stream with a gap, the pane is resumed, and the viewer reopens.
//!
//! Server: `--tmux-socket PATH` attaches to an existing server (it is never killed); without it, a
//! vqro-owned server at the core's stable state directory is created or reused. It outlives this
//! provider; only explicit `vqro-tmux server stop` stops it. Never the default tmux server.
//! Program titles need one server-wide `pane-title-changed` hook entry (appended, never replacing others): always on a
//! vqro-owned server; on an external `--tmux-socket` server only with `--title-hook`, since that server is the
//! user's own. Without it, terminals there report no program title (never tmux's default, the host name).
//! Exit codes are not reported (tmux removes exited panes); a vanished pane is `gone` with reason
//! `exited`, or `killed` if this provider killed it.

use std::collections::{BTreeMap, HashMap, HashSet};
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use vqro::provider_client::{Config, EffectRequest, Initial, OpenRequest, Outcome, Provider, ProviderError, Request, StreamCommand};
use vqro::tmux::{self, Client, GapReason, Notification, PaneEvent, PaneId};
use serde_json::{json, Map, Value};
use tokio::sync::Notify;

#[path = "vqro-tmux/server.rs"]
mod owned_server;

#[cfg(all(test, unix))]
#[path = "../../tests/support/python.rs"]
mod test_python;
#[cfg(all(test, unix))]
#[path = "../../tests/support/script.rs"]
mod test_script;

/// tmux replaces control characters (tabs too) and, without a UTF-8 locale, non-ASCII bytes in format
/// output, so fields are split on a printable ASCII token that names and titles are unlikely to contain.
const SEP: &str = "|@vqro@|";
/// Pane facts. `name`, `argv` and whether a program set the title come from pane options vqro sets (`@vqro_name`,
/// `@vqro_argv` at spawn; `@vqro_titled` by the `pane-title-changed` hook), never from tmux's own defaults: its
/// automatic window name and its default pane title (the host name) are not what the spawn asked or the program set.
const PANE_FORMAT: &str = "#{pane_id}|@vqro@|#{session_name}|@vqro@|#{window_id}|@vqro@|#{window_name}|@vqro@|#{pane_title}|@vqro@|#{pane_current_path}|@vqro@|#{pane_current_command}|@vqro@|#{pane_pid}|@vqro@|#{@vqro_bootstrap}|@vqro@|#{@vqro_name}|@vqro@|#{@vqro_titled}|@vqro@|#{@vqro_argv}";
/// Marks a pane whose program set its title (OSC 0/2); appended server-wide (once) when the provider attaches.
const TITLED_HOOK: &str = "set-option -p @vqro_titled 1";
const RECONCILE_EVERY: Duration = Duration::from_secs(3);
/// Clears and homes the viewer's screen before a repaint (a screen snapshot, not replay).
const REPAINT_PREFIX: &[u8] = b"\x1b[H\x1b[2J";

struct Args {
    tmux: PathBuf,
    socket: Option<PathBuf>,
    session: Option<String>,
    name: Option<String>,
    /// Add vqro's title hook to an external --tmux-socket server (always added on a vqro-owned server).
    title_hook: bool,
}

fn args() -> Result<Args, String> {
    let mut a = Args { tmux: "tmux".into(), socket: None, session: None, name: None, title_hook: false };
    let mut it = std::env::args().skip(1);
    while let Some(flag) = it.next() {
        let mut value = || it.next().ok_or_else(|| format!("{flag} needs a value"));
        match flag.as_str() {
            "--tmux" => a.tmux = value()?.into(),
            "--tmux-socket" => a.socket = Some(value()?.into()),
            "--session" => a.session = Some(value()?),
            "--name" => a.name = Some(value()?),
            "--title-hook" => a.title_hook = true,
            "-h" | "--help" => {
                println!("vqro-tmux [--tmux-socket PATH [--title-hook]] [--session NAME] [--tmux BIN] [--name NAME]\n--title-hook: on an external server, add vqro's pane-title-changed hook entry so program titles are reported.\nConnects to $VQRO_SOCKET.\nvqro-tmux server status|stop [--state-dir PATH] [--tmux BIN]\nStop reads an explicit terminal-count confirmation; it never stops configured external servers.");
                std::process::exit(0);
            }
            other => return Err(format!("unknown argument {other}")),
        }
    }
    Ok(a)
}

/// A tmux CLI call against our server (not through a control client): sessions and setup.
/// `-N`: never starts a server.
fn tmux_cli(bin: &PathBuf, socket: &PathBuf, args: &[&str]) -> Result<String, String> {
    tmux_run(bin, socket, &["-N"], args)
}

fn tmux_run(bin: &PathBuf, socket: &PathBuf, flags: &[&str], args: &[&str]) -> Result<String, String> {
    let mut cmd = vqro::program::background_command(bin).into_std();
    cmd.env_clear().env("PATH", std::env::var_os("PATH").unwrap_or_else(|| "/usr/bin:/bin".into()));
    for k in ["HOME", "TERM", "LANG"] {
        if let Some(v) = std::env::var_os(k) {
            cmd.env(k, v);
        }
    }
    let out = cmd.args(flags).arg("-S").arg(socket).args(["-f", "/dev/null"]).args(args).output().map_err(|e| e.to_string())?;
    if !out.status.success() {
        return Err(String::from_utf8_lossy(&out.stderr).trim().to_string());
    }
    Ok(String::from_utf8_lossy(&out.stdout).into_owned())
}

struct PaneInfo {
    session: String,
    window: String,
    facts: Value,
    status: Value,
    watcher: Option<tokio::task::JoinHandle<()>>,
}

#[derive(Clone)]
struct SessionClient {
    id: u64,
    client: Client,
}

#[derive(Default)]
struct State {
    stopping: bool,
    next_client_id: u64,
    clients: BTreeMap<String, SessionClient>,
    /// Native Exit precedes actor completion. Keep shutdown ownership until Disconnected.
    closing_clients: BTreeMap<String, SessionClient>,
    panes: BTreeMap<String, PaneInfo>,
    killed: HashSet<String>,
    argv: HashMap<String, Vec<String>>,
    /// Open stream count per pane, for closing them when the pane goes.
    streams: HashMap<String, Vec<Arc<Notify>>>,
    resuming: HashSet<String>,
}

impl State {
    /// Publication repeats admission under the shutdown/membership lock. A connector which
    /// lost admission keeps ownership and must close/reap its new client before returning.
    fn publish_client(&mut self, session: &str, client: &Client) -> Option<u64> {
        if self.stopping || self.clients.contains_key(session) || self.closing_clients.contains_key(session) {
            return None;
        }
        self.next_client_id = self.next_client_id.checked_add(1)?;
        let id = self.next_client_id;
        self.clients.insert(session.to_string(), SessionClient { id, client: client.clone() });
        Some(id)
    }

    /// Returns true only when this actor has reaped its child and joined its reader.
    /// An old watcher must never remove another attachment of the same native session.
    fn client_lifecycle(&mut self, session: &str, id: u64, note: &Notification) -> bool {
        match note {
            Notification::Exit(_) => {
                if self.clients.get(session).is_some_and(|entry| entry.id == id) {
                    let client = self.clients.remove(session).unwrap();
                    self.closing_clients.insert(session.to_string(), client);
                }
                false
            }
            Notification::Disconnected { .. } => {
                if self.clients.get(session).is_some_and(|entry| entry.id == id) { self.clients.remove(session); }
                if self.closing_clients.get(session).is_some_and(|entry| entry.id == id) { self.closing_clients.remove(session); }
                true
            }
            _ => false,
        }
    }

    fn begin_shutdown(&mut self) -> Vec<Client> {
        self.stopping = true;
        self.clients.values().chain(self.closing_clients.values()).map(|entry| entry.client.clone()).collect()
    }
}

struct App {
    provider: Provider,
    bin: PathBuf,
    socket: PathBuf,
    spawn_session: String,
    /// The shell an empty argv runs (and is reported as running).
    default_shell: String,
    state: Mutex<State>,
    /// Background and spawn effects both reconcile; serialize the whole attach/query/publication pass.
    reconciling: tokio::sync::Mutex<()>,
    reconcile: Notify,
    /// The tmux server this registration describes (its identity at registration).
    instance: String,
    /// Set when that server is gone or replaced: this registration ends, a new one follows.
    lost: Notify,
    lost_flag: std::sync::atomic::AtomicBool,
}

/// Apply one OSC 7501 report (Program Status Protocol rev 0.4: `key=value` pairs joined by `:`,
/// `msg`/`title` base64) to a pane's status: `{state, app?, kind?, progress?, msg?, title?, records?}`
/// for the root record, child records under `records` by id. Each report replaces its record;
/// `state=clear` removes the record and those beneath it. Returns false if the report is discarded.
fn apply_status(status: &mut Value, payload: &[u8]) -> bool {
    use base64::Engine;
    if payload.len() > 4096 {
        return false;
    }
    let Ok(text) = std::str::from_utf8(payload) else { return false };
    let mut record = Map::new();
    for pair in text.split(':') {
        let Some((k, v)) = pair.split_once('=') else { continue };
        let (k, v) = (k.trim(), v.trim());
        if k.is_empty() || k.len() > 16 || !k.bytes().all(|b| b.is_ascii_lowercase())
            || !v.bytes().all(|b| b.is_ascii_alphanumeric() || b"_.,+/=-".contains(&b))
        {
            continue; // malformed pair: skipped, the rest still counts
        }
        let value = match k {
            "msg" | "title" => {
                let engine = base64::engine::GeneralPurpose::new(&base64::alphabet::STANDARD,
                    base64::engine::GeneralPurposeConfig::new().with_decode_padding_mode(base64::engine::DecodePaddingMode::Indifferent));
                let Ok(bytes) = engine.decode(v) else { return false };
                let Ok(s) = String::from_utf8(bytes) else { return false };
                if s.chars().any(char::is_control) {
                    return false;
                }
                json!(s)
            }
            "progress" => match v.parse::<u8>() {
                Ok(p) if p <= 100 => json!(p),
                _ => continue,
            },
            _ => json!(v),
        };
        record.insert(k.to_string(), value); // last value wins
    }
    let Some(state) = record.get("state").and_then(Value::as_str).map(String::from) else { return false };
    if !matches!(state.as_str(), "idle" | "working" | "done" | "blocked" | "error" | "clear") {
        return false;
    }
    let id = record.remove("id").and_then(|v| v.as_str().map(String::from));
    if id.as_deref().is_some_and(|id| id.len() > 128 || id.split('/').any(|s| s.is_empty() || s.len() > 32)) {
        return false;
    }
    let mut records = status.get("records").cloned().unwrap_or_else(|| json!({}));
    match (id, state == "clear") {
        (None, true) => *status = Value::Null,
        (None, false) => {
            let mut root = Value::Object(record);
            if records.as_object().is_some_and(|r| !r.is_empty()) {
                root["records"] = records;
            }
            *status = root;
        }
        (Some(id), clear) => {
            let map = records.as_object_mut().unwrap();
            if clear {
                map.retain(|k, _| k != &id && !k.starts_with(&format!("{id}/")));
            } else {
                map.insert(id, Value::Object(record));
            }
            if !status.is_object() {
                *status = json!({});
            }
            if map.is_empty() {
                status.as_object_mut().unwrap().remove("records");
            } else {
                status["records"] = records;
            }
        }
    }
    true
}

fn unknown(e: tmux::Error) -> ProviderError {
    ProviderError::new("backend", format!("outcome unknown: {e}"))
}

impl App {
    fn backend_lost(&self, why: &str) {
        if !self.lost_flag.swap(true, std::sync::atomic::Ordering::Relaxed) {
            eprintln!("vqro-tmux: {why}; ending this registration");
            self.lost.notify_one();
        }
    }

    fn any_client(&self) -> Option<Client> {
        self.state.lock().unwrap().clients.values().next().map(|entry| entry.client.clone())
    }

    fn client_for(&self, pane: &str) -> Option<(Client, String)> {
        let st = self.state.lock().unwrap();
        let info = st.panes.get(pane)?;
        Some((st.clients.get(&info.session)?.client.clone(), info.window.clone()))
    }

    /// Connect a control client for every session we don't have yet.
    async fn attach_sessions(self: &Arc<Self>) -> Result<(), String> {
        let list = tmux_cli(&self.bin, &self.socket, &["list-sessions", "-F", "#{session_name}"])?;
        for session in list.lines().filter(|s| !s.is_empty()) {
            {
                let st = self.state.lock().unwrap();
                if st.stopping { return Err("provider stopping".into()); }
                if st.clients.contains_key(session) || st.closing_clients.contains_key(session) { continue; }
            }
            let mut config = tmux::Config::new(self.socket.clone(), session);
            config.binary = self.bin.clone();
            let client = Client::connect(config).await.map_err(|e| e.to_string())?;
            if client.instance() != self.instance {
                // Another server behind the same socket: pane ids may be reused, so these are not our
                // resources. End this registration; the next one gets the new instance (and new ids).
                client.close().await;
                self.backend_lost("the tmux server was replaced (new instance)");
                return Err("tmux server replaced".into());
            }
            let mut notes = client.notifications();
            let published = self.state.lock().unwrap().publish_client(session, &client);
            let Some(id) = published else {
                client.close().await;
                continue;
            };
            let app = self.clone();
            let name = session.to_string();
            tokio::spawn(async move {
                loop {
                    match notes.recv().await {
                        Ok(note @ (Notification::Disconnected { .. } | Notification::Exit(_))) => {
                            let done = app.state.lock().unwrap().client_lifecycle(&name, id, &note);
                            app.reconcile.notify_one();
                            if done { return; }
                        }
                        Ok(Notification::Subscription { .. }) | Ok(Notification::Pause(_)) | Ok(Notification::Continue(_)) => {}
                        // Structural (layout, windows, sessions, renames, unknown): re-list.
                        Ok(_) | Err(tokio::sync::broadcast::error::RecvError::Lagged(_)) => app.reconcile.notify_one(),
                        Err(_) => return,
                    }
                }
            });
        }
        Ok(())
    }

    /// List panes and publish the differences. The first call is the full sync.
    async fn reconcile(self: &Arc<Self>, first: bool) -> Result<(), String> {
        let _serial = self.reconciling.lock().await;
        if self.state.lock().unwrap().stopping { return Err("provider stopping".into()); }
        if let Err(e) = self.attach_sessions().await {
            eprintln!("vqro-tmux: sessions: {e}");
        }
        let Some(client) = self.any_client() else {
            // No control client and none could attach: the server is gone (or has no session).
            self.backend_lost("the tmux server is unreachable");
            return Err("no tmux session to attach to".into());
        };
        let lines = client.command(&["list-panes", "-a", "-F", PANE_FORMAT]).await.map_err(|e| e.to_string())?;
        let mut seen: BTreeMap<String, (String, String, Value)> = BTreeMap::new();
        for line in lines {
            let line = String::from_utf8_lossy(&line).into_owned();
            let f: Vec<&str> = line.splitn(12, SEP).collect();
            if f.len() < 12 || f[8] == "1" || seen.contains_key(f[0]) {
                continue;
            }
            let recorded: Option<Vec<String>> = serde_json::from_str(f[11]).ok();
            let argv = recorded.or_else(|| self.state.lock().unwrap().argv.get(f[0]).cloned());
            let facts = json!({
                "ref": f[0], "incarnation": "", "kind": "terminal", "state": "live",
                "name": if f[9].is_empty() { Value::Null } else { json!(f[9]) },
                "title": if f[10] == "1" && !f[4].is_empty() { json!(f[4]) } else { Value::Null },
                "cwd": if f[5].is_empty() { Value::Null } else { json!(f[5]) },
                "argv": argv,
                "data": {"session": f[1], "window": f[2], "command": f[6], "pid": f[7].parse::<u64>().ok()},
            });
            seen.insert(f[0].to_string(), (f[1].to_string(), f[2].to_string(), facts));
        }
        let mut upserts = Vec::new();
        let mut gone = Vec::new();
        let mut start = Vec::new();
        {
            let mut st = self.state.lock().unwrap();
            let known: Vec<String> = st.panes.keys().cloned().collect();
            for pane in known {
                if !seen.contains_key(&pane) {
                    let info = st.panes.remove(&pane).unwrap();
                    if let Some(w) = info.watcher {
                        w.abort();
                    }
                    let why = if st.killed.remove(&pane) { "killed" } else { "exited" };
                    for s in st.streams.remove(&pane).unwrap_or_default() {
                        s.notify_one();
                    }
                    st.argv.remove(&pane);
                    gone.push((pane, why));
                }
            }
            for (pane, (session, window, mut facts)) in seen {
                match st.panes.get_mut(&pane) {
                    Some(info) => {
                        // Its status watcher ended with a dropped control client: watch again.
                        if info.watcher.as_ref().is_none_or(|w| w.is_finished()) {
                            start.push(pane.clone());
                        }
                        facts["status"] = info.status.clone();
                        info.session = session;
                        info.window = window;
                        if info.facts != facts {
                            info.facts = facts.clone();
                            upserts.push(facts);
                        }
                    }
                    None => {
                        facts["status"] = Value::Null;
                        st.panes.insert(pane.clone(), PaneInfo { session, window, facts: facts.clone(), status: Value::Null, watcher: None });
                        start.push(pane);
                        upserts.push(facts);
                    }
                }
            }
        }
        for pane in start {
            self.watch_status(&pane);
        }
        if first {
            let all: Vec<Value> = self.state.lock().unwrap().panes.values().map(|p| p.facts.clone()).collect();
            self.provider.full_sync(all).await.map_err(|e| e.to_string())?;
        } else {
            for f in upserts {
                self.provider.upsert(f).await.map_err(|e| e.to_string())?;
            }
        }
        for (pane, why) in gone {
            self.provider.gone(&pane, "", json!({"reason": why})).await.map_err(|e| e.to_string())?;
        }
        Ok(())
    }

    /// Observe OSC 7501 status for one pane, and resume it after a native pause.
    fn watch_status(self: &Arc<Self>, pane: &str) {
        let Some((client, _)) = self.client_for(pane) else { return };
        let Ok(id) = PaneId::parse(pane) else { return };
        let Ok(mut stream) = client.watch(id.clone()) else { return };
        let app = self.clone();
        let name = pane.to_string();
        let task = tokio::spawn(async move {
            loop {
                match stream.recv().await {
                    PaneEvent::Osc7501(payload) => {
                        let facts = {
                            let mut st = app.state.lock().unwrap();
                            let Some(info) = st.panes.get_mut(&name) else { return };
                            if !apply_status(&mut info.status, &payload) {
                                continue;
                            }
                            info.facts["status"] = info.status.clone();
                            info.facts.clone()
                        };
                        let _ = app.provider.upsert(facts).await;
                    }
                    PaneEvent::Gap(GapReason::Paused) => app.resume(&client, &id),
                    PaneEvent::Closed => return,
                    _ => {}
                }
            }
        });
        if let Some(info) = self.state.lock().unwrap().panes.get_mut(pane) {
            info.watcher = Some(task);
        } else {
            task.abort();
        }
    }

    /// Resume a natively paused pane once (capture, repaint to watchers, continue).
    fn resume(self: &Arc<Self>, client: &Client, pane: &PaneId) {
        if !self.state.lock().unwrap().resuming.insert(pane.to_string()) {
            return;
        }
        let (app, client, pane) = (self.clone(), client.clone(), pane.clone());
        tokio::spawn(async move {
            if let Err(e) = client.resume(&pane).await {
                eprintln!("vqro-tmux: resume {pane}: {e}");
            }
            app.state.lock().unwrap().resuming.remove(pane.as_str());
        });
    }

    async fn effect(self: Arc<Self>, e: EffectRequest) {
        let result = match e.op.as_str() {
            "terminal.spawn" => self.spawn(&e.args).await,
            "terminal.kill" => self.kill(e.r#ref.as_deref(), &e.incarnation).await,
            "resource.forget" => self.forget(e.r#ref.as_deref(), &e.incarnation).await,
            other => Err(ProviderError::new("unsupported", format!("op {other} is not served"))),
        };
        e.respond(result);
    }

    /// A viewer sizes the containing native window, then its pane within tmux's layout constraints.
    /// resize-window makes this window manually sized; other native clients may still resize it.
    async fn resize_view(client: &Client, pane: &PaneId, window: &str, cols: u16, rows: u16) -> Result<(), tmux::Error> {
        client.command(&["resize-window", "-t", window, "-x", &cols.to_string(), "-y", &rows.to_string()]).await?;
        client.resize_pane(pane, cols, rows).await
    }

    async fn spawn(self: &Arc<Self>, args: &Value) -> Result<Outcome, ProviderError> {
        let dimension = |key: &str, fallback: u16| -> Result<u16, ProviderError> {
            match args.get(key) {
                None | Some(Value::Null) => Ok(fallback),
                Some(value) => value.as_u64().and_then(|n| u16::try_from(n).ok()).filter(|n| (1..=9999).contains(n))
                    .ok_or_else(|| ProviderError::new("invalid", format!("{key} must be 1..9999"))),
            }
        };
        let (cols, rows) = (dimension("cols", 80)?, dimension("rows", 24)?);
        let argv: Vec<String> = match &args["argv"] {
            Value::Null => vec![],
            Value::Array(a) if a.iter().all(Value::is_string) => a.iter().map(|v| v.as_str().unwrap().to_string()).collect(),
            _ => return Err(ProviderError::new("invalid", "argv must be strings")),
        };
        let client = self.state.lock().unwrap().clients.get(&self.spawn_session).map(|entry| entry.client.clone()).ok_or_else(|| ProviderError::new("backend", "spawn session is gone"))?;
        let target = format!("{}:", self.spawn_session);
        let mut cmd: Vec<String> = ["new-window", "-d", "-P", "-F", "#{pane_id}:#{window_id}", "-t", &target].iter().map(|s| s.to_string()).collect();
        if let Some(name) = args["name"].as_str() {
            cmd.extend(["-n".into(), name.into()]);
        }
        if let Some(cwd) = args["cwd"].as_str() {
            cmd.extend(["-c".into(), cwd.into()]);
        }
        if let Some(env) = args["env"].as_object() {
            for (k, v) in env {
                let v = v.as_str().ok_or_else(|| ProviderError::new("invalid", "env values must be strings"))?;
                if k.is_empty() || k.contains('=') {
                    return Err(ProviderError::new("invalid", "bad env name"));
                }
                cmd.extend(["-e".into(), format!("{k}={v}")]);
            }
        }
        // An empty argv means the host's default shell (provider-v0 terminal.spawn: $SHELL on Unix). Run it
        // explicitly rather than tmux's default-shell, which follows the server's environment, and report it.
        let argv = if argv.is_empty() { vec![self.default_shell.clone()] } else { argv };
        cmd.push("--".into());
        cmd.extend(argv.iter().cloned());
        let refs: Vec<&str> = cmd.iter().map(String::as_str).collect();
        let pane = match client.command(&refs).await {
            Ok(lines) => String::from_utf8_lossy(lines.first().map(Vec::as_slice).unwrap_or_default()).trim().to_string(),
            Err(tmux::Error::Rejected(lines)) => {
                let message = lines.iter().map(|l| String::from_utf8_lossy(l)).collect::<Vec<_>>().join("; ");
                return Ok(Outcome::Rejected { kind: "backend".into(), message });
            }
            Err(tmux::Error::Invalid(m)) => return Err(ProviderError::new("invalid", m)),
            Err(e) => return Err(unknown(e)),
        };
        let (pane, window) = pane.split_once(':').ok_or_else(|| ProviderError::new("backend", format!("outcome unknown: tmux returned {pane:?}")))?;
        let id = PaneId::parse(pane).map_err(|_| ProviderError::new("backend", format!("outcome unknown: tmux returned {pane:?}")))?;
        if let Err(error) = Self::resize_view(&client, &id, window, cols, rows).await {
            return Err(ProviderError::new("backend", format!("pane {pane} spawned, but sizing outcome is unknown: {error}; do not replay spawn")));
        }
        let pane = pane.to_string();
        // What the spawn asked, kept on the pane itself so a restarted provider still reports it.
        let recorded = serde_json::to_string(&argv).unwrap_or_default();
        let mut options = vec![("@vqro_argv", recorded.as_str())];
        if let Some(name) = args["name"].as_str() {
            options.push(("@vqro_name", name));
        }
        for (option, value) in options {
            if let Err(error) = client.command(&["set-option", "-p", "-t", &pane, option, value]).await {
                eprintln!("vqro-tmux: recording {option} on {pane}: {error}");
            }
        }
        self.state.lock().unwrap().argv.insert(pane.clone(), argv.clone());
        // Publish it now, so the core can map the reply's facts.
        if let Err(e) = self.reconcile(false).await {
            eprintln!("vqro-tmux: reconcile after spawn: {e}");
        }
        let facts = self.state.lock().unwrap().panes.get(&pane).map(|p| p.facts.clone());
        match facts {
            Some(f) => Ok(Outcome::Observed(Some(json!({"facts": f})))),
            // Spawned, but already gone (a program that exits at once).
            None => Ok(Outcome::Observed(Some(json!({"facts": {"ref": pane, "incarnation": "", "kind": "terminal", "state": "finished",
                "argv": argv, "exit": {"reason": "exited"}}})))),
        }
    }

    /// tmux deletes exited panes itself (they become `gone`), so nothing backend-side is retained.
    /// Forget only clears a finished record the core still holds (e.g. kill facts that arrived after
    /// the pane's `gone`). A pane tmux still lists is live: refuse.
    async fn forget(self: &Arc<Self>, pane: Option<&str>, incarnation: &str) -> Result<Outcome, ProviderError> {
        let pane = pane.ok_or_else(|| ProviderError::new("invalid", "forget needs ref"))?;
        if incarnation.is_empty() && self.state.lock().unwrap().panes.contains_key(pane) {
            return Ok(Outcome::Rejected { kind: "invalid".into(), message: format!("pane {pane} is live; kill it first") });
        }
        self.provider.gone(pane, incarnation, json!({"reason": "forgotten"})).await.map_err(|e| ProviderError::new("unavailable", e.to_string()))?;
        Ok(Outcome::Observed(None))
    }

    async fn kill(self: &Arc<Self>, pane: Option<&str>, incarnation: &str) -> Result<Outcome, ProviderError> {
        let pane = pane.ok_or_else(|| ProviderError::new("invalid", "kill needs ref"))?;
        let Some((client, _)) = self.client_for(pane).filter(|_| incarnation.is_empty()) else {
            return Err(ProviderError::new("not_found", format!("no pane {pane}")));
        };
        let id = PaneId::parse(pane).map_err(|_| ProviderError::new("invalid", "bad pane id"))?;
        self.state.lock().unwrap().killed.insert(pane.to_string());
        match client.kill(&id).await {
            Ok(()) => {
                self.reconcile.notify_one();
                let mut facts = self.state.lock().unwrap().panes.get(pane).map(|p| p.facts.clone()).unwrap_or(json!({"ref": pane, "kind": "terminal"}));
                facts["state"] = json!("finished");
                facts["exit"] = json!({"reason": "killed"});
                Ok(Outcome::Observed(Some(json!({"facts": facts}))))
            }
            Err(tmux::Error::Rejected(lines)) => {
                self.state.lock().unwrap().killed.remove(pane);
                Ok(Outcome::Rejected { kind: "backend".into(), message: lines.iter().map(|l| String::from_utf8_lossy(l)).collect::<Vec<_>>().join("; ") })
            }
            Err(e) => Err(unknown(e)),
        }
    }

    async fn open(self: Arc<Self>, open: OpenRequest) {
        let pane = open.stream.r#ref.clone();
        let found = if open.stream.incarnation.is_empty() { self.client_for(&pane) } else { None };
        let Some((client, window)) = found else {
            open.respond(Err(ProviderError::new("not_found", format!("no pane {pane}"))));
            return;
        };
        let id = PaneId::parse(&pane).expect("known panes have valid ids");
        if let Err(error) = Self::resize_view(&client, &id, &window, open.cols, open.rows).await {
            open.respond(Err(unknown(error)));
            return;
        }
        let mut events = match client.watch(id.clone()) {
            Ok(e) => e,
            Err(e) => {
                open.respond(Err(ProviderError::new("backend", e.to_string())));
                return;
            }
        };
        let gone = Arc::new(Notify::new());
        self.state.lock().unwrap().streams.entry(pane.clone()).or_default().push(gone.clone());
        let Some(mut stream) = open.respond(Ok(Initial::Repaint)) else { return };
        // The capture lands in this subscription in output order; data before it is in the screen.
        let mut repaint = Some({
            let (client, id) = (client.clone(), id.clone());
            tokio::spawn(async move { client.repaint(&id).await })
        });
        let mut started = false;
        // Input is written by its own task, in order, so a long paste (many send-keys commands) never
        // stops this loop from draining the pane's output: if it did, the output subscription would
        // lag and the stream would end with a gap in the middle of the paste. The channel is small and
        // the loop stops taking input while it is full, so the core's bounded input queue still applies.
        let (input_tx, mut input_rx) = tokio::sync::mpsc::channel::<Vec<u8>>(4);
        let (fail_tx, mut fail_rx) = tokio::sync::mpsc::unbounded_channel::<(bool, String)>();
        let writer = {
            let (client, id) = (client.clone(), id.clone());
            tokio::spawn(async move {
                while let Some(bytes) = input_rx.recv().await {
                    for chunk in bytes.chunks(16 * 1024) {
                        match client.input(&id, chunk).await {
                            Ok(()) => {}
                            Err(tmux::Error::Rejected(lines)) => {
                                let msg = lines.iter().map(|l| String::from_utf8_lossy(l)).collect::<Vec<_>>().join("; ");
                                let _ = fail_tx.send((false, msg));
                                break;
                            }
                            Err(e) => {
                                // Maybe delivered: never claim rejected, never resend.
                                let _ = fail_tx.send((true, format!("input outcome unknown: {e}")));
                                return;
                            }
                        }
                    }
                }
            })
        };
        let mut held: Option<Vec<u8>> = None;
        // Whether input for this stream can still come: false once the core closed it or the pane is gone.
        let mut input_open = true;
        loop {
            tokio::select! {
                permit = input_tx.reserve(), if held.is_some() => match permit {
                    Ok(permit) => permit.send(held.take().unwrap()),
                    Err(_) => break,
                },
                failure = fail_rx.recv() => match failure {
                    Some((false, msg)) => { let _ = stream.error(&ProviderError::new("backend", msg)).await; }
                    Some((true, msg)) => {
                        let _ = stream.close(json!({"reason": "closed", "message": msg})).await;
                        break;
                    }
                    None => {}
                },
                ev = events.recv() => match ev {
                    PaneEvent::Repaint { screen } if !started => {
                        started = true;
                        let mut bytes = REPAINT_PREFIX.to_vec();
                        bytes.extend_from_slice(&screen);
                        if stream.send(&bytes).await.is_err() { break; }
                    }
                    PaneEvent::Data { bytes, .. } if started => {
                        if stream.send(&bytes).await.is_err() { break; }
                    }
                    PaneEvent::Gap(GapReason::Paused | GapReason::RecoveryRequested) => {
                        let _ = stream.gap("paused").await;
                        self.resume(&client, &id);
                        break;
                    }
                    PaneEvent::Gap(GapReason::SubscriberLagged(_)) => {
                        let _ = stream.gap("viewer_slow").await;
                        break;
                    }
                    PaneEvent::Closed => {
                        // The feed ended: our kill, or the session's control client went away
                        // (e.g. a command timed out under load). A pane exit arrives via `gone`.
                        if self.state.lock().unwrap().killed.contains(&pane) {
                            let _ = stream.close(json!({"reason": "killed"})).await;
                        } else {
                            let _ = stream.gap("backend_dropped").await;
                        }
                        break;
                    }
                    _ => {}
                },
                cmd = stream.next(), if held.is_none() => match cmd {
                    Some(StreamCommand::Input(bytes)) => {
                        match input_tx.try_send(bytes) {
                            Ok(()) => {}
                            Err(tokio::sync::mpsc::error::TrySendError::Full(bytes)) => held = Some(bytes),
                            Err(tokio::sync::mpsc::error::TrySendError::Closed(_)) => break,
                        }
                    }
                    Some(StreamCommand::Resize(cols, rows)) => {
                        if let Err(e) = Self::resize_view(&client, &id, &window, cols, rows).await {
                            let _ = stream.error(&ProviderError::new("backend", e.to_string())).await;
                        }
                    }
                    Some(StreamCommand::Close) => {
                        let _ = stream.close(json!({"reason": "closed"})).await;
                        input_open = false;
                        break;
                    }
                    None => { input_open = false; break; }
                },
                _ = gone.notified() => {
                    let why = if self.state.lock().unwrap().killed.contains(&pane) { "killed" } else { "exited" };
                    let _ = stream.close(json!({"reason": why})).await;
                    input_open = false;
                    break;
                }
            }
            if stream.is_closed() {
                break;
            }
            if repaint.as_ref().is_some_and(|r| r.is_finished()) {
                // A successful capture's Repaint event is already queued for us; only a failed
                // capture (pane gone, tmux error) means the promised repaint can't come.
                let failed = match repaint.take().unwrap().await {
                    Ok(Ok(())) => None,
                    Ok(Err(e)) => Some(e.to_string()),
                    Err(e) => Some(e.to_string()),
                };
                if let (Some(e), false) = (failed, started) {
                    let _ = stream.close(json!({"reason": "closed", "message": format!("repaint failed: {e}")})).await;
                    break;
                }
            }
        }
        // Output ended here (a gap, or the stream closed for output) but the core may already have sent
        // input for this stream: a gap ends output, not input. Deliver that input, in order, until the
        // core closes the stream (bounded, in case it never does).
        if input_open {
            let drain = async {
                if let Some(bytes) = held.take() {
                    if input_tx.send(bytes).await.is_err() {
                        return;
                    }
                }
                while let Some(cmd) = stream.next().await {
                    match cmd {
                        StreamCommand::Input(bytes) => {
                            if input_tx.send(bytes).await.is_err() {
                                return;
                            }
                        }
                        StreamCommand::Close => return,
                        StreamCommand::Resize(..) => {}
                    }
                }
            };
            let _ = tokio::time::timeout(Duration::from_secs(30), drain).await;
        }
        // Input already handed to the writer finishes in order; nothing is resent.
        drop(input_tx);
        let _ = writer.await;
        if let Some(list) = self.state.lock().unwrap().streams.get_mut(&pane) {
            list.retain(|n| !Arc::ptr_eq(n, &gone));
        }
    }
}

fn capabilities() -> Map<String, Value> {
    json!({
        "terminal.spawn": {"env": true, "cwd": true, "name": true},
        "terminal.input": {"stream": true, "effect": false},
        "terminal.output": {"raw": true, "history": false, "repaint": "screen", "lossy_when_paused": true},
        "terminal.resize": {"owner": "latest_viewer", "scope": "window", "pane": "native_layout_constraints"},
        "terminal.kill": {},
        "resource.forget": {},
        "terminal.exit": {"exit_code": false},
        "status.osc7501": {"stored": false, "lossy": true},
        "layout.native": {},
        "identity": {"refs_survive_backend_restart": false},
    })
    .as_object()
    .unwrap()
    .clone()
}

/// EOF requests ordered cleanup; process::exit here would abandon the control children.
fn watch_lifetime() -> tokio::sync::watch::Receiver<bool> {
    let (stop, stopping) = tokio::sync::watch::channel(false);
    if std::env::var("VQRO_EXTENSION_LIFETIME").as_deref() == Ok("stdin") {
        std::thread::spawn(move || {
            use std::io::Read;
            let mut buf = [0u8; 4096];
            let mut stdin = std::io::stdin();
            while matches!(stdin.read(&mut buf), Ok(n) if n > 0) {}
            let _ = stop.send(true);
        });
    }
    stopping
}

async fn lifetime_ended(stopping: &mut tokio::sync::watch::Receiver<bool>) {
    if stopping.wait_for(|stop| *stop).await.is_err() {
        // Unmanaged providers have no lifetime pipe (and no sender).
        std::future::pending::<()>().await;
    }
}

async fn finish_lifetime(running: impl std::future::Future<Output = Result<(), String>>) -> Result<(), String> {
    tokio::time::timeout(Duration::from_secs(1), running).await
        .unwrap_or_else(|_| Err("lifetime cleanup timed out; control-client exit unconfirmed".into()))
}

fn default_name(instance: &str) -> String {
    // Native server-lifetime nonce: portable and independent of display hostname.
    format!("tmux@{}", instance.rsplit(':').next().unwrap_or(instance))
}

#[cfg(test)]
mod platform_tests {
    use super::*;
    #[test]
    fn distinct_server_nonces_have_distinct_default_names() {
        assert_ne!(default_name("1:100:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"), default_name("1:100:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"));
    }
}

fn main() {
    // tmux has no native Windows build (only WSL, Cygwin or MSYS2). Say so and stop; never reach into WSL or emulate
    // (D14). vqro running inside WSL is a Linux build and takes the normal path.
    if cfg!(windows) {
        eprintln!("vqro-tmux: tmux is not available on native Windows; run vqro inside WSL to use the tmux backend");
        std::process::exit(1);
    }
    let argv: Vec<String> = std::env::args().collect();
    let server_command = argv.get(1).map(String::as_str) == Some("server");
    // The status helper is polled: it needs no multi-thread worker pool. Keep the provider's
    // existing multi-thread runtime so blocking native CLI inventory does not stall streams.
    let mut builder = if server_command { tokio::runtime::Builder::new_current_thread() }
        else { tokio::runtime::Builder::new_multi_thread() };
    let runtime = builder.enable_all().build().expect("tmux runtime");
    let result = if server_command {
        runtime.block_on(owned_server::command(&argv[2..]))
    } else {
        let mut stopping = watch_lifetime();
        runtime.block_on(async {
            let running = run(stopping.clone());
            tokio::pin!(running);
            tokio::select! {
                biased;
                _ = lifetime_ended(&mut stopping) => {
                    // Leave room inside the supervisor's 1.5 s grace. This is cleanup of our
                    // control clients only, never a stop of the backend server or its terminals.
                    finish_lifetime(&mut running).await
                }
                result = &mut running => result,
            }
        })
    };
    let code = match result {
        Ok(()) => 0,
        Err(e) => {
            eprintln!("vqro-tmux: {e}");
            1
        }
    };
    std::process::exit(code);
}

async fn run(mut stopping: tokio::sync::watch::Receiver<bool>) -> Result<(), String> {
    if *stopping.borrow() { return Ok(()); }
    let a = args()?;
    let endpoint = std::env::var("VQRO_SOCKET").map_err(|_| "VQRO_SOCKET is not set")?;
    let socket = match a.socket.clone() {
        Some(s) => s,
        None => {
            let socket = owned_server::socket(None, false).await?;
            owned_server::ensure(&a.tmux, &socket)?;
            socket
        }
    };
    // One core registration per tmux server instance. When a configured server goes away or is
    // replaced, the registration ends (the core marks our resources unavailable), and we register
    // again once a server answers: same instance keeps ids, a new instance retires them.
    loop {
        if *stopping.borrow() { return Ok(()); }
        match registration(&a, &endpoint, &socket, &mut stopping).await {
            Ok(()) => {
                // Wait without creating another server. An explicit stop must remain stopped
                // while this provider is running; only a new provider start creates an absent server.
                while tmux_cli(&a.tmux, &socket, &["list-sessions", "-F", "#{session_name}"]).map(|s| s.trim().is_empty()).unwrap_or(true) {
                    tokio::select! {
                        biased;
                        _ = lifetime_ended(&mut stopping) => return Ok(()),
                        _ = tokio::time::sleep(Duration::from_millis(500)) => {}
                    }
                }
            }
            Err(e) => return Err(e),
        }
    }
}

/// Register once for the current tmux server and serve until the core goes (Err) or the server is
/// gone or replaced (Ok).
async fn registration(a: &Args, endpoint: &str, socket: &PathBuf, stopping: &mut tokio::sync::watch::Receiver<bool>) -> Result<(), String> {
    let sessions = loop {
        match tmux_cli(&a.tmux, socket, &["list-sessions", "-F", "#{session_name}"]) {
            Ok(s) if !s.trim().is_empty() => break s,
            _ => tokio::select! {
                biased;
                _ = lifetime_ended(stopping) => return Ok(()),
                _ = tokio::time::sleep(Duration::from_millis(500)) => {}
            },
        }
    };
    let spawn_session = a.session.clone().or_else(|| sessions.lines().next().map(String::from)).ok_or("the tmux server has no session")?;

    // Identity: the tmux server (pid, start time and a server-lifetime nonce).
    let mut config = tmux::Config::new(socket.clone(), spawn_session.clone());
    config.binary = a.tmux.clone();
    let first = Client::connect(config).await.map_err(|e| format!("attach {spawn_session}: {e}"))?;
    let instance = first.instance().to_string();
    // Program titles: only a title the program set counts (tmux's default pane title is the host name).
    // Appended once, never replacing: a server may carry other pane-title-changed hooks (an external --tmux-socket
    // server is the user's own), and a reattaching provider must not add the entry again.
    // On an external server only when asked (--title-hook): it is the user's own configuration.
    if a.socket.is_none() || a.title_hook {
        let hooks = first.command(&["show-hooks", "-g", "pane-title-changed"]).await.map_err(|e| format!("title hook: {e}"))?;
        if !hooks.iter().any(|line| String::from_utf8_lossy(line).trim_end().ends_with(&format!("] {TITLED_HOOK}"))) {
            first.command(&["set-hook", "-ga", "pane-title-changed", TITLED_HOOK]).await.map_err(|e| format!("title hook: {e}"))?;
        }
    }
    // The host's default shell for an empty argv (provider-v0: $SHELL on Unix); without $SHELL, tmux's own.
    let default_shell = match std::env::var("SHELL") {
        Ok(shell) if shell.starts_with('/') => shell,
        _ => tmux_cli(&a.tmux, socket, &["show-options", "-gv", "default-shell"]).map(|s| s.trim().to_string())
            .ok().filter(|s| !s.is_empty()).unwrap_or_else(|| "/bin/sh".into()),
    };
    // Re-attached uniformly by attach_sessions (which installs the notification task).
    first.close().await;
    let name = a.name.clone().unwrap_or_else(|| default_name(&instance));
    let mut pconfig = Config::new(name, instance.clone(), capabilities());
    let version = tmux_cli(&a.tmux, socket, &["-V"]).or_else(|_| {
        vqro::program::background_command(&a.tmux).into_std().arg("-V").output().map(|o| String::from_utf8_lossy(&o.stdout).into_owned()).map_err(|e| e.to_string())
    });
    pconfig.software = json!({"name": "tmux", "version": version.unwrap_or_default().trim().trim_start_matches("tmux ")});
    let stream = vqro::transport::connect(endpoint).await.map_err(|e| format!("cannot reach the core: {e}"))?;
    let (provider, mut requests) = Provider::connect(stream, pconfig).await.map_err(|e| e.to_string())?;

    let app = Arc::new(App {
        provider: provider.clone(),
        bin: a.tmux.clone(),
        socket: socket.clone(),
        spawn_session: spawn_session.clone(),
        default_shell,
        state: Mutex::new(State::default()),
        reconciling: tokio::sync::Mutex::new(()),
        reconcile: Notify::new(),
        instance,
        lost: Notify::new(),
        lost_flag: std::sync::atomic::AtomicBool::new(false),
    });
    let (first_tx, first_rx) = tokio::sync::oneshot::channel();
    let (stop_reconcile, mut reconcile_stopping) = tokio::sync::watch::channel(false);
    let reconciler = {
        let app = app.clone();
        tokio::spawn(async move {
            let _ = first_tx.send(app.reconcile(true).await);
            loop {
                tokio::select! {
                    biased;
                    _ = lifetime_ended(&mut reconcile_stopping) => return,
                    _ = app.reconcile.notified() => tokio::time::sleep(Duration::from_millis(30)).await,
                    _ = tokio::time::sleep(RECONCILE_EVERY) => {}
                }
                if *reconcile_stopping.borrow() { return; }
                if let Err(e) = app.reconcile(false).await {
                    eprintln!("vqro-tmux: reconcile: {e}");
                    if app.provider.is_closed() {
                        return;
                    }
                }
            }
        })
    };
    let first_sync = tokio::select! {
        biased;
        _ = lifetime_ended(stopping) => None,
        result = first_rx => Some(result.unwrap_or_else(|_| Err("reconciler stopped before initial sync".into()))),
    };
    // Spawn effects can reconcile/connect outside the background task. Own them until
    // completion too, rather than claiming quiescence after joining only that one task.
    let mut effects = tokio::task::JoinSet::new();
    let ended = if first_sync.is_none() {
        Ok(())
    } else if let Some(Err(e)) = first_sync {
        if app.lost_flag.load(std::sync::atomic::Ordering::Relaxed) { Ok(()) } else { Err(e) }
    } else {
        loop {
            tokio::select! {
                biased;
                _ = lifetime_ended(stopping) => break Ok(()),
                _ = effects.join_next(), if !effects.is_empty() => {},
                r = requests.recv() => match r {
                    Some(Request::Effect(e)) => { effects.spawn(app.clone().effect(e)); }
                    Some(Request::Open(o)) => { tokio::spawn(app.clone().open(o)); }
                    None => break Err(format!("disconnected from the core: {}", provider.failure().unwrap_or_default())),
                },
                _ = provider.closed() => break Err(format!("disconnected from the core: {}", provider.failure().unwrap_or_default())),
                _ = app.lost.notified() => break Ok(()),
            }
        }
    };
    let _ = stop_reconcile.send(true);
    // Both connector-owning paths are joined. The outer lifetime budget bounds the whole
    // join, including a slow connect or mutex holder; expiry is explicitly unconfirmed.
    let _ = tokio::join!(reconciler, close_registration(&app, effects));
    ended
}

async fn close_registration(app: &Arc<App>, mut effects: tokio::task::JoinSet<()>) {
    app.provider.close();
    let clients = app.state.lock().unwrap().begin_shutdown();
    let mut closing = tokio::task::JoinSet::new();
    for c in clients {
        closing.spawn(async move { c.close().await });
    }
    // A spawn effect may be waiting on a connect outside the snapshot. Keep it owned until
    // its late publisher rejects stopping and closes/reaps that client, too.
    closing.spawn(async move { while effects.join_next().await.is_some() {} });
    while closing.join_next().await.is_some() {}
}

#[cfg(test)]
mod tests {
    use super::*;

    #[cfg(unix)]
    fn fixture_config(root: &std::path::Path, socket: &str) -> tmux::Config {
        let wrapper = root.join("tmux");
        let fixture = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/fake_tmux_cc.py");
        test_script::write_executable(&wrapper, format!("#!/bin/sh\nexec '{}' '{}' \"$@\"\n",
            test_python::python().replace('\'', "'\\''"), fixture.to_string_lossy().replace('\'', "'\\''")).as_bytes());
        let mut config = tmux::Config::new(root.join(socket), "work");
        config.binary = wrapper;
        config
    }

    #[cfg(unix)]
    async fn fixture_client(root: &std::path::Path, socket: &str) -> Client {
        Client::connect(fixture_config(root, socket)).await.unwrap()
    }

    #[cfg(unix)]
    async fn fixture_app(root: &std::path::Path, client: &Client) -> Arc<App> {
        use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
        let (io, core) = tokio::io::duplex(65536);
        tokio::spawn(async move {
            let (r, mut w) = tokio::io::split(core);
            let mut lines = BufReader::new(r).lines();
            while let Some(line) = lines.next_line().await.unwrap() {
                let request: Value = serde_json::from_str(&line).unwrap();
                let result = if request["method"] == "provider.register" { json!({"provider":"fixture", "generation":1}) } else { json!({}) };
                if w.write_all(format!("{}\n", json!({"jsonrpc":"2.0", "id":request["id"], "result":result})).as_bytes()).await.is_err() { return; }
            }
        });
        let (provider, _requests) = Provider::connect(io, Config::new("fixture", client.instance(), capabilities())).await.unwrap();
        Arc::new(App {
            provider, bin: root.join("tmux"), socket: root.join("s"), spawn_session: "work".into(),
            default_shell: "/bin/sh".into(), state: Mutex::new(State::default()),
            reconciling: tokio::sync::Mutex::new(()), reconcile: Notify::new(), instance: client.instance().into(),
            lost: Notify::new(), lost_flag: std::sync::atomic::AtomicBool::new(false),
        })
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn exit_before_eof_retains_shutdown_ownership_until_disconnected() {
        use std::future::{Future, poll_fn};
        use std::task::Poll;

        let root = tempfile::Builder::new().prefix("pt-exit").tempdir().unwrap();
        let client = fixture_client(root.path(), "s").await;
        let mut notes = client.notifications();
        let mut state = State::default();
        let id = state.publish_client("work", &client).unwrap();

        // Inject the watcher's native Exit transition before allowing the client actor any
        // teardown progress on this current-thread runtime. No timing race or native SIGSTOP
        // is needed: Exit is NOT the later Disconnected/closed completion witness.
        assert!(!state.client_lifecycle("work", id, &Notification::Exit(Vec::new())));
        assert!(state.clients.is_empty(), "an exiting client is not a usable session attachment");
        assert_eq!(state.closing_clients.len(), 1);
        assert!(!state.client_lifecycle("work", id, &Notification::Exit(Vec::new())));
        let clients = state.begin_shutdown(); // lifetime EOF snapshots after Exit, before completion
        assert_eq!(clients.len(), 1, "EOF must join the actor removed from the active map");
        let mut close = Box::pin(clients[0].close());
        poll_fn(|cx| {
            assert!(close.as_mut().poll(cx).is_pending(), "actor teardown has not run yet");
            Poll::Ready(())
        }).await;
        assert_eq!(state.closing_clients.len(), 1, "ownership cannot end at native Exit");
        tokio::time::timeout(Duration::from_secs(1), close).await.unwrap();
        let disconnected = notes.recv().await.unwrap();
        assert!(matches!(disconnected, Notification::Disconnected { .. }));
        assert!(state.client_lifecycle("work", id, &disconnected));
        assert!(state.closing_clients.is_empty());
        assert!(state.begin_shutdown().is_empty(), "completed actors need no further join");
    }

    #[cfg(target_os = "linux")]
    #[tokio::test]
    async fn failed_connect_returns_only_after_its_control_actor_is_reaped() {
        let root = tempfile::Builder::new().prefix("pt-init").tempdir().unwrap();
        std::fs::write(root.path().join("s.conf"), r#"{"bad_identity":true}"#).unwrap();
        let result = Client::connect(fixture_config(root.path(), "s")).await;
        assert!(matches!(result, Err(tmux::Error::Protocol(_))));
        let pid = std::fs::read_to_string(root.path().join("s.connecting.work")).unwrap();
        assert!(!std::path::Path::new(&format!("/proc/{pid}")).exists(), "an error result must not outlive its actor's reap");
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn late_publication_and_stale_disconnect_cannot_erase_another_attachment() {
        let root = tempfile::Builder::new().prefix("pt-late").tempdir().unwrap();
        let a = fixture_client(root.path(), "a").await;
        let b = fixture_client(root.path(), "b").await;
        let mut state = State::default();
        let a_id = state.publish_client("work", &a).unwrap();
        assert!(state.publish_client("work", &b).is_none(), "late B must not replace active A");
        state.client_lifecycle("work", a_id, &Notification::Exit(Vec::new()));
        assert!(state.publish_client("work", &b).is_none(), "late B must not replace closing A");
        a.close().await;
        let disconnected = Notification::Disconnected { reason: "fixture child reaped".into() };
        state.client_lifecycle("work", a_id, &disconnected);
        let b_id = state.publish_client("work", &b).unwrap();
        assert_ne!(a_id, b_id);
        state.client_lifecycle("work", a_id, &Notification::Exit(Vec::new()));
        state.client_lifecycle("work", a_id, &disconnected);
        assert_eq!(state.clients["work"].id, b_id, "stale A must not remove active B");
        state.client_lifecycle("work", b_id, &Notification::Exit(Vec::new()));
        state.client_lifecycle("work", a_id, &disconnected);
        assert_eq!(state.closing_clients["work"].id, b_id, "stale A must not remove closing B");
        let closing = state.begin_shutdown();
        assert_eq!(closing.len(), 1, "EOF retains B through its own teardown");
        assert!(state.publish_client("other", &b).is_none(), "stopping rejects any new publication");
        for client in closing { client.close().await; }
        state.client_lifecycle("work", b_id, &disconnected);
        assert!(state.begin_shutdown().is_empty());
    }

    #[cfg(unix)]
    async fn spawn_reconcile_at_eof(times_out: bool) {
        use std::future::{Future, poll_fn};
        use std::task::Poll;
        let root = tempfile::Builder::new().prefix("pt-spawn").tempdir().unwrap();
        std::fs::write(root.path().join("s.conf"), r#"{"spawn_gone":true}"#).unwrap();
        let work = fixture_client(root.path(), "s").await;
        let app = fixture_app(root.path(), &work).await;
        let work_id = app.state.lock().unwrap().publish_client("work", &work).unwrap();
        std::fs::write(root.path().join("s.conf"), r#"{"spawn_gone":true,"sessions":["work","other"],"gated_session":"other"}"#).unwrap();
        let mut effects = tokio::task::JoinSet::new();
        let spawning = app.clone();
        effects.spawn(async move { let _ = spawning.spawn(&json!({"argv":["/bin/sh"]})).await; });
        let connecting = root.path().join("s.connecting.other");
        tokio::time::timeout(Duration::from_secs(3), async {
            while !connecting.exists() { tokio::time::sleep(Duration::from_millis(5)).await; }
        }).await.expect("spawn's reconcile reached the gated connect");
        assert!(app.reconciling.try_lock().is_err(), "spawn holds the shared reconciliation guard");
        let competing = app.clone();
        let (queued, waiting) = tokio::sync::oneshot::channel();
        effects.spawn(async move { let _ = queued.send(()); let _ = competing.reconcile(false).await; });
        waiting.await.unwrap(); // competing pass has polled and is blocked by the same guard

        // The earlier attachment can finish before EOF while the new connector still owns
        // a child outside both maps. Only joining the effect path can observe its cleanup.
        app.state.lock().unwrap().client_lifecycle("work", work_id, &Notification::Exit(Vec::new()));
        work.close().await;
        app.state.lock().unwrap().client_lifecycle("work", work_id, &Notification::Disconnected { reason:"reaped".into() });
        assert!(app.state.lock().unwrap().clients.is_empty());
        let mut shutdown = Box::pin(async { close_registration(&app, effects).await; Ok(()) });
        poll_fn(|cx| {
            assert!(shutdown.as_mut().poll(cx).is_pending(), "EOF cannot complete while spawn's connect is held");
            Poll::Ready(())
        }).await;
        assert!(app.state.lock().unwrap().stopping, "stop is published before waiting on the holder");
        if times_out {
            tokio::time::pause();
            let mut bounded = Box::pin(finish_lifetime(&mut shutdown));
            poll_fn(|cx| { assert!(bounded.as_mut().poll(cx).is_pending()); Poll::Ready(()) }).await;
            tokio::time::advance(Duration::from_secs(1)).await;
            assert!(bounded.await.unwrap_err().contains("control-client exit unconfirmed"));
            tokio::time::resume();
            assert!(app.state.lock().unwrap().stopping, "expiry never reopens publication");
        }
        std::fs::write(root.path().join("s.release.other"), b"continue").unwrap();
        tokio::time::timeout(Duration::from_secs(1), shutdown).await.unwrap().unwrap();
        let state = app.state.lock().unwrap();
        assert!(state.clients.is_empty() && state.closing_clients.is_empty(), "late connector closed instead of publishing");
        #[cfg(target_os = "linux")]
        {
            let pid = std::fs::read_to_string(connecting).unwrap();
            assert!(!std::path::Path::new(&format!("/proc/{pid}")).exists(), "late control child was reaped before completion");
        }
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn eof_joins_spawn_reconcile_in_flight_and_fences_queued_reconcile() {
        spawn_reconcile_at_eof(false).await;
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn eof_reports_unconfirmed_when_spawn_connect_exceeds_cleanup_budget() {
        spawn_reconcile_at_eof(true).await;
    }

    #[test]
    fn osc7501_reports_replace_records_and_bad_reports_are_discarded() {
        let mut s = Value::Null;
        // "Installing updates"
        assert!(apply_status(&mut s, b"state=working:app=brew:msg=SW5zdGFsbGluZyB1cGRhdGVz:progress=40"));
        assert_eq!(s, json!({"state": "working", "app": "brew", "msg": "Installing updates", "progress": 40}));
        assert!(apply_status(&mut s, b"state=blocked:kind=auth:junk:X=1"), "malformed pairs are skipped");
        assert_eq!(s, json!({"state": "blocked", "kind": "auth"}), "a report replaces its record");
        assert!(!apply_status(&mut s, b"state=sleeping"), "unknown state: ignored");
        assert!(!apply_status(&mut s, b"state=done:msg=a"), "msg that is not base64: the whole report is discarded");
        assert!(!apply_status(&mut s, b"msg=aGk="), "state is required");
        assert_eq!(s["state"], "blocked");
        assert!(apply_status(&mut s, b"state=working:id=build/test:title=VGVzdHM="));
        assert_eq!(s["records"]["build/test"], json!({"state": "working", "title": "Tests"}));
        assert!(apply_status(&mut s, b"state=clear:id=build"));
        assert!(s.get("records").is_none(), "clear removes the record and those beneath it");
        assert!(apply_status(&mut s, b"state=clear"));
        assert_eq!(s, Value::Null);
    }
}
