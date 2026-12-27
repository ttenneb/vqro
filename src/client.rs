//! Connecting to a running core.

use std::path::Path;

use anyhow::{Context, Result};
use serde_json::{json, Value};
use crate::transport;
#[cfg(unix)]
mod core_launch;

pub const CORE_CALLER_WARNING: &str = "vqro core is not protected from terminal restarts here — next: use an independent OS service (on Linux, enable a user systemd manager and restart the core).";
/// A limited launch is a diagnostic fact, not a backend lifetime capability.
pub fn core_startup_notice() -> Option<&'static str> {
    startup_notice_for(std::env::var_os("VQRO_CORE_CALLER_ISOLATION_LIMITED").as_deref())
}
fn startup_notice_for(value: Option<&std::ffi::OsStr>) -> Option<&'static str> {
    (value == Some(std::ffi::OsStr::new("1"))).then_some("caller_restart_unprotected")
}
/// Best-effort metadata diagnostics on an independent worker/connection (explicit supervision opt-in).
pub use crate::event_log::client::Emitter as LogEmitter;

use crate::rpc::{IncomingReceiver, Peer};

pub async fn connect(socket: &Path, client: &str) -> Result<(Peer, IncomingReceiver, Value)> {
    connect_with(socket,json!({"client":client,"version":env!("CARGO_PKG_VERSION"),"build":build_stamp()})).await
}
/// CLI/tool entry point. Bound only transport establishment; an open connection's hello waits
/// until reply or disconnect. The CLI reports progress; callers may impose an explicit deadline.
/// Ordinary SDK/UI connections never adopt a host credential implicitly.
pub async fn connect_tool(socket:&Path,client:&str)->Result<(Peer,IncomingReceiver,Value)>{
    connect_with_deadlines(socket,host_context_hello(json!({"client":client,"version":env!("CARGO_PKG_VERSION"),"build":build_stamp()})),
        Some(std::time::Duration::from_secs(2)),None).await
}
/// Explicitly use tool-host context only when no other configured identity is selected.
pub fn host_context_hello(mut hello:Value)->Value{
    let configured=std::env::var("VQRO_PRINCIPAL").ok().is_some_and(|p|p!=crate::principal::UNDECLARED);
    if hello.is_object() && hello.get("identity").is_none() && hello.get("host_context").is_none() && !configured {
        if let Ok(token)=std::env::var("VQRO_HOST_CONTEXT"){if !token.is_empty(){hello["host_context"]=json!(token);}}
    }
    hello
}
pub async fn connect_as(socket:&Path,client:&str,principal:&str)->Result<(Peer,IncomingReceiver,Value)> {
    connect_with_identity(socket,client,Some(crate::principal::Identity::Principal{principal:principal.into()})).await
}
pub async fn connect_with_identity(socket:&Path,client:&str,identity:Option<crate::principal::Identity>)->Result<(Peer,IncomingReceiver,Value)> {
    let mut hello=json!({"client":client,"version":env!("CARGO_PKG_VERSION"),"build":build_stamp()});
    if let Some(identity)=identity{hello["identity"]=json!(identity);}
    connect_with(socket,hello).await
}
/// Opt in to presenting the configured supervision credentials. Core still verifies the lifetime.
/// Generic children never opt in implicitly; explicit hello fields are never overwritten.
pub fn supervision_hello(mut hello:Value)->Value {
    if hello.get("extension").is_none() && hello.get("extension_token").is_none() {
        if let (Ok(name),Ok(token))=(std::env::var("VQRO_EXTENSION"),std::env::var("VQRO_EXTENSION_TOKEN")) {
            hello["extension"]=json!(name);hello["extension_token"]=json!(token);
        }
    }
    hello
}
/// Explicit public-name projection. This never changes supervised backing credentials.
pub fn extension_names_hello(mut hello:Value)->Value {
    if let Some(object)=hello.as_object_mut() {
        let features=object.entry("features").or_insert_with(||json!([]));
        if let Some(features)=features.as_array_mut(){if !features.iter().any(|f|f==crate::extension_names::FEATURE){features.push(json!(crate::extension_names::FEATURE));}}
    }
    hello
}
/// Explicit pane-only observer hello. No endpoint/context means inert; no core discovery.
/// Callers own the one 200ms total transport attempt. Never combine inherited identities.
pub fn observation_hello(mut hello:Value)->Option<Value>{
    if std::env::var("VQRO_SOCKET").ok().is_none_or(|s|s.is_empty()){return None;}
    let token=std::env::var("VQRO_OBSERVATION_CONTEXT").ok().filter(|s|!s.is_empty())?;
    if !hello.is_object()||["identity","extension","extension_token","host_context","token","bridge_token","resume_token","observation_context","invocation","on_behalf_of"].iter().any(|key|hello.get(key).is_some()){return None;}
    hello["observation_context"]=json!(token);Some(hello)
}
/// Positive support and binding, not an old core's ignored unknown hello field.
pub fn observation_verified(hello:&Value)->bool{
    hello["provides"].as_array().is_some_and(|caps|caps.iter().any(|cap|cap=="ability/vqro.terminal-observation@1"))
        &&hello["observation"]["verified"]==true
        &&["resource","provider","terminal_incarnation","context_id","epoch"].iter().all(|key|hello["observation"][key].as_str().is_some_and(|s|!s.is_empty()))
}
/// Explicit hello retains rendering declarations; environment identity is not supervision authority.
pub async fn connect_with(socket:&Path,hello:Value)->Result<(Peer,IncomingReceiver,Value)> {
    connect_with_deadlines(socket,hello,None,Some(crate::rpc::DEFAULT_CALL_TIMEOUT)).await
}
async fn connect_with_deadlines(socket:&Path,mut hello:Value,connect_timeout:Option<std::time::Duration>,hello_timeout:Option<std::time::Duration>)->Result<(Peer,IncomingReceiver,Value)> {
    let observation=hello.get("observation_context").is_some();
    if !observation&&hello.get("identity").is_none(){if let Ok(principal)=std::env::var("VQRO_PRINCIPAL"){if principal!=crate::principal::UNDECLARED{hello["identity"]=json!({"kind":"principal","principal":principal});}}}
    let connect = transport::connect(socket);
    let stream = match connect_timeout {
        Some(timeout) => tokio::time::timeout(timeout,connect).await
            .map_err(|_| crate::rpc::RpcError::new("timeout","core connection deadline expired"))?,
        None => connect.await,
    }.with_context(|| format!("cannot reach vqro at {} (is `vqro serve` running?)", socket.display()))?;
    let (r, w) = tokio::io::split(stream);
    let (peer, incoming) = Peer::spawn(r, w);
    let reply = match hello_timeout {
        Some(timeout) => peer.call_with_timeout("hello",hello,timeout).await,
        None => peer.call_until_closed("hello",hello).await,
    };
    let hello=match reply{Ok(hello)=>hello,Err(error)=>{peer.close();return Err(error.into());}};
    if observation&&!observation_verified(&hello){peer.close();anyhow::bail!("core did not verify pane observation binding; unsupported, no fallback authentication");}
    Ok((peer, incoming, hello))
}

