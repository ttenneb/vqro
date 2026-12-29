//! The workspace store: vqro's authoritative workspace state (D15).
//!
//! State is a map of keyed JSON entries, each with a version. It changes only through transactions:
//! a list of operations that is validated against the resulting state and applied all-or-nothing,
//! recorded with its author, persisted atomically, and revertible. Deferred applies adopt the same
//! transaction without an IO barrier; the committer schedules a fully durable snapshot afterwards.
//! Committed copies share one writer gate and sequence watermark (see `persistence`).
//!
//! By default success means the platform's durable publication completed: file + containing-directory sync on Unix,
//! or file flush + write-through replacement on Windows. Before replacement, persistence failure leaves
//! memory and history untouched. After a Unix rename, a directory-sync failure
//! adopts the candidate (the file already names it) but returns `durability_unconfirmed`, with the
//! transaction id in error data. Callers must publish that adopted change, report the uncertainty,
//! and never replay it automatically. A restart after a crash may recover either state.
//!
//! Key namespaces:
//! - `view/<id>`       something a client can render: `{"kind": "terminal", "resource": "r1"}`,
//!                     `{"kind": "panel", "title": ..., "items": [...]}`, or any other kind (open set)
//! - `layout/<name>`   a tree of `{"view": id}`, `{"split": "h"|"v", "children": [...]}`,
//!                     `{"tabs": [{"title": ..., "node": ...}], "active": n}`
//! - `binding/<id>`    `{"key": "x", "command": "name", "args": {...}, "where"?, "owner"?}`: a prefix key,
//!                     or a gesture such as `mouse.right` with `where` = "pane" | "tab"
//! - `menu/<id>`       `{"where": "pane"|"tab"|"tabbar"|"status", "label", "icon"?, "command", "args"?, "input"?,
//!                      "pick"?, "when"?, "order"?, "owner"?}`: an item a client shows in that menu
//!   Entries with `owner` belong to that extension; clients hide them while it is off (D17).
//! - `extension/<name>` `{"argv": [...], "enabled": true}`
//! - `workspace/active` `{"layout": name}`
//! - `doc/<ns>/<name>` any JSON

use std::collections::{BTreeMap, VecDeque};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use serde::{Deserialize, Serialize};
use serde_json::{json,Value};

use crate::rpc::RpcError;
mod persistence;
mod history_log;
mod stack;
pub(crate) use persistence::Persistence;

/// Only apply opts into deferred persistence; undo and all existing callers stay durable.
#[derive(Clone,Copy,Debug,Default,PartialEq,Eq,Serialize,Deserialize)]
#[serde(rename_all="snake_case")]
pub enum Durability {#[default] Durable,Deferred}

const HISTORY: usize = 500;
pub const HISTORY_BYTES: usize = 8 * 1024 * 1024;
pub const NOTE_BYTES: usize = 4096;
/// How long a starting core waits for the state lock. flock locks belong to the open file
/// description: any child forked while a core holds the lock (by that core, an extension spawn,
/// or another test in the same process) shares it until its exec, even with CLOEXEC, and a
/// stopping core's late durable writer holds it until it finishes. Both are brief, so a
/// replacement waits a bounded time instead of failing at once; a lock still held after this is a
/// live core or a stuck writer and fails as before. Process-associated fcntl locks would avoid
/// fork inheritance but cannot fence two cores in one process and drop on any close.
pub const STATE_LOCK_WAIT: std::time::Duration = std::time::Duration::from_secs(3);
pub(crate) fn validate_note(note:Option<&str>)->Result<(),RpcError> {
    if let Some(note)=note {
        if note.len()>NOTE_BYTES {
            let mut error=crate::limits::too_large("transaction note",note.len(),NOTE_BYTES);
            error.message=format!("transaction note uses {} UTF-8 bytes; limit is {NOTE_BYTES}; write not applied",note.len());
            error.data.as_mut().unwrap()["unit"]=json!("utf8_bytes");
            return Err(error);
        }
    }
    Ok(())
}
type SharedEntry = std::sync::Arc<Entry>;
pub type Entries = BTreeMap<String, SharedEntry>;

#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct Entry {
    pub version: u64,
    pub value: Value,
    #[serde(skip)] depth_quarantined:bool,
}
impl Entry {
    pub(crate) fn new(version:u64,value:Value)->Self {Self {version,value,depth_quarantined:false}}
    pub(crate) fn quarantined(&self)->bool {self.depth_quarantined}
}
impl<'de> Deserialize<'de> for Entry {
    fn deserialize<D:serde::Deserializer<'de>>(deserializer:D)->Result<Self,D::Error> {
        #[derive(Deserialize)] struct Wire {version:u64,value:Box<serde_json::value::RawValue>}
        let raw=Wire::deserialize(deserializer)?;
        let depth_quarantined=!crate::limits::raw_depth_within(raw.value.get(),crate::limits::JSON_DEPTH);
        let value=if depth_quarantined {Value::Null} else {serde_json::from_str(raw.value.get()).map_err(serde::de::Error::custom)?};
        Ok(Self {version:raw.version,value,depth_quarantined})
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct Change {
    pub key: String,
    pub before: Option<SharedEntry>,
    pub after_version: Option<u64>,
}
impl<'de> Deserialize<'de> for Change {
    fn deserialize<D:serde::Deserializer<'de>>(deserializer:D)->Result<Self,D::Error> {
        // Legacy after.value is ignored while parsing, not allocated just to discard it.
        #[derive(Deserialize)] struct Version { version:u64 }
        #[derive(Deserialize)] struct Wire { key:String, before:Option<SharedEntry>, #[serde(default)] after_version:Option<u64>, #[serde(default)] after:Option<Version> }
        let wire=Wire::deserialize(deserializer)?;
        Ok(Self {key:wire.key,before:wire.before,after_version:wire.after_version.or(wire.after.map(|entry|entry.version))})
    }
}
fn yes()->bool { true }
fn is_true(value:&bool)->bool { *value }

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Txn {
    pub id: u64,
    pub author: String,
    #[serde(flatten)]
    pub attribution: crate::principal::Attribution,
    /// Original command invoker, validated before commit admission; writer stays in author.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub on_behalf_of: Option<String>,
    pub at_ms: u64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub note: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub reverts: Option<u64>,
    pub changes: Vec<Change>,
    #[serde(default="yes", skip_serializing_if="is_true")]
    pub undoable: bool,
    #[serde(skip)]
    encoded_bytes: usize,
    #[serde(skip)]
    revert_bytes: usize,
    #[serde(skip)] depth_quarantined:bool,
}

#[derive(Serialize)]
#[serde(tag="op",rename_all="snake_case")]
enum UndoRef<'a> {
    Set { key:&'a str, value:&'a Value, expect:u64 },
    Delete { key:&'a str, expect:u64 },
}
fn retained_txn(mut txn:Txn, legacy:bool)->Result<std::sync::Arc<Txn>,RpcError> {
    if txn.changes.iter().any(|change|change.before.as_ref().is_some_and(|entry|entry.depth_quarantined)) {
        txn.depth_quarantined=true;txn.undoable=false;
        for change in &mut txn.changes {change.before=None;}
    }
    if legacy {
        if let Some(note)=&txn.note {
            if note.len()>NOTE_BYTES {
                let suffix="... [truncated]";
                let mut end=NOTE_BYTES-suffix.len(); while !note.is_char_boundary(end) {end-=1;}
                txn.note=Some(format!("{}{suffix}",&note[..end]));
            }
        }
    }
    let mut bytes=crate::limits::encoded_bytes(&txn);
    if !txn.undoable || bytes.saturating_add(2)>HISTORY_BYTES {
        txn.undoable=false;
        for change in &mut txn.changes {change.before=None;}
        bytes=crate::limits::encoded_bytes(&txn);
    }
    txn.encoded_bytes=bytes;
    if txn.encoded_bytes.saturating_add(2)>HISTORY_BYTES {
        return Err(crate::limits::too_large("transaction metadata",txn.encoded_bytes,HISTORY_BYTES-2));
    }
    if txn.undoable {
        let undo:Vec<_>=txn.changes.iter().map(|change|match &change.before {
            Some(before)=>UndoRef::Set {key:&change.key,value:&before.value,expect:change.after_version.unwrap_or(0)},
            None=>UndoRef::Delete {key:&change.key,expect:change.after_version.unwrap_or(0)},
        }).collect();
        txn.revert_bytes=crate::limits::encoded_bytes(&undo);
    }
    Ok(std::sync::Arc::new(txn))
}

