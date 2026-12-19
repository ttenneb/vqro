use super::*;

#[test]
fn slow_send_lines_keep_producer_wall_time_across_detached_handoff() {
    for layer in [Layer::Client, Layer::Pi] {
        let before = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_millis();
        let trace = Trace::new(layer, "fixture");
        let record = trace.record_at(Instant::now() + Duration::from_secs(2));
        let after = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_millis();
        let line = record.line();
        let values: Vec<_> = line.split_whitespace().filter_map(|p|p.strip_prefix("ts_unix_ms=")).collect();
        assert_eq!(values.len(), 1, "{line}");
        let timestamp = values[0].parse::<u128>().unwrap();
        assert!((before..=after).contains(&timestamp), "{line}");
        std::thread::sleep(Duration::from_millis(2));
        assert_eq!(record.line(), line, "writer must not resample the wall clock");
    }
}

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
fn pi_correlation_is_diagnostic_only_and_delivery_remains_separate() {
    let diagnostic = "d:client-id";
    let hash = Sha256::digest(diagnostic.as_bytes());
    let correlation = format!("vqro-send:{hash:x}");
    let mut trace = Trace::for_pi("semantic-native-delivery", Some(&correlation));
    trace.add(Stage::Ack, Duration::from_secs(2));
    let mut record = trace.record_at(Instant::now()); record.total = Duration::from_secs(2);
    let line = record.line();
    let wire_hash = Sha256::digest(correlation.as_bytes());
    let expected: String = wire_hash[..8].iter().map(|b|format!("{b:02x}")).collect();
    assert_eq!(trace.record.id, Trace::new(Layer::Client, diagnostic).record.id);
    assert!(line.contains(&format!("send=h:{expected}")), "{line}");
    assert!(line.contains(" delivery=h:"), "{line}");
    assert!(!line.contains(diagnostic)); assert!(!line.contains("semantic-native"));
    for untrusted in ["PRIVATE /session", "vqro-send:bad", "vqro-send:zzzzzzzzzzzzzzzz"] {
        let trace = Trace::for_pi("native", Some(untrusted));
        assert!(trace.record_at(Instant::now()).line().contains("send=invalid"));
    }
}

#[test]
fn valid_shape_sensitive_wire_correlation_is_hashed_not_copied() {
    let private = "0123456789abcdef".repeat(4);
    let correlation = format!("vqro-send:{private}");
    let trace = Trace::for_pi("native", Some(&correlation));
    let line = trace.record_at(Instant::now()).line();
    let digest = Sha256::digest(correlation.as_bytes());
    let expected: String = digest[..8].iter().map(|b|format!("{b:02x}")).collect();
    assert!(line.contains(&format!("send=h:{expected}")), "{line}");
    assert!(!line.contains("0123456789abcdef"), "caller material must never be copied: {line}");
    for bad in [format!("vqro-send:{}", "A".repeat(64)), format!("vqro-send:{}", "0".repeat(63)), format!("vqro-send:{}", "0".repeat(65))] {
        assert!(Trace::for_pi("native", Some(&bad)).record_at(Instant::now()).line().contains("send=invalid"));
    }
}

#[test]
fn durations_saturate_without_truncating_fields() {
    let now = Instant::now();
    let mut trace = Trace::at(Layer::Pi, "private session path and prompt", now);
    for stage in STAGES { trace.add(stage, Duration::MAX); }
    let mut record = trace.record_at(now); record.total = Duration::MAX; record.suppressed = u64::MAX; record.ts_unix_ms = u64::MAX;
    let line = record.line();
    assert!(line.len() + 1 <= MAX_LINE_BYTES, "{line}");
    for name in ["total", "owner", "preflight", "write", "ack"] {
        assert!(line.contains(&format!("{name}_ms=4294967295")), "{line}");
    }
    assert!(!line.contains("private"));
}

