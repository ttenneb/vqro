//! Real Unix terminal bytes through crossterm, canonical names and the shared editor.
use super::keys;
use crate::ui_model::composer::Editor;
use crossterm::event::{Event, KeyCode, KeyModifiers};
use std::{io::{Read, Write}, os::{fd::{AsRawFd, FromRawFd}, unix::process::CommandExt}, process::{Child, Command, Stdio}, time::{Duration, Instant}};

struct OwnedChild(Child);
impl Drop for OwnedChild {
    fn drop(&mut self) {
        if matches!(self.0.try_wait(), Ok(None)) { let _ = self.0.kill(); }
        let _ = self.0.wait();
    }
}

#[test]
fn decode_child() {
    if std::env::var_os("VQRO_WORD_KEY_PROBE").is_none() { return; }
    crossterm::terminal::enable_raw_mode().unwrap();
    println!("READY_WORD");
    std::io::stdout().flush().unwrap();
    assert!(crossterm::event::poll(Duration::from_secs(3)).unwrap());
    let Event::Key(key) = crossterm::event::read().unwrap() else { panic!("expected key") };
    let name = keys::name(&key).unwrap();
    let mut editor = Editor::new("alpha beta", None, None);
    if std::env::var_os("VQRO_WORD_KEY_FORWARD").is_some() { editor.cursor = 0; }
    let outcome = editor.key(&name);
    crossterm::terminal::disable_raw_mode().unwrap();
    println!("WORD_KEY:{}", serde_json::json!({"code":format!("{:?}",key.code),"modifiers":key.modifiers.bits(),
        "name":name,"outcome":outcome.name(),"text":editor.string()}));
}

fn decode(bytes: &[u8], forward: bool) -> serde_json::Value {
    let (mut master, mut slave) = (-1, -1);
    assert_eq!(unsafe { libc::openpty(&mut master, &mut slave, std::ptr::null_mut(), std::ptr::null(), std::ptr::null()) }, 0);
    for fd in [master, slave] { assert_ne!(unsafe { libc::fcntl(fd, libc::F_SETFD, libc::FD_CLOEXEC) }, -1); }
    let mut master = unsafe { std::fs::File::from_raw_fd(master) };
    let slave = unsafe { std::fs::File::from_raw_fd(slave) };
    let scratch = tempfile::tempdir().unwrap();
    let mut command = Command::new(std::env::current_exe().unwrap());
    command.args(["--exact", "tui::word_delete_tests::decode_child", "--nocapture", "--test-threads=1"])
        .env_clear().env("VQRO_WORD_KEY_PROBE", "1").current_dir(scratch.path())
        .stdin(Stdio::from(slave)).stdout(Stdio::piped()).stderr(Stdio::piped());
    if forward { command.env("VQRO_WORD_KEY_FORWARD", "1"); }
    unsafe { command.pre_exec(|| {
        if libc::setsid() < 0 || libc::ioctl(0, libc::TIOCSCTTY, 0) < 0 { return Err(std::io::Error::last_os_error()); }
        Ok(())
    }); }
    let mut child = OwnedChild(command.spawn().unwrap());
    let mut output = child.0.stdout.take().unwrap();
    let fd = output.as_raw_fd();
    assert_ne!(unsafe { libc::fcntl(fd, libc::F_SETFL, libc::O_NONBLOCK) }, -1);
    let mut raw = Vec::new();
    let mut sent = false;
    let deadline = Instant::now() + Duration::from_secs(6);
    loop {
        let mut buf = [0; 4096];
        match output.read(&mut buf) {
            Ok(n) => raw.extend_from_slice(&buf[..n]),
            Err(error) if error.kind() == std::io::ErrorKind::WouldBlock => {},
            Err(error) => panic!("read child: {error}"),
        }
        if !sent && raw.windows(b"READY_WORD".len()).any(|part| part == b"READY_WORD") {
            master.write_all(bytes).unwrap();
            sent = true;
        }
        if let Some(status) = child.0.try_wait().unwrap() {
            output.read_to_end(&mut raw).unwrap();
            assert!(status.success(), "decoder failed: {}", String::from_utf8_lossy(&raw));
            break;
        }
        assert!(Instant::now() < deadline, "bounded decoder timeout: {}", String::from_utf8_lossy(&raw));
        std::thread::sleep(Duration::from_millis(2));
    }
    let text = String::from_utf8(raw).unwrap();
    let payload = text.split("WORD_KEY:").nth(1).expect("native decoder result").lines().next().unwrap();
    serde_json::from_str(payload).unwrap()
}

