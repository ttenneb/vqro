//! Generic read-only panel references: keep live sources independent of their presentation shell.
use std::collections::{BTreeMap, HashMap, HashSet};
use serde_json::{json, Value};

// A source-expansion backstop, not a viewport/retention policy. Reserve one row
// for a single human-readable disclosure when older declared rows are omitted.
pub(super) const ROW_LIMIT: usize = 2048;
pub(super) const TOTAL_ROW_LIMIT: usize = 8192;
const OMITTED: &str = "Earlier items not shown";
const TOO_LARGE: &str = "Panel too large to show completely";

fn readonly(row: &Value) -> Value {
    if !row.is_object() { return json!({"type":"text","text":row.as_str().map(String::from).unwrap_or_else(||row.to_string())}); }
    let mut result = serde_json::Map::new();
    for key in ["type", "text", "style", "description", "detail", "detail_style", "badges", "id", "expanded", "wrap", "focusable"] {
        if let Some(value) = row.get(key) { result.insert(key.into(), value.clone()); }
    }
    for key in ["text", "description", "detail"] {
        if let Some(text) = result.get(key).and_then(Value::as_str) {
            let safe: String = text.chars().take(8192).map(|c| if c.is_control() && !matches!(c, '\n'|'\t') { c.escape_default().to_string() } else { c.to_string() }).collect();
            result.insert(key.into(), Value::String(safe));
        }
    }
    if let Some(badges) = row["badges"].as_array() {
        result.insert("badges".into(), badges.iter().filter(|b| b.is_object()).map(|b|json!({"text":b["text"],"style":b["style"]})).collect());
    }
    if let Some(children) = row["children"].as_array() {
        result.insert("children".into(), children.iter().map(readonly).collect());
    }
    Value::Object(result)
}

/// Missing/cyclic/terminal sources remain visible placeholders; no attachment or effect is created.
pub fn resolve(view: &str, entries: &BTreeMap<String, Value>, live: &HashMap<String, Value>) -> (Value, HashSet<String>) {
    fn value(view: &str, entries: &BTreeMap<String, Value>, live: &HashMap<String, Value>) -> Value {
        let fallback = if live.get(view).is_some_and(|v| v["items"].is_array()) { json!({"kind":"panel"}) } else { json!({}) };
        let mut result = entries.get(&format!("view/{view}")).cloned().unwrap_or(fallback);
        if let (Some(source), Some(target)) = (live.get(view).and_then(Value::as_object), result.as_object_mut()) {
            for (key, value) in source { target.insert(key.clone(), value.clone()); }
        }
        result
    }
    struct Context<'a> { entries: &'a BTreeMap<String, Value>, live: &'a HashMap<String, Value>, deps: HashSet<String>, seen: HashSet<String>, required: HashMap<(String,usize),bool>, remaining: usize, total: usize, omitted: bool, too_large: bool }
    impl Context<'_> {
        fn source(&mut self, source: &str) -> Value {
            self.deps.insert(source.into());
            let mut panel=value(source,self.entries,self.live);
            for _ in 0..crate::ui_model::view::MAX_CHAIN {
                if panel["kind"]=="panel"&&super::panel::missing(&panel).is_empty(){break;}
                let Some(next)=panel["fallback"].as_str().map(String::from) else{break;};
                self.deps.insert(next.clone());panel=value(&next,self.entries,self.live);
            }
            panel
        }
        fn required(&mut self, row: &Value, depth: usize) -> bool {
            if row["essential"]==true{return true;}
            if row["children"].as_array().is_some_and(|children|children.iter().any(|child|self.required(child,depth+1))){return true;}
            if row["type"]!="view"||depth>=8{return false;}
            let source=row["view"].as_str().unwrap_or("");let key=(source.to_string(),depth);
            if let Some(required)=self.required.get(&key){return *required;}
            // Depth-keyed memoization bounds repeated-source discovery. Ignoring the
            // cycle path here is conservative (may retain an unavailable ancestor),
            // while actual expansion below still enforces the original cycle fence.
            let panel=self.source(source);
            let required=panel["kind"]=="panel"&&super::panel::missing(&panel).is_empty()
                &&panel["items"].as_array().is_some_and(|items|items.iter().any(|item|self.required(item,depth+1)));
            self.required.insert(key,required);required
        }
        fn rows(&mut self, rows: &[Value], depth: usize) -> Vec<Value> {
            let mut blocks = Vec::new();
            let required=rows.iter().map(|row|self.required(row,depth)).collect::<Vec<_>>();
            // Required rows/ancestors do not spend the ordinary budget. Walk every
            // sibling list tail-first, including after that budget runs out, so an
            // earlier required row survives without its ordinary children stealing
            // the budget from a later source/queue.
            for index in (0..rows.len()).rev() {
                if self.total==0{self.too_large=true;break;}
                if !required[index]&&self.remaining==0{self.omitted=true;continue;}
                self.total-=1;
                if !required[index]{self.remaining-=1;}
                let row=&rows[index];
                if row["type"] == "view" {
                    let source = row["view"].as_str().unwrap_or("");
                    let panel = self.source(source);
                    if depth >= 8 || self.seen.contains(source) || panel["kind"] != "panel" || !panel["items"].is_array() || !super::panel::missing(&panel).is_empty() {
                        blocks.push((index,vec![json!({"type":"text","style":"dim","text":row["text"].as_str().unwrap_or("Referenced panel unavailable or unsupported.")})]));
                    } else {
                        self.seen.insert(source.into());
                        let embedded = self.rows(panel["items"].as_array().map(Vec::as_slice).unwrap_or(&[]), depth+1);
                        self.seen.remove(source);
                        blocks.push((index,embedded.iter().map(readonly).collect()));
                    }
                } else {
                    let mut row = row.clone();
                    if let Some(children) = row["children"].as_array() { row["children"] = Value::Array(self.rows(children, depth+1)); }
                    blocks.push((index,vec![row]));
                }
            }
            blocks.sort_by_key(|(index,_)|*index);
            blocks.into_iter().flat_map(|(_,rows)|rows).collect()
        }
    }
    let mut result = value(view, entries, live);
    let mut context = Context { entries, live, deps:HashSet::new(), seen:HashSet::from([view.into()]), required:HashMap::new(), remaining:ROW_LIMIT, total:TOTAL_ROW_LIMIT-1, omitted:false, too_large:false };
    if let Some(items) = result["items"].as_array() {
        let mut retained = context.rows(items, 0);
        if context.omitted||context.too_large { retained.insert(0,json!({"type":"text","style":"dim","text":if context.too_large{TOO_LARGE}else{OMITTED},"focusable":false})); }
        result["items"] = Value::Array(retained);
    }
    (result, context.deps)
}

