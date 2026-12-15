use super::*;

#[test]
fn injected_client_delay_is_one_bounded_payload_free_line() {
    let (tx, rx) = mpsc::sync_channel(1);
    let mut reporter = Reporter::new(Sink(Some(tx)));
    let now = Instant::now();
    let mut trace = Trace::at(Layer::Client, "d:0123456789abcdef0123456789abcdef", now);
    trace.mark_at(Stage::Reply, now + Duration::from_millis(1500));
    assert!(reporter.offer_at(trace.record_at(now + Duration::from_millis(1500)), now));
    let line = rx.try_recv().unwrap().line();
    assert!(line.contains("slow_send_client"), "{line}");
    assert!(line.contains("reply_ms=1500"), "{line}");
    assert!(line.contains("slow=reply"), "{line}");
    assert!(rx.try_recv().is_err());
    assert!(!line.contains("0123456789abcdef"));
    assert!(line.len() < 512);
}

#[test]
fn fast_and_threshold_sends_are_silent_and_only_accepted_records_advance_limit() {
    let (tx, rx) = mpsc::sync_channel(1);
    let mut reporter = Reporter::new(Sink(Some(tx)));
    let now = Instant::now();
    let trace = Trace::at(Layer::Client, "private prompt /session/key", now);
    for ms in [0, 999, 1000] {
        assert!(!reporter.offer_at(trace.record_at(now + Duration::from_millis(ms)), now));
    }
    assert!(rx.try_recv().is_err());
    assert!(reporter.offer_at(trace.record_at(now + Duration::from_secs(2)), now));
    // Full handoff must not move last-accepted forward.
    assert!(!reporter.offer_at(trace.record_at(now + Duration::from_secs(2)), now + Duration::from_secs(2)));
    let line = rx.try_recv().unwrap().line();
    assert!(!line.contains("private")); assert!(!line.contains("/session"));
    assert!(reporter.offer_at(trace.record_at(now + Duration::from_secs(2)), now + Duration::from_secs(2)));
    assert!(rx.try_recv().unwrap().line().contains("suppressed=1"));
}

#[test]
fn every_bridge_delay_is_one_slow_line_in_the_right_stage() {
    for stage in [Stage::Owner, Stage::Preflight, Stage::Write, Stage::Ack] {
        let (tx, rx) = mpsc::sync_channel(1);
        let mut reporter = Reporter::new(Sink(Some(tx)));
        let now = Instant::now();
        let mut trace = Trace::at(Layer::Pi, "d:bridge-fixture", now);
        trace.mark_at(stage, now + Duration::from_millis(1500));
        assert!(reporter.offer_at(trace.record_at(now + Duration::from_millis(1500)), now));
        let line = rx.try_recv().unwrap().line();
        assert!(line.contains("slow_send_pi"));
        assert!(line.contains(&format!("{}_ms=1500", stage.name())), "{line}");
        assert!(line.contains(&format!("slow={}", stage.name())), "{line}");
        assert!(rx.try_recv().is_err());
    }
}

#[test]
fn durations_saturate_without_truncating_fields() {
    let now = Instant::now();
    let mut trace = Trace::at(Layer::Pi, "private session path and prompt", now);
    for stage in STAGES { trace.add(stage, Duration::MAX); }
    let mut record = trace.record_at(now); record.total = Duration::MAX; record.suppressed = u64::MAX;
    let line = record.line();
    assert!(line.len() + 1 <= MAX_LINE_BYTES, "{line}");
    for name in ["total", "owner", "preflight", "write", "ack"] {
        assert!(line.contains(&format!("{name}_ms=4294967295")), "{line}");
    }
    assert!(!line.contains("private"));
}

#[test]
fn blocked_writer_does_not_block_producer() {
    let (entered, ready) = mpsc::channel();
    let (release, wait) = mpsc::channel();
    let sink = Sink::spawn(move |_| { entered.send(()).unwrap(); let _ = wait.recv(); Ok(()) });
    let mut reporter = Reporter::new(sink);
    let now = Instant::now();
    let trace = Trace::at(Layer::Client, "d:fixture", now);
    assert!(reporter.offer_at(trace.record_at(now + Duration::from_secs(2)), now));
    ready.recv_timeout(Duration::from_secs(2)).unwrap();
    assert!(reporter.offer_at(trace.record_at(now + Duration::from_secs(2)), now + Duration::from_secs(2)));
    assert!(!reporter.offer_at(trace.record_at(now + Duration::from_secs(2)), now + Duration::from_secs(4)));
    release.send(()).unwrap(); release.send(()).unwrap();
}
