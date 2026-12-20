//! Bounded backing records for disclosed text. Adapters own admission/eviction; the journal owns the wire.
//! No native effects, persistence, independent text cache or core protocol mechanism.
use super::items::ItemJournal;
use crate::limits::encoded_bytes;
use serde_json::{Value, json};
use std::collections::BTreeSet;
use std::sync::atomic::{AtomicU64, Ordering};
use unicode_segmentation::UnicodeSegmentation;

pub const KIND: &str = "_content_chunk";
pub const RECORD_BYTES: usize = 32 * 1024;
const VALUE_BYTES: usize = RECORD_BYTES - 1024; // snapshot/put envelope, including bounded owner identities
const PREVIEW_BYTES: usize = 256;

fn token() -> String {
    static NEXT: AtomicU64 = AtomicU64::new(1);
    NEXT.fetch_update(Ordering::Relaxed, Ordering::Relaxed, |n| n.checked_add(1))
        .expect("content generation space exhausted").to_string()
}
fn prefix(text: &str, max: usize) -> &str {
    let end=text.grapheme_indices(true).map(|(at,g)|at+g.len()).take_while(|end|*end<=max).last().unwrap_or(0);
    &text[..end]
}
fn reference(part: &Value) -> Option<&Value> {
    let r = part.get("text_ref")?;
    let valid = r["id"].as_str().is_some_and(|s| !s.is_empty() && s.len() <= 64)
        && r["generation"].as_str().is_some_and(|s| !s.is_empty() && s.len() <= 64)
        && r["epoch"].is_string() && r["part"].as_u64().is_some_and(|n| n < 4096)
        && r["chunks"].as_u64().is_some_and(|n| n <= 512)
        && r["kept"].as_u64().is_some_and(|n| n <= 512 * 1024)
        && r["bytes"].as_u64().is_some_and(|n| Some(n) >= r["kept"].as_u64());
    valid.then_some(r)
}
fn key(r: &Value, index: u64) -> String {
    format!("{}:{}:{index}", r["id"].as_str().unwrap(), r["generation"].as_str().unwrap())
}
fn owned(value: &Value, r: &Value, kind: &str, id: &str) -> bool {
    value["epoch"] == r["epoch"] && value["group"] == r["id"] && value["generation"] == r["generation"]
        && value["owner"]["kind"] == kind && value["owner"]["id"] == id && value["owner"]["part"] == r["part"]
}
/// Owned subordinate records only: a forged/foreign reference cannot remove another message's data.
pub fn keys(journal: &ItemJournal, kind: &str, id: &str, value: &Value) -> Vec<String> {
    let mut out = BTreeSet::new();
    for part in value["content"].as_array().into_iter().flatten() {
        let Some(r) = reference(part).filter(|r| r["epoch"] == journal.epoch()) else { continue; };
        for index in 0..r["chunks"].as_u64().unwrap() {
            let k = key(r, index);
            if journal.entity(KIND, &k).is_some_and(|(_, v)| owned(v, r, kind, id)) { out.insert(k); }
        }
    }
    out.into_iter().collect()
}
/// Actual owner plus owned backing usage, for an adapter's existing eviction candidates.
pub fn owner_usage(journal: &ItemJournal, kind: &str, id: &str) -> (usize,usize) {
    let Some((_,value))=journal.entity(kind,id) else {return (0,0);};
    keys(journal,kind,id,value).iter().filter_map(|id|journal.entity(KIND,id))
        .fold((encoded_bytes(value),1),|(bytes,count),(_,v)|(bytes+encoded_bytes(v),count+1))
}
/// A previously published prefix, for append detection. Missing/stale/foreign data is never joined.
fn read(journal: &ItemJournal, kind: &str, id: &str, r: &Value) -> Option<String> {
    if r["epoch"] != journal.epoch() { return None; }
    let count = r["chunks"].as_u64().filter(|n| *n <= 512)?;
    let kept = usize::try_from(r["kept"].as_u64()?).ok().filter(|n| *n <= 512 * 1024)?;
    let mut out = String::new();
    for index in 0..count {
        let (_, v) = journal.entity(KIND, &key(r, index))?;
        if !owned(v, r, kind, id) || v["offset"].as_u64()? != out.len() as u64 { return None; }
        let text = v["text"].as_str()?;
        let remaining = kept.checked_sub(out.len())?;
        let take = remaining.min(text.len());
        if !text.is_char_boundary(take) || (take < text.len() && index + 1 != count) { return None; }
        out.push_str(&text[..take]);
    }
    (out.len() == kept).then_some(out)
}
/// Rehydrate a retained owner for a typed append, never a second persistent document.
pub fn materialize(journal: &ItemJournal, kind: &str, id: &str, value: &mut Value) -> bool {
    for part in value["content"].as_array_mut().into_iter().flatten() {
        let Some(r) = reference(part) else { continue; };
        let Some(text) = read(journal, kind, id, r) else { return false; };
        let original = r["bytes"].as_u64().unwrap();
        let mut source = json!({"type":part["type"],"text":text});
        if original > source["text"].as_str().unwrap().len() as u64 { source["_source_bytes"] = json!(original); }
        *part = source;
    }
    true
}
/// Typed native append: once bytes were lost, count later bytes rather than joining across the hole.
pub fn append(journal: &ItemJournal, kind: &str, id: &str, mut value: Value, field: &str, delta: &str) -> Option<Value> {
    if !materialize(journal,kind,id,&mut value) {return None;}
    let path: Vec<_> = field.split('/').collect();
    if path.len()!=4 || path[1]!="content" || path[3]!="text" {return None;}
    let index=path[2].parse::<usize>().ok()?;
    let part=value["content"].as_array_mut()?.get_mut(index)?;
    let (body,original)=source(part)?;
    let missing=original>body.len() as u64;
    let text=if missing {body.to_owned()} else {body.to_owned()+delta};
    let mut next=json!({"type":part["type"],"text":text});
    if missing {next["_source_bytes"]=json!(original.saturating_add(delta.len() as u64));}
    *part=next;
    Some(value)
}
fn source(part: &Value) -> Option<(&str, u64)> {
    let text = part["text"].as_str().or_else(|| part["thinking"].as_str())?;
    let shown = part["_preview_shown"].as_u64().and_then(|n| usize::try_from(n).ok())
        .filter(|n| *n <= text.len() && text.is_char_boundary(*n));
    let body = &text[..shown.unwrap_or(text.len())];
    let original = part["_source_bytes"].as_u64().or_else(|| part["_preview_bytes"].as_u64())
        .filter(|n| *n >= body.len() as u64).unwrap_or(body.len() as u64);
    Some((body, original))
}

