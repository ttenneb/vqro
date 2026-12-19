//! Bounded file polling. No handles survive a poll (including on Windows).
use super::{Args, Filter, Source, valid_epoch};
use anyhow::Result;
use serde_json::{Map, Value};
use std::{
    collections::{HashSet, VecDeque},
    fs::{File, OpenOptions},
    io::{self, Read, Seek, SeekFrom},
    path::{Path, PathBuf},
};

const MAX_LINE: usize = 2048; // includes LF
const MAX_SCAN: u64 = 64 * 1024 * 1024;

#[derive(Clone, Copy, PartialEq, Eq, Hash)]
struct FileId(u64, u64);
#[cfg(unix)]
fn file_id(file: &File) -> io::Result<FileId> {
    use std::os::unix::fs::MetadataExt;
    let meta = file.metadata()?;
    Ok(FileId(meta.dev(), meta.ino()))
}
#[cfg(windows)]
fn file_id(file: &File) -> io::Result<FileId> {
    use std::os::windows::io::AsRawHandle;
    use windows_sys::Win32::Storage::FileSystem::{
        BY_HANDLE_FILE_INFORMATION, GetFileInformationByHandle,
    };
    let mut info = std::mem::MaybeUninit::<BY_HANDLE_FILE_INFORMATION>::uninit();
    if unsafe { GetFileInformationByHandle(file.as_raw_handle(), info.as_mut_ptr()) } == 0 {
        return Err(io::Error::last_os_error());
    }
    let info = unsafe { info.assume_init() };
    Ok(FileId(
        u64::from(info.dwVolumeSerialNumber),
        (u64::from(info.nFileIndexHigh) << 32) | u64::from(info.nFileIndexLow),
    ))
}
fn open(path: &Path) -> io::Result<File> {
    let mut options = OpenOptions::new();
    options.read(true);
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        use windows_sys::Win32::Storage::FileSystem::{
            FILE_SHARE_DELETE, FILE_SHARE_READ, FILE_SHARE_WRITE,
        };
        options.share_mode(FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE);
    }
    options.open(path)
}
struct Cursor {
    id: FileId,
    offset: u64,
    partial: Vec<u8>,
    oversized: bool,
    anchor: Vec<u8>,
}
impl Cursor {
    fn new(id: FileId) -> Self {
        Self {
            id,
            offset: 0,
            partial: vec![],
            oversized: false,
            anchor: vec![],
        }
    }
    fn intact(&self, file: &mut File, length: u64) -> io::Result<bool> {
        if length < self.offset {
            return Ok(false);
        }
        file.seek(SeekFrom::Start(self.offset - self.anchor.len() as u64))?;
        let mut found = vec![0; self.anchor.len()];
        match file.read_exact(&mut found) {
            Ok(()) => Ok(found == self.anchor),
            Err(e) if e.kind() == io::ErrorKind::UnexpectedEof => Ok(false),
            Err(e) => Err(e),
        }
    }
}
pub(super) struct Page {
    pub records: Vec<Value>,
    pub gap: bool,
    pub skipped: u64,
}
pub(super) struct Reader {
    root: PathBuf,
    source: Source,
    pub filter: Filter,
    limit: usize,
    follow: bool,
    cursor: Option<Cursor>,
    initialized: bool,
    last_event: Option<(String, u64)>,
}
impl Reader {
    pub fn new(root: PathBuf, args: &Args) -> Result<Self> {
        Ok(Self {
            root,
            source: args.source,
            filter: Filter::new(args)?,
            limit: usize::from(args.limit),
            follow: args.follow,
            cursor: None,
            initialized: false,
            last_event: None,
        })
    }
    pub fn poll(&mut self) -> Result<Page> {
        let mut page = Page {
            records: vec![],
            gap: false,
            skipped: 0,
        };
        // Capture only generation identities and lengths; reopen for reading and verify identity.
        // No reader handles remain open while waiting for producer rotation.
        let mut files = vec![];
        let mut seen = HashSet::new();
        for generation in (0..self.source.generations()).rev() {
            let name = if generation == 0 {
                self.source.file().to_owned()
            } else {
                format!("{}.{generation}", self.source.file())
            };
            let path = self.root.join(name);
            let file = match open(&path) {
                Ok(f) => f,
                Err(e) if e.kind() == io::ErrorKind::NotFound => continue,
                Err(e) => return Err(e.into()),
            };
            let id = file_id(&file)?;
            if seen.insert(id) {
                files.push((path, id, file.metadata()?.len()));
            }
        }
        let start = self
            .cursor
            .as_ref()
            .and_then(|cursor| files.iter().position(|(_, id, _)| *id == cursor.id));
        if self.cursor.is_some() && start.is_none() {
            page.gap = true;
            self.cursor = None;
        }
        // --limit selects historical context, not a throttle that drops fresh follow events.
        let page_limit = if self.initialized { 1000 } else { self.limit };
        let mut records = VecDeque::with_capacity(page_limit);
        let mut budget = MAX_SCAN;
        for (path, id, length) in files.into_iter().skip(start.unwrap_or(0)) {
            let mut file = match open(&path) {
                Ok(f) => f,
                Err(e) if e.kind() == io::ErrorKind::NotFound => {
                    page.gap = true;
                    continue;
                }
                Err(e) => return Err(e.into()),
            };
            if file_id(&file)? != id {
                page.gap = true;
                continue;
            }
            if self
                .cursor
                .as_ref()
                .is_some_and(|c| c.id != id && (!c.partial.is_empty() || c.oversized))
            {
                page.skipped += 1;
            }
            let mut cursor = self
                .cursor
                .take()
                .filter(|c| c.id == id)
                .unwrap_or_else(|| Cursor::new(id));
            if !cursor.intact(&mut file, length)? {
                page.gap = true;
                cursor = Cursor::new(id);
                self.last_event = None;
            }
            if length.saturating_sub(cursor.offset) > budget {
                // serve.log is not writer-bounded. Read only its bounded tail, dropping a cut line.
                cursor.offset = length.saturating_sub(budget);
                cursor.partial.clear();
                cursor.oversized = true;
                cursor.anchor.clear();
                page.gap = true;
            }
            file.seek(SeekFrom::Start(cursor.offset))?;
            let mut remaining = length.saturating_sub(cursor.offset).min(budget);
            let mut block = [0u8; 8192];
            while remaining > 0 {
                let want = remaining.min(block.len() as u64) as usize;
                let count = file.read(&mut block[..want])?;
                if count == 0 {
                    page.gap = true;
                    break;
                }
                cursor.offset += count as u64;
                remaining -= count as u64;
                budget -= count as u64;
                for &byte in &block[..count] {
                    if byte == b'\n' {
                        if cursor.oversized {
                            page.skipped += 1;
                        } else if !cursor.partial.is_empty() {
                            match parse_record(self.source, &cursor.partial) {
                                Some(record) => {
                                    let mut duplicate = false;
                                    if let Some(event) = event_sequence(&record) {
                                        if let Some((epoch, seq)) = &self.last_event {
                                            if *epoch == event.0 {
                                                if event.1 <= *seq {
                                                    duplicate = true;
                                                } else if event.1 > seq.saturating_add(1) {
                                                    page.gap = true;
                                                }
                                            }
                                        }
                                        if !duplicate {
                                            self.last_event = Some(event);
                                        }
                                    }
                                    if !duplicate && self.filter.matches(&record) {
                                        if records.len() == page_limit {
                                            records.pop_front();
                                            if self.initialized {
                                                page.gap = true;
                                            }
                                        }
                                        records.push_back(record);
                                    }
                                }
                                None => {
                                    // Unrelated serve.log stderr is not a malformed diagnostic event.
                                    if self.source != Source::Serve
                                        || cursor.partial.windows(5).any(|s| s == b"slow_")
                                    {
                                        page.skipped += 1;
                                    }
                                }
                            }
                        }
                        cursor.partial.clear();
                        cursor.oversized = false;
                    } else if !cursor.oversized {
                        if cursor.partial.len() + 1 >= MAX_LINE {
                            cursor.partial.clear();
                            cursor.oversized = true;
                        } else {
                            cursor.partial.push(byte);
                        }
                    }
                }
            }
            // An anchor detects same-file truncation/regrowth without trusting modification time.
            let anchor_len = cursor.offset.min(64) as usize;
            file.seek(SeekFrom::Start(cursor.offset - anchor_len as u64))?;
            cursor.anchor = vec![0; anchor_len];
            if file.read_exact(&mut cursor.anchor).is_err() {
                page.gap = true;
                cursor.anchor.clear();
            }
            self.cursor = Some(cursor);
        }
        if !self.follow
            && self
                .cursor
                .as_ref()
                .is_some_and(|c| !c.partial.is_empty() || c.oversized)
        {
            page.skipped += 1;
        }
        self.initialized = true;
        page.records = records.into();
        Ok(page)
    }
}
fn event_sequence(value: &Value) -> Option<(String, u64)> {
    let (epoch, sequence) = value["event_id"].as_str()?.rsplit_once(':')?;
    Some((epoch.to_owned(), sequence.parse().ok()?))
}

