//! Identity-only native lifecycle reporting. No inbox, discovery, autostart, or inherited identity.
//! All active IO runs in one disposable worker; the hook's caller never waits beyond its budget.

use serde::Deserialize;
use serde_json::{Value, json};
use std::fs::File;
use std::io::{BufRead, BufReader, Read, Write};
use std::os::fd::{AsRawFd, FromRawFd};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::MetadataExt;
use std::path::{Component, Path, PathBuf};
use std::time::{Duration, Instant};

// Reserve process loading/exit headroom within the caller's total 200 ms limit.
pub const BUDGET: Duration = Duration::from_millis(150);
const MAX_INPUT: u64 = 65536;
const MAX_FRAME: u64 = 65536;
pub const STREAM: &str = "agent-session";
pub const ABILITY: &str = "ability/vqro.terminal-observation@1";

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Runtime {
    Claude,
    Codex,
}
impl Runtime {
    pub fn family(self) -> &'static str {
        match self {
            Self::Claude => "claude-code",
            Self::Codex => "codex",
        }
    }
}

#[derive(Clone, Debug)]
pub struct Config {
    pub runtime: Runtime,
    pub profile: String,
    pub revision: u64,
    pub activation: PathBuf,
}

fn text(value: &str, max: usize) -> bool {
    !value.is_empty() && value.len() <= max && !value.chars().any(char::is_control)
}
fn profile_id(value: &str) -> bool {
    value.len() <= 64
        && value
            .bytes()
            .next()
            .is_some_and(|c| c.is_ascii_alphanumeric())
        && value
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"_.-".contains(&c))
}
impl Config {
    pub fn parse(args: &[String]) -> Option<Self> {
        let runtime = match args.first()?.as_str() {
            "claude" => Runtime::Claude,
            "codex" => Runtime::Codex,
            _ => return None,
        };
        let (mut profile, mut revision, mut activation) = (None, None, None);
        let mut words = args[1..].chunks_exact(2);
        for pair in &mut words {
            match pair[0].as_str() {
                "--profile" if profile.is_none() && profile_id(&pair[1]) => {
                    profile = Some(pair[1].clone())
                }
                "--revision" if revision.is_none() => {
                    revision = Some(pair[1].parse::<u64>().ok().filter(|n| *n > 0)?)
                }
                "--profile-state" if activation.is_none() => {
                    activation = Some(PathBuf::from(&pair[1]))
                }
                _ => return None,
            }
        }
        if !words.remainder().is_empty() {
            return None;
        }
        let result = Self {
            runtime,
            profile: profile?,
            revision: revision?,
            activation: activation?,
        };
        let path = &result.activation;
        if !path.is_absolute()
            || path.file_name()? != "activation.json"
            || path.parent()?.file_name()? != result.profile.as_str()
            || path.parent()?.parent()?.file_name()? != "profiles"
            || path.parent()?.parent()?.parent()?.file_name()? != "integrations"
        {
            return None;
        }
        Some(result)
    }

    pub fn active(&self) -> Option<()> {
        let mut file = open_regular(&self.activation)?;
        let metadata = file.metadata().ok()?;
        if metadata.uid() != unsafe { libc::geteuid() } || metadata.mode() & 0o077 != 0 {
            return None;
        }
        let mut bytes = Vec::new();
        Read::by_ref(&mut file)
            .take(16385)
            .read_to_end(&mut bytes)
            .ok()?;
        if bytes.len() > 16384 {
            return None;
        }
        let state: Activation = serde_json::from_slice(&bytes).ok()?;
        (state.v == 1
            && state.id == self.profile
            && state.revision == self.revision
            && state.family == self.runtime.family()
            && state.integration == "identity-only"
            && state.enabled
            && text(&state.installed_asset_revision, 256))
        .then_some(())
    }
}

#[derive(Deserialize)]
struct Activation {
    v: u64,
    id: String,
    revision: u64,
    family: String,
    integration: String,
    enabled: bool,
    installed_asset_revision: String,
}

