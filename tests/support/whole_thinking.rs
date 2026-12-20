//! Cross-adapter text fidelity and existing item-record bounds, using only journal snapshots.
use serde_json::Value;

pub fn assert_no_orphans(snapshot: &[u8]) {
    let rows: Vec<Value> = std::str::from_utf8(snapshot).unwrap().lines()
        .map(|line| serde_json::from_str(line).unwrap()).collect();
    for chunk in rows.iter().filter(|r| r["op"] == "put" && r["kind"] == "_content_chunk") {
        let value = &chunk["value"];
        let owner = rows.iter().find(|r| r["op"] == "put" && r["kind"] == value["owner"]["kind"] && r["id"] == value["owner"]["id"])
            .expect("eviction must remove an owner's fragments together");
        assert!(owner["value"]["content"].as_array().unwrap().iter().any(|part|
            part["text_ref"]["id"] == value["group"] && part["text_ref"]["generation"] == value["generation"]
            && part["text_ref"]["epoch"] == value["epoch"] && part["text_ref"]["part"] == value["owner"]["part"]));
    }
}

pub fn assert_text(snapshot: &[u8], expected: &str) {
    let rows: Vec<Value> = std::str::from_utf8(snapshot).unwrap().lines()
        .map(|line| serde_json::from_str(line).unwrap()).collect();
    let epoch = rows.iter().find(|r| r["op"] == "snapshot" && r["phase"] == "begin").unwrap()["epoch"].clone();
    let message = rows.iter().find(|r| r["op"] == "put" && r["kind"] == "message"
        && (r["value"]["role"]=="thought" || r["value"]["role"]=="assistant"
            && r["value"]["content"].as_array().is_some_and(|parts|parts.iter().any(|p|matches!(p["type"].as_str(),Some("thought"|"thinking"))))))
        .expect("supplied thinking must retain its owning message");
    let mut actual = String::new();
    for (part_index, part) in message["value"]["content"].as_array().unwrap().iter().enumerate() {
        if message["value"]["role"] != "thought" && !matches!(part["type"].as_str(), Some("thought" | "thinking")) { continue; }
        let Some(reference) = part.get("text_ref") else {
            let text = part["text"].as_str().unwrap_or("");
            let end = part["_preview_shown"].as_u64().map(|n| n as usize).unwrap_or(text.len());
            actual.push_str(&text[..end]);
            continue;
        };
        assert_eq!(reference["epoch"], epoch);
        assert_eq!(reference["part"], part_index);
        assert_eq!(reference["complete"], true);
        assert_eq!(reference["bytes"], expected.len());
        let mut offset = 0;
        for index in 0..reference["chunks"].as_u64().unwrap() {
            let id = format!("{}:{}:{index}", reference["id"].as_str().unwrap(), reference["generation"].as_str().unwrap());
            let chunk = rows.iter().find(|r| r["op"] == "put" && r["kind"] == "_content_chunk" && r["id"] == id)
                .expect("every manifest fragment must be retained");
            assert!(serde_json::to_vec(chunk).unwrap().len() + 1 <= 32 * 1024);
            let value = &chunk["value"];
            assert_eq!(value["epoch"], epoch);
            assert_eq!(value["owner"]["kind"], "message");
            assert_eq!(value["owner"]["id"], message["id"]);
            assert_eq!(value["owner"]["part"], reference["part"]);
            assert_eq!(value["generation"], reference["generation"]);
            assert_eq!(value["offset"], offset);
            let text = value["text"].as_str().unwrap();
            actual.push_str(text);
            offset += text.len();
        }
        assert_eq!(offset, reference["kept"].as_u64().unwrap() as usize);
    }
    assert_eq!(actual.len(), expected.len(), "all supplied thinking bytes must be retained");
    assert!(actual == expected, "reassembly must preserve every source byte, without generated notes");
}
