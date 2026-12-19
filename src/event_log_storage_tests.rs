use super::*;

fn line()->Vec<u8> {Record::new(Event::new(Kind::CoreStart),Epoch::parse("0123456789abcdef0123456789abcdef").unwrap(),1,1000,"core","system").line().unwrap()}

#[test]
fn directory_swap_keeps_lock_append_rotation_and_pruning_on_the_verified_root() {
    let root=tempfile::tempdir().unwrap();let selected=root.path().join("selected");let moved=root.path().join("moved");std::fs::create_dir(&selected).unwrap();
    let mut disk=Disk::open(&selected,1024,1000).unwrap();
    std::fs::rename(&selected,&moved).unwrap();std::fs::create_dir(&selected).unwrap();
    for _ in 0..5 {disk.append(&line(),1000).unwrap();}
    assert_eq!(std::fs::read_dir(&selected).unwrap().count(),0,"append/rotation must stay on the verified directory");
    assert!(moved.join("events.jsonl").exists());
    disk.maintain(RETENTION_MS+1001).unwrap();
    assert_eq!(std::fs::read_dir(&selected).unwrap().count(),0,"a swapped root must never get a lock, append, rotation or prune");
    assert!(moved.join(".events.lock").exists());
}

#[cfg(unix)]
#[test]
fn linked_lock_and_each_generation_are_refused_before_any_permission_or_byte_mutation() {
    use std::os::unix::fs::PermissionsExt;
    for name in [".events.lock","events.jsonl","events.jsonl.1","events.jsonl.2","events.jsonl.3"] {
        let root=tempfile::tempdir().unwrap();let victim=root.path().join("victim");let directory=root.path().join("logs");std::fs::create_dir(&directory).unwrap();
        let bytes=line();std::fs::write(&victim,&bytes).unwrap();std::fs::set_permissions(&victim,std::fs::Permissions::from_mode(0o640)).unwrap();
        std::fs::hard_link(&victim,directory.join(name)).unwrap();
        assert!(Disk::open(&directory,1024,1000).is_err(),"linked {name} must be refused");
        assert_eq!(std::fs::read(&victim).unwrap(),bytes);assert_eq!(std::fs::metadata(&victim).unwrap().permissions().mode()&0o777,0o640);
    }
}

#[cfg(unix)]
#[test]
fn startup_tightens_existing_generation_permissions_without_broadening_them() {
    use std::os::unix::fs::PermissionsExt;
    let root=tempfile::tempdir().unwrap();let path=root.path().join("events.jsonl.1");let bytes=line();
    std::fs::write(&path,&bytes).unwrap();std::fs::set_permissions(&path,std::fs::Permissions::from_mode(0o640)).unwrap();
    let _disk=Disk::open(root.path(),1024,1000).unwrap();
    assert_eq!(std::fs::metadata(&path).unwrap().permissions().mode()&0o777,0o600);
    assert_eq!(std::fs::read(&path).unwrap(),bytes);
}

#[cfg(unix)]
#[test]
fn pruning_rechecks_entry_links_instead_of_removing_unverified_aliases() {
    use std::os::unix::fs::PermissionsExt;
    let root=tempfile::tempdir().unwrap();let directory=root.path().join("logs");std::fs::create_dir(&directory).unwrap();let mut disk=Disk::open(&directory,1024,1000).unwrap();
    disk.append(&line(),1000).unwrap();std::fs::rename(directory.join("events.jsonl"),directory.join("saved")).unwrap();
    let victim=root.path().join("victim");std::fs::write(&victim,b"DO NOT MUTATE").unwrap();std::fs::set_permissions(&victim,std::fs::Permissions::from_mode(0o640)).unwrap();std::fs::hard_link(&victim,directory.join("events.jsonl")).unwrap();
    assert!(disk.maintain(RETENTION_MS+1001).is_err());
    assert_eq!(std::fs::read(&victim).unwrap(),b"DO NOT MUTATE");assert_eq!(std::fs::metadata(&victim).unwrap().permissions().mode()&0o777,0o640);
    assert!(directory.join("events.jsonl").exists(),"refusal leaves the alias untouched");
}
