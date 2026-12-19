//! Offline diagnostic reader: no core connection, startup, writes or log rotation.
use anyhow::{Result, bail};
use clap::{Args as ClapArgs, ValueEnum};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::{
    io::{self, Write},
    path::PathBuf,
    time::Duration,
};

mod reader;
mod time;
use reader::Reader;
use time::{local_time, parse_time};

#[derive(Clone, Copy, Debug, Default, ValueEnum, PartialEq)]
enum Source {
    #[default]
    Events,
    Bridge,
    Client,
    Serve,
}
impl Source {
    fn file(self) -> &'static str {
        match self {
            Self::Events => "events.jsonl",
            Self::Bridge => "bridge-timing.log",
            Self::Client => "client-timing.log",
            Self::Serve => "serve.log",
        }
    }
    fn names(self) -> &'static [&'static str] {
        match self {
            Self::Events => &[
                "events.jsonl",
                "events.jsonl.1",
                "events.jsonl.2",
                "events.jsonl.3",
            ],
            Self::Bridge => &["bridge-timing.log", "bridge-timing.log.1"],
            Self::Client => &["client-timing.log", "client-timing.log.1"],
            Self::Serve => &["serve.log"],
        }
    }
    fn generations(self) -> usize {
        match self {
            Self::Events => 4,
            Self::Bridge | Self::Client => 2,
            Self::Serve => 1,
        }
    }
}

/// Read the local recorder offline, even with every extension/core stopped.
#[derive(ClapArgs)]
pub struct Args {
    /// State root on this execution host (otherwise VQRO_STATE_DIR/platform default).
    #[arg(long)]
    state_dir: Option<PathBuf>,
    /// Explicit legacy source; default events never merges legacy files.
    #[arg(long, value_enum, default_value = "events")]
    source: Source,
    /// Inclusive observation time: RFC3339 with offset, or epoch milliseconds.
    #[arg(long)]
    since: Option<String>,
    /// Inclusive observation time, same syntax as --since.
    #[arg(long)]
    until: Option<String>,
    /// Raw opaque id, h:<digest>, field:h:<digest>, or txn:<epoch>:<number>.
    #[arg(long)]
    id: Option<String>,
    /// Resource or principal id; use resource:/principal: to disambiguate.
    #[arg(long)]
    agent: Option<String>,
    #[arg(long)]
    workspace: Option<String>,
    #[arg(long)]
    kind: Option<String>,
    /// Filter the structured event's source (core/client/extension/bridge).
    #[arg(long)]
    event_source: Option<String>,
    /// Last matching records in retained file order (not distributed timestamp order).
    #[arg(long, default_value_t=100, value_parser=clap::value_parser!(u16).range(1..=1000))]
    limit: u16,
    /// Emit sanitized schema objects, one JSON object per line. Warnings go to stderr.
    #[arg(long)]
    json: bool,
    /// After history, poll the files every 250 ms; never subscribes to domain events.
    #[arg(long)]
    follow: bool,
}

