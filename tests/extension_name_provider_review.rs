//! Review R7: a typed core provider is not an extension, even if its spelling is reserved by one.
use serde_json::json;
use vqro::extension_names::Index;
#[test]
fn core_provider_sentinel_survives_a_vqro_backing_and_a_vqro_alias() {
    for (backing,aliases) in [("vqro",vec!["vqro"]),("other-agent",vec!["vqro"])] {
        let index=Index::parse(&json!({"version":1,"entries":[{"id":"public-agent","backing":backing,"aliases":aliases}]})).unwrap();
        for canonical in [false,true] {
            let mut deps=json!({"needs":[{"cap":"ability/vqro.principals","providers":[{"name":"vqro","display_status":"core"},{"name":backing,"display_status":"off"}]}]});
            index.dependencies(&mut deps,canonical);
            assert_eq!(deps["needs"][0]["providers"][0]["name"],"vqro");
            assert_eq!(deps["needs"][0]["providers"][1]["name"],if canonical{"public-agent"}else{backing});
            assert_eq!(deps["needs"][0]["cap"],"ability/vqro.principals");
            let mut reply=json!({"needs_unmet":[{"cap":"ability/vqro.principals","providers":[{"name":"vqro","display_status":"core"}]}]});
            index.reply("command.invoke",&mut reply,canonical);assert_eq!(reply["needs_unmet"][0]["providers"][0]["name"],"vqro");
        }
    }
}
