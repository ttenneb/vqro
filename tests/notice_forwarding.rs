//! Feed real Rust principal forwarding into the actual Python launch/notifier/coordination handlers.
//! Native execution and storage are private in-memory fixtures; no socket, credentials or model.
use serde_json::{json, Value};
use std::process::Command;
use vqro::principal::Attribution;
#[path="support/python.rs"] mod test_python;

#[test]
fn real_forwarded_metadata_drives_the_end_to_end_launch_notice_path() {
    let home=tempfile::tempdir().unwrap();
    for (principal,initiator,owner) in [("p:lead","p:lead",false),("p:owner","p:owner",true),("p:owner","p:lead",false)] {
        let root=Attribution::for_actor(initiator,&mut json!({})).unwrap().forwarded(principal,Some(initiator));
        let forwarded=Attribution::for_actor("extension:pi",&mut json!({})).unwrap().forwarded(principal,Some(initiator));
        let notifier=Attribution::for_actor("extension:agent-notices",&mut json!({})).unwrap()
            .forwarded("extension:agent-notices",Some("extension:agent-notices"));
        let payload:Value=json!({"root":root,"forwarded":forwarded,"notifier":notifier,"owner":owner});
        assert_eq!(payload["forwarded"]["actor"],"extension:pi");
        let output=Command::new(test_python::python()).env_clear().env("HOME",home.path())
            .args(["-I","-X","utf8",concat!(env!("CARGO_MANIFEST_DIR"),"/tests/notice_forwarding_fixture.py")])
            .arg(payload.to_string()).output().unwrap();
        assert!(output.status.success(),"real forwarded launch failed: {}",String::from_utf8_lossy(&output.stderr));
        assert!(String::from_utf8_lossy(&output.stdout).contains("PASS: forwarded launch"));
    }
}
