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

async fn observe_end(native: &Native, stop_now: bool) -> Option<Exit> {
    if stop_now { native.stop(); }
    // Join the existing process/reader observations, not a second OS wait or EOF grace.
    // The original overall shutdown bound covers both together, never sequential budgets.
    let observed = tokio::time::timeout(Duration::from_secs(2), async {
        let (exit, _) = tokio::join!(native.exited(), native.drained());
        exit
    }).await.ok();
    if observed.is_none() { native.stop(); }
    observed
}

pub async fn refused(native: &Native, phase: &'static str) -> std::process::ExitCode {
    let _ = observe_end(native,true).await;
    super::diagnostics::native_tail(native);
    // The cleanup kill is not evidence of what caused registration to fail.
    eprintln!("Pi bridge exit: classification=bridge_error native_exit=unavailable phase={phase}");
    std::process::ExitCode::FAILURE
}

pub async fn finish(native: &Native, failures: &Failures, startup_unconfirmed: bool, phase: &'static str) -> std::process::ExitCode {
    // When transport ended, its reader owns EOF-to-exit arbitration and stop. Do not
    // race it with a cleanup kill or extra native metadata writes. A live unconfirmed
    // startup is stopped immediately, with cleanup never diagnosed as its cause.
    let exit = observe_end(native,startup_unconfirmed).await;
    let (class, code) = failures.classify(exit.as_ref(), startup_unconfirmed);
    let native_code = exit.as_ref().filter(|exit|exit.observed).and_then(|exit|exit.code)
        .map(|code|code.to_string()).unwrap_or_else(||"unavailable".into());
    super::diagnostics::native_tail(native);
    // The integer is ambiguous (Pi itself may exit 71/72). Say which side failed,
    // in fixed plain words, alongside the existing machine-readable classification.
    match class {
        "native_protocol"=>eprintln!("Pi bridge stopped: its native connection failed protocol checks; this is a bridge-generated exit code."),
        "native_stdout_eof"=>eprintln!("Pi bridge stopped: Pi closed its output while still running; this is a bridge-generated exit code."),
        "native_nonzero"=>eprintln!("Pi itself exited unsuccessfully; its numeric exit is reported below, not a bridge protocol failure."),
        "native_signal"=>eprintln!("Pi itself was terminated by a signal; the bridge reports code 71."),
        "startup_unconfirmed"=>eprintln!("Pi bridge stopped before startup: the native account or startup information could not be verified; no agent endpoint was registered (bridge exit 75)."),
        _=>{}
    }
    eprintln!("Pi bridge exit: classification={class} native_exit={native_code} phase={phase}");
    std::process::ExitCode::from(code)
}