#[test]
fn terminal_word_delete_encodings_reach_the_editor() {
    let (none, alt, ctrl) = (KeyModifiers::NONE, KeyModifiers::ALT, KeyModifiers::CONTROL);
    let cases: &[(&[u8], KeyCode, KeyModifiers, &str, bool, &str)] = &[
        (b"\x7f", KeyCode::Backspace, none, "Backspace", false, "alpha bet"),
        (b"\x1b\x7f", KeyCode::Backspace, alt, "M-Backspace", false, "alpha "),
        (b"\x1b\x08", KeyCode::Char('h'), ctrl | alt, "C-M-h", false, "alpha "),
        (b"\x08", KeyCode::Char('h'), ctrl, "C-h", false, "alpha "),
        (b"\x1b[127;5u", KeyCode::Backspace, ctrl, "C-Backspace", false, "alpha "),
        (b"\x1b[8;5u", KeyCode::Char('\x08'), ctrl, "C-Backspace", false, "alpha "),
        (b"\x1b[127;3u", KeyCode::Backspace, alt, "M-Backspace", false, "alpha "),
        (b"\x1b[8;3u", KeyCode::Char('\x08'), alt, "M-Backspace", false, "alpha "),
        (b"\x1b[127;7u", KeyCode::Backspace, ctrl | alt, "C-M-Backspace", false, "alpha "),
        (b"\x1b[8;4u", KeyCode::Char('\x08'), alt | KeyModifiers::SHIFT, "M-S-Backspace", false, "alpha "),
        (b"\x1b[127;4u", KeyCode::Backspace, alt | KeyModifiers::SHIFT, "M-S-Backspace", false, "alpha "),
        (b"\x1b[127;3:2u", KeyCode::Backspace, alt, "M-Backspace", false, "alpha "),
        (b"\x17", KeyCode::Char('w'), ctrl, "C-w", false, "alpha "),
        (b"\x1b[3;5~", KeyCode::Delete, ctrl, "C-Delete", true, " beta"),
        (b"\x1bd", KeyCode::Char('d'), alt, "M-d", true, " beta"),
    ];
    let mut observed = Vec::new();
    for (bytes, code, modifiers, name, forward, text) in cases {
        let row = decode(bytes, *forward);
        println!("bytes={bytes:?} actual={row}");
        observed.push((row, code, modifiers, name, text));
    }
    for (row, code, modifiers, name, text) in observed {
        assert_eq!(row["code"], format!("{code:?}"));
        assert_eq!(row["modifiers"], modifiers.bits());
        assert_eq!(row["name"], *name);
        assert_eq!(row["outcome"], "edit");
        assert_eq!(row["text"], *text);
    }
}

