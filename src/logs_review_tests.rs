use super::{
    tests::{append, args, event, event_line},
    *,
};
use serde_json::{Value, json};
use std::fs;

#[cfg(unix)]
#[test]
fn read_boundary_refuses_symlinked_roots_leaves_and_backups() {
    use std::os::unix::fs::symlink;
    let root = tempfile::tempdir().unwrap();
    let selected = root.path().join("selected");
    let outside = root.path().join("outside");
    fs::create_dir(&selected).unwrap();
    fs::create_dir(&outside).unwrap();
    fs::write(outside.join("events.jsonl"), event_line(1)).unwrap();
    for leaf in ["events.jsonl", "events.jsonl.1"] {
        symlink(outside.join("events.jsonl"), selected.join(leaf)).unwrap();
        assert!(
            Reader::new(selected.clone(), &args(&[]))
                .and_then(|mut r| r.poll())
                .is_err(),
            "must refuse linked {leaf}"
        );
        fs::remove_file(selected.join(leaf)).unwrap();
    }
    let alias = root.path().join("alias");
    symlink(&outside, &alias).unwrap();
    assert!(
        Reader::new(alias, &args(&[]))
            .and_then(|mut r| r.poll())
            .is_err()
    );
}
#[cfg(unix)]
#[test]
fn read_boundary_refuses_fifo_and_hardlinks_without_mutation() {
    use std::os::unix::{ffi::OsStrExt, fs::PermissionsExt};
    let root = tempfile::tempdir().unwrap();
    let path = root.path().join("events.jsonl");
    let name = std::ffi::CString::new(path.as_os_str().as_bytes()).unwrap();
    assert_eq!(unsafe { libc::mkfifo(name.as_ptr(), 0o600) }, 0);
    assert!(
        Reader::new(root.path().into(), &args(&[]))
            .and_then(|mut r| r.poll())
            .is_err()
    );
    fs::remove_file(&path).unwrap();
    let source = root.path().join("outside");
    fs::write(&source, event_line(1)).unwrap();
    fs::hard_link(&source, &path).unwrap();
    assert!(
        Reader::new(root.path().into(), &args(&[]))
            .and_then(|mut r| r.poll())
            .is_err()
    );
    fs::remove_file(&path).unwrap();
    fs::write(&path, event_line(2)).unwrap();
    fs::set_permissions(&path, fs::Permissions::from_mode(0o640)).unwrap();
    let before = path.metadata().unwrap();
    let mut reader = Reader::new(root.path().into(), &args(&[])).unwrap();
    assert_eq!(reader.poll().unwrap().records, vec![event(2)]);
    assert_eq!(
        path.metadata().unwrap().permissions().mode(),
        before.permissions().mode()
    );
    assert_eq!(
        path.metadata().unwrap().modified().unwrap(),
        before.modified().unwrap()
    );
    assert!(!root.path().join(".events.lock").exists());
}
#[test]
fn following_stays_bound_to_the_original_read_only_directory() {
    let root = tempfile::tempdir().unwrap();
    let selected = root.path().join("selected");
    fs::create_dir(&selected).unwrap();
    fs::write(selected.join("events.jsonl"), event_line(1)).unwrap();
    let mut reader = Reader::new(selected.clone(), &args(&["--follow"])).unwrap();
    reader.poll().unwrap();
    let retained = root.path().join("retained");
    fs::rename(&selected, &retained).unwrap();
    fs::create_dir(&selected).unwrap();
    fs::write(selected.join("events.jsonl"), event_line(999)).unwrap();
    append(&retained.join("events.jsonl"), &event_line(2));
    assert_eq!(reader.poll().unwrap().records, vec![event(2)]);
}
#[test]
fn interleaved_and_gapped_sequences_are_never_discarded_in_history_or_follow() {
    let root = tempfile::tempdir().unwrap();
    let path = root.path().join("events.jsonl");
    fs::write(
        &path,
        format!(
            "{}{}{}{}",
            event_line(9),
            event_line(2),
            event_line(7),
            event_line(1)
        ),
    )
    .unwrap();
    let mut reader = Reader::new(root.path().into(), &args(&["--follow"])).unwrap();
    assert_eq!(
        reader.poll().unwrap().records,
        vec![event(9), event(2), event(7), event(1)]
    );
    append(&path, &format!("{}{}", event_line(20), event_line(3)));
    fs::rename(&path, root.path().join("events.jsonl.1")).unwrap();
    fs::write(&path, event_line(4)).unwrap();
    assert_eq!(
        reader.poll().unwrap().records,
        vec![event(20), event(3), event(4)]
    );
    assert!(reader.poll().unwrap().records.is_empty());
}
#[test]
fn json_escapes_del_c0_c1_format_and_line_separators_without_changing_values() {
    let value = json!({"field":"\u{0000}\u{001b}\u{007f}\u{0085}\u{202e}\u{2028}\u{2029}"});
    let encoded = safe_json(&value).unwrap();
    for control in [
        '\u{0000}', '\u{001b}', '\u{007f}', '\u{0085}', '\u{202e}', '\u{2028}', '\u{2029}',
    ] {
        assert!(!encoded.contains(control));
    }
    assert_eq!(serde_json::from_str::<Value>(&encoded).unwrap(), value);
}