/// Authentication refusal is not an absent core: abort before state access or background spawn.
pub(crate) fn core_probe_result<S>(result: std::io::Result<S>) -> Result<bool> {
    match result {
        Ok(_) => Ok(true),
        Err(error) if transport::is_server_verification_error(&error) => Err(error.into()),
        Err(_) => Ok(false),
    }
}

/// Start `vqro serve` only if nothing answers; never start past a server-authentication refusal.
pub async fn ensure_core() -> Result<()> {
    let socket = crate::paths::socket_path()?;
    if core_probe_result(transport::connect(&socket).await)? {
        return Ok(());
    }
    let state = crate::paths::state_dir()?;
    std::fs::create_dir_all(&state)?;
    // Like serve, wait for a predecessor's late writer or inherited descriptor before
    // spawning. Keep the blocking lock wait off async workers, and release the probe
    // before the child acquires its lifetime lock. Expiry reports the same error; no replay.
    let workspace=state.join("workspace.json");
    drop(tokio::task::spawn_blocking(move ||crate::store::Store::lock_state_within(
        &workspace,crate::store::STATE_LOCK_WAIT,
    )).await??);
    let log = std::fs::OpenOptions::new().create(true).append(true).open(state.join("serve.log"))?;
    let mut cmd = std::process::Command::new(executable_path()?);
    // A UI's own window state never reaches the core it starts.
    cmd.env_remove("VQRO_TUI_LAYOUT").env_remove("VQRO_HOST_CONTEXT").env_remove("VQRO_OBSERVATION_CONTEXT")
        .env("VQRO_STATE_DIR", &state).env("VQRO_SOCKET", &socket).env_remove("VQRO_SOCKET_SOURCE")
        .env("VQRO_EXTENSIONS_DIR", crate::paths::extensions_dir()?);
    cmd.arg("serve").stdin(std::process::Stdio::null()).stdout(log.try_clone()?).stderr(log.try_clone()?);
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;
        cmd.process_group(0);
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        use windows_sys::Win32::System::Threading::{DETACHED_PROCESS, CREATE_NEW_PROCESS_GROUP};
        // The core deliberately has no UI console/process group. CREATE_NO_WINDOW is ignored
        // with DETACHED_PROCESS; supervised descendants request it independently at each launch.
        cmd.creation_flags(DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP);
    }
    let mut intermediate = std::process::Command::new(executable_path()?);
    intermediate.arg("__detach").arg("--report").arg("--log-file").arg(state.join("serve.log"))
        .arg("--").arg(executable_path()?).arg("serve")
        .env_remove("VQRO_TUI_LAYOUT").env_remove("VQRO_HOST_CONTEXT").env_remove("VQRO_OBSERVATION_CONTEXT")
        .env("VQRO_STATE_DIR", &state).env("VQRO_SOCKET", &socket).env_remove("VQRO_SOCKET_SOURCE")
        .env("VQRO_EXTENSIONS_DIR", crate::paths::extensions_dir()?)
        .stdin(std::process::Stdio::null()).stdout(log.try_clone()?).stderr(log);
    if let Err(error) = spawn_core_process(cmd, intermediate).await {
        // A competing startup can win while our candidate exits. Observe once; never launch again.
        if core_probe_result(transport::connect(&socket).await)? {
            eprintln!("vqro: startup result unconfirmed ({error}); next: check vqro status; no replay.");
            return Ok(());
        }
        return Err(error.into());
    }
    for _ in 0..50 {
        tokio::time::sleep(std::time::Duration::from_millis(100)).await;
        if core_probe_result(transport::connect(&socket).await)? {
            return Ok(());
        }
    }
    anyhow::bail!("started `vqro serve` but it isn't answering; see {}", state.join("serve.log").display())
}


