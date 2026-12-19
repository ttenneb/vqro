//! Opt-in allocator/RSS probe for a PRIVATE synthetic core. Never connects to another core.
//! Run with explicit VQRO_STATE_DIR/VQRO_SOCKET and an empty private extensions directory.
//! Counts requested live Rust allocation bytes (not allocator overhead or native allocations).
//! On Linux/glibc, also reports mallinfo2; creating STATE_DIR/probe-trim requests malloc_trim.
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

#[cfg(all(target_os="linux", target_env="gnu"))]
mod glibc {
    #[repr(C)] #[derive(Default)]
    pub struct Info { pub arena:usize, ordblks:usize, smblks:usize, hblks:usize, pub hblkhd:usize, usmblks:usize, fsmblks:usize, pub uordblks:usize, pub fordblks:usize, keepcost:usize }
    extern "C" { pub fn mallinfo2() -> Info; pub fn malloc_trim(pad:usize) -> i32; }
}

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    // Refuse implicit default state/endpoint: accidentally inspecting a real core is not useful.
    let state = std::path::PathBuf::from(std::env::var("VQRO_STATE_DIR")?);
    let socket = std::path::PathBuf::from(std::env::var("VQRO_SOCKET")?);
    let core = vqro::server::start(socket, state.clone(), true, vqro::server::Backend::Fake, None)?;
    let lifetime = core.lock().unwrap().shutdown.clone();
    let start = Instant::now();
    loop {
        tokio::select! {
            _ = lifetime.stopped() => break,
            _ = tokio::time::sleep(Duration::from_secs(2)) => {}
        }
        let (live_encoded, views, broadcast_records, subscribers, seq) = {
            let c = core.lock().unwrap();
            (c.live_bytes, c.live.len(), c.events.len(), c.events.receiver_count(), c.seq)
        };
        let mut row = json!({"seconds":start.elapsed().as_secs_f64(), "requested_live":LIVE.load(Relaxed),
            "requested_peak":PEAK.load(Relaxed), "blocks":BLOCKS.load(Relaxed), "live_encoded":live_encoded,
            "views":views,"broadcast_records":broadcast_records,"subscribers":subscribers,"seq":seq});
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
                row["malloc_trim"] = json!(unsafe { glibc::malloc_trim(0) });
            }
            let info = unsafe { glibc::mallinfo2() };
            row["glibc"] = json!({"arena":info.arena,"in_use":info.uordblks,"free":info.fordblks,"mmap":info.hblkhd});
        }
        println!("{row}");
    }
    vqro::server::shutdown(&core).await;
    Ok(())
}
