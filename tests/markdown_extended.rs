//! Focused RED-first coverage for the extended shared markdown subset.
use vqro::ui_model::markdown::{lines, Line};

fn shown(lines: &[Line]) -> Vec<String> {
    lines.iter().map(|l| l.iter().map(|s| s.0.as_str()).collect()).collect()
}

#[test]
fn italic_links_and_literal_unclosed_markers() {
    assert_eq!(lines("*one* _two_ [docs](https://example.com) https://example.org", 100), vec![vec![
        ("one two".into(), "i"), (" ".into(), ""),
        ("docs https://example.org".into(), "link"),
    ]]);
    assert_eq!(lines("*open _open [bad](url", 100), vec![vec![("*open _open [bad](url".into(), "")]]);
    assert_eq!(lines("## _Heading_", 100), vec![vec![("Heading".into(), "hi")]]);
    assert_eq!(lines("**bold _italic_**", 100), vec![vec![("bold".into(), "b"), (" ".into(), ""), ("italic".into(), "bi")]]);
    assert_eq!(lines("***both***", 100), vec![vec![("both".into(), "bi")]]);
    assert_eq!(lines("**bold *italic***", 100), vec![vec![("bold".into(), "b"), (" ".into(), ""), ("italic".into(), "bi")]]);
    assert_eq!(lines("*italic **bold***", 100), vec![vec![("italic".into(), "i"), (" ".into(), ""), ("bold".into(), "bi")]]);
    assert_eq!(lines("*[docs](https://example.org/a_(b))*", 100), vec![vec![("docs".into(), "linki")]]);
    assert_eq!(lines("![image](url)", 100), vec![vec![("![image](url)".into(), "")]]);
}

#[test]
fn headings_quotes_and_rules() {
    assert_eq!(lines("#### four\n##### five\n###### six", 20), vec![vec![("four".into(), "h")], vec![], vec![("five".into(), "h")], vec![], vec![("six".into(), "h")]]);
    assert_eq!(lines("> quoted words here", 10), vec![vec![("│ quoted".into(), "dim")], vec![("│ words".into(), "dim")], vec![("│ here".into(), "dim")]]);
    assert_eq!(lines("  ---  ", 5), vec![vec![("─────".into(), "border")]]);
    assert_eq!(lines("> hidden", 1), vec![vec![("│".into(), "dim")]]);
}

#[test]
fn table_natural_width_alignment_and_styles() {
    let out = lines("| Left | Mid | Right |\n| :--- | :---: | ---: |\n| a | b | c |", 40);
    assert_eq!(shown(&out), ["│ Left │ Mid │ Right │", "├──────┼─────┼───────┤", "│ a    │  b  │     c │"]);
    assert!(out[0].iter().any(|s| s == &("Left".into(), "b")));
    assert!(out[1].iter().all(|s| s.1 == "border"));
}

#[test]
fn table_shrinks_widest_first_and_falls_back_when_unfittable() {
    let source = "| Name | Value |\n| --- | --- |\n| abcdefghij | xy |";
    assert_eq!(shown(&lines(source, 18)), ["│ Name   │ Value │", "├────────┼───────┤", "│ abcde… │ xy    │"]);
    assert_eq!(shown(&lines(source, 12)), source.lines().map(str::to_owned).collect::<Vec<_>>());
    for w in 13..40 {
        for l in shown(&lines(source, w)) { assert!(unicode_width::UnicodeWidthStr::width(l.as_str()) <= w); }
    }
}

#[test]
fn table_clipping_keeps_graphemes_bounded_and_every_line_aligned() {
    // Secondary's exact FE0F counterexample: scalar widths sum to three, whole-string width is six.
    for (cell, prefix) in [("#\u{fe0f}#\u{fe0f}#\u{fe0f}", "#\u{fe0f}"), ("👩\u{200d}💻👩\u{200d}💻👩\u{200d}💻", "👩\u{200d}💻"), ("漢字漢字", "漢"), ("e\u{301}e\u{301}e\u{301}e\u{301}", "e\u{301}e\u{301}")] {
        let source = format!("| h |\n| --- |\n| {cell} |");
        let out = shown(&lines(&source, 7));
        assert_eq!(out.len(), 3);
        assert!(out.iter().all(|l| unicode_width::UnicodeWidthStr::width(l.as_str()) == 7), "{cell:?}: {out:?}");
        assert_eq!(out[2], format!("│ {prefix}… │"));
    }
    let out = shown(&lines("| h |\n| --- |\n| a\u{1b}b\u{7}c |", 7));
    assert_eq!(out[2], "│ abc │");
}

#[test]
fn tables_wide_cells_and_invalid_separator() {
    let out = lines("漢字 | x\n--- | ---\n漢字漢字 | `y`", 13);
    assert_eq!(shown(&out), ["│ 漢… │ x   │", "├─────┼─────┤", "│ 漢… │ y   │"]);
    assert!(out[2].iter().any(|s| s.1 == "c"));
    assert_eq!(shown(&lines("a | b\n-- | ---\nc | d", 80)), ["a | b -- | --- c | d"]);
    assert_eq!(shown(&lines("a | b\n:::--- | ---\nc | d", 80)), ["a | b :::--- | --- c | d"]);
}
