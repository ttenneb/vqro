//! Native stderr is untrusted free text, not a safe diagnostic schema.
//! Retain it only in the existing owned in-memory bound; export no arbitrary text.
use super::native::Native;

fn line_count(bytes: &[u8]) -> usize {
    bytes.iter().filter(|byte|**byte==b'\n').count() + usize::from(!bytes.is_empty() && bytes.last()!=Some(&b'\n'))
}
fn sanitized(bytes: &[u8], _secrets: &[String]) -> String {
    // No native format currently proves that an unlabelled line is outside a private
    // block. Even a complete retained buffer may contain profile-owned credentials.
    // In a capped buffer the missing prefix may contain the private block's label.
    format!("({} lines withheld: could not verify they are free of private data)",line_count(bytes))
}
fn presentation(bytes: &[u8], total: u64) -> String {
    format!("Native stderr tail (last <=5 lines; truncated={}; drain=incomplete):\n{}",
        total>bytes.len() as u64 || line_count(bytes)>5,sanitized(bytes,&[]))
}
pub fn error() {
    // Error chains can also contain native/profile data. Only fixed classifications
    // and phases are exported; never print argv, environment, RPC or unknown prose.
    eprintln!("Pi bridge failed; private error details withheld");
}
pub fn native_tail(native: &Native) {
    let (bytes,total)=native.stderr_tail();
    eprintln!("{}",presentation(&bytes,total));
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn strict_multiline_credentials_and_omitted_labels_never_export_continuations() {
        for bytes in [b"credential:\nprofile-owned-value\nindented continuation".as_slice(),
                      b"profile-owned-value\ncontinuation after omitted block label".as_slice(),
                      b"unlabelled sensitive text".as_slice()] {
            let text=sanitized(bytes,&[]);
            assert!(!text.contains("profile-owned-value"),"{text}");
            assert!(!text.contains("continuation"),"{text}");
            assert!(!text.contains("unlabelled sensitive text"),"{text}");
            assert!(text.contains("lines withheld: could not verify they are free of private data"),"{text}");
        }
    }
    #[test]
    fn truncated_start_and_arbitrary_terminal_sequences_are_withheld() {
        let bytes=b"profile-owned-value\n\x1b]52;c;clipboard\x07\n\x1b[31mcontinuation\x1b[0m";
        let text=presentation(bytes,100000);
        assert!(text.contains("truncated=true"));assert!(text.contains("drain=incomplete"));
        for private in ["profile-owned-value","clipboard","continuation","\x1b"] { assert!(!text.contains(private)); }
        assert!(text.len()<256);assert!(text.lines().count()<=5);
    }
    #[test]
    fn count_is_of_retained_lines_not_an_invented_complete_history() {
        assert_eq!(sanitized(b"a\nb\n",&[]),"(2 lines withheld: could not verify they are free of private data)");
        assert_eq!(line_count(b"a\nb"),2);assert_eq!(line_count(b""),0);
    }
}
