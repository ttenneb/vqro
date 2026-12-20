//! Display-only part previews. Never replace a whole message because one part is large.
use serde_json::{json,Value};
use unicode_segmentation::UnicodeSegmentation;
use vqro::limits::encoded_bytes;
const PREFIX_BYTES:usize=48*1024;
const MIN_PART_BYTES:usize=256;
const OMIT_NOTE_BYTES:usize=384; // Both counted notes, including their display-only markers and worst-case counts.

fn size(bytes:usize)->String{if bytes<1024{format!("{bytes} bytes")}else{format!("{} KB",bytes.div_ceil(1024))}}
fn shown_size(bytes:usize)->String{if bytes<1024{format!("{bytes} bytes")}else{format!("{} KB",bytes/1024)}}
fn note(label:&str,bytes:usize,shown:usize)->String{
    if label=="Thinking"{return format!("This thinking is no longer retained here: {shown} of {bytes} bytes kept");}
    format!("{label} too long to show in full ({}); first {} shown. The full text is in Pi.",size(bytes),shown_size(shown))
}
fn prefix(text:&str,budget:usize)->usize{
    text.grapheme_indices(true).map(|(at,g)|at+g.len()).take_while(|end|*end<=budget).last().unwrap_or(0)
}
fn source(block:&Value)->(String,usize,&'static str){
    let tool=block["type"]=="toolCall";
    let (text,label)=if tool && block.get("_preview_bytes").is_none() && block.get("_source_bytes").is_none(){
        (serde_json::to_string(&block["arguments"]).unwrap_or_default(),"Tool arguments")
    }else if let Some(text)=block["text"].as_str(){
        let shown=block["_preview_shown"].as_u64().and_then(|n|usize::try_from(n).ok()).filter(|n|text.is_char_boundary(*n));
        (text[..shown.unwrap_or(text.len())].to_owned(),if tool{"Tool arguments"}else if block["type"]=="thought"{"Thinking"}else{"Text"})
    }else{(block.to_string(),"Content")};
    let bytes=block["_source_bytes"].as_u64().or_else(||block["_preview_bytes"].as_u64()).or_else(||block["text_ref"]["bytes"].as_u64()).and_then(|n|usize::try_from(n).ok()).unwrap_or(text.len());
    (text,bytes,label)
}
fn fitted_end(text:&str,budget:usize,cost:impl Fn(usize)->usize)->usize{
    let ends:Vec<_>=std::iter::once(0).chain(text.grapheme_indices(true).map(|(at,g)|at+g.len()).take_while(|end|*end<=PREFIX_BYTES)).collect();
    let (mut lo,mut hi)=(0,ends.len());
    while lo+1<hi{let mid=(lo+hi)/2;if cost(ends[mid])<=budget{lo=mid;}else{hi=mid;}}
    ends[lo]
}
/// Fit a single part, including JSON escaping and its explanatory note, not just its raw UTF-8.
fn fit_part(block:&Value,budget:usize)->Value{
    if encoded_bytes(block)<=budget && block.get("_preview_bytes").is_none() && block.get("_source_bytes").is_none(){return block.clone();}
    let (text,bytes,label)=source(block);
    let tool=block["type"]=="toolCall";
    let base=if tool{
        let mut value=json!({"type":"toolCall","id":block["id"],"name":block["name"],"arguments":null});
        if let Some(status)=block.get("status"){value["status"]=status.clone();}
        // Malformed native identities must not defeat the display bound. Every such cut is labelled.
        for (field,max) in [("id",128),("name",256)]{if let Some(text)=value[field].as_str().filter(|s|s.len()>max){value[field]=json!(format!("{} [shortened; see Pi]",&text[..prefix(text,max)]));}}
        value
    }else{json!({"type":if block["type"]=="thought"{"thought"}else{"text"}})};
    let candidate=|shown:usize|{
        let mut value=base.clone();
        value["text"]=json!(&text[..shown]);
        if shown<bytes{
            value["text"]=json!(format!("{}\n\n{}",&text[..shown],note(label,bytes,shown)));
            // Delta accounting/refitting needs byte counts, never an unbounded second document.
            value["_preview_bytes"]=json!(bytes);value["_preview_shown"]=json!(shown);
        }
        value
    };
    // Metadata removal is not text loss. Try the complete body first: omitting its suffix makes the final
    // point cheaper than a shortened prefix, so the prefix-cost binary search is not monotonic there.
    if bytes==text.len() && text.len()<=PREFIX_BYTES && text.len()<=budget{
        let complete=candidate(text.len());if encoded_bytes(&complete)<=budget{return complete;}
    }
    // A caller reserves the minimum metadata/note size even for an unusually long name or id.
    candidate(fitted_end(&text,budget,|shown|encoded_bytes(&candidate(shown))))
}
fn priority(block:&Value)->u8{if block["_stream_limit"]==true{return 0;}match block["type"].as_str(){Some("toolCall")=>1,Some("text")=>2,Some("thought")=>4,_=>3}}

