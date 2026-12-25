//! Byte/count admission for retained native resource facts, including unpublished IO-recovery facts.
use std::collections::BTreeMap;
use crate::adapter::ResourceFacts;
use crate::rpc::RpcError;
use serde_json::json;

pub const MAX_FACT_BYTES: usize = 128 * 1024;
pub const MAX_RESOURCES: usize = 4096;
pub const MAX_RESOURCE_BYTES: usize = 32 * 1024 * 1024;

pub fn encoded_bytes(value: &impl serde::Serialize) -> usize {
    #[derive(Default)] struct Counter(usize);
    impl std::io::Write for Counter {
        fn write(&mut self, b: &[u8]) -> std::io::Result<usize> { self.0 = self.0.saturating_add(b.len()); Ok(b.len()) }
        fn flush(&mut self) -> std::io::Result<()> { Ok(()) }
    }
    let mut count = Counter::default();
    if serde_json::to_writer(&mut count, value).is_err() { usize::MAX } else { count.0 }
}

/// Both admission sizes come from one serialization of these facts. Private fields
/// keep callers from supplying an independently guessed whole-fact byte count.
#[derive(Clone, Copy, Debug)]
pub struct FactCharge {
    fact_bytes: usize,
    retained_bytes: usize,
}
impl FactCharge {
    pub fn retained_bytes(self) -> usize { self.retained_bytes }
}

pub fn measure(provider: &str, instance: &str, host: Option<&str>, facts: &ResourceFacts) -> FactCharge {
    let fact_bytes = encoded_bytes(facts);
    // ResourceFacts is a nonempty object with no fields named by this metadata.
    // Joining two nonempty objects removes two braces and adds one comma: -1 byte.
    // Key order cannot change encoded length. Equivalence tests pin the old merged object.
    let metadata_bytes = encoded_bytes(&json!({
        "id":"r18446744073709551615", "provider":provider, "adapter":provider,
        "instance":instance, "provider_generation":u64::MAX,
        // false is longer, so availability transitions never exceed this charge.
        "available":false, "stale":false, "host":host,
    }));
    let retained_bytes = if fact_bytes == usize::MAX || metadata_bytes == usize::MAX { usize::MAX }
        else { fact_bytes.checked_add(metadata_bytes - 1).unwrap_or(usize::MAX) };
    FactCharge { fact_bytes, retained_bytes }
}

pub fn charge(provider: &str, instance: &str, host: Option<&str>, facts: &ResourceFacts) -> usize {
    measure(provider, instance, host, facts).retained_bytes()
}

