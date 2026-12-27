//! Opt-in allocator/RSS probe for a PRIVATE synthetic core. Never connects to another core.
//! Run with explicit VQRO_STATE_DIR/VQRO_SOCKET and an empty private extensions directory.
//! Counts requested live Rust allocation bytes (not allocator overhead or native allocations).
//! On Linux/glibc, also reports mallinfo2; creating STATE_DIR/probe-trim requests malloc_trim.
//! For the private provider_scale diagnostic, set VQRO_PROVIDER_SCALE_EXE to this probe,
//! VQRO_PROVIDER_SCALE_PROFILE=1 and VQRO_PROVIDER_SCALE_TELEMETRY to a private output file.
//! Its --provider-fixture mode requires an empty explicit extension directory; normal scale
//! assertions remain unchanged, while profiling alone adds a quiescent sampling interval.
use std::alloc::{GlobalAlloc, Layout, System};
use std::sync::atomic::{AtomicUsize, Ordering::Relaxed};
use std::time::{Duration, Instant};
use serde_json::json;

struct Counted;
static LIVE: AtomicUsize = AtomicUsize::new(0);
static PEAK: AtomicUsize = AtomicUsize::new(0);
static BLOCKS: AtomicUsize = AtomicUsize::new(0);
fn add(bytes: usize) { let live = LIVE.fetch_add(bytes, Relaxed) + bytes; PEAK.fetch_max(live, Relaxed); }
unsafe impl GlobalAlloc for Counted {
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        let ptr = unsafe { System.alloc(layout) };
        if !ptr.is_null() { add(layout.size()); BLOCKS.fetch_add(1, Relaxed); }
        ptr
    }
    unsafe fn dealloc(&self, ptr: *mut u8, layout: Layout) {
        LIVE.fetch_sub(layout.size(), Relaxed); BLOCKS.fetch_sub(1, Relaxed);
        unsafe { System.dealloc(ptr, layout); }
    }
    unsafe fn realloc(&self, ptr: *mut u8, old: Layout, size: usize) -> *mut u8 {
        let next = unsafe { System.realloc(ptr, old, size) };
        if !next.is_null() {
            if size >= old.size() { add(size - old.size()); } else { LIVE.fetch_sub(old.size() - size, Relaxed); }
        }
        next
    }
}
#[global_allocator] static ALLOCATOR: Counted = Counted;

// Controlled retained-object deltas, without concurrent RPC traffic. Same Core and Value types.
fn calibrate(state:std::path::PathBuf, socket:std::path::PathBuf) -> anyhow::Result<()> {
    let mut core = vqro::core::Core::new(vqro::store::Store::in_memory(), Some(state), socket, true)?;
    fn mark(phase:&str) { println!("{}", json!({"phase":phase,"requested_live":LIVE.load(Relaxed),"blocks":BLOCKS.load(Relaxed)})); }
    mark("empty_core");
    let items=(0..1500).map(|i|json!({"type":"text","text":format!("synthetic paragraph {i:04}: {}","x".repeat(580)),"style":"dim"})).collect::<Vec<_>>();
    let content=json!({"items":items,"title":"Synthetic panel","revision":0});
    mark("one_fixture");
    for i in 0..8 { core.live.insert(format!("agent-fixture-{i}"),(std::sync::Arc::new(content.clone()),"fixture".into(),1,0)); }
    mark("eight_live_copies");
    for i in 0..8 { core.emit("view.content",json!({"view":format!("agent-fixture-{i}"),"content":content})); }
    mark("eight_replay_records");
    let held=core.events.subscribe();
    for i in 0..64 { core.emit("view.content",json!({"view":"agent-fixture-0","content":content,"revision":i})); }
    mark("replay_plus_64_held_broadcasts");
    assert_eq!(core.events.len(),64);
    drop(held);
    mark("broadcast_receiver_dropped");
    let captured=core.capture_snapshot();
    mark("captured_snapshot");
    let materialized=captured.into_value();
    mark("materialized_snapshot");
    drop(materialized);
    mark("snapshot_dropped");
    core.live.clear();
    for i in 0..10_001 {core.emit("notify",json!({"text":"fixture eviction","revision":i}));}
    mark("live_cleared_replay_evicted");
    drop(content);
    drop(core);
    mark("core_dropped");
    Ok(())
}

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    // Refuse implicit default state/endpoint: accidentally inspecting a real core is not useful.
    let state = std::path::PathBuf::from(std::env::var("VQRO_STATE_DIR")?);
    let socket = std::path::PathBuf::from(std::env::var("VQRO_SOCKET")?);
    if std::env::args().any(|arg| arg == "--calibrate") {
        calibrate(state, socket)?;
        return Ok(());
    }
    // Opt-in provider-scale mode uses the SAME private core mechanism, with no
    // built-in backend and an explicitly empty extension directory. The controlled
    // test clients supply observations; no real backend or live endpoint is used.
    let provider_fixture=std::env::args().any(|arg|arg=="--provider-fixture");
    if provider_fixture {
        let extensions=std::path::PathBuf::from(std::env::var("VQRO_EXTENSIONS_DIR")?);
        anyhow::ensure!(std::fs::read_dir(extensions)?.next().is_none(),"provider probe requires an empty private extensions directory");
    }
    let backend=if provider_fixture{vqro::server::Backend::Extensions}else{vqro::server::Backend::Fake};
    let core = vqro::server::start(socket, state.clone(), !provider_fixture, backend, None)?;
    let lifetime = core.lock().unwrap().shutdown.clone();
    let start = Instant::now();
    loop {
        tokio::select! {
            _ = lifetime.stopped() => break,
            _ = tokio::time::sleep(Duration::from_secs(2)) => {}
        }
        let (live_encoded, views, broadcast_records, subscribers, seq,resources,providers) = {
            let c = core.lock().unwrap();
            (c.live_bytes, c.live.len(), c.events.len(), c.events.receiver_count(), c.seq,c.resources.len(),c.providers.len())
        };
        #[cfg_attr(not(target_os="linux"), allow(unused_mut))]
        let mut row = json!({"seconds":start.elapsed().as_secs_f64(), "requested_live":LIVE.load(Relaxed),
            "requested_peak":PEAK.load(Relaxed), "blocks":BLOCKS.load(Relaxed), "live_encoded":live_encoded,
            "views":views,"broadcast_records":broadcast_records,"subscribers":subscribers,"seq":seq,"resources":resources,"providers":providers});
        #[cfg(target_os="linux")]
        if let Ok(smaps) = std::fs::read_to_string("/proc/self/smaps_rollup") {
            for line in smaps.lines().skip(1) {
                let mut words = line.split_whitespace();
                if let (Some(name),Some(kib)) = (words.next(),words.next()) {
                    if let Ok(kib) = kib.parse::<u64>() { row[name.trim_end_matches(':')] = json!(kib*1024); }
                }
            }
        }
        #[cfg(all(target_os="linux", target_env="gnu"))] {
            if state.join("probe-trim").exists() {
                std::fs::remove_file(state.join("probe-trim"))?;
                row["malloc_trim"] = json!(unsafe { libc::malloc_trim(0) });
            }
            let info = unsafe { libc::mallinfo2() };
            row["glibc"] = json!({"arena":info.arena,"in_use":info.uordblks,"free":info.fordblks,"mmap":info.hblkhd});
        }
        println!("{row}");
    }
    vqro::server::shutdown(&core).await;
    Ok(())
}
