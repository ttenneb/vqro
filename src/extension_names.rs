//! Public names are routing, never authentication. The store, supervisor and audit retain backing keys.
use std::collections::{BTreeMap,BTreeSet};
use serde::{Deserialize,Serialize};
use serde_json::{json,Value};
use crate::{rpc::RpcError,store::{Entries,Op}};
pub const KEY:&str="doc/vqro/extension-names";
pub const FEATURE:&str="extension-names@1";
pub const ABILITY:&str="ability/vqro.extension-names@1";
#[derive(Clone,Debug,Deserialize,Serialize,PartialEq,Eq)]
#[serde(deny_unknown_fields)]
pub struct Row {pub id:String,pub backing:String,pub aliases:Vec<String>}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Document {version:u64,entries:Vec<Row>}
#[derive(Clone,Debug,Default,PartialEq,Eq)]
pub struct Index {rows:BTreeMap<String,Row>,lookup:BTreeMap<String,String>}
fn invalid(why:impl Into<String>)->RpcError {RpcError::invalid(format!("extension names: {}",why.into()))}
fn identifier(name:&str)->bool {!name.is_empty()&&name.len()<=128&&name.bytes().all(|c|c.is_ascii_alphanumeric()||b"._-".contains(&c))}
fn canonical(name:&str)->bool {identifier(name)&&name.bytes().next().is_some_and(|c|c.is_ascii_lowercase())&&name.bytes().all(|c|c.is_ascii_lowercase()||c.is_ascii_digit()||c==b'-')&&!name.ends_with('-')&&!name.contains("--")}
impl Index {
    pub fn parse(value:&Value)->Result<Self,RpcError> {
        if crate::limits::encoded_bytes(value)>64*1024 {return Err(invalid("index exceeds 64 KiB"));}
        let doc:Document=serde_json::from_value(value.clone()).map_err(|e|invalid(e.to_string()))?;
        if doc.version!=1||doc.entries.len()>256 {return Err(invalid("version must be 1; at most 256 rows"));}
        let mut result=Self::default();
        for row in doc.entries {
            if !canonical(&row.id)||!identifier(&row.backing)||row.aliases.len()>16||row.aliases.iter().any(|n|!identifier(n)) {return Err(invalid("invalid name or more than 16 aliases"));}
            if result.rows.contains_key(&row.backing) {return Err(invalid("one canonical name per backing"));}
            let mut aliases=BTreeSet::new();
            for name in &row.aliases {if !aliases.insert(name){return Err(invalid("duplicate alias"));}}
            for name in std::iter::once(&row.id).chain(std::iter::once(&row.backing)).chain(row.aliases.iter()) {
                if result.lookup.get(name).is_some_and(|backing|backing!=&row.backing) {return Err(invalid("name collision, alias chain or cycle"));}
                result.lookup.insert(name.clone(),row.backing.clone());
            }
            result.rows.insert(row.backing.clone(),row);
        }
        Ok(result)
    }
    pub fn read(entries:&Entries)->Result<Self,RpcError> {
        let index=entries.get(KEY).map(|e|Self::parse(&e.value)).unwrap_or_else(||Ok(Self::default()))?;
        index.validate_namespace(entries)?;Ok(index)
    }
    fn validate_namespace(&self,entries:&Entries)->Result<(),RpcError> {
        for key in entries.keys() {if let Some(name)=key.strip_prefix("extension/") {if self.backing(name)!=name {return Err(invalid("public name collides with a backing declaration"));}}}
        Ok(())
    }
    pub fn backing<'a>(&'a self,name:&'a str)->&'a str {self.lookup.get(name).map(String::as_str).unwrap_or(name)}
    pub fn public<'a>(&'a self,name:&'a str)->&'a str {self.rows.get(name).map(|r|r.id.as_str()).unwrap_or(name)}
    pub fn key(&self,key:&str)->String {key.strip_prefix("extension/").map(|n|format!("extension/{}",self.backing(n))).unwrap_or_else(||key.to_string())}
    pub fn public_key(&self,key:&str)->String {key.strip_prefix("extension/").map(|n|format!("extension/{}",self.public(n))).unwrap_or_else(||key.to_string())}
    pub fn manifest_identity(&self,name:&str)->String {self.rows.get(name).map(|r|format!("{r:?}")).unwrap_or_else(||name.into())}
    pub fn retained_bytes(&self)->usize {self.rows.values().map(|r|r.id.len()+r.backing.len()+r.aliases.iter().map(String::len).sum::<usize>()+256).sum::<usize>()+self.lookup.iter().map(|(a,b)|a.len()+b.len()+64).sum::<usize>()}
    /// Normalize before authority checks. Aliases may never supply last-write-wins operations.
    pub fn normalize(&self,ops:Vec<Op>)->Result<Vec<Op>,RpcError> {
        let mut seen=BTreeSet::new();let mut result=Vec::with_capacity(ops.len());
        for mut op in ops {
            let key=match &mut op {Op::Set{key,..}|Op::Delete{key,..}=>key};
            *key=self.key(key);
            if key.starts_with("extension/")&&!seen.insert(key.clone()){return Err(invalid("duplicate operations for the same backing"));}
            result.push(op);
        }
        Ok(result)
    }
    /// Validate namespace reservations and newly introduced rows against the complete candidate.
    pub fn validate_transition(old:&Entries,next:&Entries)->Result<(),RpcError> {
        // Unreadable old metadata remains recoverable: unrelated writes/deletion are allowed.
        if old.get(KEY).map(|e|e.version)==next.get(KEY).map(|e|e.version)&&Self::read(old).is_err()&&Self::read(next).is_err(){return Ok(())}
        let index=Self::read(next)?;let previous=Self::read(old).unwrap_or_default();
        for (backing,row) in &index.rows {
            let installed=next.contains_key(&format!("extension/{backing}"));
            if !installed&&previous.rows.get(backing)!=Some(row){return Err(invalid("new mapping needs a declared backing in the resulting transaction"));}
        }
        Ok(())
    }
    fn name_field(&self,value:&mut Value,key:&str,canonical:bool) {
        if let Some(name)=value[key].as_str(){let name=self.backing(name);value[key]=json!(if canonical{self.public(name)}else{name});}
    }
    fn set_names(&self,value:&mut Value,key:&str,canonical:bool) {
        if let Some(names)=value.get_mut(key).and_then(Value::as_array_mut){for name in names {if let Some(text)=name.as_str(){let backing=self.backing(text);*name=json!(if canonical{self.public(backing)}else{backing});}}}
    }
    fn provider_field(&self,provider:&mut Value,canonical:bool) {
        // The core sentinel shares the name field, not extension custody or routing.
        if provider["display_status"]!="core" {self.name_field(provider,"name",canonical);}
    }
    pub fn dependencies(&self,deps:&mut Value,canonical:bool) {
        for field in ["needs","works_with"] {if let Some(rows)=deps.get_mut(field).and_then(Value::as_array_mut){for row in rows {self.name_field(row,"suggest",canonical);if let Some(providers)=row.get_mut("providers").and_then(Value::as_array_mut){for p in providers {self.provider_field(p,canonical);}}}}}
        if let Some(users)=deps.get_mut("used_by").and_then(Value::as_array_mut){for user in users {self.name_field(user,"name",canonical);}}
    }
    pub fn facts(&self,name:&str,value:&mut Value,canonical:bool) {
        if let Some(row)=self.rows.get(name) {
            let public=if canonical{&row.id}else{&row.backing};
            if value["manifest"].is_object(){value["manifest"]["name"]=json!(public);value["manifest"]["title"]=json!(public);}
            if canonical {value["public_name"]=json!(row.id);value["backing"]=json!(row.backing);value["aliases"]=json!(row.aliases);}
        }
        for field in ["needs","works_with"] {if let Some(rows)=value.get_mut("manifest").and_then(|m|m.get_mut(field)).and_then(Value::as_array_mut){for row in rows {if row.is_object(){self.name_field(row,"suggest",canonical);}}}}
        if let Some(deps)=value.get_mut("dependencies"){self.dependencies(deps,canonical);}
    }
    fn extensions(&self,value:&mut Value,canonical:bool) {
        if let Some(states)=value.get_mut("extensions").and_then(Value::as_object_mut){let old=std::mem::take(states);for(name,mut facts)in old {self.facts(&name,&mut facts,canonical);states.insert(if canonical{self.public(&name).into()}else{name},facts);}}
    }
    pub fn changes(&self,value:&mut Value,canonical:bool) {
        if canonical {if let Some(changes)=value.get_mut("changes").and_then(Value::as_array_mut){for c in changes {if let Some(key)=c["key"].as_str(){c["key"]=json!(self.public_key(key));}}}}
    }
    pub fn snapshot(&self,value:&mut Value,canonical:bool) {
        if canonical {if let Some(entries)=value.get_mut("entries").and_then(Value::as_object_mut){let raw=std::mem::take(entries);for(k,v)in raw {entries.insert(self.public_key(&k),v);}}}
        self.extensions(value,canonical);self.set_names(value,"safe_mode_allow",canonical);self.set_names(value,"provider_extensions",canonical);
    }
    /// Diagnostic names are projected at the same observation cut as their capabilities/status.
    pub fn diagnostics(&self,value:&mut Value,canonical:bool) {
        if let Some(rows)=value.get_mut("needs_unmet").and_then(Value::as_array_mut){for row in rows {self.name_field(row,"suggest",canonical);if let Some(providers)=row.get_mut("providers").and_then(Value::as_array_mut){for p in providers {self.provider_field(p,canonical);}}}}
        if let Some(rows)=value.get_mut("breaks").and_then(Value::as_array_mut){for row in rows {self.name_field(row,"name",canonical);}}
    }
    pub fn reply(&self,method:&str,value:&mut Value,canonical:bool) {
        match method {
            "workspace.snapshot"=>self.snapshot(value,canonical),
            "extension.list"=>self.extensions(value,canonical),
            "workspace.apply"|"workspace.revert"=>self.changes(value,canonical),
            "workspace.history"=>{if let Some(txns)=value.get_mut("txns").and_then(Value::as_array_mut){for t in txns {self.changes(t,canonical);}}},
            "command.invoke"=>{
                // Mutation summaries were projected at adoption, not with this later read fence.
                // Restart's target names were captured under its action lock too.
                self.set_names(value,"safe_mode_allow",canonical);
            },_=>{}
        }
    }
    fn unprojectable_event(&self,event:&Value)->bool {
        // A retired backing can have been reused as another extension's public spelling.
        // Never report that old runtime as the new declaration; resnapshot instead.
        event["type"]=="extension" && event["data"]["name"].as_str().is_some_and(|name|self.backing(name)!=name)
    }
    pub fn event(&self,event:&mut Value,canonical:bool) {
        match event["type"].as_str().unwrap_or("") {
            "entries"=>self.changes(&mut event["data"],canonical),
            "extension"=>self.name_field(&mut event["data"],"name",canonical),
            "safe_mode"=>{self.set_names(&mut event["data"],"allow",canonical);self.set_names(&mut event["data"],"provider_extensions",canonical);},_=>{}
        }
    }
}
/// Internal fence: raw evidence is unchanged, projection never consults a later Core.
#[derive(Clone,Debug)]
pub struct Event {pub raw:Value,pub index:std::sync::Arc<Index>,pub transition:bool}
impl std::ops::Deref for Event {type Target=Value;fn deref(&self)->&Value{&self.raw}}
impl Event {
    pub fn requires_resync(&self,canonical:bool)->bool {canonical&&(self.transition||self.index.unprojectable_event(&self.raw))}
    pub fn project(&self,canonical:bool)->Option<Value> {
        if self.requires_resync(canonical) {return None}
        let mut value=self.raw.clone();if canonical{self.index.event(&mut value,true);}Some(value)
    }
}
/// Broadcast has no ownership of fence allocations: only the byte-charged log (and the
/// current Core index) retain them. Eviction becomes ordinary canonical `missed` recovery.
#[derive(Debug)]
pub struct BroadcastEvent {
    pub raw:std::sync::Arc<Value>,index:std::sync::Weak<Index>,transition:bool,
    #[cfg(test)] deep_clones:std::sync::Arc<std::sync::atomic::AtomicUsize>,
}
impl Clone for BroadcastEvent {
    fn clone(&self)->Self {
        Self {raw:self.raw.clone(),index:self.index.clone(),transition:self.transition,
            #[cfg(test)] deep_clones:self.deep_clones.clone()}
    }
}
impl From<Event> for BroadcastEvent {
    // The charged log already retained its copy. Move the remaining payload into broadcast;
    // borrowing here would deep-clone every event again only to drop the original.
    fn from(event:Event)->Self {Self{raw:std::sync::Arc::new(event.raw),index:std::sync::Arc::downgrade(&event.index),transition:event.transition,
        #[cfg(test)] deep_clones:std::sync::Arc::new(std::sync::atomic::AtomicUsize::new(0))}}
}
impl std::ops::Deref for BroadcastEvent {type Target=Value;fn deref(&self)->&Value{&self.raw}}
impl BroadcastEvent {
    fn clone_raw(&self)->Value {
        #[cfg(test)] self.deep_clones.fetch_add(1,std::sync::atomic::Ordering::Relaxed);
        self.raw.as_ref().clone()
    }
    #[cfg(test)] pub(crate) fn deep_clone_counter(&self)->std::sync::Arc<std::sync::atomic::AtomicUsize> {self.deep_clones.clone()}
    pub fn retained_index(&self)->Option<std::sync::Arc<Index>> {self.index.upgrade()}
    /// Namespace recovery is independent of filters; inspect borrowed routing fields before
    /// cloning. Most events (including every panel) need no name projection at all.
    pub(crate) fn project_filtered(&self,canonical:bool,accept:impl FnOnce(&Value)->bool)->Result<Option<std::borrow::Cow<'_,Value>>,&'static str> {
        let index=if canonical {
            if self.transition{return Err("extension_names_changed")}
            let index=self.index.upgrade().ok_or("extension_name_fence_evicted")?;
            if index.unprojectable_event(&self.raw){return Err("extension_names_changed")}
            Some(index)
        } else {None};
        if !accept(&self.raw) {return Ok(None);}
        if let Some(index)=index.filter(|_|matches!(self.raw["type"].as_str(),Some("entries"|"extension"|"safe_mode"))) {
            let mut value=self.clone_raw();index.event(&mut value,true);
            Ok(Some(std::borrow::Cow::Owned(value)))
        } else {Ok(Some(std::borrow::Cow::Borrowed(&self.raw)))}
    }
    pub fn project(&self,canonical:bool)->Result<Value,&'static str> {
        Ok(match self.project_filtered(canonical,|_|true)?.expect("unfiltered event") {
            std::borrow::Cow::Owned(value)=>value,
            std::borrow::Cow::Borrowed(_)=>self.clone_raw(),
        })
    }
}
