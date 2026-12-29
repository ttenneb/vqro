//! vqro-herdr against an in-test fake core (provider-v0 section 9) and a PRIVATE herdr-core.
//! Opt-in: cargo test --test herdr_provider -- --ignored --test-threads=1
//! The core runs from ~/.local/bin/herdr-core with env -i: private HOME/XDG dirs, its own HC_SESSION
//! and an empty PATH (it cannot reach loginctl/systemctl). Only that private core is ever stopped.
#![cfg(unix)]

use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::Duration;

use base64::Engine;
use serde_json::{json, Value};
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::net::unix::{OwnedReadHalf, OwnedWriteHalf};
use tokio::net::UnixListener;

#[cfg(target_os = "linux")]
#[path = "herdr_provider/daemon.rs"]
mod daemon;

const B64: base64::engine::GeneralPurpose = base64::engine::general_purpose::STANDARD;
#[path="support/core_stderr.rs"] mod core_stderr;

fn herdr_core() -> PathBuf {
    PathBuf::from(std::env::var("HOME").unwrap()).join(".local/bin/herdr-core")
}

/// A private herdr-core session: every hc call gets exactly these variables.
struct Hc {
    root: tempfile::TempDir,
    owned: std::cell::RefCell<Option<std::process::Child>>,
    autostart: bool,
    #[cfg(target_os = "linux")]
    daemon: std::cell::RefCell<Option<daemon::Daemon>>,
    stop_attempted: std::cell::Cell<bool>,
    stop_confirmed: std::cell::Cell<bool>,
}

impl Hc {
    fn new() -> Hc { Self::private(false) }
    #[cfg(target_os = "linux")]
    fn new_autostart() -> Hc { Self::private(true) }
    fn private(autostart: bool) -> Hc {
        assert!(herdr_core().exists(), "needs ~/.local/bin/herdr-core");
        // Short: herdr-core's socket path must stay under 107 bytes.
        let root = tempfile::Builder::new().prefix("phc").tempdir_in("/tmp").unwrap();
        for d in ["h", "s", "r", "c"] {
            std::fs::create_dir(root.path().join(d)).unwrap();
        }
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(root.path().join("r"), std::fs::Permissions::from_mode(0o700)).unwrap();
        let hc = Hc { root, owned: std::cell::RefCell::new(None), autostart,
            #[cfg(target_os = "linux")]
            daemon: std::cell::RefCell::new(None),
            stop_attempted: std::cell::Cell::new(false), stop_confirmed: std::cell::Cell::new(false) };
        hc
    }
    fn start_owned(&self) {
        if self.autostart || self.owned.borrow().is_some() { return; }
        let mut command = Command::new(herdr_core());
        self.env(&mut command);
        let child = command.arg("serve").stdin(std::process::Stdio::null())
            .stdout(std::process::Stdio::null()).stderr(std::process::Stdio::null()).spawn().unwrap();
        *self.owned.borrow_mut() = Some(child);
        self.stop_attempted.set(false);
        self.stop_confirmed.set(false);
        let deadline = std::time::Instant::now() + Duration::from_secs(5);
        while !self.root.path().join("r/herdr-core/p.sock").exists() {
            assert!(std::time::Instant::now() < deadline, "private owned HC startup not observed");
            std::thread::sleep(Duration::from_millis(10));
        }
    }
    fn env(&self, cmd: &mut Command) {
        let p = self.root.path();
        cmd.env_clear()
            .env("HOME", p.join("h"))
            .env("XDG_STATE_HOME", p.join("s"))
            .env("XDG_RUNTIME_DIR", p.join("r"))
            .env("XDG_CONFIG_HOME", p.join("c"))
            .env("HC_SESSION", "p")
            .env("HC_SOCKET", p.join("r/herdr-core/p.sock"))
            .env("PATH", "");
    }
    fn hc(&self, args: &[&str]) -> Value {
        self.start_owned();
        let mut cmd = Command::new(herdr_core());
        self.env(&mut cmd);
        let out = cmd.args(args).arg("--json").output().unwrap();
        serde_json::from_slice(&out.stdout).unwrap_or(Value::Null)
    }
    fn core_id(&self) -> Option<String> {
        let v: Value = serde_json::from_slice(&std::fs::read(self.root.path().join("s/herdr-core/p/core.json")).ok()?).ok()?;
        v["id"].as_str().map(String::from)
    }
    #[cfg(target_os = "linux")]
    fn bind_autostart_daemon(&self) -> std::io::Result<()> {
        if !self.autostart || self.daemon.borrow().is_some() { return Ok(()); }
        // Ask the established native status API only after observed autostart,
        // never as a late stop-time lookup/rebind. An instance ID is not exit proof.
        if self.core_id().is_none() || !self.root.path().join("r/herdr-core/p.sock").exists() {
            return Err(std::io::Error::other("identity unknown: private daemon not observed before binding"));
        }
        let pid = self.hc(&["server", "status"])["pid"].as_u64()
            .ok_or_else(|| std::io::Error::other("identity unknown: private status has no daemon PID"))?;
        let bound = daemon::Daemon::bind(pid, self.root.path(), &herdr_core())?;
        *self.daemon.borrow_mut() = Some(bound);
        Ok(())
    }
    /// Owned fixtures retain their Child. Detached autostart retains only a verified
    /// pidfd, observes native-stop exit, and NEVER signals the daemon or descendants.
    fn stop_result(&self) -> Result<(), &'static str> {
        if self.stop_attempted.replace(true) {
            return if self.stop_confirmed.get() { Ok(()) }
                else { Err("quiescence unknown: stop already attempted; not replayed") };
        }
        let result = cleanup_native(
            || {
                let mut command = Command::new(herdr_core());
                self.env(&mut command);
                let child = command.args(["server", "stop", "--json"]).stdin(std::process::Stdio::null())
                    .stdout(std::process::Stdio::null()).stderr(std::process::Stdio::null()).spawn()
                    .map_err(|_| "quiescence unknown: native stop launch failed")?;
                wait_child_event(child).and_then(|status| if status.success() { Ok(()) }
                    else { Err("quiescence unknown: native stop CLI failed") })
            },
            || {
                if self.autostart {
                    #[cfg(target_os = "linux")]
                    {
                        let bound = self.daemon.borrow();
                        let bound = bound.as_ref().ok_or("quiescence unknown: detached daemon identity unknown")?;
                        bound.wait_exit(Duration::from_secs(5))
                            .map_err(|_| "quiescence unknown: detached daemon exit not observed by pidfd")?;
                        // Direct stderr survives libtest's passing-test capture: full-gate
                        // logs must not silently turn daemon-only proof into tree proof.
                        std::io::Write::write_all(&mut std::io::stderr(),
                            b"private detached daemon exit observed by pidfd; descendants unverified (layer 1 only)\n")
                            .map_err(|_| "quiescence unknown: descendant qualification notice could not be reported")?;
                        return Ok(());
                    }
                    #[cfg(not(target_os = "linux"))]
                    return Err("quiescence unknown: pidfd unsupported; daemon identity and descendants unverified");
                }
                if let Some(mut child) = self.owned.borrow_mut().take() {
                    // Both operations address ONLY this unreaped owned Child.
                    let _ = child.kill();
                    child.wait().map_err(|_| "quiescence unknown: owned HC wait failed")?;
                }
                Ok(())
            },
            || self.root.path().join("r/herdr-core/p.sock").exists(),
        );
        self.stop_confirmed.set(result.is_ok());
        result
    }
    fn stop(&self) {
        if let Err(reason) = self.stop_result() {
            if std::thread::panicking() { eprintln!("{reason}"); }
            else { panic!("{reason}"); }
        }
    }
}

