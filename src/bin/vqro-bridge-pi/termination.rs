//! Bridge exit classification, separate from the native child's numeric status.
use std::sync::{Arc, Mutex};
use std::time::Duration;
use super::native::{Event, Exit, Native};

#[derive(Clone, Default)]
pub struct Failures(Arc<Mutex<Option<&'static str>>>);
impl Failures {
    pub fn observe(&self, event: &Event) {
        if let Event::ProtocolError(message) = event {
            let mut failure = self.0.lock().unwrap();
            if failure.is_none() {
                *failure = Some(if message == "native stdout closed while process remains alive" {
                    "native_stdout_eof"
                } else { "native_protocol" });
            }
        }
    }
    fn classify(&self, exit: Option<&Exit>, startup_unconfirmed: bool) -> (&'static str, u8) {
        match *self.0.lock().unwrap() {
            Some("native_stdout_eof") => return ("native_stdout_eof", 73),
            Some(_) => return ("native_protocol", 72),
            None => {}
        }
        if startup_unconfirmed { return ("startup_unconfirmed", 75); }
        match exit {
            Some(exit) if exit.observed => match exit.code {
                Some(0) if exit.success => ("native_clean", 0),
                Some(code) => ("native_nonzero", u8::try_from(code).ok().filter(|code|*code != 0).unwrap_or(70)),
                None => ("native_signal", 71),
            },
            _ => ("native_exit_unavailable", 74),
        }
    }
}

pub async fn refused(native: &Native, phase: &'static str) -> std::process::ExitCode {
    native.stop();
    let _ = tokio::time::timeout(Duration::from_secs(2), native.exited()).await;
    super::diagnostics::native_tail(native);
    // The cleanup kill is not evidence of what caused registration to fail.
    eprintln!("Pi bridge exit: classification=bridge_error native_exit=unavailable phase={phase}");
    std::process::ExitCode::FAILURE
}

pub async fn finish(native: &Native, failures: &Failures, startup: bool, phase: &'static str) -> std::process::ExitCode {
    // Remember whether startup failed before we deliberately stop its still-live child.
    // A signal caused by this cleanup is not the cause of the startup failure.
    // The stdout reader already allows 100 ms for EOF to meet natural process exit.
    // Join that observation before a cleanup kill can be mistaken for the native cause.
    let natural_exit = if startup && native.alive() {
        tokio::time::timeout(Duration::from_millis(100), native.exited()).await.ok()
    } else { None };
    let startup_unconfirmed = startup && native.alive() && natural_exit.is_none();
    native.stop();
    let exit = tokio::time::timeout(Duration::from_secs(2), native.exited()).await.ok();
    // Protocol/EOF observation can follow process wait; let the owned stdout reader finish.
    let _ = tokio::time::timeout(Duration::from_secs(1), native.drained()).await;
    let (class, code) = failures.classify(exit.as_ref(), startup_unconfirmed);
    let native_code = exit.as_ref().filter(|exit|exit.observed).and_then(|exit|exit.code)
        .map(|code|code.to_string()).unwrap_or_else(||"unavailable".into());
    super::diagnostics::native_tail(native);
    eprintln!("Pi bridge exit: classification={class} native_exit={native_code} phase={phase}");
    std::process::ExitCode::from(code)
}
