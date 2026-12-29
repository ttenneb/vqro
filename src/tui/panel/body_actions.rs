//! Narrow item actions live at the end of their declared body, with original hit ownership.
use super::*;

fn narrow(row: &Flat, rows: &[Flat], width: u16) -> bool {
    let width = row.parent.and_then(|index| rows.get(index)).filter(|parent| row.item["columns"].is_array()
        && parent.item["child_table"]["columns"].as_array().is_some_and(|columns| !columns.is_empty() && columns.iter().all(Value::is_object)))
        .and_then(|parent| parent.item["child_table"]["max_width"].as_u64()).filter(|width| *width > 0)
        .map(|bound| width.min(bound.min(u16::MAX as u64) as u16)).unwrap_or(width);
    width < 60 && row.has_children && matches!(kind(&row.item), "item" | "toggle") && inline_actions(&row.item).next().is_some()
}

/// A paint/height projection only: row ids, indices, commands, args and published content stay unchanged.
pub(super) fn project(rows: &[Flat], width: u16) -> Option<Vec<Flat>> {
    if !rows.iter().any(|row| narrow(row, rows, width) || row.item.get("_body_actions").is_some() || row.item.get("_narrow_actions").is_some()) { return None; }
    let mut out = rows.to_vec();
    for row in &mut out {
        if let Some(item) = row.item.as_object_mut() { item.remove("_body_actions"); item.remove("_narrow_actions"); }
    }
    let mut ends: Vec<usize> = (0..rows.len()).collect();
    for index in (0..rows.len()).rev() {
        if let Some(parent) = rows[index].parent.filter(|parent| *parent < index) { ends[parent] = ends[parent].max(ends[index]); }
    }
    // Inner bodies finish before the actions of their enclosing body.
    for index in (0..rows.len()).rev() {
        let row = &rows[index];
        if !narrow(row, rows, width) { continue; }
        out[index].item["_narrow_actions"] = Value::Bool(true);
        if !row.expanded { continue; }
        let actions: Vec<_> = inline_actions(&row.item).collect();
        let chips: Vec<_> = actions.iter().map(|(_, label)| serde_json::json!({"text":format!("[{label}]")})).collect();
        let block = serde_json::json!({"owner":index,"row_id":row.id,"indent":row.depth.saturating_add(1).saturating_mul(2),
            "indices":actions.iter().map(|(index,_)|*index).collect::<Vec<_>>(),"chips":chips});
        let target = &mut out[ends[index]].item["_body_actions"];
        if !target.is_array() { *target = Value::Array(Vec::new()); }
        target.as_array_mut().unwrap().push(block);
    }
    Some(out)
}

struct Button { owner: usize, row_id: String, action: usize, x: u16, y: u16, width: u16, label: String }

fn layout(item: &Value, width: u16, icons: &Icons) -> (u16, Vec<Button>) {
    let mut height = 0u16;
    let mut buttons = Vec::new();
    for block in item["_body_actions"].as_array().into_iter().flatten() {
        let Some(owner) = block["owner"].as_u64() else { continue };
        let indent = block["indent"].as_u64().unwrap_or(0).min(u64::from(width)) as u16;
        let room = width.saturating_sub(indent);
        let mut lines = 0u16;
        for (index, (x,y,cells,short)) in chip_layout(block,room,icons).into_iter().enumerate() {
            let Some(action) = block["indices"][index].as_u64() else { continue };
            let label = truncate(&chip_label(&block["chips"][index],icons,short),usize::from(cells));
            buttons.push(Button { owner:owner as usize, row_id:block["row_id"].as_str().unwrap_or("").to_string(), action:action as usize, x:indent+x, y:height.saturating_add(y), width:cells, label });
            lines = lines.max(y.saturating_add(1));
        }
        height = height.saturating_add(lines);
    }
    (height, buttons)
}

pub(super) fn height(item: &Value, width: u16, icons: &Icons) -> u16 { layout(item,width,icons).0 }