pub fn run(args: Args) -> Result<()> {
    let root = args
        .state_dir
        .clone()
        .map(Ok)
        .unwrap_or_else(crate::paths::state_dir)?;
    let mut reader = Reader::new(root, &args)?;
    if reader.filter.short_id {
        writeln!(
            io::stderr(),
            "vqro logs: ambiguous short digest: prefix matching can join unrelated identities"
        )?;
    }
    let mut output = io::stdout().lock();
    let mut warnings = 0u8;
    loop {
        let page = reader.poll()?;
        if let Some(file) = &page.truncated {
            writeln!(
                io::stderr(),
                "vqro logs: {file} was truncated; reading it again from the start; earlier lines may repeat"
            )?;
        }
        if page.gap {
            writeln!(
                io::stderr(),
                "vqro logs: gap: file cursor no longer retained, file replaced/truncated, or read budget exceeded; continuity unknown"
            )?;
        }
        if page.skipped > 0 && warnings < 8 {
            writeln!(
                io::stderr(),
                "vqro logs: skipped {} malformed, oversized, unsupported or incomplete records",
                page.skipped
            )?;
            warnings += 1;
            if warnings == 8 {
                writeln!(
                    io::stderr(),
                    "vqro logs: further reader warnings suppressed"
                )?;
            }
        }
        for record in page.records {
            if args.json {
                // Escape non-ASCII too: bidi/format characters cannot affect the terminal.
                writeln!(output, "{}", safe_json(&record)?)?;
            } else {
                let at = record["ts_unix_ms"]
                    .as_u64()
                    .map(local_time)
                    .unwrap_or_else(|| "time-unknown".into());
                let kind = record["kind"].as_str().unwrap_or("unknown");
                let source = record["source"].as_str().unwrap_or("unknown");
                let details = [
                    "event_id",
                    "trace",
                    "send",
                    "delivery",
                    "txn",
                    "stage",
                    "outcome",
                    "duration_ms",
                    "total_ms",
                    "suppressed",
                    "dropped",
                ]
                .into_iter()
                .filter_map(|key| {
                    record.get(key).map(|v| {
                        format!(
                            "{key}={}",
                            v.as_str()
                                .map(str::to_owned)
                                .unwrap_or_else(|| v.to_string())
                        )
                    })
                })
                .collect::<Vec<_>>()
                .join(" ");
                writeln!(
                    output,
                    "{at} {} {} {}",
                    safe_text(source),
                    safe_text(kind),
                    safe_text(&details)
                )?;
            }
        }
        output.flush()?;
        if !args.follow {
            return Ok(());
        }
        std::thread::sleep(Duration::from_millis(250));
    }
}
fn safe_text(value: &str) -> String {
    let mut out = String::with_capacity(value.len());
    for c in value.chars() {
        if c.is_ascii_graphic() || c == ' ' {
            out.push(c);
        } else {
            out.extend(c.escape_default());
        }
    }
    out
}
fn safe_json(value: &Value) -> Result<String> {
    let json = serde_json::to_string(value)?;
    let mut out = String::with_capacity(json.len());
    for c in json.chars() {
        if c.is_ascii() && c != '\u{007f}' {
            out.push(c);
        } else {
            for unit in c.encode_utf16(&mut [0; 2]) {
                out.push_str(&format!("\\u{unit:04x}"));
            }
        }
    }
    Ok(out)
}

