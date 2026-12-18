#![cfg(target_os="linux")] // Real fork/flock inheritance and pidfd cleanup; no live endpoints.
#[path="support/python.rs"] mod test_python;

fn inherited_lock(case:&str) {
    let root=tempfile::Builder::new().prefix("psf").tempdir().unwrap();
    // The override only selects an immutable old CLI for a reproducible RED run.
    let binary=std::env::var_os("VQRO_TEST_BASELINE_CLI").unwrap_or_else(||env!("CARGO_BIN_EXE_vqro").into());
    let output=std::process::Command::new(test_python::python())
        .arg(std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/startup_state_lock.py"))
        .arg(binary).arg(root.path()).arg(case)
        .arg(vqro::store::STATE_LOCK_WAIT.as_secs_f64().to_string())
        .env_clear().env("HOME",root.path()).env("PATH",std::env::var_os("PATH").unwrap())
        .output().unwrap();
    assert!(output.status.success(),"{}\n{}",String::from_utf8_lossy(&output.stdout),String::from_utf8_lossy(&output.stderr));
    println!("{}",String::from_utf8_lossy(&output.stdout));
}

#[test]
fn ensure_core_waits_for_an_inherited_lock_that_releases_within_startup_bound() {
    inherited_lock("release");
}

#[test]
fn ensure_core_reports_the_same_error_if_an_inherited_lock_outlasts_startup_bound() {
    inherited_lock("held");
}
