//! Recovery placeholders must not advertise an empty workspace or suggest layout resets.
use super::*;

fn paint(app: &mut App, width: u16) -> Buffer {
    let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(width, 24)).unwrap();
    terminal.draw(|frame| app.draw(frame)).unwrap();
    terminal.backend().buffer().clone()
}

fn lines(buffer: &Buffer) -> Vec<String> {
    buffer.content.chunks(usize::from(buffer.area.width))
        .map(|row| row.iter().map(|cell| cell.symbol()).collect()).collect()
}

fn assert_menu_reachable(app: &mut App, key: char) {
    app.on_event(Event::Key(KeyEvent::new(KeyCode::Char(key), KeyModifiers::CONTROL)));
    assert!(matches!(app.overlay, Some(Overlay::Prefix { .. })), "prefix must open recovery");
    app.on_event(Event::Key(KeyEvent::new(KeyCode::Esc, KeyModifiers::NONE)));
    assert!(app.overlay.is_none());
    let badge = app.hit.badge;
    assert!(badge.width > 0);
    app.on_event(Event::Mouse(MouseEvent { kind: MouseEventKind::Down(MouseButton::Left),
        column: badge.x, row: badge.y, modifiers: KeyModifiers::NONE }));
    assert!(matches!(app.overlay, Some(Overlay::Prefix { .. })), "vqro badge must open recovery");
}

fn assert_recovery_workspace(width: u16) {
    for retry in [false, true] {
        let (mut app, _) = tests::app();
        let mut snapshot = recovery_snapshot(&json!({"epoch":"busy","seq":1}), "snapshot unavailable");
        snapshot["retry_snapshot"] = json!(retry);
        app.load(&snapshot);
        assert!(app.recovery_only);
        assert_eq!(app.retry_snapshot.is_some(), retry);
        let buffer = paint(&mut app, width);
        let rows = lines(&buffer);
        let text = rows.join("\n");
        let headline = "Workspace not loaded (core busy)";
        assert!(text.contains(headline), "width={width}, retry={retry}: {text}");
        assert_eq!(text.matches(headline).count(), 1);
        assert!(!text.contains("No layout yet"));
        assert!(!text.contains("n  open a shell"));
        assert!(!text.contains("R  one tab"));
        let menu = format!("Click vqro or press {} for the menu", app.key_labels(&app.prefix()));
        let headline_y = rows.iter().position(|row| row.contains(headline)).unwrap();
        let menu_y = rows.iter().position(|row| row.contains(&menu)).unwrap();
        assert_eq!(menu_y, headline_y + 1, "exactly one adjacent menu line");
        let menu_x = rows[menu_y].find(&menu).unwrap();
        assert_eq!(buffer.content[menu_y * usize::from(width) + menu_x].fg,
            Palette::default().style(Some("dim")).fg.unwrap(), "menu line uses semantic dim role");
        assert_menu_reachable(&mut app, 'g');
    }
}

#[tokio::test]
async fn recovery_workspace_busy_at_80() {
    assert_recovery_workspace(80);
}

#[tokio::test]
async fn recovery_workspace_busy_at_40() {
    assert_recovery_workspace(40);
}

#[tokio::test]
async fn recovery_workspace_real_empty_keeps_existing_hints_at_80_and_40() {
    for width in [80, 40] {
        let (mut app, _) = tests::app();
        app.load(&json!({"epoch":"loaded","seq":1,"entries":{},"resources":[],"live":{},"commands":[]}));
        assert!(!app.recovery_only);
        assert!(app.retry_snapshot.is_none());
        let text = lines(&paint(&mut app, width)).join("\n");
        assert!(text.contains("No layout yet."));
        assert!(text.contains("n  open a shell"));
        assert!(text.contains("R  one tab per terminal"));
        assert!(!text.contains("Workspace not loaded"));
        assert_menu_reachable(&mut app, 'g');
    }
}

#[tokio::test]
async fn recovery_workspace_uses_configured_prefix_at_80_and_40() {
    for width in [80, 40] {
        let (mut app, _) = tests::app();
        app.load(&recovery_snapshot(&json!({"epoch":"busy","seq":1}), "snapshot busy"));
        app.ws.entries.insert("doc/settings/tui".into(), json!({"prefix":"C-y"}));
        let text = lines(&paint(&mut app, width)).join("\n");
        assert!(text.contains("Click vqro or press Ctrl-y for the menu"));
        assert_menu_reachable(&mut app, 'y');
    }
}
