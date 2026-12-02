//! Opt-in identity-only native lifecycle hook; silent and inert without explicit pane context.
#[cfg(unix)]
fn main() {
    std::panic::set_hook(Box::new(|_| {}));
    let _ = std::panic::catch_unwind(vqro::session_observer::run);
}

// Native Windows observer transport/quoting is deliberately not qualified by this release.
#[cfg(not(unix))]
fn main() {}
