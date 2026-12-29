//! Running image identity, captured once on a boot worker, never on a core/RPC critical path.
use sha2::{Digest, Sha256};
use std::{
    fs::File,
    io::Read,
    sync::{Arc, OnceLock},
};

#[derive(serde::Serialize)]
pub(crate) struct Build {
    pub(crate) sha256: String,
}

#[derive(Default)]
pub(crate) struct Pending {
    result: OnceLock<Result<Build, String>>,
}
impl Pending {
    pub(crate) fn known(&self) -> Option<&Build> {
        self.result.get().and_then(|result| result.as_ref().ok())
    }
    pub(crate) fn spawn(
        work: impl FnOnce() -> std::io::Result<String> + Send + 'static,
    ) -> Arc<Self> {
        let pending = Arc::new(Self::default());
        let worker = pending.clone();
        if let Err(error) = std::thread::Builder::new()
            .name("vqro-image-identity".into())
            .spawn(move || {
                let result = work()
                    .map(|sha256| Build { sha256 })
                    .map_err(|error| error.to_string());
                if let Err(error) = &result {
                    eprintln!("vqro: running image identity unavailable: {error}");
                }
                let _ = worker.result.set(result);
            })
        {
            eprintln!("vqro: running image identity worker unavailable: {error}");
            let _ = pending.result.set(Err(error.to_string()));
        }
        pending
    }
}
static RUNNING: OnceLock<Arc<Pending>> = OnceLock::new();

pub(crate) fn start() -> Arc<Pending> {
    RUNNING
        .get_or_init(|| {
            Pending::spawn(|| {
                // Linux exposes the running image even after pathname replacement. Elsewhere
                // pin an opened startup executable path; that limit is not kernel image proof.
                let image = if cfg!(target_os = "linux") {
                    File::open("/proc/self/exe")
                } else {
                    std::env::current_exe().and_then(File::open)
                };
                image.and_then(digest)
            })
        })
        .clone()
}
fn digest(mut image: impl Read) -> std::io::Result<String> {
    let mut hash = Sha256::new();
    let mut bytes = [0u8; 64 * 1024];
    loop {
        let count = image.read(&mut bytes)?;
        if count == 0 {
            break;
        }
        hash.update(&bytes[..count]);
    }
    Ok(hash
        .finalize()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{Duration, Instant};
    #[test]
    fn running_image_identity_is_started_once() {
        let first = start();
        let second = start();
        assert!(Arc::ptr_eq(&first, &second));
    }
    #[test]
    fn canonical_sha256_waits_for_injected_reader_completion() {
        let (entered, started) = std::sync::mpsc::channel();
        let (release, gate) = std::sync::mpsc::channel();
        let pending = Pending::spawn(move || {
            entered.send(()).map_err(std::io::Error::other)?;
            gate.recv().map_err(std::io::Error::other)?;
            super::digest(&b"abc"[..])
        });
        started.recv().unwrap();
        assert!(
            pending.result.get().is_none(),
            "reader is held before publication"
        );
        assert!(pending.known().is_none());
        release.send(()).unwrap();
        // Wait for RESULT publication, not merely a signal from inside the reader.
        // A completed error is observed immediately instead of looking like pending work.
        let result = pending.result.wait();
        let digest = &result.as_ref().expect("injected image hash failed").sha256;
        assert_eq!(digest.len(), 64);
        assert!(
            digest
                .bytes()
                .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
        );
        assert_eq!(
            digest,
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
    }
    #[test]
    fn held_background_hash_does_not_block_core_construction_or_snapshot() {
        let (entered, started) = std::sync::mpsc::channel();
        let (release, gate) = std::sync::mpsc::channel();
        let pending = Pending::spawn(move || {
            entered.send(()).unwrap();
            gate.recv().unwrap();
            Ok("a".repeat(64))
        });
        started.recv_timeout(Duration::from_secs(1)).unwrap();
        let before = Instant::now();
        let core = crate::core::Core::with_build(
            crate::store::Store::in_memory(),
            None,
            "unused".into(),
            false,
            pending.clone(),
        )
        .unwrap();
        assert!(before.elapsed() < Duration::from_millis(250));
        assert!(
            core.snapshot().get("build").is_none(),
            "pending is absent, never a matching placeholder"
        );
        release.send(()).unwrap();
        pending
            .result
            .wait()
            .as_ref()
            .expect("released hash failed");
        assert_eq!(core.snapshot()["build"]["sha256"], "a".repeat(64));
    }
    #[test]
    fn image_read_failure_stays_unknown_without_failing_the_core() {
        let pending = Pending::spawn(|| Err(std::io::Error::other("image unavailable")));
        let result = pending.result.wait();
        assert_eq!(
            result.as_ref().err().map(String::as_str),
            Some("image unavailable")
        );
        assert!(pending.known().is_none());
        let core = crate::core::Core::with_build(
            crate::store::Store::in_memory(),
            None,
            "unused".into(),
            false,
            pending,
        )
        .unwrap();
        assert!(core.snapshot().get("build").is_none());
        struct Broken;
        impl Read for Broken {
            fn read(&mut self, _: &mut [u8]) -> std::io::Result<usize> {
                Err(std::io::Error::other("image unavailable"))
            }
        }
        assert!(digest(Broken).is_err());
    }
    #[cfg(unix)]
    #[test]
    fn opened_image_survives_path_replacement() {
        let root = tempfile::tempdir().unwrap();
        let path = root.path().join("image");
        std::fs::write(&path, b"old").unwrap();
        let opened = File::open(&path).unwrap();
        let replacement = root.path().join("next");
        std::fs::write(&replacement, b"new").unwrap();
        std::fs::rename(replacement, &path).unwrap();
        assert_eq!(digest(opened).unwrap(), digest(&b"old"[..]).unwrap());
        assert_ne!(
            digest(File::open(path).unwrap()).unwrap(),
            digest(&b"old"[..]).unwrap()
        );
    }
}
