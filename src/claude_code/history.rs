//! Optional, version-qualified internal transcript reader. Never enumerates sessions or reads profiles.
//! See docs/research/claude-transcript-history.md for the pinned recognition/path evidence.
use serde_json::{Value, json};
use std::{
    collections::HashMap,
    fs::File,
    io::{Read, Seek, SeekFrom},
    path::{Path, PathBuf},
};
pub const MAX_BYTES: usize = 512 * 1024;
const MAX_ITEMS: usize = 128;
const TEXT_BYTES: usize = 1024;
const FORMAT: &str = "earlier messages could not be shown (unrecognised Claude transcript format)";
#[derive(Clone, Debug)]
pub struct Request {
    pub path: PathBuf,
    pub session: String,
    pub cwd: String,
}
#[derive(Debug)]
pub struct Tail {
    pub items: Vec<(String, Value)>,
    pub omitted: bool,
    pub bytes_read: usize,
}
fn qualified_platform(windows: bool) -> Result<(), String> {
    if windows {
        Err("earlier messages could not be shown (Claude transcript paths are unqualified on Windows)".into())
    } else {
        Ok(())
    }
}
fn qualified_path(value: &str) -> Result<(), String> {
    // Native config uses raw nullish env selection, NFC, then Node path.join.
    // Only this ASCII, nonempty, non-dot subset is qualified without reproducing those transforms.
    if value.is_empty()
        || !value.is_ascii()
        || value.chars().any(char::is_control)
        || value.split('/').any(|part| matches!(part, "." | ".."))
        || value.contains("//")
    {
        return Err("earlier messages could not be shown (unsupported exact Claude transcript path mapping)".into());
    }
    Ok(())
}
impl Request {
    pub fn from_launch(
        session: &str,
        cwd: &Path,
        env: &HashMap<String, String>,
    ) -> Result<Self, String> {
        qualified_platform(cfg!(windows))?;
        if session.is_empty()
            || session.len() > 128
            || !session
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || c == b'-')
        {
            return Err(
                "earlier messages could not be shown (exact transcript identity unavailable)"
                    .into(),
            );
        }
        if env.contains_key("CLAUDE_CODE_PROJECT_DIR_NAME")
            || env.contains_key("SELF_HOSTED_RUNNER_HOST_CONFIG_DIR")
        {
            return Err(
                "earlier messages could not be shown (unsupported transcript location override)"
                    .into(),
            );
        }
        let cwd_text = cwd
            .to_str()
            .filter(|_| cwd.is_absolute())
            .ok_or("earlier messages could not be shown (exact working directory unavailable)")?;
        qualified_path(cwd_text)?;
        let slug: String = cwd_text
            .encode_utf16()
            .map(|c| {
                if c <= 127 && (c as u8).is_ascii_alphanumeric() {
                    char::from(c as u8)
                } else {
                    '-'
                }
            })
            .collect();
        // Long native slugs have a separate hash variant. Do not guess it.
        if slug.len() > 200 {
            return Err(
                "earlier messages could not be shown (unsupported transcript location)".into(),
            );
        }
        let config = if let Some(config) = env.get("CLAUDE_CONFIG_DIR") {
            qualified_path(config)?;
            let path = PathBuf::from(config);
            if path.is_absolute() {
                path
            } else {
                cwd.join(path)
            }
        } else {
            let home = env
                .get("HOME")
                .ok_or("earlier messages could not be shown (launch home unavailable)")?;
            qualified_path(home)?;
            let home = PathBuf::from(home);
            if !home.is_absolute() {
                return Err("earlier messages could not be shown (launch home unavailable)".into());
            }
            home.join(".claude")
        };
        Ok(Self {
            path: config
                .join("projects")
                .join(slug)
                .join(format!("{session}.jsonl")),
            session: session.into(),
            cwd: cwd_text.into(),
        })
    }
}
fn text(value: &str, omitted: &mut bool) -> String {
    if value.len() <= TEXT_BYTES {
        return value.into();
    }
    *omitted = true;
    let mut end = TEXT_BYTES;
    while !value.is_char_boundary(end) {
        end -= 1;
    }
    value[..end].into()
}
fn recognize(
    row: &Value,
    req: &Request,
    omitted: &mut bool,
) -> Result<Option<(String, Value)>, String> {
    // Recognition table v1 / CLI 2.1.329. Known non-conversation records are
    // validated and omitted; every other type fails the WHOLE tail, not just one line.
    let metadata = match row["type"].as_str() {
        Some("file-history-snapshot") => Some(
            row["messageId"].is_string()
                && row["snapshot"].is_object()
                && row["isSnapshotUpdate"].is_boolean(),
        ),
        Some("queue-operation") => Some(
            row["sessionId"] == req.session
                && row["timestamp"].is_string()
                && matches!(
                    row["operation"].as_str(),
                    Some("enqueue" | "dequeue" | "remove")
                ),
        ),
        Some("last-prompt") => Some(
            row["sessionId"] == req.session
                && (row["lastPrompt"].is_string() || row["leafUuid"].is_string()),
        ),
        Some("custom-title") => {
            Some(row["sessionId"] == req.session && row["customTitle"].is_string())
        }
        Some("ai-title") => Some(row["sessionId"] == req.session && row["aiTitle"].is_string()),
        Some("system") if row["subtype"] == "turn_duration" => Some(
            row["sessionId"] == req.session
                && row["durationMs"].is_number()
                && row["uuid"].is_string(),
        ),
        _ => None,
    };
    if let Some(valid) = metadata {
        return if valid { Ok(None) } else { Err(FORMAT.into()) };
    }
    let role = match row["type"].as_str() {
        Some("user") => "user",
        Some("assistant") => "assistant",
        _ => return Err(FORMAT.into()),
    };
    if row["version"] != "2.1.329"
        || row["sessionId"] != req.session
        || row["cwd"] != req.cwd
        || row["isSidechain"] != false
        || row["message"]["role"] != role
        || !(row["parentUuid"].is_null() || row["parentUuid"].is_string())
    {
        return Err(FORMAT.into());
    }
    let id = row["uuid"]
        .as_str()
        .filter(|s| !s.is_empty() && s.len() <= 128 && !s.chars().any(char::is_control))
        .ok_or(FORMAT)?;
    let content = &row["message"]["content"];
    let mut blocks = Vec::new();
    if let Some(s) = content.as_str() {
        blocks.push(json!({"type":"text","text":text(s,omitted)}));
    } else if let Some(values) = content.as_array() {
        if values.len() > 128 {
            return Err(FORMAT.into());
        }
        for block in values {
            let summary = match block["type"].as_str() {
                Some("text") => text(block["text"].as_str().ok_or(FORMAT)?, omitted),
                Some("thinking")
                    if role == "assistant"
                        && block["thinking"].is_string()
                        && block["signature"].is_string() =>
                {
                    // Qualified native text, not its opaque signature. The projection applies the existing
                    // journal/entity limits after splitting; do not replace a supplied thought with a label.
                    blocks.push(json!({"type":"thought","text":block["thinking"]}));
                    continue;
                }
                Some("tool_use")
                    if role == "assistant"
                        && block["id"].is_string()
                        && block["input"].is_object() =>
                {
                    let name = block["name"]
                        .as_str()
                        .filter(|n| !n.is_empty() && n.len() <= 128)
                        .ok_or(FORMAT)?;
                    format!("[tool call: {name}]")
                }
                Some("tool_result")
                    if role == "user"
                        && block["tool_use_id"].is_string()
                        && (block["content"].is_string() || block["content"].is_array()) =>
                {
                    "[tool result]".into()
                }
                _ => return Err(FORMAT.into()),
            };
            if blocks.len() < 16 {
                blocks.push(json!({"type":"text","text":summary}));
            } else {
                *omitted = true;
            }
        }
    } else {
        return Err(FORMAT.into());
    }
    // Dedicated ids cannot collide with native UUID message identities. State also checks live entities.
    Ok(Some((
        format!("transcript-history:{id}"),
        json!({"role":role,"content":blocks,"historical":true,
        "history_source":"claude-transcript-extra","history_label":"Claude transcript history (extra)","final":true}),
    )))
}
pub fn read(req: &Request, version: &str) -> Result<Tail, String> {
    qualified_platform(cfg!(windows))?;
    if version != "2.1.329" {
        return Err(FORMAT.into());
    }
    // Reject non-regular paths before opening (in particular FIFOs); all work runs off runtime threads.
    let meta = std::fs::symlink_metadata(&req.path).map_err(|_| {
        "earlier messages could not be shown (transcript missing or unreadable)".to_string()
    })?;
    if !meta.file_type().is_file() {
        return Err("earlier messages could not be shown (ambiguous transcript file)".into());
    }
    let mut file = File::open(&req.path)
        .map_err(|_| "earlier messages could not be shown (transcript unreadable)".to_string())?;
    let opened = file
        .metadata()
        .map_err(|_| "earlier messages could not be shown (transcript unreadable)".to_string())?;
    if !opened.is_file() {
        return Err("earlier messages could not be shown (ambiguous transcript file)".into());
    }
    let size = opened.len();
    let start = size.saturating_sub(MAX_BYTES as u64);
    file.seek(SeekFrom::Start(start))
        .map_err(|_| "earlier messages could not be shown (transcript unreadable)".to_string())?;
    let mut bytes = Vec::with_capacity(MAX_BYTES);
    (&mut file)
        .take(size - start)
        .read_to_end(&mut bytes)
        .map_err(|_| "earlier messages could not be shown (transcript unreadable)".to_string())?;
    let after = file
        .metadata()
        .map_err(|_| "earlier messages could not be shown (transcript unreadable)".to_string())?;
    if after.len() != size
        || opened.modified().ok() != after.modified().ok()
        || bytes.len() as u64 != size - start
    {
        return Err(
            "earlier messages could not be shown (transcript changed while reading)".into(),
        );
    }
    let bytes_read = bytes.len();
    let slice = if start > 0 {
        bytes
            .iter()
            .position(|b| *b == b'\n')
            .map(|at| &bytes[at + 1..])
            .ok_or(FORMAT)?
    } else {
        &bytes
    };
    let raw = std::str::from_utf8(slice).map_err(|_| FORMAT.to_string())?;
    let mut omitted = start > 0;
    struct Node {
        parent: Option<String>,
        order: usize,
        item: (String, Value),
    }
    let mut nodes = std::collections::BTreeMap::<String, Node>::new();
    let mut explicit_leaf = None;
    for (order, line) in raw.lines().enumerate() {
        if line.is_empty() {
            return Err(FORMAT.into());
        }
        let row: Value = serde_json::from_str(line).map_err(|_| FORMAT.to_string())?;
        let projected = recognize(&row, req, &mut omitted)?;
        if row["type"] == "last-prompt" {
            if let Some(leaf) = row.get("leafUuid") {
                let leaf = leaf
                    .as_str()
                    .filter(|s| !s.is_empty() && s.len() <= 128)
                    .ok_or(FORMAT)?;
                // Append-only checkpoint snapshots: the newest explicit marker supersedes older markers.
                explicit_leaf = Some((leaf.to_owned(), order));
            }
        }
        if let Some(item) = projected {
            let id = row["uuid"].as_str().ok_or(FORMAT)?.to_owned();
            let parent = match row.get("parentUuid") {
                Some(Value::Null) => None,
                Some(Value::String(id))
                    if !id.is_empty() && id.len() <= 128 && !id.chars().any(char::is_control) =>
                {
                    Some(id.clone())
                }
                _ => return Err(FORMAT.into()),
            };
            if nodes
                .insert(
                    id,
                    Node {
                        parent,
                        order,
                        item,
                    },
                )
                .is_some()
            {
                return Err(FORMAT.into());
            }
        }
    }
    let branch_error = "earlier messages could not be shown (Claude transcript active branch missing or ambiguous)";
    let parents: std::collections::BTreeSet<_> =
        nodes.values().filter_map(|n| n.parent.as_deref()).collect();
    let leaf = if let Some((leaf, marker_order)) = explicit_leaf {
        let node = nodes.get(&leaf).ok_or(branch_error)?;
        // A checkpoint names the current leaf only when written. Later conversation
        // rows invalidate its freshness; do not guess which branch remained active.
        if parents.contains(leaf.as_str())
            || node.order > marker_order
            || nodes
                .values()
                .any(|candidate| candidate.order > marker_order)
        {
            return Err(branch_error.into());
        }
        leaf
    } else {
        let mut candidates = nodes.keys().filter(|id| !parents.contains(id.as_str()));
        let leaf = candidates.next().ok_or(branch_error)?.clone();
        if candidates.next().is_some() {
            return Err(branch_error.into());
        }
        leaf
    };
    let first_order = nodes.values().map(|n| n.order).min().ok_or(branch_error)?;
    let mut selected = Vec::new();
    let mut current = nodes.get(&leaf).ok_or(branch_error)?;
    loop {
        selected.push(&current.item);
        match &current.parent {
            None => break,
            Some(parent) => match nodes.get(parent) {
                Some(ancestor) if ancestor.order < current.order => current = ancestor,
                None if start > 0 && current.order == first_order => {
                    omitted = true;
                    break;
                }
                _ => return Err(branch_error.into()),
            },
        }
    }
    if selected.len() > MAX_ITEMS {
        omitted = true;
    }
    // Walk leaf-first but publish oldest-first, retaining only the most recent bounded chain.
    selected.truncate(MAX_ITEMS);
    selected.reverse();
    Ok(Tail {
        items: selected.into_iter().cloned().collect(),
        omitted,
        bytes_read,
    })
}

#[cfg(test)]
mod path_qualification_tests {
    use super::*;
    #[test]
    fn windows_is_refused_before_any_candidate_is_opened() {
        assert!(
            qualified_platform(true)
                .unwrap_err()
                .contains("could not be shown")
        );
        assert!(qualified_platform(false).is_ok());
    }
    #[cfg(windows)]
    #[test]
    fn windows_native_entry_points_refuse_even_ascii_paths() {
        let env = HashMap::from([("CLAUDE_CONFIG_DIR".into(), r"C:\config".into())]);
        assert!(
            Request::from_launch("safe-id", Path::new(r"C:\work"), &env)
                .unwrap_err()
                .contains("Windows")
        );
        let request = Request {
            path: r"C:\must-not-open.jsonl".into(),
            session: "safe-id".into(),
            cwd: r"C:\work".into(),
        };
        assert!(read(&request, "2.1.329").unwrap_err().contains("Windows"));
    }
}