/// Read only an explicitly selected regular file, without following any path alias.
fn open_regular(path: &Path) -> Option<File> {
    let mut directory = File::open("/").ok()?;
    let parts: Vec<_> = path.components().collect();
    if parts.first() != Some(&Component::RootDir) {
        return None;
    }
    for (index, part) in parts.iter().enumerate().skip(1) {
        let Component::Normal(name) = part else {
            return None;
        };
        let name = std::ffi::CString::new(name.as_bytes()).ok()?;
        let final_part = index + 1 == parts.len();
        let flags = libc::O_RDONLY
            | libc::O_NOFOLLOW
            | libc::O_CLOEXEC
            | libc::O_NONBLOCK
            | if final_part { 0 } else { libc::O_DIRECTORY };
        let fd = unsafe { libc::openat(directory.as_raw_fd(), name.as_ptr(), flags) };
        if fd < 0 {
            return None;
        }
        directory = unsafe { File::from_raw_fd(fd) };
    }
    directory.metadata().ok()?.is_file().then_some(directory)
}

#[derive(Deserialize)]
struct Native {
    hook_event_name: Option<String>,
    session_id: Option<String>,
    cwd: Option<String>,
    transcript_path: Option<String>,
    source: Option<String>,
    reason: Option<String>,
    agent_id: Option<Value>,
}

fn nonce() -> Option<String> {
    let mut bytes = [0u8; 16];
    getrandom::fill(&mut bytes).ok()?;
    Some(bytes.iter().map(|byte| format!("{byte:02x}")).collect())
}

pub fn payload(
    config: &Config,
    input: &[u8],
    packet: &str,
    artifacts: Option<&str>,
) -> Option<Value> {
    let unknown = |reason| {
        json!({"v":1,"profile":config.profile,"profile_revision":config.revision,
        "family":config.runtime.family(),"event":"unknown","session":null,"root":"unknown","native_mode":"not-reported",
        "source":reason,"writer":{"id":packet,"seq":1}})
    };
    let native: Native = match serde_json::from_slice(input) {
        Ok(value) => value,
        Err(_) => return Some(unknown("invalid_native_payload")),
    };
    match native.agent_id.as_ref() {
        Some(Value::String(id)) if !id.is_empty() => return None,
        Some(Value::Null) | None => {}
        _ => return Some(unknown("unsupported_child_identity")),
    }
    let event = match native.hook_event_name.as_deref() {
        Some("SessionStart") => "start",
        Some("SessionEnd") => "end",
        _ => return Some(unknown("unsupported_native_event")),
    };
    let Some(id) = native.session_id.filter(|id| text(id, 1024)) else {
        return Some(unknown("missing_native_identity"));
    };
    let mut session = json!({"id":id});
    match native.cwd {
        Some(cwd) if text(&cwd, 4096) && Path::new(&cwd).is_absolute() => {
            session["cwd"] = json!(cwd)
        }
        _ if event == "start" => return Some(unknown("missing_native_cwd")),
        _ => {}
    }
    if let Some(file) = native.transcript_path.filter(|file| text(file, 4096)) {
        session["file"] = json!(file);
    }
    let mut result = json!({"v":1,"profile":config.profile,"profile_revision":config.revision,
        "family":config.runtime.family(),"event":event,"session":session,"root":"native-root","native_mode":"not-reported",
        "writer":{"id":packet,"seq":1}});
    if let Some(reason) = if event == "start" {
        native.source
    } else {
        native.reason
    }
    .filter(|reason| text(reason, 128))
    {
        result["source"] = json!(reason);
    }
    if let Some(proof) = artifacts
        .filter(|value| value.len() <= 512)
        .and_then(|value| serde_json::from_str::<Value>(value).ok())
    {
        if proof["v"].as_u64() == Some(1)
            && proof["launch"].as_str().is_some_and(|v| text(v, 128))
            && proof["bundle_sha256"].as_str().is_some_and(|v| {
                v.len() == 64
                    && v.bytes()
                        .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
            })
        {
            result["artifacts"] =
                json!({"v":1,"launch":proof["launch"],"bundle_sha256":proof["bundle_sha256"]});
        }
    }
    if serde_json::to_vec(&result).ok()?.len() > 16 * 1024 {
        return Some(unknown("native_payload_too_large"));
    }
    Some(result)
}

