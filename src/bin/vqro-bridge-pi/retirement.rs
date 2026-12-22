//! Native end evidence is ordered before publisher/provider teardown, even under socket backpressure.
use serde_json::{json,Value};
use vqro::provider_client::{Provider,ProviderError};

pub async fn retire(provider:&Provider,facts:Value,name:&str)->Result<(),ProviderError> {
    let incarnation=facts["incarnation"].as_str().filter(|value|!value.is_empty())
        .ok_or_else(||ProviderError::new("invalid","Pi native incarnation is unavailable for retirement"))?.to_owned();
    // Try to preserve the complete final facts, but a refusal must not suppress the native end report.
    let final_facts=provider.full_sync(vec![facts]).await;
    provider.gone("agent",&incarnation,json!({"reason":"exited"})).await?;
    // The core handles provider notifications inline/in order before dispatching this scoped read
    // (server::connection). Its reply proves the preceding gone was processed, not just enqueued.
    provider.call("resource.list",json!({"provider":name,"backend_ref":"agent"})).await?;
    final_facts
}
