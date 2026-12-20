#![cfg(unix)] // Unix-socket/signal fixtures; on Windows the lib's unit tests run (docs/windows.md).
//! Backends as provider extensions: no in-process backend by default, default extensions installed
//! once per state with migrations for existing installs, a deterministic default provider, and the
//! core's endpoint in every spawned terminal's environment.

use std::path::Path;
use std::time::Duration;

use vqro::client;
use vqro::provider_client::{Config, Outcome, Provider, Request};
use vqro::rpc::Peer;
use vqro::server::{start, Backend};
use serde_json::{json, Value};

fn defaults(dir: &Path) {
    std::fs::write(dir.join("defaults.json"), json!({"version": 2, "extensions": [
        {"name": "tabs", "argv": ["python3", "tabs.py"]},
        {"name": "panes", "argv": ["python3", "panes.py"]},
        {"name": "herdr", "argv": ["vqro-herdr", "--name", "herdr"], "kind": "provider", "default": true, "since": 2, "description": "herdr-core"},
        {"name": "tmux", "argv": ["vqro-tmux", "--name", "tmux"], "kind": "provider", "enabled": false, "since": 2, "description": "private tmux"},
    ]}).to_string()).unwrap();
}

/// Defaults migration uses safe mode; manual-provider cases use normal mode with no declarations.
fn core(root: &Path, name: &str, defaults_dir: Option<&Path>) -> (vqro::core::Shared, std::path::PathBuf) {
    let socket = root.join(format!("{name}.sock"));
    let core = start(socket.clone(), root.join("state"), defaults_dir.is_some(), Backend::Extensions, defaults_dir.map(Path::to_path_buf)).unwrap();
    (core, socket)
}

fn entries(core: &vqro::core::Shared) -> Value {
    core.lock().unwrap().snapshot()["entries"].clone()
}

#[tokio::test]
async fn serve_without_fake_runs_no_in_process_backend() {
    let root = tempfile::Builder::new().prefix("pbx").tempdir_in("/tmp").unwrap();
    let (core, socket) = core(root.path(), "a", None);
    assert!(core.lock().unwrap().snapshot()["providers"].as_object().unwrap().is_empty());
    let (c, _, _) = client::connect(&socket, "t").await.unwrap();
    let err = c.call("resource.spawn", json!({"argv": ["sh"]})).await.unwrap_err();
    assert_eq!(err.kind(), "unavailable", "{err:?}");
}

#[tokio::test]
async fn first_run_installs_all_defaults_with_provider_fields() {
    let root = tempfile::Builder::new().prefix("pbx").tempdir_in("/tmp").unwrap();
    let d = tempfile::tempdir().unwrap();
    defaults(d.path());
    let (core, _) = core(root.path(), "a", Some(d.path()));
    let e = entries(&core);
    for name in ["tabs", "panes", "herdr", "tmux"] {
        assert!(e[format!("extension/{name}")].is_object(), "{name}");
    }
    let herdr = &e["extension/herdr"]["value"];
    assert_eq!((herdr["kind"].as_str(), herdr["default"].as_bool(), herdr["argv"][0].as_str()), (Some("provider"), Some(true), Some("vqro-herdr")));
    assert_eq!(e["extension/tmux"]["value"]["enabled"], false);
    assert_eq!(e["extension/tmux"]["value"]["description"], "private tmux");
    assert_eq!(e["doc/vqro/defaults"]["value"]["version"], 2);
}

