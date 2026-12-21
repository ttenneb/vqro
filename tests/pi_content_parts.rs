//! Synthetic Pi content only: oversized parts cannot hide their siblings.
#[allow(dead_code)] #[path="../src/bin/vqro-bridge-pi/native.rs"] mod native;
#[allow(dead_code)] #[path="../src/bin/vqro-bridge-pi/admission.rs"] mod admission;
#[allow(dead_code)] #[path="../src/bin/vqro-bridge-pi/contract.rs"] mod contract;
#[allow(dead_code)] #[path="../src/bin/vqro-bridge-pi/queue.rs"] mod queue;
#[allow(dead_code)] #[path="../src/bin/vqro-bridge-pi/requests.rs"] mod requests;
#[allow(dead_code)] #[path="../src/bin/vqro-bridge-pi/configuration.rs"] mod configuration;
#[allow(dead_code)] #[path="../src/bin/vqro-bridge-pi/commands.rs"] mod commands;
#[allow(dead_code)] #[path="../src/bin/vqro-bridge-pi/panel.rs"] mod panel;
#[allow(dead_code)] #[path="../src/bin/vqro-bridge-pi/origins.rs"] mod origins;
#[allow(dead_code)] #[path="../src/bin/vqro-bridge-pi/startup.rs"] mod startup;
#[allow(dead_code)] #[path="../src/bin/vqro-bridge-pi/testing.rs"] mod testing;
#[allow(dead_code)] #[path="../src/bin/vqro-bridge-pi/history.rs"] mod history;
#[allow(dead_code)] #[path="../src/bin/vqro-bridge-pi/state.rs"] mod state;
use serde_json::{json,Value};
use state::Agent;
use unicode_segmentation::UnicodeSegmentation;
#[path="support/whole_thinking.rs"] mod whole_thinking;