#[test]
fn client_log_reuses_existing_rotation_without_renaming_the_core_log() {
    let root = tempfile::tempdir().unwrap();
    let serve = root.path().join("serve.log");
    std::fs::write(&serve, b"core output").unwrap();
    let core_handle = std::fs::OpenOptions::new().append(true).open(&serve).unwrap();
    let path = root.path().join("client-timing.log");
    std::fs::write(&path, vec![b'x'; 2 * crate::ext_log::LOG_BYTES as usize]).unwrap();
    write_client(&path, "vqro: slow_send_client fixture").unwrap();
    assert_eq!(std::fs::read(&serve).unwrap(), b"core output");
    assert_eq!(core_handle.metadata().unwrap().len(), 11);
    assert_eq!(std::fs::read(&path).unwrap(), b"vqro: slow_send_client fixture\n");
    assert_eq!(std::fs::metadata(path.with_extension("log.1")).unwrap().len(), crate::ext_log::LOG_BYTES);
    std::fs::write(&path, vec![b'x'; crate::ext_log::LOG_BYTES as usize-8]).unwrap();
    write_client(&path, "next complete diagnostic line").unwrap();
    for file in [&path, &path.with_extension("log.1")] {
        assert!(std::fs::metadata(file).unwrap().len() <= crate::ext_log::LOG_BYTES);
    }
}

#[cfg(unix)]
#[test]
fn client_log_is_user_only_and_refuses_a_linked_destination() {
    use std::os::unix::fs::{PermissionsExt,symlink};
    let root=tempfile::tempdir().unwrap();let state=root.path().join("state");
    std::fs::create_dir(&state).unwrap();std::fs::set_permissions(&state,std::fs::Permissions::from_mode(0o700)).unwrap();
    let path=state.join("client-timing.log");
    // A legacy umask-created log is tightened (bits only removed), never broadened.
    std::fs::write(&path,b"older line\n").unwrap();std::fs::set_permissions(&path,std::fs::Permissions::from_mode(0o644)).unwrap();
    write_client(&path,"vqro: slow_send_client fixture").unwrap();
    for file in [path.clone(),state.join("client-timing.log.lock")] {
        assert_eq!(std::fs::metadata(&file).unwrap().permissions().mode()&0o777,0o600,"{}",file.display());
    }
    assert_eq!(std::fs::read(&path).unwrap(),b"older line\nvqro: slow_send_client fixture\n");
    // A linked active log is refused; its target is never written.
    let target=root.path().join("elsewhere.log");std::fs::write(&target,b"target").unwrap();
    std::fs::remove_file(&path).unwrap();symlink(&target,&path).unwrap();
    assert!(write_client(&path,"vqro: slow_send_client fixture").is_err());
    assert_eq!(std::fs::read(&target).unwrap(),b"target");
    // A group-writable state directory is refused rather than repaired.
    std::fs::remove_file(&path).unwrap();std::fs::set_permissions(&state,std::fs::Permissions::from_mode(0o770)).unwrap();
    assert!(write_client(&path,"vqro: slow_send_client fixture").is_err());
    assert!(!path.exists());
}

#[test]
fn bridge_directory_swap_keeps_all_operations_on_the_verified_directory() {
    let root=tempfile::tempdir().unwrap();let selected=root.path().join("selected");std::fs::create_dir(&selected).unwrap();
    let original=root.path().join("original");
    let path=selected.join("bridge-timing.log");
    std::fs::write(&path,vec![b'x';2*crate::ext_log::LOG_BYTES as usize]).unwrap();
    write_bridge_after_prepare(&path,"vqro: safe fixture",|| {
        std::fs::rename(&selected,&original).unwrap();std::fs::create_dir(&selected).unwrap();
        std::fs::write(selected.join("bridge-timing.log"),b"unrelated replacement").unwrap();
    }).unwrap();
    assert_eq!(std::fs::read(selected.join("bridge-timing.log")).unwrap(),b"unrelated replacement");
    assert_eq!(std::fs::read(original.join("bridge-timing.log")).unwrap(),b"vqro: safe fixture\n");
    assert_eq!(std::fs::metadata(original.join("bridge-timing.log.1")).unwrap().len(),crate::ext_log::LOG_BYTES);
    assert!(!selected.join("bridge-timing.log.lock").exists());
}