#[tokio::test]
async fn existing_installs_gain_new_defaults_once_and_removals_stick() {
    let root = tempfile::Builder::new().prefix("pbx").tempdir_in("/tmp").unwrap();
    let d = tempfile::tempdir().unwrap();
    // A state from before versioned defaults: tabs installed, panes removed by the user.
    std::fs::write(d.path().join("defaults.json"), json!({"extensions": [
        {"name": "tabs", "argv": ["python3", "tabs.py"]}, {"name": "panes", "argv": ["python3", "panes.py"]}]}).to_string()).unwrap();
    {
        let (core, socket) = core(root.path(), "v1", Some(d.path()));
        let (c, _, _) = client::connect(&socket, "t").await.unwrap();
        // As written by cores before versioned defaults: no `version` in the record.
        c.call("workspace.apply", json!({"ops": [{"op": "delete", "key": "extension/panes"},
            {"op": "set", "key": "extension/tabs", "value": {"argv": ["python3", "my-tabs.py"]}},
            {"op": "set", "key": "doc/vqro/defaults", "value": {"installed": ["tabs", "panes"], "from": d.path().to_string_lossy()}}]})).await.unwrap();
        assert!(entries(&core)["doc/vqro/defaults"]["value"]["version"].is_null());
        vqro::server::shutdown(&core).await;
    }
    defaults(d.path());
    let (core2, socket2) = core(root.path(), "v2", Some(d.path()));
    let e = entries(&core2);
    assert!(e["extension/herdr"].is_object() && e["extension/tmux"].is_object(), "new defaults added to an existing install");
    assert!(e["extension/panes"].is_null(), "an extension the user removed is not re-added");
    assert_eq!(e["extension/tabs"]["value"]["argv"][1], "my-tabs.py", "existing entries are left as they are");
    assert_eq!(e["doc/vqro/defaults"]["value"]["version"], 2);
    let (c, _, _) = client::connect(&socket2, "t").await.unwrap();
    let txns = c.call("workspace.history", json!({"limit": 100})).await.unwrap()["txns"].as_array().unwrap().len();
    // Removing a migrated default sticks too, and a restart changes nothing (idempotent).
    c.call("workspace.apply", json!({"ops": [{"op": "delete", "key": "extension/tmux"}]})).await.unwrap();
    vqro::server::shutdown(&core2).await;
    let (core3, socket3) = core(root.path(), "v3", Some(d.path()));
    assert!(entries(&core3)["extension/tmux"].is_null());
    let (c3, _, _) = client::connect(&socket3, "t").await.unwrap();
    let after = c3.call("workspace.history", json!({"limit": 100})).await.unwrap()["txns"].as_array().unwrap().len();
    assert_eq!(after, txns + 1, "only the user's delete; no new defaults transaction");
}

/// A wire provider declaring terminal.spawn (env as given) whose spawn requests are reported on `seen`.
async fn provider(socket: &Path, name: &str, role: &str, env_capability: Option<bool>, seen: tokio::sync::mpsc::UnboundedSender<(String, Value)>) -> Provider {
    let mut spawn = json!({});
    if let Some(env) = env_capability {
        spawn["env"] = json!(env);
    }
    let caps = json!({"terminal.spawn": spawn, "terminal.output": {"raw": true}});
    let mut config = Config::new(name, format!("{name}-instance"), caps.as_object().unwrap().clone());
    config.role = role.into();
    config.extension = Some(name.into());
    let (p, mut requests) = Provider::connect(tokio::net::UnixStream::connect(socket).await.unwrap(), config).await.unwrap();
    p.full_sync(vec![]).await.unwrap();
    let name = name.to_string();
    tokio::spawn(async move {
        let mut n = 0;
        while let Some(r) = requests.recv().await {
            if let Request::Effect(e) = r {
                n += 1;
                let _ = seen.send((name.clone(), e.args.clone()));
                e.respond(Ok(Outcome::Observed(Some(json!({"facts": {"ref": format!("t{n}"), "kind": "terminal", "state": "live"}})))));
            }
        }
    });
    p
}

async fn spawn(c: &Peer, params: Value) -> Value {
    tokio::time::timeout(Duration::from_secs(5), c.call("resource.spawn", params)).await.unwrap().unwrap()
}

#[tokio::test]
async fn spawns_go_to_the_extension_marked_default_whatever_registers_first() {
    let root = tempfile::Builder::new().prefix("pbx").tempdir_in("/tmp").unwrap();
    let (core, socket) = core(root.path(), "a", None);
    let (c, _, _) = client::connect(&socket, "t").await.unwrap();
    c.call("workspace.apply", json!({"ops": [{"op": "set", "key": "extension/herdr",
        "value": {"argv": ["vqro-herdr"], "kind": "provider", "default": true, "enabled": false}}]})).await.unwrap();
    let (tx, mut seen) = tokio::sync::mpsc::unbounded_channel();
    // Registration order: another backend first, then the default one.
    let _tmux = provider(&socket, "tmux", "backend", None, tx.clone()).await;
    assert_eq!(c.call("resource.spawn",json!({"argv":["sh"]})).await.unwrap_err().kind(),"unavailable","startup must not use the first backend while the configured default is absent");
    assert!(seen.try_recv().is_err(),"rejected startup spawn must not reach tmux");
    let _herdr = provider(&socket, "herdr", "backend", None, tx.clone()).await;
    spawn(&c, json!({"argv": ["sh"]})).await;
    assert_eq!(seen.recv().await.unwrap().0, "herdr", "the extension marked default wins, whatever registered first");
    drop(core);
}