fn pi_pressure_source(history:bool){
    let mut agent=make();
    for n in 0..5 {observe(&mut agent,json!({"type":"message_end","message":{"role":"assistant","timestamp":n+1,"content":[{"type":"text","text":"retained conversation"}],"stopReason":"stop"}}));}
    // File history has a 512KiB source window: 500+8 fits that unchanged bound, but backing overhead
    // plus the owner still cannot fit the journal. Native end uses the reviewer's exact 500+48 fixture.
    let ordinary=if history {8*1024}else{48*1024};
    let payload=message(json!([{"type":"thinking","thinking":"x".repeat(500*1024)},{"type":"text","text":"y".repeat(ordinary)}]));
    let incoming=json!({"type":"message_end","message":payload.clone()});
    assert!(vqro::limits::encoded_bytes(&incoming)<native::MAX_RECORD);
    if history {
        let root=tempfile::tempdir().unwrap();let file=root.path().join("pressure.jsonl");
        let bytes=format!("{}\n{}\n",json!({"type":"session","version":3,"id":"pressure"}),
            json!({"type":"message","id":"m","parentId":null,"message":payload}));
        assert!(bytes.len() as u64<=history::TAIL_BYTES);
        std::fs::write(&file,bytes).unwrap();
        let tail=history::load(&json!({"sessionId":"pressure","sessionFile":file})).unwrap();
        assert_eq!(tail.messages["messages"].as_array().unwrap().len(),1);
        agent.historical_messages(&tail.messages);
    }else{observe(&mut agent,incoming);}
    let values=rows(&agent,"message");
    let newest=values.iter().find(|v|v["native"]["timestamp"]==1000).unwrap();
    assert_eq!(newest["content"][0]["_preview_bytes"],500*1024);
    assert_eq!(newest["content"][0]["_preview_shown"],256);
    assert_eq!(newest["content"][1]["text"].as_str().unwrap().len(),ordinary);
    assert_eq!(values.iter().filter(|v|v["content"][0]["text"]=="retained conversation").count(),5,
        "an intrinsically impossible group must not evict prior conversation (history={history})");
    whole_thinking::assert_no_orphans(&agent.journal.snapshot());bounded(&agent);
}
#[test]
fn whole_thinking_pi_impossible_native_end_preserves_conversation(){pi_pressure_source(false);}
#[test]
fn whole_thinking_pi_impossible_restored_message_preserves_conversation(){pi_pressure_source(true);}
#[test]
fn whole_thinking_pi_optional_ui_is_real_reclaimable_capacity(){
    let mut agent=make();
    for n in 0..5 {observe(&mut agent,json!({"type":"message_end","message":{"role":"assistant","timestamp":n+1,"content":[{"type":"text","text":"retained conversation"}],"stopReason":"stop"}}));}
    observe(&mut agent,json!({"type":"extension_ui_request","id":"widget","method":"setWidget","widgetKey":"capacity","widgetLines":["u".repeat(30*1024)]}));
    assert!(agent.journal.entity_bytes()>30*1024);
    let source="x".repeat(440*1024);
    observe(&mut agent,json!({"type":"message_end","message":message(json!([{"type":"thinking","thinking":source},{"type":"text","text":"y".repeat(48*1024)}]))}));
    let values=rows(&agent,"message");
    assert_eq!(values.iter().filter(|v|v["content"][0]["text"]=="retained conversation").count(),5);
    let newest=values.iter().find(|v|v["native"]["timestamp"]==1000).unwrap();
    assert_eq!(newest["content"][0]["text_ref"]["complete"],true,"optional UI can be reclaimed before refusing an otherwise admissible group");
    whole_thinking::assert_text(&agent.journal.snapshot(),&source);
    whole_thinking::assert_no_orphans(&agent.journal.snapshot());bounded(&agent);
}
#[test]
fn whole_thinking_pi_delta_end_and_restore_keep_exact_source(){
    let source="x".repeat(95*1024);
    let mut agent=make();
    observe(&mut agent,json!({"type":"message_start","message":message(json!([]))}));
    observe(&mut agent,json!({"type":"message_update","assistantMessageEvent":{"type":"thinking_start","contentIndex":0}}));
    for delta in source.as_bytes().chunks(8192) {
        observe(&mut agent,json!({"type":"message_update","assistantMessageEvent":{"type":"thinking_delta","contentIndex":0,"delta":std::str::from_utf8(delta).unwrap()}}));
    }
    whole_thinking::assert_text(&agent.journal.snapshot(),&source);
    observe(&mut agent,json!({"type":"message_update","assistantMessageEvent":{"type":"thinking_end","contentIndex":0,"content":source}}));
    observe(&mut agent,json!({"type":"message_end","message":message(json!([{"type":"thinking","thinking":source}]))}));
    whole_thinking::assert_text(&agent.journal.snapshot(),&source);
    let root=tempfile::tempdir().unwrap();let file=root.path().join("fixture.jsonl");
    std::fs::write(&file,format!("{}\n{}\n",json!({"type":"session","version":3,"id":"fixture"}),
        json!({"type":"message","id":"m","parentId":null,"message":message(json!([{"type":"thinking","thinking":source}]))}))).unwrap();
    let tail=history::load(&json!({"sessionId":"fixture","sessionFile":file})).unwrap();
    let mut restored=make();restored.historical_messages(&tail.messages);
    whole_thinking::assert_text(&restored.journal.snapshot(),&source);
    bounded(&agent);bounded(&restored);
}
#[test]
fn whole_thinking_pi_eviction_and_epoch_do_not_leave_orphan_fragments(){
    let mut agent=make();
    observe(&mut agent,json!({"type":"message_end","message":r212()}));
    for n in 0..100 {
        let mut m=message(json!([{"type":"text","text":"x".repeat(16000)}]));m["timestamp"]=json!(2000+n);
        observe(&mut agent,json!({"type":"message_end","message":m}));
    }
    whole_thinking::assert_no_orphans(&agent.journal.snapshot());bounded(&agent);
    agent.new_session_epoch();
    whole_thinking::assert_no_orphans(&agent.journal.snapshot());
    assert!(rows(&agent,"_content_chunk").is_empty());
}
#[test]
fn whole_thinking_pi_exact_source_survives_large_parts_and_metadata(){
    for source in ["x".repeat(17000), "x".repeat(95*1024), "界👩🏽‍💻\"\n".repeat(5000)] {
        let mut agent=make();
        observe(&mut agent,json!({"type":"message_end","message":message(json!([
            {"type":"thinking","thinking":source,"thinkingSignature":"opaque".repeat(18000)}]))}));
        whole_thinking::assert_text(&agent.journal.snapshot(),&source);
        bounded(&agent);
    }
}
#[path="support/python.rs"] mod test_python;
fn make()->Agent{Agent::new("fixture".into(),admission::Signals::new())}
fn observe(agent:&mut Agent,row:Value){agent.observe(&native::Event::Record(row));}
fn message(content:Value)->Value{json!({"role":"assistant","timestamp":1000,"content":content,"stopReason":"toolUse"})}
fn call(n:usize,args:Value)->Value{json!({"type":"toolCall","id":format!("call{n}"),"name":"read","arguments":args})}
fn rows(agent:&Agent,kind:&str)->Vec<Value>{String::from_utf8(agent.journal.snapshot()).unwrap().lines().map(|line|serde_json::from_str::<Value>(line).unwrap()).filter(|row|row["op"]=="put" && row["kind"]==kind).map(|row|row["value"].clone()).collect()}
fn bounded(agent:&Agent){
    assert!(agent.journal.entity_bytes()<=state::ENTITY_TOTAL);
    assert!(agent.journal.retained_bytes()<=agent.journal.retain_bytes());
    assert!(agent.journal.len()<=state::ENTITY_COUNT);
    for kind in ["message","notice","tool"]{for row in rows(agent,kind){assert!(vqro::limits::encoded_bytes(&row)<=state::ENTITY_BYTES);}}
}
#[test]
fn relay101_metadata_only_refit_keeps_all_17000_thinking_bytes_without_a_cut_note(){
    for event in ["message_start","message_end"] {
        let source="x".repeat(17000);
        let mut agent=make();
        let thought=json!({"type":"thinking","thinking":source,"thinkingSignature":"opaque".repeat(18000)});
        observe(&mut agent,json!({"type":event,"message":message(json!([thought]))}));
        let values=rows(&agent,"message");assert_eq!(values.len(),1);
        let block=&values[0]["content"][0];
        whole_thinking::assert_text(&agent.journal.snapshot(),&source);
        assert_eq!(block["text_ref"]["complete"],true,"metadata-only {event} must not claim a text cut");
        assert!(block.get("_preview_bytes").is_none());
        assert!(block.get("_preview_shown").is_none());
        if event=="message_start" {
            observe(&mut agent,json!({"type":"message_update","assistantMessageEvent":{"type":"thinking_delta","contentIndex":0,"delta":" next"}}));
            whole_thinking::assert_text(&agent.journal.snapshot(),&(source.clone()+" next"));
        }
        bounded(&agent);
    }
}
#[test]
fn relay101_real_thinking_loss_reports_exact_kept_and_original_bytes(){
    let mut agent=make();
    observe(&mut agent,json!({"type":"message_end","message":message(json!([{"type":"thinking","thinking":"x".repeat(600*1024)}]))}));
    let values=rows(&agent,"message");let thought=&values[0]["content"][0];
    assert_eq!(thought["_preview_bytes"],600*1024);
    assert_eq!(thought["_preview_shown"],256);
    let text=thought["text"].as_str().unwrap();
    assert!(text.ends_with("\n\nThis thinking is no longer retained here: 256 of 614400 bytes kept"));
    assert!(!text.contains("The full text is in Pi"));
    bounded(&agent);
}
#[test]
fn omitted_native_frame_is_visible_and_does_not_claim_completion(){
    let mut agent=make();
    agent.signals.observe(&native::Event::Record(json!({"type":"response","command":"get_state","success":true,"data":{"isStreaming":false,"isCompacting":false}})));
    assert!(agent.signals.current().idle());
    let start=native::Event::Record(json!({"type":"agent_start"}));agent.signals.observe(&start);agent.observe(&start);
    assert_eq!(agent.state(),"running");
    let omitted=native::Event::Record(json!({"type":"native_record_omitted","bytes":1200000,"limit":1048576}));
    agent.signals.observe(&omitted);agent.observe(&omitted);
    assert!(!agent.signals.current().idle());assert_eq!(agent.signals.current().streaming,None);
    assert_eq!(agent.state(),"unknown");
    agent.signals.observe(&native::Event::Record(json!({"type":"response","command":"get_state","success":true,"data":{"isStreaming":false,"isCompacting":false}})));
    assert_eq!(agent.state(),"idle");
    let notices=rows(&agent,"notice");assert_eq!(notices.len(),1);
    let text=notices[0]["text"].as_str().unwrap();
    assert!(text.len()<=60);assert!(!text.contains("1200000"));
    assert_eq!(notices[0]["display_hint"],"status");
    assert_eq!(notices[0]["native"]["bytes"],1200000);
    assert_eq!(notices[0]["native"]["limit"],1048576);
    let panel=agent.transcript();assert_eq!(panel["items"][0]["display_hint"],"status");
    assert!(panel["items"][0]["children"][0]["text"].as_str().unwrap().contains("1200000"));
    assert_eq!(panel["items"][0]["children"][0]["style"],"dim");
    assert!(agent.incomplete.contains("items"));
    assert!(rows(&agent,"settled").is_empty());bounded(&agent);
}

