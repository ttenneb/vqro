//! Ephemeral read-only backend challenge. This observes one state-directory path,
//! not machine identity, arbitrary paths, or continuing filesystem reachability.
mod local;
mod diagnostics;
pub use local::{BoundedFiles, Challenge};
pub(crate) use diagnostics::{note as diagnostic, Diagnostic};
use serde::{Deserialize, Serialize};
use std::{io, path::Path};
#[cfg(unix)]
use std::io::Write;

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
pub struct SharedFiles {
    pub state: String,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub epoch: String,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub connection: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub root: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub source: Option<String>,
}
impl Default for SharedFiles {
    fn default() -> Self { Self { state: "unknown".into(), epoch: String::new(), connection: String::new(), root: None, source: None } }
}
impl SharedFiles {
    pub fn valid(&self) -> bool {
        matches!(self.state.as_str(), "yes" | "no" | "unknown") && self.epoch.len() <= 256 && self.connection.len() <= 128
            && self.root.as_ref().is_none_or(|root| !root.is_empty() && root.len() <= 4096 && !root.contains('\0'))
            && self.source.as_ref().is_none_or(|source| source.len() <= 64)
            && (self.state != "yes" || (!self.epoch.is_empty() && !self.connection.is_empty() && self.root.is_some()))
    }
}

/// NamedTempFile removes the nonce on completion, cancellation or reconnect.
/// No expected nonce is published in facts, history or logs.
#[derive(Debug)]
struct SetupError { removed: bool }
// A returned filesystem error is not proof that creation left no file.
impl From<io::Error> for SetupError { fn from(_: io::Error) -> Self { Self { removed: false } } }
#[derive(Clone, Copy)]
struct Removal { clean: bool, confirmed: bool }

struct FileChallenge {
    file: tempfile::NamedTempFile,
    expected: String,
    proof: SharedFiles,
}
impl FileChallenge {
    fn new(root: &Path, epoch: &str) -> Result<Self, SetupError> {
        if epoch.is_empty() || epoch.len() > 256 { return Err(io::Error::other("missing core epoch").into()); }
        let root = root.canonicalize()?;
        #[cfg(not(unix))]
        { let _ = root; return Err(io::Error::other("0600 challenge unsupported on this platform").into()); }
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let root_text = root.to_str().filter(|text| text.len() <= 4096).ok_or_else(|| io::Error::other("invalid state path"))?.to_string();
            let mut random = [0u8; 48];
            getrandom::fill(&mut random).map_err(io::Error::other)?;
            let connection = random[..16].iter().map(|byte| format!("{byte:02x}")).collect();
            let expected = random[16..].iter().map(|byte| format!("{byte:02x}")).collect::<String>() + "\n";
            let mut file = tempfile::Builder::new().prefix(".vqro-files-probe-").tempfile_in(&root)?;
            let setup: io::Result<()> = (|| {
                file.as_file().set_permissions(std::fs::Permissions::from_mode(0o600))?;
                file.write_all(expected.as_bytes())?;
                file.flush()
            })();
            if setup.is_err() { return Err(SetupError { removed: remove_nonce(file).confirmed }); }
            Ok(Self { file, expected, proof: SharedFiles { state: "unknown".into(), epoch: epoch.into(), connection, root: Some(root_text), source: Some("probe".into()) } })
        }
    }
    fn path(&self) -> &Path { self.file.path() }
    /// Consumes and removes the nonce immediately after readback, not after registration.
    fn finish(self, observed: Option<&str>, os_family: &str) -> (SharedFiles, bool) {
        self.finish_with(observed, os_family, remove_nonce)
    }
    fn finish_with(self, observed: Option<&str>, os_family: &str, remove: impl FnOnce(tempfile::NamedTempFile) -> Removal) -> (SharedFiles, bool) {
        let Self { file, expected, mut proof } = self;
        proof.state = match observed {
            Some(text) if text == expected => match os_family { "posix" => "yes", "windows" => "no", _ => "unknown" },
            Some(_) => "no",
            None => "unknown",
        }.into();
        let removal = remove(file);
        if !removal.clean { proof.state = "unknown".into(); }
        (proof, removal.confirmed)
    }
}

fn remove_attempts(mut remove: impl FnMut() -> io::Result<()>) -> Removal {
    if remove().is_ok() { return Removal { clean: true, confirmed: true }; }
    diagnostic(Diagnostic::RemovalRetry);
    let confirmed = match remove() { Ok(()) => true, Err(error) => error.kind() == io::ErrorKind::NotFound };
    if !confirmed { diagnostic(Diagnostic::RemovalUnknown); }
    Removal { clean: false, confirmed }
}
fn remove_nonce(file: tempfile::NamedTempFile) -> Removal {
    let path = file.path().to_owned();
    let mut file = Some(file);
    remove_attempts(|| match file.take() { Some(file) => file.close(), None => std::fs::remove_file(&path) })
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;
    #[test]
    fn returned_unlink_errors_retry_once_nonfatally() {
        diagnostics::initialize();
        let mut calls = 0;
        let failed = remove_attempts(|| { calls += 1; Err(io::Error::new(io::ErrorKind::PermissionDenied, "injected unlink error")) });
        assert_eq!(calls, 2);
        assert!(!failed.clean && !failed.confirmed);
        let mut calls = 0;
        let recovered = remove_attempts(|| {
            calls += 1;
            if calls == 1 { Err(io::Error::new(io::ErrorKind::PermissionDenied, "first unlink error")) } else { Ok(()) }
        });
        assert_eq!(calls, 2);
        assert!(!recovered.clean && recovered.confirmed); // unknown, but no retained file
    }
    #[test]
    fn matching_nonce_with_unknown_os_cannot_claim_a_negative_posix_fact() {
        let root = tempfile::tempdir().unwrap();
        for (family, expected) in [("unknown", "unknown"), ("future-os", "unknown"), ("windows", "no"), ("posix", "yes")] {
            let challenge = FileChallenge::new(root.path(), "epoch").unwrap();
            let text = std::fs::read_to_string(challenge.path()).unwrap();
            assert_eq!(challenge.finish(Some(&text), family).0.state, expected);
        }
    }
    #[test]
    fn fresh_private_nonce_removed_after_probe_and_on_cancellation() {
        use std::os::unix::fs::PermissionsExt;
        let root = tempfile::tempdir().unwrap();
        let first = FileChallenge::new(root.path(), "epoch").unwrap();
        let path = first.path().to_owned();
        assert_eq!(std::fs::metadata(&path).unwrap().permissions().mode() & 0o777, 0o600);
        let text = std::fs::read_to_string(&path).unwrap();
        let proof = first.finish(Some(&text), "posix").0;
        assert_eq!(proof.state, "yes");
        assert!(!path.exists());
        assert!(!serde_json::to_string(&proof).unwrap().contains(text.trim()));
        let second = FileChallenge::new(root.path(), "epoch").unwrap();
        let second_path = second.path().to_owned();
        let rejected = second.finish(Some(&text), "posix").0;
        assert_eq!(rejected.state, "no");
        assert_ne!(proof.connection, rejected.connection);
        assert!(!second_path.exists());
        let cancelled = FileChallenge::new(root.path(), "epoch").unwrap();
        let cancelled_path = cancelled.path().to_owned();
        drop(cancelled);
        assert!(!cancelled_path.exists());
    }
}
