//! Append-only undo storage. Only workspace replacement commits a generation/watermark;
//! a sidecar rename or sync never adopts workspace state. All writes run under lane.writer.
use super::{AtomicWriteError,DurableWriter,Entries,History,Persisted,Recovery,RecoveryInfo,Txn,HISTORY,HISTORY_BYTES};
use serde::{Deserialize,Serialize};
use serde_json::Value;
use std::{fs::{File,OpenOptions},io::{Read,Seek,SeekFrom,Write},path::{Path,PathBuf},sync::Arc};

const COMPACT_BYTES:u64=(2*HISTORY_BYTES) as u64;
const COMPACT_RECORDS:usize=2*HISTORY;
const MAX_LOG_BYTES:u64=(3*HISTORY_BYTES+4096) as u64;
const MAX_LOG_RECORDS:usize=3*HISTORY;
const MAX_HEADER:usize=256;

#[cfg(test)]
#[path="history_log_tests.rs"]
mod tests;

#[derive(Clone,Serialize,Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Descriptor {version:u32,generation:String,committed_through:u64}
#[derive(Serialize,Deserialize)]
#[serde(deny_unknown_fields)]
struct Header {version:u32,generation:String,first:u64}
/// Committed byte offset is private to this writer. It is NOT part of the workspace
/// descriptor: post-commit compaction must leave either complete log recoverable.
pub(super) struct Log {generation:String,through:u64,offset:u64,records:usize}
struct Prepared {descriptor:Descriptor,offset:u64,records:usize}