/// Event wait, not PID/proc polling. On timeout the waiter retains its Child;
/// this path never invents signal authority or retries a native stop.
fn wait_child_event(mut child: std::process::Child) -> Result<std::process::ExitStatus, &'static str> {
    let (tx, rx) = std::sync::mpsc::sync_channel(1);
    std::thread::spawn(move || { let _ = tx.send(child.wait()); });
    match rx.recv_timeout(Duration::from_secs(5)) {
        Ok(Ok(status)) => Ok(status),
        _ => Err("quiescence unknown: CLI/proxy exit not observed"),
    }
}

fn cleanup_native(
    request_stop: impl FnOnce() -> Result<(), &'static str>,
    owned_cleanup: impl FnOnce() -> Result<(), &'static str>,
    endpoint_present: impl FnOnce() -> bool,
) -> Result<(), &'static str> {
    let stop = request_stop();
    let owned = owned_cleanup(); // never skipped after a failed native request
    stop?;
    owned?;
    if endpoint_present() { return Err("quiescence unknown: private endpoint remains"); }
    Ok(())
}

#[test]
fn uncertain_endpoint_never_authorizes_a_pid_signal_or_stop_retry() {
    let stops = std::cell::Cell::new(0);
    let result = cleanup_native(|| { stops.set(stops.get() + 1); Ok(()) }, || Ok(()), || true);
    assert!(result.unwrap_err().starts_with("quiescence unknown"));
    assert_eq!(stops.get(), 1); // no numeric-PID/signal API exists in this path
    let owned = std::cell::Cell::new(false);
    assert!(cleanup_native(|| Err("quiescence unknown"), || { owned.set(true); Ok(()) }, || false).is_err());
    assert!(owned.get());
    assert!(cleanup_native(|| Ok(()), || Ok(()), || false).is_ok());
    assert_eq!(cleanup_native(|| Ok(()), || Err("quiescence unknown: detached daemon identity unknown"), || false),
               Err("quiescence unknown: detached daemon identity unknown"), "endpoint absence cannot erase unknown identity");
}

impl Drop for Hc {
    fn drop(&mut self) {
        self.stop();
    }
}

struct Core {
    r: BufReader<OwnedReadHalf>,
    w: OwnedWriteHalf,
    backlog: Vec<Value>,
}