#[cfg(test)]
mod tests {
    use super::*;
    fn count_rows(rows: &[Value]) -> usize {
        rows.iter().map(|row|1+row["children"].as_array().map(|children|count_rows(children)).unwrap_or(0)).sum()
    }

    #[test]
    fn tail_budget_keeps_latest_source_all_queue_rows_and_parent_composer_in_order() {
        let mut history=(0..ROW_LIMIT+30).map(|i|json!({"id":format!("old-{i}"),"text":format!("Old {i}")})).collect::<Vec<_>>();
        history.insert(0,json!({"id":"source-safety","text":"Source safety","essential":true,"style":"error"}));
        history.push(json!({"id":"latest","text":"Newest reply","command":"not-imported"}));
        let queue=(1..=5).map(|i|json!({"id":format!("q{i}"),"text":format!("Queued {i}")})).collect::<Vec<_>>();
        let entries=BTreeMap::from([
            ("view/root".into(),json!({"kind":"panel","items":[
                {"id":"early-safety","text":"Agent error: review target","essential":true,"style":"error"},
                {"type":"view","view":"history","readonly":true},
                {"id":"queue","text":"Queue","pin":"bottom","expanded":true,"children":[{"type":"view","view":"queued","readonly":true}]},
                {"id":"input","type":"composer","placeholder":"Message","command":"send","pin":"bottom","essential":true}]})),
            ("view/history".into(),json!({"kind":"panel","items":history})),
            ("view/queued".into(),json!({"kind":"panel","items":queue}))]);
        let before=entries.clone();let live=HashMap::new();let(panel,deps)=resolve("root",&entries,&live);
        let rows=panel["items"].as_array().unwrap();
        assert_eq!(rows[0],json!({"type":"text","style":"dim","text":OMITTED,"focusable":false}));
        assert_eq!(panel.to_string().matches(OMITTED).count(),1);
        assert!(!panel.to_string().contains("Composed panel row limit"));
        assert!(count_rows(rows)<=ROW_LIMIT+6&&count_rows(rows)<=TOTAL_ROW_LIMIT);
        assert!(rows.iter().any(|row|row["id"]=="early-safety"&&row["essential"]==true));
        assert!(rows.iter().any(|row|row["id"]=="source-safety"));
        let latest=rows.iter().position(|row|row["id"]=="latest").unwrap();
        let queued=rows.iter().position(|row|row["id"]=="queue").unwrap();
        assert!(latest<queued && queued<rows.len()-1);
        assert!(rows[latest].get("command").is_none());
        assert_eq!(rows[queued]["children"],json!((1..=5).map(|i|json!({"id":format!("q{i}"),"text":format!("Queued {i}")})).collect::<Vec<_>>()));
        assert_eq!(rows.last().unwrap()["command"],"send");assert_eq!(rows.last().unwrap()["essential"],true);
        assert!(deps.contains("history")&&deps.contains("queued"));assert_eq!(entries,before);
        let ids=rows.iter().filter_map(|r|r["id"].as_str().and_then(|id|id.strip_prefix("old-")).and_then(|s|s.parse::<usize>().ok())).collect::<Vec<_>>();
        assert!(!ids.is_empty()&&ids[0]>0);assert!(ids.windows(2).all(|w|w[0]+1==w[1]));
    }

