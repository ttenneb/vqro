use anyhow::{bail, Result};
use clap::{Parser, Subcommand};
use serde_json::Value;
use std::io::Write;

use vqro::{client, paths, server, tui, ui_launch};

#[derive(Parser)]
#[command(name = "vqro", version, about = "Workspace primitives over any multiplexer", disable_help_subcommand = true)]
struct Cli {
    #[command(subcommand)]
    cmd: Cmd,
}

#[derive(Subcommand)]
enum Cmd {
    #[cfg(unix)]
    #[command(name = "__detach", hide = true)]
    Detach {
        #[arg(required = true, num_args = 1.., trailing_var_arg = true, allow_hyphen_values = true)]
        argv: Vec<std::ffi::OsString>,
    },
    /// Run the core.
    Serve {
        /// Start with all extensions stopped.
        #[arg(long)]
        safe: bool,
        /// Also run the in-memory fake backend in process (a test fixture). Real backends are
        /// provider extensions (extension/herdr runs vqro-herdr; extension/tmux runs vqro-tmux).
        #[arg(long)]
        fake: bool,
    },
    /// Open the terminal UI (starts the core in the background if it isn't running). Same as `vqro ui`.
    Tui,
    /// Open a UI client: the built-in terminal UI by default (always available for recovery), or a client
    /// described by `<extensions dir>/clients/<name>.json`. Starts the core if it isn't running.
    Ui {
        /// Client name (`tui` is the built-in one).
        client: Option<String>,
        /// List the available clients.
        #[arg(long)]
        list: bool,
        /// Extra arguments for the client.
        #[arg(last = true)]
        args: Vec<String>,
    },
    /// Read retained diagnostic files offline (never starts the core).
    Logs(vqro::logs::Args),
    /// Stop a background core.
    Stop,
    /// Show whether the core is running.
    Status,
    /// Call a core method: `vqro call workspace.snapshot` or `vqro call command.invoke '{"name":"tabs.open"}'`.
    Call { method: String, params: Option<String> },
    /// Run a command by name, with optional JSON args.
    Run { name: String, args: Option<String> },
    /// Show one bounded page of registered commands (JSON; no commands are invoked).
    Commands {
        /// Match the registering extension (public name, backing name or alias).
        #[arg(long)]
        extension: Option<String>,
        /// Match a case-sensitive command-name prefix.
        #[arg(long)]
        prefix: Option<String>,
        /// Match literal text in name, title or description (case-insensitive).
        #[arg(long)]
        text: Option<String>,
        /// Continue after this command name, from the previous page's next_after.
        #[arg(long)]
        after: Option<String>,
        /// Maximum rows in this page (1..100); the byte bound can return fewer.
        #[arg(long, default_value_t = 20, value_parser = clap::value_parser!(u16).range(1..=100))]
        limit: u16,
        /// Include extension-authored description, JSON args schema and examples.
        #[arg(long)]
        details: bool,
    },
    /// Show extension-authored command help as JSON (not shell command strings).
    Help { name: String },
}

#[tokio::main]
async fn main() -> Result<()> {
    let _ = client::executable_path(); // Remember the invoked install path before cwd/PATH can change.
    match run().await {
        Err(error) if error.downcast_ref::<std::io::Error>().is_some_and(|e| e.kind() == std::io::ErrorKind::BrokenPipe) => Ok(()),
        // Error messages can include command names or extension-authored RPC diagnostics too.
        Err(error) => Err(anyhow::anyhow!(escape_terminal_controls(&format!("{error:#}")))),
        Ok(()) => Ok(()),
    }
}