#[cfg(unix)]
#[test]
fn bridge_refuses_links_and_unsafe_directories_without_mutating_targets() {
    use std::os::unix::fs::{symlink,PermissionsExt};
    let root=tempfile::tempdir().unwrap();
    for leaf in ["bridge-timing.log","bridge-timing.log.lock","bridge-timing.log.1"] {
        let directory=root.path().join(leaf.replace('.',"-"));std::fs::create_dir(&directory).unwrap();
        let target=root.path().join(format!("unrelated-{leaf}"));
        let original=vec![b'p';2*crate::ext_log::LOG_BYTES as usize];std::fs::write(&target,&original).unwrap();
        std::fs::set_permissions(&target,std::fs::Permissions::from_mode(0o640)).unwrap();
        symlink(&target,directory.join(leaf)).unwrap();
        assert!(write_bridge(&directory.join("bridge-timing.log"),"must not write").is_err(),"accepted {leaf} link");
        assert_eq!(std::fs::read(&target).unwrap(),original,"must never trim unrelated target");
        assert_eq!(std::fs::metadata(&target).unwrap().permissions().mode()&0o777,0o640);
    }
    let linked=root.path().join("linked-root");symlink(root.path(),&linked).unwrap();
    assert!(write_bridge(&linked.join("bridge-timing.log"),"must not write").is_err());
    assert!(write_bridge(&linked.join("must-not-create/bridge-timing.log"),"must not write").is_err());
    assert!(!root.path().join("must-not-create").exists());
    let hardlink=root.path().join("hardlink");std::fs::create_dir(&hardlink).unwrap();
    let target=root.path().join("unrelated-hardlink");std::fs::write(&target,b"private target").unwrap();
    std::fs::hard_link(&target,hardlink.join("bridge-timing.log")).unwrap();
    assert!(write_bridge(&hardlink.join("bridge-timing.log"),"must not write").is_err());
    assert_eq!(std::fs::read(&target).unwrap(),b"private target");
    let insecure=root.path().join("insecure");std::fs::create_dir(&insecure).unwrap();
    std::fs::set_permissions(&insecure,std::fs::Permissions::from_mode(0o777)).unwrap();
    assert!(write_bridge(&insecure.join("bridge-timing.log"),"must not write").is_err());
    assert_eq!(std::fs::read_dir(&insecure).unwrap().count(),0);
    let nonregular=root.path().join("nonregular");std::fs::create_dir(&nonregular).unwrap();
    std::fs::create_dir(nonregular.join("bridge-timing.log")).unwrap();
    assert!(write_bridge(&nonregular.join("bridge-timing.log"),"must not write").is_err());
}

#[cfg(unix)]
#[test]
fn bridge_existing_permission_repair_only_removes_bits() {
    use std::os::unix::fs::PermissionsExt;
    let root=tempfile::tempdir().unwrap();let path=root.path().join("bridge-timing.log");
    std::fs::write(&path,b"existing\n").unwrap();
    std::fs::set_permissions(&path,std::fs::Permissions::from_mode(0o640)).unwrap();
    write_bridge(&path,"safe line").unwrap();
    let mode=std::fs::metadata(&path).unwrap().permissions().mode()&0o777;
    assert_eq!(mode&!0o640,0,"repair must not grant a previously absent permission");assert_eq!(mode,0o600);
}

#[test]
fn bridge_private_permissions_and_rotation_preserve_open_readers() {
    let root=tempfile::tempdir().unwrap();let path=root.path().join("bridge-timing.log");
    std::fs::write(&path,vec![b'x';crate::ext_log::LOG_BYTES as usize]).unwrap();
    let reader=std::fs::File::open(&path).unwrap();
    write_bridge(&path,"vqro: slow_send_pi fixture ts_unix_ms=1").unwrap();
    assert_eq!(reader.metadata().unwrap().len(),crate::ext_log::LOG_BYTES);
    for file in [&path,&path.with_extension("log.1"),&path.with_extension("log.lock")] {
        assert!(std::fs::metadata(file).unwrap().len()<=crate::ext_log::LOG_BYTES);
        #[cfg(unix)]
        {use std::os::unix::fs::PermissionsExt;assert_eq!(std::fs::metadata(file).unwrap().permissions().mode()&0o777,0o600);}
    }
    assert_eq!(std::fs::read_dir(root.path()).unwrap().count(),3);
}

