//! Constant-space JSON envelope recognizer for an already over-cap record.
//! Input is structurally tokenized, never materialized as a JSON value.
//! No content is decoded or retained: only a top-level numeric id and presence
//! of a top-level method survive. Any ambiguity makes recovery ineligible.

#[derive(Clone, Copy)]
enum Frame { ObjectFirst, ObjectKey, ObjectColon, ObjectValue, ObjectComma, ArrayFirst, ArrayValue, ArrayComma }
#[derive(Default)]
enum Token { #[default] Base, String(Text), Number(Number), Literal(&'static [u8], usize) }
#[derive(Clone, Copy, Default)]
enum Escape { #[default] None, Slash, Unicode(u8, u16, bool), LowSlash, LowU }
struct Text {
    key: bool,
    name: [u8; 6],
    len: usize,
    escape: Escape,
    utf_left: u8,
    utf_value: u32,
    utf_min: u32,
}
impl Text {
    fn new(key: bool) -> Self {
        Self { key, name: [0; 6], len: 0, escape: Escape::None, utf_left: 0, utf_value: 0, utf_min: 0 }
    }
    fn scalar(&mut self, value: u32) {
        if self.key {
            if self.len < self.name.len() && value <= 127 { self.name[self.len] = value as u8; }
            else { self.len = self.name.len(); }
            self.len = self.len.saturating_add(1).min(self.name.len() + 1);
        }
    }
    fn name_is(&self, name: &[u8]) -> bool { self.len == name.len() && self.name[..self.len] == *name }
    fn byte(&mut self, b: u8) -> Result<bool, ()> {
        match self.escape {
            Escape::Slash => {
                self.escape = Escape::None;
                let value = match b {
                    b'"' | b'\\' | b'/' => u32::from(b),
                    b'b' => 8, b'f' => 12, b'n' => 10, b'r' => 13, b't' => 9,
                    b'u' => { self.escape = Escape::Unicode(0, 0, false); return Ok(false); }
                    _ => return Err(()),
                };
                self.scalar(value);
            }
            Escape::Unicode(n, value, low) => {
                let digit = match b { b'0'..=b'9' => b - b'0', b'a'..=b'f' => b - b'a' + 10, b'A'..=b'F' => b - b'A' + 10, _ => return Err(()) };
                let value = (value << 4) | u16::from(digit);
                if n < 3 { self.escape = Escape::Unicode(n + 1, value, low); }
                else if low {
                    if !(0xdc00..=0xdfff).contains(&value) { return Err(()); }
                    self.scalar(0x10000); // a surrogate pair cannot be an ASCII envelope key
                    self.escape = Escape::None;
                } else if (0xd800..=0xdbff).contains(&value) { self.escape = Escape::LowSlash; }
                else {
                    if (0xdc00..=0xdfff).contains(&value) { return Err(()); }
                    self.scalar(u32::from(value)); self.escape = Escape::None;
                }
            }
            Escape::LowSlash => { if b != b'\\' { return Err(()); } self.escape = Escape::LowU; }
            Escape::LowU => { if b != b'u' { return Err(()); } self.escape = Escape::Unicode(0, 0, true); }
            Escape::None => {
                if self.utf_left != 0 {
                    if !(0x80..=0xbf).contains(&b) { return Err(()); }
                    self.utf_value = (self.utf_value << 6) | u32::from(b & 63);
                    self.utf_left -= 1;
                    if self.utf_left == 0 {
                        if self.utf_value < self.utf_min || self.utf_value > 0x10ffff || (0xd800..=0xdfff).contains(&self.utf_value) { return Err(()); }
                        self.scalar(self.utf_value);
                    }
                } else {
                    match b {
                        b'"' => return Ok(true),
                        b'\\' => self.escape = Escape::Slash,
                        0..=31 => return Err(()),
                        32..=127 => self.scalar(u32::from(b)),
                        0xc2..=0xdf => { self.utf_left = 1; self.utf_value = u32::from(b & 31); self.utf_min = 0x80; }
                        0xe0..=0xef => { self.utf_left = 2; self.utf_value = u32::from(b & 15); self.utf_min = 0x800; }
                        0xf0..=0xf4 => { self.utf_left = 3; self.utf_value = u32::from(b & 7); self.utf_min = 0x10000; }
                        _ => return Err(()),
                    }
                }
            }
        }
        Ok(false)
    }
}
#[derive(Clone, Copy)]
enum NumberState { Minus, Zero, Integer, Dot, Fraction, Exponent, Sign, ExponentDigits }
struct Number { state: NumberState, capture: bool, value: Option<u64> }
impl Number {
    fn new(b: u8, capture: bool) -> Self {
        Self { state: if b == b'-' { NumberState::Minus } else if b == b'0' { NumberState::Zero } else { NumberState::Integer },
            capture, value: if b.is_ascii_digit() { Some(u64::from(b - b'0')) } else { None } }
    }
    // true: consumed; false: token ended, process this delimiter again.
    fn byte(&mut self, b: u8) -> Result<bool, ()> {
        use NumberState::*;
        let digit = b.is_ascii_digit();
        self.state = match (self.state, b) {
            (Minus, b'0') => Zero,
            (Minus, b'1'..=b'9') => Integer,
            (Integer, b'0'..=b'9') => Integer,
            (Zero | Integer, b'.') => { self.value = None; Dot }
            (Zero | Integer | Fraction, b'e' | b'E') => { self.value = None; Exponent }
            (Dot | Fraction, b'0'..=b'9') => Fraction,
            (Exponent, b'+' | b'-') => Sign,
            (Exponent | Sign | ExponentDigits, b'0'..=b'9') => ExponentDigits,
            (Zero | Integer | Fraction | ExponentDigits, b' ' | b'\t' | b'\r' | b'\n' | b',' | b']' | b'}') => return Ok(false),
            _ => return Err(()),
        };
        if digit { self.value = self.value.and_then(|v| v.checked_mul(10)?.checked_add(u64::from(b - b'0'))); }
        Ok(true)
    }
}

pub(super) struct Envelope {
    stack: [Frame; crate::limits::MESSAGE_DEPTH],
    depth: usize,
    started: bool,
    done: bool,
    valid: bool,
    token: Token,
    key_is_id: bool,
    id_seen: bool,
    id: Option<u64>,
    method: bool,
}
impl Envelope {
    pub(super) fn new() -> Self {
        Self { stack: [Frame::ObjectFirst; crate::limits::MESSAGE_DEPTH], depth: 0, started: false, done: false,
            valid: true, token: Token::Base, key_is_id: false, id_seen: false, id: None, method: false }
    }
    pub(super) fn feed(&mut self, bytes: &[u8]) -> bool {
        for &b in bytes {
            if !self.valid || !self.byte(b) { self.valid = false; return false; }
        }
        true
    }
    pub(super) fn response_id(&self) -> Option<u64> {
        (self.valid && self.done && self.depth == 0 && matches!(self.token, Token::Base) && !self.method).then_some(self.id).flatten()
    }
    fn byte(&mut self, b: u8) -> bool {
        match std::mem::take(&mut self.token) {
            Token::Base => self.base(b),
            Token::String(mut text) => match text.byte(b) {
                Ok(true) => {
                    if text.key {
                        if self.depth == 1 {
                            self.key_is_id = text.name_is(b"id");
                            if self.key_is_id { if self.id_seen { return false; } self.id_seen = true; }
                            if text.name_is(b"method") { self.method = true; }
                        }
                        self.stack[self.depth - 1] = Frame::ObjectColon;
                    }
                    true
                }
                Ok(false) => { self.token = Token::String(text); true }
                Err(()) => false,
            },
            Token::Number(mut number) => match number.byte(b) {
                Ok(true) => { self.token = Token::Number(number); true }
                Ok(false) => { if number.capture { self.id = number.value; } self.base(b) }
                Err(()) => false,
            },
            Token::Literal(expected, at) => {
                if expected[at] != b { return false; }
                if at + 1 != expected.len() { self.token = Token::Literal(expected, at + 1); }
                true
            }
        }
    }
    fn push(&mut self, frame: Frame) -> bool {
        if self.depth == self.stack.len() { return false; }
        self.stack[self.depth] = frame; self.depth += 1; true
    }
    fn value(&mut self, b: u8) -> bool {
        let capture = self.depth == 1 && self.key_is_id;
        self.key_is_id = false;
        if self.depth == 0 {
            if self.started || b != b'{' { return false; }
            self.started = true;
        } else {
            self.stack[self.depth - 1] = match self.stack[self.depth - 1] {
                Frame::ObjectValue => Frame::ObjectComma,
                Frame::ArrayFirst | Frame::ArrayValue => Frame::ArrayComma,
                _ => return false,
            };
        }
        match b {
            b'{' => self.push(Frame::ObjectFirst), b'[' => self.push(Frame::ArrayFirst),
            b'"' => { self.token = Token::String(Text::new(false)); true }
            b'-' | b'0'..=b'9' => { self.token = Token::Number(Number::new(b, capture)); true }
            b't' => { self.token = Token::Literal(b"true", 1); true }
            b'f' => { self.token = Token::Literal(b"false", 1); true }
            b'n' => { self.token = Token::Literal(b"null", 1); true }
            _ => false,
        }
    }
    fn base(&mut self, b: u8) -> bool {
        if matches!(b, b' ' | b'\r' | b'\n' | b'\t') { return true; }
        if self.done { return false; }
        if self.depth == 0 { return self.value(b); }
        use Frame::*;
        match (self.stack[self.depth - 1], b) {
            (ObjectFirst | ObjectKey, b'"') => { self.token = Token::String(Text::new(true)); true }
            (ObjectFirst | ObjectComma, b'}') | (ArrayFirst | ArrayComma, b']') => {
                self.depth -= 1; self.done = self.depth == 0; true
            }
            (ObjectColon, b':') => { self.stack[self.depth - 1] = ObjectValue; true }
            (ObjectComma, b',') => { self.stack[self.depth - 1] = ObjectKey; true }
            (ArrayComma, b',') => { self.stack[self.depth - 1] = ArrayValue; true }
            (ObjectValue | ArrayFirst | ArrayValue, _) => self.value(b),
            _ => false,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn scan(bytes: &[u8], width: usize) -> Option<u64> {
        let mut envelope = Envelope::new();
        for chunk in bytes.chunks(width) { envelope.feed(chunk); }
        envelope.response_id()
    }
    #[test]
    fn any_order_and_chunk_boundaries_preserve_only_top_level_identity() {
        let samples = [
            r#"{"id":42,"result":{"id":999,"method":"nested"}}"#,
            r#"{"result":[null,true,false,-2,0,1.25e-3,{"text":"fake \\\"id\\\":999 and \\\"method\\\""}],"id":42}"#,
            r#"{"result":"escaped \\ \/ \b \f \n \r \t \" and \uD83D\uDE00", "\u0069\u0064":42}"#,
            r#"{"result":"é東京", "id":42}"#,
        ];
        assert!(std::mem::size_of::<Envelope>() < 1024);
        for sample in samples {
            assert!(serde_json::from_str::<serde_json::Value>(sample).is_ok(), "fixture {sample}");
            for width in 1..=17 { assert_eq!(scan(sample.as_bytes(), width), Some(42), "{sample} / chunk{width}"); }
        }
    }
    #[test]
    fn ambiguous_invalid_and_unsolicited_envelopes_are_not_recoverable() {
        for sample in [
            r#"{"result":{"id":42}}"#, r#"{"id":"42","result":0}"#,
            r#"{"id":42,"id":42,"result":0}"#, r#"{"id":42,"method":null,"result":0}"#,
            r#"{"id":42,"\u006dethod":"event","params":0}"#,
            r#"{"id":42,"result":[1,]}"#, r#"{"id":42,}"#,
            r#"{"id":42,"result":01}"#, r#"{"id":42,"result":1.}"#,
            r#"{"id":42,"result":truex}"#, r#"{"id":42,"result":"\q"}"#,
            r#"{"id":42,"result":"\uD800"}"#, r#"{"id":42,"result":"\uDC00"}"#,
            r#"{"id":42,"result":{]}"#, r#"{"id":42} {}"#,
            r#"{"id":42e0,"result":0}"#, r#"{"id":-42,"result":0}"#,
            r#"{"id":18446744073709551616,"result":0}"#,
        ] {
            for width in 1..=7 { assert_eq!(scan(sample.as_bytes(), width), None, "{sample}"); }
        }
        assert_eq!(scan(b"{\"id\":42,\"result\":\"\xff\"}", 1), None);
        let deep = format!("{{\"id\":42,\"result\":{}0{}}}", "[".repeat(crate::limits::MESSAGE_DEPTH), "]".repeat(crate::limits::MESSAGE_DEPTH));
        assert_eq!(scan(deep.as_bytes(), 1), None);
    }
}