impl Core {
    async fn read(&mut self) -> Value {
        let mut line = String::new();
        let n = tokio::time::timeout(Duration::from_secs(15), self.r.read_line(&mut line)).await.expect("provider message in time").unwrap();
        assert!(n > 0, "provider disconnected");
        serde_json::from_str(&line).unwrap()
    }
    async fn send(&mut self, v: Value) {
        self.w.write_all(format!("{v}\n").as_bytes()).await.unwrap();
    }
    async fn reply(&mut self, req: &Value, result: Value) {
        self.send(json!({"jsonrpc": "2.0", "id": req["id"], "result": result})).await;
    }
    async fn until(&mut self, mut pred: impl FnMut(&Value) -> bool) -> Value {
        if let Some(i) = self.backlog.iter().position(&mut pred) {
            return self.backlog.remove(i);
        }
        loop {
            let m = self.read().await;
            if pred(&m) {
                return m;
            }
            self.backlog.push(m);
        }
    }
}

struct Provider(Option<std::process::Child>);
impl Provider {
    fn wait_without_signal(mut self) -> Result<(), &'static str> {
        wait_child_event(self.0.take().unwrap()).map(|_| ())
    }
}
impl Drop for Provider {
    fn drop(&mut self) {
        if let Some(child) = &mut self.0 {
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}

/// Start vqro-herdr against a fresh fake core; answer hello and register. Returns the register
/// params and the sync's resources.
async fn start(hc: &Hc, tag: &str) -> (Core, Provider, Value, Vec<Value>) {
    hc.start_owned();
    let endpoint = hc.root.path().join(format!("core-{tag}.sock"));
    let listener = UnixListener::bind(&endpoint).unwrap();
    let mut cmd = Command::new(env!("CARGO_BIN_EXE_vqro-herdr"));
    hc.env(&mut cmd);
    cmd.args(["--hc", herdr_core().to_str().unwrap(), "--name", "herdr@test"]).env("VQRO_SOCKET", &endpoint)
        // Fixture-only supervisor identity: it must never reach an auto-started native service.
        .env("VQRO_PRINCIPAL","extension:herdr@test").env("VQRO_EXTENSION","herdr@test")
        .env("VQRO_EXTENSION_TOKEN","fixture-only-token").env("VQRO_EXTENSION_LIFETIME","1").env("VQRO_HOST_CONTEXT","fixture-only-host-context").env("VQRO_OBSERVATION_CONTEXT","fixture-only-observation-context");
    let provider = Provider(Some(cmd.spawn().unwrap()));
    // The provider first makes a read-only hello connection for the core's
    // actual state root/epoch; it closes that before native backend probing.
    // Accept that public lifecycle instead of assuming one connection forever.
    let state_root = hc.root.path().join("probe-state");
    std::fs::create_dir_all(&state_root).unwrap();
    let (probe, _) = tokio::time::timeout(Duration::from_secs(15), listener.accept()).await.unwrap().unwrap();
    let (r, w) = probe.into_split();
    let mut probe = Core { r: BufReader::new(r), w, backlog: Vec::new() };
    let context = probe.read().await;
    assert_eq!(context["method"], "hello");
    assert_eq!(context["params"]["client"], "vqro-herdr-probe");
    probe.reply(&context, json!({"epoch":"fixture-core-epoch", "state_dir":state_root})).await;
    drop(probe);
    let (sock, _) = tokio::time::timeout(Duration::from_secs(15), listener.accept()).await.unwrap().unwrap();
    let (r, w) = sock.into_split();
    let mut core = Core { r: BufReader::new(r), w, backlog: Vec::new() };
    let hello = core.read().await;
    assert_eq!(hello["method"], "hello");
    core.reply(&hello, json!({})).await;
    let reg = core.read().await;
    assert_eq!(reg["method"], "provider.register");
    core.reply(&reg, json!({"provider": "herdr@test", "generation": 5, "limits": {"stream_window_bytes": 65536, "max_record_bytes": 1048576}})).await;
    let sync = core.read().await;
    assert_eq!((sync["method"].as_str(), sync["params"]["final"].as_bool()), (Some("provider.sync"), Some(true)));
    let resources = sync["params"]["resources"].as_array().unwrap().clone();
    core.reply(&sync, json!({})).await;
    if resources.iter().any(|resource| resource["files_shared"]["state"] == "yes") {
        assert_eq!(std::fs::read_dir(state_root).unwrap().count(), 0, "nonce removed before positive provider sync");
    }
    for resource in &resources {
        if resource["files_shared"]["root"].is_string() {
            assert_eq!(resource["files_shared"]["epoch"], "fixture-core-epoch");
        }
    }
    #[cfg(target_os = "linux")]
    hc.bind_autostart_daemon().expect("identity unknown: cannot bind detached autostart daemon");
    (core, provider, reg["params"].clone(), resources)
}

// macOS detached-daemon quiescence remains unverified, never reported as quiesced.
// This autostart identity/lifetime control requires Linux pidfd custody.
#[cfg(target_os = "linux")]
#[tokio::test]
#[ignore = "private native herdr-core required"]
async fn backend_autostart_does_not_inherit_supervisor_identity() {
    let hc=Hc::new_autostart();assert!(hc.core_id().is_none());
    let(core,provider,_,_)=start(&hc,"identity-scrub").await;
    assert!(hc.core_id().is_some(),"provider auto-started this private backend");
    let file=hc.root.path().join("user-terminal-env");
    // An ordinary backend user, NOT a vqro terminal.spawn: no per-spawn env override can hide a leak.
    let result=hc.hc(&["run","--bg","--no-parent","/bin/sh","-c",&format!("/usr/bin/env > {}; /bin/sleep 1",file.display())]);
    for _ in 0..200 {if file.exists(){break;}std::thread::sleep(Duration::from_millis(25));}
    let env=std::fs::read_to_string(&file).unwrap_or_else(|error|panic!("native terminal env: {error}; run={result}"));
    for key in ["VQRO_PRINCIPAL","VQRO_EXTENSION","VQRO_EXTENSION_TOKEN","VQRO_EXTENSION_LIFETIME","VQRO_HOST_CONTEXT","VQRO_OBSERVATION_CONTEXT","VQRO_SOCKET"] {
        assert!(!env.lines().any(|line|line.starts_with(&format!("{key}="))),"supervisor identity leaked into native user terminal: {env}");
    }
    // Close the provider's owner connection gracefully; no test signal is sent.
    drop(core);
    hc.stop();
    provider.wait_without_signal().expect("quiescence unknown: proxy exit not observed");
    // Linux additionally observed the verified detached daemon's pidfd exit.
    // Layer 1 does not prove descendant quiescence; no daemon/descendant signal is sent.
}

#[cfg(target_os = "linux")]
#[test]
#[ignore = "installed native herdr-core; private autostart session only"]
fn autostart_native_stop_observes_the_verified_daemon_exit() {
    let hc = Hc::new_autostart();
    hc.hc(&["server", "status"]);
    hc.bind_autostart_daemon().expect("identity unknown: private daemon bind failed");
    assert!(hc.daemon.borrow().as_ref().unwrap().wait_exit(Duration::ZERO).is_err(), "daemon is still alive before native stop");
    hc.stop();
    hc.daemon.borrow().as_ref().unwrap().wait_exit(Duration::ZERO).expect("pidfd exit already observed before stop returns");
    assert!(hc.stop_confirmed.get(), "native stop and pidfd exit both observed");
}

#[cfg(target_os = "linux")]
#[test]
#[ignore = "installed native herdr-core; private autostart refusal control"]
#[should_panic(expected = "quiescence unknown: detached daemon identity unknown")]
fn autostart_without_verified_identity_fails_loudly_after_native_stop() {
    let hc = Hc::new_autostart();
    hc.hc(&["server", "status"]);
    // Deliberately omit binding. Native stop/endpoint disappearance alone must
    // not approve quiescence; Drop reports the failure without replaying stop.
    hc.stop();
}

/// The program measures its own PTY before any viewer/attach can resize it.
#[tokio::test]
#[ignore = "requires private herdr-core 0.1.18+ initial-size API"]
async fn spawn_size_is_native_at_birth() {
    let hc = Hc::new();
    let config = hc.root.path().join("c/herdr-core");
    std::fs::create_dir_all(&config).unwrap();
    std::fs::write(config.join("config.toml"), "headless = \"73x19\"\n").unwrap();
    let (mut core, _provider, _, _) = start(&hc, "birth-size").await;
    for (id, explicit, expected) in [(101, true, json!([120, 40])), (102, false, json!([73, 19]))] {
        let output = hc.root.path().join(format!("size-{id}.json"));
        let script = "import json,os,sys; open(sys.argv[1],'w').write(json.dumps(list(os.get_terminal_size(0))))";
        let mut args = json!({"argv": ["/usr/bin/python3", "-I", "-S", "-c", script, output]});
        if explicit {
            args["cols"] = json!(120);
            args["rows"] = json!(40);
        }
        core.send(json!({"jsonrpc":"2.0", "id":id, "method":"effect.invoke", "params":{
            "generation":5, "effect":format!("birth-{id}"), "op":"terminal.spawn", "args":args,
            "deadline_ms":10000}})).await;
        let reply = core.until(|message| message["id"] == id).await;
        assert_eq!(reply["result"]["outcome"], "observed", "{reply}");
        let mut actual = Value::Null;
        for _ in 0..150 {
            if let Ok(bytes) = std::fs::read(&output) {
                if let Ok(value) = serde_json::from_slice::<Value>(&bytes) {
                    actual = value;
                    break;
                }
            }
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
        assert_eq!(actual, expected, "explicit={explicit}; no post-spawn resize was issued");
    }
}

fn data_of(m: &Value) -> Vec<u8> {
    B64.decode(m["params"]["data"].as_str().unwrap()).unwrap()
}

#[tokio::test]
#[ignore = "requires ~/.local/bin/herdr-core; private core"]
async fn spawn_attach_input_status_and_kill_on_a_private_herdr_core() {
    let hc = Hc::new();
    let (mut core, _provider, reg, resources) = start(&hc, "a").await;
    assert_eq!(reg["software"]["name"], "herdr-core");
    assert_eq!(reg["instance"].as_str(), hc.core_id().as_deref(), "instance is herdr-core's core.id");
    let caps = &reg["capabilities"];
    assert_eq!(caps["terminal.exit"]["exit_code"], true);
    assert_eq!(caps["terminal.spawn"]["env"], true);
    assert!(caps["remote.machines"].is_object() && caps["events.resync"].is_object());
    assert!(caps.as_object().unwrap().values().all(Value::is_object));
    assert!(resources.is_empty());

    core.send(json!({"jsonrpc": "2.0", "id": 1, "method": "effect.invoke", "params": {"generation": 5, "effect": "e1",
        "op": "terminal.spawn", "args": {"argv": ["/bin/sh"], "name": "spawned"}, "deadline_ms": 10000}})).await;
    let r = core.until(|m| m["id"] == 1).await;
    assert_eq!(r["result"]["outcome"], "observed", "{r}");
    let f = r["result"]["data"]["facts"].clone();
    let (term, inc) = (f["ref"].as_str().unwrap().to_string(), f["incarnation"].as_str().unwrap().to_string());
    assert!(!inc.is_empty(), "incarnation: the terminal's creation time");
    assert_eq!(f["name"], "spawned");
    core.until(|m| m["method"] == "resource.upsert" && m["params"]["facts"]["ref"] == term.as_str()).await;
    // env reaches the program.
    core.send(json!({"jsonrpc": "2.0", "id": 2, "method": "effect.invoke", "params": {"generation": 5, "effect": "e2",
        "op": "terminal.spawn", "args": {"argv": ["/bin/sh", "-c", "echo env=$VQRO_TEST > ../envcheck"], "cwd": hc.root.path().join("h").to_str().unwrap(),
        "env": {"VQRO_TEST": "passed"}}, "deadline_ms": 10000}})).await;
    assert_eq!(core.until(|m| m["id"] == 2).await["result"]["outcome"], "observed");
    let envcheck = hc.root.path().join("envcheck");
    // The shell creates the file before `echo` writes to it: wait for the complete line, not just the file.
    for _ in 0..250 {
        if std::fs::read_to_string(&envcheck).is_ok_and(|s| s.ends_with('\n')) { break; }
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    assert_eq!(std::fs::read_to_string(&envcheck).unwrap().trim(), "env=passed");

    core.send(json!({"jsonrpc": "2.0", "id": 3, "method": "stream.open", "params": {"generation": 5, "stream": 1, "ref": term,
        "incarnation": inc, "cols": 100, "rows": 30, "history_lines": 0, "window_bytes": 65536}})).await;
    assert_eq!(core.until(|m| m["id"] == 3).await["result"]["initial"], "none");
    let input = "printf '\\033]7501;state=working:app=vqro\\007'; echo hi-$((40+2))\r";
    core.send(json!({"jsonrpc": "2.0", "method": "stream.input", "params": {"generation": 5, "stream": 1, "data": B64.encode(input)}})).await;
    let mut seen = Vec::new();
    let mut offset = 0u64;
    while !seen.windows(5).any(|w| w == b"hi-42") {
        let d = core.until(|m| m["method"] == "stream.data").await;
        assert_eq!(d["params"]["offset"].as_u64(), Some(offset));
        offset += data_of(&d).len() as u64;
        seen.extend(data_of(&d));
        core.send(json!({"jsonrpc": "2.0", "method": "stream.credit", "params": {"generation": 5, "stream": 1, "bytes": data_of(&d).len()}})).await;
    }
    let s = core.until(|m| m["method"] == "resource.upsert" && m["params"]["facts"]["ref"] == term.as_str() && m["params"]["facts"]["status"].is_object()).await;
    eprintln!("status as published: {}", s["params"]["facts"]["status"]);

    core.send(json!({"jsonrpc": "2.0", "id": 4, "method": "effect.invoke", "params": {"generation": 5, "effect": "e3",
        "op": "terminal.kill", "ref": term, "incarnation": inc, "args": {}, "deadline_ms": 10000}})).await;
    let k = core.until(|m| m["id"] == 4).await;
    assert_eq!(k["result"]["outcome"], "observed", "{k}");
    assert_eq!((k["result"]["data"]["facts"]["state"].as_str(), k["result"]["data"]["facts"]["exit"]["reason"].as_str()), (Some("finished"), Some("killed")));
    core.until(|m| m["method"] == "resource.upsert" && m["params"]["facts"]["state"] == "finished").await;
    let end = core.until(|m| (m["method"] == "stream.closed" || m["method"] == "stream.gap") && m["params"]["stream"] == 1).await;
    assert_eq!((end["method"].as_str(), end["params"]["reason"]["reason"].as_str()), (Some("stream.closed"), Some("killed")), "{end}");
    // Wrong incarnation: not_found, no effect.
    core.send(json!({"jsonrpc": "2.0", "id": 5, "method": "effect.invoke", "params": {"generation": 5, "effect": "e4",
        "op": "terminal.kill", "ref": term, "incarnation": "0", "args": {}, "deadline_ms": 10000}})).await;
    assert_eq!(core.until(|m| m["id"] == 5).await["error"]["data"]["kind"], "not_found");
}

#[tokio::test]
#[ignore = "requires ~/.local/bin/herdr-core; private core"]
async fn provider_restart_keeps_instance_and_ids_and_a_wiped_core_is_a_new_instance() {
    let hc = Hc::new();
    let (mut core, provider, reg, _) = start(&hc, "a").await;
    let instance = reg["instance"].as_str().unwrap().to_string();
    core.send(json!({"jsonrpc": "2.0", "id": 1, "method": "effect.invoke", "params": {"generation": 5, "effect": "e1",
        "op": "terminal.spawn", "args": {"argv": ["/usr/bin/sleep", "600"]}, "deadline_ms": 10000}})).await;
    let f = core.until(|m| m["id"] == 1).await["result"]["data"]["facts"].clone();
    let (term, inc) = (f["ref"].as_str().unwrap().to_string(), f["incarnation"].as_str().unwrap().to_string());
    drop(provider);
    drop(core);

    // Restart: same herdr-core, same instance, same ref and incarnation.
    let (core, provider, reg, resources) = start(&hc, "b").await;
    assert_eq!(reg["instance"].as_str(), Some(instance.as_str()));
    let again = resources.iter().find(|r| r["ref"] == term.as_str()).expect("the terminal is listed again");
    assert_eq!(again["incarnation"].as_str(), Some(inc.as_str()));
    drop(provider);
    drop(core);

    // Wipe: stop the private core, remove its state; the next core is a new instance without it.
    hc.stop();
    std::fs::remove_dir_all(hc.root.path().join("s/herdr-core/p")).unwrap();
    let (_core, _provider, reg, resources) = start(&hc, "c").await;
    assert_ne!(reg["instance"].as_str(), Some(instance.as_str()), "a wiped core is a new instance");
    assert!(resources.iter().all(|r| r["ref"] != term.as_str() || r["incarnation"] != inc.as_str()));
}

#[tokio::test]
#[ignore = "requires ~/.local/bin/herdr-core; private core"]
async fn status_events_keep_flowing_past_a_kilobyte_of_events() {
    // herdr-core's events channel is credited ("JSON lines, with credit", SubscribeResult.channel) and the
    // adapter returns no events credit; regression guard that more than a kilobyte of events still arrives.
    let hc = Hc::new();
    let (mut core, _provider, _, _) = start(&hc, "a").await;
    core.send(json!({"jsonrpc": "2.0", "id": 1, "method": "effect.invoke", "params": {"generation": 5, "effect": "e1",
        "op": "terminal.spawn", "args": {"argv": ["/bin/sh"]}, "deadline_ms": 10000}})).await;
    let f = core.until(|m| m["id"] == 1).await["result"]["data"]["facts"].clone();
    let (term, inc) = (f["ref"].as_str().unwrap().to_string(), f["incarnation"].as_str().unwrap().to_string());
    core.send(json!({"jsonrpc": "2.0", "id": 2, "method": "stream.open", "params": {"generation": 5, "stream": 1, "ref": term,
        "incarnation": inc, "cols": 100, "rows": 30, "history_lines": 0, "window_bytes": 262144}})).await;
    core.until(|m| m["id"] == 2).await;
    for i in 0..12 {
        let report = format!("printf '\\033]7501;state=working:app=n{i}\\007'; echo step-{i}\r");
        core.send(json!({"jsonrpc": "2.0", "method": "stream.input", "params": {"generation": 5, "stream": 1, "data": B64.encode(&report)}})).await;
        tokio::time::sleep(Duration::from_millis(150)).await;
    }
    core.until(|m| m["method"] == "resource.upsert" && m["params"]["facts"]["status"]["app"] == "n11").await;
}

#[tokio::test(flavor="multi_thread", worker_threads=2)]
#[ignore = "approved QA3_STATE_COPY input only; private herdr-core, source is never read here"]
async fn copied_realistic_state_upgrades_through_actual_defaults_and_provider_lookup() {
    let Ok(input)=std::env::var("QA3_STATE_COPY") else { return; };
    let hc=Hc::new(); let root=hc.root.path(); let state=root.join("copied-state"); std::fs::create_dir(&state).unwrap();
    let mut workspace:Value=serde_json::from_slice(&std::fs::read(Path::new(&input).join("workspace.json")).unwrap()).unwrap();
    let mut identities:Value=serde_json::from_slice(&std::fs::read(Path::new(&input).join("resources.json")).unwrap()).unwrap();
    // Preserve real layout shape/ids/history but never run copied declarations or user tools.
    for (key,entry) in workspace["entries"].as_object_mut().unwrap() { if key.starts_with("extension/") {entry["value"]["enabled"]=json!(false);} }
    let layouts:Vec<_>=workspace["entries"].as_object().unwrap().iter().filter(|(key,_)|key.starts_with("layout/")).map(|(key,value)|(key.clone(),value.clone())).collect();
    let mut argv=private_env(&hc);argv.extend([herdr_core().to_string_lossy().into_owned(),"connect".into()]);
    let native=vqro::server::start(root.join("native.sock"),root.join("native-state"),false,vqro::server::Backend::Herdr(argv),None).unwrap();
    let (old,_,_)=vqro::client::connect(&root.join("native.sock"),"copy-upgrade").await.unwrap();
    for _ in 0..200 {if native.lock().unwrap().providers["herdr"].synced {break;}tokio::time::sleep(Duration::from_millis(20)).await;}
    let mut expected=Vec::new();
    for (id,record) in identities["ids"].as_object_mut().unwrap() {
        if record["retired"]==true {continue;}
        let resource=old.call("resource.spawn",json!({"argv":["/usr/bin/sleep","600"]})).await.unwrap()["resource"].clone();
        record["identity"]=json!({"provider":"herdr","instance":resource["instance"],"reference":resource["backend_ref"],"incarnation":resource["incarnation"]});expected.push(id.clone());
    }
    vqro::server::shutdown(&native).await;
    std::fs::write(state.join("workspace.json"),workspace.to_string()).unwrap();std::fs::write(state.join("resources.json"),identities.to_string()).unwrap();
    let ext=root.join("extensions");std::fs::create_dir(&ext).unwrap();
    let mut defaults:Value=serde_json::from_slice(&std::fs::read(Path::new(env!("CARGO_MANIFEST_DIR")).join("extensions/defaults.json")).unwrap()).unwrap();
    for item in defaults["extensions"].as_array_mut().unwrap() {if item["name"]!="herdr" {item["enabled"]=json!(false);}}
    std::fs::write(ext.join("defaults.json"),defaults.to_string()).unwrap();
    let bin=root.join("bin");std::fs::create_dir(&bin).unwrap();std::os::unix::fs::symlink(herdr_core(),bin.join("hc")).unwrap();
    let socket=root.join("new.sock");let mut cmd=Command::new(env!("CARGO_BIN_EXE_vqro"));hc.env(&mut cmd);
    cmd.arg("serve").env("PATH",&bin).env("VQRO_STATE_DIR",&state).env("VQRO_SOCKET",&socket).env_remove("VQRO_SOCKET_SOURCE").env("VQRO_EXTENSIONS_DIR",&ext).stdout(std::process::Stdio::null()).stderr(core_stderr::capture(root));
    let mut process=Provider(Some(cmd.spawn().unwrap()));
    let peer=tokio::time::timeout(Duration::from_secs(10),async{loop{if let Ok((p,_,_))=vqro::client::connect(&socket,"copy-upgrade").await {break p;}tokio::time::sleep(Duration::from_millis(20)).await;}}).await.unwrap_or_else(|error|panic!("private core startup: {error}\n{}",core_stderr::detail(root)));
    let snapshot=tokio::time::timeout(Duration::from_secs(10),async{loop{let snap=peer.call("workspace.snapshot",Value::Null).await.unwrap();if expected.iter().all(|id|snap["resources"].as_array().unwrap().iter().any(|r|r["id"]==id.as_str()&&r["available"]==true)){break snap;}tokio::time::sleep(Duration::from_millis(20)).await;}}).await.unwrap();
    for (key,value) in layouts {assert_eq!(snapshot["entries"][&key],value,"copied layout/id structure changed");}
    assert_eq!(peer.call("resource.spawn",json!({"argv":["/usr/bin/sleep","600"]})).await.unwrap()["resource"]["provider"],"herdr");
    peer.call("core.shutdown",Value::Null).await.unwrap();
    for _ in 0..100 {if process.0.as_mut().unwrap().try_wait().unwrap().is_some(){break;}tokio::time::sleep(Duration::from_millis(20)).await;}
    println!("private realistic-copy upgrade passed: {} remapped identities; no source values logged",expected.len());
}

/// argv prefix that runs a program in this Hc's private environment (keeping VQRO_SOCKET and friends).
fn private_env(hc: &Hc) -> Vec<String> {
    hc.start_owned();
    let p = hc.root.path();
    ["/usr/bin/env".to_string(), format!("HOME={}", p.join("h").display()), format!("XDG_STATE_HOME={}", p.join("s").display()),
        format!("XDG_RUNTIME_DIR={}", p.join("r").display()), format!("XDG_CONFIG_HOME={}", p.join("c").display()),
        "HC_SESSION=p".into(), format!("HC_SOCKET={}", p.join("r/herdr-core/p.sock").display()), "PATH=".into()].to_vec()
}

#[tokio::test]
#[ignore = "requires ~/.local/bin/herdr-core; private core"]
async fn switching_a_state_dir_from_in_process_herdr_to_vqro_herdr_keeps_resource_ids() {
    use vqro::server::{start, Backend};
    let hc = Hc::new();
    let state = hc.root.path().join("vqro-state");
    // 1. The old way: the in-process herdr adapter.
    let mut argv = private_env(&hc);
    argv.extend([herdr_core().to_string_lossy().into_owned(), "connect".into()]);
    let sock_a = hc.root.path().join("a.sock");
    let core_a = start(sock_a.clone(), state.clone(), false, Backend::Herdr(argv), None).unwrap();
    let (a, _, _) = vqro::client::connect(&sock_a, "t").await.unwrap();
    let synced = |c: &vqro::core::Shared| c.lock().unwrap().snapshot()["providers"]["herdr"]["synced"] == true;
    for _ in 0..200 { if synced(&core_a) { break; } tokio::time::sleep(Duration::from_millis(50)).await; }
    let r = a.call("resource.spawn", json!({"argv": ["/usr/bin/sleep", "600"]})).await.unwrap();
    let rid = r["resource"]["id"].as_str().unwrap().to_string();
    let (reference, instance) = (r["resource"]["backend_ref"].clone(), r["resource"]["instance"].clone());
    a.call("command.invoke", json!({"name": "vqro.layout.reset"})).await.unwrap();
    vqro::server::shutdown(&core_a).await;

    // 2. The new way: same state dir, no in-process backend, vqro-herdr as the `herdr` extension.
    let sock_b = hc.root.path().join("b.sock");
    let core_b = start(sock_b.clone(), state, false, Backend::Extensions, None).unwrap();
    let (b, _, _) = vqro::client::connect(&sock_b, "t").await.unwrap();
    let mut ext = private_env(&hc);
    ext.extend([env!("CARGO_BIN_EXE_vqro-herdr").to_string(), "--hc".into(), herdr_core().to_string_lossy().into_owned(), "--name".into(), "herdr".into()]);
    b.call("workspace.apply", json!({"ops": [{"op": "set", "key": "extension/herdr", "value": {"argv": ext, "kind": "provider", "default": true}}]})).await.unwrap();
    let mut back = Value::Null;
    for _ in 0..200 {
        let snap = b.call("workspace.snapshot", Value::Null).await.unwrap();
        if let Some(res) = snap["resources"].as_array().unwrap().iter().find(|x| x["id"] == rid.as_str() && x["available"] == true) {
            back = res.clone();
            break;
        }
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    assert_eq!(back["id"], rid.as_str(), "the same vqro id comes back through vqro-herdr");
    assert_eq!((&back["backend_ref"], &back["instance"], back["provider"].as_str()), (&reference, &instance, Some("herdr")));
    // The tab made by layout reset still points at it.
    let layout = b.call("workspace.snapshot", Value::Null).await.unwrap()["entries"]["view/term-".to_string() + &rid].clone();
    assert_eq!(layout["value"]["resource"], rid.as_str());
    // New spawns without a provider go to vqro-herdr (the default provider extension).
    let fresh = b.call("resource.spawn", json!({"argv": ["/usr/bin/sleep", "600"]})).await.unwrap();
    assert_eq!(fresh["resource"]["provider"], "herdr");
    vqro::server::shutdown(&core_b).await;
}

#[tokio::test]
#[ignore = "requires ~/.local/bin/herdr-core; private core"]
async fn forget_removes_only_finished_terminals_from_a_private_herdr_core() {
    let hc = Hc::new();
    let (mut core, _provider, reg, _) = start(&hc, "f").await;
    assert!(reg["capabilities"]["resource.forget"].is_object());
    core.send(json!({"jsonrpc": "2.0", "id": 1, "method": "effect.invoke", "params": {"generation": 5, "effect": "e1",
        "op": "terminal.spawn", "args": {"argv": ["/bin/sh"]}, "deadline_ms": 10000}})).await;
    let f = core.until(|m| m["id"] == 1).await["result"]["data"]["facts"].clone();
    let (term, inc) = (f["ref"].as_str().unwrap().to_string(), f["incarnation"].as_str().unwrap().to_string());
    core.until(|m| m["method"] == "resource.upsert" && m["params"]["facts"]["ref"] == term.as_str()).await;
    let forget = |id: u64, effect: &str| json!({"jsonrpc": "2.0", "id": id, "method": "effect.invoke", "params": {"generation": 5, "effect": effect,
        "op": "resource.forget", "ref": term, "incarnation": inc, "args": {}, "deadline_ms": 10000}});

    core.send(forget(2, "e2")).await;
    let live = core.until(|m| m["id"] == 2).await;
    assert_eq!((live["result"]["outcome"].as_str(), live["result"]["error"]["kind"].as_str()), (Some("rejected"), Some("invalid")), "{live}");
    let listed = |all: &Value| all["terminals"].as_array().map(|t| t.iter().any(|t| t["address"] == term.as_str())).unwrap_or(false);
    let all = hc.hc(&["ls", "--all"]);
    assert!(listed(&all), "a live terminal is untouched: {all}");

    core.send(json!({"jsonrpc": "2.0", "id": 3, "method": "effect.invoke", "params": {"generation": 5, "effect": "e3",
        "op": "terminal.kill", "ref": term, "incarnation": inc, "args": {}, "deadline_ms": 10000}})).await;
    core.until(|m| m["id"] == 3).await;
    core.until(|m| m["method"] == "resource.upsert" && m["params"]["facts"]["state"] == "finished").await;
    assert!(listed(&hc.hc(&["ls", "--all"])), "herdr-core keeps the finished terminal until it is forgotten");

    core.send(forget(4, "e4")).await;
    let done = core.until(|m| m["id"] == 4).await;
    assert_eq!(done["result"]["outcome"], "observed", "{done}");
    let gone = core.until(|m| m["method"] == "resource.gone" && m["params"]["ref"] == term.as_str()).await;
    assert_eq!(gone["params"]["incarnation"], inc.as_str());
    assert!(!listed(&hc.hc(&["ls", "--all"])), "herdr-core removed it");
    // Forgetting again: already gone is the requested outcome.
    core.send(forget(5, "e5")).await;
    assert_eq!(core.until(|m| m["id"] == 5).await["result"]["outcome"], "observed");
}