async fn run() -> Result<()> {
    match Cli::parse().cmd {
        #[cfg(unix)]
        Cmd::Detach { argv } => Ok(client::run_detached(argv)?),
        Cmd::Serve { safe, fake } => serve(safe, fake).await,
        Cmd::Tui => {
            client::ensure_core().await?;
            tui::run(&paths::socket_path()?).await
        }
        Cmd::Ui { client: name, list, args } => ui(name, list, args).await,
        Cmd::Logs(args) => vqro::logs::run(args),
        Cmd::Stop => stop().await,
        Cmd::Status => {
            match connect_cli().await {
                Ok((peer, _, hello)) => {
                    writeln!(std::io::stdout(), "running: {hello}")?;
                    let mine = client::build_stamp();
                    match peer.call_with_timeout("client.list", Value::Null, std::time::Duration::from_secs(2)).await {
                        Ok(list) => for c in list["clients"].as_array().into_iter().flatten() {
                            if c["client"] == "cli" {
                                continue;
                            }
                            let stale = match (c["build"].as_u64(), mine) {
                                (Some(b), Some(m)) if b < m => " (older build: restarts on its next reconnect)",
                                (None, _) if c["client"].is_string() => " (old build without self-restart: quit and reopen it)",
                                _ => "",
                            };
                            writeln!(std::io::stdout(), "client: {} {}{}", c["author"].as_str().unwrap_or("?"), c["version"].as_str().unwrap_or(""), stale)?;
                        },
                        Err(e) => writeln!(std::io::stderr(), "client list unavailable: {e}")?,
                    }
                }
                Err(e) if e.downcast_ref::<vqro::rpc::RpcError>().is_some() => writeln!(std::io::stdout(), "core status unavailable ({e})")?,
                Err(e) => writeln!(std::io::stdout(), "not running ({e})")?,
            }
            Ok(())
        }
        Cmd::Call { method, params } => {
            let params: Value = match params { Some(p) => serde_json::from_str(&p)?, None => Value::Null };
            call(&method, params).await
        }
        Cmd::Run { name, args } => {
            let args: Value = match args { Some(a) => serde_json::from_str(&a)?, None => Value::Null };
            call("command.invoke", serde_json::json!({"name": name, "args": args})).await
        }
        Cmd::Commands { extension, prefix, text, after, limit, details } => {
            let mut query = serde_json::json!({"paged":true,"limit":limit,"summary":!details});
            for (key,value) in [("extension",extension),("prefix",prefix),("text",text),("after",after)] {
                if let Some(value) = value { query[key] = serde_json::json!(value); }
            }
            let page = command_page(query).await?;
            print_discovery(&page)
        }
        Cmd::Help { name } => command_help(&name).await,
    }
}

async fn ui(name: Option<String>, list: bool, args: Vec<String>) -> Result<()> {
    let dir = paths::extensions_dir()?;
    if list {
        for c in ui_launch::list(&dir) {
            writeln!(std::io::stdout(), "{}\t{}\t{}", c["name"].as_str().unwrap_or(""), c["title"].as_str().unwrap_or(""), c["summary"].as_str().unwrap_or(""))?;
        }
        return Ok(());
    }
    let name = name.unwrap_or_else(|| "tui".into());
    if ui_launch::BUILTIN.contains(&name.as_str()) {
        client::ensure_core().await?;
        return tui::run(&paths::socket_path()?).await;
    }
    let manifest = ui_launch::find(&dir, &name)?;
    client::ensure_core().await?;
    let status = ui_launch::command(&dir, &manifest, &paths::socket_path()?, &args)?.status()
        .map_err(|e| anyhow::anyhow!("cannot start client {name}: {e}; `vqro ui` runs the built-in one"))?;
    if !status.success() {
        bail!("client {name} exited with {status}; `vqro ui` runs the built-in one");
    }
    Ok(())
}

async fn connect_cli() -> Result<(vqro::rpc::Peer, vqro::rpc::IncomingReceiver, Value)> {
    let socket = paths::socket_path()?;
    await_cli_hello(client::connect_tool(&socket, "cli"), std::io::stderr()).await
}

async fn await_cli_hello<T>(connection: impl std::future::Future<Output = Result<T>>, mut progress: impl Write) -> Result<T> {
    tokio::pin!(connection);
    tokio::select! {
        biased;
        result = &mut connection => result,
        _ = tokio::time::sleep(std::time::Duration::from_secs(2)) => {
            // Progress is best effort: a closed stderr must not cancel hello or skip the command.
            let _ = writeln!(progress, "vqro: still waiting for the core…");
            connection.await
        }
    }
}

