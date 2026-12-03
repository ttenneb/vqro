//! Installed-package metadata CLI. Local producer context is NEVER consumer admission or a grant.
use super::{Config, MAX_INPUT, STREAM, Wire, artifact_tag, facts, nonce, plugin_facts, text};
use serde::Deserialize;
use serde_json::{Value, json};
use std::ffi::OsStr;
use std::io::Read;
use std::path::PathBuf;
use std::time::Instant;

const MAX_CONFIG: usize = 32 * 1024;
const MAX_REVISION: u64 = (1 << 53) - 1;
const MAX_PAYLOAD: usize = 16 * 1024;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Requested {
    identity_restore: bool,
    state: bool,
    #[serde(rename = "inbox")]
    _inbox: bool,
    #[serde(rename = "testing")]
    _testing: bool,
    #[serde(rename = "accounts")]
    _accounts: bool,
    #[serde(rename = "shared_tasks")]
    _shared_tasks: bool,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Binding {
    v: u8,
    kind: String,
    profile: String,
    profile_revision: u64,
    package_id: String,
    asset_revision: String,
    selection: String,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Input {
    v: u8,
    binding: Binding,
    runtime: String,
    requested: Requested,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Selection {
    v: u8,
    source: String,
    profile: String,
    revision: u64,
    package_id: String,
    asset_revision: String,
}

pub(super) struct PluginConfig {
    config: Config,
    features: facts::Features,
}
impl PluginConfig {
    /// Pure local DTO validation. No profile/catalogue/qualification lookup or native config IO.
    pub(super) fn parse(
        args: &[String],
        selection: Option<&OsStr>,
        launched: bool,
    ) -> Option<Self> {
        if args.len() != 2 || args[0] != "--plugin-config" || args[1].len() > MAX_CONFIG {
            return None;
        }
        let input: Input = serde_json::from_str(&args[1]).ok()?;
        let (runtime, package) = match input.runtime.as_str() {
            "claude" => (super::Runtime::Claude, "vqro.claude-code"),
            "codex" => (super::Runtime::Codex, "vqro.codex"),
            _ => return None,
        };
        let bind = input.binding;
        if input.v != 1
            || bind.v != 1
            || bind.kind != "package"
            || bind.selection != "installed"
            || bind.package_id != package
            || bind.profile_revision == 0
            || bind.profile_revision > MAX_REVISION
            || !super::profile_id(&bind.profile)
            || bind.profile.contains('.')
            || !text(&bind.asset_revision, 256)
            || !(input.requested.identity_restore || input.requested.state)
        {
            return None;
        }
        if let Some(selection) = selection {
            let selection = selection.to_str()?;
            if selection.len() > MAX_CONFIG {
                return None;
            }
            let selected: Selection = serde_json::from_str(selection).ok()?;
            if selected.v != 1
                || selected.source != "installed"
                || selected.profile != bind.profile
                || selected.revision != bind.profile_revision
                || selected.package_id != bind.package_id
                || selected.asset_revision != bind.asset_revision
            {
                return None;
            }
        } else if launched {
            return None;
        }
        Some(Self {
            config: Config {
                runtime,
                profile: bind.profile,
                revision: bind.profile_revision,
                activation: PathBuf::new(),
            },
            features: facts::Features {
                identity: input.requested.identity_restore,
                state: input.requested.state,
            },
        })
    }
}

/// Final bound after identity-only artifact augmentation. An oversized identity is unknown, not truncated.
fn final_payload(
    config: &Config,
    mut publication: facts::Publication,
    artifacts: Option<&str>,
) -> Option<Value> {
    if publication.stream == STREAM && publication.payload["event"] != "unknown" {
        if let Some(tag) = artifact_tag(artifacts) {
            publication.payload["artifacts"] = tag;
        }
    }
    if serde_json::to_vec(&publication.payload).ok()?.len() <= MAX_PAYLOAD {
        return Some(publication.payload);
    }
    let mut unknown = json!({"v":1,"profile":config.profile,"profile_revision":config.revision,
        "family":config.runtime.family(),"writer":publication.payload["writer"],"event":"unknown",
        "session":null,"root":"unknown","native_mode":"not-reported","native_version":null,
        "source":"native_payload_too_large"});
    if publication.stream == facts::STATE_STREAM {
        unknown["state"] = json!("unknown");
        unknown["coverage"] = json!("partial");
    }
    Some(unknown)
}

pub(super) fn attempt(
    plugin: PluginConfig,
    endpoint: PathBuf,
    proof: String,
    artifacts: Option<String>,
    end: Instant,
) -> Option<()> {
    let mut input = Vec::new();
    std::io::stdin()
        .take(MAX_INPUT + 1)
        .read_to_end(&mut input)
        .ok()?;
    let native = plugin_facts(plugin.config.runtime, &input)?;
    let plan = facts::StreamScopes::fresh()?.plan(&plugin.config, native, plugin.features);
    if plan.is_empty() || Instant::now() >= end {
        return None;
    }
    let mut wire = Wire::observation(&endpoint, &proof, end)?;
    for publication in plan {
        if Instant::now() >= end {
            return None;
        }
        let stream = publication.stream;
        let payload = final_payload(&plugin.config, publication, artifacts.as_deref())?;
        let ack = wire.call(
            "terminal.observe",
            json!({"v":1,"stream":stream,"packet_id":nonce()?,"payload":payload}),
        )?;
        if ack["outcome"] != "observed" || !ack["seq"].as_u64().is_some_and(|seq| seq > 0) {
            return None; // Unknown ACK never retries identity or starts a second lane.
        }
    }
    Some(())
}

#[cfg(test)]
#[path = "plugin/tests.rs"]
mod tests;
