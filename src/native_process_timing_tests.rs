//! Inject clock boundaries rather than sleeping or starting a native runtime.
use super::*;

#[test]
fn queued_write_and_ack_intervals_are_exclusive_even_when_incomplete() {
    let started = std::time::Instant::now();
    let timing = NativeTiming::at(started);
    let ms = |n| started + Duration::from_millis(n);
    let times = timing.sample(ms(1500));
    assert_eq!(times.queued, Duration::from_millis(1500));
    assert_eq!(times.write, Duration::ZERO);
    assert_eq!(times.ack, Duration::ZERO);
    timing.write_started.store(500_000_000, Ordering::Relaxed);
    let times = timing.sample(ms(1500));
    assert_eq!(times.queued, Duration::from_millis(500));
    assert_eq!(times.write, Duration::from_millis(1000));
    assert_eq!(times.ack, Duration::ZERO);
    timing.write_done.store(700_000_000, Ordering::Relaxed);
    let times = timing.sample(ms(2200));
    assert_eq!(times.queued, Duration::from_millis(500));
    assert_eq!(times.write, Duration::from_millis(200));
    assert_eq!(times.ack, Duration::from_millis(1500));
}
