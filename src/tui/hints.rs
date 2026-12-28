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
    let value = value.as_str()?;
    let plain: String = value
        .chars()
        .map(|c| if c.is_control() { ' ' } else { c })
        .collect();
    let line = plain.split_whitespace().collect::<Vec<_>>().join(" ");
    (!line.is_empty()).then_some(line)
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
