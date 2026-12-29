//! Private native subprocess/real SDK component tests. No live core, agent or model.
use super::*;
#[path="../../../tests/support/frame_metadata.rs"] mod frame_metadata;
use tokio::io::{AsyncBufReadExt,AsyncWriteExt,BufReader,DuplexStream,ReadHalf,WriteHalf};
#[test]
fn relay170_core_liveness_failures_never_authorize_native_termination(){
    for remote in [false,true] {
        for kind in ["unavailable","timeout"] {
            let mut error=ProviderError::new(kind,"Core cannot currently serve registration");error.remote=remote;
            assert!(!definitive(&error),"{kind}, remote={remote}: availability is not a native end/refusal");
        }
    }
}
#[test]
fn relay170_remote_identity_io_is_not_a_native_refusal(){
    let mut error=ProviderError::new("io","identity persistence failed");error.remote=true;
    assert!(!definitive(&error),"hard remote io must reconnect without replacing Pi");
}
#[test]
fn relay170_existing_safe_mode_and_uncertain_durability_exceptions_remain(){
    let mut uncertain=ProviderError::new("durability_unconfirmed","adopted; durability unknown");uncertain.remote=true;
    assert!(!definitive(&uncertain));
    let mut safe=ProviderError::new("forbidden","safe mode").with_data(json!({"reason":"safe_mode"}));safe.remote=true;
    assert!(!definitive(&safe));
}
#[test]
fn relay170_genuine_refusals_and_local_protocol_failures_still_end_cleanly(){
    for kind in ["forbidden","invalid","unsupported","conflict","not_found"] {
        let mut error=ProviderError::new(kind,"definitive refusal");error.remote=true;
        assert!(definitive(&error),"remote {kind} remains definitive");
    }
    let mut revoked=ProviderError::new("forbidden","revoked").with_data(json!({"reason":"revoked"}));revoked.remote=true;
    assert!(definitive(&revoked));
    for kind in ["io","invalid","protocol"] {assert!(definitive(&ProviderError::new(kind,"local failure")));}
}
#[test]
fn relay170_reconnect_notice_is_bounded_visible_and_resets_on_recovery(){
    let mut notice=ReconnectNotice::default();
    assert!(!notice.failed());assert!(!notice.failed());assert!(notice.failed());
    for _ in 0..128 {assert!(!notice.failed(),"one plain warning per outage, not a hot log loop");}
    assert!(notice.restored());assert!(!notice.restored());
    assert!(!notice.failed());assert!(!notice.failed());assert!(notice.failed());
}
#[test]
fn relay170_native_identity_never_uses_an_unknown_or_pending_session(){
    let mut agent=Agent::new("fixture".into(),admission::Signals::new());
    assert!(native_identity(&agent).is_none());
    agent.session=Some(json!({"id":"private-session","native":{"file":"/private/file"}}));
    let pin=native_identity(&agent).unwrap();
    assert_eq!(pin.session,"private-session");assert_eq!(pin.file.as_deref(),Some("/private/file"));
    agent.session_pending=true;assert!(native_identity(&agent).is_none());
    agent.session_pending=false;agent.session.as_mut().unwrap()["id"]=json!("changed");
    assert_ne!(native_identity(&agent).as_ref(),Some(&pin));
}
#[test]
fn startup_prewrite_reason_survives_the_async_receipt_without_relabelling_unknown(){
    let message="Not sent: Pi was still starting. Send again.";
    let result=Err(native::Error{kind:"starting",message:message.into(),may_have_acted:false});
    let value=send_receipt(&json!({"delivery":"first"}),"n6",&result);
    assert_eq!(value["stage"],"rejected");assert_eq!(value["error"],json!({"kind":"starting","message":message,"source":"adapter"}));
    let unknown=Err(native::Error{kind:"timeout",message:"private native detail".into(),may_have_acted:true});
    let value=send_receipt(&json!({"delivery":"first"}),"n6",&unknown);
    assert_eq!(value["stage"],"unknown");assert!(value.get("error").is_none(),"never promise not-sent for an already-started write");
}
fn relay114_observe(agent:&mut Agent,record:Value){
    let event=native::Event::Record(record);agent.signals.observe(&event);agent.observe(&event);
}
// Pi1.5.2 AgentSession.compact emits these manual event names and reason fields.
#[test]
fn relay126_manual_compaction_reports_known_work_during_pending_command(){
    let mut agent=Agent::new("fixture".into(),admission::Signals::new());
    relay114_observe(&mut agent,json!({"type":"response","command":"get_state","success":true,
        "data":{"sessionId":"fixture","isStreaming":false,"isCompacting":false,"pendingMessageCount":0}}));
    agent.configuration_pending(true);
    relay114_observe(&mut agent,json!({"type":"compaction_start","reason":"manual"}));
    assert_eq!(agent.signals.current().compacting,Some(true));
    assert_eq!(agent.state(),"running","positive native compaction is not unknown configuration work");
    assert_eq!(agent.facts("fixture",".")["status"]["state"],"working");
    relay114_observe(&mut agent,json!({"type":"compaction_end","reason":"manual","result":{
        "summary":"Local summary","firstKeptEntryId":"entry","tokensBefore":1024},"aborted":false,"willRetry":false}));
    assert_eq!(agent.signals.current().compacting,Some(false));
}
#[test]
fn relay126_manual_failure_and_legacy_auto_end_clear_compacting(){
    for (start,end) in [("compaction_start","compaction_end"),("auto_compaction_start","auto_compaction_end")]{
        let mut agent=Agent::new("fixture".into(),admission::Signals::new());
        relay114_observe(&mut agent,json!({"type":"response","command":"get_state","success":true,
            "data":{"isStreaming":false,"isCompacting":false}}));
        relay114_observe(&mut agent,json!({"type":start,"reason":"manual"}));
        assert_eq!(agent.state(),"running");
        relay114_observe(&mut agent,json!({"type":end,"reason":"manual","aborted":false,
            "willRetry":false,"errorMessage":"Compaction failed: Nothing to compact (session too small)"}));
        assert_eq!(agent.signals.current().compacting,Some(false));
        assert_eq!(agent.state(),"idle");
    }
}
#[test]
fn relay126_command_progress_is_manual_scoped_and_terminal_result_is_not_overwritten(){
    let mut agent=Agent::new("fixture".into(),admission::Signals::new());
    relay114_observe(&mut agent,json!({"type":"response","command":"get_state","success":true,"data":{"isStreaming":false,"isCompacting":false}}));
    let epoch=agent.epoch().to_owned();agent.configuration_pending(true);agent.begin_command("compact","command-private",&epoch);
    relay114_observe(&mut agent,json!({"type":"auto_compaction_start","reason":"threshold"}));
    assert_eq!(agent.journal.entity("_control","command-private").unwrap().1["phase"],"dispatched","unrelated automatic work is not this manual command");
    relay114_observe(&mut agent,json!({"type":"auto_compaction_end","reason":"threshold"}));
    relay114_observe(&mut agent,json!({"type":"compaction_start","reason":"manual"}));
    assert_eq!(agent.journal.entity("_control","command-private").unwrap().1["phase"],"running");
    relay114_observe(&mut agent,json!({"type":"compaction_end","reason":"manual","result":{"summary":"Summary","firstKeptEntryId":"entry","tokensBefore":1024},"aborted":false}));
    assert_eq!(agent.state(),"running","the positively observed command is finishing its result/readback");
    assert_eq!(agent.journal.entity("_control","command-private").unwrap().1["phase"],"finishing");
    agent.control_result("command-private",json!({"command":"compact","source_epoch":epoch,"native_success":true}));
    relay114_observe(&mut agent,json!({"type":"compaction_end","reason":"manual","aborted":false}));
    assert_eq!(agent.journal.entity("_control","command-private").unwrap().1["native_success"],true,"late progress cannot erase the command response");
    let lost=native::Event::ProtocolError("private transport loss".into());agent.signals.observe(&lost);agent.observe(&lost);
    assert_eq!(agent.journal.entity("_control","command-private").unwrap().1["native_success"],true,"later transport loss cannot erase a witnessed result");
    assert_eq!(agent.state(),"unknown");
}
#[test]
fn relay126_lost_native_evidence_stops_reporting_unconfirmed_command_as_compacting(){
    let mut agent=Agent::new("fixture".into(),admission::Signals::new());
    relay114_observe(&mut agent,json!({"type":"response","command":"get_state","success":true,"data":{"isStreaming":false,"isCompacting":false}}));
    let epoch=agent.epoch().to_owned();agent.configuration_pending(true);agent.begin_command("compact","command-private",&epoch);
    relay114_observe(&mut agent,json!({"type":"compaction_start","reason":"manual"}));
    relay114_observe(&mut agent,json!({"type":"native_record_omitted","record_type":"future_event","bytes":1067552,"limit":1048576}));
    assert_eq!(agent.state(),"unknown");
    let result=agent.journal.entity("_control","command-private").unwrap().1;
    assert_eq!(result["outcome"],"unknown");assert_eq!(result["source_epoch"],epoch);
    assert!(result["error"]["message"].as_str().unwrap().contains("check Pi"));
}
#[test]
fn relay126_reporting_deadline_is_not_revoked_by_progress_or_applied_after_a_result(){
    let mut agent=Agent::new("fixture".into(),admission::Signals::new());let epoch=agent.epoch().to_owned();
    agent.begin_command("compact","command-private",&epoch);
    relay114_observe(&mut agent,json!({"type":"compaction_start","reason":"manual"}));
    agent.command_reporting_deadline("compact","command-private",&epoch);
    relay114_observe(&mut agent,json!({"type":"compaction_end","reason":"manual","aborted":false}));
    assert_eq!(agent.journal.entity("_control","command-private").unwrap().1["reporting_deadline"],true);
    agent.control_result("command-private",json!({"command":"compact","source_epoch":epoch,"native_success":true}));
    agent.command_reporting_deadline("compact","command-private",&epoch);
    assert_eq!(agent.journal.entity("_control","command-private").unwrap().1["native_success"],true);
}
#[test]
fn stop_report_keeps_native_death_observation_distinct_from_failed_wait(){
    let covers = [json!("foreground"), json!("queued")];
    let lost = native::Exit {code:None,success:false,observed:false};
    let signal = native::Exit {code:None,success:false,observed:true};
    assert_eq!(stop_report(&covers,Some(&lost))["exit"]["observed"],false);
    assert_eq!(stop_report(&covers,Some(&lost))["exit"]["signal"],false);
    assert_eq!(stop_report(&covers,Some(&signal))["exit"]["observed"],true);
    assert_eq!(stop_report(&covers,Some(&signal))["exit"]["signal"],true);
    assert!(stop_report(&covers,None)["exit"].is_null());
}
#[test]
fn relay129_aggregate_is_display_silent_but_keeps_turn_recovery(){
    let mut agent=Agent::new("fixture".into(),admission::Signals::new());
    relay114_observe(&mut agent,json!({"type":"response","command":"get_state","success":true,
        "data":{"isStreaming":false,"isCompacting":false}}));
    relay114_observe(&mut agent,json!({"type":"agent_start"}));
    let run=agent.run.clone().unwrap();
    // Only a native message stop reason, not the omitted aggregate, names the completion.
    relay114_observe(&mut agent,json!({"type":"message_end","message":{"role":"assistant","content":"before","stopReason":"stop"}}));
    relay114_observe(&mut agent,json!({"type":"native_record_omitted","record_type":"agent_end","bytes":1203630,"limit":1048576}));
    assert!(agent.journal.entity("notice","native-record-size").is_none(),"a duplicate aggregate is not a missing conversation item");
    assert_eq!(agent.run.as_deref(),Some(run.as_str()));
    assert_eq!(agent.state(),"running");
    relay114_observe(&mut agent,json!({"type":"agent_settled","aborted":false}));
    assert_eq!(agent.state(),"idle");
    assert_eq!(agent.completion.as_ref().unwrap()["id"],run);
    assert_eq!(agent.completion.as_ref().unwrap()["reason"],"end_turn");
}
#[test]
fn relay129_aggregate_does_not_increment_a_real_content_loss_notice(){
    let mut agent=Agent::new("fixture".into(),admission::Signals::new());
    relay114_observe(&mut agent,json!({"type":"native_record_omitted","record_type":"tool_execution_end","bytes":1153433,"limit":1048576,
        "retained":{"type":"tool_execution_end","toolCallId":"large-tool","toolName":"read","result":{"content":[{"type":"text","text":"kept"}]}}}));
    let before=agent.journal.entity("notice","native-record-size").unwrap().1.clone();
    relay114_observe(&mut agent,json!({"type":"native_record_omitted","record_type":"agent_end","bytes":2400000,"limit":1048576}));
    assert_eq!(agent.journal.entity("notice","native-record-size").unwrap().1,&before);
}
#[test]
fn relay129_native_tool_omissions_do_not_inject_prose_into_output(){
    use vqro::native_process::Codec;
    for kind in ["tool_execution_update","tool_execution_end","message_end"]{
        let mut agent=Agent::new("fixture".into(),admission::Signals::new());
        let body="x".repeat(1100000);
        let wire=if kind=="message_end"{format!(r#"{{"type":"{kind}","message":{{"role":"toolResult","toolCallId":"large-tool","toolName":"read","content":[{{"type":"text","text":"KEPT-TOOL-{body}"}}]}}}}"#)}
            else{format!(r#"{{"type":"{kind}","toolCallId":"large-tool","toolName":"read","result":{{"content":[{{"type":"text","text":"KEPT-TOOL-{body}"}}]}}}}"#)}.into_bytes();
        let omission=native::PiCodec.oversized_record(&wire[..native::MAX_RECORD],wire.len() as u64).unwrap();
        relay114_observe(&mut agent,omission.record);
        let snapshot=String::from_utf8(agent.journal.snapshot()).unwrap();
        let tools:Vec<Value>=snapshot.lines().map(|line|serde_json::from_str::<Value>(line).unwrap()).filter(|row|row["kind"]=="tool").collect();
        assert_eq!(tools.len(),1,"{kind}");
        assert_eq!(tools[0]["value"]["native"]["record_bytes"],wire.len() as u64);
        let body=tools[0]["value"]["content"].to_string();
        assert!(body.contains("KEPT-TOOL"),"{kind}");
        assert!(!body.contains("_display_note") && !body.contains("in Pi"),"only structured tool size belongs in the row: {kind}");
    }
}
#[test]
fn relay129_oversized_assistant_has_exactly_one_short_cut_marker(){
    use vqro::native_process::Codec;
    let body="x".repeat(1100000);
    let wire=format!(r#"{{"type":"message_end","message":{{"role":"assistant","timestamp":1,"content":[{{"type":"text","text":"KEPT-REPLY-{body}"}}]}}}}"#).into_bytes();
    let omission=native::PiCodec.oversized_record(&wire[..native::MAX_RECORD],wire.len() as u64).unwrap();
    let mut agent=Agent::new("fixture".into(),admission::Signals::new());relay114_observe(&mut agent,omission.record);
    let snapshot=String::from_utf8(agent.journal.snapshot()).unwrap();
    let message=snapshot.lines().map(|line|serde_json::from_str::<Value>(line).unwrap()).find(|row|row["kind"]=="message").unwrap();
    let content=message["value"]["content"].as_array().unwrap();
    assert!(content.iter().any(|part|part["text"].as_str().is_some_and(|text|text.starts_with("KEPT-REPLY"))));
    let notes:Vec<_>=content.iter().filter(|part|part["_display_note"]==true).collect();
    assert_eq!(notes.len(),1);
    assert_eq!(notes[0]["text"],"Reply continues in Pi");
    assert!(!message["value"]["content"].to_string().contains("record bytes"));
}
#[test]
fn relay129_metadata_only_record_loss_does_not_claim_reply_text_missing(){
    use vqro::native_process::Codec;
    let metadata="x".repeat(1100000);
    let wire=format!(r#"{{"type":"message_end","message":{{"role":"assistant","content":[{{"type":"text","text":"COMPLETE SMALL REPLY"}}],"extra":"{metadata}"}}}}"#).into_bytes();
    let omission=native::PiCodec.oversized_record(&wire[..native::MAX_RECORD],wire.len() as u64).unwrap();
    let mut agent=Agent::new("fixture".into(),admission::Signals::new());relay114_observe(&mut agent,omission.record);
    let snapshot=String::from_utf8(agent.journal.snapshot()).unwrap();
    let message=snapshot.lines().map(|line|serde_json::from_str::<Value>(line).unwrap()).find(|row|row["kind"]=="message").unwrap();
    assert_eq!(message["value"]["content"],json!([{"type":"text","text":"COMPLETE SMALL REPLY"}]));
    assert!(!message["value"].to_string().contains("Reply continues in Pi"));
}
#[test]
fn saved_session_fence_survives_get_state_and_view_reload(){
    let mut agent=Agent::new("saved-fixture".into(),admission::Signals::new());
    let metadata=json!({"type":"response","command":"get_state","success":true,"data":{"sessionId":"s","sessionFile":"/saved","isStreaming":false,"isCompacting":false}});
    relay114_observe(&mut agent,metadata.clone());
    for state in ["stale","current"]{
        let status=json!({"v":1,"session":"s","file":"/saved","state":state,"reason":"saved_records_not_loaded","queued_before_change":0});
        relay114_observe(&mut agent,json!({"type":"extension_ui_request","method":"setStatus","statusKey":state::saved_facts::KEY,"statusText":status.to_string()}));
        relay114_observe(&mut agent,metadata.clone());
        assert!(saved_session::fenced(agent.saved_session.as_ref()));
    }
    let epoch=agent.epoch().to_string();
    agent.saved_history_snapshot(&json!({"messages":[{"role":"user","content":"new saved text"}]}),Some(0));
    assert_eq!(agent.epoch(),epoch);assert!(saved_session::fenced(agent.saved_session.as_ref()));
    assert!(agent.transcript().to_string().contains("new saved text"));
    assert!(agent.transcript().to_string().contains("view only"));
    agent.saved_history_snapshot(&json!({"messages":[{"role":"user","content":"older".repeat(10000)},
        {"role":"user","content":"LATEST-SAVED-RECORD"}]}),None);
    assert!(agent.transcript().to_string().contains("LATEST-SAVED-RECORD"),"bounded projection keeps newest saved records first");
    assert!(saved_session::fenced(agent.saved_session.as_ref()));
}
#[test]
fn saved_session_old_binding_status_has_no_authority(){
    let mut agent=Agent::new("saved-fixture".into(),admission::Signals::new());
    relay114_observe(&mut agent,json!({"type":"response","command":"get_state","success":true,"data":{"sessionId":"new","sessionFile":"/new"}}));
    let status=json!({"v":1,"session":"old","file":"/old","state":"stale","reason":"saved_records_not_loaded"});
    relay114_observe(&mut agent,json!({"type":"extension_ui_request","method":"setStatus","statusKey":state::saved_facts::KEY,"statusText":status.to_string()}));
    assert!(agent.saved_session.is_none());
}
#[test]
fn relay114_unknown_activity_has_no_coarse_working_status(){
    let agent=Agent::new("fixture".into(),admission::Signals::new());
    let facts=agent.facts("fixture",".");
    assert_eq!(facts["data"]["agent"]["state"],"unknown");
    assert!(facts["status"].is_null(),"unknown native activity must never claim working");
}
#[test]
fn relay114_known_content_omission_preserves_run_until_real_settlement(){
    let mut agent=Agent::new("fixture".into(),admission::Signals::new());
    relay114_observe(&mut agent,json!({"type":"response","command":"get_state","success":true,
        "data":{"sessionId":"fixture","isStreaming":false,"isCompacting":false}}));
    relay114_observe(&mut agent,json!({"type":"agent_start"}));
    let run=agent.run.clone().unwrap();
    relay114_observe(&mut agent,json!({"type":"message_end","message":{"role":"assistant","content":"before","stopReason":"stop"}}));
    relay114_observe(&mut agent,json!({"type":"native_record_omitted","record_type":"agent_end","bytes":1067552,"limit":1048576}));
    assert_eq!(agent.run.as_deref(),Some(run.as_str()));
    assert_eq!(agent.state(),"running","an aggregate type alone is not settlement");
    assert!(agent.completion.is_none());
    relay114_observe(&mut agent,json!({"type":"agent_settled","aborted":false}));
    assert_eq!(agent.state(),"idle");
    assert_eq!(agent.completion.as_ref().unwrap()["id"],run);
    assert_eq!(agent.completion.as_ref().unwrap()["reason"],"end_turn");
}
#[test]
fn relay114_five_megabyte_aggregate_recovers_status_with_either_type_key_order(){
    use vqro::native_process::Codec;
    let body="x".repeat(5*1024*1024);
    for type_first in [true,false]{
        let wire=if type_first{format!(r#"{{"type":"agent_end","id":"end-5mb","messages":[{{"role":"assistant","content":"{body}"}}]}}"#)}
            else{format!(r#"{{"id":"end-5mb","messages":[{{"role":"assistant","content":"{body}"}}],"type":"agent_end"}}"#)};
        let omission=native::PiCodec.oversized_record(&wire.as_bytes()[..native::MAX_RECORD],wire.len() as u64).unwrap();
        assert!(wire.len()>5*1024*1024);
        assert_eq!(omission.record["bytes"],wire.len() as u64);
        assert_eq!(omission.record["retained"]["id"],"end-5mb");
        assert!(omission.record["retained"].get("messages").is_none(),"aggregate body is never materialised");
        assert!(serde_json::to_vec(&omission.record).unwrap().len()<4096);
        assert_eq!(omission.record["record_type"].as_str(),type_first.then_some("agent_end"));
        let mut agent=Agent::new("fixture".into(),admission::Signals::new());
        let state=json!({"type":"response","command":"get_state","success":true,
            "data":{"sessionId":"fixture","isStreaming":false,"isCompacting":false}});
        relay114_observe(&mut agent,state.clone());relay114_observe(&mut agent,json!({"type":"agent_start"}));
        let run=agent.run.clone().unwrap();
        relay114_observe(&mut agent,json!({"type":"message_end","message":{"role":"assistant","content":"before","stopReason":"stop"}}));
        relay114_observe(&mut agent,omission.record);
        assert_eq!(agent.state(),if type_first{"running"}else{"unknown"});
        assert!(agent.completion.is_none(),"aggregate type alone never proves settlement");
        relay114_observe(&mut agent,json!({"type":"agent_settled","aborted":false}));
        if type_first{
            assert_eq!(agent.state(),"idle");assert_eq!(agent.completion.as_ref().unwrap()["id"],run);
            assert_eq!(agent.completion.as_ref().unwrap()["reason"],"end_turn");
        }else{
            assert!(agent.run.is_none());assert_eq!(agent.state(),"unknown");
            assert!(agent.facts("fixture",".")["status"].is_null());
        }
        relay114_observe(&mut agent,state);
        assert_eq!(agent.state(),"idle");assert_eq!(agent.facts("fixture",".")["status"]["state"],"idle");
        if !type_first{assert!(agent.completion.is_none());assert!(agent.facts("fixture",".")["data"]["agent"]["settled"].is_null(),"fresh state must not invent lost completion");}
    }
}
#[test]
fn relay114_oversized_tool_keeps_its_row_preview_size_and_unknown_result(){
    let mut agent=Agent::new("fixture".into(),admission::Signals::new());
    relay114_observe(&mut agent,json!({"type":"response","command":"get_state","success":true,"data":{"isStreaming":false,"isCompacting":false}}));
    relay114_observe(&mut agent,json!({"type":"agent_start"}));
    relay114_observe(&mut agent,json!({"type":"tool_execution_start","toolCallId":"call-7","toolName":"read","args":{"path":"fixture"}}));
    relay114_observe(&mut agent,json!({"type":"native_record_omitted","record_type":"tool_execution_end","bytes":1067552,"limit":1048576,
        "retained":{"type":"tool_execution_end","toolCallId":"call-7","toolName":"read","result":{"content":[{"type":"text","text":"BEGIN preview"}]}}}));
    let rows=String::from_utf8(agent.journal.snapshot()).unwrap();
    let tool=rows.lines().map(|line|serde_json::from_str::<Value>(line).unwrap()).find(|row|row["kind"]=="tool").unwrap();
    assert_eq!(tool["value"]["native"]["toolCallId"],"call-7");
    assert_eq!(tool["value"]["native"]["record_bytes"],1067552);
    assert_eq!(tool["value"]["status"],"unknown","unseen isError is not success");
    assert!(tool["value"]["content"].to_string().contains("BEGIN preview"));
    assert!(!tool["value"]["content"].to_string().contains("_display_note"),"tool omission size is structured row metadata, not output prose");
    let notice=agent.journal.entity("notice","native-record-size").unwrap().1;
    assert_eq!(notice["display_hint"],"status");assert_eq!(notice["native"]["count"],1);
    relay114_observe(&mut agent,json!({"type":"agent_settled"}));assert_eq!(agent.state(),"idle");
}
#[test]
fn relay114_oversized_tool_message_does_not_duplicate_an_already_completed_call(){
    let mut agent=Agent::new("fixture".into(),admission::Signals::new());
    relay114_observe(&mut agent,json!({"type":"tool_execution_start","toolCallId":"call-7","toolName":"read","args":{}}));
    relay114_observe(&mut agent,json!({"type":"tool_execution_end","toolCallId":"call-7","toolName":"read","isError":false,
        "result":{"content":[{"type":"text","text":"Already complete output"}]}}));
    relay114_observe(&mut agent,json!({"type":"native_record_omitted","record_type":"message_end","bytes":1067552,"limit":1048576,
        "retained":{"type":"message_end","message":{"role":"toolResult","toolCallId":"call-7","toolName":"read",
            "content":[{"type":"text","text":"Less complete repeated preview"}]}}}));
    let rows=String::from_utf8(agent.journal.snapshot()).unwrap();
    let tools:Vec<Value>=rows.lines().map(|line|serde_json::from_str::<Value>(line).unwrap()).filter(|row|row["kind"]=="tool").collect();
    assert_eq!(tools.len(),1,"a repeated native tool message is not a new call");
    assert_eq!(tools[0]["value"]["status"],"completed");
    assert!(tools[0]["value"]["content"].to_string().contains("Already complete output"));
    assert_eq!(tools[0]["value"]["native"]["record_bytes"],1067552);
}
#[test]
fn relay114_fallback_size_notice_is_a_collapsed_status_item_not_reply_warning(){
    let notice=json!({"display_hint":"status","text":"1 item too large","severity":"warn",
        "native":{"kind":"oversized_record","count":1,"bytes":1067552,"limit":1048576}});
    let content=panel::transcript(vec![("notice",&notice)],true);
    assert_eq!(content["items"][0]["display_hint"],"status");
    assert_eq!(content["items"][0]["expanded"],false);
    assert_eq!(content["items"][0]["children"][0]["style"],"dim");
}
#[test]
fn relay126_normal_compaction_notice_is_not_an_oversized_record_and_has_real_details(){
    let mut agent=Agent::new("fixture".into(),admission::Signals::new());
    relay114_observe(&mut agent,json!({"type":"compaction_start","reason":"manual"}));
    let content=agent.transcript();assert!(content.to_string().contains("Compacting"));
    assert!(!content.to_string().contains("too large"));
    relay114_observe(&mut agent,json!({"type":"compaction_end","reason":"manual","aborted":false,"errorMessage":"Compaction failed: private fixture reason"}));
    let value=agent.journal.entity("notice","native-compaction").unwrap().1;
    assert!(value["text"].as_str().unwrap().contains("private fixture reason"));
    let content=agent.transcript();let row=content["items"].as_array().unwrap().iter().find(|row|row["text"].as_str().is_some_and(|s|s.contains("private fixture reason"))).unwrap();
    assert_eq!(row["children"][0]["text"],"Details");assert_eq!(row["children"][0]["expanded"],false);
    let oversized=json!({"display_hint":"status","text":"1 item too large","native":{"kind":"oversized_record","count":1,"bytes":1067552,"limit":1048576}});
    let mixed=panel::transcript(vec![("notice",&oversized),("notice",value)],false).to_string();
    assert!(mixed.contains("too large") && mixed.contains("private fixture reason"));
    assert_eq!(mixed.matches("pi:bridge:oversized-record").count(),1);
}
#[test]
fn relay114_unknown_and_response_omissions_still_revoke_activity(){
    for kind in [Value::Null,json!("response"),json!("future_event")] {
        let mut agent=Agent::new("fixture".into(),admission::Signals::new());
        relay114_observe(&mut agent,json!({"type":"response","command":"get_state","success":true,"data":{"isStreaming":false,"isCompacting":false}}));
        relay114_observe(&mut agent,json!({"type":"agent_start"}));
        relay114_observe(&mut agent,json!({"type":"native_record_omitted","record_type":kind,"bytes":1067552,"limit":1048576}));
        assert!(agent.run.is_none());assert_eq!(agent.state(),"unknown");assert!(agent.facts("fixture",".")["status"].is_null());
        assert!(agent.signals.current().compacting.is_none());
        relay114_observe(&mut agent,json!({"type":"response","command":"get_state","success":true,"data":{"isStreaming":false,"isCompacting":false}}));
        assert_eq!(agent.state(),"idle");assert!(agent.completion.is_none(),"metadata is not a settlement");
    }
}
#[test]
fn full_recorded_model_catalogue_survives_resource_facts_budget(){
    let recorded:Value=serde_json::from_str(include_str!("../../../tests/fixtures/pi_metadata_1.5.2.json")).unwrap();
    let mut agent=Agent::new("fixture".into(),admission::Signals::new());
    for command in ["get_state","get_available_models","get_available_thinking_levels","get_commands"]{
        agent.observe(&native::Event::Record(json!({"type":"response","command":command,"success":true,"data":recorded[command]})));
    }
    let facts=agent.facts("fixture",".");
    let config=facts["data"]["agent"]["config"].as_array().unwrap();
    let model=config.iter().find(|row|row["id"]=="model").expect("full model catalogue must not disappear at the outer facts cap");
    assert_eq!(model["choices"].as_array().unwrap().len(),recorded["get_available_models"]["models"].as_array().unwrap().len());
    assert!(serde_json::to_vec(&facts["data"]).unwrap().len()<60*1024);
}
#[test]
fn review_combined_metadata_keeps_bounded_models_and_exact_disclosure(){
    let recorded:Value=serde_json::from_str(include_str!("../../../tests/fixtures/pi_metadata_1.5.2.json")).unwrap();
    let mut agent=Agent::new("fixture".into(),admission::Signals::new());
    for command in ["get_state","get_available_models"]{agent.observe(&native::Event::Record(json!({"type":"response","command":command,"success":true,"data":recorded[command]})));}
    // Ordinary bounded queue/command pressure, including escaping and non-ASCII bytes.
    agent.queue=Some(json!([{"text":"界\\\"".repeat(4000)}]));
    let commands:Vec<_>=(0..64).map(|n|json!({"name":format!("cmd{n}"),"description":"x".repeat(300)})).collect();
    agent.observe(&native::Event::Record(json!({"type":"response","command":"get_commands","success":true,"data":{"commands":commands}})));
    let facts=agent.facts("fixture",".");
    let model=facts["data"]["agent"]["config"].as_array().unwrap().iter().find(|row|row["id"]=="model").expect("retain the model and omission notice");
    let shown=model["choices"].as_array().unwrap().len();let total=recorded["get_available_models"]["models"].as_array().unwrap().len();
    assert!(shown<total);assert!(model["description"].as_str().unwrap().contains(&format!("{} more models not shown",total-shown)));
    assert!(super::configuration::facts_bytes(&facts["data"])<=super::configuration::MAX_FACTS_BYTES);
}
#[test]
fn review_named_account_qualifies_other_providers_without_hiding_them(){
    let mut agent=Agent::new("fixture".into(),admission::Signals::new());
    agent.account=Some(json!({"id":"named"}));agent.account_model_provider=Some("named-alias".into());
    agent.observe(&native::Event::Record(json!({"type":"response","command":"get_state","success":true,"data":{"model":{"provider":"named-alias","id":"allowed"}}})));
    agent.observe(&native::Event::Record(json!({"type":"response","command":"get_available_models","success":true,"data":{"models":[{"provider":"named-alias","id":"allowed"},{"provider":"other","id":"offered"}]}})));
    let facts=agent.facts("fixture",".");let model=&facts["data"]["agent"]["config"][0];
    assert_eq!(model["choices"].as_array().unwrap().len(),2);
    assert_eq!(model["choices"][1]["status"],"not_usable_with_account");
}
#[test]
fn live_custom_hidden_absent_and_non_boolean_display_never_leak(){
    for display in [None,Some(json!(false)),Some(Value::Null),Some(json!("true")),Some(json!(1)),Some(json!({})),Some(json!([]))]{
        let mut agent=Agent::new("fixture".into(),admission::Signals::new());
        let assistant=json!({"role":"assistant","timestamp":100,"content":"before"});
        agent.observe(&native::Event::Record(json!({"type":"message_start","message":assistant})));
        let mut message=json!({"role":"custom","customType":"secret-type","content":"hidden-secret-text","details":{"secret":"hidden-secret-details"},"timestamp":101});
        if let Some(display)=display{message["display"]=display;}
        for kind in ["message_start","message_update","message_end"]{
            agent.observe(&native::Event::Record(json!({"type":kind,"message":message})));
            assert!(!agent.transcript().to_string().contains("hidden-secret"));
            assert!(!String::from_utf8(agent.journal.snapshot()).unwrap().contains("secret"));
        }
        agent.observe(&native::Event::Record(json!({"type":"message_end","message":{"role":"assistant","timestamp":100,"content":"after","stopReason":"stop"}})));
        let (_,value)=agent.journal.entity("message","m1").unwrap();assert_eq!(value["content"][0]["text"],"after");assert_eq!(value["final"],true);
        assert!(agent.journal.entity("message","m2").is_none(),"ignored custom start must not split the next assistant end");
    }
}
#[test]
fn live_custom_display_true_keeps_existing_visible_message_projection(){
    let mut agent=Agent::new("fixture".into(),admission::Signals::new());
    let message=json!({"role":"custom","customType":"fixture","display":true,"content":"visible custom text","timestamp":101});
    for kind in ["message_start","message_end"]{agent.observe(&native::Event::Record(json!({"type":kind,"message":message})));}
    let (_,value)=agent.journal.entity("message","m1").expect("displayed live custom stays a message");
    assert_eq!(value["role"],"custom");assert_eq!(value["content"][0]["text"],"visible custom text");assert_eq!(value["final"],true);
    assert!(agent.transcript().to_string().contains("visible custom text"));assert!(agent.journal.entity("message","m2").is_none());
}
#[test]
fn custom_status_projects_only_allowlisted_fields_live_and_restored(){
    for state in ["out_of_date","unavailable","failed","ok"]{
        let status=json!({"id":"testing","state":state});
        let mut extra=status.clone();extra["private"]=json!("status-secret");
        let details=json!({"vqro_status":extra,"private":"details-secret"});
        let mut row=saved_custom("status",Value::Null,json!(true),json!("visible status"));row["details"]=details.clone();
        let (_root,tail)=saved_custom_history(vec![row]);
        assert_eq!(tail.messages["messages"][0]["details"],json!({"vqro_status":status}));
        let mut agent=Agent::new("fixture".into(),admission::Signals::new());agent.historical_messages(&tail.messages);
        let notice=agent.journal.entity("notice","history1").unwrap().1;
        assert_eq!(notice["vqro_status"],status);assert!(notice.get("details").is_none());
        let message=json!({"role":"custom","display":true,"customType":"fixture","content":"visible status","timestamp":101,"details":details});
        for kind in ["message_start","message_end"]{agent.observe(&native::Event::Record(json!({"type":kind,"message":message})));}
        let live=agent.journal.entity("message","m2").unwrap().1;
        assert_eq!(live["vqro_status"],status);assert_eq!(live["content"][0]["text"],"visible status");
        assert!(live["native"].get("details").is_none());
        let snapshot=String::from_utf8(agent.journal.snapshot()).unwrap();assert!(!snapshot.contains("status-secret"));assert!(!snapshot.contains("details-secret"));
    }
}
#[test]
fn custom_status_boundary_and_display_intent_are_preserved(){
    let status=json!({"id":format!("Az09_.-{}","x".repeat(57)),"state":"out_of_date"});
    let mut details=json!({"vqro_status":status});details["vqro_status"]["ignored"]=json!("x".repeat(4096));
    let mut agent=Agent::new("fixture".into(),admission::Signals::new());
    agent.historical_messages(&json!({"messages":[{"role":"custom","display":true,"content":"text","details":details}]}));
    assert_eq!(agent.journal.entity("notice","history1").unwrap().1["vqro_status"],status);
    for display in [Value::Null,json!(false),json!("true"),json!(1)]{
        let mut row=saved_custom("hidden",Value::Null,display.clone(),json!("hidden"));row["details"]=details.clone();
        let (_root,tail)=saved_custom_history(vec![row]);assert!(tail.messages["messages"].as_array().unwrap().is_empty());
        let message=json!({"role":"custom","display":display,"content":"hidden","details":details});
        agent.historical_messages(&json!({"messages":[message]}));
        for kind in ["message_start","message_update","message_end"]{agent.observe(&native::Event::Record(json!({"type":kind,"message":message})));}
    }
    assert_eq!(agent.journal.len(),2); // startup plus the one displayed historical notice
    // Only custom roles may report this presentation data.
    agent.observe(&native::Event::Record(json!({"type":"message_end","message":{"role":"user","content":"ordinary","details":details}})));
    assert!(agent.journal.entity("message","m2").unwrap().1.get("vqro_status").is_none());
}
#[test]
fn custom_status_invalid_or_oversized_is_absent_live_and_restored(){
    for status in [Value::Null,json!([]),json!({}),json!({"id":"testing"}),json!({"id":"","state":"ok"}),
        json!({"id":"x".repeat(65),"state":"ok"}),json!({"id":"unsafe id","state":"ok"}),json!({"id":"界","state":"ok"}),
        json!({"id":1,"state":"ok"}),json!({"id":"testing","state":"future"}),json!({"id":"testing","state":false})]{
        let details=json!({"vqro_status":status,"private":"details-secret"});
        let mut row=saved_custom("status",Value::Null,json!(true),json!("text"));row["details"]=details.clone();
        let (_root,tail)=saved_custom_history(vec![row]);
        let mut agent=Agent::new("fixture".into(),admission::Signals::new());agent.historical_messages(&tail.messages);
        assert!(agent.journal.entity("notice","history1").unwrap().1.get("vqro_status").is_none());
        agent.observe(&native::Event::Record(json!({"type":"message_end","message":{"role":"custom","display":true,"content":"text","details":details}})));
        let live=agent.journal.entity("message","m2").unwrap().1;
        assert!(live.get("vqro_status").is_none());assert!(live["native"].get("details").is_none());
        assert!(!String::from_utf8(agent.journal.snapshot()).unwrap().contains("details-secret"));
    }
}
fn saved_custom_history(rows:Vec<Value>)->(tempfile::TempDir,history::Tail){
    let root=tempfile::tempdir().unwrap();let file=root.path().join("fixture.jsonl");
    let header=json!({"type":"session","version":3,"id":"custom-fixture"});
    let body=std::iter::once(header).chain(rows).map(|row|format!("{row}\n")).collect::<String>();
    std::fs::write(&file,body).unwrap();
    let tail=history::load(&json!({"sessionFile":file,"sessionId":"custom-fixture"})).unwrap();
    (root,tail)
}
fn saved_message(id:&str,parent:Value,text:&str)->Value{
    json!({"type":"message","id":id,"parentId":parent,"message":{"role":"user","content":text}})
}
fn saved_custom(id:&str,parent:Value,display:Value,content:Value)->Value{
    json!({"type":"custom_message","id":id,"parentId":parent,"customType":"fixture","display":display,"content":content,"details":{"private":"never projected"}})
}
#[test]
fn restored_custom_history_is_ordered_dim_notice_and_strictly_display_true(){
    let mut rows=vec![saved_message("root",Value::Null,"first")];
    let mut parent=json!("root");
    for (n,display) in [json!(false),Value::Null,json!("true"),json!(1),json!({}),json!([])].into_iter().enumerate(){
        let id=format!("hidden{n}");rows.push(saved_custom(&id,parent,display,json!("hidden")));parent=json!(id);
    }
    let mut absent=saved_custom("absent",parent,Value::Null,json!("hidden"));absent.as_object_mut().unwrap().remove("display");rows.push(absent);
    rows.push(saved_custom("shown",json!("absent"),json!(true),json!("extension text")));
    rows.push(saved_custom("abandoned",json!("shown"),json!(true),json!("off chain")));
    rows.push(saved_message("last",json!("shown"),"last"));
    let (_root,tail)=saved_custom_history(rows);
    assert_eq!(tail.omitted,Some(0));assert_eq!(tail.messages["messages"].as_array().unwrap().len(),3);
    let mut agent=Agent::new("fixture".into(),admission::Signals::new());agent.historical_messages(&tail.messages);
    let (_,notice)=agent.journal.entity("notice","history2").expect("displayed custom becomes notice");
    assert_eq!(notice["text"],"[fixture] extension text");assert_eq!(notice["position"],2);
    assert_eq!(notice["historical"],true);assert!(notice.get("details").is_none());assert!(notice.get("native").is_none());
    let transcript=agent.transcript();let visible:Vec<_>=transcript["items"].as_array().unwrap().iter().filter(|row|row["text"].as_str().unwrap().contains("> ")).collect();
    assert_eq!(visible.iter().map(|row|row["text"].as_str().unwrap()).collect::<Vec<_>>(),vec!["user> first","system> [fixture] extension text","user> last"]);
    assert_eq!(visible[1]["style"],"dim");
}
#[test]
fn restored_custom_history_uses_native_default_text_blocks_only(){
    let (_root,tail)=saved_custom_history(vec![saved_custom("blocks",Value::Null,json!(true),json!([
        {"type":"text","text":"one"},{"type":"image","data":"not text"},{"type":"thinking","thinking":"private"},{"type":"text","text":"two"}
    ]))]);
    let mut agent=Agent::new("fixture".into(),admission::Signals::new());agent.historical_messages(&tail.messages);
    let (_,notice)=agent.journal.entity("notice","history1").expect("custom text blocks shown");
    assert_eq!(notice["text"],"[fixture] one\ntwo");
    // Defense in depth: even direct projection of role custom requires boolean true.
    for display in [json!(false),Value::Null,json!("true"),json!(1)]{
        agent.historical_messages(&json!({"messages":[{"role":"custom","customType":"bad","display":display,"content":"must not show"}]}));
    }
    assert!(!agent.transcript().to_string().contains("must not show"));
}
#[test]
fn restored_custom_history_shares_count_bound_without_counting_custom_omissions(){
    for older_standard in [false,true]{
        let mut rows=vec![if older_standard{saved_message("old",Value::Null,"old")}else{saved_custom("old",Value::Null,json!(true),json!("old"))}];
        for n in 0..130{rows.push(saved_custom(&format!("c{n}"),if n==0{json!("old")}else{json!(format!("c{}",n-1))},json!(true),json!(format!("shown {n}"))));}
        let (_root,tail)=saved_custom_history(rows);
        let messages=tail.messages["messages"].as_array().unwrap();assert_eq!(messages.len(),128);
        assert_eq!(messages[0]["content"],"shown 2");assert_eq!(messages[127]["content"],"shown 129");
        assert_eq!(tail.omitted,Some(u64::from(older_standard)),"custom omissions are never earlier messages");
        let mut agent=Agent::new("fixture".into(),admission::Signals::new());agent.historical_messages(&tail.messages);
        if older_standard{agent.historical_notice("1 earlier messages not shown");let notice=agent.journal.entity("notice","history").unwrap().1;assert_eq!(notice["text"],"Earlier messages not shown");assert_eq!(notice["position"],0);assert_eq!(notice["display_hint"],"conversation_gap");assert_eq!(notice["native"]["reason"],"1 earlier messages not shown");}
        assert!(agent.journal.len()<=state::ENTITY_COUNT);
    }
}
#[test]
fn restored_custom_history_shares_byte_window_and_reports_unknown_ancestors(){
    let mut rows=vec![saved_message("old",Value::Null,"outside window")];
    for n in 0..100{rows.push(saved_custom(&format!("c{n}"),if n==0{json!("old")}else{json!(format!("c{}",n-1))},json!(true),json!("x".repeat(8192))));}
    let (_root,tail)=saved_custom_history(rows);let messages=tail.messages["messages"].as_array().unwrap();
    assert!(!messages.is_empty() && messages.len()<100);assert_eq!(tail.omitted,None);
    assert!(!tail.messages.to_string().contains("outside window"));
    let mut agent=Agent::new("fixture".into(),admission::Signals::new());agent.historical_messages(&tail.messages);agent.historical_notice("Earlier messages not shown (history limit)");
    let notice=agent.journal.entity("notice","history").unwrap().1;
    assert_eq!(notice["text"],"Earlier messages not shown");
    assert_eq!(notice["display_hint"],"conversation_gap");
    assert_eq!(notice["native"]["reason"],"Earlier messages not shown (history limit)");
    assert!(agent.journal.len()<=state::ENTITY_COUNT);
    let transcript=agent.transcript();let items=transcript["items"].as_array().unwrap();
    assert!(items.len()<=panel::ROWS+2);assert!(items.iter().filter_map(|row|row["text"].as_str()).map(str::len).sum::<usize>()<=panel::BYTES+512);
}
#[test]
fn restored_custom_history_respects_compaction_without_inflating_omissions(){
    let (_root,tail)=saved_custom_history(vec![saved_message("old",Value::Null,"old"),saved_custom("before",json!("old"),json!(true),json!("pre-compaction")),
        json!({"type":"compaction","id":"cut","parentId":"before"}),saved_custom("after",json!("cut"),json!(true),json!("post-compaction"))]);
    assert_eq!(tail.omitted,Some(1));let messages=tail.messages["messages"].as_array().unwrap();assert_eq!(messages.len(),1);assert_eq!(messages[0]["content"],"post-compaction");
}
#[test]
fn restored_custom_history_entity_and_label_are_bounded(){
    let mut row=saved_custom("huge",Value::Null,json!(true),json!("界\"".repeat(state::ENTITY_BYTES)));row["customType"]=json!("界".repeat(1000));
    let (_root,tail)=saved_custom_history(vec![row]);let mut agent=Agent::new("fixture".into(),admission::Signals::new());agent.historical_messages(&tail.messages);
    let (_,notice)=agent.journal.entity("notice","history1").expect("oversized custom retains bounded notice");
    assert!(vqro::limits::encoded_bytes(notice)<=state::ENTITY_BYTES);
    assert!(notice["text"].as_str().unwrap().starts_with(&format!("[{}] 界\"","界".repeat(64))));
    assert!(notice["text"].as_str().unwrap().contains("Custom message too long to show in full"));
    assert_eq!(notice["incomplete"],json!(["content"]));assert!(agent.incomplete.contains("items"));
}
#[test]
fn configured_account_is_launch_metadata_not_native_auth_state(){
    let mut agent=Agent::new("fixture".into(),admission::Signals::new());
    assert!(agent.facts("fixture","/fake")["data"]["agent"].get("account").is_none());
    let account=json!({"id":"work","label":"Work","kind":"subscription","sources":{"id":"vqro:launcher","label":"vqro:launcher","kind":"vqro:launcher"}});
    agent.account=launcher_account::parse(Some(&account.to_string())).unwrap();
    assert_eq!(agent.facts("fixture","/fake")["data"]["agent"]["account"],account);
    agent.new_session_epoch();
    assert_eq!(agent.facts("fixture","/fake")["data"]["agent"]["account"],account);
    let mut command=tokio::process::Command::new("not-executed");
    native::native_env(&mut command,&HashMap::from([("VQRO_ACCOUNT".into(),account.to_string()),("PI_CODING_AGENT_DIR".into(),"/fake/profile".into())]));
    let env:HashMap<_,_>=command.as_std().get_envs().map(|(k,v)|(k.to_string_lossy().into_owned(),v.map(|v|v.to_string_lossy().into_owned()))).collect();
    assert!(!env.contains_key("VQRO_ACCOUNT"));
    assert_eq!(env["PI_CODING_AGENT_DIR"].as_deref(),Some("/fake/profile"));
}
#[test]
fn stop_reply_preserves_requested_coverage_without_claiming_wider_effects(){
    let covers=vec![json!("foreground")];
    for exit in [None,Some(native::Exit {code:Some(0),success:true,observed:true})]{
        let result=stop_report(&covers,exit.as_ref());assert_eq!(result["covers"],json!(["foreground"]));
        assert_eq!(result["covers_evidence"],"requested");assert_eq!(result["pending"],"unknown");
    }
}
#[test]
fn tool_principal_claim_excludes_workspace_owner_and_unknown_owner_evidence(){
    assert!(agent_tool_principal("p:agent",&json!({"value":"human-owner"})));
    assert!(!agent_tool_principal("human-owner",&json!({"value":"human-owner"})));
    assert!(!agent_tool_principal("owner",&json!({"value":null})));
    assert!(!agent_tool_principal("p:agent",&json!({})));
    let mut agent=Agent::new("fixture".into(),admission::Signals::new());assert!(agent.caps()["agent"].get("tool_principal").is_none());
    assert_eq!(agent.provider_capabilities()["agent"]["tool_principal"],json!(["env"]));agent.tool_principal_env=true;agent.refresh();assert_eq!(agent.caps()["agent"]["tool_principal"],"env");
}
// Same SDK duplex handshake/fence pattern as tests/pi_retirement.rs.
struct Core {r:BufReader<ReadHalf<DuplexStream>>,w:WriteHalf<DuplexStream>,requests:Option<tokio::sync::mpsc::UnboundedReceiver<Request>>}
impl Core {
    async fn recv(&mut self)->Value{let mut line=String::new();assert!(tokio::time::timeout(Duration::from_secs(3),self.r.read_line(&mut line)).await.unwrap().unwrap()>0);serde_json::from_str(&line).unwrap()}
    async fn reply(&mut self,row:&Value,result:Value){self.w.write_all(format!("{}\n",json!({"jsonrpc":"2.0","id":row["id"],"result":result})).as_bytes()).await.unwrap();self.w.flush().await.unwrap();}
}
async fn fixture(root:&std::path::Path,apply:bool)->(Arc<Shared>,Provider,Core){
    let script=format!(r#"import sys,json,time,pathlib
root=pathlib.Path({root})
state={{"sessionId":"fixture","isStreaming":False,"isCompacting":False,"steeringMode":"one-at-a-time","followUpMode":"all"}}
for line in sys.stdin:
 row=json.loads(line)
 with (root/'ledger').open('a') as f:f.write(json.dumps(row)+'\n')
 if row['type']=='set_steering_mode':
  while not (root/'go').exists():time.sleep(.002)
  if {apply}:state['steeringMode']=row['mode']
 if row['type']=='new_session':state['sessionId']='fixture-next'
 if row['type']=='cycle_model':state['model']={{'provider':'p','id':'two','name':'Two','input':['text','image'],'headers':{{'Authorization':'fixture-secret'}}}}
 if row['type']=='get_state':data=state
 elif row['type']=='cycle_model':data={{'model':state['model'],'thinkingLevel':'low'}}
 elif row['type']=='compact':data={{'summary':'Native summary','firstKeptEntryId':'entry','tokensBefore':123}}
 else:data={{}}
 print(json.dumps({{'type':'response','id':row['id'],'command':row['type'],'success':True,'data':data}}),flush=True)
"#,root=json!(root.to_string_lossy()),apply=if apply{"True"}else{"False"});
    fixture_native(root,&["/usr/bin/python3".into(),"-c".into(),script]).await
}
/// The bridge over any native argv (an inline script, or tests/fixtures/fake_pi.py), connected to a duplex core.
async fn fixture_native(root:&std::path::Path,argv:&[String])->(Arc<Shared>,Provider,Core){
    fixture_native_observed(root,argv,None).await
}
async fn fixture_native_observed(root:&std::path::Path,argv:&[String],observed:Option<native::Observe>)->(Arc<Shared>,Provider,Core){
    let signals=admission::Signals::new();let shared=Arc::new(Shared {agent:Mutex::new(Agent::new("instance".into(),signals)),fallback:Default::default(),connected:std::sync::atomic::AtomicBool::new(false),native:OnceLock::new(),starts:OnceLock::new(),changed:Notify::new(),metadata_refresh:Notify::new(),activity_refresh:std::sync::atomic::AtomicBool::new(false),activity_refreshing:std::sync::atomic::AtomicBool::new(false),cwd:root.to_string_lossy().into_owned(),provider_name:"pi-test".into(),instance:"instance".into(),ui_slots:Arc::new(tokio::sync::Semaphore::new(24))});
    let initial=json!({"sessionId":"fixture","isStreaming":false,"isCompacting":false,"steeringMode":"one-at-a-time","followUpMode":"all"});
    {let event=native::Event::Record(json!({"type":"response","command":"get_state","success":true,"data":initial}));let mut agent=shared.agent.lock().unwrap();agent.signals.observe(&event);agent.observe(&event);}
    let weak=Arc::downgrade(&shared);
    let native=Native::spawn(argv,root,&HashMap::new(),Arc::new(move|event|{if let Some(observed)=&observed{observed(event.clone());}if let Some(shared)=weak.upgrade(){let mut agent=shared.agent.lock().unwrap();agent.signals.observe(&event);agent.observe(&event);drop(agent);shared.wake();}})).await.unwrap();shared.starts.set(Starts::new(native.clone(),shared.agent.lock().unwrap().signals.clone())).ok().unwrap();shared.native.set(native).ok().unwrap();
    let (a,b)=tokio::io::duplex(65536);let (r,w)=tokio::io::split(b);let mut core=Core {r:BufReader::new(r),w,requests:None};
    let config=Config::new("pi-test","instance",shared.agent.lock().unwrap().provider_capabilities());let connect=tokio::spawn(Provider::connect(a,config));
    let hello=core.recv().await;core.reply(&hello,json!({"server":"fixture"})).await;let register=core.recv().await;core.reply(&register,json!({"generation":1})).await;
    let (provider,requests)=connect.await.unwrap().unwrap();core.requests=Some(requests);let p=provider.clone();let facts=shared.facts("pi-test");let sync=tokio::spawn(async move{p.full_sync(vec![facts]).await});let request=core.recv().await;core.reply(&request,json!({})).await;sync.await.unwrap().unwrap();
    (shared,provider,core)
}
async fn dispose(shared:&Shared,provider:&Provider){let native=shared.native.get().unwrap();native.stop();tokio::time::timeout(Duration::from_secs(2),native.exited()).await.unwrap();provider.close();}
#[test]
fn native_launch_incarnation_is_opaque_stable_and_independent_of_provider_instance(){
    let first=Agent::new("same-caller-instance".into(),admission::Signals::new());
    let incarnation=first.facts("provider","/fixture")["incarnation"].as_str().unwrap().to_owned();
    assert!(!incarnation.is_empty(),"published native launch identity must not be empty");
    assert!(incarnation.len()<=256);
    assert_ne!(incarnation,"same-caller-instance");
    assert_eq!(first.facts("reconnected-provider","/fixture")["incarnation"],incarnation);
    let next=Agent::new("same-caller-instance".into(),admission::Signals::new());
    assert_ne!(next.facts("provider","/fixture")["incarnation"],incarnation);
    assert_eq!(first.facts("provider","/fixture")["data"]["agent"]["host"]["incarnation"],incarnation);
}
#[tokio::test]
async fn native_launch_router_refuses_empty_and_stale_before_native_write(){
    let root=tempfile::tempdir().unwrap();let (shared,provider,mut core)=fixture(root.path(),true).await;
    for (id,incarnation) in ["","previous-native-launch"].into_iter().enumerate(){
        let wire=json!({"jsonrpc":"2.0","id":id,"method":"effect.invoke","params":{"generation":1,
            "effect":format!("stale-native-{id}"),"op":"agent.command","ref":"agent","incarnation":incarnation,
            "args":{},"deadline_ms":1000,"principal":"owner","actor":"owner","initiator":"owner"}});
        core.w.write_all(format!("{wire}\n").as_bytes()).await.unwrap();
        let Request::Effect(effect)=core.requests.as_mut().unwrap().recv().await.unwrap() else{panic!("not an effect")};
        let result=invoke(&shared,&provider,&effect).await.unwrap();
        assert!(matches!(result,Outcome::Rejected{ref kind,..} if kind=="stale"),"stale launch accepted: {result:?}");
        effect.respond(Ok(result));let _=core.recv().await;
    }
    assert!(!root.path().join("ledger").exists());dispose(&shared,&provider).await;
}
#[tokio::test]
async fn review_named_account_setter_refuses_before_native_write(){
    let root=tempfile::tempdir().unwrap();let (shared,provider,_core)=fixture(root.path(),true).await;
    {let mut agent=shared.agent.lock().unwrap();agent.account=Some(json!({"id":"named"}));agent.account_model_provider=Some("named-alias".into());
        agent.observe(&native::Event::Record(json!({"type":"response","command":"get_available_models","success":true,"data":{"models":[{"provider":"other","id":"offered"}]}})));
    }
    let result=configure(&shared,&provider,&json!({"id":"model","value":json!(["other","offered"]).to_string()}),Instant::now()+Duration::from_secs(2)).await.unwrap();
    assert!(matches!(result,Outcome::Rejected{ref kind,ref message,..} if kind=="unsupported" && message.contains("new input would be refused")));
    assert!(!root.path().join("ledger").exists(),"set_model must never reach the fake native process");
    dispose(&shared,&provider).await;
}
#[tokio::test]
async fn c2_effect_identity_mismatch_is_forbidden_before_any_native_write(){
    let root=tempfile::tempdir().unwrap();let (shared,provider,mut core)=fixture(root.path(),true).await;
    for (index,field) in [Some("principal"),Some("actor"),Some("initiator"),None].into_iter().enumerate(){
        let mut args=json!({"v":0,"mode":"start","delivery":format!("d{index}"),"content":[{"type":"text","text":"exact literal"}],"origin":{"principal":"p:sender","actor":"extension:coord","kind":"agent","agent":"r99"},"quoted":{"label":"asserted source"}});
        if let Some(field)=field{args["origin"][field]=json!("owner");}else{args["origin"].as_object_mut().unwrap().remove("principal");args["origin"].as_object_mut().unwrap().remove("actor");}
        let wire=json!({"jsonrpc":"2.0","id":index,"method":"effect.invoke","params":{"generation":1,"effect":format!("e{index}"),"op":"agent.send","ref":"agent","incarnation":shared.agent.lock().unwrap().incarnation(),"args":args,"deadline_ms":2000,"principal":"p:sender","actor":"extension:coord","initiator":"p:original","cause":{"kind":"delivery","id":"original-delivery","provenance":"asserted","extra":"preserved"},"correlation":"root-only-thread"}});
        core.w.write_all(format!("{wire}\n").as_bytes()).await.unwrap();let request=core.requests.as_mut().unwrap().recv().await.unwrap();let Request::Effect(effect)=request else{panic!("not an effect")};
        let result=if field.is_none(){
            invoke_identity(&shared,&provider,&effect,&mut core,json!({"value":"actual-owner"}),json!({"resources":[]})).await
        }else{invoke(&shared,&provider,&effect).await.unwrap()};
        if field.is_some(){assert!(matches!(result,Outcome::Rejected{ref kind,..} if kind=="forbidden"));assert!(!root.path().join("ledger").exists());assert!(shared.agent.lock().unwrap().receipts.is_empty());}
        else{let Outcome::Dispatched(Some(value))=&result else{panic!("not dispatched: {result:?}")};assert_eq!(value["receipt"]["origin"]["principal"],"p:sender");assert_eq!(value["receipt"]["origin"]["actor"],"extension:coord");assert_eq!(value["receipt"]["origin"]["initiator"],"p:original");assert_eq!(value["receipt"]["origin"]["claimed"],json!(["kind","agent"]));assert_eq!(value["receipt"]["quoted"],args["quoted"]);assert_eq!(value["receipt"]["cause"],wire["params"]["cause"]);assert_eq!(value["receipt"]["correlation"],"root-only-thread");}
        effect.respond(Ok(result));let reply=core.recv().await;assert_eq!(reply["id"],index);
    }
    until(&shared,"the native receipt",|shared|shared.agent.lock().unwrap().receipts.get("d3").is_some_and(|r|r["stage"]=="admitted")).await;
    let ledger=std::fs::read_to_string(root.path().join("ledger")).unwrap();let rows:Vec<Value>=ledger.lines().map(|line|serde_json::from_str(line).unwrap()).collect();let prompts:Vec<_>=rows.iter().filter(|row|row["type"]=="prompt").collect();assert_eq!(prompts.len(),1);assert!(prompts[0]["message"].as_str().unwrap().ends_with("\n\nexact literal"));assert_eq!(prompts[0]["message"],"Message from unknown sender (unverified)\nForwarded attribution is unverified.\n\nexact literal");dispose(&shared,&provider).await;
}
#[tokio::test]
async fn injectable_frame_metadata_is_rejected_before_any_native_write(){
    let root=tempfile::tempdir().unwrap();let (shared,provider,mut core)=fixture(root.path(),true).await;
    let base=json!({"v":0,"mode":"start","delivery":"invalid-frame","content":[{"type":"text","text":"literal body"}],"origin":{"kind":"agent"}});
    for (index,(label,mut args)) in frame_metadata::invalid_inputs(&base).into_iter().enumerate(){
        args["delivery"]=json!(format!("invalid-frame-{index}"));
        let wire=json!({"jsonrpc":"2.0","id":index,"method":"effect.invoke","params":{"generation":1,"effect":format!("invalid-frame-{index}"),"op":"agent.send","ref":"agent","incarnation":shared.agent.lock().unwrap().incarnation(),"args":args,"deadline_ms":2000,"principal":"p:sender","actor":"extension:coord","initiator":"p:original"}});
        core.w.write_all(format!("{wire}\n").as_bytes()).await.unwrap();
        let request=core.requests.as_mut().unwrap().recv().await.unwrap();let Request::Effect(effect)=request else{panic!("not an effect")};
        let result=invoke_identity(&shared,&provider,&effect,&mut core,json!({"value":"other-owner"}),json!({"resources":[]})).await;
        assert!(matches!(result,Outcome::Rejected{ref kind,..} if kind=="invalid"),"{label}: {result:?}");
        assert!(!root.path().join("ledger").exists(),"{label} reached native input");
        effect.respond(Ok(result));let reply=core.recv().await;assert_eq!(reply["id"],index);
    }
    assert!(shared.agent.lock().unwrap().receipts.is_empty());
    dispose(&shared,&provider).await;
}

#[tokio::test]
async fn owner_human_effect_reaches_native_as_exact_typed_text(){
    let root=tempfile::tempdir().unwrap();let (shared,provider,mut core)=fixture(root.path(),true).await;
    let typed="  Hello?\n\n{\"literal\": true}\t  ";
    let wire=json!({"jsonrpc":"2.0","id":99,"method":"effect.invoke","params":{"generation":1,"effect":"owner-send","op":"agent.send","ref":"agent","incarnation":shared.agent.lock().unwrap().incarnation(),"deadline_ms":2000,
        "principal":"person:alice","actor":"extension:agents","initiator":"person:alice",
        "args":{"v":0,"mode":"start","delivery":"owner-send","origin":{"kind":"human"},"content":[{"type":"text","text":typed}]}}});
    core.w.write_all(format!("{wire}\n").as_bytes()).await.unwrap();
    let Request::Effect(effect)=core.requests.as_mut().unwrap().recv().await.unwrap() else{panic!("not effect")};
    let outcome=invoke_identity(&shared,&provider,&effect,&mut core,json!({"value":"person:alice"}),json!({"resources":[]})).await;
    assert!(matches!(outcome,Outcome::Dispatched(_)));
    until(&shared,"the native owner receipt",|shared|shared.agent.lock().unwrap().receipts.get("owner-send").is_some_and(|r|r["stage"]=="admitted")).await;
    let rows:Vec<Value>=std::fs::read_to_string(root.path().join("ledger")).unwrap().lines().map(|row|serde_json::from_str(row).unwrap()).collect();
    let prompts:Vec<_>=rows.iter().filter(|row|row["type"]=="prompt").collect();assert_eq!(prompts.len(),1);
    assert_eq!(prompts[0]["message"].as_str().unwrap().as_bytes(),typed.as_bytes());
    effect.respond(Ok(outcome));let reply=core.recv().await;assert_eq!(reply["id"],99);
    dispose(&shared,&provider).await;
}
#[tokio::test]
async fn optional_view_retries_are_three_per_connection_and_do_not_block_native_reader(){
    let root=tempfile::tempdir().unwrap();let (shared,provider,mut core)=fixture(root.path(),true).await;let task=tokio::spawn(publish(shared.clone(),provider.clone(),"pi-test".into()));let mut attempts=0;
    while attempts<3{
        let row=core.recv().await;
        match row["method"].as_str().unwrap(){
            "resource.list"=>{assert!(shared.native.get().unwrap().call("get_state",json!({}),Duration::from_secs(1)).await.unwrap().success);core.reply(&row,json!({"resources":[{"id":"r42","provider":"pi-test","backend_ref":"agent","kind":"agent"}]})).await;},
            "workspace.get"=>core.reply(&row,Value::Null).await,
            "workspace.apply"=>{attempts+=1;core.w.write_all(format!("{}\n",json!({"jsonrpc":"2.0","id":row["id"],"error":{"code":-32000,"message":"optional io","data":{"kind":"io"}}})).as_bytes()).await.unwrap();},
            "resource.upsert"=>{},other=>panic!("unexpected {other}"),
        }
    }
    tokio::select!{_=tokio::time::sleep(Duration::from_millis(2200))=>{},row=core.recv()=>panic!("unbounded optional view retry: {row}")}
    assert!(shared.native.get().unwrap().alive());assert!(shared.agent.lock().unwrap().view_error.is_some());task.abort();let _=task.await;dispose(&shared,&provider).await;
}
#[tokio::test]
async fn optional_view_io_overload_and_unavailability_never_stop_native_controls(){
    for kind in ["io","overloaded","unavailable"]{
        let root=tempfile::tempdir().unwrap();let (shared,provider,mut core)=fixture(root.path(),true).await;let p=provider.clone();
        let task=tokio::spawn(async move{views::claim(&p,"pi-test","instance").await});
        let list=core.recv().await;core.reply(&list,json!({"resources":[{"id":"r42","provider":"pi-test","backend_ref":"agent","kind":"agent"}]})).await;
        let get=core.recv().await;core.reply(&get,Value::Null).await;let apply=core.recv().await;assert_eq!(apply["method"],"workspace.apply");
        core.w.write_all(format!("{}\n",json!({"jsonrpc":"2.0","id":apply["id"],"error":{"code":-32000,"message":"optional storage failure","data":{"kind":kind}}})).as_bytes()).await.unwrap();
        let setup=task.await.unwrap();assert!(setup.view.is_none());assert!(setup.error.unwrap().contains(kind));assert!(!provider.is_closed());
        let native=shared.native.get().unwrap();assert!(native.alive());assert!(native.call("get_state",json!({}),Duration::from_secs(2)).await.unwrap().success);dispose(&shared,&provider).await;
    }
}
#[tokio::test]
async fn late_configuration_ack_is_not_replayed_and_fresh_facts_are_fenced(){
    let root=tempfile::tempdir().unwrap();let (shared,provider,mut core)=fixture(root.path(),true).await;
    let args=json!({"id":"steering_mode","value":"all"});let result=configure(&shared,&provider,&args,Instant::now()+Duration::from_millis(100)).await.unwrap();assert!(matches!(result,Outcome::Dispatched(_)));
    assert!(shared.agent.lock().unwrap().configuration.pending);assert_eq!(shared.agent.lock().unwrap().state(),"unknown");
    assert!(matches!(configure(&shared,&provider,&args,Instant::now()+Duration::from_secs(1)).await.unwrap(),Outcome::Rejected{kind,..} if kind=="busy"));
    std::fs::write(root.path().join("go"),"").unwrap();
    let facts=core.recv().await;assert_eq!(facts["method"],"resource.upsert");let config=&facts["params"]["facts"]["data"]["agent"]["config"];
    assert!(config.as_array().unwrap().iter().any(|row|row["id"]=="steering_mode" && row["value"]=="all"));
    let fence=core.recv().await;assert_eq!(fence["method"],"resource.list");core.reply(&fence,json!({"resources":[]})).await;
    let ledger=std::fs::read_to_string(root.path().join("ledger")).unwrap();let rows:Vec<Value>=ledger.lines().map(|line|serde_json::from_str(line).unwrap()).collect();assert_eq!(rows.iter().filter(|row|row["type"]=="set_steering_mode").count(),1);assert_eq!(rows.iter().filter(|row|row["type"]=="get_state").count(),1);
    assert!(!shared.agent.lock().unwrap().configuration.pending);dispose(&shared,&provider).await;
}
#[tokio::test]
async fn new_session_keeps_endpoint_and_host_and_fences_one_new_epoch_before_reply(){
    for known_prior in [true,false]{
        let root=tempfile::tempdir().unwrap();let (shared,provider,mut core)=fixture(root.path(),true).await;
        {let mut agent=shared.agent.lock().unwrap();if !known_prior{agent.session=None;}agent.journal.put("message","old",json!({"content":[]})).unwrap();agent.receipt("prior-delivery",json!({"stage":"admitted"}));}
        let before=shared.agent.lock().unwrap().epoch().to_string();let host=shared.facts("pi-test")["data"]["agent"]["host"].clone();
        let guard=shared.starts.get().unwrap().session_guard().unwrap();
        assert!(matches!(session_new(&shared,&provider,&json!({"action":"new"}),Instant::now()+Duration::from_secs(1),false).await.unwrap(),Outcome::Rejected{kind,..} if kind=="busy"));
        assert!(!root.path().join("ledger").exists(),"an unresolved preflight must reject session changes before write");drop(guard);
        let (s,p)=(shared.clone(),provider.clone());let task=tokio::spawn(async move{session_new(&s,&p,&json!({"action":"new"}),Instant::now()+Duration::from_secs(3),false).await});
        let facts=core.recv().await;let published=&facts["params"]["facts"];assert_eq!(published["ref"],"agent");assert_eq!(published["data"]["agent"]["host"],host);
        assert_eq!(published["data"]["agent"]["session"]["id"],"fixture-next");assert_ne!(published["data"]["agent"]["epoch"],before);assert!(published["data"]["agent"]["epoch"].as_str().unwrap().ends_with(".e2"));
        let fence=core.recv().await;assert_eq!(fence["method"],"resource.list");assert!(!task.is_finished());core.reply(&fence,json!({"resources":[]})).await;
        assert!(matches!(task.await.unwrap().unwrap(),Outcome::Observed(Some(data)) if data["session"]["id"]=="fixture-next"));
        {let agent=shared.agent.lock().unwrap();assert!(agent.journal.entity("message","old").is_none());assert!(agent.journal.entity("session","current").is_some());assert!(agent.receipts.contains_key("prior-delivery"));}
        dispose(&shared,&provider).await;
    }
}
#[tokio::test]
async fn relay126_builtin_commands_return_epoch_bound_result_after_admission(){
    for name in ["cycle_model","compact"]{
        let root=tempfile::tempdir().unwrap();let (shared,provider,mut core)=fixture(root.path(),true).await;
        let (s,p)=(shared.clone(),provider.clone());let task=tokio::spawn(async move{command(&s,&p,&json!({"name":name}),Instant::now()+Duration::from_secs(3)).await});
        let facts=core.recv().await;assert_eq!(facts["method"],"resource.upsert");assert!(!facts.to_string().contains("fixture-secret"));
        if name=="cycle_model"{assert_eq!(facts["params"]["facts"]["data"]["agent"]["session"]["model"]["id"],"two");}
        let fence=core.recv().await;assert_eq!(fence["method"],"resource.list");core.reply(&fence,json!({"resources":[]})).await;
        let Outcome::Dispatched(Some(data))=task.await.unwrap().unwrap()else{panic!("command admission result");};
        let agent=shared.agent.lock().unwrap();
        let operation=data["operation"].as_str().unwrap();
        let (_,result)=agent.journal.entity("_control",operation).expect("asynchronous native result");
        assert_eq!(result["native_success"],true);assert!(!result.to_string().contains("fixture-secret"));
        assert_eq!(result["source_epoch"],agent.epoch(),"a retained command result needs exact source scope even with partial control inventory");drop(agent);
        let ledger=std::fs::read_to_string(root.path().join("ledger")).unwrap();let rows:Vec<Value>=ledger.lines().map(|line|serde_json::from_str(line).unwrap()).collect();assert_eq!(rows.iter().filter(|row|row["type"]==name).count(),1);assert!(!rows.iter().any(|row|row["type"]=="prompt"));
        dispose(&shared,&provider).await;
    }
}
#[tokio::test]
async fn relay126_reporting_deadline_keeps_mutation_fenced_and_accepts_late_compact_result(){
    let root=tempfile::tempdir().unwrap();
    let script=format!(r#"import sys,json,time,pathlib
root=pathlib.Path({root})
for line in sys.stdin:
 row=json.loads(line)
 with (root/'ledger').open('a') as out:out.write(json.dumps(row)+'\n')
 if row['type']=='compact':
  print(json.dumps({{'type':'compaction_start','reason':'manual'}}),flush=True)
  (root/'written').touch()
  while not (root/'go').exists():time.sleep(.002)
  data={{'summary':'Late native summary','firstKeptEntryId':'entry','tokensBefore':123}}
  print(json.dumps({{'type':'compaction_end','reason':'manual','result':data,'aborted':False}}),flush=True)
 elif row['type']=='get_state':data={{'sessionId':'fixture','isStreaming':False,'isCompacting':False,'steeringMode':'one-at-a-time','followUpMode':'all'}}
 else:data={{}}
 print(json.dumps({{'type':'response','id':row['id'],'command':row['type'],'success':True,'data':data}}),flush=True)
"#,root=json!(root.path().to_string_lossy()));
    let (shared,provider,mut core)=fixture_native(root.path(),&["/usr/bin/python3".into(),"-c".into(),script]).await;
    let deadline=Instant::now()+Duration::from_secs(1);
    let Outcome::Dispatched(Some(data))=command(&shared,&provider,&json!({"name":"compact"}),deadline).await.unwrap()else{panic!("local command admission");};
    let operation=data["operation"].as_str().unwrap().to_owned();
    tokio::time::sleep_until(deadline+Duration::from_millis(50)).await;
    let early=shared.agent.lock().unwrap().journal.entity("_control",&operation).unwrap().1.clone();
    let written=root.path().join("written").exists();
    let fenced=shared.agent.lock().unwrap().configuration.pending;
    let overlap=configure(&shared,&provider,&json!({"id":"steering_mode","value":"all"}),Instant::now()+Duration::from_secs(1)).await.unwrap();
    std::fs::write(root.path().join("go"),"").unwrap();
    let facts=core.recv().await;assert_eq!(facts["method"],"resource.upsert");
    let fence=core.recv().await;core.reply(&fence,json!({"resources":[]})).await;
    let late=shared.agent.lock().unwrap().journal.entity("_control",&operation).unwrap().1.clone();
    let ledger=std::fs::read_to_string(root.path().join("ledger")).unwrap();
    dispose(&shared,&provider).await;
    assert_eq!(early["outcome"],"unknown","the caller deadline ends reporting wait, not the mutation fence");
    assert!(written,"the held native command must actually be written before testing its reply deadline");
    assert_eq!(early["reporting_deadline"],true);assert!(fenced);
    assert!(matches!(overlap,Outcome::Rejected{kind,..} if kind=="busy"));
    assert_eq!(late["native_success"],true,"the actual late response settles the same operation");
    assert_eq!(ledger.lines().filter(|line|serde_json::from_str::<Value>(line).unwrap()["type"]=="compact").count(),1,"no retry");
}
#[tokio::test]
async fn explicit_native_prompt_command_shares_start_gate_and_returns_only_local_admission(){
    let root=tempfile::tempdir().unwrap();let (shared,provider,_core)=fixture(root.path(),true).await;
    shared.agent.lock().unwrap().commands.observe(&json!({"commands":[{"name":"example"}]}));
    let guard=shared.starts.get().unwrap().session_guard().unwrap();assert!(matches!(command(&shared,&provider,&json!({"name":"example"}),Instant::now()+Duration::from_secs(1)).await.unwrap(),Outcome::Rejected{kind,..} if kind=="busy"));assert!(!root.path().join("ledger").exists());drop(guard);
    assert!(matches!(command(&shared,&provider,&json!({"name":"example","args":"exact\nargs"}),Instant::now()+Duration::from_secs(2)).await.unwrap(),Outcome::Dispatched(_)));
    let signals=shared.agent.lock().unwrap().signals.clone();let mut changed=signals.changes();tokio::time::timeout(Duration::from_secs(2),async{loop{if signals.current().preflights==0{break;}changed.changed().await.unwrap();}}).await.unwrap();
    let ledger=std::fs::read_to_string(root.path().join("ledger")).unwrap();let rows:Vec<Value>=ledger.lines().map(|line|serde_json::from_str(line).unwrap()).collect();assert_eq!(rows.iter().filter(|row|row["type"]=="prompt").count(),1);assert_eq!(rows.iter().find(|row|row["type"]=="prompt").unwrap()["message"],"/example exact\nargs");
    dispose(&shared,&provider).await;
}
#[tokio::test]
async fn native_status_roundtrip_sees_an_admitted_send_without_waiting_for_publication(){
    let root=tempfile::tempdir().unwrap();
    let script=r#"import json,sys
running=False
for line in sys.stdin:
 row=json.loads(line)
 if row['type']=='prompt':
  running=True
  print(json.dumps({'type':'agent_start'}),flush=True)
 data={'sessionId':'fixture','sessionFile':'/fake/history','isStreaming':running,'isCompacting':False,
       'pendingMessageCount':0,'steeringMode':'one-at-a-time','followUpMode':'all','thinkingLevel':'high',
       'model':{'id':'m','provider':'p','api':'fake','input':['text'],'headers':{'Authorization':'fixture-secret'}}} if row['type']=='get_state' else {}
 print(json.dumps({'type':'response','id':row['id'],'command':row['type'],'success':True,'data':data}),flush=True)
"#;
    let (shared,provider,_core)=fixture_native(root.path(),&["/usr/bin/python3".into(),"-c".into(),script.into()]).await;
    let published_idle=shared.facts("pi-test"); // deliberately never publish any later shared state
    assert_eq!(published_idle["data"]["agent"]["state"],"idle");
    let admitted=shared.starts.get().unwrap().admit(json!({"message":"local UI input"}),Instant::now()+Duration::from_secs(2),Arc::new(|_,_|{})).await;
    assert!(matches!(admitted,Admission::Acknowledged{..}));
    let signals=shared.agent.lock().unwrap().signals.clone();let mut changes=signals.changes();
    tokio::time::timeout(Duration::from_secs(2),async{while signals.current().preflights>0{changes.changed().await.unwrap();}}).await.unwrap();
    let args={let agent=shared.agent.lock().unwrap();json!({"v":0,"epoch":agent.epoch(),"guard":{"session":"fixture"},"name":"get_state"})};
    let result=restart::observe(&shared,&args,Instant::now()+Duration::from_secs(2)).await.unwrap();
    let Outcome::Observed(Some(status))=result else{panic!("native status was not observed");};
    assert_eq!(status["source"],"native.get_state");assert_eq!(status["idle"],false);assert_eq!(status["queue_empty"],true);
    assert_eq!(status["busy"],true,"positive native streaming must remain distinguishable from unknown idle");
    assert_eq!(status["session"],"fixture");assert!(!status.to_string().contains("fixture-secret"));
    assert_eq!(published_idle["data"]["agent"]["state"],"idle","old published facts must not authorize stop");
    dispose(&shared,&provider).await;
}
#[tokio::test]
async fn restart_ack_keeps_start_and_configuration_admission_closed_until_owned_exit(){
    let root=tempfile::tempdir().unwrap();let (shared,provider,_core)=fixture(root.path(),true).await;
    let metadata=json!({"sessionId":"fixture","sessionFile":"/fake/history","isStreaming":false,"isCompacting":false,
        "model":{"id":"m","provider":"p"},"thinkingLevel":"high"});
    {let event=native::Event::Record(json!({"type":"response","command":"get_state","success":true,"data":metadata}));
        let mut agent=shared.agent.lock().unwrap();agent.signals.observe(&event);agent.observe(&event);agent.queue=Some(json!([]));}
    let args={let agent=shared.agent.lock().unwrap();json!({"v":0,"caps_rev":agent.caps()["rev"],"epoch":agent.epoch(),"guard":{"session":"fixture"},
        "args":json!({"session":"fixture","file":"/fake/history","model":"m","provider":"p","thinking":"high"}).to_string()})};
    let result=restart::dispatch(&shared,&args,Instant::now()+Duration::from_secs(2)).await.unwrap();
    assert!(matches!(result,Outcome::Accepted(_)),"slash command ACK is not an exit observation");
    assert!(shared.agent.lock().unwrap().configuration.pending);
    assert!(shared.starts.get().unwrap().session_guard().is_err(),"no new prompt may race credential settling");
    let admission=shared.starts.get().unwrap().admit(json!({"message":"must not be sent"}),Instant::now()+Duration::from_secs(1),Arc::new(|_,_|{})).await;
    assert!(matches!(admission,Admission::Refused(_)));
    let ledger=std::fs::read_to_string(root.path().join("ledger")).unwrap();
    assert!(!ledger.contains("must not be sent"));assert_eq!(ledger.lines().count(),1);
    dispose(&shared,&provider).await;
}
#[tokio::test]
async fn setter_ack_without_matching_readback_is_only_accepted_and_waits_for_core_fence(){
    let root=tempfile::tempdir().unwrap();std::fs::write(root.path().join("go"),"").unwrap();let (shared,provider,mut core)=fixture(root.path(),false).await;
    let (s,p)=(shared.clone(),provider.clone());let task=tokio::spawn(async move{configure(&s,&p,&json!({"id":"steering_mode","value":"all"}),Instant::now()+Duration::from_secs(3)).await});
    assert_eq!(core.recv().await["method"],"resource.upsert");let fence=core.recv().await;assert_eq!(fence["method"],"resource.list");assert!(!task.is_finished());core.reply(&fence,json!({"resources":[]})).await;
    assert!(matches!(task.await.unwrap().unwrap(),Outcome::Accepted(Some(data)) if data["value_evidence"]=="not_matched"));
    assert_eq!(shared.agent.lock().unwrap().configuration.options().iter().find(|row|row["id"]=="steering_mode").unwrap()["value"],"one-at-a-time");dispose(&shared,&provider).await;
}

/// An agent.send through the public provider path. Native-content tests additionally observe its later
/// receipt before inspecting native state; the returned value remains the original admission-only reply.
async fn send(shared:&Arc<Shared>,provider:&Provider,core:&mut Core,id:u64,mode:&str,text:&str)->Outcome{
    let wire=json!({"jsonrpc":"2.0","id":id,"method":"effect.invoke","params":{"generation":1,"effect":format!("e{id}"),"op":"agent.send","ref":"agent","incarnation":shared.agent.lock().unwrap().incarnation(),"deadline_ms":2000,
        "principal":"p:sender","actor":"extension:agents","initiator":"p:sender",
        "args":{"v":0,"mode":mode,"delivery":format!("d{id}"),"origin":{"kind":"agent"},"content":[{"type":"text","text":text}]}}});
    core.w.write_all(format!("{wire}\n").as_bytes()).await.unwrap();
    let Request::Effect(effect)=core.requests.as_mut().unwrap().recv().await.unwrap() else{panic!("not effect")};
    let outcome=invoke_identity(shared,provider,&effect,core,json!({"value":"other-owner"}),json!({"resources":[{"id":"r205","kind":"agent","name":"Peer worker","data":{"agent":{"tool_principal":"p:sender","caps":{"agent":{"tool_principal":"env"}}}}}]})).await;
    effect.respond(Ok(outcome.clone()));let reply=core.recv().await;assert_eq!(reply["id"],id);
    if matches!(outcome,Outcome::Dispatched(_)) {
        let delivery=format!("d{id}");
        until(shared,"the asynchronous native receipt",|shared|shared.agent.lock().unwrap().receipts.get(&delivery)
            .is_some_and(|r|!matches!(r["stage"].as_str(),Some("recorded"|"dispatched")))).await;
    }
    outcome
}
#[tokio::test]
async fn real_pi_facts_expose_the_evidenced_tool_sender_binding(){
    const CHILD:&str="VQRO_SENDER_FACTS_CHILD";
    if std::env::var_os(CHILD).is_none(){
        let output=vqro::program::background_command(std::env::current_exe().unwrap()).env_clear()
            .env(CHILD,"1").env("VQRO_PRINCIPAL","p:pi-facts")
            .args(["--exact","tests::real_pi_facts_expose_the_evidenced_tool_sender_binding","--nocapture"]).output().await.unwrap();
        assert!(output.status.success(),"{} {}",String::from_utf8_lossy(&output.stdout),String::from_utf8_lossy(&output.stderr));
        assert!(String::from_utf8_lossy(&output.stdout).contains("PUBLISHED_PI_SENDER_FACTS"),"child test must execute");return;
    }
    let mut agent=Agent::new("facts".into(),admission::Signals::new());
    agent.tool_principal_env=agent_tool_principal("p:pi-facts",&json!({"value":"owner"}));agent.refresh();
    let mut facts=agent.facts("pi-fixture",".");facts["id"]=json!("r205");
    assert!(facts.get("principal").is_none());assert!(facts["data"]["agent"].get("principal").is_none());
    assert_eq!(facts["data"]["agent"]["tool_principal"],"p:pi-facts");
    assert_eq!(vqro::provider_client::agent::bound_sender_name(&json!({"resources":[facts]}),"p:pi-facts").as_deref(),Some("Pi [r205]"));
    println!("PUBLISHED_PI_SENDER_FACTS");
}
#[tokio::test]
async fn native_sender_header_uses_launcher_binding_not_claimed_kind(){
    let root=tempfile::tempdir().unwrap();let (shared,provider,mut core)=fixture(root.path(),true).await;
    let outcome=send(&shared,&provider,&mut core,77,"start","literal report").await;
    assert!(matches!(outcome,Outcome::Dispatched(_)));
    let rows:Vec<Value>=std::fs::read_to_string(root.path().join("ledger")).unwrap().lines().map(|row|serde_json::from_str(row).unwrap()).collect();
    let prompt=rows.iter().find(|row|row["type"]=="prompt").unwrap();
    assert_eq!(prompt["message"],"Message from Peer worker [r205]\n\nliteral report");
    let agent=shared.agent.lock().unwrap();assert_eq!(agent.receipts["d77"]["origin"]["principal"],"p:sender");drop(agent);
    dispose(&shared,&provider).await;
}
async fn invoke_identity(shared:&Arc<Shared>,provider:&Provider,effect:&EffectRequest,core:&mut Core,owner:Value,resources:Value)->Outcome {
    let result=invoke(shared,provider,effect);tokio::pin!(result);
    loop {tokio::select! {
        result=&mut result=>return result.unwrap(),
        get=core.recv()=>match get["method"].as_str() {
            Some("workspace.get")=>{assert_eq!(get["params"]["key"],vqro::principal::OWNER_KEY);core.reply(&get,owner.clone()).await;},
            Some("resource.list")=>core.reply(&get,resources.clone()).await,
            _=>panic!("unexpected identity lookup: {get}"),
        }
    }}
}
async fn until(shared:&Arc<Shared>,what:&str,check:impl Fn(&Arc<Shared>)->bool){
    let signals=shared.agent.lock().unwrap().signals.clone();let mut signal_changes=signals.changes();
    tokio::time::timeout(Duration::from_secs(3),async {
        loop {
            let changed=shared.changed.notified();tokio::pin!(changed);changed.as_mut().enable();
            if check(shared){break;}
            tokio::select!{_=changed=>{},result=signal_changes.changed()=>{result.unwrap();}}
        }
    }).await.unwrap_or_else(|_|panic!("timed out waiting for {what}"));
}

/// Relay-13: a follow-up (settle) or steer (boundary) sent while Pi is idle was parked in Pi's queue and never ran.
/// Every mode is now Pi's `prompt` with `streamingBehavior`: idle starts a run, busy queues. One native write each.
#[tokio::test]
async fn settle_and_boundary_start_an_idle_pi_and_queue_on_a_busy_one_exactly_once(){
    fn prompts(trace:&std::path::Path)->Vec<Value>{
        std::fs::read_to_string(trace).unwrap_or_default().lines().map(|row|serde_json::from_str::<Value>(row).unwrap())
            .filter(|row|row.get("type").is_some()).filter(|row|row["type"]!="get_state" && row["type"]!="get_session_stats" && row["type"]!="get_messages" && row["type"]!="get_commands").collect()
    }
    let fake=format!("{}/tests/fixtures/fake_pi.py",env!("CARGO_MANIFEST_DIR"));
    for (mode,behavior) in [("settle","followUp"),("boundary","steer")]{
        let root=tempfile::tempdir().unwrap();let trace=root.path().join("trace");
        let (shared,provider,mut core)=fixture_native(root.path(),&["/usr/bin/python3".into(),fake.clone(),"--trace-file".into(),trace.to_string_lossy().into_owned()]).await;
        assert_eq!(shared.agent.lock().unwrap().caps()["agent.send"]["modes"][mode]["idle"],"start","{mode}: an idle Pi starts this mode natively");
        assert_eq!(shared.agent.lock().unwrap().state(),"idle");
        // Idle: one native prompt that starts a run; nothing is parked.
        let outcome=send(&shared,&provider,&mut core,1,mode,&format!("{mode} while idle")).await;
        let Outcome::Dispatched(Some(value))=&outcome else{panic!("{mode}: not dispatched: {outcome:?}")};
        assert_eq!(value["receipt"]["stage"],"recorded","{mode}: local writer admission is not runtime evidence");
        until(&shared,"Pi's started ACK",|shared|shared.agent.lock().unwrap().receipts.get("d1").is_some_and(|r|r["stage"]=="admitted")).await;
        until(&shared,"the run to start",|shared|shared.agent.lock().unwrap().state()!="idle").await;
        let sent=prompts(&trace);
        assert_eq!(sent.len(),1,"{mode}: exactly one native write: {sent:?}");
        assert_eq!((sent[0]["type"].as_str(),sent[0]["streamingBehavior"].as_str()),(Some("prompt"),Some(behavior)));
        assert!(sent[0]["message"].as_str().unwrap().ends_with(&format!("{mode} while idle")));
        // Busy: the same native op queues (Pi decides atomically); still exactly one write, and it is in Pi's queue.
        until(&shared,"the start preflight to settle",|shared|shared.starts.get().unwrap().session_guard().is_ok()).await;
        let outcome=send(&shared,&provider,&mut core,2,mode,&format!("{mode} while busy")).await;
        let Outcome::Dispatched(Some(value))=&outcome else{panic!("{mode}: not dispatched: {outcome:?}")};
        assert_eq!(value["receipt"]["stage"],"recorded","{mode}: local queue is not native placement");
        until(&shared,"Pi's queued ACK",|shared|shared.agent.lock().unwrap().receipts.get("d2").is_some_and(|r|r["stage"]=="queued")).await;
        assert_eq!(shared.agent.lock().unwrap().receipts["d2"]["stage"],"queued");
        until(&shared,"Pi's queue update",|shared|shared.agent.lock().unwrap().queue.as_ref().is_some_and(|queue|!queue.as_array().unwrap().is_empty())).await;
        let queued=shared.agent.lock().unwrap().queue.clone().unwrap();
        assert_eq!(queued.as_array().unwrap().len(),1,"{mode}: one queued entry: {queued}");
        assert_eq!(queued[0]["mode"],mode,"{mode}: queued in Pi's own queue for this mode: {queued}");
        assert!(queued[0]["preview"].as_str().unwrap().contains(&format!("{mode} while busy")),"{queued}");
        let sent=prompts(&trace);
        assert_eq!(sent.len(),2,"{mode}: one more native write: {sent:?}");
        assert_eq!((sent[1]["type"].as_str(),sent[1]["streamingBehavior"].as_str()),(Some("prompt"),Some(behavior)));
        assert!(sent.iter().all(|row|row["type"]!="follow_up" && row["type"]!="steer"),"queue-only commands park input on an idle Pi");
        dispose(&shared,&provider).await;
    }
}

#[cfg(unix)]
#[path="command_admission_tests.rs"]
mod command_admission;

/// The core-bound origin reaches a user message only when the bridge sent it and the evidence holds (origins.rs):
/// started = the run's starting message with exact text; queued = oldest bridge entry of that queue, exact text, no
/// identical text from anyone else. Natively produced, rewritten, cleared, pre-switch and pre-restart: no origin.
#[tokio::test]
async fn user_messages_carry_the_bridge_origin_only_under_evidence(){
    fn users(shared:&Arc<Shared>)->Vec<Value>{
        let snapshot=String::from_utf8(shared.agent.lock().unwrap().journal.snapshot()).unwrap();
        let mut rows:Vec<Value>=snapshot.lines().map(|line|serde_json::from_str::<Value>(line).unwrap())
            .filter(|row|row["op"]=="put" && row["kind"]=="message" && row["value"]["role"]=="user").map(|row|row["value"].clone()).collect();
        rows.sort_by_key(|value|value["position"].as_u64());rows
    }
    fn last(shared:&Arc<Shared>,body:&str)->Value{
        users(shared).into_iter().rev().find(|value|value["content"][0]["text"].as_str().is_some_and(|text|text.ends_with(body))).unwrap_or_else(||panic!("no user message {body:?}"))
    }
    async fn native(shared:&Arc<Shared>,verb:&str,args:Value){shared.native.get().unwrap().call(verb,args,Duration::from_secs(2)).await.unwrap();}
    async fn free(shared:&Arc<Shared>){until(shared,"the start gate",|shared|shared.starts.get().unwrap().session_guard().is_ok()).await;}
    fn receipt_origin(outcome:&Outcome)->Value{let Outcome::Dispatched(Some(value))=outcome else{panic!("not dispatched: {outcome:?}")};value["receipt"]["origin"].clone()}
    let fake=format!("{}/tests/fixtures/fake_pi.py",env!("CARGO_MANIFEST_DIR"));
    let root=tempfile::tempdir().unwrap();
    let (shared,provider,mut core)=fixture_native(root.path(),&["/usr/bin/python3".into(),fake.clone(),"--user-messages".into()]).await;
    // fake_pi's session id differs from the fixture's initial metadata: settle that epoch change before sending.
    native(&shared,"get_state",json!({})).await;

    // started: the run's starting message is the bridge's exact text.
    let origin=receipt_origin(&send(&shared,&provider,&mut core,1,"settle","started from the pane").await);
    assert_eq!(origin["principal"],"p:sender");
    until(&shared,"the starting message",|shared|users(shared).len()==1).await;
    let started=last(&shared,"started from the pane");
    assert_eq!((&started["origin"],&started["delivery"]),(&origin,&json!("d1")),"{started}");
    // A user message the bridge did not send (an extension's, or typed natively): no origin.
    native(&shared,"test_user",json!({"text":"typed natively"})).await;
    assert!(last(&shared,"typed natively").get("origin").is_none());

    // queued: the oldest bridge entry of the delivering queue, exact text.
    free(&shared).await;let steer=receipt_origin(&send(&shared,&provider,&mut core,2,"boundary","steer one").await);
    free(&shared).await;send(&shared,&provider,&mut core,3,"settle","follow one").await;
    until(&shared,"the follow-up queue observation",|shared|shared.agent.lock().unwrap().queue.as_ref()
        .and_then(Value::as_array).is_some_and(|queue|queue.len()>=2)).await;
    let follow_text=shared.agent.lock().unwrap().queue.clone().unwrap()[1]["preview"].as_str().unwrap().to_string();
    // A Pi extension queues byte-identical text behind it: Pi then holds two, the bridge sent one, so neither is named.
    native(&shared,"test_inject",json!({"queue":"followUp","text":follow_text})).await;
    native(&shared,"test_drain",json!({"queue":"steering"})).await;
    let steered=last(&shared,"steer one");assert_eq!((&steered["origin"],&steered["delivery"]),(&steer,&json!("d2")),"{steered}");
    native(&shared,"test_drain",json!({"queue":"followUp"})).await;native(&shared,"test_drain",json!({"queue":"followUp"})).await;
    let follows:Vec<Value>=users(&shared).into_iter().filter(|v|v["content"][0]["text"].as_str().is_some_and(|t|t.ends_with("follow one"))).collect();
    assert_eq!(follows.len(),2);assert!(follows.iter().all(|v|v.get("origin").is_none()),"ambiguous identical text: no origin: {follows:?}");

    // clear_queue drops the bridge entry: the same text delivered later is not attributed.
    free(&shared).await;send(&shared,&provider,&mut core,4,"settle","to be cleared").await;
    let cleared=shared.agent.lock().unwrap().queue.clone().unwrap()[0]["preview"].as_str().unwrap().to_string();
    native(&shared,"clear_queue",json!({})).await;
    native(&shared,"test_inject",json!({"queue":"followUp","text":cleared})).await;native(&shared,"test_drain",json!({"queue":"followUp"})).await;
    assert!(last(&shared,"to be cleared").get("origin").is_none());

    // A new session drops everything pending.
    free(&shared).await;send(&shared,&provider,&mut core,5,"settle","before the switch").await;
    shared.agent.lock().unwrap().new_session_epoch();
    native(&shared,"test_drain",json!({"queue":"followUp"})).await;
    assert!(last(&shared,"before the switch").get("origin").is_none());

    // Pi rewrites the started text (as it appends image-resize hints): no exact match, no origin.
    native(&shared,"test_end",json!({})).await;native(&shared,"test_settle",json!({})).await;
    until(&shared,"idle",|shared|shared.agent.lock().unwrap().state()=="idle").await;
    native(&shared,"test_rewrite",json!({"hint":"\n\n[image resized]"})).await;
    free(&shared).await;send(&shared,&provider,&mut core,6,"start","rewritten by Pi").await;
    until(&shared,"the rewritten message",|shared|users(shared).iter().any(|v|v["content"][0]["text"].as_str().is_some_and(|t|t.ends_with("[image resized]")))).await;
    assert!(users(&shared).iter().filter(|v|v["content"][0]["text"].as_str().is_some_and(|t|t.ends_with("[image resized]"))).all(|v|v.get("origin").is_none()));

    // Receipts are unchanged by correlation (text is not stage evidence).
    let receipts=shared.agent.lock().unwrap().receipts.clone();
    assert_eq!((receipts["d1"]["stage"].as_str(),receipts["d2"]["stage"].as_str()),(Some("admitted"),Some("queued")));
    dispose(&shared,&provider).await;

    // A restarted bridge has nothing pending: a message queued before it is delivered without origin.
    let root=tempfile::tempdir().unwrap();
    let (shared,provider,_core)=fixture_native(root.path(),&["/usr/bin/python3".into(),fake,"--user-messages".into()]).await;
    native(&shared,"test_inject",json!({"queue":"followUp","text":"from before a restart"})).await;native(&shared,"test_drain",json!({"queue":"followUp"})).await;
    assert!(last(&shared,"from before a restart").get("origin").is_none());
    dispose(&shared,&provider).await;
}

/// The version is the launched binary's own --version output, first line, bounded; failure leaves it absent.
#[tokio::test]
async fn startup_version_is_the_launched_binarys_own_output(){
    let root=tempfile::tempdir().unwrap();let (shared,provider,_core)=fixture(root.path(),true).await;
    startup_version(shared.clone(),vec!["/bin/echo".into(),"pi 9.9.9".into()],root.path().into(),HashMap::new()).await;
    let value=|shared:&Arc<Shared>|shared.agent.lock().unwrap().journal.entity("startup","current").map(|(_,v)|v.clone()).unwrap();
    assert_eq!(value(&shared)["runtime"],json!({"name":"Pi","version":"pi 9.9.9 --version","version_source":"cli:--version"}));
    startup_version(shared.clone(),vec!["/bin/false".into()],root.path().into(),HashMap::new()).await;
    assert!(value(&shared)["incomplete"].as_array().unwrap().iter().any(|f|f=="runtime"));
    dispose(&shared,&provider).await;
}

/// as-reviewer R1 on f50a03d3: a --version that floods stdout is read only up to the bound, then given up.
#[tokio::test]
async fn startup_version_reads_a_bounded_amount_of_output(){
    let root=tempfile::tempdir().unwrap();let (shared,provider,_core)=fixture(root.path(),true).await;
    let started=Instant::now();
    startup_version(shared.clone(),vec!["/bin/sh".into(),"-c".into(),"exec yes".into()],root.path().into(),HashMap::new()).await; // floods stdout
    assert!(started.elapsed()<Duration::from_secs(4),"stopped at the byte bound, not at the timeout");
    let value=shared.agent.lock().unwrap().journal.entity("startup","current").map(|(_,v)|v.clone()).unwrap();
    assert!(value["incomplete"].as_array().unwrap().iter().any(|f|f=="runtime"));
    assert!(value["runtime"].get("version").is_none());
    dispose(&shared,&provider).await;
}

/// lead-secondary's control on c237ee66: the --version child gets the native child's filtered environment, never the
/// bridge's bootstrap credential or Herdr control identity.
#[tokio::test]
async fn startup_version_child_gets_the_filtered_native_environment(){
    let root=tempfile::tempdir().unwrap();let (shared,provider,_core)=fixture(root.path(),true).await;
    let env:HashMap<String,String>=[("VQRO_BRIDGE_TOKEN","review-only-no-authority"),("HERDR_PANE_ID","p1"),("VQRO_SOCKET","/s.sock"),("PATH","/usr/bin:/bin")]
        .into_iter().map(|(k,v)|(k.to_string(),v.to_string())).collect();
    startup_version(shared.clone(),vec!["/bin/sh".into(),"-c".into(),"echo \"${VQRO_BRIDGE_TOKEN:-none}/${HERDR_PANE_ID:-none}/${VQRO_SOCKET:-none}\"".into()],root.path().into(),env).await;
    let value=shared.agent.lock().unwrap().journal.entity("startup","current").map(|(_,v)|v.clone()).unwrap();
    assert_eq!(value["runtime"]["version"],"none/none//s.sock","{value}");
    dispose(&shared,&provider).await;
}

/// Customization slice 1 (human Q1 b): Pi launches with its skills, extensions and prompt templates; explicit
/// interceptor/template/print argv injection is still refused.
#[test]
fn controlled_launch_loads_skills_extensions_and_templates(){
    let argv=controlled(vec!["pi".into()]).unwrap();
    assert_eq!(argv,["pi","--mode","rpc"]);
    assert!(!argv.iter().any(|arg|arg.starts_with("--no-")));
    for forbidden in ["-e","--extension=x","--prompt-template=y","-p","--print"] {assert!(controlled(vec!["pi".into(),forbidden.into()]).is_err(),"{forbidden}");}
}

/// While extensions are loaded, every receipt says the input may have been changed, by items Pi does not name.
#[tokio::test]
async fn receipts_say_input_may_be_transformed_by_unknown_extensions(){
    let root=tempfile::tempdir().unwrap();
    let fake=format!("{}/tests/fixtures/fake_pi.py",env!("CARGO_MANIFEST_DIR"));
    let (shared,provider,mut core)=fixture_native(root.path(),&["/usr/bin/python3".into(),fake]).await;
    shared.native.get().unwrap().call("get_state",json!({}),Duration::from_secs(2)).await.unwrap();
    let Outcome::Dispatched(Some(value))=send(&shared,&provider,&mut core,1,"settle","hello").await else{panic!("not dispatched")};
    assert_eq!(value["receipt"]["may_transform"],"unknown");
    assert_eq!(shared.agent.lock().unwrap().receipts["d1"]["may_transform"],"unknown");
    dispose(&shared,&provider).await;
}

/// lead-secondary on 124de297: argv can never prove input_transform none (a wrapper may pass anything on; Pi's own
/// parsing decides, e.g. a value consumed by --model, or text after --).
#[test]
fn launch_argv_never_proves_no_input_transforms(){
    for argv in [vec!["pi","--no-extensions","--no-prompt-templates"],vec!["pi","-ne","-np"],vec!["pi","--model","--no-extensions","-np"],
                 vec!["pi","--","--no-extensions","--no-prompt-templates"],vec!["pi1","--no-extensions=true","--no-prompt-templates"]] {
        let argv:Vec<String>=argv.into_iter().map(str::to_string).collect();
        assert!(launch_may_transform(&argv),"{argv:?}");
    }
}

/// relay-125: current inventory, not the presence of extensions, decides whether leading slash text is sent.
/// A later registration can transform native input; caps and receipts continue to disclose that boundary.
#[tokio::test]
async fn current_inventory_allows_unknown_slash_text_but_loading_inventory_refuses(){
    let root=tempfile::tempdir().unwrap();
    let fake=format!("{}/tests/fixtures/fake_pi.py",env!("CARGO_MANIFEST_DIR"));
    let (shared,provider,mut core)=fixture_native(root.path(),&["/usr/bin/python3".into(),fake]).await;
    shared.native.get().unwrap().call("get_state",json!({}),Duration::from_secs(2)).await.unwrap();
    shared.native.get().unwrap().call("get_commands",json!({}),Duration::from_secs(2)).await.unwrap();
    assert!(shared.agent.lock().unwrap().commands.slash_names().is_some_and(|names|!names.iter().any(|n|n=="late")),"/late is not advertised");
    // The proven owner's own plain text: the only text Pi could read as a leading /name (others are framed).
    async fn owner_send(shared:&Arc<Shared>,provider:&Provider,core:&mut Core,id:u64,mode:&str,text:&str)->Outcome{
        let wire=json!({"jsonrpc":"2.0","id":id,"method":"effect.invoke","params":{"generation":1,"effect":format!("o{id}"),"op":"agent.send","ref":"agent","incarnation":shared.agent.lock().unwrap().incarnation(),"deadline_ms":2000,
            "principal":"person:owner","actor":"extension:agents","initiator":"person:owner",
            "args":{"v":0,"mode":mode,"delivery":format!("o{id}"),"origin":{"kind":"human"},"content":[{"type":"text","text":text}]}}});
        core.w.write_all(format!("{wire}\n").as_bytes()).await.unwrap();
        let Request::Effect(effect)=core.requests.as_mut().unwrap().recv().await.unwrap() else{panic!("not effect")};
        let owner=async{let get=core.recv().await;core.reply(&get,json!({"value":"person:owner"})).await;};
        let (outcome,())=tokio::join!(invoke(shared,provider,&effect),owner);let outcome=outcome.unwrap();
        effect.respond(Ok(outcome.clone()));let reply=core.recv().await;assert_eq!(reply["id"],id);outcome
    }
    let outcome=owner_send(&shared,&provider,&mut core,1,"settle","/srv/private/x.zip please look").await;
    assert!(!matches!(outcome,Outcome::Rejected{..}),"{outcome:?}");
    assert_eq!(shared.agent.lock().unwrap().caps()["agent.send"]["literal"],"none");
    assert_eq!(shared.agent.lock().unwrap().receipts["o1"]["may_transform"],"unknown");
    shared.agent.lock().unwrap().commands=Default::default();
    let outcome=owner_send(&shared,&provider,&mut core,2,"settle","/late again").await;
    assert!(matches!(outcome,Outcome::Rejected{kind,message} if kind=="unsupported" && message.contains("commands are still loading")));
    assert!(!shared.agent.lock().unwrap().receipts.contains_key("o2"),"loading refusal never reached Pi");
    dispose(&shared,&provider).await;
}