#[tokio::test]
async fn word_delete_reaches_every_append_only_and_prompt_input() {
    use super::{Item, Overlay};
    use crossterm::event::KeyEvent;
    use serde_json::json;
    let alt = KeyModifiers::ALT;
    let ctrl = KeyModifiers::CONTROL;
    let cases = [
        (KeyEvent::new(KeyCode::Backspace, alt), "alpha "),
        (KeyEvent::new(KeyCode::Backspace, ctrl), "alpha "),
        (KeyEvent::new(KeyCode::Char('h'), ctrl | alt), "alpha "),
        (KeyEvent::new(KeyCode::Char('h'), ctrl), "alpha "),
        (KeyEvent::new(KeyCode::Char('\x08'), ctrl), "alpha "),
        (KeyEvent::new(KeyCode::Char('w'), ctrl), "alpha "),
        (KeyEvent::new(KeyCode::Backspace, KeyModifiers::NONE), "alpha bet"),
        (KeyEvent::new(KeyCode::Char('d'), alt), "alpha beta"),
        (KeyEvent::new(KeyCode::Delete, ctrl), "alpha beta"),
    ];
    for (key, expected) in cases {
        for kind in ["filter", "search", "palette", "prompt", "multiline", "menu", "picker"] {
            let (mut app, _) = super::tests::app();
            let resources: Vec<_> = (0..12).map(|n| json!({"id":format!("r{n}"),"kind":"terminal","name":format!("alpha beta {n}")})).collect();
            app.load(&json!({"epoch":"e","seq":1,"entries":{"view/p":{"value":{"kind":"panel","items":[{"text":"alpha beta"}]}}},"resources":resources}));
            app.leaves = vec!["p".into()];
            let state = app.pstate.entry("p".into()).or_default();
            match kind {
                "filter" => { state.filter = "alpha beta".into(); app.filtering = Some("p".into()); }
                "search" => { state.search = "alpha beta".into(); state.searching = true; app.filtering = Some("p".into()); }
                "palette" => app.overlay = Some(Overlay::Palette { query:"alpha beta".into(), sel:3 }),
                "prompt" | "multiline" => app.overlay = Some(Overlay::Input { prompt:"Name".into(), text:"alpha beta".into(),
                    item:Item::from_entry(&json!({"command":"example.name"})), ctx:json!({}),
                    multi:(kind == "multiline").then(|| Editor::new("alpha beta", None, None)) }),
                "menu" => app.overlay = Some(Overlay::Menu { items:(0..12).map(|_| Item::from_entry(&json!({"label":"alpha beta","command":"example.name"}))).collect(),
                    ctx:json!({}), sel:3, at:Default::default(), query:"alpha beta".into(), mouse:false, title:None, description:None }),
                "picker" => app.overlay = Some(Overlay::Pick { sel:3, item:Item::from_entry(&json!({"pick":"resource"})), ctx:json!({}), query:"alpha beta".into() }),
                _ => unreachable!(),
            }
            app.on_key(key);
            let actual = match kind {
                "filter" => app.pstate["p"].filter.clone(),
                "search" => app.pstate["p"].search.clone(),
                "palette" => match &app.overlay { Some(Overlay::Palette { query, .. }) => query.clone(), _ => panic!("palette closed") },
                "prompt" | "multiline" => match &app.overlay { Some(Overlay::Input { text, multi, .. }) => multi.as_ref().map(Editor::string).unwrap_or_else(|| text.clone()), _ => panic!("prompt closed") },
                _ => app.pick_query().unwrap().clone(),
            };
            assert_eq!(actual, expected, "{kind} {key:?}");
        }
    }
}

#[tokio::test]
async fn word_delete_reaches_terminal_copy_search() {
    use super::{Emulator, ScrollMode, Term};
    use crossterm::event::KeyEvent;
    for key in [KeyEvent::new(KeyCode::Backspace, KeyModifiers::ALT),
        KeyEvent::new(KeyCode::Char('w'), KeyModifiers::CONTROL), KeyEvent::new(KeyCode::Char('\x08'), KeyModifiers::CONTROL)] {
        let (mut app, _) = super::tests::app();
        let mut emu = Emulator::new(20, 3, 100);
        emu.process(b"alpha beta\r\nalpha gamma");
        app.terms.insert("v".into(), Term { resource:"r1".into(), stream:None, emu, size:(20,3), attaching:false,
            attachment:0, closed:None, retry_at:None, modes:Default::default() });
        app.leaves = vec!["v".into()];
        app.scroll_mode = Some(ScrollMode { view:"v".into(), query:"alpha beta".into(), typing:true, hits:Vec::new(), at:0 });
        app.on_key(key);
        assert_eq!(app.scroll_mode.as_ref().unwrap().query, "alpha ");
        assert_eq!(app.scroll_mode.as_ref().unwrap().hits.len(), 2);
    }
}

#[tokio::test]
async fn configured_word_key_prefix_keeps_recovery_precedence() {
    use super::Overlay;
    use crossterm::event::KeyEvent;
    use serde_json::json;
    for (prefix, key) in [("C-w", KeyEvent::new(KeyCode::Char('w'), KeyModifiers::CONTROL)),
        ("M-Backspace", KeyEvent::new(KeyCode::Backspace, KeyModifiers::ALT))] {
        for palette in [false, true] {
            let (mut app, _) = super::tests::app();
            app.ws.entries.insert("doc/settings/tui".into(), json!({"prefix":prefix}));
            if palette { app.overlay = Some(Overlay::Palette { query:"alpha beta".into(), sel:0 }); }
            else { app.filtering = Some("p".into()); app.pstate.entry("p".into()).or_default().filter = "alpha beta".into(); }
            app.on_key(key);
            assert!(matches!(app.overlay, Some(Overlay::Prefix { .. })), "{prefix}: recovery wins");
            if !palette { assert_eq!(app.pstate["p"].filter, "alpha beta"); }
        }
    }
}