pub(super) struct Loaded {
    pub state:Persisted,pub log:Option<Log>,pub notice:Option<String>,pub preserve:bool,
}
#[derive(Default)]
enum DescriptorField {#[default] Missing,Present(Value)}
impl<'de> Deserialize<'de> for DescriptorField {
    fn deserialize<D:serde::Deserializer<'de>>(d:D)->Result<Self,D::Error> {
        Value::deserialize(d).map(Self::Present)
    }
}
#[derive(Deserialize)]
struct Input {
    rev:u64,next_txn:u64,entries:Entries,history:Box<serde_json::value::RawValue>,
    #[serde(default)] history_log:DescriptorField,
    #[serde(default)] recovery:Option<RecoveryInfo>,
}
fn location(workspace:&Path,generation:&str)->PathBuf {
    let mut name=workspace.file_name().unwrap_or_else(||std::ffi::OsStr::new("workspace.json")).to_os_string();
    name.push(format!(".history-{generation}.jsonl"));workspace.with_file_name(name)
}
fn invalid(why:impl std::fmt::Display)->std::io::Error {std::io::Error::other(why.to_string())}
fn valid_generation(value:&str)->bool {
    value.len()==32 && value.bytes().all(|byte|byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
}

pub(super) fn load(path:&Path)->anyhow::Result<Loaded> {
    let input:Input=match File::open(path) {
        Ok(file)=>serde_json::from_reader(std::io::BufReader::new(file))?,
        Err(error) if error.kind()==std::io::ErrorKind::NotFound=>return Ok(Loaded {
            state:Persisted {next_txn:1,..Default::default()},log:None,notice:None,preserve:false,
        }),
        Err(error)=>return Err(error.into()),
    };
    let Input {rev,next_txn,entries,history,history_log,recovery}=input;
    let mut state=Persisted {rev,next_txn,entries,history:History::default(),recovery};
    match history_log {
        DescriptorField::Missing=>{
            state.history=serde_json::from_str(history.get())?;
            Ok(Loaded {state,log:None,notice:Some("Legacy embedded undo history loaded; the next save preserves its raw source and creates separate history storage.".into()),preserve:true})
        },
        DescriptorField::Present(value)=>{
            let descriptor=serde_json::from_value::<Descriptor>(value).map_err(|error|error.to_string());
            let recovered=descriptor.and_then(|descriptor|read_committed(path,&descriptor,next_txn));
            match recovered {
                Ok((retained,log,preserve_log))=>{
                    state.history=retained;
                    let conflicting=history.get().trim()!="[]";
                    let notice=if conflicting {Some("Separate undo descriptor overrides nonempty embedded history; original workspace retained.".into())}
                        else if preserve_log {Some("Unsafe or uncommitted undo-log data ignored/disabled; original log retained and the next save uses a new generation.".into())}else{None};
                    let preserve=notice.is_some();
                    Ok(Loaded {state,log:if preserve {None}else{Some(log)},notice,preserve})
                },
                Err(why)=>Ok(Loaded {state,log:None,notice:Some(format!("Undo history unavailable ({why}); entries are unchanged. Original history remains untouched; no undo across this unknown gap.")),preserve:true}),
            }
        },
    }
}

fn read_committed(path:&Path,descriptor:&Descriptor,next_txn:u64)->Result<(History,Log,bool),String> {
    read_committed_limit(path,descriptor,next_txn,MAX_LOG_BYTES+1)
}
fn read_committed_limit(path:&Path,descriptor:&Descriptor,next_txn:u64,limit:u64)->Result<(History,Log,bool),String> {
    if descriptor.version!=1 || !valid_generation(&descriptor.generation) ||
        descriptor.committed_through!=next_txn.max(1)-1 || descriptor.committed_through==0 {
        return Err("invalid generation/version/watermark".into());
    }
    let mut bytes=Vec::new();
    File::open(location(path,&descriptor.generation)).and_then(|file|file.take(limit.min(MAX_LOG_BYTES+1)).read_to_end(&mut bytes))
        .map_err(|error|error.to_string())?;
    if bytes.len() as u64>MAX_LOG_BYTES {return Err("undo log exceeds bounded recovery read".into());}
    let mut lines=bytes.split_inclusive(|byte|*byte==b'\n');
    let header=lines.next().ok_or("missing undo header")?;
    if header.len()>MAX_HEADER || !header.ends_with(b"\n") {return Err("invalid undo header".into());}
    let header_len=header.len() as u64;
    let header:Header=serde_json::from_slice(header).map_err(|error|error.to_string())?;
    if header.version!=1 || header.generation!=descriptor.generation || header.first==0 || header.first>descriptor.committed_through {
        return Err("wrong undo generation/coverage".into());
    }
    // Use the actual header length, not a re-encoding (old formatting is raw evidence).
    let mut retained=History::default();let mut expected=header.first;let mut offset=header_len;
    let mut records=0;let mut boundary=false;
    for line in lines {
        records+=1;
        if records>MAX_LOG_RECORDS || line.len()>HISTORY_BYTES || !line.ends_with(b"\n") {
            return Err("torn or oversized committed undo frame".into());
        }
        let txn:Txn=serde_json::from_slice(line).map_err(|error|error.to_string())?;
        if txn.id!=expected || txn.id>descriptor.committed_through {return Err("gap or nonmonotonic undo ids".into());}
        offset+=line.len() as u64;
        let unsafe_before=txn.changes.iter().any(|change|change.before.as_ref().is_some_and(|entry|entry.depth_quarantined));
        match super::retained_txn(txn,true) {
            Ok(txn)=>{if txn.depth_quarantined {retained.depth_quarantined+=1;boundary=true;}retained.push(txn);},
            Err(_)=>{boundary=true;let recovered=retained.depth_quarantined+usize::from(unsafe_before);retained=History::default();retained.depth_quarantined=recovered;},
        }
        if expected==descriptor.committed_through {
            return Ok((retained,Log {generation:descriptor.generation.clone(),through:expected,offset,records},boundary || offset<bytes.len() as u64));
        }
        expected=expected.checked_add(1).ok_or("undo id overflow")?;
    }
    Err("undo log does not reach the committed workspace watermark".into())
}
fn header_bytes(header:&Header)->std::io::Result<Vec<u8>> {
    let mut bytes=serde_json::to_vec(header).map_err(invalid)?;bytes.push(b'\n');Ok(bytes)
}
fn encode<'a>(generation:&str,txns:impl Iterator<Item=&'a Arc<Txn>>)->std::io::Result<(Vec<u8>,usize)> {
    let txns=txns.collect::<Vec<_>>();let first=txns.first().ok_or_else(||invalid("no retained history at workspace watermark"))?.id;
    let mut bytes=header_bytes(&Header {version:1,generation:generation.into(),first})?;
    for txn in &txns {serde_json::to_writer(&mut bytes,txn).map_err(invalid)?;bytes.push(b'\n');}
    Ok((bytes,txns.len()))
}
impl Log {
    fn reserve(workspace:&Path)->std::io::Result<Self> {
        let parent=workspace.parent().filter(|path|!path.as_os_str().is_empty()).unwrap_or_else(||Path::new("."));
        super::create_dir_all_durable(parent)?;
        let mut random=[0u8;16];getrandom::fill(&mut random).map_err(invalid)?;
        let generation=random.iter().map(|byte|format!("{byte:02x}")).collect::<String>();
        let mut options=OpenOptions::new();options.write(true).create_new(true);
        #[cfg(unix)] {use std::os::unix::fs::OpenOptionsExt;options.mode(0o600);}
        // Never adopt/truncate an existing orphan, including a name collision.
        drop(options.open(location(workspace,&generation))?);
        Ok(Self {generation,through:0,offset:0,records:0})
    }
    fn prepare(&mut self,workspace:&Path,history:&History,through:u64,
        publish:&impl Fn(&Path,&[u8])->Result<(),AtomicWriteError>,sync:&impl Fn(&File)->std::io::Result<()>)
        ->Result<Prepared,AtomicWriteError> {
        let path=location(workspace,&self.generation);
        let (offset,records)=if self.offset==0 {
            let (bytes,records)=encode(&self.generation,history.txns.iter())?;
            Self::check_horizon(bytes.len() as u64,records)?;
            // A sidecar's own rename is NEVER the workspace commit point.
            publish(&path,&bytes).map_err(|error|AtomicWriteError::from(invalid(format!("history publication failed: {error}"))))?;
            (bytes.len() as u64,records)
        }else{
            let mut bytes=Vec::new();let mut records=0;
            for txn in history.txns.iter().filter(|txn|txn.id>self.through) {
                serde_json::to_writer(&mut bytes,txn).map_err(invalid)?;bytes.push(b'\n');records+=1;
            }
            if Self::check_horizon(self.offset.saturating_add(bytes.len() as u64),self.records.saturating_add(records)).is_err() {
                self.compact_committed(workspace,publish)?;
            }
            let offset=self.offset.saturating_add(bytes.len() as u64);let records=self.records.saturating_add(records);
            // Refuse BEFORE any append, including a provisional suffix. Recovery must
            // never lose committed undo because a failed save exceeded its read bound.
            Self::check_horizon(offset,records)?;
            let mut file=OpenOptions::new().write(true).open(&path)?;
            if file.metadata()?.len()<self.offset {return Err(invalid("committed history file shortened; original retained").into());}
            // Only an owned, not-yet-committed suffix is discarded before provisional id reuse.
            file.set_len(self.offset)?;file.seek(SeekFrom::Start(self.offset))?;file.write_all(&bytes)?;
            crate::commit_timing::io(crate::commit_timing::IoStage::TempSync,||sync(&file))?;
            (offset,records)
        };
        Ok(Prepared {descriptor:Descriptor {version:1,generation:self.generation.clone(),committed_through:through},offset,records})
    }
    fn check_horizon(offset:u64,records:usize)->Result<(),AtomicWriteError> {
        if offset>MAX_LOG_BYTES || records>MAX_LOG_RECORDS {return Err(invalid("history append exceeds bounded log horizon").into());}
        Ok(())
    }
    fn compact_committed(&mut self,workspace:&Path,publish:&impl Fn(&Path,&[u8])->Result<(),AtomicWriteError>)
        ->Result<(),AtomicWriteError> {
        let descriptor=Descriptor {version:1,generation:self.generation.clone(),committed_through:self.through};
        // Candidate retention may already have evicted an old committed undo. Read
        // exactly our owned committed prefix, never the candidate or provisional tail.
        let (retained,scanned,preserve)=read_committed_limit(workspace,&descriptor,self.through.saturating_add(1),self.offset)
            .map_err(invalid)?;
        if preserve || scanned.offset!=self.offset || scanned.records!=self.records {
            return Err(invalid("committed history changed; original retained").into());
        }
        let (bytes,records)=encode(&self.generation,retained.txns.iter())?;
        Self::check_horizon(bytes.len() as u64,records)?;
        let result=publish(&location(workspace,&self.generation),&bytes);
        if result.is_ok() || result.as_ref().is_err_and(|error|error.renamed) {
            self.offset=bytes.len() as u64;self.records=records;
        }
        // A compacted committed prefix still has the OLD workspace watermark, even
        // when its rename happened. Its failure cannot adopt the provisional txn.
        result.map_err(|error|invalid(format!("history capacity compaction failed: {error}")).into())
    }
    fn compact(&mut self,workspace:&Path,history:&History,publish:&impl Fn(&Path,&[u8])->Result<(),AtomicWriteError>) {
        if self.offset<COMPACT_BYTES && self.records<COMPACT_RECORDS {return;}
        let result=encode(&self.generation,history.txns.iter()).map_err(AtomicWriteError::from).and_then(|(bytes,records)|{
            let result=publish(&location(workspace,&self.generation),&bytes);
            if result.is_ok() || result.as_ref().is_err_and(|error|error.renamed) {self.offset=bytes.len() as u64;self.records=records;}
            result
        });
        if let Err(error)=result {eprintln!("vqro: undo-log compaction unconfirmed: {error}; workspace commit is unchanged, do not replay");}
    }
}