pub struct Plan {
    pub value: Value,
    pub chunks: Vec<(String, Value)>,
    old_chunks: Vec<String>,
    pub limited: bool,
}
impl Plan {
    /// Build from normalized native text BEFORE a per-entity fitter can discard it.
    pub fn prepare(journal: &ItemJournal, kind: &str, id: &str, value: &Value) -> Option<Self> {
        let old = journal.entity(kind, id).map(|(_, v)| v);
        let old_chunks = old.map(|v| keys(journal, kind, id, v)).unwrap_or_default();
        let thought_role = value["role"] == "thought";
        let candidates=value["content"].as_array().is_some_and(|parts|parts.iter().any(|p|
            thought_role || matches!(p["type"].as_str(),Some("thought"|"thinking"))));
        if !candidates && old_chunks.is_empty() {return None;}
        let mut value=value.clone();
        let child = value.get("child").cloned();
        let mut chunks = Vec::new();
        let mut changed = false;
        let mut limited = false;
        let mut source_bytes = 0usize;
        let mut saturated = false;
        for (index, part) in value["content"].as_array_mut().into_iter().flatten().enumerate() {
            if !thought_role && !matches!(part["type"].as_str(), Some("thought" | "thinking")) { continue; }
            if part.get("text_ref").is_some() {
                // A retained preview is NOT new authoritative text. Preserve a verified owned reference
                // and its backing records verbatim; malformed/missing references are never reinterpreted.
                let r=reference(part)?;
                let retained=read(journal,kind,id,r)?;
                for i in 0..r["chunks"].as_u64().unwrap() {
                    let k=key(r,i);let (_,record)=journal.entity(KIND,&k)?;
                    if record.get("child")!=child.as_ref() {return None;}
                    chunks.push((k,record.clone()));
                }
                source_bytes=source_bytes.saturating_add(retained.len());
                saturated|=source_bytes>512*1024;
                limited|=r["bytes"].as_u64()!=r["kept"].as_u64();
                changed=true;
                continue;
            }
            let Some((text, original)) = source(part) else { continue; };
            if text.is_empty() && original == 0 { continue; }
            let old_ref = old.and_then(|old| old["content"].as_array()).into_iter().flatten()
                .filter_map(reference).find(|r| r["part"].as_u64() == Some(index as u64) && r["epoch"] == journal.epoch());
            let append = old_ref.and_then(|r| read(journal, kind, id, r)).is_some_and(|old_text| text.starts_with(&old_text));
            let group = old_ref.map(|r| r["id"].as_str().unwrap().to_owned()).unwrap_or_else(token);
            let generation = if append { old_ref.unwrap()["generation"].as_str().unwrap().to_owned() } else { token() };
            source_bytes = source_bytes.saturating_add(text.len());
            saturated |= source_bytes > 512 * 1024;
            let mut at = 0;
            let mut count = 0;
            while !saturated && at < text.len() {
                let mut end = (at + VALUE_BYTES).min(text.len());
                while !text.is_char_boundary(end) { end -= 1; }
                let mut record;
                loop {
                    record = json!({"group":group,"generation":generation,"epoch":journal.epoch(),
                        "owner":{"kind":kind,"id":id,"part":index},"offset":at,"text":&text[at..end]});
                    if let Some(child) = &child { record["child"] = child.clone(); }
                    if encoded_bytes(&record) <= VALUE_BYTES { break; }
                    end = at + (end - at) / 2;
                    while !text.is_char_boundary(end) { end -= 1; }
                    if end == at { return None; } // bounded identities alone cannot fit this record
                }
                chunks.push((format!("{group}:{generation}:{count}"), record));
                count += 1;
                at = end;
                saturated |= chunks.len() > 512 || chunks.iter().map(|(_, v)| encoded_bytes(v)).sum::<usize>() > 512 * 1024;
            }
            let kept = if saturated { 0 } else { text.len() };
            let preview = prefix(text, PREVIEW_BYTES).to_owned();
            let part_type = if thought_role { "text" } else { "thought" };
            *part = json!({"type":part_type,"text":preview,"text_ref":{"id":group,"generation":generation,
                "epoch":journal.epoch(),"part":index,"bytes":original,"kept":kept,"chunks":count,"complete":original == kept as u64}});
            changed = true;
            limited |= original != kept as u64;
        }
        if !changed && old_chunks.is_empty() { return None; }
        let mut plan = Self { value, chunks, old_chunks, limited };
        if saturated { plan.fallback(); }
        Some(plan)
    }
    /// A caller may fit other message parts. Never leave backing records for a reference that fitter omitted.
    pub fn retain_referenced(&mut self) {
        let mut wanted = BTreeSet::new();
        for part in self.value["content"].as_array().into_iter().flatten() {
            if let Some(r) = reference(part) {
                for i in 0..r["chunks"].as_u64().unwrap() { wanted.insert(key(r, i)); }
            }
        }
        let before = self.chunks.len();
        self.chunks.retain(|(id, _)| wanted.contains(id));
        self.limited |= before != self.chunks.len();
    }
    pub fn retired(&self) -> Vec<String> {
        let wanted: BTreeSet<_> = self.chunks.iter().map(|(id, _)| id.as_str()).collect();
        self.old_chunks.iter().filter(|id| !wanted.contains(id.as_str())).cloned().collect()
    }
    /// Exact prospective accounting, including metadata and every subordinate entity. Owner is non-control.
    pub fn fits(&self, journal: &ItemJournal, kind: &str, id: &str,
        total_bytes: usize, total_count: usize, owner_bytes: usize, normal: Option<(usize, usize, usize, usize)>) -> bool {
        self.fits_reclaiming(journal,kind,id,total_bytes,total_count,owner_bytes,normal,(0,0))
    }
    /// Pure preflight after reclaiming ALL adapter-designated evictable owners. No data is removed here.
    /// This determines whether whole-group admission is possible before evicting unrelated conversation.
    pub fn fits_reclaiming(&self, journal: &ItemJournal, kind: &str, id: &str,
        total_bytes: usize, total_count: usize, owner_bytes: usize, normal: Option<(usize, usize, usize, usize)>,
        reclaim: (usize,usize)) -> bool {
        let mut old_keys = self.old_chunks.iter().map(|k| (KIND, k.as_str())).collect::<Vec<_>>();
        old_keys.push((kind, id));
        let mut old_bytes = 0;
        let mut old_count = 0;
        for (kind, id) in old_keys {
            if let Some((_, v)) = journal.entity(kind, id) { old_bytes += encoded_bytes(v); old_count += 1; }
        }
        // The old owner stays visible until the final manifest is put. Reserve the larger header so
        // staging fragments cannot temporarily exceed a budget even when the new header is smaller.
        let old_owner = journal.entity(kind,id).map(|(_,v)|encoded_bytes(v)).unwrap_or(0);
        let owner_reserve = encoded_bytes(&self.value).max(old_owner);
        let new_bytes = owner_reserve + self.chunks.iter().map(|(_, v)| encoded_bytes(v)).sum::<usize>();
        let new_count = self.chunks.len() + 1;
        let bytes = journal.entity_bytes().saturating_sub(old_bytes).saturating_sub(reclaim.0) + new_bytes;
        let count = journal.len().saturating_sub(old_count).saturating_sub(reclaim.1) + new_count;
        encoded_bytes(&self.value) <= owner_bytes && bytes <= total_bytes && count <= total_count && normal.is_none_or(|(used, count, cap, slots)| {
            used.saturating_sub(old_bytes).saturating_sub(reclaim.0) + new_bytes <= cap
                && count.saturating_sub(old_count).saturating_sub(reclaim.1) + new_count <= slots
        })
    }
    /// Refuse a WHOLE group under pressure, retaining only a truthful bounded source preview.
    pub fn fallback(&mut self) {
        for part in self.value["content"].as_array_mut().into_iter().flatten() {
            let Some(r) = reference(part) else { continue; };
            let original = r["bytes"].as_u64().unwrap();
            let text = part["text"].as_str().unwrap_or("");
            let shown = text.len();
            let mut fallback = json!({"type":part["type"],"text":text});
            if (shown as u64) < original {
                fallback["text"] = json!(format!("{text}\n\nThis thinking is no longer retained here: {shown} of {original} bytes kept"));
                fallback["_preview_bytes"] = json!(original);
                fallback["_preview_shown"] = json!(shown);
            }
            *part = fallback;
        }
        self.chunks.clear();
        self.limited = true;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::provider_client::items::JournalConfig;
    fn owner(text: &str) -> Value {json!({"role":"thought","final":true,"content":[{"type":"text","text":text}]})}
    fn commit(j: &mut ItemJournal,id: &str,p: Plan) {
        for key in p.retired() {j.remove(KIND,&key).unwrap();}
        for (key,value) in p.chunks {j.put(KIND,&key,value).unwrap();}
        j.put("message",id,p.value).unwrap();
    }
    #[test]
    fn whole_thinking_exact_utf8_bounded_records_and_generation_changes() {
        let mut j=ItemJournal::new("e",JournalConfig::default());
        let text="界👩🏽‍💻\"\n".repeat(5000);
        let plan=Plan::prepare(&j,"message","m",&owner(&text)).unwrap();
        assert!(plan.fits(&j,"message","m",512*1024,512,60*1024,None));
        assert!(plan.chunks.iter().all(|(_,v)|encoded_bytes(v)<=VALUE_BYTES));
        commit(&mut j,"m",plan);
        let old=j.entity("message","m").unwrap().1["content"][0]["text_ref"].clone();
        assert_eq!(read(&j,"message","m",&old).unwrap(),text);
        let next=Plan::prepare(&j,"message","m",&owner(&(text.clone()+" next"))).unwrap();
        assert_eq!(next.value["content"][0]["text_ref"]["generation"],old["generation"]);
        commit(&mut j,"m",next);
        let replaced=Plan::prepare(&j,"message","m",&owner("replacement")).unwrap();
        assert_ne!(replaced.value["content"][0]["text_ref"]["generation"],old["generation"]);
        commit(&mut j,"m",replaced);
        assert!(read(&j,"message","m",&old).is_none());
    }
    #[test]
    fn whole_thinking_budget_refusal_is_a_truthful_whole_group_fallback() {
        let j=ItemJournal::new("e",JournalConfig::default());
        let mut p=Plan::prepare(&j,"message","m",&owner(&"x".repeat(95*1024))).unwrap();
        assert!(!p.fits(&j,"message","m",64*1024,512,60*1024,None));
        p.fallback();
        assert!(p.fits(&j,"message","m",64*1024,512,60*1024,None));
        assert!(p.chunks.is_empty());
        assert_eq!(p.value["content"][0]["_preview_bytes"],95*1024);
        assert_eq!(p.value["content"][0]["_preview_shown"],256);
        let huge=Plan::prepare(&j,"message","large",&owner(&"x".repeat(600*1024))).unwrap();
        assert!(huge.chunks.is_empty());
        assert!(huge.value["content"][0].get("text_ref").is_none());
        assert_eq!(huge.value["content"][0]["_preview_bytes"],600*1024);
    }
    #[test]
    fn whole_thinking_foreign_manifest_cannot_read_or_remove_another_owner() {
        let mut j=ItemJournal::new("e",JournalConfig::default());
        let p=Plan::prepare(&j,"message","b",&owner("source B")).unwrap();commit(&mut j,"b",p);
        let foreign=j.entity("message","b").unwrap().1.clone();
        let r=foreign["content"][0]["text_ref"].clone();
        assert!(read(&j,"message","a",&r).is_none());
        assert!(keys(&j,"message","a",&foreign).is_empty());
        assert_eq!(read(&j,"message","b",&r).unwrap(),"source B");
    }
    #[test]
    fn whole_thinking_replanning_retained_owner_never_promotes_its_preview() {
        let mut j=ItemJournal::new("e",JournalConfig::default());let source="x".repeat(95*1024);
        let p=Plan::prepare(&j,"message","m",&owner(&source)).unwrap();commit(&mut j,"m",p);
        let mut value=j.entity("message","m").unwrap().1.clone();value["incomplete"]=json!(true);
        let original=value["content"][0]["text_ref"].clone();
        let p=Plan::prepare(&j,"message","m",&value).unwrap();
        assert_eq!(p.value["content"][0]["text_ref"],original);
        commit(&mut j,"m",p);
        assert_eq!(read(&j,"message","m",&original).unwrap(),source);
    }
    #[test]
    fn whole_thinking_staging_reserves_the_larger_old_owner_header() {
        let mut j=ItemJournal::new("e",JournalConfig::default());
        let mut old=owner("old");old["native"]=json!({"padding":"x".repeat(40000)});
        j.put("message","m",old).unwrap();
        let p=Plan::prepare(&j,"message","m",&owner(&"x".repeat(95*1024))).unwrap();
        assert!(!p.fits(&j,"message","m",110*1024,512,60*1024,None));
    }
}
