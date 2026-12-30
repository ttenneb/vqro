//! Client-minted optional correlation, never native authority or a resend mechanism.
use super::*;
use super::activation_tests::{app,click,draw,key,position};
fn action(app:&App,index:usize)->String {
    let id=app.command_submissions[index].1["context"]["action_id"].as_str().expect("user activation has an action_id");
    assert!(!id.is_empty() && id.len()<=256);
    id.into()
}
#[tokio::test]
async fn audit5_action_identity_one_click_and_blocked_duplicate_keep_one_submission_and_id() {
    for width in [80,40] {
        let mut app=app(width,true);
        let at=position(&draw(&mut app,width),"Luna");
        click(&mut app,at);
        assert_eq!(app.command_submissions.len(),1);
        let id=action(&app,0);
        click(&mut app,at);
        app.on_key(key(KeyCode::Enter,KeyEventKind::Repeat));
        assert_eq!(app.command_submissions.len(),1);
        assert_eq!(action(&app,0),id);
    }
}
#[tokio::test]
async fn audit5_action_identity_a_reply_hint_never_reuses_its_action_for_the_next_selection() {
    let mut app=app(80,true);
    app.on_key(key(KeyCode::Enter,KeyEventKind::Press));
    let first=action(&app,0);
    let command=app.next_control_command;
    let ctx=app.command_submissions[0].1["context"].clone();
    let reply=Msg::CommandReply{connection:app.connection,name:"fixture.count".into(),ctx,composer:None,resize:None,
        result:Ok(json!({"client":{"popup":{"view":"choices","width":72}}}))};
    app.on_msg(Msg::ControlCommandReply{command,reply:Box::new(reply)});
    draw(&mut app,80);
    app.on_key(key(KeyCode::Enter,KeyEventKind::Press));
    assert_eq!(app.command_submissions.len(),2);
    assert_ne!(action(&app,1),first,"a distinct chooser selection is a fresh action");
}
#[tokio::test]
async fn audit5_action_identity_internal_local_redispatch_emits_only_inside_args_context() {
    let mut app=app(40,false);
    app.run_command("client.panel",json!({"action":"activate"}),json!({"panel":"background","panel_view":"background","action_id":"stale-context"}),None);
    assert_eq!(app.command_submissions.len(),1);
    assert_ne!(action(&app,0),"stale-context");
    assert!(app.command_submissions[0].1.get("action_id").is_none(),"no outer args field");
}
#[tokio::test]
async fn audit5_action_identity_reconnect_never_replays_or_reuses_an_old_id() {
    let mut app=app(80,true);
    app.on_key(key(KeyCode::Enter,KeyEventKind::Press));
    let first=action(&app,0);
    app.disconnected();app.connected=true;
    assert_eq!(app.command_submissions.len(),1,"reconnect does not resend");
    app.set_overlay(None);
    app.open_popup("choices".into(),72,json!({}),None);
    draw(&mut app,80);
    app.on_key(key(KeyCode::Enter,KeyEventKind::Press));
    assert_eq!(app.command_submissions.len(),2);
    assert_ne!(action(&app,1),first);
}

#[tokio::test]
async fn audit5_action_identity_internal_redispatch_reuses_only_its_own_scope() {
    let mut app=app(40,false);
    app.user_action(|app| {
        app.run_command("fixture.first",json!({}),json!({}),None);
        app.run_command("fixture.second",json!({}),json!({}),None);
    });
    assert_eq!(app.command_submissions.len(),2);
    assert_eq!(action(&app,0),action(&app,1),"same activation survives local re-dispatch");
    app.run_command("fixture.third",json!({}),json!({}),None);
    assert_ne!(action(&app,1),action(&app,2),"a later activation cannot inherit the scope");
    let pending=app.pending_controls.len();
    app.run_command("client.none",json!({}),json!({}),None);
    assert_eq!(app.pending_controls.len(),pending,"local controls have no invocation fence");
    assert_eq!(app.command_submissions.len(),3);
}