struct Wire {
    reader: BufReader<crate::transport::SyncStream>,
    writer: crate::transport::SyncStream,
    next: u64,
    end: Instant,
}
impl Wire {
    fn call(&mut self, method: &str, params: Value) -> Option<Value> {
        self.next += 1;
        let id = self.next;
        self.writer
            .set_write_timeout(Some(self.end.checked_duration_since(Instant::now())?))
            .ok()?;
        self.writer
            .write_all(
                (json!({"jsonrpc":"2.0","id":id,"method":method,"params":params}).to_string()
                    + "\n")
                    .as_bytes(),
            )
            .ok()?;
        for _ in 0..16 {
            self.reader
                .get_ref()
                .set_read_timeout(Some(self.end.checked_duration_since(Instant::now())?))
                .ok()?;
            let mut bytes = Vec::new();
            self.reader
                .by_ref()
                .take(MAX_FRAME + 1)
                .read_until(b'\n', &mut bytes)
                .ok()?;
            if bytes.len() > MAX_FRAME as usize || bytes.last() != Some(&b'\n') {
                return None;
            }
            let reply: Value = serde_json::from_slice(&bytes).ok()?;
            if reply["id"].as_u64() == Some(id) {
                return reply
                    .get("result")
                    .cloned()
                    .filter(|_| reply.get("error").is_none());
            }
        }
        None
    }
}

fn attempt(
    args: Vec<String>,
    endpoint: PathBuf,
    proof: String,
    artifacts: Option<String>,
    end: Instant,
) -> Option<()> {
    let config = Config::parse(&args)?;
    config.active()?;
    let mut input = Vec::new();
    std::io::stdin()
        .take(MAX_INPUT + 1)
        .read_to_end(&mut input)
        .ok()?;
    let packet = nonce()?;
    let report = if input.len() > MAX_INPUT as usize {
        payload(&config, b"", &packet, None)?
    } else {
        payload(&config, &input, &packet, artifacts.as_deref())?
    };
    if Instant::now() >= end {
        return None;
    }
    let writer = crate::transport::connect_sync(endpoint).ok()?;
    let reader = BufReader::new(writer.try_clone().ok()?);
    let mut wire = Wire {
        reader,
        writer,
        next: 0,
        end,
    };
    // Deliberately do not use client::connect_with: it adopts inherited VQRO_PRINCIPAL.
    let hello = wire.call(
        "hello",
        json!({"client":"vqro-session-report","observation_context":proof}),
    )?;
    if !hello["provides"]
        .as_array()?
        .iter()
        .any(|value| value.as_str() == Some(ABILITY))
    {
        return None;
    }
    let binding = &hello["observation"];
    if binding["verified"].as_bool() != Some(true)
        || [
            "resource",
            "provider",
            "terminal_incarnation",
            "context_id",
            "epoch",
        ]
        .iter()
        .any(|key| !binding[key].as_str().is_some_and(|value| text(value, 256)))
    {
        return None;
    }
    wire.call(
        "terminal.observe",
        json!({"v":1,"stream":STREAM,"packet_id":packet,"payload":report}),
    )?;
    Some(())
}

/// Entry has no output and no discovery; even active failures cannot fail the native agent.
pub fn run() {
    let (Some(endpoint), Ok(proof)) = (
        std::env::var_os("VQRO_SOCKET"),
        std::env::var("VQRO_OBSERVATION_CONTEXT"),
    ) else {
        return;
    };
    if endpoint.is_empty() || !text(&proof, 4096) || std::env::var_os("VQRO_AGENT").is_some() {
        return;
    }
    let args: Vec<String> = std::env::args().skip(1).collect();
    let artifacts = std::env::var("VQRO_TIER1_ARTIFACTS").ok();
    let end = Instant::now() + BUDGET;
    let (send, receive) = std::sync::mpsc::sync_channel(1);
    std::thread::spawn(move || {
        let _ = attempt(args, endpoint.into(), proof, artifacts, end);
        let _ = send.send(());
    });
    let _ = receive.recv_timeout(end.saturating_duration_since(Instant::now()));
}