/// Internal launch boundary, also exercised across exec by the inert-process integration test.
/// Unix waits only for a short-lived intermediate: the core is never a child of the TUI,
/// including when the TUI execs a new image. Windows process handles do not create zombies.
#[doc(hidden)]
pub async fn spawn_core_process(command: std::process::Command, intermediate: std::process::Command) -> std::io::Result<u32> {
    #[cfg(unix)] {
        drop(command);
        let mut launcher = tokio::process::Command::from(intermediate);
        launcher.stdout(std::process::Stdio::piped()).kill_on_drop(true);
        let child = launcher.spawn()?;
        let output = tokio::time::timeout(std::time::Duration::from_secs(15), child.wait_with_output()).await
            .map_err(|_| std::io::Error::other("core launch outcome unconfirmed after timeout; inspect status/logs; no replay"))??;
        if !output.status.success() { return Err(std::io::Error::other(format!("core launch intermediate exited with {}; see serve.log; no replay", output.status))); }
        let report: core_launch::Report = serde_json::from_slice(&output.stdout).map_err(std::io::Error::other)?;
        if report.pid == 0 { return Err(std::io::Error::other("core launcher reported an invalid PID")); }
        if report.caller_isolation_limited { eprintln!("{CORE_CALLER_WARNING}"); }
        Ok(report.pid)
    }
    #[cfg(not(unix))] {
        let _ = intermediate;
        let mut command = command;
        Ok(command.spawn()?.id())
    }
}

