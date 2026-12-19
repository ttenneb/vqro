use super::*;
use std::sync::mpsc;
const EPOCH:&str="0123456789abcdef0123456789abcdef";
fn sample()->Event {Event::new(Kind::SlowStep)}
fn disabled(log:&Recorder) {let deadline=Instant::now()+Duration::from_secs(2);while !log.stats().disabled&&Instant::now()<deadline {std::thread::yield_now();}assert!(log.stats().disabled);}

#[test]
fn initialization_failure_counts_every_admitted_record_once() {
    let (entered,ready)=mpsc::channel();let (release,blocked)=mpsc::channel();
    let log=Recorder::spawn(EPOCH,true,move || {entered.send(()).unwrap();blocked.recv().unwrap();Err(io::Error::other("fixture initialization"))});
    ready.recv_timeout(Duration::from_secs(2)).unwrap();for _ in 0..4 {assert!(log.offer(sample(),"core","system"));}
    release.send(()).unwrap();disabled(&log);
    assert_eq!(log.stats().queued,0);assert_eq!(log.stats().dropped,4);
    assert!(!log.offer(sample(),"core","system"));assert_eq!(log.stats().dropped,5);
}

#[test]
fn idle_maintenance_failure_does_not_invent_an_inflight_record() {
    let (failed,ready)=mpsc::channel();
    let log=Recorder::spawn_with_idle(EPOCH,true,Duration::from_millis(1),move ||Ok(Box::new(move |bytes|{assert!(bytes.is_empty());failed.send(()).unwrap();Err(io::Error::other("fixture maintenance"))})));
    ready.recv_timeout(Duration::from_secs(2)).unwrap();disabled(&log);
    assert_eq!(log.stats().queued,0);assert_eq!(log.stats().dropped,0);
    assert!(!log.offer(sample(),"core","system"));assert_eq!(log.stats().dropped,1);
}

#[test]
fn failed_write_counts_current_plus_pending_once_and_refuses_following_admission() {
    let (entered,ready)=mpsc::channel();let (release,blocked)=mpsc::channel();
    let log=Recorder::test_writer(EPOCH,move |_| {entered.send(()).unwrap();blocked.recv().unwrap();Err(io::Error::other("fixture write"))});
    assert!(log.offer(sample(),"core","system"));ready.recv_timeout(Duration::from_secs(2)).unwrap();
    for _ in 0..4 {assert!(log.offer(sample(),"core","system"));}
    release.send(()).unwrap();disabled(&log);
    assert_eq!(log.stats().queued,0);assert_eq!(log.stats().dropped,5);
    assert!(!log.offer(sample(),"core","system"));assert_eq!(log.stats().dropped,6);
}