async fn call(method: &str, params: Value) -> Result<()> {
    let (peer, _incoming, _) = connect_cli().await?;
    // Snapshot recovery is read-only and should report promptly. Keep the existing
    // deadline for arbitrary commands/effects; never replay an uncertain request.
    let deadline = if method == "workspace.snapshot" { std::time::Duration::from_secs(5) } else { vqro::rpc::DEFAULT_CALL_TIMEOUT };
    match peer.call_with_timeout(method, params, deadline).await {
        Ok(v) => {
            writeln!(std::io::stdout(), "{}", serde_json::to_string_pretty(&v)?)?;
            Ok(())
        }
        Err(e) => bail!("{e}"),
    }
}

/// Discovery is a single bounded read: no auto-start, effect invocation or fallback on an old core.
async fn command_page(query: Value) -> Result<Value> {
    let (peer, _incoming, _) = connect_cli().await?;
    let page = peer.call_with_timeout("command.list", query, std::time::Duration::from_secs(5)).await?;
    if !page["commands"].is_array() || !page["total"].is_u64()
        || !page.get("next_after").is_some_and(|v|v.is_null() || v.is_string()) {
        bail!(vqro::rpc::RpcError::new("unsupported", "core does not support paged command discovery; no unfiltered fallback was printed"));
    }
    if vqro::limits::encoded_bytes(&page)>vqro::commands::PAGE_BYTES {
        bail!(vqro::rpc::RpcError::new("too_large", "command discovery exceeds the 32 KiB page bound"));
    }
    Ok(page)
}

fn escape_terminal_controls(text: &str) -> String {
    use std::fmt::Write as _;
    let mut output = String::with_capacity(text.len());
    for ch in text.chars() {
        let mut utf8 = [0;4];
        if vqro::limits::text_controls(ch.encode_utf8(&mut utf8)) || matches!(ch,'\u{2028}'|'\u{2029}') {
            let mut utf16 = [0;2];
            for &unit in ch.encode_utf16(&mut utf16).iter() {
                write!(&mut output,"\\u{unit:04x}").expect("writing a String");
            }
        } else { output.push(ch); }
    }
    output
}

fn print_discovery(value: &Value) -> Result<()> {
    // serde_json already escapes C0; the pinned Cc/Cf profile and separators also need
    // explicit escaping. Compact JSON has no whitespace outside strings to transform.
    let output = escape_terminal_controls(&serde_json::to_string(value)?);
    if output.len().saturating_add(1)>vqro::commands::PAGE_BYTES {
        bail!(vqro::rpc::RpcError::new("too_large", "command discovery output exceeds 32 KiB; narrow the query or use summary output"));
    }
    writeln!(std::io::stdout(), "{output}")?;
    Ok(())
}

async fn command_help(name: &str) -> Result<()> {
    let page = command_page(serde_json::json!({"paged":true,"name":name,"summary":false,"limit":1})).await?;
    let rows = page["commands"].as_array().expect("validated page");
    let Some(row) = rows.first() else { bail!(vqro::rpc::RpcError::new("not_found", format!("no registered command {name}"))); };
    if rows.len()!=1 || row["name"]!=name || page["total"]!=1 || !page["next_after"].is_null() {
        bail!(vqro::rpc::RpcError::new("unsupported", "core did not return exact paged command discovery; help not printed"));
    }
    let output = serde_json::json!({
        "name":name,"summary":row["title"],"owner":row["owner"],"available":row["available"],
        "description":row["description"],"args_schema":row["args_schema"],
        "examples":row.get("examples").cloned().unwrap_or_else(||serde_json::json!([])),
        "metadata_notice":"Optional metadata not declared is null/empty, not evidence that a command needs no arguments. Extensions own argument validation.",
        "usage":["vqro","run",name,"<JSON args>"],
        "quoting":"Pass serialized JSON as one argument. In a shell use that shell's quoting rules; examples are JSON values, not shell command strings."
    });
    print_discovery(&output)
}

async fn stop() -> Result<()> {
    let request = async {
        let (peer, _incoming, _) = connect_cli().await?;
        peer.call_with_timeout("core.shutdown", Value::Null, std::time::Duration::from_secs(1)).await.map_err(anyhow::Error::from)
    }.await;
    match request {
        Ok(value) if value["outcome"] == "accepted" => { writeln!(std::io::stdout(), "core shutdown accepted")?; return Ok(()); }
        Ok(_) => bail!("core answered without accepting shutdown; pid fallback not used"),
        Err(error) if error.downcast_ref::<vqro::rpc::RpcError>().is_some_and(|e| !matches!(e.kind(), "timeout" | "disconnected")) => return Err(error),
        _ => {} // No answer: legacy Unix fallback only; never bypass a protocol refusal.
    }
    #[cfg(unix)]
    { stop_pidfile() }
    #[cfg(windows)]
    { bail!("core did not answer core.shutdown; Windows stop uses the protocol only (no pidfile or signal fallback)") }
}