/// Internal Unix intermediate. Stdio/environment are already selected by the caller; arguments
/// remain literal OS strings, never shell code. Its caller waits for this process before exec.
#[cfg(unix)]
#[doc(hidden)]
pub fn run_detached(argv: Vec<std::ffi::OsString>, log: Option<&Path>, report: bool) -> std::io::Result<()> {
    // An already-running older client can invoke this newly installed binary with
    // the original argv-only form. Preserve its regular inherited log destination.
    #[cfg(target_os = "linux")]
    let inherited_log = (!report && log.is_none()).then(|| std::fs::read_link("/proc/self/fd/1").ok())
        .flatten().filter(|path| path.is_absolute() && path.is_file());
    #[cfg(not(target_os = "linux"))]
    let inherited_log: Option<std::path::PathBuf> = None;
    let launched = core_launch::launch(argv, log.or(inherited_log.as_deref()))?;
    if report {
        use std::io::Write;
        serde_json::to_writer(std::io::stdout(), &launched).map_err(std::io::Error::other)?;
        writeln!(std::io::stdout())?;
    } else if launched.caller_isolation_limited {
        eprintln!("{CORE_CALLER_WARNING}");
    }
    Ok(()) // No core child remains owned by the TUI/installer when this intermediate exits.
}

/// Final service exec preserves exactly the launcher's selected environment, not manager extras.
#[cfg(unix)]
#[doc(hidden)]
pub fn exec_core_selected(keys: Vec<std::ffi::OsString>, argv: Vec<std::ffi::OsString>) -> std::io::Result<()> {
    core_launch::exec_selected(keys, argv)
}

/// Installed path, not the running inode: Linux appends ` (deleted)` after atomic replacement.
/// Preserve argv[0]'s symlink path so a new install can also replace the symlink's target.
pub fn executable_path() -> Result<std::path::PathBuf> {
    static PATH: std::sync::OnceLock<std::path::PathBuf> = std::sync::OnceLock::new();
    if let Some(path) = PATH.get() { return Ok(path.clone()); }
    let invoked = std::env::args_os().next().and_then(|arg| {
        let path = std::path::PathBuf::from(arg);
        if path.components().count() > 1 || path.is_absolute() {
            Some(if path.is_absolute() { path } else { std::env::current_dir().ok()?.join(path) })
        } else {
            std::env::split_paths(&std::env::var_os("PATH")?).map(|dir| dir.join(&path)).find(|path| executable_file(path))
        }
    });
    let path = select_executable(normalize_executable(std::env::current_exe()?), invoked);
    let _ = PATH.set(path.clone());
    Ok(PATH.get().cloned().unwrap_or(path))
}

fn select_executable(current: std::path::PathBuf, invoked: Option<std::path::PathBuf>) -> std::path::PathBuf {
    if executable_file(&current) {
        // Preserve an install symlink only when it really identifies this running image.
        if let Some(invoked)=invoked.filter(|p| p.canonicalize().ok().is_some_and(|p| Some(p)==current.canonicalize().ok())) { return invoked; }
        current
    } else { invoked.filter(|p| executable_file(p)).unwrap_or(current) }
}

fn executable_file(path: &Path) -> bool {
    let Ok(metadata)=std::fs::metadata(path) else { return false; };
    if !metadata.is_file() { return false; }
    #[cfg(unix)] { use std::os::unix::fs::PermissionsExt; if metadata.permissions().mode() & 0o111 == 0 { return false; } }
    true
}

fn normalize_executable(path: std::path::PathBuf) -> std::path::PathBuf {
    #[cfg(target_os = "linux")]
    if !path.exists() {
        use std::os::unix::ffi::{OsStrExt, OsStringExt};
        if let Some(bytes) = path.as_os_str().as_bytes().strip_suffix(b" (deleted)") {
            return std::path::PathBuf::from(std::ffi::OsString::from_vec(bytes.to_vec()));
        }
    }
    path
}

