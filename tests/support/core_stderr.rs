//! File-backed child diagnostics: no undrained pipe, and bounded failure output.
use std::{
    fs::{File, OpenOptions},
    io::{Read, Seek, SeekFrom},
    path::Path,
    process::Stdio,
};

const TAIL_BYTES: u64 = 64 * 1024;
const NAME: &str = "core.stderr";

/// Append across fixture restarts; the full log remains in the private fixture root.
pub fn capture(root: &Path) -> Stdio {
    let mut options = OpenOptions::new();
    options.create(true).append(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    options
        .open(root.join(NAME))
        .expect("open private core stderr")
        .into()
}

/// Called only on failure. Tolerate missing/unreadable logs rather than panic twice.
pub fn detail(root: &Path) -> String {
    let path = root.join(NAME);
    let tail = (|| -> std::io::Result<(u64, Vec<u8>)> {
        let mut file = File::open(&path)?;
        let size = file.metadata()?.len();
        file.seek(SeekFrom::Start(size.saturating_sub(TAIL_BYTES)))?;
        let mut bytes = Vec::new();
        file.take(TAIL_BYTES.min(size)).read_to_end(&mut bytes)?;
        Ok((size, bytes))
    })();
    match tail {
        Ok((size, bytes)) => format!(
            "core stderr ({}; last {} of {size} bytes):\n{}",
            path.display(),
            bytes.len(),
            String::from_utf8_lossy(&bytes)
        ),
        Err(error) => format!(
            "core stderr ({}): could not read log: {error}",
            path.display()
        ),
    }
}