#[derive(Clone)]
struct History { txns:VecDeque<std::sync::Arc<Txn>>, bytes:usize,depth_quarantined:usize }
impl Default for History {fn default()->Self {Self {txns:VecDeque::new(),bytes:2,depth_quarantined:0}}}
impl History {
    fn push(&mut self,txn:std::sync::Arc<Txn>) {
        self.bytes+=txn.encoded_bytes+usize::from(!self.txns.is_empty());
        self.txns.push_back(txn);
        while self.txns.len()>HISTORY || self.bytes>HISTORY_BYTES {
            self.bytes-=self.txns.pop_front().unwrap().encoded_bytes+usize::from(!self.txns.is_empty());
        }
    }
}
impl Serialize for History {
    fn serialize<S:serde::Serializer>(&self,serializer:S)->Result<S::Ok,S::Error> {serializer.collect_seq(self.txns.iter())}
}
impl<'de> Deserialize<'de> for History {
    fn deserialize<D:serde::Deserializer<'de>>(deserializer:D)->Result<Self,D::Error> {
        struct Visitor;
        impl<'de> serde::de::Visitor<'de> for Visitor {
            type Value=History;
            fn expecting(&self,f:&mut std::fmt::Formatter)->std::fmt::Result {write!(f,"workspace transaction history")}
            fn visit_seq<A:serde::de::SeqAccess<'de>>(self,mut seq:A)->Result<History,A::Error> {
                let mut history=History::default();
                while let Some(txn)=seq.next_element::<Txn>()? {
                    let unsafe_before=txn.changes.iter().any(|change|change.before.as_ref().is_some_and(|entry|entry.depth_quarantined));
                    match retained_txn(txn,true) {
                        Ok(txn)=>{if txn.depth_quarantined {history.depth_quarantined+=1;}history.push(txn);},
                        // An unretainable legacy metadata record is an undo boundary: never
                        // silently undo an older change across it. New writes reject it instead.
                        Err(_)=>{let recovered=history.depth_quarantined+usize::from(unsafe_before);history=History::default();history.depth_quarantined=recovered;}
                    }
                }
                Ok(history)
            }
        }
        deserializer.deserialize_seq(Visitor)
    }
}