/// Content only; caller already reserved the envelope and small correlation/native witnesses.
fn fit_parts(blocks:&[Value],budget:usize)->Vec<Value>{
    let mut selected=vec![None;blocks.len()];
    let mut order:Vec<_>=(0..blocks.len()).collect();order.sort_by_key(|index|priority(&blocks[*index]));
    let mut remaining=budget.saturating_sub(OMIT_NOTE_BYTES);
    let (mut omitted_calls,mut omitted_other)=(0,0);
    for &index in &order{
        let minimum=fit_part(&blocks[index],MIN_PART_BYTES);
        let cost=encoded_bytes(&minimum)+1;
        if cost<=remaining{remaining-=cost;selected[index]=Some(minimum);}else if blocks[index]["type"]=="toolCall"{omitted_calls+=1;}else{omitted_other+=1;}
    }
    for index in order{
        if let Some(old)=&selected[index]{
            let old_size=encoded_bytes(old);
            let expanded=fit_part(&blocks[index],old_size+remaining);
            let cost=encoded_bytes(&expanded);
            remaining=remaining+old_size-cost;selected[index]=Some(expanded);
        }
    }
    let mut out:Vec<_>=selected.into_iter().flatten().collect();
    if omitted_calls>0{out.push(json!({"type":"text","_display_note":true,"text":format!("{omitted_calls} more tool calls in this message are not shown here; see Pi.")}));}
    if omitted_other>0{out.push(json!({"type":"text","_display_note":true,"text":format!("{omitted_other} more content parts in this message are not shown here; see Pi.")}));}
    out
}
/// Same mechanism for custom notices and notify text, with their existing envelope/label intact.
pub fn fit_text(value:&mut Value,label:&str,budget:usize)->bool{
    if encoded_bytes(value)<=budget{return false;}
    let text=value["text"].as_str().unwrap_or("").to_owned();
    let mut base=value.clone();base["text"]=json!("");base["incomplete"]=json!(["content"]);
    let metadata_cut=encoded_bytes(&base["native"])>2048;
    if metadata_cut{base.as_object_mut().unwrap().remove("native");}
    let candidate=|shown:usize|{
        let mut suffix=Vec::new();
        if shown<text.len(){suffix.push(note(label,text.len(),shown));}
        if metadata_cut{suffix.push("Additional native details are not shown here; see Pi.".into());}
        let mut result=base.clone();
        result["text"]=json!(format!("{}\n\n{}",&text[..shown],suffix.join("\n")));
        result["_preview_bytes"]=json!(text.len());result["_preview_shown"]=json!(shown);result
    };
    // Measure the final entity with every suffix, offset and escape already present.
    let shown=if text.len()<=PREFIX_BYTES && encoded_bytes(&candidate(text.len()))<=budget{text.len()}
        else{fitted_end(&text,budget,|shown|encoded_bytes(&candidate(shown)))};
    *value=candidate(shown);debug_assert!(encoded_bytes(value)<=budget);true
}
/// Preserve the entity's shape and correlations; only content parts compete for its remaining space.
pub fn fit(value:&mut Value,budget:usize)->bool{
    let preview=value["content"].as_array().is_some_and(|parts|parts.iter().any(|b|b.get("_preview_bytes").is_some() || b.get("_source_bytes").is_some()));
    if encoded_bytes(value)<=budget && !preview{return false;}
    let blocks=value["content"].as_array().cloned().unwrap_or_default();
    value["content"]=json!([]);value["incomplete"]=json!(["content"]);
    // Native metadata can itself be enormous (details, signatures). Keep a small identity witness, never its mirror.
    if value["role"]=="toolResult" || encoded_bytes(&value["native"])>2048 || encoded_bytes(value)>budget/4{
        let mut native=json!({});
        for field in ["timestamp","toolCallId"]{
            if field=="timestamp"{if let Some(n)=value["native"][field].as_u64().filter(|n|*n<(1u64<<53)){native[field]=json!(n);}}
            else if let Some(id)=value["native"][field].as_str().filter(|id|!id.is_empty() && id.len()<=128){native[field]=json!(id);}
        }
        value.as_object_mut().unwrap().remove("native");
        if native.as_object().is_some_and(|n|!n.is_empty()){value["native"]=native;}
    }
    let room=budget.saturating_sub(encoded_bytes(value));
    value["content"]=json!(fit_parts(&blocks,room));true
}
