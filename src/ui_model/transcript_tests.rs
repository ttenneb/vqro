use super::*;
use serde_json::json;
use crate::ui_model::panel_body::{same_source, Cache};

fn row(output: &str) -> Value { json!({"type":"terminal","text":"caption","transcript":{"output":output}}) }
fn parse(row: &Value) -> Parsed { Parsed::new(input(row).unwrap()) }
fn flattened(lines: &[Line]) -> String { lines.iter().flat_map(|l| l.iter().map(|s| s.0.as_str())).collect() }

#[test]
fn shared_plain_vectors_strip_control_payloads_and_project_progress_cells() {
    let fixture: Value = serde_json::from_str(include_str!("../../tests/fixtures/client/terminal-transcript.json")).unwrap();
    for case in fixture["cases"].as_array().unwrap() {
        assert_eq!(parse(&row(case["output"].as_str().unwrap())).output, case["plain"].as_str().unwrap(), "{}", case["name"]);
    }
}

#[test]
fn sgr_mapping_is_semantic_and_bright_variants_are_the_same_role() {
    for (codes, role) in [(&[31,91][..], "error"), (&[32,92][..], "ok"), (&[33,93][..], "warn"),
        (&[34,35,36,94,95,96][..], "accent"), (&[30,37,39,90,97][..], "plain")] {
        for code in codes {
            let parsed = parse(&row(&format!("\x1b[{code}mx")));
            assert_eq!(style(parsed.lines[0][0].1), Some((role, false, false)));
        }
    }
    let mut sgr = Sgr::default();
    sgr.apply("31;1;2"); assert_eq!(style(sgr.tag()), Some(("error", true, true)));
    sgr.apply("22"); assert_eq!(style(sgr.tag()), Some(("error", false, false)));
    sgr.apply("0"); assert_eq!(style(sgr.tag()), Some(("plain", false, false)));
    for group in ["38;2;31;32;33", "38;5;31", "48;2;31;32;33", "38:2:31:32:33"] {
        sgr.apply(group); assert_eq!(style(sgr.tag()), Some(("plain", false, false)), "{group}");
    }
    assert_eq!(style("not-a-transcript-tag"), None);
}

#[test]
fn command_wrap_preserves_whitespace_and_copy_has_no_synthetic_prefix_or_soft_breaks() {
    let command = format!("./check  --target '{}'\nnext\targ", "long-name ".repeat(30));
    let mut value = row("\x1b[31mred\x1b[0m\n");
    value["transcript"]["command"] = json!(command.clone());
    value["transcript"]["shell"] = json!(true);
    let parsed = parse(&value);
    assert_eq!(parsed.command.as_deref(), Some(command.as_str()), "quoted LF/tab whitespace remains command data");
    assert_eq!(parsed.output, "red\n");
    for width in [80,40,1] {
        let (lines, joins) = parsed.layout(width);
        assert!(lines.iter().all(|line| flattened(std::slice::from_ref(line)).width() <= width as usize));
        assert_eq!(lines.len(), joins.len());
        assert!(joins.contains(&""), "visual wrapping has empty copy joins");
        assert!(flattened(&lines).starts_with("$ ./check  --target"));
    }
    value["transcript"]["shell"] = json!(false);
    assert!(!flattened(&parse(&value).layout(40).0).starts_with("$ "));
}

#[test]
fn omission_facts_are_short_exact_and_never_part_of_copied_data() {
    let mut value=row("\x1b[31mabc\x1b[0m");
    value["transcript"]["command"]=json!("test");
    value["transcript"]["command_cut_bytes"]=json!(7);
    value["transcript"]["cut_bytes"]=json!(9000);
    let parsed=parse(&value);
    let notices=parsed.notices.iter().map(|line|line.iter().map(|span|span.0.as_str()).collect::<String>()).collect::<Vec<_>>();
    assert_eq!(notices,["Command: 7 bytes not shown","9000 bytes not shown"]);
    assert_eq!(parsed.command.as_deref(),Some("test"));assert_eq!(parsed.output,"abc");
    for bad in [Value::Null,json!(true),json!(-1),json!("42")] {
        let mut value=row("abc");value["transcript"]["cut_bytes"]=bad;
        assert!(parse(&value).notices.is_empty(),"invalid counts never invent an omission fact");
    }
}

#[test]
fn raw_work_cells_lines_and_layout_are_bounded_and_notices_survive_layout_clipping() {
    let mut value = row(&"x".repeat(INPUT_BYTES * 4));
    value["transcript"]["cut_bytes"] = json!(1024);
    let i = input(&value).unwrap();
    assert_eq!(i.output.len(), INPUT_BYTES);
    let parsed = parse(&value);
    let (lines, _) = parsed.layout(1);
    assert!(lines.len() <= LAYOUT_LINES);
    let text = flattened(&lines);
    assert!(text.contains("View clipped"));
    assert!(!text.contains("Output cut at"));
    assert!(text.contains("1024 bytes not shown"));
    assert!(text.contains("Output preview clipped"));
    let (lines, limited, cells) = project(&"\t".repeat(INPUT_BYTES), CELLS, LOGICAL_LINES);
    assert!(limited); assert_eq!(cells, CELLS); assert!(plain(&lines).len() <= CELLS);
    let (lines, limited, _) = project(&"\n".repeat(INPUT_BYTES), CELLS, LOGICAL_LINES);
    assert!(limited); assert_eq!(lines.len(), LOGICAL_LINES);
    value["transcript"]["command"] = json!("界".repeat(INPUT_BYTES));
    let i = input(&value).unwrap();
    assert!(i.command.unwrap().len() + i.output.len() <= INPUT_BYTES);
    assert!(i.command.unwrap().is_char_boundary(i.command.unwrap().len()));
}

#[test]
fn parse_cache_is_shared_by_widths_and_copy_and_nested_output_invalidates_same_caption() {
    let cache = Cache::default();
    let mut value = row("one");
    PARSES.with(|n| n.set(0));
    cache.lines(&value, 80); cache.lines(&value, 40);
    for _ in 0..4 { cache.lines(&value, 40); }
    assert_eq!(cache.terminal_copy(&value, "output").as_deref(), Some("one"));
    assert_eq!(PARSES.with(|n| n.get()), 1);
    assert_eq!(cache.terminal_copy(&value, "command"), None);
    assert_eq!(cache.terminal_copy(&value, "arbitrary-field"), None);
    let before = value.clone();
    value["transcript"]["output"] = json!("two\nthree");
    assert!(!same_source(&before, &value));
    cache.lines(&value, 40);
    assert_eq!(cache.len(&value, 40), 2);
    assert_eq!(cache.terminal_copy(&value, "output").as_deref(), Some("two\nthree"));
    assert_eq!(PARSES.with(|n| n.get()), 2);
}

#[test]
fn optional_shape_and_action_arguments_remain_data_only() {
    assert!(input(&json!({"type":"future","text":"caption"})).is_none());
    assert!(input(&json!({"type":"terminal","transcript":{"output":42}})).is_none());
    let mut value = row("\x1b[31mdata\x1b[0m");
    value["transcript"]["command"] = json!("client.quit");
    let actions = actions(&value);
    assert_eq!(actions[0]["command"], "client.copy");
    assert_eq!(actions[0]["args"], json!({"part":"command"}));
    assert_eq!(actions[1]["args"], json!({"part":"output"}));
    assert_eq!(parse(&value).command.as_deref(), Some("client.quit"));
}
