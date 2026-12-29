//! Client-local picker ownership and clearance; no producer metadata or activation data.
use ratatui::layout::Rect;

#[derive(Clone)]
pub(super) struct Anchor {
    pub panel: String,
    pub row: String,
    pub detail: Option<String>,
}

/// A bounded viewport clear of the whole input surface. Prefer above when the full menu fits;
/// otherwise below, then the larger usable viewport. No room means no interactive choices.
pub(super) fn viewport(area: Rect, owner: Rect, wanted: u16, gap: u16) -> Option<Rect> {
    if owner.intersection(area) != owner { return None; }
    let above = Rect { height:owner.y.saturating_sub(area.y).saturating_sub(gap),..area };
    let y = owner.bottom().saturating_add(gap).min(area.bottom());
    let below = Rect { y,height:area.bottom().saturating_sub(y),..area };
    let wanted=wanted.max(3);
    let chosen=if above.height>=wanted {above} else if below.height>=wanted {below}
        else if above.height>=below.height {above} else {below};
    (chosen.height>=3).then_some(chosen)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn fresh_owner_clearance_is_two_rows_above_or_below_at_eighty_and_forty() {
        for width in [80,40] {for y in [1,15,30] {
            let area=Rect::new(0,0,width,40);let owner=Rect::new(2,y,width-4,4);
            let viewport=viewport(area,owner,8,2).unwrap();
            assert!(viewport.bottom().saturating_add(2)<=owner.y || viewport.y>=owner.bottom().saturating_add(2));
            assert_eq!(viewport.intersection(area),viewport);
        }}
    }
    #[test]
    fn clipped_owner_or_insufficient_clearance_has_no_choice_viewport() {
        assert!(viewport(Rect::new(0,0,40,8),Rect::new(0,2,40,4),5,2).is_none());
        assert!(viewport(Rect::new(0,0,40,8),Rect::new(0,6,40,4),5,2).is_none());
    }
}