/// One operation in a transaction. `expect` is compare-and-set: the entry's current version,
/// or 0 for "must not exist".
#[derive(Debug, Clone, Deserialize, Serialize)]
#[serde(tag = "op", rename_all = "snake_case")]
pub enum Op {
    Set { key: String, value: Value, #[serde(default)] expect: Option<u64> },
    Delete { key: String, #[serde(default)] expect: Option<u64> },
}

#[derive(Default, Serialize, Deserialize)]
struct Persisted {
    rev: u64,
    next_txn: u64,
    entries: Entries,
    history: History,
    #[serde(default,skip_serializing_if="Option::is_none")] recovery:Option<RecoveryInfo>,
}

#[derive(Clone,Serialize,Deserialize)]
struct RecoveryInfo {note:String,backup:Option<PathBuf>}
struct Recovery {info:RecoveryInfo,preserve_source:bool,backup:std::sync::OnceLock<PathBuf>}
impl Recovery {
    fn persisted(&self)->RecoveryInfo {RecoveryInfo {note:self.info.note.clone(),backup:self.backup.get().cloned().or_else(||self.info.backup.clone())}}
}

fn raw_backup_preflight(path:&Path,recovery:Option<&std::sync::Arc<Recovery>>)->Result<(),RpcError> {
    if let Some(recovery)=recovery {
        if recovery.preserve_source && recovery.backup.get().is_none() {
            let backup=backup_quarantine(path).map_err(|error| {
                let mut error=RpcError::new("io",format!("quarantine backup failed; original workspace retained, write not applied: {error}"));
                error.data.as_mut().unwrap()["outcome"]=json!("rejected");error
            })?;
            let _=recovery.backup.set(backup);
        }
    }
    Ok(())
}

// Back up raw source bytes, not a sanitized re-encoding. Failure never replaces the original.
#[cfg(unix)]
fn backup_quarantine(path:&Path)->std::io::Result<PathBuf> {
    let parent=path.parent().filter(|p|!p.as_os_str().is_empty()).unwrap_or(Path::new("."));
    // Same private0600/exclusive tempfile mechanism as durable workspace replacement.
    let mut backup=tempfile::Builder::new().prefix("workspace.quarantine-").suffix(".json").tempfile_in(parent)?;
    std::io::copy(&mut std::fs::File::open(path)?,&mut backup)?;
    #[cfg(windows)]
    clear_temporary_attribute(backup.path())?;
    crate::commit_timing::io(crate::commit_timing::IoStage::TempSync, || backup.as_file().sync_all())?;
    // The exclusive final pathname already exists; keep only disarms tempfile cleanup.
    // If the directory barrier fails, the guard removes our copy and the original is untouched.
    #[cfg(unix)]
    crate::commit_timing::io(crate::commit_timing::IoStage::DirSync, || std::fs::File::open(parent)?.sync_all())?;
    let (_file,backup)=backup.keep().map_err(|error|error.error)?;
    Ok(backup)
}

#[cfg(windows)]
fn backup_quarantine(path: &Path) -> std::io::Result<PathBuf> {
    backup_quarantine_with_publish(path, move_file_write_through)
}

// Private publication seam: Linux tests can refuse the Windows barrier without native API effects.
#[cfg(any(windows, test))]
fn backup_quarantine_with_publish(path: &Path, publish: impl FnOnce(&Path, &Path) -> std::io::Result<()>) -> std::io::Result<PathBuf> {
    let parent = path.parent().filter(|p| !p.as_os_str().is_empty()).unwrap_or(Path::new("."));
    // Reserve a unique final name and retain its guard until publication succeeds. The copy is
    // staged separately: merely syncing the final file is not a publication barrier on Windows.
    // Close the reserved destination handle before MoveFileExW replaces it. Native Windows
    // refuses replacement of this open tempfile even with delete sharing (ERROR_ACCESS_DENIED).
    // TempPath retains exclusive-name cleanup without retaining an open file handle.
    let backup = tempfile::Builder::new().prefix("workspace.quarantine-").suffix(".json").tempfile_in(parent)?.into_temp_path();
    let mut staged = tempfile::Builder::new().prefix(".vqro-").tempfile_in(parent)?;
    std::io::copy(&mut std::fs::File::open(path)?, &mut staged)?;
    #[cfg(windows)]
    clear_temporary_attribute(staged.path())?;
    crate::commit_timing::io(crate::commit_timing::IoStage::TempSync, || staged.as_file().sync_all())?;
    crate::commit_timing::io(crate::commit_timing::IoStage::Rename, || publish(staged.path(), &backup))?;
    let backup = backup.keep().map_err(|error| error.error)?;
    Ok(backup)
}

/// In-process durable writer injection for deterministic fault/latency harnesses, not a wire API.
pub type DurableWriter = std::sync::Arc<dyn Fn(&Path, &[u8]) -> Result<(), AtomicWriteError> + Send + Sync>;

pub struct Store {
    rev: u64,
    next_txn: u64,
    entries: std::sync::Arc<Entries>,
    history: std::sync::Arc<History>,
    path: Option<PathBuf>,
    writer: DurableWriter,
    persistence:std::sync::Arc<Persistence>,
    // Copied into dispatched writers: a late replace must fence replacement core startup.
    lifetime:Option<std::sync::Arc<std::fs::File>>,
    recovery:Option<std::sync::Arc<Recovery>>,
}

impl Store {
    pub fn in_memory() -> Store {
        Store { rev: 0, next_txn: 1, entries: std::sync::Arc::new(BTreeMap::new()), history: std::sync::Arc::new(History::default()), path: None, writer: std::sync::Arc::new(write_atomic), persistence:Persistence::new(0), lifetime:None,recovery:None }
    }

    /// Load from a file, or start empty if it does not exist.
    pub fn open(path: PathBuf) -> anyhow::Result<Store> {
        let loaded=history_log::load(&path)?;
        let mut p=loaded.state;
        let quarantined=p.entries.iter().filter(|(_,entry)|entry.depth_quarantined).map(|(key,_)|key.clone()).collect::<Vec<_>>();
        let panel=json!({"kind":"panel","title":"Quarantined view","items":[{"type":"text","style":"warn","text":"Unsafe legacy JSON quarantined. Use recovery commands to repair this view/layout; original data is preserved."}]});
        let mut recovery_view=String::from("vqro-depth-quarantine");
        if quarantined.iter().any(|key|key.starts_with("layout/")) {
            while p.entries.contains_key(&format!("view/{recovery_view}")) {recovery_view.push('-');}
            p.entries.insert(format!("view/{recovery_view}"),std::sync::Arc::new(Entry {version:p.rev.max(1),value:panel.clone(),depth_quarantined:false}));
        }
        for key in &quarantined {
            // Keep dependent healthy layouts/active selections valid, without interpreting an
            // unsafe tree. Only the quarantined declaration becomes a recovery placeholder.
            let replacement=if key.starts_with("view/") {Some(panel.clone())} else if key.starts_with("layout/") {Some(json!({"view":recovery_view}))} else {None};
            if let Some(value)=replacement {let version=p.entries[key].version;p.entries.insert(key.clone(),std::sync::Arc::new(Entry {version,value,depth_quarantined:false}));} else {p.entries.remove(key);}
        }
        let unsafe_history=p.history.depth_quarantined;
        let unsafe_json=!quarantined.is_empty() || unsafe_history>0;
        let mut notes=loaded.notice.into_iter().collect::<Vec<_>>();
        if unsafe_json {
            let keys=quarantined.iter().take(5).map(|key|key.chars().take(120).collect::<String>()).collect::<Vec<_>>().join(", ");
            notes.push(format!("Recovered over-deep JSON: {} entries quarantined ({keys}); {unsafe_history} unsafe undo records disabled. Other entries are unchanged. Repair affected layouts with recovery commands if necessary.",quarantined.len()));
        }
        let recovery=if !notes.is_empty() {
            let note=notes.join(" ");eprintln!("vqro: {note}");
            Some(std::sync::Arc::new(Recovery {info:RecoveryInfo {note,backup:None},preserve_source:loaded.preserve||unsafe_json,backup:Default::default()}))
        } else {p.recovery.map(|info|std::sync::Arc::new(Recovery {info,preserve_source:false,backup:Default::default()}))};
        let persistence=Persistence::new(p.next_txn.max(1)-1);
        persistence.writer.lock().unwrap().history=loaded.log;
        Ok(Store { rev: p.rev, next_txn: p.next_txn.max(1), entries: std::sync::Arc::new(p.entries), history: std::sync::Arc::new(p.history), path: Some(path), writer: std::sync::Arc::new(write_atomic), persistence, lifetime:None,recovery })
    }

    /// Acquire before reading state; blocking writers retain the same process-held lock.
    /// A core start waits up to `STATE_LOCK_WAIT` for a previous holder to let go (see there).
    #[cfg(test)]
    pub(crate) fn open_locked(path:PathBuf) -> anyhow::Result<Store> {
        Self::open_locked_within(path, STATE_LOCK_WAIT)
    }

    #[cfg(test)]
    pub(crate) fn open_locked_within(path:PathBuf, wait:std::time::Duration) -> anyhow::Result<Store> {
        let lock=Self::lock_state_within(&path, wait)?;
        Self::open_with_state_lock(path, lock)
    }

    /// The caller already owns this path's state lock. Keep that fence through recovery
    /// and copy it into every dispatched writer, just as the one-phase constructor did.
    pub(crate) fn open_with_state_lock(path:PathBuf, lock:std::sync::Arc<std::fs::File>) -> anyhow::Result<Store> {
        let mut store=Self::open(path)?;
        store.lifetime=Some(lock);
        Ok(store)
    }

    /// Immediate test probe: never waits. Startup uses the bounded wait instead.
    #[cfg(test)]
    pub(crate) fn lock_state(path:&Path) -> anyhow::Result<std::sync::Arc<std::fs::File>> {
        Self::lock_state_within(path, std::time::Duration::ZERO)
    }

    pub(crate) fn lock_state_within(path:&Path, wait:std::time::Duration) -> anyhow::Result<std::sync::Arc<std::fs::File>> {
        Self::lock_state_within_using(path,wait,std::time::Instant::now,std::thread::sleep)
    }

    // Keep retry/deadline policy testable without a scheduler-dependent stopwatch. Like
    // write_atomic_with_sync, this is private injection, not a new runtime/wire capability.
    fn lock_state_within_using(path:&Path, wait:std::time::Duration, now:impl Fn()->std::time::Instant, mut pause:impl FnMut(std::time::Duration)) -> anyhow::Result<std::sync::Arc<std::fs::File>> {
        let lock=std::fs::OpenOptions::new().read(true).write(true).create(true).truncate(false).open(path.with_file_name(".workspace.lock"))?;
        let deadline=now()+wait;
        loop {
            match lock.try_lock() {
                Ok(()) => return Ok(std::sync::Arc::new(lock)),
                Err(std::fs::TryLockError::WouldBlock) if now()<deadline => pause(std::time::Duration::from_millis(10)),
                Err(error) => return Err(anyhow::anyhow!("workspace state still in use (possibly a late durable write); wait for the previous core to finish, do not replay: {error}")),
            }
        }
    }

    pub(crate) fn release_state(&mut self) { self.lifetime=None; }
    pub(crate) fn durable_context(&self)->(DurableWriter,Option<std::sync::Arc<std::fs::File>>) {(self.writer.clone(),self.lifetime.clone())}
    pub(crate) fn io_owner(&self)->std::sync::Arc<Persistence> {self.persistence.clone()}

    pub(crate) fn set_writer(&mut self, writer: DurableWriter) { self.writer = writer; }

    /// Per-store test seam for the history publisher, distinct from main replacement.
    #[cfg(test)]
    pub(crate) fn set_history_publisher(&mut self,publisher:DurableWriter) {
        self.persistence.writer.lock().unwrap().history_publisher=Some(publisher);
    }

    /// O(1) immutable committed-state copy. Only the serialized committer may persist it.
    pub(crate) fn committed_copy(&self) -> Self {
        Self { rev:self.rev, next_txn:self.next_txn, entries:self.entries.clone(), history:self.history.clone(), path:self.path.clone(), writer:self.writer.clone(), persistence:self.persistence.clone(), lifetime:self.lifetime.clone(),recovery:self.recovery.clone() }
    }

    /// Private workspace candidate. Durable validation is unchanged, but this copy has no
    /// publication path and cannot contend with or write over a committed/deferred image.
    pub(crate) fn staged_copy(&self)->Self {
        let mut candidate=self.committed_copy();
        candidate.path=None;
        candidate.persistence=Persistence::new(self.next_txn.saturating_sub(1));
        candidate
    }

    /// Publish one fully validated group using the original store's IO context. Only the
    /// workspace replacement is adoption; all accepted members share this result.
    pub(crate) fn persist_staged(&mut self,base:&Store)->Result<(),RpcError>{
        self.path=base.path.clone();self.writer=base.writer.clone();self.persistence=base.persistence.clone();
        self.lifetime=base.lifetime.clone();
        self.persistence.healthy()?;
        let Some(path)=self.path.clone() else{return Ok(());};
        let state=Persisted{rev:self.rev,next_txn:self.next_txn,entries:self.entries.as_ref().clone(),history:self.history.as_ref().clone(),recovery:self.recovery.as_ref().map(|r|r.persisted())};
        let writer=self.writer.clone();let recovery=self.recovery.clone();let lifetime=self.lifetime.clone();
        self.persistence.execute(move |order| {
            let _fence=lifetime;let sequence=state.next_txn.saturating_sub(1);
            raw_backup_preflight(&path,recovery.as_ref())?;
            if let Err(error)=history_log::write_workspace(&path,&state,order,&writer,recovery.as_ref()) {
                if error.renamed {order.published=sequence;return Err(RpcError::new("durability_unconfirmed",format!("workspace group adopted after replacement, durability unconfirmed: {error}; do not replay")));}
                return Err(RpcError::new("io",format!("workspace group not persisted: {error}")));
            }
            order.published=sequence;order.confirmed=sequence;Ok(())
        })?
    }

    pub(crate) fn transaction(&self, id:u64) -> Option<&Txn> { self.history.txns.iter().find(|t| t.id == id).map(|txn|txn.as_ref()) }
    pub(crate) fn revert_bytes(&self,id:u64)->Option<usize> {self.transaction(id).map(|txn|txn.revert_bytes)}
    pub fn history_bytes(&self)->usize {self.history.bytes}

    pub(crate) fn latest_txn_matching(&self, predicate: impl Fn(&Txn) -> bool) -> Option<u64> {
        self.history.txns.iter().rev().find(|txn| predicate(txn)).map(|txn| txn.id)
    }

    pub(crate) fn is_pristine(&self)->bool {self.rev==0 && self.next_txn==1 && self.entries.is_empty() && self.history.txns.is_empty()}

    pub fn entries(&self) -> &Entries {
        &self.entries
    }

    pub(crate) fn shared_entries(&self)->std::sync::Arc<Entries> {self.entries.clone()}

    pub fn admission_notice(&self) -> Option<&'static str> {Self::entries_notice(&self.entries)}
    pub(crate) fn recovery_notice(&self)->Option<String> {self.recovery.as_ref().map(|recovery| {
        let info=recovery.persisted();match info.backup {Some(path)=>format!("{} Raw source backup: {}",info.note,path.display()),None=>format!("{} Original workspace retained; a raw quarantine backup is required before the next write.",info.note)}
    })}

    pub(crate) fn entries_notice(entries:&Entries)->Option<&'static str> {
        (crate::limits::encoded_bytes(entries) > crate::limits::WORKSPACE_BYTES ||
            entries.iter().any(|item| crate::limits::encoded_bytes(&item) > crate::limits::ENTRY_BYTES))
            .then_some("Legacy workspace exceeds current size limits; it remains loaded. Revert/delete/shrink state to recover.")
    }

    pub fn get(&self, key: &str) -> Option<&Entry> {
        self.entries.get(key).map(|entry|entry.as_ref())
    }

    pub fn history(&self, limit: usize) -> Vec<std::sync::Arc<Txn>> {
        self.history.txns.iter().rev().take(limit).cloned().collect()
    }

    /// Validate and durably apply a transaction. See the module header for the post-rename
    /// `durability_unconfirmed` exception: the transaction is adopted, not safe to retry.
    pub fn apply(&mut self, author: &str, note: Option<String>, ops: Vec<Op>) -> Result<std::sync::Arc<Txn>, RpcError> {
        self.apply_attributed(author, None, note, ops)
    }

    pub fn apply_attributed(&mut self, author: &str, on_behalf_of: Option<&str>, note: Option<String>, ops: Vec<Op>) -> Result<std::sync::Arc<Txn>, RpcError> {
        self.apply_context(author,on_behalf_of,crate::principal::Attribution::default(),note,ops)
    }

    pub fn apply_context(&mut self, author:&str, on_behalf_of:Option<&str>, attribution:crate::principal::Attribution, note:Option<String>, ops:Vec<Op>)->Result<std::sync::Arc<Txn>,RpcError> {
        self.apply_inner(author,on_behalf_of,attribution,note,None,ops)
    }

    pub(crate) fn apply_deferred_context(&mut self,author:&str,on_behalf_of:Option<&str>,attribution:crate::principal::Attribution,note:Option<String>,ops:Vec<Op>)->Result<std::sync::Arc<Txn>,RpcError> {
        self.persistence.healthy()?;
        self.apply_with_writer(author,on_behalf_of,note,None,ops,&attribution,false,|_,_|unreachable!("deferred adoption does not write"))
    }

    fn apply_inner(&mut self, author: &str, on_behalf_of: Option<&str>, attribution:crate::principal::Attribution, note: Option<String>, reverts: Option<u64>, ops: Vec<Op>) -> Result<std::sync::Arc<Txn>, RpcError> {
        self.persistence.healthy()?;
        let lane=self.persistence.clone();let writer=self.writer.clone();
        let recovery=self.recovery.clone();let lifetime=self.lifetime.clone();
        self.apply_with_writer(author,on_behalf_of,note,reverts,ops,&attribution,true,move |path,candidate| {
            let path=path.to_owned();
            lane.execute(move |order| {
                let _fence=lifetime;let sequence=candidate.next_txn.saturating_sub(1);
                let result=raw_backup_preflight(&path,recovery.as_ref()).and_then(|()| {
                    history_log::write_workspace(&path,&candidate,order,&writer,recovery.as_ref()).map_err(|error| {
                        if !error.renamed {return RpcError::new("io",format!("could not persist workspace: {error}"));}
                        let mut error=RpcError::new("durability_unconfirmed",format!("workspace transaction {sequence} adopted after rename, but durability is unconfirmed: {error}; do not replay"));
                        error.data.as_mut().unwrap()["txn"]=sequence.into();error
                    })
                });
                if result.is_ok() || result.as_ref().is_err_and(|error|error.kind()=="durability_unconfirmed") {order.published=sequence;}
                if result.is_ok() {order.confirmed=sequence;}
                (candidate,result)
            })
        })
    }

    fn apply_with_writer(
        &mut self, author: &str, on_behalf_of: Option<&str>, note: Option<String>, reverts: Option<u64>, ops: Vec<Op>, attribution:&crate::principal::Attribution, persist:bool,
        write: impl FnOnce(&Path,Persisted)->Result<(Persisted,Result<(),RpcError>),RpcError>,
    ) -> Result<std::sync::Arc<Txn>, RpcError> {
        validate_note(note.as_deref())?;
        if ops.is_empty() {
            return Err(RpcError::invalid("empty transaction"));
        }
        // Undo keys are immutable backing custody, not public input to reinterpret through
        // today's aliases. Final namespace validation below still applies to the candidate.
        let ops = if reverts.is_none() {
            crate::extension_names::Index::read(&self.entries).unwrap_or_default().normalize(ops)?
        } else { ops };
        let mut next = self.entries.as_ref().clone();
        let mut rev = self.rev;
        let mut touched: BTreeMap<String, Option<SharedEntry>> = BTreeMap::new();
        for op in ops {
            let (key, expect) = match &op {
                Op::Set { key, expect, .. } | Op::Delete { key, expect } => (key.clone(), *expect),
            };
            if crate::operational::protected_key(&key) {return Err(RpcError::new("forbidden","protected operational keys cannot be changed by workspace writes or reverts"));}
            let current = next.get(&key).map(|e| e.version).unwrap_or(0);
            if let Some(want) = expect {
                if want != current {
                    return Err(RpcError::new("conflict", format!("{key} is at version {current}, expected {want}")));
                }
            }
            touched.entry(key.clone()).or_insert_with(|| self.entries.get(&key).cloned());
            match op {
                Op::Set { value, .. } => {
                    validate_entry(&key, &value)?;
                    rev += 1;
                    next.insert(key, std::sync::Arc::new(Entry { version: rev, value,depth_quarantined:false }));
                }
                Op::Delete { .. } => {
                    next.remove(&key);
                }
            }
        }
        validate_references(&next)?;
        crate::extension_names::Index::validate_transition(&self.entries,&next)?;
        // Both lanes validate the same candidate, but identity/lifecycle state must
        // never be acknowledged with only an expendable view-state persistence promise.
        if !persist && touched.keys().any(|key|key==crate::extension_names::KEY||key.starts_with("extension/")) {
            return Err(RpcError::invalid("deferred durability is only for view state; extension declarations and names are always durable"));
        }
        // Old oversized state remains loadable and shrinkable. Limits reject growth, never
        // block deletion/revert that reduces a legacy violation.
        for (key, entry) in &next {
            let bytes = crate::limits::encoded_bytes(&(key, entry));
            if bytes > crate::limits::ENTRY_BYTES {
                let previous = self.entries.get(key).map(|old| crate::limits::encoded_bytes(&(key, old))).unwrap_or(0);
                if bytes > previous { return Err(crate::limits::too_large("workspace entry", bytes, crate::limits::ENTRY_BYTES)); }
            }
        }
        let bytes = crate::limits::encoded_bytes(&next);
        if bytes > crate::limits::WORKSPACE_BYTES && bytes > crate::limits::encoded_bytes(self.entries.as_ref()) {
            return Err(crate::limits::too_large("workspace entries", bytes, crate::limits::WORKSPACE_BYTES));
        }

        let changes: Vec<Change> = touched
            .into_iter()
            .map(|(key, before)| Change { after_version: next.get(&key).map(|entry|entry.version), key, before })
            .filter(|change| change.before.as_ref().map(|entry|entry.version) != change.after_version)
            .collect();
        let txn = retained_txn(Txn { id: self.next_txn, author: author.to_string(), attribution:attribution.clone().recorded(), on_behalf_of:on_behalf_of.map(String::from), at_ms: now_ms(), note, reverts, changes, undoable:true, encoded_bytes:0, revert_bytes:0,depth_quarantined:false },false)?;
        let mut candidate = Persisted { rev, next_txn: self.next_txn + 1, entries: next, history: self.history.as_ref().clone(),recovery:self.recovery.as_ref().map(|r|r.persisted()) };
        candidate.history.push(txn.clone());
        let mut uncertain = None;
        if let (true,Some(path)) = (persist,&self.path) {
            let (returned,result)=write(path,candidate)?;candidate=returned;
            if let Err(error)=result {
                if error.kind()!="durability_unconfirmed" {return Err(error);}
                uncertain=Some(error);
            }
        }
        self.rev = candidate.rev;
        self.next_txn = candidate.next_txn;
        self.entries = std::sync::Arc::new(candidate.entries);
        self.history = std::sync::Arc::new(candidate.history);
        match uncertain {
            Some(err) => Err(err),
            None => Ok(txn),
        }
    }

    /// Undo a transaction with a new one. Fails with `conflict` if any entry it touched has changed since.
    pub fn revert(&mut self, author: &str, txn_id: u64) -> Result<std::sync::Arc<Txn>, RpcError> {
        self.revert_attributed(author, None, txn_id)
    }

    pub fn revert_attributed(&mut self, author: &str, on_behalf_of: Option<&str>, txn_id: u64) -> Result<std::sync::Arc<Txn>, RpcError> {
        self.revert_context(author,on_behalf_of,crate::principal::Attribution::default(),txn_id)
    }

    pub fn revert_context(&mut self, author:&str, on_behalf_of:Option<&str>, attribution:crate::principal::Attribution, txn_id:u64)->Result<std::sync::Arc<Txn>,RpcError> {
        let txn = self
            .history.txns
            .iter()
            .find(|t| t.id == txn_id)
            .cloned()
            .ok_or_else(|| RpcError::new("not_found", format!("no transaction {txn_id} in history")))?;
        if !txn.undoable {
            let mut error=RpcError::new("unavailable",format!("transaction {txn_id} exceeds the undo history byte horizon; undo data not retained"));
            let data=error.data.as_mut().unwrap();
            data["outcome"]=json!("rejected");data["txn"]=json!(txn_id);data["undoable"]=json!(false);
            return Err(error);
        }
        let mut ops = Vec::new();
        for c in &txn.changes {
            let expect = Some(c.after_version.unwrap_or(0));
            ops.push(match &c.before {
                Some(b) => Op::Set { key: c.key.clone(), value: b.value.clone(), expect },
                None => Op::Delete { key: c.key.clone(), expect },
            });
        }
        if ops.is_empty() {
            return Err(RpcError::invalid(format!("transaction {txn_id} changed nothing")));
        }
        self.apply_inner(author, on_behalf_of, attribution, Some(format!("revert {txn_id}")), Some(txn_id), ops)
    }
}

/// `renamed` distinguishes a clean failure from an already-visible replacement whose durability
/// could not be confirmed. Never roll back memory or replay a write in the latter case.
#[derive(Debug)]
pub struct AtomicWriteError {
    pub renamed: bool,
    source: std::io::Error,
}

impl From<std::io::Error> for AtomicWriteError {
    fn from(source: std::io::Error) -> Self {
        Self { renamed: false, source }
    }
}

impl std::fmt::Display for AtomicWriteError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        self.source.fmt(f)
    }
}

