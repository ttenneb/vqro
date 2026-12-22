//! Read-only runtime reload handler; pure fact projection belongs to state.
use serde_json::{json,Value};
pub use super::state::saved_facts::fenced;
pub const RELOAD:&str="reload_saved_history";

pub async fn reload(shared:&std::sync::Arc<super::Shared>,args:&Value,deadline:tokio::time::Instant)
    ->Result<vqro::provider_client::Outcome,vqro::provider_client::ProviderError>{
    use super::{rejected,history};
    if args.get("args").is_some_and(|value|value!=""){return rejected("invalid","saved history reload takes no arguments");}
    let (epoch,metadata)={let agent=shared.agent.lock().unwrap();(agent.epoch().to_string(),(*agent.signals.current().metadata).clone())};
    let observed=metadata.clone();
    let tail=tokio::time::timeout_at(deadline.min(tokio::time::Instant::now()+std::time::Duration::from_secs(2)),
        tokio::task::spawn_blocking(move||history::load(&observed))).await.ok().and_then(Result::ok).flatten();
    let Some(tail)=tail else{return rejected("unavailable","bounded saved history could not be read; native context and send fence are unchanged");};
    let mut agent=shared.agent.lock().unwrap();let current=agent.signals.current();
    if agent.epoch()!=epoch || current.metadata["sessionId"]!=metadata["sessionId"] || current.metadata["sessionFile"]!=metadata["sessionFile"]{
        return rejected("stale","session changed during saved history read; nothing reloaded");
    }
    agent.saved_history_snapshot(&tail.messages,tail.omitted);drop(agent);shared.wake();
    Ok(vqro::provider_client::Outcome::Observed(Some(json!({"view_only":true,"native_context":"unchanged","send_fence":"unchanged"}))))
}