fn r212()->Value{let prefix="Thinking prefix. ";message(json!([{"type":"thinking","thinking":prefix.to_owned()+&"x".repeat(95*1024-prefix.len())},call(1,json!({"path":"fixture.txt"}))]))}
fn assert_r212(value:&Value){
    let blocks=value["content"].as_array().unwrap();assert_eq!(blocks.len(),2);
    assert_eq!(blocks[0]["type"],"thought");
    let text=blocks[0]["text"].as_str().unwrap();assert!(text.starts_with("Thinking prefix. "));
    assert!(!text.contains("This thinking is no longer retained here:"));
    assert_eq!(blocks[0]["text_ref"]["bytes"],95*1024);
    assert_eq!(blocks[0]["text_ref"]["kept"],95*1024);
    assert_eq!(blocks[0]["text_ref"]["complete"],true);
    assert_eq!(blocks[1],call(1,json!({"path":"fixture.txt"})));
    assert_eq!(value["native"]["timestamp"],1000);
}
#[test]
fn relay74_r212_live_and_restored_history_keep_tool_call(){
    let mut live=make();observe(&mut live,json!({"type":"message_end","message":r212()}));assert_r212(&rows(&live,"message")[0]);bounded(&live);
    let root=tempfile::tempdir().unwrap();let file=root.path().join("fixture.jsonl");
    std::fs::write(&file,format!("{}\n{}\n",json!({"type":"session","version":3,"id":"fixture"}),json!({"type":"message","id":"m","parentId":null,"message":r212()}))).unwrap();
    let tail=history::load(&json!({"sessionId":"fixture","sessionFile":file})).unwrap();
    let mut restored=make();restored.historical_messages(&tail.messages);assert_r212(&rows(&restored,"message")[0]);bounded(&restored);
}
#[test]
fn relay74_r212_separate_tool_entity_still_renders_once_in_activity(){
    let mut agent=make();observe(&mut agent,json!({"type":"message_end","message":r212()}));
    observe(&mut agent,json!({"type":"tool_execution_start","toolCallId":"call1","toolName":"read","args":{"path":"fixture.txt"}}));
    observe(&mut agent,json!({"type":"tool_execution_end","toolCallId":"call1","toolName":"read","result":{"content":[{"type":"text","text":"fixture output"}]}}));
    let tools=rows(&agent,"tool");assert_eq!(tools.len(),1);assert_eq!(tools[0]["input"],json!({"path":"fixture.txt"}));assert_eq!(tools[0]["status"],"completed");
    use std::io::Write;
    use std::process::{Command,Stdio};
    let root=tempfile::tempdir().unwrap();let repo=std::path::Path::new(env!("CARGO_MANIFEST_DIR"));
    let mut child=Command::new(test_python::python()).env_clear().env("HOME",root.path()).env("PATH","/usr/bin:/bin")
        .arg(repo.join("tests/pi_content_parts_render.py")).stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped()).spawn().unwrap();
    child.stdin.take().unwrap().write_all(&agent.journal.snapshot()).unwrap();let output=child.wait_with_output().unwrap();
    assert!(output.status.success(),"{}\n{}",String::from_utf8_lossy(&output.stdout),String::from_utf8_lossy(&output.stderr));bounded(&agent);
}
#[test]
fn relay74_text_reserved_before_thinking_but_order_is_unchanged(){
    let mut agent=make();let text="Answer prefix. ".to_owned()+&"t".repeat(20*1024);
    observe(&mut agent,json!({"type":"message_end","message":message(json!([{"type":"thinking","thinking":"thought".repeat(20000)},{"type":"text","text":text},call(0,json!({}))]))}));
    let value=&rows(&agent,"message")[0];assert_eq!(value["content"][1]["text"],text);assert_eq!(value["content"][2],call(0,json!({})));
    assert!(value["content"][0]["text"].as_str().unwrap().starts_with("thought"));
    whole_thinking::assert_text(&agent.journal.snapshot(),&"thought".repeat(20000));bounded(&agent);
}
#[test]
fn relay74_many_large_tool_calls_keep_every_identity_with_visible_previews(){
    let mut agent=make();let calls=(0..200).map(|n|call(n,json!({"path":"p".repeat(2048)}))).collect::<Vec<_>>();
    observe(&mut agent,json!({"type":"message_end","message":message(json!(calls))}));
    let value=&rows(&agent,"message")[0];let blocks=value["content"].as_array().unwrap();assert_eq!(blocks.len(),200);
    let mut shortened=0;
    for (n,block) in blocks.iter().enumerate(){
        assert_eq!(block["id"],format!("call{n}"));assert_eq!(block["name"],"read");
        if block["arguments"].is_null(){shortened+=1;assert!(block["text"].as_str().unwrap().contains("The full text is in Pi."));}
        else{assert_eq!(block["arguments"],json!({"path":"p".repeat(2048)}));}
    }
    assert!(shortened>0);bounded(&agent);
}
#[test]
fn relay74_single_huge_tool_call_has_labelled_argument_prefix(){
    let mut agent=make();observe(&mut agent,json!({"type":"message_end","message":message(json!([call(0,json!({"command":"argument prefix ".to_owned()+&"x".repeat(100000)}))]))}));
    let value=&rows(&agent,"message")[0];let block=&value["content"][0];assert_eq!(block["type"],"toolCall");assert_eq!(block["id"],"call0");assert!(block["arguments"].is_null());
    let text=block["text"].as_str().unwrap();assert!(text.starts_with("{\"command\":\"argument prefix "));assert!(text.contains("Tool arguments too long to show in full"));bounded(&agent);
}
#[test]
fn relay74_pathological_call_count_has_exact_visible_count_and_order(){
    let mut agent=make();let calls=(0..2000).map(|n|call(n,json!({}))).collect::<Vec<_>>();
    observe(&mut agent,json!({"type":"message_end","message":message(json!(calls))}));
    let value=&rows(&agent,"message")[0];let blocks=value["content"].as_array().unwrap();let kept=blocks.iter().take_while(|b|b["type"]=="toolCall").count();
    assert!(kept>=200 && kept<2000,"kept {kept}");
    for (n,block) in blocks[..kept].iter().enumerate(){assert_eq!(block["id"],format!("call{n}"));}
    assert_eq!(blocks.len(),kept+1);assert_eq!(blocks[kept]["text"],format!("{} more tool calls in this message are not shown here; see Pi.",2000-kept));bounded(&agent);
}
#[test]
fn relay74_utf8_prefix_ends_at_a_grapheme_boundary_and_counts_encoded_bytes(){
    for unit in ["界", "e\u{301}", "👩🏽‍💻", "\"\n"]{
        let source=unit.repeat(40000);let mut agent=make();observe(&mut agent,json!({"type":"message_end","message":message(json!([{"type":"thinking","thinking":source}]))}));
        let value=&rows(&agent,"message")[0];let part=&value["content"][0];
        let text=part["text"].as_str().unwrap();
        let prefix=if part["text_ref"]["complete"]==true {
            whole_thinking::assert_text(&agent.journal.snapshot(),&source);text
        } else {text.rsplit_once("\n\nThis thinking is no longer retained here:").unwrap().0};
        assert!(source.starts_with(prefix));assert!(source.grapheme_indices(true).any(|(index,_)|index==prefix.len()));assert!(!prefix.is_empty());assert!(prefix.len()<=256);bounded(&agent);
    }
}
#[test]
fn relay74_custom_and_notify_keep_prefix_and_plain_note(){
    let source="Visible prefix. ".to_owned()+&"x".repeat(100000);
    let mut agent=make();agent.historical_messages(&json!({"messages":[{"role":"custom","display":true,"customType":"fixture","content":source}]}));
    let notice=&rows(&agent,"notice")[0];assert!(notice["text"].as_str().unwrap().starts_with("[fixture] Visible prefix. "));assert!(notice["text"].as_str().unwrap().contains("The full text is in Pi."));
    observe(&mut agent,json!({"type":"extension_ui_request","id":"n","method":"notify","message":source}));
    let notices=rows(&agent,"notice");assert_eq!(notices.len(),2);assert!(notices.iter().all(|v|v["text"].as_str().unwrap().contains("The full text is in Pi.")));bounded(&agent);
}
#[test]
fn relay74_live_overflow_keeps_native_indices_and_cumulative_call_count(){
    let mut agent=make();observe(&mut agent,json!({"type":"message_start","message":{"role":"assistant","timestamp":1000,"content":[]}}));
    let mut complete=Vec::new();
    for n in 0..350{
        observe(&mut agent,json!({"type":"message_update","assistantMessageEvent":{"type":"toolcall_start","contentIndex":n,"id":format!("call{n}"),"toolName":"read"}}));
        let call=call(n,json!({"path":"p".repeat(2048)}));complete.push(call.clone());
        observe(&mut agent,json!({"type":"message_update","assistantMessageEvent":{"type":"toolcall_end","contentIndex":n,"toolCall":call}}));
    }
    fn check(agent:&Agent,total:usize){
        let value=&rows(agent,"message")[0];let content=value["content"].as_array().unwrap();
        let ids=content.iter().filter(|b|b["type"]=="toolCall").map(|b|b["id"].as_str().unwrap().trim_start_matches("call").parse::<usize>().unwrap()).collect::<Vec<_>>();
        assert!(ids.windows(2).all(|pair|pair[0]<pair[1]));assert!(ids.len()<total);
        let expected=format!("{} more tool calls in this message are not shown here; see Pi.",total-ids.len());
        let notes=content.iter().filter_map(|b|b["text"].as_str()).filter(|text|text.contains("more tool calls in this message")).collect::<Vec<_>>();
        assert_eq!(notes,vec![expected.as_str()]);
        assert!(agent.facts("fixture","fixture")["data"]["agent"]["diagnostics"]["ignored_message_updates"].is_null());bounded(agent);
    }
    check(&agent,350);let (bytes,slots)=agent.native_draft_stats().unwrap();assert!(bytes<=512*1024);assert_eq!(slots,350);
    observe(&mut agent,json!({"type":"message_update","assistantMessageEvent":{"type":"text_start","contentIndex":350}}));
    observe(&mut agent,json!({"type":"message_update","assistantMessageEvent":{"type":"text_delta","contentIndex":350,"delta":"after overflow"}}));
    observe(&mut agent,json!({"type":"message_update","assistantMessageEvent":{"type":"text_end","contentIndex":350,"content":"after overflow"}}));
    check(&agent,350);assert_eq!(agent.native_draft_stats().unwrap().1,351);complete.push(json!({"type":"text","text":"after overflow"}));
    observe(&mut agent,json!({"type":"message_end","message":message(json!(complete))}));check(&agent,350);
    assert_eq!(rows(&agent,"message")[0]["final"],true);
}
#[test]
fn relay74_native_draft_caps_are_visible_and_clear_on_end_and_epoch(){
    let mut agent=make();
    let parts=vec![json!({"type":"text","text":""});4096];
    observe(&mut agent,json!({"type":"message_start","message":message(json!(parts))}));
    let (bytes,count)=agent.native_draft_stats().unwrap();assert!(bytes<=512*1024);assert_eq!(count,4096);
    observe(&mut agent,json!({"type":"message_update","assistantMessageEvent":{"type":"text_start","contentIndex":4096}}));
    let snapshot=rows(&agent,"message");assert!(snapshot[0]["content"].as_array().unwrap().iter().any(|b|b["text"]=="This message is too large to keep updating here; see Pi."));
    observe(&mut agent,json!({"type":"message_update","assistantMessageEvent":{"type":"text_delta","contentIndex":4096,"delta":"still refused"}}));
    let (bytes,slots)=agent.native_draft_stats().unwrap();assert!(bytes<=512*1024);assert_eq!(slots,4096);bounded(&agent);
    observe(&mut agent,json!({"type":"message_end","message":message(json!([{"type":"text","text":"done"}]))}));assert!(agent.native_draft_stats().is_none());
    let mut source=message(json!([call(0,json!({}))]));source["content"][0]["id"]=json!("x".repeat(600*1024));
    observe(&mut agent,json!({"type":"message_start","message":source}));
    assert!(agent.native_draft_stats().unwrap().0<=512*1024);
    assert!(rows(&agent,"message").iter().any(|value|value["content"].as_array().unwrap().iter().any(|b|b["text"]=="This message is too large to keep updating here; see Pi.")));
    agent.new_session_epoch();assert!(agent.native_draft_stats().is_none());bounded(&agent);
}
#[test]
fn relay74_settlement_and_abort_revoke_draft_and_report_late_deltas_once(){
    for aborted in [false,true]{
        let mut agent=make();observe(&mut agent,json!({"type":"agent_start"}));
        observe(&mut agent,json!({"type":"message_start","message":message(json!([{"type":"text","text":"before"}]))}));
        assert!(agent.native_draft_stats().is_some());
        observe(&mut agent,json!({"type":"agent_settled","aborted":aborted}));assert!(agent.native_draft_stats().is_none());
        for _ in 0..2{observe(&mut agent,json!({"type":"message_update","assistantMessageEvent":{"type":"text_delta","contentIndex":0,"delta":" late"}}));}
        assert_eq!(rows(&agent,"message")[0]["content"][0]["text"],"before");
        assert_eq!(agent.facts("fixture","fixture")["data"]["agent"]["diagnostics"]["ignored_message_updates"],2);
        let notices=rows(&agent,"notice");assert_eq!(notices.iter().filter(|n|n["text"]=="Late updates to a finished message are not shown here; see Pi.").count(),1);
        let mut next=message(json!([{"type":"text","text":"new"}]));next["timestamp"]=json!(2000);
        observe(&mut agent,json!({"type":"message_start","message":next}));
        observe(&mut agent,json!({"type":"message_update","assistantMessageEvent":{"type":"text_delta","contentIndex":0,"delta":" delta"}}));
        assert!(rows(&agent,"message").iter().any(|v|v["content"][0]["text"]=="new delta"));bounded(&agent);
    }
}
#[test]
fn relay74_core_reconnect_preserves_the_same_native_message_draft(){
    let mut agent=make();observe(&mut agent,json!({"type":"message_start","message":message(json!([{"type":"text","text":"before"}]))}));
    let epoch=agent.epoch().to_owned();let position=rows(&agent,"message")[0]["position"].clone();
    // Exact core re-registration hook in main.rs; the native Pi process/stream did not restart.
    agent.cancel_requests("reconnect_not_verifiable");assert!(agent.native_draft_stats().is_some());
    observe(&mut agent,json!({"type":"message_update","assistantMessageEvent":{"type":"text_delta","contentIndex":0,"delta":" after reconnect"}}));
    assert_eq!(agent.epoch(),epoch);let values=rows(&agent,"message");assert_eq!(values.len(),1);
    assert_eq!(values[0]["position"],position);assert_eq!(values[0]["content"][0]["text"],"before after reconnect");
    assert_eq!(agent.native_draft_stats().unwrap().1,1);bounded(&agent);
}
#[test]
fn relay74_metadata_only_notice_suffix_reserves_exact_encoded_boundary(){
    for unit in ["x", "\u{0}", "\"", "\n"]{
        let mut agent=make();
        let empty=json!({"position":1,"text":"","incomplete":["content"]});
        let wrapper=vqro::limits::encoded_bytes(&json!({"type":"text","text":""}));
        let available=state::ENTITY_BYTES-vqro::limits::encoded_bytes(&empty)-wrapper;
        let unit_cost=vqro::limits::encoded_bytes(&json!(unit))-2;
        let source=unit.repeat(available/unit_cost)+&"x".repeat(available%unit_cost);
        observe(&mut agent,json!({"type":"extension_ui_request","id":"boundary","method":"notify","message":source,"notifyType":"x".repeat(3000)}));
        let notices=rows(&agent,"notice");assert_eq!(notices.len(),1,"boundary notice was dropped for {unit:?}");
        assert!(vqro::limits::encoded_bytes(&notices[0])<=state::ENTITY_BYTES);
        assert!(notices[0]["text"].as_str().unwrap().starts_with(unit));
        assert!(notices[0]["text"].as_str().unwrap().contains("Additional native details are not shown here; see Pi."));bounded(&agent);
    }
}
#[test]
fn relay74_bounded_journal_with_repeated_large_messages(){
    let mut agent=make();for n in 0..40{let mut msg=r212();msg["timestamp"]=json!(n);observe(&mut agent,json!({"type":"message_end","message":msg}));bounded(&agent);}
    assert_r212(&{let mut value=rows(&agent,"message").last().unwrap().clone();value["native"]["timestamp"]=json!(1000);value});
}
#[test]
fn relay74_no_old_bound_jargon_in_bridge_sources(){
    let phrase=["declared entity", " bound"].concat();
    for file in [include_str!("../src/bin/vqro-bridge-pi/state.rs"),include_str!("../src/bin/vqro-bridge-pi/history.rs")]{assert!(!file.contains(&phrase));}
}
#[test]
fn relay74_deltas_after_thinking_limit_keep_current_message_and_following_call(){
    let mut agent=make();observe(&mut agent,json!({"type":"message_start","message":{"role":"assistant","timestamp":1000,"content":[]}}));
    observe(&mut agent,json!({"type":"message_update","assistantMessageEvent":{"type":"thinking_start","contentIndex":0}}));
    for _ in 0..20{observe(&mut agent,json!({"type":"message_update","assistantMessageEvent":{"type":"thinking_delta","contentIndex":0,"delta":"x".repeat(8192)}}));}
    observe(&mut agent,json!({"type":"message_update","assistantMessageEvent":{"type":"toolcall_start","contentIndex":1,"id":"call0","toolName":"read"}}));
    observe(&mut agent,json!({"type":"message_update","assistantMessageEvent":{"type":"toolcall_end","contentIndex":1,"toolCall":call(0,json!({"path":"fixture"}))}}));
    let value=&rows(&agent,"message")[0];assert_eq!(value["content"][1],call(0,json!({"path":"fixture"})));assert_eq!(value["native"]["timestamp"],1000);
    whole_thinking::assert_text(&agent.journal.snapshot(),&"x".repeat(163840));bounded(&agent);
}
