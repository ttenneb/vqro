//! Read-only, byte-bounded Pi session v3 tail. No unbounded native RPC or full-file loader.
use std::{collections::{HashMap,HashSet,VecDeque},fs::File,io::{Read,Seek,SeekFrom}};
use serde_json::{json,Value};

pub const TAIL_BYTES:u64=512*1024;
const HEADER_BYTES:u64=4096;
const MAX_ENTRIES:usize=4096;
const MAX_MESSAGES:usize=128;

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
    let mut cursor=rows.back().and_then(|row|row["id"].as_str()).map(str::to_owned);
    let index:HashMap<&str,&Value>=rows.iter().map(|r|(r["id"].as_str().unwrap(),r)).collect();
    if index.len()!=rows.len(){return None;}
    let mut visited=HashSet::new();
    let mut messages=Vec::new();
    while let Some(id)=cursor {
        if !visited.insert(id.clone()){return None;}
        let Some(row)=index.get(id.as_str()) else {break;};
        // Do not cross a compaction boundary and misrepresent pre-compaction context.
        if row["type"]=="compaction" {break;}
        if row["type"]=="message" {
            let message=&row["message"];
            if matches!(message["role"].as_str(),Some("user"|"assistant"|"system"|"toolResult")) {
                messages.push(message.clone());
                if messages.len()==MAX_MESSAGES {break;}
            }
        }
        cursor=row["parentId"].as_str().map(str::to_owned);
    }
    messages.reverse();
    let total=metadata["messageCount"].as_u64();
    if messages.is_empty() && total!=Some(0){return None;}
    let omitted=total.map(|n|n.saturating_sub(messages.len() as u64));
    Some(Tail {messages:json!({"messages":messages}),omitted})
}
