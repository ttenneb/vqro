//! Feed real Rust principal forwarding into the actual Python launch/notifier/coordination handlers.
//! Native execution and storage are private in-memory fixtures; no socket, credentials or model.
use serde_json::{json, Value};
use std::process::Command;
use vqro::principal::Attribution;
#[path="support/python.rs"] mod test_python;
#[allow(dead_code)] #[path="../src/bin/vqro-bridge-pi/native.rs"] mod native;
#[allow(dead_code)] #[path="../src/bin/vqro-bridge-pi/admission.rs"] mod admission;
#[allow(dead_code)] #[path="../src/bin/vqro-bridge-pi/contract.rs"] mod contract;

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
        let stdout = String::from_utf8_lossy(&output.stdout);
        assert!(stdout.contains("PASS: forwarded launch"));
        if !owner {
            let args: Value = serde_json::from_str(stdout.lines().find_map(|line| line.strip_prefix("NATIVE_ARGS:")).unwrap()).unwrap();
            let context = contract::Context { caps_rev: 1, epoch: "epoch-r3", session: Some("session-r3"),
                owner_proven: false, sender_name: None, images: false, literal: true, slash_names: Some(&[]) };
            let prepared = contract::send(&args, &context).expect("typed notice must satisfy the actual Pi native contract");
            assert_eq!(prepared.mode, "start");
            assert_eq!(args["epoch"], "epoch-r3");
            assert_eq!(args["guard"], json!({"session":"session-r3"}));
            for changed in [contract::Context { epoch: "replaced-epoch", ..context },
                            contract::Context { session: Some("replaced-session"), ..context }] {
                assert_eq!(contract::send(&args, &changed).unwrap_err().kind, "stale");
            }
        }
    }
}
