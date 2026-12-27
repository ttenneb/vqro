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
        #[arg(long)]
        report: bool,
        #[arg(long)]
        log_file: Option<std::path::PathBuf>,
        #[arg(required = true, num_args = 1.., trailing_var_arg = true)]
        argv: Vec<std::ffi::OsString>,
    },
    #[cfg(unix)]
    #[command(name = "__core-exec", hide = true)]
    CoreExec {
        #[arg(long = "keep-env", allow_hyphen_values = true)]
        keys: Vec<std::ffi::OsString>,
        #[arg(required = true, num_args = 1.., last = true, allow_hyphen_values = true)]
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
    Call {
        method: String, params: Option<String>,
        /// Invoke commands with legacy interaction (may return choosers; no script safety claims).
        #[arg(long)]
        legacy_interaction: bool,
    },
    /// Run a command with script interaction (no chooser), independent of TTY.
    Run {
        name: String, args: Option<String>,
        /// Emit a structured JSON error to stderr; successful output is unchanged.
        #[arg(long)]
        json: bool,
        /// Explicit compatibility path: may return choosers; no script safety claims.
        #[arg(long)]
        legacy_interaction: bool,
    },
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
    /// Show extension-authored command help (JSON by default; never invokes a command).
    Help {
        name: String,
        /// Short purpose, argument names, one literal argv example and an optional Careful line.
        #[arg(long)]
        text: bool,
    },
}

#[tokio::main]
async fn main() -> std::process::ExitCode {
    let _ = client::executable_path(); // Remember the invoked install path before cwd/PATH can change.
    let cli = match Cli::try_parse() {
        Ok(cli) => cli,
        Err(error) if !error.use_stderr() => { let _ = error.print(); return std::process::ExitCode::SUCCESS; }
        Err(error) => {
            let json = std::env::args().skip(1).next().as_deref() == Some("run") && std::env::args().any(|arg|arg=="--json");
            let message = error.to_string().lines().next().unwrap_or("invalid CLI arguments").to_owned();
            let _ = render_error(&anyhow::anyhow!(message), json, &mut std::io::stderr());
            return std::process::ExitCode::FAILURE;
        }
    };
    let json = matches!(&cli.cmd, Cmd::Run {json:true,..});
    match run(cli.cmd).await {
        Err(error) if error.downcast_ref::<std::io::Error>().is_some_and(|e| e.kind() == std::io::ErrorKind::BrokenPipe) => std::process::ExitCode::SUCCESS,
        Err(error) => {
            let _ = render_error(&error, json, &mut std::io::stderr());
            std::process::ExitCode::FAILURE
        }
        Ok(()) => std::process::ExitCode::SUCCESS,
    }
}

