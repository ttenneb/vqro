//! Owned Unix endpoint cleanup, including initialization errors and observed replacements.
use super::{Listener, connect, unlink};

#[tokio::test]
async fn dropping_listener_retires_its_bound_socket_node() {
    let root = tempfile::Builder::new()
        .prefix("vbo")
        .tempdir_in("/tmp")
        .unwrap();
    let endpoint = root.path().join("p");
    let listener = Listener::bind(&endpoint).unwrap();
    assert!(endpoint.exists());
    drop(listener);
    assert!(!endpoint.exists());
}

#[tokio::test]
async fn dropping_old_listener_keeps_an_observed_replacement_listener() {
    use std::os::unix::fs::MetadataExt;
    let root = tempfile::Builder::new()
        .prefix("vbo")
        .tempdir_in("/tmp")
        .unwrap();
    let endpoint = root.path().join("p");
    let old = Listener::bind(&endpoint).unwrap();
    unlink(&endpoint);
    let replacement = Listener::bind(&endpoint).unwrap();
    let before = std::fs::symlink_metadata(&endpoint).unwrap();
    drop(old);
    let after = std::fs::symlink_metadata(&endpoint).unwrap();
    assert_eq!((before.dev(), before.ino()), (after.dev(), after.ino()));
    drop(
        connect(&endpoint)
            .await
            .expect("replacement still answers transport"),
    );
    drop(replacement);
    assert!(!endpoint.exists());
}

#[tokio::test]
async fn dropping_old_listener_leaves_replacement_files_and_symlinks_alone() {
    let root = tempfile::Builder::new()
        .prefix("vbo")
        .tempdir_in("/tmp")
        .unwrap();
    let endpoint = root.path().join("p");
    for symlink in [false, true] {
        let listener = Listener::bind(&endpoint).unwrap();
        unlink(&endpoint);
        let target = root.path().join("kept");
        if symlink {
            std::fs::write(&target, b"not a socket").unwrap();
            std::os::unix::fs::symlink(&target, &endpoint).unwrap();
        } else {
            std::fs::write(&endpoint, b"not a socket").unwrap();
        }
        drop(listener);
        assert_eq!(std::fs::read(&endpoint).unwrap(), b"not a socket");
        if symlink {
            assert!(
                std::fs::symlink_metadata(&endpoint)
                    .unwrap()
                    .file_type()
                    .is_symlink()
            );
        }
        std::fs::remove_file(&endpoint).unwrap();
    }
}