#[tokio::test]
async fn first_backend_is_the_default_without_a_marked_one() {
    let root = tempfile::Builder::new().prefix("pbx").tempdir_in("/tmp").unwrap();
    let (_core, socket) = core(root.path(), "a", None);
    let (c, _, _) = client::connect(&socket, "t").await.unwrap();
    let (tx, mut seen) = tokio::sync::mpsc::unbounded_channel();
    let _tmux = provider(&socket, "tmux", "backend", None, tx.clone()).await;
    let _other = provider(&socket, "other", "backend", None, tx.clone()).await;
    spawn(&c, json!({"argv": ["sh"]})).await;
    assert_eq!(seen.recv().await.unwrap().0, "tmux");
}

#[tokio::test]
async fn every_spawn_gets_the_core_endpoint_but_not_a_bridge_token() {
    let root = tempfile::Builder::new().prefix("pbx").tempdir_in("/tmp").unwrap();
    let (_core, socket) = core(root.path(), "a", None);
    let (c, _, _) = client::connect(&socket, "t").await.unwrap();
    let (tx, mut seen) = tokio::sync::mpsc::unbounded_channel();
    let _p = provider(&socket, "herdr", "backend", None, tx.clone()).await;
    let _noenv = provider(&socket, "noenv", "backend", Some(false), tx.clone()).await;
    spawn(&c, json!({"provider": "herdr", "argv": ["sh"], "env": {"A": "b"}})).await;
    let (_, args) = seen.recv().await.unwrap();
    assert_eq!(args["env"]["VQRO_SOCKET"].as_str(), Some(socket.to_str().unwrap()));
    assert_eq!(args["env"]["A"], "b");
    assert_eq!(args["env"]["VQRO_SOCKET_SOURCE"],"terminal");
    assert!(args["env"].get("VQRO_BRIDGE_TOKEN").is_none(), "the bridge credential stays opt-in");
    spawn(&c, json!({"provider": "herdr", "argv": ["sh"], "env": {"VQRO_SOCKET": "/custom"}})).await;
    assert_eq!(seen.recv().await.unwrap().1["env"]["VQRO_SOCKET"], "/custom", "an explicit value is kept");
    // A provider that cannot pass an environment still spawns (without it).
    spawn(&c, json!({"provider": "noenv", "argv": ["sh"]})).await;
    let (_, args) = seen.recv().await.unwrap();
    assert!(args["env"].as_object().is_none_or(|e| e.is_empty()), "{args}");
}

