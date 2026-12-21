//! Read-only, byte-bounded Pi session v3 tail. No unbounded native RPC or full-file loader.
use std::{collections::{HashMap,HashSet,VecDeque},fs::File,io::{Read,Seek,SeekFrom}};
use serde_json::{json,Value};
#[path="custom_status.rs"] mod custom_status;

pub const TAIL_BYTES:u64=512*1024;
const HEADER_BYTES:u64=4096;
const MAX_ENTRIES:usize=4096;
const MAX_MESSAGES:usize=128; // Shared by standard messages and displayed custom notices.

// Some(n) counts omitted standard messages on a fully observed parent chain.
// None means an ancestor fell outside the bounded window; native messageCount is
// not compatible (it also includes custom messages and compaction summaries).
pub struct Tail {pub messages:Value,pub omitted:Option<u64>}

pub fn load(metadata:&Value)->Option<Tail> {
    let path=metadata["sessionFile"].as_str()?;
    let session_id=metadata["sessionId"].as_str()?;
    if !std::fs::metadata(path).ok()?.is_file(){return None;}
    let mut file=File::open(path).ok()?;
    let info=file.metadata().ok()?;
    if !info.is_file(){return None;}
    let size=info.len();
    let mut header=Vec::new();
    (&mut file).take(HEADER_BYTES).read_to_end(&mut header).ok()?;
    let header:Value=serde_json::from_slice(header.split(|b|*b==b'\n').next()?).ok()?;
    if header["type"]!="session" || header["version"]!=3 || header["id"]!=session_id {return None;}
    let start=size.saturating_sub(TAIL_BYTES);
    file.seek(SeekFrom::Start(start)).ok()?;
    let mut bytes=Vec::new();
    (&mut file).take(size-start).read_to_end(&mut bytes).ok()?;
    // The first record can start before the bounded window. Never parse its suffix.
    let bytes=if start>0 {let end=bytes.iter().position(|b|*b==b'\n')?;&bytes[end+1..]}else{&bytes[..]};
    let mut rows=VecDeque::new();
    for line in bytes.split(|b|*b==b'\n').filter(|line|!line.is_empty()) {
        let row:Value=serde_json::from_slice(line).ok()?;
        if row["type"]=="session" {continue;}
        if row["id"].as_str().is_none() || !row.get("parentId").is_some_and(|p|p.is_null() || p.is_string()){return None;}
        if rows.len()==MAX_ENTRIES {rows.pop_front();}
        rows.push_back(row);
    }
    // An oversized final record can leave no complete rows in the tail.
    if rows.is_empty() && start>0 {return None;}
    let mut cursor=rows.back().and_then(|row|row["id"].as_str()).map(str::to_owned);
    let index:HashMap<&str,&Value>=rows.iter().map(|r|(r["id"].as_str().unwrap(),r)).collect();
    if index.len()!=rows.len(){return None;}
    let mut visited=HashSet::new();
    let mut messages=Vec::new();
    let mut omitted=Some(0u64);
    let mut before_compaction=false;
    while let Some(id)=cursor {
        if !visited.insert(id.clone()){return None;}
        let Some(row)=index.get(id.as_str()) else {omitted=None;break;};
        // Count older standard messages already in the bounded window, but never
        // project pre-compaction context as if it were current conversation.
        if row["type"]=="compaction" {before_compaction=true;}
        if row["type"]=="message" {
            let message=&row["message"];
            if matches!(message["role"].as_str(),Some("user"|"assistant"|"system"|"toolResult")) {
                if before_compaction || messages.len()==MAX_MESSAGES {
                    *omitted.as_mut().unwrap()+=1;
                } else {
                    messages.push(message.clone());
                }
            }
        } else if row["type"]=="custom_message" && row["display"].as_bool()==Some(true)
            && !before_compaction && messages.len()<MAX_MESSAGES {
            // Pi's context shape, but only displayable entries. Do not retain arbitrary
            // details/metadata or count omitted custom records as earlier messages.
            let mut message=json!({"role":"custom","display":true,"customType":row["customType"],"content":row["content"]});
            if let Some(status)=custom_status::project(&row["details"]){message["details"]=json!({"vqro_status":status});}
            messages.push(message);
        }
        cursor=row["parentId"].as_str().map(str::to_owned);
    }
    messages.reverse();
    if messages.is_empty() && omitted.is_none(){return None;}
    Some(Tail {messages:json!({"messages":messages}),omitted})
}