const KINDS: &[&str] = &[
    "client.action",
    "transaction.commit",
    "transaction.reject",
    "effect.result",
    "message.send",
    "message.admit",
    "message.deliver",
    "message.report",
    "launch.request",
    "launch.result",
    "agent.idle",
    "agent.done",
    "core.start",
    "core.stop",
    "agent.epoch",
    "extension.start",
    "extension.exit",
    "extension.restart",
    "provider.connect",
    "provider.disconnect",
    "slow.step",
    "recorder.loss",
    "recorder.health",
];
const STRINGS: &[&str] = &[
    "kind",
    "level",
    "core_epoch",
    "source",
    "source_instance",
    "event_id",
    "writer",
    "writer_category",
    "workspace",
    "agent",
    "resource",
    "provider",
    "extension",
    "author",
    "actor",
    "principal",
    "initiator",
    "effect",
    "operation",
    "delivery",
    "run",
    "trace",
    "parent",
    "parent_provenance",
    "provenance",
    "agent_epoch",
    "stage",
    "outcome",
    "error_kind",
    "action",
    "reason",
];
const NUMBERS: &[&str] = &[
    "v",
    "ts_unix_ms",
    "received_unix_ms",
    "source_seq",
    "provider_generation",
    "generation",
    "agent_epoch",
    "txn",
    "revert",
    "reverts",
    "changes",
    "duration_ms",
    "suppressed",
    "dropped",
    "owner_ms",
    "preflight_ms",
    "write_ms",
    "ack_ms",
    "reply_ms",
    "other_ms",
];
fn parse_record(source: Source, line: &[u8]) -> Option<Value> {
    let line = std::str::from_utf8(line).ok()?.trim_end_matches('\r');
    if source != Source::Events {
        return parse_legacy(source, line);
    }
    let value: Value = serde_json::from_str(line).ok()?;
    let object = value.as_object()?;
    if value["v"] != 1
        || !KINDS.contains(&value["kind"].as_str()?)
        || !["debug", "info", "warn", "error"].contains(&value["level"].as_str()?)
        || !["core", "client", "extension", "bridge"].contains(&value["source"].as_str()?)
        || !valid_epoch(value["core_epoch"].as_str()?)
        || !valid_epoch(value["source_instance"].as_str()?)
        || value["ts_unix_ms"].as_u64().is_none()
        || value["received_unix_ms"].as_u64().is_none()
        || value["source_seq"].as_u64().is_none()
    {
        return None;
    }
    let (epoch, _) = event_sequence(&value)?;
    if value["core_epoch"].as_str() != Some(&epoch) {
        return None;
    }
    let mut out = Map::new();
    // Unknown fields are not a licence to dump arbitrary future content into terminal output.
    for (key, value) in object {
        if key == "parent" && value.is_object() {
            if let Some(parent) = project_parent(value) {
                out.insert(key.clone(), parent);
            }
        } else if key == "durations" {
            if let Some(values) = value.as_object() {
                const STAGES: &[&str] = &[
                    "queue",
                    "persist",
                    "temp_sync",
                    "rename",
                    "dir_sync",
                    "adopt",
                    "hook",
                    "receipt",
                    "snapshot",
                    "inventory",
                    "invoke",
                    "notify",
                    "owner",
                    "preflight",
                    "write",
                    "ack",
                ];
                let durations: Map<String, Value> = values
                    .iter()
                    .filter(|(stage, n)| {
                        STAGES.contains(&stage.as_str())
                            && n.as_u64().is_some_and(|n| u32::try_from(n).is_ok())
                    })
                    .map(|(k, v)| (k.clone(), v.clone()))
                    .collect();
                if !durations.is_empty() {
                    out.insert(key.clone(), Value::Object(durations));
                }
            }
        } else if STRINGS.contains(&key.as_str()) && value.as_str().is_some_and(|s| s.len() <= 256)
            || NUMBERS.contains(&key.as_str()) && value.as_u64().is_some()
        {
            out.insert(key.clone(), value.clone());
        }
    }
    Some(Value::Object(out))
}
fn project_parent(value: &Value) -> Option<Value> {
    let mut parent = Map::new();
    for key in ["kind", "provenance"] {
        let text = value[key].as_str()?;
        let allowed = if key == "kind" {
            &["unknown", "entity", "request", "effect"][..]
        } else {
            &["unknown", "asserted", "adapter", "native"][..]
        };
        if !allowed.contains(&text) {
            return None;
        }
        parent.insert(key.into(), text.into());
    }
    for key in ["id", "epoch", "endpoint", "boot"] {
        if let Some(v) = value.get(key) {
            let text = v.as_str()?;
            if !text.strip_prefix("h:").is_some_and(|s| {
                s.len() == 64
                    && s.bytes()
                        .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
            }) {
                return None;
            }
            parent.insert(key.into(), text.into());
        }
    }
    parent.get("id")?;
    Some(Value::Object(parent))
}
fn parse_legacy(source: Source, line: &str) -> Option<Value> {
    let line = line.strip_prefix("vqro: ").unwrap_or(line);
    let line = if source == Source::Serve {
        line.strip_prefix("[agents] ").unwrap_or(line)
    } else {
        line
    };
    let mut words = line.split_whitespace();
    let kind = words.next()?;
    let allowed = match source {
        Source::Bridge => kind == "slow_send_pi",
        Source::Client => kind == "slow_send_client",
        Source::Serve => [
            "slow_send_agents",
            "slow_commit",
            "slow_snapshot_admission",
            "slow_rpc",
            "slow_step",
        ]
        .contains(&kind),
        Source::Events => false,
    };
    if !allowed {
        return None;
    }
    let mut out = Map::new();
    out.insert("kind".into(), kind.into());
    out.insert(
        "source".into(),
        match source {
            Source::Bridge => "bridge",
            Source::Client => "client",
            _ => "serve",
        }
        .into(),
    );
    for word in words {
        let Some((key, value)) = word.split_once('=') else {
            continue;
        };
        if [
            "ts_unix_ms",
            "total_ms",
            "owner_ms",
            "preflight_ms",
            "write_ms",
            "ack_ms",
            "reply_ms",
            "other_ms",
            "snapshot_ms",
            "inventory_ms",
            "lock_wait_ms",
            "lock_hold_ms",
            "second_snapshot_ms",
            "invoke_ms",
            "notify_ms",
            "suppressed",
            "wait_ms",
            "queue_ms",
            "persist_ms",
            "temp_sync_ms",
            "rename_ms",
            "dir_sync_ms",
            "adopt_ms",
            "hook_ms",
            "receipt_ms",
            "conn",
        ]
        .contains(&key)
        {
            if let Ok(number) = value.parse::<u64>() {
                out.insert(key.into(), number.into());
            }
        } else if ["send", "delivery", "req"].contains(&key) {
            if value.strip_prefix("h:").is_some_and(|s| {
                [16, 64].contains(&s.len())
                    && s.bytes()
                        .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
            }) {
                out.insert(key.into(), value.into());
            } else if key == "req" {
                if let Ok(number) = value.parse::<u64>() {
                    out.insert(key.into(), number.into());
                }
            }
        } else {
            let allowed: &[&str] = match key {
                "slow" | "active" => &[
                    "none",
                    "other",
                    "owner",
                    "preflight",
                    "write",
                    "ack",
                    "reply",
                    "queue",
                    "persist",
                    "temp_sync",
                    "rename",
                    "dir_sync",
                    "adopt",
                    "hook",
                    "receipt",
                    "snapshot",
                    "inventory",
                    "lock_wait",
                    "lock_hold",
                    "second_snapshot",
                    "invoke",
                    "notify",
                ],
                "pool" => &["ordinary", "provider"],
                "state" => &["waiting", "granted", "cancelled", "stopped"],
                "method" => &[
                    "workspace.snapshot",
                    "operational.snapshot",
                    "operational.list",
                ],
                _ => &[],
            };
            if allowed.contains(&value) {
                out.insert(key.into(), value.into());
            }
        }
    }
    Some(Value::Object(out))
}
