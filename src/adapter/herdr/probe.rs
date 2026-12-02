//! One finite, read-only observation per native backend connection.
use super::{DATA, Frame, frame, send_frame};
use crate::{machine::{Machine, canonical_id, parse_ioreg, parse_registry}, shared_files::{BoundedFiles, SharedFiles}};
use base64::Engine;
use serde_json::{Value, json};
use std::{path::PathBuf, sync::Arc, time::Duration};

#[derive(Clone)]
pub struct ProbeRoot { pub state_dir: PathBuf, pub epoch: String, files: Option<Arc<BoundedFiles>> }
impl ProbeRoot {
    pub fn new(state_dir: PathBuf, epoch: String) -> Self {
        let files = worker_result(BoundedFiles::new());
        Self { state_dir, epoch, files }
    }
    #[cfg(test)]
    pub(super) fn pending_local(&self) -> bool { self.files.as_ref().is_some_and(|files| files.is_busy()) }
}
fn worker_result(result: std::io::Result<Arc<BoundedFiles>>) -> Option<Arc<BoundedFiles>> {
    result.map_err(|_| crate::shared_files::diagnostic(crate::shared_files::Diagnostic::Worker)).ok()
}
#[cfg(test)]
mod worker_error_tests {
    use super::*;
    #[test]
    fn worker_start_failure_is_unknown_without_caller_sink_io() {
        let _initialize_logger = BoundedFiles::new().unwrap();
        let start = std::time::Instant::now();
        assert!(worker_result(Err(std::io::Error::other("injected worker allocation failure"))).is_none());
        assert!(start.elapsed() < Duration::from_millis(500));
    }
}
#[derive(Default)]
pub(super) struct Observation { pub machine: Machine, pub files_shared: SharedFiles }
impl Observation {
    pub fn facts(&self, record: &Value) -> crate::adapter::ResourceFacts {
        let mut facts = super::facts(record);
        // This connection's execution host is not evidence about hc remote inventory.
        if record.get("_vqro_machine").is_none() && !record["address"].as_str().is_some_and(|address| address.contains('/')) {
            facts.machine = self.machine.clone();
            facts.files_shared = self.files_shared.clone();
        }
        facts
    }
}

struct Probe<'a> {
    tx: &'a crate::queue::Sender<Vec<u8>>,
    rx: &'a mut crate::queue::Receiver<Frame>,
    next: &'a mut u64,
    deadline: tokio::time::Instant,
    methods: &'a Value,
}
impl Probe<'_> {
    async fn call(&mut self, method: &str, params: Value) -> Option<Value> {
        if tokio::time::Instant::now() >= self.deadline || !self.methods.as_array()?.iter().any(|m| m.as_str() == Some(method)) { return None; }
        let id = *self.next;
        *self.next += 1;
        let request = json!({"jsonrpc":"2.0", "id":id, "method":method, "params":params});
        send_frame(self.tx, frame(0, DATA, request.to_string().as_bytes())).ok()?;
        loop {
            let item = tokio::time::timeout_at(self.deadline, self.rx.recv()).await.ok()??;
            if item.value.channel != 0 || item.value.kind != DATA { continue; }
            // Native transport keeps its existing 16 MiB framing cap; a probe
            // accepts at most 8 KiB JSON and 4 KiB decoded source output.
            if item.value.payload.len() > 8192 { return None; }
            let reply: Value = serde_json::from_slice(&item.value.payload).ok()?;
            if reply["id"].as_u64() != Some(id) { continue; }
            if reply.get("error").is_some() { return None; }
            return reply.get("result").cloned();
        }
    }
    async fn file(&mut self, path: &str) -> Option<String> {
        let result = self.call("file.read", json!({"path":path,"offset":1,"limit":1})).await?;
        let text = result["text"].as_str()?;
        (text.len() <= 4096).then(|| text.to_string())
    }
    async fn exec(&mut self, argv: &[&str]) -> Option<String> {
        let result = self.call("machine.exec", json!({"argv":argv,"timeout":1.0})).await?;
        if result["code"].as_i64() != Some(0) || result["timed_out"] == true || result["truncated"] == true { return None; }
        let encoded = result["stdout"].as_str()?;
        if encoded.len() > 5500 { return None; }
        let bytes = base64::engine::general_purpose::STANDARD.decode(encoded).ok()?;
        if bytes.len() > 4096 { return None; }
        String::from_utf8(bytes).ok()
    }
}

pub(super) async fn observe(tx: &crate::queue::Sender<Vec<u8>>, rx: &mut crate::queue::Receiver<Frame>, next: &mut u64, methods: &Value, root: Option<&ProbeRoot>) -> Observation {
    let challenge = match root {
        Some(root) => match &root.files { Some(files) => files.create(&root.state_dir, &root.epoch).await, None => None },
        None => None,
    };
    // Local steps have separate caller bounds; physical filesystem syscalls
    // may finish later on the one bounded worker, never on the startup caller.
    let mut probe = Probe { tx, rx, next, methods, deadline: tokio::time::Instant::now() + Duration::from_secs(3) };
    let kernel = probe.file("/proc/sys/kernel/ostype").await;
    let mut registry = None;
    let os = if kernel.as_deref().map(str::trim) == Some("Linux") { "linux" } else {
        match probe.exec(&["uname", "-s"]).await.as_deref().map(str::trim) {
            Some("Linux") => "linux",
            Some("Darwin") => "macos",
            _ => {
                // A successful OS-native registry query is Windows source
                // evidence; merely naming reg.exe is never evidence.
                registry = probe.exec(&["reg.exe", "query", "HKLM\\SOFTWARE\\Microsoft\\Cryptography", "/v", "MachineGuid", "/reg:64"]).await.and_then(|text| parse_registry(&text));
                if registry.is_some() { "windows" } else { "unknown" }
            }
        }
    };
    let family = match os { "linux" | "macos" => "posix", "windows" => "windows", _ => "unknown" };
    let files_shared = if let Some(challenge) = challenge {
        let text = if let Some(path) = challenge.path().to_str() { probe.file(path).await } else { None };
        challenge.finish(text.as_deref(), family).await // cleanup must confirm before yes
    } else { SharedFiles::default() };
    let canonical = match os {
        "linux" => {
            let primary = probe.file("/etc/machine-id").await.and_then(|text| canonical_id("linux", &text));
            if primary.is_some() { primary } else { probe.file("/var/lib/dbus/machine-id").await.and_then(|text| canonical_id("linux", &text)) }
        }
        "macos" => probe.exec(&["/usr/sbin/ioreg", "-rd1", "-c", "IOPlatformExpertDevice"]).await.and_then(|text| parse_ioreg(&text)),
        "windows" => registry,
        _ => None,
    };
    let mut machine = Machine::from_canonical(os, canonical.as_deref());
    machine.source = Some("probe".into());
    Observation { machine, files_shared }
}