/// This binary's build identity: its modification time in seconds.
pub fn build_stamp() -> Option<u64> {
    static BUILD: std::sync::OnceLock<Option<u64>> = std::sync::OnceLock::new();
    *BUILD.get_or_init(|| {
        let exe = executable_path().ok()?;
        let m = std::fs::metadata(exe).ok()?.modified().ok()?;
        Some(m.duration_since(std::time::UNIX_EPOCH).ok()?.as_secs())
    })
}

#[cfg(all(test, target_os = "linux"))]
mod tests {
    use super::*;
    #[test]
    fn only_an_explicit_limited_launch_publishes_the_diagnostic_notice() {
        assert_eq!(startup_notice_for(Some(std::ffi::OsStr::new("1"))), Some("caller_restart_unprotected"));
        for value in [None, Some(std::ffi::OsStr::new("")), Some(std::ffi::OsStr::new("unknown"))] {
            assert_eq!(startup_notice_for(value), None); // Absence is not a protection claim.
        }
        assert!(CORE_CALLER_WARNING.contains("not protected from terminal restarts"));
        assert!(CORE_CALLER_WARNING.contains("next:"));
    }
    #[tokio::test]
    async fn exited_core_child_is_reaped_while_client_stays_alive() {
        let mut command = std::process::Command::new("/bin/sh");
        command.args(["-c", "exit 0"]).env_clear().stdin(std::process::Stdio::null())
            .stdout(std::process::Stdio::null()).stderr(std::process::Stdio::null());
        let mut intermediate = std::process::Command::new("/bin/sh");
        intermediate.args(["-c", "printf '{\"pid\":%s,\"mechanism\":\"fixture\",\"caller_isolation_limited\":false}\\n' $$"]);
        let pid = spawn_core_process(command, intermediate).await.unwrap();
        let deadline = tokio::time::Instant::now() + std::time::Duration::from_secs(2);
        let reaped = loop {
            // WNOWAIT observes our child's exit without doing the reaper's job for it.
            // SAFETY: zeroed siginfo_t is a valid output buffer; pid is our exact spawned child.
            let mut info = unsafe { std::mem::zeroed::<libc::siginfo_t>() };
            let result = unsafe { libc::waitid(libc::P_PID, pid, &mut info, libc::WEXITED | libc::WNOHANG | libc::WNOWAIT) };
            if result == -1 && std::io::Error::last_os_error().raw_os_error() == Some(libc::ECHILD) { break true; }
            if tokio::time::Instant::now() >= deadline { break false; }
            tokio::time::sleep(std::time::Duration::from_millis(5)).await;
        };
        // RED must not leave the very zombie it detects in the test runner.
        if !reaped {
            // SAFETY: only our own child is signalled/waited; kill is harmless if it already exited.
            unsafe { libc::kill(pid as libc::pid_t, libc::SIGKILL); libc::waitpid(pid as libc::pid_t, std::ptr::null_mut(), 0); }
        }
        assert!(reaped, "exited spawned core is still an unreaped child of the long-lived client");
    }

    #[test]
    fn running_image_wins_over_shadowed_argv0_and_preserves_verified_symlink() {
        use std::os::unix::fs::{PermissionsExt,symlink};let root=tempfile::tempdir().unwrap();
        let running=root.path().join("running");let shadow=root.path().join("vqro");
        for p in [&running,&shadow] {std::fs::write(p,b"fixture").unwrap();std::fs::set_permissions(p,std::fs::Permissions::from_mode(0o700)).unwrap();}
        assert_eq!(select_executable(running.clone(),Some(shadow)),running);
        let link=root.path().join("installed");symlink(&running,&link).unwrap();assert_eq!(select_executable(running,Some(link.clone())),link);
    }
    #[test]
    fn deleted_inode_suffix_resolves_replaced_install_but_not_a_real_suffix_name() {
        let dir=tempfile::tempdir().unwrap(); let installed=dir.path().join("vqro");
        std::fs::write(&installed,b"replacement").unwrap();
        assert_eq!(normalize_executable(dir.path().join("vqro (deleted)")),installed);
        let literal=dir.path().join("literal (deleted)"); std::fs::write(&literal,b"real filename").unwrap();
        assert_eq!(normalize_executable(literal.clone()),literal);
    }
}
