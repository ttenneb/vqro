//! Active tab visibility and exact strip hit geometry; no terminal/agent runtime needed.
use super::*;

fn recovery() -> Value {
    json!({"active":3,"tabs":[
        {"title":"Original 0","node":{"view":"p"}}, {"title":"Original 1","node":{"view":"p"}},
        {"title":"Original 2","node":{"view":"p"}}, {"title":"Recovered 0","node":{"view":"p"}},
        {"title":"Recovered 1","node":{"view":"p"}}]})
}

fn strip(root: &Value, columns: u16, chips: bool, buttons: &[Item]) -> (Hit, Buffer) {
    let area = Rect::new(3, 2, columns, 8);
    let mut hit = Hit::default();
    let mut buf = Buffer::empty(area);
    let style = crate::ui_model::tabbar::Style::from_setting(Some(&json!({"chips":chips})));
    walk(root, area, &mut vec![], &HashMap::new(), buttons, &style, &mut hit, &mut buf, &Palette::default(), &Icons::new(None, false));
    (hit, buf)
}

#[test]
fn recovery_strip_keeps_fourth_tab_visible_at_40_and_all_tabs_at_80() {
    for columns in [40, 80] {
        let (hit, buf) = strip(&recovery(), columns, true, &[]);
        let line: String = (3..3+columns).map(|x| buf[(x,2)].symbol()).collect();
        assert!(line.contains("Recovered 0₄"), "{columns}: {line}");
        let ids: Vec<_> = hit.tabs.iter().map(|(_,i,_)| *i).collect();
        assert_eq!(ids, if columns == 40 { vec![2,3] } else { vec![0,1,2,3,4] });
        let active = hit.tabs.iter().find(|(_,i,_)| *i == 3).unwrap().2;
        for x in active.x..active.right() { assert_eq!(buf[(x,2)].bg, Palette::default().tab_active); }
        assert!(hit.tabs.iter().all(|(_,_,r)| r.width>0 && r.x>=3 && r.right()<=3+columns));
        assert!(hit.tab_overflows.iter().all(|(_,r)| r.width>0 && r.x>=3 && r.right()<=3+columns));
        if columns == 40 {
            assert!(line.contains("+2") && line.contains("+1"));
            assert_eq!(hit.tab_overflows.iter().map(|(_,r)| (r.x,r.width)).collect::<Vec<_>>(), [(3,2),(35,2)]);
            assert_eq!(hit.tabs.iter().map(|(_,i,r)| (*i,r.x,r.width)).collect::<Vec<_>>(), [(2,6,13),(3,20,14)]);
        } else { assert!(hit.tab_overflows.is_empty()); }
    }
}

#[test]
fn long_wide_active_label_and_mark_widths_never_create_off_strip_hits() {
    let plus = Item::from_entry(&json!({"label":"+","command":"client.none"}));
    for chips in [false,true] { for columns in [1,4,12,40,80] {
        let mut root = recovery(); root["tabs"][3]["title"] = json!("漢字".repeat(80));
        let (hit, buf) = strip(&root, columns, chips, std::slice::from_ref(&plus));
        assert_eq!(hit.tabs.iter().map(|(_,i,_)| *i).collect::<Vec<_>>(), [3]);
        assert!(hit.buttons.is_empty(), "contributed + is still fit-only");
        let active = hit.tabs[0].2;
        assert!(active.width>0 && active.right()<=3+columns);
        let mut x = active.x;
        let mut leading = Vec::new();
        // Wide-glyph continuation slots are unpainted; symbol() returns " ", so step by glyph width.
        while x < active.right() {
            let cell = &buf[(x,2)];
            assert!(!cell.symbol().is_empty());
            assert_eq!(cell.bg, Palette::default().tab_active);
            leading.push(x);
            x += icons::width(cell.symbol()).max(1);
        }
        assert!(active.contains(Position::new(*leading.first().unwrap(),2)));
        assert!(active.contains(Position::new(*leading.last().unwrap(),2)));
        assert_eq!(x, active.right(), "the final leading glyph must end within the chip");
        assert!(hit.tab_overflows.iter().all(|(_,r)| r.width>0 && r.right()<=3+columns));
    } }
    let mut marked = recovery(); marked["tabs"][2]["mark"] = json!("error");
    let (hit, _) = strip(&marked, 40, true, &[]);
    assert!(hit.tabs.iter().any(|(_,i,_)| *i==3));
    assert_eq!(hit.tabs.iter().find(|(_,i,_)| *i==2).unwrap().2.width, 15);
}

#[test]
fn contributed_tab_controls_remain_fit_only() {
    let buttons = [Item::from_entry(&json!({"label":"+","command":"client.none"}))];
    for columns in [40,80] {
        let (hit, _) = strip(&recovery(), columns, true, &buttons);
        assert_eq!(hit.buttons.len(), 1);
        assert!(hit.buttons.iter().all(|(r,_,_)| r.width>0 && r.right()<=3+columns));
    }
}

#[tokio::test]
async fn overflow_press_opens_existing_tab_menu_for_the_exact_group() {
    let (mut app, _) = tests::app();
    let root = recovery();
    app.ws.entries.insert("workspace/active".into(), json!({"layout":"main"}));
    app.ws.entries.insert("layout/main".into(), root.clone());
    app.ws.versions.insert("layout/main".into(), 1);
    let (hit, _) = strip(&root, 40, true, &[]); app.hit = hit;
    let at = app.hit.tab_overflows[0].1;
    assert!(app.on_mouse_inner(MouseEvent { kind:MouseEventKind::Down(MouseButton::Left),column:at.x,row:at.y,modifiers:KeyModifiers::NONE }));
    match &app.overlay {
        Some(Overlay::Menu { items,ctx,sel,.. }) => {
            assert_eq!(*sel, 3); assert_eq!(ctx["tab_path"], json!([])); assert_eq!(items.len(), 5);
            assert_eq!(items[4].label, "Recovered 1₅");
            assert_eq!(items[4].command, "client.tab"); assert_eq!(items[4].args, json!({"to":5}));
        }
        _ => panic!("overflow must open the existing pick-one menu"),
    }
}