/// Common serialization path for singleton, grouped and deferred snapshots. The caller owns
/// the existing writer gate; (b) does not change deferred scheduling or add another worker.
pub(super) fn write_workspace(path:&Path,state:&Persisted,order:&mut super::persistence::WriterState,
    writer:&DurableWriter,recovery:Option<&Arc<Recovery>>)->Result<(),AtomicWriteError> {
    #[cfg(test)]
    if let Some(publisher)=order.history_publisher.clone() {
        return write_workspace_with(path,state,order,writer,recovery,|path,bytes|publisher(path,bytes),File::sync_all);
    }
    write_workspace_with(path,state,order,writer,recovery,super::write_atomic,File::sync_all)
}
fn write_workspace_with(path:&Path,state:&Persisted,order:&mut super::persistence::WriterState,
    writer:&DurableWriter,recovery:Option<&Arc<Recovery>>,
    publish:impl Fn(&Path,&[u8])->Result<(),AtomicWriteError>,sync:impl Fn(&File)->std::io::Result<()>)
    ->Result<(),AtomicWriteError> {
    if let Some(recovery)=recovery {
        if recovery.preserve_source && recovery.backup.get().is_none() {
            let backup=super::backup_quarantine(path)?;let _=recovery.backup.set(backup);
        }
    }
    let gap=order.history.as_ref().is_some_and(|log|log.through>0 &&
        state.history.txns.front().is_some_and(|txn|txn.id>log.through.saturating_add(1)));
    if order.history.is_none() || gap {order.history=Some(Log::reserve(path)?);}
    let log=order.history.as_mut().unwrap();
    let through=state.next_txn.saturating_sub(1);
    let prepared=log.prepare(path,&state.history,through,&publish,&sync)?;
    #[derive(Serialize)]
    struct Document<'a> {
        rev:u64,next_txn:u64,entries:&'a Entries,history:[u8;0],history_log:&'a Descriptor,
        #[serde(skip_serializing_if="Option::is_none")] recovery:Option<RecoveryInfo>,
    }
    let document=Document {rev:state.rev,next_txn:state.next_txn,entries:&state.entries,history:[],
        history_log:&prepared.descriptor,recovery:recovery.map(|recovery|recovery.persisted()).or_else(||state.recovery.clone())};
    let bytes=serde_json::to_vec(&document).map_err(invalid)?;
    let result=writer(path,&bytes);
    if result.is_ok() || result.as_ref().is_err_and(|error|error.renamed) {
        log.through=through;log.offset=prepared.offset;log.records=prepared.records;
        log.compact(path,&state.history,&publish);
    }
    result
}