#[allow(clippy::too_many_arguments)]
pub(super) fn paint(buf: &mut Buffer, row: Rect, item: &Value, base: u16, skip: u16, hits: &mut Hits, pal: &Palette, icons: &Icons) {
    for button in layout(item,row.width,icons).1 {
        let line = base.saturating_add(button.y);
        if line < skip || line.saturating_sub(skip) >= row.height || button.width == 0 { continue; }
        let x = row.x.saturating_add(button.x);
        let y = row.y + line - skip;
        buf.set_string(x,y,&button.label,pal.style(Some("control")));
        hits.row_ids.insert(button.owner,button.row_id);
        hits.actions.push((Rect::new(x,y,button.width,1),button.owner,button.action));
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn fixture(open: bool) -> Arc<Value> {
        Arc::new(json!({"list_footer":false,"items":[{"id":"owner","text":"Root preview","expanded":open,
            "actions":[{"text":"Retry…","command":"fixture.retry","args":{"value":{"hint":"actual data"}}},{"text":"Edit","command":"fixture.edit","input":"edit"}],
            "menu":[{"label":"Retry…","command":"fixture.retry","args":{"value":{"hint":"actual data"}}},{"label":"Edit","command":"fixture.edit","input":"edit"}],
            "children":[{"id":"body","type":"text","text":"full body unique","wrap":true},
                {"id":"details","text":"[Details]","command":"fixture.details"}]}]}))
    }
    fn paint(value: &Arc<Value>, state: &mut State, width: u16, height: u16) -> (NativeBuffer,Hits) {
        let area=Rect::new(0,0,width,height);
        let mut buffer=NativeBuffer::empty(area);
        let hits=render(&mut buffer,area,value,state,true,&Palette::default(),&Icons::new(None,false),None);
        (buffer,hits)
    }
    fn text(buffer: &NativeBuffer) -> String {
        (0..buffer.area.height).map(|y|(0..buffer.area.width).map(|x|buffer[(x,y)].symbol()).collect::<String>()).collect::<Vec<_>>().join("\n")
    }

    #[test]
    fn declared_body_actions_move_only_below_sixty_with_original_owners() {
        for width in [40,59,60,80] { for open in [false,true] {
            let value=fixture(open);let original=(*value).clone();let mut state=State::default();
            let (buffer,hits)=paint(&value,&mut state,width,12);
            let actions=hits.actions.iter().filter(|(_,owner,_)|*owner==0).collect::<Vec<_>>();
            assert_eq!(actions.len(),if width<60 && !open {0}else{2},"{width}/{open}: {}",text(&buffer));
            for (rect,owner,index) in actions {
                assert_eq!(*owner,0);assert!(*index<2);
                assert_eq!(rect.y>0,width<60 && open,"only narrow opened bodies move actions");
                assert_eq!(hits.row_ids.get(owner).map(String::as_str),Some("owner"));
                assert!(rect.right()<=width && rect.bottom()<=12);
            }
            assert_eq!(super::super::height(&value,&state,width,&Icons::new(None,false)),if !open {1}else if width<60 {4}else{3});
            assert_eq!(*value,original,"projection never writes the publication");
            if !open {
                let closed=super::super::rows(&value,&state);
                assert!(closed[0].item["actions"].as_array().unwrap().iter().all(|action|
                    closed[0].item["menu"].as_array().unwrap().iter().any(|entry|
                        super::super::super::Item::from_entry(action).same_action(&super::super::super::Item::from_entry(entry)))),
                    "closed row retains the same commands, args and prompts in its complete menu");
            }
            assert_eq!(value["items"][0]["actions"][0]["args"],json!({"value":{"hint":"actual data"}}));
        } }
    }

    #[test]
    fn body_controls_keep_owner_id_when_header_is_scrolled_offscreen() {
        let mut state=State {top:2,manual_scroll:true,..Default::default()};
        let (_,hits)=paint(&fixture(true),&mut state,40,2);
        assert!(!hits.rows.iter().any(|(_,index)|*index==0));
        assert_eq!(hits.actions.iter().filter(|(_,owner,_)|*owner==0).count(),2);
        assert_eq!(hits.row_ids.get(&0).map(String::as_str),Some("owner"));
    }

    #[test]
    fn body_action_wrapping_and_height_share_the_chip_packer() {
        for width in [12,40] {
            let value=fixture(true);let mut state=State::default();let (_,hits)=paint(&value,&mut state,width,20);
            assert_eq!(hits.actions.iter().filter(|(_,owner,_)|*owner==0).count(),2);
            let measured=super::super::height(&value,&state,width,&Icons::new(None,false));
            assert!(hits.actions.iter().all(|(rect,_,_)|rect.right()<=width && rect.bottom()<=measured));
        }
    }

    #[test]
    fn text_rows_stay_passive_and_private_geometry_is_not_producer_input() {
        let value=Arc::new(json!({"list_footer":false,"items":[{"type":"text","text":"Passive","wrap":true,"expanded":true,
            "actions":[{"text":"View","command":"fixture.view"}],"children":[{"text":"body"}],
            "_body_actions":[{"owner":0,"row_id":"wrong","chips":[{"text":"forged"}],"indices":[0]}]}]}));
        let (buffer,hits)=paint(&value,&mut State::default(),40,10);
        assert!(!text(&buffer).contains("forged"));assert!(!text(&buffer).contains("View"));assert!(hits.actions.is_empty());
    }

    #[test]
    fn compact_status_uses_declared_one_cell_icon_or_neutral_clipping() {
        for (icon,expected) in [(json!({"text":"Q"}),"Q"),(Value::Null,"…"),(json!({"text":"wide"}),"…"),(json!(false),"…")] {
            let value=Arc::new(json!({"list_footer":false,"items":[{"text":"a very long preview","badges":[{"text":"after tool","style":"muted","priority":"status","icon":icon}]}]}));
            let (buffer,_)=paint(&value,&mut State::default(),8,3);
            assert_eq!(buffer[(6,0)].symbol(),expected,"{}",text(&buffer));
            assert_eq!(buffer[(6,0)].fg,Palette::default().badge(Some("muted")).fg.unwrap());
            assert!(!text(&buffer).contains('!'),"never invent blocked");
            let (wide,_)=paint(&value,&mut State::default(),40,3);assert!(text(&wide).contains("after tool"));
        }
    }

    #[test]
    fn declared_time_priority_drops_before_preview_and_whole_status() {
        let value=Arc::new(json!({"list_footer":false,"columns":[{"width":5,"priority":0},{"width":8,"min_width":8},{"width":"fill","min_width":18}],
            "items":[{"text":"12:34 alice: preview of the actual request","columns":["12:34","alice","preview of the actual request"],
                "badges":[{"text":"with Pi","style":"muted","priority":"status","icon":{"text":"Q"}}]}]}));
        let (narrow,_)=paint(&value,&mut State::default(),40,3);let narrow=text(&narrow);
        assert!(narrow.contains("with Pi") && narrow.contains("alice") && narrow.contains("preview"),"{narrow}");
        assert!(!narrow.contains("12:34"),"declared low-priority time drops first");
        let (wide,_)=paint(&value,&mut State::default(),80,3);assert!(text(&wide).contains("12:34"));
    }
}