impl std::error::Error for AtomicWriteError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        Some(&self.source)
    }
}

/// Provision state directories durably too: syncing a file's containing directory alone cannot
/// make a newly created ancestor's name survive a crash.
pub fn create_dir_all_durable(path: &Path) -> std::io::Result<()> {
    if path.is_dir() {
        return Ok(());
    }
    let parent = path.parent().filter(|p| !p.as_os_str().is_empty()).unwrap_or_else(|| Path::new("."));
    create_dir_all_durable(parent)?;
    match std::fs::create_dir(path) {
        Ok(()) => {}
        Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists && path.is_dir() => {}
        Err(e) => return Err(e),
    }
    #[cfg(unix)]
    {
        crate::commit_timing::io(crate::commit_timing::IoStage::DirSync, || std::fs::File::open(path)?.sync_all())?;
        crate::commit_timing::io(crate::commit_timing::IoStage::DirSync, || std::fs::File::open(parent)?.sync_all())
    }
    // Windows has no directory fsync; file publication uses a write-through move below.
    #[cfg(windows)]
    { Ok(()) }
}

#[cfg(unix)]
pub fn write_atomic(path: &Path, bytes: &[u8]) -> Result<(), AtomicWriteError> {
    write_atomic_with_sync(path, bytes, |dir| dir.sync_all())
}