/// Ordinary pre-Collections workspaces gain the new default once. Existing Off/removal choices
/// survive upgrades, including an explicit temporary disable followed by an operator's enable.
#[tokio::test]
async fn collections_upgrade_preserves_choices_and_explicit_enable_is_not_a_migration() {
    let bundled = Path::new(env!("CARGO_MANIFEST_DIR")).join("extensions");
    let current: Value = serde_json::from_slice(&std::fs::read(bundled.join("defaults.json")).unwrap()).unwrap();
    assert!(current["version"].as_u64().unwrap() >= 21);
    for already_disabled in [false, true] {
        let root = tempfile::Builder::new().prefix("pcu").tempdir_in("/tmp").unwrap();
        let old_dir = tempfile::tempdir().unwrap();
        let mut old = current.clone();
        old["version"] = json!(20);
        old["extensions"].as_array_mut().unwrap().retain(|row| {
            row["name"] != "collections" && row["since"].as_u64().unwrap_or(1) <= 20
        });
        std::fs::write(old_dir.path().join("defaults.json"), old.to_string()).unwrap();
        let layout = json!({"split":"h","children":[
            {"tabs":(0..8).map(|i|json!({"title":format!("Agent {i}"),"node":{"view":format!("upgrade-agent-{i}")}})).collect::<Vec<_>>(),"active":0},
            {"split":"v","children":[
                {"tabs":(8..12).map(|i|json!({"title":format!("Agent {i}"),"node":{"view":format!("upgrade-agent-{i}")}})).collect::<Vec<_>>(),"active":0},
                {"tabs":(12..15).map(|i|json!({"title":format!("Agent {i}"),"node":{"view":format!("upgrade-agent-{i}")}})).collect::<Vec<_>>(),"active":0}
            ]}
        ]});
        {
            let (old_core, socket) = core(root.path(), "old", Some(old_dir.path()));
            let (peer, _, _) = client::connect(&socket, "upgrade-test").await.unwrap();
            let mut tabs = entries(&old_core)["extension/tabs"]["value"].clone();
            tabs["enabled"] = json!(false);
            tabs["custom"] = json!("preserve this user's choice");
            let mut ops: Vec<Value> = (0..15).map(|i|json!({"op":"set","key":format!("view/upgrade-agent-{i}"),
                "value":{"kind":"panel","owner":"agents","resource":format!("r{}",i+1),"items":[]}})).collect();
            ops.extend([
                json!({"op":"set","key":"extension/tabs","value":tabs}),
                json!({"op":"delete","key":"extension/icons"}),
                json!({"op":"set","key":"layout/upgrade","value":layout}),
            ]);
            if already_disabled {
                ops.push(json!({"op":"set","key":"extension/collections","value":{"argv":["/bin/false"],"enabled":false,"custom":"temporary operator mitigation"}}));
            }
            peer.call("workspace.apply", json!({"ops":ops})).await.unwrap();
            vqro::server::shutdown(&old_core).await;
        }
        let (upgraded, socket) = core(root.path(), "new", Some(&bundled));
        let snapshot = entries(&upgraded);
        assert!(snapshot["extension/collections"].is_object(), "new default is declared");
        assert_eq!(snapshot["extension/collections"]["value"]["enabled"].as_bool().unwrap_or(true), !already_disabled);
        assert_eq!(snapshot["extension/tabs"]["value"]["enabled"], false);
        assert_eq!(snapshot["extension/tabs"]["value"]["custom"], "preserve this user's choice");
        assert!(snapshot["extension/icons"].is_null(), "removed defaults stay removed");
        assert_eq!(snapshot["layout/upgrade"]["value"], layout, "upgrade does not convert ordinary panes to Stacks");
        assert_eq!(snapshot["doc/vqro/defaults"]["value"]["installed"].as_array().unwrap().iter().filter(|name|*name=="collections").count(), 1);
        let (peer, _, _) = client::connect(&socket, "upgrade-test").await.unwrap();
        let history = peer.call("workspace.history", json!({"limit":100})).await.unwrap();
        vqro::server::shutdown(&upgraded).await;
        let (restarted, socket) = core(root.path(), "again", Some(&bundled));
        let (peer, _, _) = client::connect(&socket, "upgrade-test").await.unwrap();
        assert_eq!(peer.call("workspace.history", json!({"limit":100})).await.unwrap(), history, "defaults offered exactly once");
        if !already_disabled {
            peer.call("command.invoke", json!({"name":"vqro.extension.disable","args":{"name":"collections"}})).await.unwrap();
        }
        let enabled = peer.call("command.invoke", json!({"name":"vqro.extension.enable","args":{"name":"collections"}})).await.unwrap();
        assert_eq!(enabled["changes"].as_array().unwrap().iter().map(|row|row["key"].as_str().unwrap()).collect::<Vec<_>>(), vec!["extension/collections"]);
        assert_eq!(entries(&restarted)["extension/collections"]["value"]["enabled"], true);
        assert_eq!(entries(&restarted)["layout/upgrade"]["value"], layout);
        assert_eq!(entries(&restarted)["extension/tabs"]["value"]["enabled"], false);
        peer.call("command.invoke", json!({"name":"vqro.extension.disable","args":{"name":"collections"}})).await.unwrap();
        vqro::server::shutdown(&restarted).await;
        let (later, socket) = core(root.path(), "later", Some(&bundled));
        assert_eq!(entries(&later)["extension/collections"]["value"]["enabled"], false, "a later user disable is never overridden");
        let (peer, _, _) = client::connect(&socket, "upgrade-test").await.unwrap();
        peer.call("workspace.apply", json!({"ops":[{"op":"delete","key":"extension/collections"}]})).await.unwrap();
        vqro::server::shutdown(&later).await;
        let (removed, _) = core(root.path(), "removed", Some(&bundled));
        assert!(entries(&removed)["extension/collections"].is_null(), "a later user removal is never overridden");
        vqro::server::shutdown(&removed).await;
    }
}