    #[test]
    fn collapsed_children_still_spend_the_bound_and_keep_their_tail() {
        let children=(0..ROW_LIMIT+20).map(|i|json!({"id":format!("leaf-{i}"),"text":"Leaf"})).collect::<Vec<_>>();
        let entries=BTreeMap::from([("view/root".into(),json!({"kind":"panel","items":[
            {"id":"fold","text":"Old folded group","expanded":false,"children":children},
            {"id":"latest","text":"Newest reply"}]}))]);
        let(panel,_)=resolve("root",&entries,&HashMap::new());let rows=panel["items"].as_array().unwrap();
        assert_eq!(count_rows(rows),ROW_LIMIT+1);assert_eq!(rows.last().unwrap()["id"],"latest");
        assert_eq!(rows[1]["expanded"],false);
        assert_eq!(rows[1]["children"].as_array().unwrap().last().unwrap()["id"],format!("leaf-{}",ROW_LIMIT+19));
        assert_eq!(panel.to_string().matches(OMITTED).count(),1);
    }

    #[test]
    fn essential_child_keeps_its_collapsed_ancestor_after_ordinary_budget_runs_out() {
        let mut rows=vec![json!({"id":"ancestor","text":"Required context","expanded":false,"children":[
            {"id":"required","text":"Required child","essential":true}]})];
        rows.extend((0..ROW_LIMIT+20).map(|i|json!({"id":format!("later-{i}"),"text":"Later ordinary item"})));
        let entries=BTreeMap::from([("view/root".into(),json!({"kind":"panel","items":rows}))]);
        let(panel,_)=resolve("root",&entries,&HashMap::new());
        assert_eq!(panel["items"][1]["id"],"ancestor");assert_eq!(panel["items"][1]["expanded"],false);
        assert_eq!(panel["items"][1]["children"][0]["id"],"required");
        assert_eq!(count_rows(panel["items"].as_array().unwrap()),ROW_LIMIT+3);
    }

    #[test]
    fn absolute_bound_stops_required_only_rows_and_repeated_source_fanout() {
        for references in [false,true] {
            let rows=(0..TOTAL_ROW_LIMIT+10).map(|i|if references {json!({"type":"view","view":"required"})}
                else {json!({"id":format!("required-{i}"),"text":"Required","essential":true})}).collect::<Vec<_>>();
            let entries=BTreeMap::from([
                ("view/root".into(),json!({"kind":"panel","items":rows})),
                ("view/required".into(),json!({"kind":"panel","items":[{"text":"Required source","essential":true}]}))]);
            let(panel,_)=resolve("root",&entries,&HashMap::new());
            assert!(count_rows(panel["items"].as_array().unwrap())<=TOTAL_ROW_LIMIT);
            assert_eq!(panel["items"][0]["text"],TOO_LARGE);
            assert_eq!(panel["items"][0]["style"],"dim");
            assert_eq!(panel.to_string().matches(TOO_LARGE).count(),1);
            assert!(!panel.to_string().contains(OMITTED));
            if !references {assert_eq!(count_rows(panel["items"].as_array().unwrap()),TOTAL_ROW_LIMIT);}
        }
    }

    #[test]
    fn reference_depth_limit_is_unchanged() {
        let mut entries=BTreeMap::new();
        for i in 0..=9 {entries.insert(format!("view/v{i}"),if i==9 {json!({"kind":"panel","items":[{"text":"Unreachable"}]})}
            else {json!({"kind":"panel","items":[{"type":"view","view":format!("v{}",i+1),"text":"Depth fallback"}]})});}
        let(panel,deps)=resolve("v0",&entries,&HashMap::new());
        assert_eq!(panel["items"],json!([{"type":"text","style":"dim","text":"Depth fallback"}]));
        assert!(!panel.to_string().contains("Unreachable"));assert!(deps.contains("v9"));
    }

    #[test]
    fn references_are_readonly_cycle_bounded_and_never_attach_terminals() {
        let entries = BTreeMap::from([
            ("view/root".into(),json!({"kind":"panel","items":[{"type":"view","view":"source","readonly":true}]})),
            ("view/source".into(),json!({"kind":"panel","items":[]})),
            ("view/term".into(),json!({"kind":"terminal","resource":"r1"}))]);
        let live = HashMap::from([("source".into(),json!({"items":[{"text":"native","command":"forbidden","args":{},"children":[{"text":"nested","command":"bad"}]},{"type":"view","view":"root"},{"type":"view","view":"term"}]}))]);
        let (panel, deps) = resolve("root",&entries,&live);
        assert_eq!(panel["items"][0]["text"],"native");
        assert!(panel["items"][0].get("command").is_none());
        assert!(panel["items"][0]["children"][0].get("command").is_none());
        assert_eq!(panel["items"].as_array().unwrap().len(),3);
        assert!(deps.contains("source") && deps.contains("term"));
    }
}