#[cfg(unix)]
fn write_atomic_with_sync(path: &Path, bytes: &[u8], sync_dir: impl FnOnce(&std::fs::File) -> std::io::Result<()>) -> Result<(), AtomicWriteError> {
    write_atomic_with_syncs(path, bytes, |file| file.sync_all(), sync_dir)
}

/// In-process IO-stage injection for deterministic persistence tests, not a wire option.
#[cfg(unix)]
pub fn write_atomic_with_file_sync(path:&Path, bytes:&[u8], sync_file:impl FnOnce(&std::fs::File)->std::io::Result<()>) -> Result<(),AtomicWriteError> {
    write_atomic_with_syncs(path, bytes, sync_file, |dir| dir.sync_all())
}

#[cfg(unix)]
fn write_atomic_with_syncs(path:&Path, bytes:&[u8], sync_file:impl FnOnce(&std::fs::File)->std::io::Result<()>, sync_dir:impl FnOnce(&std::fs::File)->std::io::Result<()>) -> Result<(),AtomicWriteError> {
    let dir = path.parent().filter(|p| !p.as_os_str().is_empty()).unwrap_or_else(|| Path::new("."));
    create_dir_all_durable(dir)?;
    let directory = std::fs::File::open(dir)?;
    // Exclusive, randomly named files in the destination directory. The guard removes only our
    // own temp on any pre-rename failure, never another writer's file or a fixed `.tmp` path.
    let mut tmp = tempfile::Builder::new().prefix(".vqro-").tempfile_in(dir)?;
    tmp.write_all(bytes)?;
    crate::commit_timing::io(crate::commit_timing::IoStage::TempSync, || sync_file(tmp.as_file()))?;
    crate::commit_timing::io(crate::commit_timing::IoStage::Rename, || tmp.persist(path).map_err(|e| e.error))?;
    crate::commit_timing::io(crate::commit_timing::IoStage::DirSync, || sync_dir(&directory))
        .map_err(|source| AtomicWriteError { renamed: true, source })
}

#[cfg(windows)]
pub fn write_atomic(path: &Path, bytes: &[u8]) -> Result<(), AtomicWriteError> {
    let dir = path.parent().filter(|p| !p.as_os_str().is_empty()).unwrap_or_else(|| Path::new("."));
    create_dir_all_durable(dir)?;
    let mut tmp = tempfile::Builder::new().prefix(".vqro-").tempfile_in(dir)?;
    tmp.write_all(bytes)?;
    clear_temporary_attribute(tmp.path())?;
    crate::commit_timing::io(crate::commit_timing::IoStage::TempSync, || tmp.as_file().sync_all())?;
    // Retain the cleanup guard until the move succeeds. No fallible operation follows adoption.
    crate::commit_timing::io(crate::commit_timing::IoStage::Rename, || move_file_write_through(tmp.path(), path))?;
    Ok(())
}

#[cfg(windows)]
fn windows_file_path(path: &Path) -> std::io::Result<Vec<u16>> {
    use std::os::windows::ffi::OsStrExt;
    let mut value: Vec<u16> = path.as_os_str().encode_wide().collect();
    if value.contains(&0) { return Err(std::io::Error::new(std::io::ErrorKind::InvalidInput, "file path contains NUL")); }
    value.push(0);
    Ok(value)
}

#[cfg(windows)]
fn clear_temporary_attribute(path: &Path) -> std::io::Result<()> {
    use windows_sys::Win32::Storage::FileSystem::{SetFileAttributesW, FILE_ATTRIBUTE_NORMAL};
    let path = windows_file_path(path)?;
    // Match tempfile's persist/keep: a published file must no longer be marked temporary.
    // SAFETY: path is a live NUL-terminated UTF-16 buffer for our exclusive tempfile.
    if unsafe { SetFileAttributesW(path.as_ptr(), FILE_ATTRIBUTE_NORMAL) } == 0 {
        return Err(std::io::Error::last_os_error());
    }
    Ok(())
}

#[cfg(windows)]
fn move_file_write_through(source: &Path, destination: &Path) -> std::io::Result<()> {
    use windows_sys::Win32::Storage::FileSystem::{MoveFileExW, MOVEFILE_REPLACE_EXISTING, MOVEFILE_WRITE_THROUGH};
    let source = windows_file_path(source)?;
    let destination = windows_file_path(destination)?;
    retry_windows_replace(|| {
        // SAFETY: both buffers are live, NUL-terminated UTF-16 paths. No delayed or cross-volume move.
        // WRITE_THROUGH does not return until the file is moved on disk (Microsoft MoveFileExW docs).
        let moved = unsafe { MoveFileExW(source.as_ptr(), destination.as_ptr(), MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH) };
        if moved == 0 { return Err(std::io::Error::last_os_error()); }
        Ok(())
    }, std::thread::sleep)
}

// Private syscall/wait seam: retry only a refused namespace operation, not a transaction or input.
#[cfg(any(windows,test))]
fn retry_windows_replace(mut replace: impl FnMut() -> std::io::Result<()>, mut pause: impl FnMut(std::time::Duration)) -> std::io::Result<()> {
    // Win32 system error codes: ERROR_ACCESS_DENIED=5, ERROR_SHARING_VIOLATION=32.
    // https://learn.microsoft.com/en-us/windows/win32/debug/system-error-codes--0-499-
    let mut backoff = [10, 20, 40, 80, 160, 320, 370].into_iter(); // 1 s total scheduled sleep
    loop {
        match replace() {
            Ok(()) => return Ok(()),
            Err(error) => {
                if !matches!(error.raw_os_error(), Some(5 | 32)) { return Err(error); }
                let Some(delay) = backoff.next() else { return Err(error); };
                pause(std::time::Duration::from_millis(delay));
            }
        }
    }
}

pub fn now_ms() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_millis() as u64).unwrap_or(0)
}

fn invalid(key: &str, why: &str) -> RpcError {
    RpcError::invalid(format!("{key}: {why}"))
}

