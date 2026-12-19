//! Small, best-effort redacted diagnostic presentation; never print argv, environment or RPC records.
use super::native::Native;

fn plain(bytes: &[u8]) -> String {
    let mut out = String::new();
    let mut state = 0;
    for c in String::from_utf8_lossy(bytes).chars() {
        match state {
            0 => match c {
                '\u{1b}' => state = 1,
                '\u{9b}' => state = 2,
                '\u{90}' | '\u{9d}' | '\u{9e}' | '\u{9f}' => state = 3,
                '\n' | '\t' => out.push(c),
                c if !c.is_control() => out.push(c),
                _ => {}
            },
            1 => state = match c { '[' => 2, ']' | 'P' | 'X' | '^' | '_' => 3, _ => 0 },
            2 => if ('@'..='~').contains(&c) { state = 0; },
            3 => match c { '\u{7}' | '\u{9c}' => state = 0, '\u{1b}' => state = 4, _ => {} },
            _ => state = if c == '\\' { 0 } else { 3 },
        }
    }
    out
}
fn private(value: &str) -> bool {
    ["authorization", "bearer ", "api_key", "api-key", "apikey", "api key", "token", "secret", "password", "credential", "cookie", "sk-", "ghp_", "github_pat_", "glpat-", "eyj"]
        .iter().any(|key|value.contains(key)) || value.split("://").skip(1).any(|url|url.split('/').next().is_some_and(|host|host.contains('@')))
}
fn block(value: &str) -> bool {
    ["prompt", "messages", "environment", "env=", "env:"].iter().any(|key|value.contains(key))
}
fn sanitized(bytes: &[u8], secrets: &[String]) -> String {
    let mut text = plain(bytes);
    for secret in secrets { if secret.len() >= 4 { text = text.replace(secret, "[redacted]"); } }
    if block(&text.to_lowercase()) { return "[redacted private diagnostic block]".into(); }
    text.lines().map(|line|if private(&line.to_lowercase()) { "[redacted private diagnostic line]" } else { line }).collect::<Vec<_>>().join("\n")
}
fn secrets() -> Vec<String> {
    let mut values: Vec<_> = std::env::vars().filter(|(key,_)|private(&key.to_lowercase()) || key.to_lowercase().contains("auth") || key.to_lowercase().contains("key"))
        .map(|(_,value)|value).filter(|value|value.len()>=4).collect();
    values.sort_by_key(|value|std::cmp::Reverse(value.len()));
    values
}
pub fn error(message: &str) { eprintln!("{}", bounded(&sanitized(message.as_bytes(), &secrets())).0); }
fn bounded(text: &str) -> (String, bool) {
    let lines: Vec<_> = text.lines().collect();
    let mut text = lines[lines.len().saturating_sub(5)..].join("\n");
    let truncated = lines.len() > 5 || text.len() > 2048;
    if text.len()>2048 {
        let mut start=text.len()-2048;
        while !text.is_char_boundary(start) { start+=1; }
        text=text[start..].into();
    }
    (text,truncated)
}
pub fn native_tail(native: &Native) {
    let (bytes,total)=native.stderr_tail();
    let cut=total>bytes.len() as u64;
    // A capped first line may begin halfway through a credential or private label.
    let bytes=if cut { bytes.iter().position(|byte|*byte==b'\n').map(|at|&bytes[at+1..]).unwrap_or(&[]) } else { &bytes };
    let (tail,trimmed)=bounded(&sanitized(bytes,&secrets()));
    // Shared stderr capture is bounded, but does not promise a post-wait complete drain.
    eprintln!("Native stderr tail (last <=5 lines, <=2048 bytes; truncated={}; drain=incomplete):",cut || trimmed);
    if tail.is_empty() { eprintln!("[native stderr unavailable or empty]"); } else { eprintln!("{tail}"); }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn redacts_after_terminal_sanitization_and_keeps_bounds() {
        let text=sanitized(b"\x1b[31mfailure\x1b[0m\nAuthorization: Bearer actual-credential\n\x1b]52;c;clipboard\x07ok\nvalue known-private", &["known-private".into()]);
        assert!(text.contains("failure"));assert!(text.contains("ok"));
        for secret in ["actual-credential", "known-private", "clipboard", "\x1b"] { assert!(!text.contains(secret),"{text}"); }
        let (text,cut)=bounded(&"x".repeat(10000));assert!(cut);assert!(text.len()<=2048);
        let (text,cut)=bounded("1\n2\n3\n4\n5\n6\n7");assert!(cut);assert_eq!(text.lines().count(),5);
    }
    #[test]
    fn labelled_prompt_or_environment_suppresses_continuations() {
        for bytes in [b"prompt: private\ncontinuation".as_slice(), b"environment:\nNAME=value".as_slice()] {
            assert_eq!(sanitized(bytes,&[]),"[redacted private diagnostic block]");
        }
    }
}