#[test]
#[ignore = "subprocess-only private multiwriter fixture"]
fn bridge_writer_child() {
    let path=std::path::PathBuf::from(std::env::var_os("BRIDGE_TIMING_FIXTURE").expect("private fixture only"));
    let mut record=Trace::for_pi("PRIVATE delivery /session token=SECRET",None).record_at(Instant::now());
    record.total=Duration::from_secs(2);
    for n in 0..2500 {record.suppressed=n;write_bridge(&path,&record.line()).unwrap();}
}

#[test]
fn bridge_multiple_process_writers_share_one_bounded_rotation() {
    let root=tempfile::tempdir().unwrap();let path=root.path().join("bridge-timing.log");
    let mut children=Vec::new();
    for _ in 0..4 {
        children.push(std::process::Command::new(std::env::current_exe().unwrap()).env_clear()
            .env("HOME",root.path()).env("BRIDGE_TIMING_FIXTURE",&path)
            .args(["--exact","send_timing::tests::bridge_writer_child","--ignored"])
            .stdout(std::process::Stdio::null()).spawn().unwrap());
    }
    for mut child in children {assert!(child.wait().unwrap().success());}
    assert_eq!(std::fs::read_dir(root.path()).unwrap().count(),3);
    for file in [&path,&path.with_extension("log.1")] {
        let bytes=std::fs::read(file).unwrap();assert!(bytes.len()<=crate::ext_log::LOG_BYTES as usize);
        let text=String::from_utf8(bytes).unwrap();assert!(text.ends_with('\n'));
        for line in text.lines() {
            assert!(line.starts_with("vqro: slow_send_pi send=h:"),"{line}");
            assert_eq!(line.matches("ts_unix_ms=").count(),1,"{line}");
            for secret in ["PRIVATE","SECRET","/session"] {assert!(!line.contains(secret));}
        }
    }
}

#[test]
fn bridge_lock_and_storage_errors_do_not_wait_on_producer() {
    let root=tempfile::tempdir().unwrap();let path=root.path().join("bridge-timing.log");
    let directory=private_file::Directory::new(&path).unwrap();
    let lock=directory.lock_file().unwrap();lock.lock().unwrap();
    let (entered,ready)=mpsc::channel();let (done,finished)=mpsc::channel();
    let sink=Sink::spawn(move |line| {entered.send(()).unwrap();let result=write_bridge(&path,line);done.send(()).unwrap();result});
    let mut reporter=Reporter::new(sink);let now=Instant::now();let trace=Trace::new(Layer::Pi,"fixture");
    let mut record=trace.record_at(now);record.total=Duration::from_secs(2);
    assert!(reporter.offer_at(record,now));ready.recv_timeout(Duration::from_secs(2)).unwrap();
    assert!(reporter.offer_at(record,now+INTERVAL));
    assert!(!reporter.offer_at(record,now+INTERVAL*2));
    assert_eq!(reporter.suppressed,1);
    assert!(finished.try_recv().is_err());drop(lock);
    for _ in 0..2 {finished.recv_timeout(Duration::from_secs(5)).unwrap();}
    let notdir=root.path().join("not-directory");std::fs::write(&notdir,b"blocked storage").unwrap();
    assert!(write_bridge(&notdir.join("bridge-timing.log"),"safe diagnostic").is_err());
    // A full storage result is discarded by the detached worker, with no retry or replay.
    let (failed,observed)=mpsc::channel();
    let sink=Sink::spawn(move |_|{failed.send(()).unwrap();Err(std::io::Error::from(std::io::ErrorKind::StorageFull))});
    let mut reporter=Reporter::new(sink);assert!(reporter.offer_at(record,now));
    observed.recv_timeout(Duration::from_secs(2)).unwrap();
    assert!(reporter.offer_at(record,now+INTERVAL));observed.recv_timeout(Duration::from_secs(2)).unwrap();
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
