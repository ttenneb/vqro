//! Sparse logical-viewport paint: drawing a hidden row must not index a visible-only buffer.
#[cfg(test)]
use ratatui::layout::Rect;
use ratatui::{buffer::Buffer as Native, style::Style};
use std::ops::{Deref, DerefMut};
use unicode_segmentation::UnicodeSegmentation;
use unicode_width::UnicodeWidthStr;

#[derive(Debug, PartialEq)]
enum Storage<'a> {
    Borrowed(&'a mut Native),
    #[cfg(test)]
    Owned(Native),
}
#[derive(Debug, PartialEq)]
pub(super) struct Buffer<'a>(Storage<'a>);
impl<'a> Buffer<'a> {
    pub fn borrowed(buffer: &'a mut Native) -> Self {
        Self(Storage::Borrowed(buffer))
    }
    pub fn set_string<T: AsRef<str>, S: Into<Style>>(&mut self, x: u16, y: u16, text: T, style: S) {
        self.set_stringn(x, y, text, usize::MAX, style);
    }
    pub fn set_stringn<T: AsRef<str>, S: Into<Style>>(
        &mut self,
        mut x: u16,
        y: u16,
        text: T,
        max_width: usize,
        style: S,
    ) -> (u16, u16) {
        if y < self.area.y || y >= self.area.bottom() || x >= self.area.right() || max_width == 0 {
            return (x, y);
        }
        let text = text.as_ref();
        let mut skip = 0;
        let mut used = 0usize;
        if x < self.area.x {
            for (at, glyph) in text.grapheme_indices(true) {
                let width = UnicodeWidthStr::width(glyph);
                used = used.saturating_add(width);
                skip = at + glyph.len();
                x = x.saturating_add(width.min(u16::MAX as usize) as u16);
                if x >= self.area.x {
                    break;
                }
            }
        }
        if x < self.area.x || x >= self.area.right() || used >= max_width {
            return (x, y);
        }
        self.deref_mut()
            .set_stringn(x, y, &text[skip..], max_width.saturating_sub(used), style)
    }
}
#[cfg(test)]
impl Buffer<'static> {
    pub fn empty(area: Rect) -> Self {
        Self(Storage::Owned(Native::empty(area)))
    }
}
impl Deref for Buffer<'_> {
    type Target = Native;
    fn deref(&self) -> &Native {
        match &self.0 {
            Storage::Borrowed(buffer) => buffer,
            #[cfg(test)]
            Storage::Owned(buffer) => buffer,
        }
    }
}
impl DerefMut for Buffer<'_> {
    fn deref_mut(&mut self) -> &mut Native {
        match &mut self.0 {
            Storage::Borrowed(buffer) => buffer,
            #[cfg(test)]
            Storage::Owned(buffer) => buffer,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn hidden_rows_and_partial_wide_glyphs_are_clipped_without_allocating_them() {
        let mut native = Native::empty(Rect::new(2, 60000, 5, 2));
        let mut buf = Buffer::borrowed(&mut native);
        buf.set_string(0, 0, "hidden", Style::new());
        buf.set_string(0, 60000, "a界bc", Style::new());
        assert_eq!(buf[(3, 60000)].symbol(), "b");
        buf.set_string(2, 60001, "visible tail", Style::new());
        assert_eq!(buf.content.len(), 10);
    }
}