const ID_FIELDS: &[&str] = &[
    "writer",
    "workspace",
    "agent",
    "resource",
    "provider",
    "extension",
    "author",
    "actor",
    "principal",
    "initiator",
    "effect",
    "operation",
    "delivery",
    "run",
    "trace",
    "parent",
    "agent_epoch",
    "send",
    "req",
];
#[derive(Clone)]
struct Identity {
    field: Option<String>,
    epoch: Option<String>,
    value: String,
    short: bool,
}
impl Identity {
    fn parse(value: &str, allow_txn: bool) -> Result<Self> {
        if let Some(rest) = value.strip_prefix("txn:").filter(|_| allow_txn) {
            let Some((epoch, number)) = rest.rsplit_once(':') else {
                bail!("txn filter requires txn:<core epoch>:<number>");
            };
            if !valid_epoch(epoch) || number.parse::<u64>().is_err() {
                bail!("invalid qualified txn reference");
            }
            return Ok(Self {
                field: Some("txn".into()),
                epoch: Some(epoch.into()),
                value: number.parse::<u64>()?.to_string(),
                short: false,
            });
        }
        if let Some(number) = value
            .strip_prefix("req:")
            .and_then(|n| n.parse::<u64>().ok())
        {
            return Ok(Self {
                field: Some("req".into()),
                epoch: None,
                value: number.to_string(),
                short: false,
            });
        }
        let (field, rest) = value
            .split_once(':')
            .filter(|(field, _)| ID_FIELDS.contains(field))
            .map(|(f, r)| (Some(f.to_owned()), r))
            .unwrap_or((None, value));
        let (epoch, rest) = if field.as_deref() == Some("effect") {
            rest.split_once(':')
                .filter(|(e, _)| valid_epoch(e))
                .map(|(e, r)| (Some(e.to_owned()), r))
                .unwrap_or((None, rest))
        } else {
            (None, rest)
        };
        if rest.is_empty() || rest.len() > 256 {
            bail!("identifier must have 1..256 UTF-8 bytes");
        }
        let (value, short) = if let Some(digest) = rest.strip_prefix("h:") {
            if ![16, 64].contains(&digest.len())
                || !digest
                    .bytes()
                    .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
            {
                bail!("digest must be h: followed by 16 or 64 lowercase hexadecimal digits");
            }
            (rest.to_owned(), digest.len() == 16)
        } else {
            (format!("h:{:x}", Sha256::digest(rest.as_bytes())), false)
        };
        Ok(Self {
            field,
            epoch,
            value,
            short,
        })
    }
    fn matches(&self, record: &Value, fields: &[&str]) -> bool {
        if self
            .epoch
            .as_ref()
            .is_some_and(|e| record["core_epoch"].as_str() != Some(e))
        {
            return false;
        }
        if matches!(self.field.as_deref(), Some("txn" | "req")) {
            if let Some(number) = record[self.field.as_deref().unwrap()].as_u64() {
                return number.to_string() == self.value;
            }
        }
        fields
            .iter()
            .filter(|f| {
                self.field
                    .as_ref()
                    .is_none_or(|field| field.as_str() == **f)
            })
            .any(|field| {
                let value = if *field == "parent" && record["parent"].is_object() {
                    &record["parent"]["id"]
                } else {
                    &record[*field]
                };
                value.as_str().is_some_and(|v| {
                    v == self.value
                        || (v.starts_with("h:")
                            && (self.short || v.len() == 18)
                            && (v.starts_with(&self.value) || self.value.starts_with(v)))
                })
            })
    }
}
fn valid_epoch(value: &str) -> bool {
    value.len() == 32
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}
struct Filter {
    since: Option<u64>,
    until: Option<u64>,
    id: Option<Identity>,
    agent: Option<Identity>,
    workspace: Option<Identity>,
    kind: Option<String>,
    source: Option<String>,
    short_id: bool,
}
impl Filter {
    fn new(args: &Args) -> Result<Self> {
        let since = args.since.as_deref().map(parse_time).transpose()?;
        let until = args.until.as_deref().map(parse_time).transpose()?;
        if since.zip(until).is_some_and(|(s, u)| s > u) {
            bail!("--since must not be after --until");
        }
        let id = args
            .id
            .as_deref()
            .map(|v| Identity::parse(v, true))
            .transpose()?;
        let agent = args
            .agent
            .as_deref()
            .map(|v| Identity::parse(v, false))
            .transpose()?;
        if agent
            .as_ref()
            .and_then(|v| v.field.as_deref())
            .is_some_and(|f| !["resource", "principal", "agent"].contains(&f))
        {
            bail!("--agent accepts only resource:, principal: or agent: identities");
        }
        let workspace = args
            .workspace
            .as_deref()
            .map(|v| Identity::parse(v, false))
            .transpose()?;
        if workspace
            .as_ref()
            .and_then(|v| v.field.as_deref())
            .is_some_and(|f| f != "workspace")
        {
            bail!("--workspace accepts a workspace identity");
        }
        if args.source != Source::Events
            && (agent.is_some() || workspace.is_some() || args.event_source.is_some())
        {
            bail!("legacy timing has no agent/workspace/structured source identity");
        }
        let short_id = [&id, &agent, &workspace]
            .iter()
            .any(|v| v.as_ref().is_some_and(|id| id.short))
            || (args.source != Source::Events
                && id.as_ref().is_some_and(|id| id.value.starts_with("h:")));
        Ok(Self {
            since,
            until,
            id,
            agent,
            workspace,
            kind: args.kind.clone(),
            source: args.event_source.clone(),
            short_id,
        })
    }
    fn matches(&self, record: &Value) -> bool {
        let ts = record["ts_unix_ms"].as_u64();
        !self.since.is_some_and(|s| ts.is_none_or(|t| t < s))
            && !self.until.is_some_and(|u| ts.is_none_or(|t| t > u))
            && self
                .kind
                .as_ref()
                .is_none_or(|kind| record["kind"].as_str() == Some(kind))
            && self
                .source
                .as_ref()
                .is_none_or(|source| record["source"].as_str() == Some(source))
            && self
                .id
                .as_ref()
                .is_none_or(|id| id.matches(record, ID_FIELDS))
            && self
                .agent
                .as_ref()
                .is_none_or(|id| id.matches(record, &["agent", "resource", "principal"]))
            && self
                .workspace
                .as_ref()
                .is_none_or(|id| id.matches(record, &["workspace"]))
    }
}

#[cfg(test)]
#[path = "../tests/flight_recorder/admission.rs"]
mod integrated_admission_tests;
#[cfg(test)]
#[path = "logs_review_tests.rs"]
mod review_tests;
#[cfg(test)]
#[path = "logs_schema_tests.rs"]
mod schema_tests;
#[cfg(test)]
#[path = "logs_tests.rs"]
mod tests;