fn validate_entry(key: &str, v: &Value) -> Result<(), RpcError> {
    crate::limits::json_depth(v,crate::limits::JSON_DEPTH)?;
    let (ns, name) = key.split_once('/').ok_or_else(|| invalid(key, "keys look like <namespace>/<name>"))?;
    if name.is_empty() {
        return Err(invalid(key, "empty name"));
    }
    match ns {
        "view" => {
            let kind = v.get("kind").and_then(|k| k.as_str()).ok_or_else(|| invalid(key, "a view needs a string `kind`"))?;
            if kind == "terminal" && v.get("resource").and_then(|r| r.as_str()).is_none() {
                return Err(invalid(key, "a terminal view needs a string `resource`"));
            }
            if kind == "panel" {
                crate::panel_contract::validate(v)?;
                if let Some(items) = v.get("items") {
                    let items = items.as_array().ok_or_else(|| invalid(key, "`items` must be an array"))?;
                    for it in items {
                        if it.get("text").and_then(|t| t.as_str()).is_none() {
                            return Err(invalid(key, "every panel item needs a string `text`"));
                        }
                    }
                }
            }
        }
        "layout" => validate_node(key, v, 0)?,
        "binding" => {
            let k = v.get("key").and_then(|k| k.as_str()).unwrap_or("");
            if k.is_empty() || v.get("command").and_then(|c| c.as_str()).is_none() {
                return Err(invalid(key, "a binding needs `key` and `command` strings"));
            }
        }
        "menu" => {
            for f in ["where", "label", "command"] {
                if v.get(f).and_then(|x| x.as_str()).is_none() {
                    return Err(invalid(key, "a menu item needs `where`, `label` and `command` strings"));
                }
            }
        }
        "extension" => {
            let argv = v.get("argv").and_then(|a| a.as_array()).ok_or_else(|| invalid(key, "an extension needs an `argv` array"))?;
            if argv.is_empty() || !argv.iter().all(|a| a.is_string()) {
                return Err(invalid(key, "`argv` must be a non-empty array of strings"));
            }
            if let Some(e) = v.get("enabled") {
                if !e.is_boolean() {
                    return Err(invalid(key, "`enabled` must be a boolean"));
                }
            }
        }
        "workspace" => {
            if name == "active" && v.get("layout").and_then(|l| l.as_str()).is_none() {
                return Err(invalid(key, "needs a `layout` string"));
            }
        }
        "doc" => {}
        _ => return Err(invalid(key, "unknown namespace (view, layout, binding, menu, extension, workspace, doc)")),
    }
    Ok(())
}

fn validate_node(key: &str, n: &Value, depth: usize) -> Result<(), RpcError> {
    if depth > 32 {
        return Err(invalid(key, "layout is nested too deeply"));
    }
    if stack::is_stack(n) { stack::validate(key, n)?; }
    if n.get("view").and_then(|v| v.as_str()).is_some() {
        return Ok(());
    }
    if let Some(dir) = n.get("split") {
        if dir != "h" && dir != "v" {
            return Err(invalid(key, "`split` is \"h\" or \"v\""));
        }
        let children = n.get("children").and_then(|c| c.as_array()).ok_or_else(|| invalid(key, "a split needs `children`"))?;
        if children.is_empty() {
            return Err(invalid(key, "a split needs at least one child"));
        }
        if let Some(sizes) = n.get("sizes") {
            let ok = sizes.as_array().map(|s| s.len() == children.len() && s.iter().all(|x| {
                x.as_u64().is_some() || x.as_object().is_some_and(|o| {
                    o.len() == 1 && o.get("cells").and_then(Value::as_u64).is_some_and(|n| (1..=65535).contains(&n))
                })
            })).unwrap_or(false);
            if !ok {
                return Err(invalid(key, "`sizes` needs one integer weight or exact {cells: 1..65535} per child"));
            }
        }
        if let Some(resize) = n.get("resize") {
            if !resize.as_object().is_some_and(|o| o.len() == 1 && o.get("command").and_then(Value::as_str).is_some_and(|s| !s.is_empty())) {
                return Err(invalid(key, "`resize` must be exactly {command: nonempty string}"));
            }
        }
        return children.iter().try_for_each(|c| validate_node(key, c, depth + 1));
    }
    if let Some(tabs) = n.get("tabs") {
        let tabs = tabs.as_array().ok_or_else(|| invalid(key, "`tabs` must be an array"))?;
        if tabs.is_empty() {
            return Err(invalid(key, "`tabs` needs at least one tab"));
        }
        for t in tabs {
            let node = t.get("node").ok_or_else(|| invalid(key, "every tab needs a `node`"))?;
            validate_node(key, node, depth + 1)?;
        }
        return Ok(());
    }
    Err(invalid(key, "a layout node is {view}, {split, children} or {tabs}"))
}

/// Cross-entry consistency: layouts only reference existing views, the active layout exists.
fn validate_references(entries: &Entries) -> Result<(), RpcError> {
    let mut stack_ids = std::collections::HashSet::new();
    for (key, e) in entries.range("layout/".to_string()..) {
        if !key.starts_with("layout/") {
            break;
        }
        if !stack::unique_ids(&e.value, &mut stack_ids) {
            return Err(invalid(key, "Stack ids must be unique across workspace layouts"));
        }
        let mut views = Vec::new();
        collect_views(&e.value, &mut views);
        for v in views {
            if !entries.contains_key(&format!("view/{v}")) {
                return Err(invalid(key, &format!("references missing view `{v}`")));
            }
        }
    }
    if let Some(active) = entries.get("workspace/active") {
        let name = active.value.get("layout").and_then(|l| l.as_str()).unwrap_or("");
        if !entries.contains_key(&format!("layout/{name}")) {
            return Err(invalid("workspace/active", &format!("layout `{name}` does not exist")));
        }
    }
    Ok(())
}

/// The first actual tab group, skipping Stack containers but traversing their children.
pub fn first_tabs_mut(n: &mut Value) -> Option<&mut Value> {
    if n.get("tabs").is_some() && !stack::is_stack(n) { return Some(n); }
    if n.get("tabs").is_some() {
        for entry in n.get_mut("tabs")?.as_array_mut()? {
            if let Some(t) = first_tabs_mut(entry.get_mut("node")?) { return Some(t); }
        }
    } else if let Some(children) = n.get_mut("children").and_then(Value::as_array_mut) {
        for child in children {
            if let Some(t) = first_tabs_mut(child) { return Some(t); }
        }
    }
    None
}