#[cfg(unix)]
fn stop_pidfile() -> Result<()> {
    let pidfile = paths::state_dir()?.join("serve.pid");
    let pid = std::fs::read_to_string(&pidfile).map_err(|_| anyhow::anyhow!("no running core (no {})", pidfile.display()))?;
    let number: u32 = pid.trim().parse().map_err(|_| anyhow::anyhow!("invalid core pidfile"))?;
    if number <= 1 { bail!("refusing invalid core pid {number}"); }
    let status = std::process::Command::new("kill").arg(number.to_string()).status()?;
    if !status.success() {
        bail!("could not stop pid {}", pid.trim());
    }
    let _ = std::fs::remove_file(pidfile);
    writeln!(std::io::stdout(), "stopped core (pid {})", pid.trim())?;
    Ok(())
}

async fn serve(safe: bool, fake: bool) -> Result<()> {
    let socket = paths::socket_path()?;
    let backend = if fake { vqro::adapter::Backend::Fake } else { vqro::adapter::Backend::Extensions };
    let core = server::start(socket.clone(), paths::state_dir()?, safe, backend, Some(paths::extensions_dir()?))?;
    let pidfile = paths::state_dir()?.join("serve.pid");
    std::fs::write(&pidfile, std::process::id().to_string())?;
    eprintln!("vqro {} listening on {}{} ts_unix_ms={}", env!("CARGO_PKG_VERSION"), socket.display(), if safe { " (safe mode)" } else { "" }, vqro::store::now_ms());
    #[cfg(unix)]
    let mut term = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())?;
    let lifetime = core.lock().unwrap().shutdown.clone();
    #[cfg(unix)]
    let reason = tokio::select! {
        r = tokio::signal::ctrl_c() => { r?; "interrupt signal" },
        signal = term.recv() => if signal.is_some() { "terminate signal" } else { "terminate signal stream closed" },
        _ = lifetime.stopped() => "protocol/listener shutdown",
    };
    #[cfg(windows)]
    let reason = tokio::select! {
        r = tokio::signal::ctrl_c() => { r?; "interrupt signal" },
        _ = lifetime.stopped() => "protocol/listener shutdown",
    };
    eprintln!("vqro: stopping core ({reason}) ts_unix_ms={}", vqro::store::now_ms());
    server::shutdown(&core).await;
    // The server owns socket unlink. Do not remove a replacement core's fresh pidfile.
    if std::fs::read_to_string(&pidfile).ok().as_deref() == Some(&std::process::id().to_string()) { let _ = std::fs::remove_file(&pidfile); }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    struct BrokenStderr {
        attempted: Option<tokio::sync::oneshot::Sender<()>>,
        kind: std::io::ErrorKind,
    }
    impl Write for BrokenStderr {
        fn write(&mut self, _: &[u8]) -> std::io::Result<usize> {
            if let Some(attempted) = self.attempted.take() { let _ = attempted.send(()); }
            Err(std::io::Error::new(self.kind, "stderr closed"))
        }
        fn flush(&mut self) -> std::io::Result<()> { Ok(()) }
    }

    #[tokio::test(start_paused = true)]
    async fn broken_progress_stderr_does_not_cancel_live_hello() {
        for kind in [std::io::ErrorKind::BrokenPipe, std::io::ErrorKind::Other] {
            let (attempted, progress) = tokio::sync::oneshot::channel();
            let (release, reply) = tokio::sync::oneshot::channel();
            let waiting = tokio::spawn(await_cli_hello(async move {
                reply.await.map_err(anyhow::Error::from)
            }, BrokenStderr { attempted: Some(attempted), kind }));
            // Virtual time reaches the progress timer, but only its failed write releases hello.
            progress.await.unwrap();
            assert!(release.send("live hello").is_ok(), "failed stderr cancelled the live hello");
            assert_eq!(waiting.await.unwrap().unwrap(), "live hello");
        }
    }
}