/// The real bundled defaults: a workspace that applied the previous defaults version before `coord` was declared
/// gains it exactly once; a fresh workspace gets it; a workspace that was offered it and removed it is not
/// re-offered. (`coord` first shipped as `since: 5` after workspaces had already applied v5, so it was never
/// offered to them; it is now `since: 7`.)
#[tokio::test]
async fn coord_reaches_workspaces_that_applied_earlier_defaults_once() {
    let bundled = Path::new(env!("CARGO_MANIFEST_DIR")).join("extensions");
    let list: Value = serde_json::from_slice(&std::fs::read(bundled.join("defaults.json")).unwrap()).unwrap();
    let version = list["version"].as_u64().unwrap();
    let coord = list["extensions"].as_array().unwrap().iter().find(|e| e["name"] == "coord").unwrap();
    let since = coord["since"].as_u64().unwrap();
    assert_eq!(since, 7, "coord moved to since 7 (offered once to workspaces that applied v5/v6 without it)");
    // A workspace from just before coord's version: everything declared earlier, without coord.
    let previous: Vec<Value> = list["extensions"].as_array().unwrap().iter()
        .filter(|e| e["since"].as_u64().unwrap_or(1) < since && e["name"] != "coord").map(|e| e["name"].clone()).collect();

    // A workspace at the previous version whose record never offered coord (the live case).
    let root = tempfile::Builder::new().prefix("pbx").tempdir_in("/tmp").unwrap();
    {
        let (core, socket) = core(root.path(), "old", Some(&bundled));
        let (c, _, _) = client::connect(&socket, "t").await.unwrap();
        c.call("workspace.apply", json!({"ops": [{"op": "delete", "key": "extension/coord"},
            {"op": "set", "key": "doc/vqro/defaults", "value": {"installed": previous, "from": bundled.to_string_lossy(), "version": since - 1}}]})).await.unwrap();
        vqro::server::shutdown(&core).await;
    }
    let (core2, socket2) = core(root.path(), "upgraded", Some(&bundled));
    let e = entries(&core2);
    assert_eq!(e["extension/coord"]["value"]["argv"][1].as_str().map(|a| a.ends_with("coordination.py")), Some(true), "coord added on upgrade");
    assert_eq!(e["doc/vqro/defaults"]["value"]["version"].as_u64(), Some(version));
    assert!(e["doc/vqro/defaults"]["value"]["installed"].as_array().unwrap().iter().any(|n| n == "coord"));
    let (c2, _, _) = client::connect(&socket2, "t").await.unwrap();
    let txns = c2.call("workspace.history", json!({"limit": 100})).await.unwrap()["txns"].as_array().unwrap().len();
    vqro::server::shutdown(&core2).await;
    let (core3, socket3) = core(root.path(), "again", Some(&bundled));
    assert!(entries(&core3)["extension/coord"].is_object());
    let (c3, _, _) = client::connect(&socket3, "t").await.unwrap();
    let after = c3.call("workspace.history", json!({"limit": 100})).await.unwrap()["txns"].as_array().unwrap().len();
    assert_eq!(after, txns, "exactly once: a restart adds nothing");
    vqro::server::shutdown(&core3).await;

    // A fresh workspace gets it.
    let fresh = tempfile::Builder::new().prefix("pbx").tempdir_in("/tmp").unwrap();
    let (core4, _) = core(fresh.path(), "fresh", Some(&bundled));
    assert!(entries(&core4)["extension/coord"].is_object(), "a fresh workspace installs coord");
    vqro::server::shutdown(&core4).await;

    // A workspace that was offered coord (recorded by name at the previous version) and removed it: not re-offered.
    let removed = tempfile::Builder::new().prefix("pbx").tempdir_in("/tmp").unwrap();
    {
        let (core, socket) = core(removed.path(), "had", Some(&bundled));
        let (c, _, _) = client::connect(&socket, "t").await.unwrap();
        let mut offered = previous.clone();
        offered.push(json!("coord"));
        c.call("workspace.apply", json!({"ops": [{"op": "delete", "key": "extension/coord"},
            {"op": "set", "key": "doc/vqro/defaults", "value": {"installed": offered, "from": bundled.to_string_lossy(), "version": since - 1}}]})).await.unwrap();
        vqro::server::shutdown(&core).await;
    }
    let (core5, _) = core(removed.path(), "kept-removed", Some(&bundled));
    let e = entries(&core5);
    assert!(e["extension/coord"].is_null(), "a removed default is not re-offered when its `since` moves");
    assert_eq!(e["doc/vqro/defaults"]["value"]["version"].as_u64(), Some(version));
}