pub fn collect_views(n: &Value, out: &mut Vec<String>) {
    if let Some(v) = n.get("view").and_then(|v| v.as_str()) {
        out.push(v.to_string());
    }
    if let Some(children) = n.get("children").and_then(|c| c.as_array()) {
        children.iter().for_each(|c| collect_views(c, out));
    }
    if let Some(tabs) = n.get("tabs").and_then(|t| t.as_array()) {
        tabs.iter().filter_map(|t| t.get("node")).for_each(|c| collect_views(c, out));
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn set(key: &str, value: Value) -> Op {
        Op::Set { key: key.into(), value, expect: None }
    }

    #[test]
    fn recovery_backup_precedes_write_and_survives_a_discarded_writer_snapshot() {
        let root=tempfile::tempdir().unwrap();let path=root.path().join("workspace.json");
        let original=format!(r#"{{"rev":2,"next_txn":2,"entries":{{"doc/deep":{{"version":2,"value":{}0{}}}}},"history":[]}}"#,"[".repeat(123),"]".repeat(123));
        std::fs::write(&path,&original).unwrap();let mut store=Store::open(path.clone()).unwrap();
        let mut no_backup=store.committed_copy();no_backup.path=Some(root.path().join("missing/workspace.json"));
        no_backup.writer=std::sync::Arc::new(|_,_|panic!("writer reached without raw source backup"));
        let error=no_backup.apply("user",None,vec![set("doc/new",json!(1))]).unwrap_err();assert_eq!(error.data.unwrap()["outcome"],"rejected");
        assert_eq!(std::fs::read_to_string(&path).unwrap(),original);
        let mut failed=store.committed_copy();
        failed.writer=std::sync::Arc::new(|_,_|Err(AtomicWriteError {renamed:false,source:std::io::Error::other("injected pre-rename failure")}));
        assert!(failed.apply("user",None,vec![set("doc/new",json!(1))]).is_err());
        assert_eq!(std::fs::read_to_string(&path).unwrap(),original);drop(failed);
        store.apply("user",None,vec![set("doc/new",json!(2))]).unwrap();
        let backups=std::fs::read_dir(root.path()).unwrap().filter_map(|entry|{let path=entry.unwrap().path();path.file_name().unwrap().to_string_lossy().starts_with("workspace.quarantine-").then_some(path)}).collect::<Vec<_>>();
        assert_eq!(backups.len(),1,"discarded commits do not recopy the same raw original");assert_eq!(std::fs::read_to_string(&backups[0]).unwrap(),original);
    }

    #[test]
    fn replacement_core_is_fenced_until_dispatched_writer_snapshot_drops() {
        let root=tempfile::tempdir().unwrap();let path=root.path().join("workspace.json");
        let store=Store::open_locked(path.clone()).unwrap();
        let writer=store.committed_copy();drop(store);
        assert!(Store::open_locked_within(path.clone(),std::time::Duration::ZERO).is_err(),"a late old writer must fence replacement startup");
        drop(writer);
        // A child forked meanwhile (other tests spawn) may share the flock until its exec:
        // open_locked's bounded wait covers that window.
        Store::open_locked(path.clone()).expect("the lock is free once the last writer handle drops");
    }

    #[test]
    fn a_starting_core_waits_out_a_briefly_shared_lock_but_not_a_held_one() {
        // Regression for the recurring "workspace state still in use" test flake: a forked child
        // shares the lock until its exec; the replacement must wait for it, not fail at once.
        let root=tempfile::tempdir().unwrap();let path=root.path().join("workspace.json");
        let old=Store::open_locked(path.clone()).unwrap();
        let fence=std::sync::Arc::downgrade(old.lifetime.as_ref().unwrap());
        // A fork inherits the OS descriptor, not another owner of the writer's Arc.
        let mut shared=Some(old.lifetime.as_ref().unwrap().try_clone().unwrap());
        drop(old);
        assert!(fence.upgrade().is_none(),"all writer lifetime owners have gone");
        assert!(Store::lock_state(&path).is_err(),"a shared descriptor can still retain the OS lock");
        let mut retries=0;
        let replacement=Store::lock_state_within_using(&path,STATE_LOCK_WAIT,std::time::Instant::now,|delay| {
            retries+=1;
            // Release only after a real failed lock attempt. No sleep can stand in for this order.
            if shared.is_some() { drop(shared.take()); } else { std::thread::sleep(delay); }
        }).unwrap();
        assert!(retries>=1,"startup must retry a held lock instead of reporting success or failing immediately");
        // A held lock expires by its configured deadline, not a loaded host's wall-clock pace.
        let base=std::time::Instant::now();let elapsed=std::cell::Cell::new(std::time::Duration::ZERO);let pauses=std::cell::Cell::new(0);
        assert!(Store::lock_state_within_using(&path,std::time::Duration::from_millis(200),||base+elapsed.get(),|delay| {
            pauses.set(pauses.get()+1);assert!(pauses.get()<=20,"lock retry work exceeded the deadline");elapsed.set(elapsed.get()+delay);
        }).is_err());
        assert_eq!(elapsed.get(),std::time::Duration::from_millis(200));assert_eq!(pauses.get(),20);
        assert!(Store::lock_state_within_using(&path,std::time::Duration::ZERO,std::time::Instant::now,|_|panic!("zero-wait probe must never pause")).is_err());
        assert!(Store::lock_state(&path).is_err());
        drop(replacement);
        // Concurrent test forks can briefly inherit the fd until exec; use the real startup retry.
        Store::open_locked(path).expect("released lock permits replacement startup");
    }

    #[test]
    fn transaction_is_all_or_nothing() {
        let mut s = Store::in_memory();
        let err = s
            .apply("t", None, vec![set("view/a", json!({"kind": "panel"})), set("layout/main", json!({"view": "missing"}))])
            .unwrap_err();
        assert_eq!(err.kind(), "invalid");
        assert!(s.entries().is_empty(), "nothing applied");
    }

    #[test]
    fn compare_and_set() {
        let mut s = Store::in_memory();
        s.apply("t", None, vec![Op::Set { key: "doc/x/y".into(), value: json!(1), expect: Some(0) }]).unwrap();
        let v = s.get("doc/x/y").unwrap().version;
        let err = s.apply("t", None, vec![Op::Set { key: "doc/x/y".into(), value: json!(2), expect: Some(v + 1) }]).unwrap_err();
        assert_eq!(err.kind(), "conflict");
        s.apply("t", None, vec![Op::Set { key: "doc/x/y".into(), value: json!(2), expect: Some(v) }]).unwrap();
        assert_eq!(s.get("doc/x/y").unwrap().value, json!(2));
    }

    #[test]
    fn cannot_delete_a_view_a_layout_uses() {
        let mut s = Store::in_memory();
        s.apply("t", None, vec![set("view/a", json!({"kind": "panel"})), set("layout/main", json!({"view": "a"}))]).unwrap();
        let err = s.apply("t", None, vec![Op::Delete { key: "view/a".into(), expect: None }]).unwrap_err();
        assert_eq!(err.kind(), "invalid");
    }

    #[test]
    fn revert_restores_and_detects_conflicts() {
        let mut s = Store::in_memory();
        s.apply("human", None, vec![set("view/a", json!({"kind": "panel", "title": "one"}))]).unwrap();
        let t2 = s.apply("agent", None, vec![set("view/a", json!({"kind": "panel", "title": "two"})), set("view/b", json!({"kind": "panel"}))]).unwrap();
        let r = s.revert("human", t2.id).unwrap();
        assert_eq!(r.reverts, Some(t2.id));
        assert_eq!(s.get("view/a").unwrap().value["title"], "one");
        assert!(s.get("view/b").is_none());
        // Reverting again conflicts: the entries moved on.
        assert_eq!(s.revert("human", t2.id).unwrap_err().kind(), "conflict");
    }

    #[test]
    fn failed_write_leaves_everything_unchanged_and_can_retry() {
        let dir = tempfile::tempdir().unwrap();
        let parent = dir.path().join("state");
        std::fs::create_dir(&parent).unwrap();
        let path = parent.join("ws.json");
        let mut s = Store::open(path.clone()).unwrap();
        s.apply("t", None, vec![set("doc/a/b", json!(1))]).unwrap();
        let before_entries = s.entries.clone();
        let before_history = serde_json::to_value(s.history.as_ref()).unwrap();
        let (rev, next_txn) = (s.rev, s.next_txn);
        let saved = dir.path().join("saved");
        std::fs::rename(&parent, &saved).unwrap();
        std::fs::write(&parent, b"not a directory").unwrap();

        let err = s.apply("t", None, vec![set("doc/a/b", json!(2))]).unwrap_err();
        assert_eq!(err.kind(), "io");
        assert_eq!(s.entries, before_entries);
        assert_eq!(serde_json::to_value(s.history.as_ref()).unwrap(), before_history);
        assert_eq!((s.rev, s.next_txn), (rev, next_txn));

        std::fs::remove_file(&parent).unwrap();
        std::fs::rename(saved, &parent).unwrap();
        let txn = s.apply("t", None, vec![set("doc/a/b", json!(2))]).unwrap();
        assert_eq!(txn.id, next_txn);
        assert_eq!(s.get("doc/a/b").unwrap().version, rev + 1);
        assert_eq!(Store::open(path).unwrap().entries, s.entries);
    }

    #[cfg(unix)]
    #[test]
    fn directory_sync_failure_adopts_candidate_and_reports_uncertainty() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("ws.json");
        let mut s = Store::open(path.clone()).unwrap();
        let first=std::sync::atomic::AtomicBool::new(true);
        s.set_writer(std::sync::Arc::new(move |path,bytes| {
            if first.swap(false,std::sync::atomic::Ordering::SeqCst) {
                write_atomic_with_sync(path,bytes, |_|Err(std::io::Error::other("injected directory sync failure")))
            }else{write_atomic(path,bytes)}
        }));
        let err=s.apply("t",None,vec![set("doc/a/b",json!(1))]).unwrap_err();
        assert_eq!(err.kind(), "durability_unconfirmed");
        assert_eq!(err.data.as_ref().unwrap()["txn"], 1);
        assert_eq!((s.rev, s.next_txn), (1, 2));
        assert_eq!(s.history(10).len(), 1);
        assert_eq!(Store::open(path).unwrap().entries, s.entries);
        assert_eq!(std::fs::read_dir(dir.path()).unwrap().count(), 2, "only workspace and committed history; no stale temp after rename");
        let mut core = crate::core::Core::new(s, None, dir.path().join("unused.sock"), false).unwrap();
        assert_eq!(core.finish_txn(Err(err)).unwrap_err().kind(), "durability_unconfirmed");
        let events = core.events_since(0).unwrap();
        assert_eq!(events.len(), 1);
        assert_eq!(events[0]["type"], "entries");
        assert_eq!(events[0]["data"]["txn"], 1);
        let txn = core.store.apply("t", None, vec![set("doc/a/b", json!(2))]).unwrap();
        assert_eq!(txn.id, 2);
    }

    #[test]
    fn atomic_writer_cleans_failed_temps_without_touching_other_files() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("ws.json");
        std::fs::create_dir(&path).unwrap(); // rename cannot replace a directory with a file
        let legacy = path.with_extension("tmp");
        std::fs::write(&legacy, b"not ours").unwrap();
        let err = write_atomic(&path, b"candidate").unwrap_err();
        assert!(!err.renamed);
        assert!(path.is_dir());
        assert_eq!(std::fs::read(&legacy).unwrap(), b"not ours");
        assert_eq!(std::fs::read_dir(dir.path()).unwrap().count(), 2, "our failed temp was removed");
        std::fs::remove_dir(&path).unwrap();
        write_atomic(&path, b"committed").unwrap();
        assert_eq!(std::fs::read(path).unwrap(), b"committed");
        assert_eq!(std::fs::read(legacy).unwrap(), b"not ours");
    }

    #[test]
    fn quarantine_backup_requires_publication_barrier_before_original_replacement() {
        let dir = tempfile::tempdir().unwrap();
        let original = dir.path().join("workspace.json");
        let raw = b"raw unsafe state, not a sanitized re-encoding";
        std::fs::write(&original, raw).unwrap();
        let error = backup_quarantine_with_publish(&original, |staged, destination| {
            assert_ne!(staged, destination, "syncing the final name alone is not publication");
            #[cfg(windows)]
            {
                use std::os::windows::fs::OpenOptionsExt;
                // The reservation handle must be closed before publication, not just delete-shared.
                drop(std::fs::OpenOptions::new().read(true).share_mode(0).open(destination).unwrap());
            }
            assert_eq!(std::fs::read(staged).unwrap(), raw);
            assert_eq!(std::fs::read(&original).unwrap(), raw);
            Err(std::io::Error::other("fake write-through publication failure"))
        }).unwrap_err();
        assert!(error.to_string().contains("publication failure"));
        assert_eq!(std::fs::read(&original).unwrap(), raw);
        assert_eq!(std::fs::read_dir(dir.path()).unwrap().count(), 1, "failed publication removes only its backup and staging guards");
        let backup = backup_quarantine_with_publish(&original, |staged, destination| {
            assert_eq!(std::fs::read(&original).unwrap(), raw);
            std::fs::rename(staged, destination) // powerless substitute for MoveFileExW
        }).unwrap();
        std::fs::write(&original, b"replacement after confirmed backup").unwrap();
        assert_eq!(std::fs::read(backup).unwrap(), raw);
        assert_eq!(std::fs::read_dir(dir.path()).unwrap().count(), 2);
    }

    #[test]
    fn windows_replace_retry_is_bounded_and_retains_original_on_refusal() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("workspace.json");
        std::fs::write(&path, b"original").unwrap();
        for code in [5, 32] {
            let mut attempts = 0;
            let mut waits = Vec::new();
            let error = retry_windows_replace(|| {
                attempts += 1;
                assert_eq!(std::fs::read(&path).unwrap(), b"original");
                Err(std::io::Error::from_raw_os_error(code)) // fake refused MoveFileExW
            }, |delay| waits.push(delay)).unwrap_err();
            assert_eq!(error.raw_os_error(), Some(code));
            assert_eq!(attempts, 8);
            assert_eq!(waits.iter().sum::<std::time::Duration>(), std::time::Duration::from_secs(1));
            assert_eq!(std::fs::read(&path).unwrap(), b"original");
        }
    }

    #[test]
    fn refused_windows_replace_does_not_adopt_a_transaction() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("workspace.json");
        let mut store = Store::open(path.clone()).unwrap();
        store.apply("user", None, vec![set("doc/value", json!(1))]).unwrap();
        let original = std::fs::read(&path).unwrap();
        let before = (store.rev, store.next_txn, store.history(10).len());
        store.set_writer(std::sync::Arc::new(|_, _| {
            retry_windows_replace(|| Err(std::io::Error::from_raw_os_error(32)), |_| {}).map_err(AtomicWriteError::from)
        }));
        let error = store.apply("user", None, vec![set("doc/value", json!(2))]).unwrap_err();
        assert_eq!(error.kind(), "io");
        assert_eq!((store.rev, store.next_txn, store.history(10).len()), before);
        assert_eq!(store.get("doc/value").unwrap().value, json!(1));
        assert_eq!(std::fs::read(&path).unwrap(), original);
    }

    #[test]
    fn windows_replace_retry_stops_after_success_and_does_not_retry_other_errors() {
        let mut attempts = 0;
        let mut waits = Vec::new();
        retry_windows_replace(|| {
            attempts += 1;
            if attempts == 1 { Err(std::io::Error::from_raw_os_error(32)) } else { Ok(()) }
        }, |delay| waits.push(delay)).unwrap();
        assert_eq!(attempts, 2);
        assert_eq!(waits, [std::time::Duration::from_millis(10)]);
        let mut attempts = 0;
        let error = retry_windows_replace(|| {
            attempts += 1;
            Err(std::io::Error::from_raw_os_error(87)) // ERROR_INVALID_PARAMETER is not transient
        }, |_| panic!("non-sharing error must not wait")).unwrap_err();
        assert_eq!(attempts, 1);
        assert_eq!(error.raw_os_error(), Some(87));
    }

    #[cfg(windows)]
    #[test]
    fn windows_open_reader_blocks_replace_without_adopting_transaction() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("工作.json");
        let mut store = Store::open(path.clone()).unwrap();
        store.apply("user", None, vec![set("doc/value", json!(1))]).unwrap();
        let original = std::fs::read(&path).unwrap();
        let (rev, next_txn, history) = (store.rev, store.next_txn, store.history(10).len());
        // DELETE sharing alone does not make MoveFileExW replace an open destination.
        let reader = std::fs::File::open(&path).unwrap();
        let error = store.apply("user", None, vec![set("doc/value", json!(2))]).unwrap_err();
        assert_eq!(error.kind(), "io");
        assert_eq!((store.rev, store.next_txn, store.history(10).len()), (rev, next_txn, history));
        assert_eq!(store.get("doc/value").unwrap().value, json!(1));
        assert_eq!(std::fs::read(&path).unwrap(), original);
        assert_eq!(std::fs::read_dir(dir.path()).unwrap().count(), 2, "workspace and history remain; failed main temp cleaned");
        drop(reader);
        let transaction = store.apply("user", None, vec![set("doc/value", json!(2))]).unwrap();
        assert_eq!(transaction.id, next_txn);
        use std::os::windows::fs::MetadataExt;
        assert_eq!(std::fs::metadata(&path).unwrap().file_attributes() & windows_sys::Win32::Storage::FileSystem::FILE_ATTRIBUTE_TEMPORARY, 0);
    }

    #[cfg(windows)]
    #[test]
    fn windows_sharing_violation_preserves_original_and_cleans_temp() {
        use std::os::windows::fs::OpenOptionsExt;
        use windows_sys::Win32::Storage::FileSystem::FILE_SHARE_READ;
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("ws.json");
        write_atomic(&path, b"original").unwrap();
        let reader = std::fs::OpenOptions::new().read(true).share_mode(FILE_SHARE_READ).open(&path).unwrap();
        let error = write_atomic(&path, b"candidate").unwrap_err();
        assert!(!error.renamed);
        assert_eq!(std::fs::read(&path).unwrap(), b"original");
        assert_eq!(std::fs::read_dir(dir.path()).unwrap().count(), 1);
        drop(reader);
        write_atomic(&path, b"committed").unwrap();
        assert_eq!(std::fs::read(&path).unwrap(), b"committed");
    }

    #[test]
    fn persists_and_reloads() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("ws.json");
        let mut s = Store::open(path.clone()).unwrap();
        s.apply("t", None, vec![set("doc/a/b", json!({"n": 1}))]).unwrap();
        let s2 = Store::open(path).unwrap();
        assert_eq!(s2.get("doc/a/b").unwrap().value, json!({"n": 1}));
        assert_eq!(s2.history(10).len(), 1);
    }

    #[test]
    fn split_sizes_accept_exact_bounded_cells_and_keep_ratio_weights() {
        let node = |size: Value| json!({"split": "h", "children": [{"view": "a"}, {"view": "b"}], "sizes": [size, 1]});
        for size in [json!({"cells": 1}), json!({"cells": 65535}), json!(0), json!(100_000)] {
            assert!(validate_node("layout/x", &node(size.clone()), 0).is_ok(), "{size}");
        }
        for size in [json!({"cells": 0}), json!({"cells": 65536}), json!({"cells": -1}),
            json!({"cells": 1.5}), json!({"cells": "30"}), json!({"cells": true}),
            json!({"cells": 30, "extra": 1}), json!({}), json!({"weight": 1}), json!(null)] {
            assert!(validate_node("layout/x", &node(size.clone()), 0).is_err(), "{size}");
        }
        assert!(validate_node("layout/x", &json!({"split": "v", "children": [{"view": "a"}], "sizes": [{"cells": 12}]}), 0).is_ok());
        assert!(validate_node("layout/x", &json!({"split": "h", "children": [{"view": "a"}], "sizes": [{"cells": 12}, 1]}), 0).is_err());
    }

    #[test]
    fn split_resize_delegation_has_one_nonempty_command() {
        let mut node = json!({"split":"h", "children":[{"view":"a"}], "resize":{"command":"example.resize"}});
        assert!(validate_node("layout/x", &node, 0).is_ok());
        for resize in [json!({}), json!({"command":""}), json!({"command":1}), json!({"command":"x", "extra":true}), json!("x")] {
            node["resize"] = resize;
            assert!(validate_node("layout/x", &node, 0).is_err(), "{node}");
        }
    }

    #[test]
    fn rejects_unknown_namespace_and_bad_layout() {
        let mut s = Store::in_memory();
        assert_eq!(s.apply("t", None, vec![set("nope/x", json!(1))]).unwrap_err().kind(), "invalid");
        assert_eq!(s.apply("t", None, vec![set("layout/x", json!({"split": "x", "children": []}))]).unwrap_err().kind(), "invalid");
    }
}
