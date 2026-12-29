//! Optional, client-local hint disclosure. Labels/choices never become actions here.
//! Kept independent of menu ownership so a future row can use the same chip/state.
use super::{icons, theme::Palette};
use crossterm::event::{KeyCode, KeyEvent, KeyModifiers};
use ratatui::text::{Line, Span};
use serde_json::Value;

#[derive(Default)]
pub(super) struct State {
    pub shown: bool,
    pub focused: bool,
}

impl State {
    pub fn toggle(&mut self) {
        self.shown = !self.shown;
    }

    /// The caller only delegates keys while this surface actually has hints.
    pub fn key(&mut self, key: &KeyEvent, filtering: bool) -> bool {
        let plain = !key
            .modifiers
            .intersects(KeyModifiers::CONTROL | KeyModifiers::ALT);
        match key.code {
            KeyCode::F(1) if plain => {
                self.toggle();
                true
            }
            KeyCode::Char('?') if plain && !filtering => {
                self.toggle();
                true
            }
            KeyCode::Tab | KeyCode::BackTab if plain => {
                self.focused = !self.focused;
                true
            }
            KeyCode::Enter if self.focused => {
                self.toggle();
                true
            }
            KeyCode::Up | KeyCode::Down if self.focused => {
                self.focused = false;
                true
            }
            _ => {
                self.focused = false;
                false
            }
        }
    }
}

/// A hint is one plain line, even when a producer accidentally sends a paragraph.
pub(super) fn text(value: &Value) -> Option<String> {
    crate::ui_model::panel_hint::text(value)
}

pub(super) fn wanted(label: &str, hint: Option<&str>, narrow: bool) -> u16 {
    let Some(hint) = hint else {
        return icons::width(label);
    };
    if narrow {
        icons::width(label).max(icons::width(hint).saturating_add(3))
    } else {
        icons::width(label)
            .saturating_add(2)
            .saturating_add(icons::width(hint))
    }
}

/// First line is the choice; any following hint line is display-only, not a row.
pub(super) fn lines(
    label: &str,
    hint: Option<&str>,
    width: u16,
    narrow: bool,
    pal: &Palette,
) -> Vec<Line<'static>> {
    let label = icons::truncate(label, width as usize);
    let Some(hint) = hint else {
        return vec![Line::from(label)];
    };
    if !narrow
        && icons::width(&label)
            .saturating_add(2)
            .saturating_add(icons::width(hint))
            <= width
    {
        vec![Line::from(vec![
            Span::raw(label),
            Span::styled(format!("  {hint}"), pal.style(Some("dim"))),
        ])]
    } else {
        let indent = width.min(3) as usize;
        let hint = icons::truncate(hint, width.saturating_sub(indent as u16) as usize);
        vec![
            Line::from(label),
            Line::from(Span::styled(
                format!("{}{hint}", " ".repeat(indent)),
                pal.style(Some("dim")),
            )),
        ]
    }
}

/// Pick-one options always show the focused hint inline. Returned cells are help,
/// not part of the option's activation target; other options expose one ? cell.
pub(super) fn option_line(label: &str, hint: Option<&str>, focused: bool, width: u16, pal: &Palette) -> (Line<'static>, Option<(u16, u16)>) {
    let Some(hint) = hint.filter(|_| width >= 4) else { return (Line::from(icons::truncate(label, width as usize)), None) };
    if !focused {
        let label = icons::truncate(label, width.saturating_sub(2) as usize);
        let padding = width.saturating_sub(icons::width(&label)).saturating_sub(1);
        return (Line::from(vec![Span::raw(format!("{label}{}", " ".repeat(padding as usize))), Span::styled("?", pal.style(Some("warn")))]), Some((width - 1, 1)));
    }
    let label = icons::truncate(label, width.saturating_sub(4) as usize);
    let at = icons::width(&label).saturating_add(2).min(width);
    let hint = icons::truncate(hint, width.saturating_sub(at) as usize);
    let cells = icons::width(&hint);
    (Line::from(vec![Span::raw(format!("{label}  ")), Span::styled(hint, pal.style(Some("dim")))]), (cells > 0).then_some((at, cells)))
}

/// Row hints have a different policy from picker/menu hints: only their independent
/// painted focus stop + Enter (or a click) discloses them. Never ordinary row focus.
pub(super) fn row_key(value: &Value, state: &mut super::panel::State, key: &KeyEvent, painted: &[crate::ui_model::panel_hint::Target]) -> bool {
    if state.editing.is_some() || key.modifiers.intersects(KeyModifiers::CONTROL | KeyModifiers::ALT) { return false; }
    let rows = super::panel::rows(value, state);
    state.sync_hints(&rows);
    let targets: Vec<_> = painted.iter().filter(|target| rows.iter().any(|row| crate::ui_model::panel_hint::target(row).as_ref() == Some(*target))).collect();
    match key.code {
        KeyCode::Tab | KeyCode::BackTab if !targets.is_empty() => {
            let at = state.hint_focus.as_ref().and_then(|focused| targets.iter().position(|target| *target == focused));
            let next = match (key.code, at) {
                (KeyCode::BackTab, None) => targets.last().copied(),
                (KeyCode::BackTab, Some(i)) => i.checked_sub(1).and_then(|i| targets.get(i).copied()),
                (_, None) => targets.first().copied(),
                (_, Some(i)) => targets.get(i + 1).copied(),
            };
            state.hint_focus = next.cloned();
            next.is_some()
        }
        KeyCode::Enter if state.hint_focus.is_some() => {
            state.toggle_hint(state.hint_focus.clone().unwrap());
            true
        }
        KeyCode::Char(' ') if state.hint_focus.is_some() => true,
        KeyCode::Esc if state.hint_focus.is_some() || state.hint_open.is_some() => {
            state.hint_focus = None; state.hint_open = None; true
        }
        _ => { state.hint_focus = None; false }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn hint_is_optional_and_single_line() {
        assert_eq!(
            text(&serde_json::json!("  after\n current\ttool ")),
            Some("after current tool".into())
        );
        for value in [Value::Null, serde_json::json!(4), serde_json::json!(" \n ")] {
            assert_eq!(text(&value), None);
        }
    }
    #[test]
    fn short_question_toggles_but_filter_question_remains_text() {
        let mut state = State::default();
        let key = KeyEvent::new(KeyCode::Char('?'), KeyModifiers::NONE);
        assert!(state.key(&key, false));
        assert!(state.shown);
        assert!(!state.key(&key, true));
        assert!(state.shown);
        assert!(state.key(&KeyEvent::new(KeyCode::F(1), KeyModifiers::NONE), true));
        assert!(!state.shown);
    }
    #[test]
    fn hints_clip_to_one_line_and_narrow_uses_a_second_row() {
        let pal = Palette::default();
        let narrow = lines(" Auto", Some("send now or after work"), 12, true, &pal);
        assert_eq!(narrow.len(), 2);
        assert!(narrow[1].to_string().ends_with('…'));
        assert!(icons::width(&narrow[1].to_string()) <= 12);
        let wide = lines(" Auto", Some("send now or after work"), 60, false, &pal);
        assert_eq!(wide.len(), 1);
    }
}