async fn run(cmd: Cmd) -> Result<()> {
    match cmd {
        #[cfg(unix)]
        Cmd::Detach { argv, log_file, report } => Ok(client::run_detached(argv, log_file.as_deref(), report)?),
        #[cfg(unix)]
        Cmd::CoreExec { keys, argv } => Ok(client::exec_core_selected(keys, argv)?),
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
                    if hello["startup_notice"] == "caller_restart_unprotected" {
                        writeln!(std::io::stdout(), "{}", client::CORE_CALLER_WARNING)?;
                    }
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
        Cmd::Call { method, params, legacy_interaction } => {
            let params: Value = match params { Some(p) => serde_json::from_str(&p)?, None => Value::Null };
            call(&method, params, !legacy_interaction).await
        }
        Cmd::Run { name, args, legacy_interaction, .. } => {
            let args: Value = match args { Some(a) => serde_json::from_str(&a)?, None => Value::Null };
            call("command.invoke", serde_json::json!({"name": name, "args": args}), !legacy_interaction).await
        }
        Cmd::Commands { extension, prefix, text, after, limit, details } => {
            let mut query = serde_json::json!({"paged":true,"limit":limit,"summary":!details});
            for (key,value) in [("extension",extension),("prefix",prefix),("text",text),("after",after)] {
                if let Some(value) = value { query[key] = serde_json::json!(value); }
            }
            let page = command_page(query).await?;
            print_discovery(&page)
        }
        Cmd::Help { name, text } => command_help(&name, text).await,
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

async fn call(method: &str, mut params: Value, script_default: bool) -> Result<()> {
    let script = method == "command.invoke" && (script_default || params["interaction"] == "script");
    // Script errors are exactly two stderr lines (or one JSON object), including slow hello.
    // The connection still waits for liveness, without a new timeout or a progress side channel.
    let (peer, _incoming, _) = if script { client::connect_tool(&paths::socket_path()?, "cli").await? } else { connect_cli().await? };
    if script {
        if !params.is_object() { bail!(vqro::provider::rejected("invalid", "command.invoke needs an object; command not invoked")); }
        // Older cores may ignore this context. Keep dispatch compatible and still catch their
        // popup results below; never infer a clean pre-effect refusal from a returned popup.
        params["interaction"] = serde_json::json!("script");
    }
    // Snapshot recovery is read-only and should report promptly. Keep the existing
    // deadline for arbitrary commands/effects; never replay an uncertain request.
    let deadline = if method == "workspace.snapshot" { std::time::Duration::from_secs(5) } else { vqro::rpc::DEFAULT_CALL_TIMEOUT };
    match peer.call_with_timeout(method, params, deadline).await {
        Ok(v) => {
            if script && v["client"].get("popup").is_some_and(|value|!value.is_null()) {
                let mut error = vqro::provider::indeterminate("handler returned a popup in script interaction; effects unknown");
                error.data.as_mut().unwrap()["kind"] = serde_json::json!("unsupported");
                error.data.as_mut().unwrap()["result"] = v;
                bail!(error);
            }
            writeln!(std::io::stdout(), "{}", serde_json::to_string_pretty(&v)?)?;
            Ok(())
        }
        Err(e) => Err(e.into()),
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

/// Error text is one bounded escaped line, followed by one display-only next action.
fn render_error(error: &anyhow::Error, json_output: bool, out: &mut impl Write) -> Result<()> {
    const LIMIT: usize = 32 * 1024;
    fn bounded(text: &str) -> String {
        let mut end = text.len().min(1024);
        while !text.is_char_boundary(end) { end -= 1; }
        let mut escaped = escape_terminal_controls(&text[..end]);
        if end < text.len() { escaped.push_str("… [truncated]"); }
        escaped
    }
    let rpc = error.downcast_ref::<vqro::rpc::RpcError>();
    let mut wire = rpc.cloned().unwrap_or_else(||vqro::rpc::RpcError::new("invalid",format!("{error:#}")));
    let kind = wire.kind().to_owned();
    let data = wire.data.get_or_insert_with(||serde_json::json!({}));
    if !data.is_object() { *data = serde_json::json!({"kind":kind,"incomplete":true}); }
    data.as_object_mut().unwrap().entry("kind").or_insert(serde_json::json!(kind));
    let uncertain = data.get("outcome").is_some_and(|outcome|!outcome.is_null() && outcome!="rejected")
        || (data["outcome"]!="rejected" && matches!(data["kind"].as_str(),Some("timeout"|"disconnected"|"io"|"backend"|"unavailable"|"indeterminate")));
    if uncertain {
        data["next"] = serde_json::json!({"text":"inspect the original delivery; do not resend."});
    } else if data["next"]["text"].as_str().is_none_or(|text|text.trim().is_empty()) {
        data["next"] = serde_json::json!({"text":"inspect usage with vqro --help"});
    }
    let mut next = bounded(data["next"]["text"].as_str().unwrap_or("inspect usage with vqro --help"));
    if let Some(argv) = data["next"]["argv"].as_array().filter(|args|args.len()<=32 && args.iter().all(Value::is_string)) {
        next.push_str(" (argv: "); next.push_str(&bounded(&serde_json::to_string(argv)?)); next.push(')');
    }
    if json_output {
        let mut output = escape_terminal_controls(&serde_json::to_string(&serde_json::json!({"error":wire}))?);
        if output.len().saturating_add(1)>LIMIT {
            // Preserve the result classification; never turn omitted evidence into a clean rejection.
            let fallback = serde_json::json!({"error":{"code":wire.code,"message":bounded(&wire.message),
                "data":{"kind":bounded(wire.kind()),"outcome":wire.data.as_ref().and_then(|data|data.get("outcome"))
                    .map(|value|value.as_str().map(bounded).unwrap_or_else(||"unknown".to_owned())),
                    "incomplete":true,"next":{"text":if uncertain {"inspect the original delivery; do not resend."} else {"inspect usage with vqro --help"}}}}});
            output = escape_terminal_controls(&serde_json::to_string(&fallback)?);
        }
        // Check the final encoded representation too, not only the discarded original.
        if output.len().saturating_add(1)>LIMIT {
            output = serde_json::json!({"error":{"code":wire.code,"message":"error details omitted",
                "data":{"kind":"error","outcome":if uncertain {"indeterminate"} else {"unknown"},
                    "incomplete":true,"next":{"text":"inspect the original delivery; do not resend."}}}}).to_string();
        }
        writeln!(out,"{output}")?;
    } else {
        writeln!(out,"{} ({})",bounded(&wire.message),bounded(wire.kind()))?;
        writeln!(out,"next: {next}")?;
    }
    Ok(())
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

fn text_help(name: &str, row: &Value) -> Result<String> {
    fn short_doc(text: &str) -> String {
        let mut end = text.len().min(256);
        while !text.is_char_boundary(end) { end -= 1; }
        let mut text_out = escape_terminal_controls(&text[..end]);
        if end < text.len() { text_out.push_str("… (see JSON help)"); }
        text_out
    }
    let summary = row["description"].as_str().filter(|value|!value.trim().is_empty())
        .or_else(||row["title"].as_str().filter(|value|!value.trim().is_empty()))
        .unwrap_or("Documentation not declared.");
    let args = if let Some(properties) = row["args_schema"]["properties"].as_object().filter(|fields|!fields.is_empty()) {
        let mut keys: Vec<_> = properties.keys().collect(); keys.sort_unstable();
        let mut names = Vec::new();
        for key in keys.iter().take(12) {
            let name = if key.len()>64 { "<long argument name; see JSON help>".into() }
                else if key.bytes().all(|byte|byte.is_ascii_alphanumeric() || byte==b'_') && !key.is_empty() { (*key).clone() }
                else { serde_json::to_string(key)? };
            names.push(escape_terminal_controls(&name));
        }
        if keys.len()>12 { names.push(format!("… (+{} more; see JSON help)",keys.len()-12)); }
        names.join(", ")
    } else { "not declared".into() };
    let example = if let Some(args) = row["examples"].as_array().and_then(|rows|rows.first())
        .and_then(|example|example.get("args")).filter(|args|args.is_object()) {
        let argv = serde_json::json!(["vqro","run",name,serde_json::to_string(args)?]);
        let literal = escape_terminal_controls(&serde_json::to_string(&argv)?);
        if literal.len()>1024 { "Example: declared example is large; see JSON help".to_owned() }
        else { format!("Example (argv): {literal}") }
    } else { "Example: not declared".into() };
    let mut lines = vec![format!("{} — {}",escape_terminal_controls(name),short_doc(summary)), format!("Args: {args}"), example];
    if let Some(careful) = row["careful"].as_str().filter(|value|!value.trim().is_empty()) {
        lines.push(format!("Careful: {}",escape_terminal_controls(careful)));
    }
    let text = lines.join("\n");
    if text.len().saturating_add(1)>vqro::commands::PAGE_BYTES {
        bail!(vqro::rpc::RpcError::new("too_large", "text help output exceeds 32 KiB; use JSON help"));
    }
    Ok(text)
}

async fn command_help(name: &str, text: bool) -> Result<()> {
    let page = command_page(serde_json::json!({"paged":true,"name":name,"summary":false,"limit":1})).await?;
    let rows = page["commands"].as_array().expect("validated page");
    let Some(row) = rows.first() else { bail!(vqro::rpc::RpcError::new("not_found", format!("no registered command {name}"))); };
    if rows.len()!=1 || row["name"]!=name || page["total"]!=1 || !page["next_after"].is_null() {
        bail!(vqro::rpc::RpcError::new("unsupported", "core did not return exact paged command discovery; help not printed"));
    }
    if text {
        writeln!(std::io::stdout(), "{}", text_help(name,row)?)?;
        return Ok(());
    }
    let output = serde_json::json!({
        "name":name,"summary":row["title"],"owner":row["owner"],"available":row["available"],
        "description":row["description"],"args_schema":row["args_schema"],"execution":row["execution"],"careful":row["careful"],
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

    #[cfg(unix)]
    #[test]
    fn detached_launch_accepts_old_callers_and_explicit_report_options() {
        let old = Cli::try_parse_from(["vqro", "__detach", "/private/vqro", "serve", "--safe"]).unwrap();
        match old.cmd {
            Cmd::Detach { argv, report, log_file } => {
                assert!(!report && log_file.is_none());
                assert_eq!(argv, ["/private/vqro", "serve", "--safe"].map(std::ffi::OsString::from));
            }
            _ => panic!("wrong command"),
        }
        let new = Cli::try_parse_from(["vqro", "__detach", "--report", "--log-file", "/private/a %n/log", "--", "/private/vqro", "serve"]).unwrap();
        match new.cmd {
            Cmd::Detach { argv, report, log_file } => {
                assert!(report);
                assert_eq!(log_file, Some(std::path::PathBuf::from("/private/a %n/log")));
                assert_eq!(argv, ["/private/vqro", "serve"].map(std::ffi::OsString::from));
            }
            _ => panic!("wrong command"),
        }
    }

    #[cfg(unix)]
    #[test]
    fn core_exec_parses_only_key_names_and_a_literal_direct_target() {
        let parsed = Cli::try_parse_from(["vqro", "__core-exec", "--keep-env=EMPTY", "--keep-env=LITERAL", "--", "/private/vqro", "serve"]).unwrap();
        match parsed.cmd {
            Cmd::CoreExec { keys, argv } => {
                assert_eq!(keys, ["EMPTY", "LITERAL"].map(std::ffi::OsString::from));
                assert_eq!(argv, ["/private/vqro", "serve"].map(std::ffi::OsString::from));
            }
            _ => panic!("wrong command"),
        }
    }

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