#[derive(Default,Clone)]
pub struct Admission {
    resources: BTreeMap<String, (String, String, usize)>,
    pending: BTreeMap<(String, String), usize>,
    references: BTreeMap<(String, String), usize>,
    counts: BTreeMap<String, usize>,
    bytes: usize,
}
impl Admission {
    pub fn has_provider(&self,name:&str)->bool{self.counts.get(name).copied().unwrap_or(0)>0}
    pub fn check(&self, provider: &str, reference: &str, charge: FactCharge) -> Result<(), RpcError> {
        let key = (provider.to_string(), reference.to_string());
        if charge.fact_bytes > MAX_FACT_BYTES { return Err(crate::provider::rejected("overloaded", format!("provider {provider}: whole facts record exceeds 128 KiB"))); }
        if !self.references.contains_key(&key) && self.counts.get(provider).copied().unwrap_or(0) >= MAX_RESOURCES {
            return Err(crate::provider::rejected("overloaded", format!("provider {provider}: resource count exceeds 4096")));
        }
        // Reserve the candidate in addition to current facts until its durable publication. A
        // failed write may need both the stale published record and its pending replacement.
        let projected = self.bytes.saturating_sub(self.pending.get(&key).copied().unwrap_or(0)).saturating_add(charge.retained_bytes);
        if projected > MAX_RESOURCE_BYTES { return Err(crate::provider::rejected("overloaded", format!("provider {provider}: retained resource facts exceed 32 MiB"))); }
        Ok(())
    }
    fn add_reference(&mut self, key: &(String, String)) {
        let count = self.references.entry(key.clone()).or_default();
        if *count == 0 { *self.counts.entry(key.0.clone()).or_default() += 1; }
        *count += 1;
    }
    fn remove_reference(&mut self, key: &(String, String)) {
        if let Some(count) = self.references.get_mut(key) {
            *count -= 1;
            if *count == 0 {
                self.references.remove(key);
                if let Some(count) = self.counts.get_mut(&key.0) {
                    *count -= 1;
                    if *count == 0 {self.counts.remove(&key.0);}
                }
            }
        }
    }
    pub fn resource(&mut self, id: &str, provider: &str, reference: &str, bytes: usize) {
        self.remove_resource(id);
        let key = (provider.into(), reference.into());
        self.add_reference(&key);
        self.bytes += bytes;
        self.resources.insert(id.into(), (key.0, key.1, bytes));
    }
    pub fn remove_resource(&mut self, id: &str) {
        if let Some((provider, reference, bytes)) = self.resources.remove(id) {
            self.bytes -= bytes; self.remove_reference(&(provider, reference));
        }
    }
    pub fn pending(&mut self, provider: &str, reference: &str, bytes: usize) {
        self.remove_pending(provider, reference);
        let key = (provider.into(), reference.into());
        self.add_reference(&key); self.bytes += bytes; self.pending.insert(key, bytes);
    }
    pub fn remove_pending(&mut self, provider: &str, reference: &str) {
        let key = (provider.into(), reference.into());
        if let Some(bytes) = self.pending.remove(&key) { self.bytes -= bytes; self.remove_reference(&key); }
    }
    pub fn clear_pending(&mut self) {
        let pending = std::mem::take(&mut self.pending);
        for (key, bytes) in pending { self.bytes -= bytes; self.remove_reference(&key); }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn facts(reference: &str) -> ResourceFacts {
        serde_json::from_value(json!({"backend_ref":reference,"kind":"terminal","state":"live","name":null,"title":null,"argv":[],"data":{}})).unwrap()
    }
    // Exact pre-optimization algorithm: independent of the new composition.
    fn legacy_charge(provider: &str, instance: &str, host: Option<&str>, facts: &ResourceFacts) -> usize {
        let mut value = serde_json::to_value(facts).unwrap_or(serde_json::Value::Null);
        value["id"] = json!("r18446744073709551615");
        value["provider"] = json!(provider); value["adapter"] = json!(provider);
        value["instance"] = json!(instance); value["provider_generation"] = json!(u64::MAX);
        value["available"] = json!(false); value["stale"] = json!(false); value["host"] = json!(host);
        encoded_bytes(&value)
    }
    fn same_charge(provider: &str, instance: &str, host: Option<&str>, facts: &ResourceFacts) -> FactCharge {
        let measured = measure(provider, instance, host, facts);
        assert_eq!(measured.fact_bytes, encoded_bytes(facts));
        assert_eq!(measured.retained_bytes(), legacy_charge(provider, instance, host, facts));
        assert_eq!(charge(provider, instance, host, facts), measured.retained_bytes());
        measured
    }
    // Existing accounting tests deliberately supply synthetic retained charges.
    fn reserved_charge(facts: &ResourceFacts, retained_bytes: usize) -> FactCharge {
        FactCharge { fact_bytes: encoded_bytes(facts), retained_bytes }
    }
    #[test]
    fn measured_sizes_match_legacy_normal_unicode_escaped_and_nested_facts() {
        for text in ["plain", "雪🛰️", "\"\\\n\t\r\u{0}"] {
            let mut f = facts(text);
            f.incarnation = text.into(); f.name = Some(text.into()); f.title = Some(text.into());
            f.cwd = Some(text.into()); f.argv = Some(vec![text.into(), String::new()]);
            f.status = json!({"nested":[null,true,1.25,{"text":text}]});
            f.exit = json!({"code":-1,"reason":text}); f.data = json!({text:[{"inside":[text,null]}]});
            let raw = serde_json::to_value(&f).unwrap();
            for key in ["id","provider","adapter","instance","provider_generation","available","stale","host"] {
                assert!(raw.get(key).is_none(), "facts/metadata keys must stay disjoint: {key}");
            }
            for host in [None, Some(text)] { same_charge(text, text, host, &f); }
        }
        same_charge("p", "i", None, &facts("empty"));
    }
    #[test]
    fn measured_sizes_match_legacy_numeric_extrema_and_populated_host_facts() {
        let mut f = facts("numeric-host");
        f.data = json!({"integers":[i64::MIN,i64::MAX,u64::MAX],"floats":[-0.0,1.0e-200,1.0e200]});
        f.status = json!({"nested":[{"minimum":i64::MIN,"maximum":u64::MAX,"negative_zero":-0.0}]});
        f.machine = crate::machine::Machine {id:Some("a".repeat(64)),os_family:"posix".into(),name:Some("fixture 雪".into()),source:Some("fixture".into())};
        f.files_shared = crate::shared_files::SharedFiles {state:"yes".into(),epoch:"epoch".into(),connection:"connection".into(),root:Some("/fixture/shared/雪".into()),source:Some("fixture".into())};
        assert!(f.machine.valid() && f.files_shared.valid());
        for host in [None, Some("host\\\"雪")] { same_charge("provider", "instance", host, &f); }
    }
    #[test]
    fn measured_whole_fact_boundaries_match_legacy_without_relaxing_limit() {
        for size in [MAX_FACT_BYTES-1, MAX_FACT_BYTES, MAX_FACT_BYTES+1] {
            let mut f = facts("boundary"); f.status = json!("");
            let overhead = encoded_bytes(&f); f.status = json!("x".repeat(size-overhead));
            let measured = same_charge("p", "i", Some("host"), &f);
            assert_eq!(measured.fact_bytes, size);
            assert_eq!(Admission::default().check("p", &f.backend_ref, measured).is_ok(), size <= MAX_FACT_BYTES);
        }
    }
    #[test]
    fn measured_resource_count_boundaries_keep_the_existing_limit() {
        for projected in [MAX_RESOURCES-1, MAX_RESOURCES, MAX_RESOURCES+1] {
            let mut admission = Admission::default();
            for index in 0..projected-1 {
                admission.resource(&format!("r{index}"), "p", &format!("f{index}"), 128);
            }
            let f = facts("new"); let measured = same_charge("p", "i", None, &f);
            assert_eq!(admission.check("p", "new", measured).is_ok(), projected <= MAX_RESOURCES);
            assert!(admission.check("p", "f0", measured).is_ok(), "existing reference does not add a count");
        }
    }
    #[test]
    fn measured_retained_boundaries_preserve_pending_replacement_accounting() {
        let f = facts("new"); let measured = same_charge("p", "i", Some("host"), &f);
        for projected in [MAX_RESOURCE_BYTES-1, MAX_RESOURCE_BYTES, MAX_RESOURCE_BYTES+1] {
            for replacing_pending in [false, true] {
                let mut admission = Admission::default();
                admission.pending("other", "held", projected-measured.retained_bytes());
                if replacing_pending { admission.pending("p", "new", 17); }
                assert_eq!(admission.check("p", "new", measured).is_ok(), projected <= MAX_RESOURCE_BYTES);
            }
        }
    }
    #[test]
    fn counts_whole_records_global_bytes_and_pending_are_bounded_and_reusable() {
        let mut admission = Admission::default();
        for i in 0..MAX_RESOURCES {
            let reference = format!("f{i}"); let f = facts(&reference);
            admission.check("p", &reference, reserved_charge(&f, 128)).unwrap();
            admission.resource(&format!("r{i}"), "p", &reference, 128);
        }
        assert_eq!(admission.check("p", "extra", reserved_charge(&facts("extra"), 128)).unwrap_err().kind(), "overloaded");
        admission.remove_resource("r0");
        admission.check("p", "extra", reserved_charge(&facts("extra"), 128)).unwrap();
        let mut giant = facts("giant"); giant.status = json!({"payload":"x".repeat(MAX_FACT_BYTES)});
        assert_eq!(admission.check("other", "giant", reserved_charge(&giant, 1)).unwrap_err().kind(), "overloaded");
        let mut bytes = Admission::default();
        bytes.pending("p", "pending", MAX_RESOURCE_BYTES - 100);
        let error = bytes.check("offender", "next", reserved_charge(&facts("next"), 200)).unwrap_err();
        assert!(error.message.contains("offender"));
        bytes.clear_pending();
        bytes.check("offender", "next", reserved_charge(&facts("next"), 200)).unwrap();
        bytes.pending("p", "same", 123); bytes.resource("r1", "p", "same", 456);
        bytes.remove_pending("p", "same"); bytes.remove_resource("r1");
        assert_eq!(bytes.bytes, 0);
        assert!(bytes.references.is_empty());
        assert!(bytes.counts.is_empty(),"retired provider names must not accumulate in the admission index");
    }
}
